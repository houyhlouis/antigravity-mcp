"""AG-04–06. Run tests.test_audit_delivery.repair_contract to check the fixes."""
import asyncio
import json
import unittest
from unittest.mock import patch

from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.mcp import MCP
from antigravity_local_mcp.native_queries import NativeQueries
from tests.helpers import FAKE, Harness


class AuditDelivery(Harness):
    # Promote each finding here when its fix lands. Both suites use the same probes.
    repaired = frozenset({"AG-04", "AG-05", "AG-06"})

    async def completed(self, tid):
        async with asyncio.timeout(10), self.service.condition:
            await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == "completed")
        return await self.call("get", task_id=tid)

    def prompts(self):
        return [row["message"]["content"] if row.get("event") == "user" else row["params"]["prompt"][0]["text"]
                for row in self.native() if row.get("event") == "user" or row.get("method") == "session/prompt"]

    async def test_ag04_below_floor_headless(self):
        with patch.dict("os.environ", FAKE_AGY_VERSION="1.4.9"):
            status = await self.call("status")
            self.assertEqual((status["version"], status["compatibility"]), ("1.4.9", "unsupported"))
            try:
                task = await self.start("below floor", engine="headless", request_id="floor")
            except BridgeError as exc:
                result = exc.code
            else:
                result = (await self.completed(task["task_id"]))["status"]
        observed = (result, self.prompts(), len(list(self.history.iterdir())))
        self.assertEqual(observed, ("agy_unsupported", [], 0) if "AG-04" in self.repaired
                         else ("completed", ["below floor"], 1))

    async def test_ag04_replaced_executable(self):
        # A private launcher chooses the version reported by the stock fake CLI.
        # Replace the file at the same path, leaving the service and config untouched.
        binary = self.root/"fixture.py"

        def install(version):
            candidate = self.root/"update.py"
            candidate.write_text(
                "import os, runpy, sys\n"
                f"sys.path.insert(0, {str(FAKE.parent)!r})\n"
                f"os.environ['FAKE_AGY_VERSION'] = {version!r}\n"
                f"runpy.run_path({str(FAKE)!r}, run_name='__main__')\n", encoding="utf-8")
            candidate.replace(binary)

        install("1.4.9")
        config = self.configure(agy_binary=str(binary))
        self.service.config = config
        self.service.native = NativeQueries(config)
        self.assertEqual((await self.call("status"))["version"], "1.4.9")
        install("1.5.20")
        status = await self.call("status")
        versions = [r["argv"] for r in self.native() if r.get("argv") == ["--version"]]
        fresh = await self.service.workers.run(NativeQueries(config).status)
        self.assertEqual(fresh["version"], "1.5.20")
        observed = (status["version"], status["compatibility"], len(versions))
        self.assertEqual(observed, ("1.5.20", "untested", 2) if "AG-04" in self.repaired
                         else ("1.4.9", "unsupported", 1))

    async def missing_history(self):
        task = await self.start("original", engine="headless", request_id="first")
        tid = task["task_id"]
        state = await self.completed(tid)
        await self.control("close", tid)
        (self.history/state["session_id"]).unlink()
        self.assertEqual(self.prompts(), ["original"])
        return tid, state["session_id"]

    async def local_resume(self, tid, sid):
        start = len(self.native())
        result = await self.control("resume", tid)
        self.assertEqual((result["status"], result["session_id"]), ("idle", sid))
        self.assertEqual(self.native()[start:], [])
        return result["reconciliation"]

    async def test_ag04_local_resume_without_history(self):
        tid, sid = await self.missing_history()
        reconciliation = await self.local_resume(tid, sid)
        unknown = reconciliation["unknown"]
        if "AG-04" in self.repaired:
            self.assertIs(reconciliation.get("native_identity_verified"), False)
            self.assertIn("identity", " ".join(unknown).lower())
        else:
            self.assertEqual(unknown, [])
            self.assertNotIn("native_identity_verified", reconciliation)

    async def check_missing_history_followup(self, *, resume):
        # The stock fake logs stdin and opens a new history file for an absent ID.
        # This observes delivery before identity is established, without a live CLI.
        tid, sid = await self.missing_history()
        if resume:
            await self.local_resume(tid, sid)
        before = await self.call("get", task_id=tid)
        self.assertEqual(before["status"], "idle" if resume else "closed")
        start = len(self.native())
        try:
            await self.control("send", tid, prompt="follow-up", request_id="follow")
        except BridgeError as exc:
            self.assertEqual(exc.code, "unsafe_headless_continuation")
            self.assertFalse(exc.uncertain)
            self.assertEqual(exc.ids["task_id"], tid)
            self.assertEqual(exc.ids["operation_id"], "follow")
            self.assertIn("identity", exc.message.lower())
            guidance = " ".join(exc.next_steps).lower()
            self.assertIn("upgrade", guidance)
            self.assertIn("1.5.20", guidance)
            result = exc.code
        else:
            result = (await self.completed(tid))["status"]
        trace = self.native()[start:]
        self.assertFalse(any(row.get("method") == "session/new" for row in trace))
        calls = [row["argv"] for row in trace if "--input-format" in row.get("argv", [])]
        after = await self.call("get", task_id=tid)
        self.assertEqual(after["session_id"], sid)
        observed = (result, after["turn_id"], self.prompts(), calls, [path.name for path in self.history.iterdir()])
        argv = ["--input-format", "stream-json", "--output-format", "stream-json", "--conversation", sid]
        if "AG-04" in self.repaired:
            self.assertEqual(observed, ("unsafe_headless_continuation", "turn-1", ["original"], [], []))
        else:
            self.assertEqual(observed, ("completed", "turn-2", ["original", "follow-up"], [argv], [sid]))

    async def test_ag04_missing_history_followup(self):
        await self.check_missing_history_followup(resume=False)

    async def test_ag04_missing_history_followup_after_local_resume(self):
        await self.check_missing_history_followup(resume=True)

    async def test_ag05_reply_timeout_after_send_commit(self):
        tid = (await self.start("first"))["task_id"]
        await self.completed(tid)
        bridge = MCP(self.config)
        bridge.version = "2025-11-25"
        args = {"task_id": tid, "operation_id": "send-once", "prompt": "second"}
        deliveries = []

        async def exchange(config, method, *, name, args, poll_id):
            self.assertEqual((config, method, name, poll_id), (self.config, "tool", "agy_send", None))
            self.assertEqual(args, {"task_id": tid, "request_id": "send-once", "prompt": "second"})
            deliveries.append(await self.service.call(name, args))
            if len(deliveries) == 1:
                raise TimeoutError("synthetic reply loss after commit")
            return deliveries[-1]

        async def send(rid):
            with patch.object(bridge, "write") as write:
                await bridge.call(rid, {"name": "agy_send", "arguments": args})
            write.assert_called_once()
            self.assertEqual(write.call_args.kwargs["id"], rid)
            reply = write.call_args.kwargs["result"]
            self.assertEqual(json.loads(reply["content"][0]["text"]), reply["structuredContent"])
            return reply["structuredContent"]

        with patch("antigravity_local_mcp.mcp.ensure_broker"), patch("antigravity_local_mcp.mcp.rpc", exchange):
            first = await send(1)
            self.assertEqual((await self.completed(tid))["turn_id"], "turn-2")
            replay = await send(2)
        self.assertEqual(deliveries, [deliveries[0]] * 2)
        self.assertEqual(replay, {"ok": True, "result_version": 1, **deliveries[0]})
        self.assertEqual(self.prompts(), ["first", "second"])
        if "AG-05" in self.repaired:
            self.assertFalse(first["ok"])
            error = first["error"]
            self.assertTrue(error["uncertain"])
            self.assertEqual(error["ids"], {"task_id": tid, "operation_id": "send-once"})
            self.assertIn("agy_get", " ".join(error["next_steps"]))
        else:
            self.assertEqual(first, {"ok": False, "result_version": 1, "error": {
                "code": "transport_unavailable", "message": "Unable to complete the local tool call",
                "retryable": False, "uncertain": False, "ids": {}, "next_steps": []}})

    async def check_preflight(self, tool, **extra):
        tid = (await self.start("first"))["task_id"]
        before = await self.completed(tid)
        self.assertEqual(before["mode"], "default")
        start = len(self.native())
        refusals = []
        for _ in range(2):
            with self.assertRaises(BridgeError) as caught:
                await self.control(tool, tid, request_id="change", mode="plan", model="unavailable", **extra)
            refusals.append(caught.exception.to_dict())
        self.assertEqual(refusals[0], refusals[1])
        error = refusals[0]
        self.assertEqual((error["code"], error["uncertain"], error["ids"]),
                         ("invalid_arguments", False, {"task_id": tid, "operation_id": "change"}))
        self.assertEqual(self.prompts(), ["first"])
        after = await self.call("get", task_id=tid)
        self.assertEqual((after["model"], after["turn_id"]), (before["model"], "turn-1"))
        calls = [(row["method"], row["params"].get("modeId")) for row in self.native()[start:]]
        observed = (after["mode"], self.store.task(tid)["mode"], calls)
        self.assertEqual(observed, ("default", "default", []) if "AG-06" in self.repaired
                         else ("plan", "plan", [("session/set_mode", "plan")]))

    async def test_ag06_settings_preflight(self):
        await self.check_preflight("settings")

    async def test_ag06_send_preflight(self):
        await self.check_preflight("send", prompt="must not run", expected_turn_id="turn-1")


def repair_contract():
    class Repaired(AuditDelivery):
        repaired = {"AG-04", "AG-05", "AG-06"}

    return unittest.defaultTestLoader.loadTestsFromTestCase(Repaired)
