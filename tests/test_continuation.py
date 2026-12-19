"""AG-04. Synthetic release boundaries exercised through a replaceable fake launcher."""
import asyncio
from unittest.mock import patch

from antigravity_local_mcp import headless
from antigravity_local_mcp.errors import BridgeError
from tests.helpers import FAKE, Harness, key


class Continuation(Harness):
    def files(self):
        super().files()
        self.binary = self.root / "agy.py"
        self.config = self.configure(agy_binary=str(self.binary))

    def install(self, version, *, agent=None, auth="", replace=True):
        # Independent probes. The historical fake's ACP version stays at
        # 1.5.13 unless this specific profile sets another one.
        env = {"FAKE_AGY_VERSION": version, "FAKE_AGY_AUTH": auth}
        if agent is not None:
            env["FAKE_AGY_ACP_VERSION"] = agent
        path = self.root / "update.py" if replace else self.binary
        path.write_text("import os, sys\n"
                        f"sys.path.insert(0, {str(FAKE.parent)!r})\n"
                        f"os.environ.update({env!r})\n"
                        "from fake_agy import main\nraise SystemExit(main())\n", encoding="utf-8")
        if replace:
            path.replace(self.binary)

    async def ended(self, tid, status="completed"):
        async with asyncio.timeout(10), self.service.condition:
            await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == status)
        return await self.call("get", task_id=tid)

    def prompts(self, start=0):
        return [r["message"]["content"] if r.get("event") == "user" else r["params"]["prompt"][0]["text"]
                for r in self.native()[start:] if r.get("event") == "user" or r.get("method") == "session/prompt"]

    async def test_floor_on_both_engines_and_acp_handshake(self):
        for version in ("1.4.9", "1.5.0-rc.1", "unknown", "1.5.21 or 1.5.13"):
            with self.subTest(version=version):
                self.install(version)
                for engine in ("acp", "headless"):
                    with self.assert_code("agy_unsupported"):
                        await self.start("blocked", engine=engine)
        self.assertEqual([r["argv"] for r in self.native()], [["--version"]] * 4)
        for agent in ("1.4.9", "unknown"):
            with self.subTest(agent=agent):
                self.install("1.5.21", agent=agent)
                with self.assert_code("agy_unsupported"):
                    await self.start("blocked")
                self.assertEqual(self.native()[-1]["method"], "initialize")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(list(self.history.iterdir()), [])
        self.assertFalse(self.service.sessions)

    async def test_existing_id_refused_on_affected_releases_while_fresh_and_acp_work(self):
        for version in ("1.5.0", "1.5.13", "1.5.15", "1.5.16", "1.5.19", "1.5.20-rc.1", "1.5.21-dev"):
            with self.subTest(version=version):
                self.install(version, agent=version)
                start = len(self.native())
                tid = (await self.start("original", engine="headless"))["task_id"]
                before = await self.ended(tid)
                trace = self.native()
                self.assertTrue((self.history / before["session_id"]).exists())
                for _ in range(2):
                    with self.assert_code("unsafe_headless_continuation"):
                        await self.control("send", tid, request_id="denied-" + version, prompt="blocked",
                                           model="gemini-3.8-flash-low", mode="accept-edits")
                self.assertEqual(self.native(), trace)
                self.assertEqual(await self.call("get", task_id=tid), before)
                await self.control("close", tid)
                replay = await self.control("resume", tid, replay_history=True)
                self.assertTrue(replay["reconciliation"]["native_identity_verified"])
                report = replay["reconciliation"]["history"]
                self.assertEqual(report["agent_version"], version)
                if version in ("1.5.0", "1.5.13"):
                    self.assertIn("1.5.15", report["version_warning"])
                await self.control("close", tid)
                acp = (await self.start("ACP"))["task_id"]
                await self.ended(acp)
                await self.control("close", acp)
                resumed = await self.control("resume", acp)
                self.assertTrue(resumed["reconciliation"]["native_identity_verified"])
                await self.control("send", acp, prompt="again", expected_turn_id="turn-1")
                await self.ended(acp)
                await self.control("close", acp)
                self.assertEqual(self.prompts(start), ["original", "ACP", "again"])

    async def test_fixed_cli_binds_existing_id_and_rejects_missing_id_without_a_turn(self):
        for version in ("1.5.20", "1.5.21"):
            with self.subTest(version=version):
                self.install(version)
                start = len(self.native())
                task = await self.start("original", engine="headless", model="gemini-3.8-flash-low", mode="plan")
                tid, sid = task["task_id"], task["session_id"]
                await self.ended(tid)
                good = dict(prompt="continue", request_id=key(), expected_turn_id="turn-1")
                receipt = await self.control("send", tid, **good)
                self.assertEqual((await self.ended(tid))["session_id"], sid)
                self.assertEqual(receipt, await self.control("send", tid, **good))
                await self.control("close", tid)
                (self.history / sid).unlink()
                local = await self.control("resume", tid)
                self.assertFalse(local["reconciliation"]["native_identity_verified"])
                bad = dict(prompt="missing", request_id=key(), expected_turn_id="turn-2")
                attempted = await self.control("send", tid, **bad)
                failed = await self.ended(tid, "failed")
                self.assertEqual((failed["session_id"], failed["error"]["code"]), (sid, "native_rejected"))
                self.assertEqual(attempted, await self.control("send", tid, **bad))
                self.assertFalse((self.history / sid).exists())
                self.assertEqual(self.prompts(start), ["original", "continue"])
                trace = self.native()[start:]
                self.assertFalse(any("method" in row for row in trace))
                self.assertEqual([r["rejected_conversation"] for r in trace if "rejected_conversation" in r], [sid])
                calls = [r["argv"] for r in trace if "--conversation" in r.get("argv", [])]
                self.assertEqual(len(calls), 2)  # One accepted, one attempted, no retries.
                for argv in calls:
                    self.assertEqual(argv[argv.index("--conversation")+1], sid)
                    self.assertEqual(argv[argv.index("--mode")+1], "plan")
                    self.assertEqual(argv[argv.index("--model")+1], "gemini-3.8-flash-low")
                    self.assertNotIn("--effort", argv)
        self.assertEqual(list(self.history.iterdir()), [])

    async def test_downgrade_unavailable_and_upgrade_refresh_all_cached_evidence(self):
        self.install("1.5.21")
        self.assertTrue((await self.call("status"))["signed_in"])
        await self.call("models")
        await self.call("usage")
        tid = (await self.start("first", engine="headless"))["task_id"]
        await self.ended(tid)
        start = len(self.native())
        self.install("1.5.13", auth="missing", replace=False)
        status = await self.call("status")
        self.assertEqual((status["version"], status["signed_in"]), ("1.5.13", False))
        for name in ("models", "usage"):
            with self.assert_code("not_signed_in"):
                await self.call(name)
        calls = [r.get("argv", [])[:2] for r in self.native()[start:]]
        for command in (["--version"], ["acp", "--help"], ["models"], ["-p", "/model"], ["-p", "/usage"]):
            self.assertIn(command, calls)
        self.install("unknown")
        with self.assert_code("unsafe_headless_continuation"):
            await self.control("send", tid, request_id="unknown", prompt="blocked")
        self.binary.unlink()
        for name in ("status", "models", "usage"):
            with self.assert_code("agy_not_found"):
                await self.call(name)
        with self.assert_code("agy_not_found"):
            await self.control("send", tid, prompt="unavailable")
        self.install("1.5.20")
        before = self.native()
        with self.assert_code("unsafe_headless_continuation"):
            await self.control("send", tid, request_id="unknown", prompt="blocked")
        self.assertEqual(self.native(), before)
        await self.control("send", tid, prompt="safe")
        self.assertEqual((await self.ended(tid))["turn_id"], "turn-2")
        self.assertEqual(self.prompts(), ["first", "safe"])

    async def test_replacement_during_spawn_keeps_stdin_gated(self):
        self.install("1.5.21")
        tid = (await self.start("first", engine="headless"))["task_id"]
        await self.ended(tid)
        start = headless.HeadlessRun.start

        def replace(run):
            self.install("1.5.13")
            return start(run)

        with patch.object(headless.HeadlessRun, "start", replace), self.assert_code("state_conflict"):
            await self.control("send", tid, prompt="blocked")
        self.assertEqual(self.prompts(), ["first"])
        self.assertNotIn(tid, self.service.sessions)
        self.assertFalse(self.store.task(tid)["claims"])

    async def test_success_requires_this_runs_identity_and_no_conflicting_parent_ids(self):
        self.install("1.5.21")
        parse = headless.StreamParser._event

        def conflict(parser, row):
            if fault == "missing":
                if row["event"] == "init":
                    return []
                row[row["event"]].pop("conversation_id", None)
            elif fault == "result" and row["event"] == "result":
                row["result"]["conversation_id"] = "different"
            elif row["event"] == "step_update":
                step = row["step_update"]
                if fault == "steps" or (fault == "buffered" and step.get("text_delta") == "ap"):
                    step["conversation_id"] = "different"
            return parse(parser, row)

        for fault in ("missing", "steps", "buffered", "result"):
            with self.subTest(fault=fault):
                start = len(self.native())
                task = await self.start("first", engine="headless")
                tid = task["task_id"]
                await self.ended(tid)
                args = dict(request_id=key(), prompt="#fake:chunks", expected_turn_id="turn-1")
                with patch.object(headless.StreamParser, "_event", conflict):
                    receipt = await self.control("send", tid, **args)
                    state = await self.ended(tid, "failed")
                self.assertEqual(receipt, await self.control("send", tid, **args))
                self.assertEqual((state["session_id"], state["turn_status"]), (task["session_id"], "unknown"))
                self.assertEqual(state["error"]["code"], "invalid_response")
                result = await self.call("get", task_id=tid, view="result")
                self.assertFalse(result["evidence_complete"])
                self.assertNotIn("result_artifact", result)
                self.assertEqual(result["final_message"], "")
                self.assertEqual(self.prompts(start), ["first", "#fake:chunks"])
