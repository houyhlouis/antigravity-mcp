"""Native headless deadlines are inputs to one turn, never task settings."""
import asyncio
import json
from unittest.mock import patch

from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.native_queries import NativeQueries
from tests.helpers import Harness, key


class FollowupTimeout(Harness):
    async def settled(self, tid, status="completed"):
        async with asyncio.timeout(10), self.service.condition:
            await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == status)
        return await self.call("get", task_id=tid)

    def launches(self):
        return [r["argv"] for r in self.native() if "--input-format" in r.get("argv", [])]

    def prompts(self):
        return [r["message"]["content"] for r in self.native() if r.get("event") == "user"]

    @patch.dict("os.environ", FAKE_AGY_VERSION="1.5.20")
    async def test_deadlines_follow_the_call_and_only_exact_retries_replay(self):
        first = await self.start("first", engine="headless", timeout_seconds=13, request_id="start")
        tid = first["task_id"]
        cid = (await self.settled(tid))["session_id"]
        self.assertIsInstance(cid, str)
        follow = dict(task_id=tid, prompt="second", expected_turn_id=first["turn_id"])
        second = await self.call("send", **follow, timeout_seconds=17, operation_id="send")
        await self.settled(tid)
        for changed in ({}, {"timeout_seconds": 13}):
            with self.subTest(changed=changed), self.assert_code("operation_conflict"):
                await self.call("send", **follow, **changed, request_id="send")
        with self.assert_code("stale_turn"):
            await self.call("send", **follow, timeout_seconds=17, request_id="stale")
        third = await self.control("send", tid, prompt="third", expected_turn_id=second["turn_id"])
        state = await self.settled(tid)
        self.assertEqual(await self.call("send", **follow, timeout_seconds=17, request_id="send"), second)
        self.assertEqual((first["turn_id"], second["turn_id"], third["turn_id"]), ("turn-1", "turn-2", "turn-3"))
        self.assertEqual((state["session_id"], state["turn_id"]), (cid, third["turn_id"]))
        self.assertNotIn("timeout_seconds", self.store.task(tid))
        self.assertEqual(self.store.task(tid)["_headless_settings"], {})
        flags = ["--input-format", "stream-json", "--output-format", "stream-json"]
        continuation = [*flags, "--conversation", cid]
        self.assertEqual(self.launches(), [[*flags, "--print-timeout", "13s"],
                                           [*continuation, "--print-timeout", "17s"], continuation])
        self.assertEqual(self.prompts(), ["first", "second", "third"])

    @patch.dict("os.environ", FAKE_AGY_VERSION="1.5.21")
    async def test_native_deadline_fails_one_turn_and_preserves_its_evidence(self):
        tid = (await self.start("first", engine="headless", mode="plan"))["task_id"]
        cid = (await self.settled(tid))["session_id"]
        await self.control("close", tid)
        args = dict(prompt="#fake:slow=30", request_id=key(), timeout_seconds=1)
        receipt = await self.control("send", tid, **args)
        failed = await self.settled(tid, "failed")
        self.assertEqual(failed["error"]["code"], "turn_timeout")
        self.assertFalse(failed["error"]["uncertain"])
        self.assertEqual((failed["turn_status"], failed["stop_reason"]), ("failed", "print_timeout"))
        self.assertFalse(failed["process"]["alive"])
        self.assertFalse(failed["claims"])
        self.assertNotIn(tid, self.service.sessions)
        self.assertEqual(await self.control("send", tid, **args), receipt)
        self.assertEqual(self.prompts(), ["first", args["prompt"]])
        self.assertEqual(self.store.task(tid)["_headless_settings"], {"mode": "plan"})
        turn = await self.call("get", task_id=tid, view="result", turn_id=receipt["turn_id"])
        self.assertEqual((turn["status"], turn["finished_reason"]), ("failed", "print_timeout"))
        self.assertTrue(turn["evidence_complete"])
        blob = await self.call("get", task_id=tid, view="artifact", artifact_id=turn["result_artifact"]["artifact_id"])
        native = json.loads(blob["content"])
        self.assertEqual((native["conversation_id"], native["status"], native["finished_reason"]),
                         (cid, "ERROR", "print_timeout"))

    async def test_acp_refusal_precedes_reopen_settings_and_prompt(self):
        tid = (await self.start("first"))["task_id"]
        await self.settled(tid)
        for state in ("completed", "closed"):
            if state == "closed":
                await self.control("close", tid)
            before, trace = self.store.task(tid), self.native()
            self.assertEqual(before["status"], state)
            args = dict(task_id=tid, prompt="refuse", timeout_seconds=17, mode="plan", model="other", effort="medium")
            with self.subTest(state=state):
                for ids in ({"operation_id": state}, {"request_id": state}):
                    with self.assertRaisesRegex(BridgeError, "timeout_seconds.*headless") as refused:
                        await self.call("send", **args, **ids)
                    self.assertEqual(refused.exception.code, "invalid_arguments")
                    self.assertEqual(refused.exception.ids, {"operation_id": state, "task_id": tid})
                self.assertEqual(self.native(), trace)
                self.assertEqual(self.store.task(tid), before)
                self.assertEqual(tid in self.service.sessions, state != "closed")

    async def test_live_acp_steering_never_forwards_a_deadline(self):
        started = await self.start("#fake:steer-wait")
        tid = started["task_id"]
        turn = {"expected_turn_id": started["turn_id"]}
        with self.assert_code("invalid_arguments"):
            await self.control("send", tid, **turn, steer=True, prompt="refuse", mode="plan", timeout_seconds=17)
        await self.control("interrupt", tid, **turn)
        await self.settled(tid, "interrupted")
        methods = [r["method"] for r in self.native() if "method" in r]
        self.assertEqual(methods.count("session/prompt"), 1)
        self.assertFalse(any(m.startswith("session/set_") for m in methods))

    async def test_deadline_cannot_bypass_the_continuation_version_check(self):
        tid = (await self.start("first", engine="headless"))["task_id"]
        await self.settled(tid)
        before = self.store.task(tid)
        for version in ("1.5.19", "unknown"):
            with (self.subTest(version=version), patch.dict("os.environ", FAKE_AGY_VERSION=version),
                  patch.object(self.service, "native", NativeQueries(self.config))):
                calls = len(self.native())
                with self.assert_code("unsafe_headless_continuation"):
                    await self.control("send", tid, prompt="refuse", timeout_seconds=17, mode="plan")
                self.assertEqual([r.get("argv") for r in self.native()[calls:]], [["--version"]])
                self.assertEqual(self.store.task(tid), before)
                self.assertNotIn(tid, self.service.sessions)
