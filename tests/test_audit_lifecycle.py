"""AG-01–03 at 83c901e. Run tests.test_audit_lifecycle.repair_contract for the fixed expectations."""
import asyncio
import json
import os
import unittest
from unittest.mock import patch

from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.platforms import process_running
from tests.audit_lifecycle_helpers import LifecycleHarness
from tests.helpers import key

PRINT = ["--input-format", "stream-json", "--output-format", "stream-json"]
NEW = ["initialize", "session/new"]


class LifecycleTests(LifecycleHarness):
    # Promote one finding at a time. Each run requires exactly one outcome.
    repairs = {"AG-01", "AG-02", "AG-03"}

    def check(self, finding, actual, *, baseline, repaired):
        self.assertEqual(actual, repaired if finding in self.repairs else baseline, finding)

    async def test_ag01_clean_eof_with_independent_stdio(self):
        async with self.task_with_helper() as (tid, alive):
            task = await self.wait_for(tid, "completed")
            self.assertEqual([c["kind"] for c in task["claims"]], ["subagents"])
            self.assertEqual((await self.control("close", tid))["status"], "closed")
            closed = self.store.task(tid)
            self.assertEqual(closed["process"]["exit_code"], 0)
            self.assertEqual(closed["claims"], [])
            self.assertNotIn(tid, self.service.sessions)
            at_close = alive()
            replacement = await self.start("next")
            await self.wait_for(replacement["task_id"], "completed")
            self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:subagent"), "session/close",
                                            *NEW, ("session/prompt", "next")])
            self.check("AG-01", {"alive_at_close": at_close, "alive_after_readmission": alive()},
                       baseline={"alive_at_close": True, "alive_after_readmission": True},
                       repaired={"alive_at_close": False, "alive_after_readmission": False})

    async def test_ag01_owned_process_without_session_close(self):
        with patch.dict(os.environ, FAKE_AGY_CAPS="load,list,resume"):
            tid = (await self.start("#fake:subagent"))["task_id"]
        task = await self.wait_for(tid, "completed")
        self.assertTrue(task["claims"])
        try:
            outcome = (await self.control("close", tid))["status"]
        except BridgeError as exc:
            outcome = (exc.code, exc.uncertain)
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:subagent")])
        self.check("AG-01", dict(outcome=outcome, live=process_running(task["process"]["pid"]),
                                 slot=tid in self.service.sessions, claims=bool(self.store.task(tid)["claims"])),
                   baseline=dict(outcome=("optional_capability_unavailable", False), live=True, slot=True, claims=True),
                   repaired=dict(outcome="closed", live=False, slot=False, claims=False))

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21", FAKE_AGY_AUDIT_FAULT="lose_second")
    async def replay_second(self, engine, first, second, *, partial):
        offset = len(self.native())
        started = await self.start(first, engine=engine)
        tid, sid = started["task_id"], started["session_id"]
        await self.wait_for(tid, "completed")
        await self.control("send", tid, prompt=second)
        lost = await self.wait_for(tid, "needs_resume", turn_id="turn-2")
        self.assertEqual(lost["process"]["exit_code"], 17)
        history = self.history / sid
        rows = history.read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(rows[-1]), ["user_message_chunk", second])
        if partial:
            history.write_text("\n".join(rows[:-1]) + "\n", encoding="utf-8")
        else:
            with history.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(["agent_message_chunk", "Second answer"]) + "\n")
        op = key()
        receipt = await self.control("resume", tid, replay_history=True, request_id=op)
        self.assertEqual(receipt, await self.control("resume", tid, replay_history=True, request_id=op))
        self.assertTrue(receipt["reconciliation"]["unknown"])
        self.assertEqual((receipt["status"], receipt["turn_id"], receipt["turn_status"]), ("idle", "turn-2", "unknown"))
        original = await self.call("get", task_id=tid, view="result", turn_id="turn-1")
        result = await self.call("get", task_id=tid, view="result")
        self.assertEqual((original["status"], original["stop_reason"]), ("completed", "end_turn"))
        self.assertEqual((result["turn_id"], result["status"], result["stop_reason"], result["evidence_complete"]),
                         ("turn-2", "unknown", None, False))
        events = (await self.call("events", task_id=tid))["events"]
        replies = [e["data"]["text"] for e in events if e["kind"] == e["origin"] == "history"
                   and e["data"]["session_update"] == "agent_message_chunk"]
        first_reply = "Done." if engine == "acp" else "apple\n"
        self.assertEqual(original["final_message"], first_reply)
        self.assertEqual(replies, [first_reply] if partial else [first_reply, "Second answer"])
        if engine == "acp":
            expected = [*NEW, ("session/prompt", first), ("session/prompt", second), "initialize", "session/load"]
        else:
            expected = [PRINT, ("user", first), {"completed_conversation": sid}, [*PRINT, "--conversation", sid],
                        ("user", second), "initialize", "session/load", "session/close"]
        self.assertEqual(self.trace(offset), expected)
        await self.control("close", tid)
        self.assertEqual(receipt["summary"], result["final_message"])
        self.check("AG-02", result["final_message"], baseline=first_reply if partial else "",
                   repaired="" if partial else "Second answer")
        if "AG-02" in self.repairs:
            self.assertNotIn(first_reply, result["final_message"])
            history = receipt["reconciliation"]["history"]
            self.assertEqual(history["turn_id"], "turn-2")
            self.assertEqual(history["status"], "unattributed" if partial else "restored")
            self.assertTrue(history["reason"])

    async def test_ag02_replay_distinct_second_turn(self):
        for engine in ("acp", "headless"):
            with self.subTest(engine=engine):
                await self.replay_second(engine, "first", "second", partial=False)

    async def test_ag02_partial_replay_cannot_identify_the_owner(self):
        prefix = "x" * 500
        cases = (("identical", "continue", "continue"), ("prefix", prefix + "A", prefix + "B"))
        for engine in ("acp", "headless"):
            for case, first, second in cases:
                with self.subTest(engine=engine, case=case):
                    await self.replay_second(engine, first, second, partial=True)

    async def test_ag03_nullable_session_fields(self):
        for field in ("modes", "models", "configOptions"):
            with self.subTest(field=field), patch.dict(os.environ, FAKE_AGY_AUDIT_FAULT=field):
                offset = len(self.native())
                try:
                    tid = (await self.start())["task_id"]
                except BridgeError as exc:
                    tid, error = exc.ids["task_id"], (exc.code, exc.message, exc.uncertain)
                else:
                    error = None
                    await self.wait_for(tid, "completed")
                self.check("AG-03", (error, self.store.task(tid)["status"], self.trace(offset)),
                           baseline=(("native_rejected", "Invalid response to session/new", False), "failed", NEW),
                           repaired=(None, "completed", [*NEW, ("session/prompt", "hello")]))

    async def test_ag03_null_acp_usage_before_follow_up(self):
        with patch.dict(os.environ, FAKE_AGY_AUDIT_FAULT="null_usage"):
            tid = (await self.start())["task_id"]
        session = self.service.sessions[tid]
        await self.wait_until(lambda: session.outstanding == 0)
        before = self.store.task(tid)
        with self.assert_code("state_conflict"):
            await self.control("interrupt", tid, expected_turn_id="turn-1")
        follow = await self.control("send", tid, prompt="follow", expected_turn_id="turn-1")
        self.assertEqual(follow["turn_id"], "turn-2")
        await self.wait_for(tid, "completed", turn_id="turn-2")
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "hello"), ("session/prompt", "follow")])
        first = await self.call("get", task_id=tid, view="result", turn_id="turn-1")
        completed = await self.completed_turns(tid)
        self.check("AG-03", (before["status"], first["status"], first["stop_reason"], first["ended_at"] is not None,
                             completed),
                   baseline=("running", "running", None, False, ["turn-2"]),
                   repaired=("completed", "completed", "end_turn", True, ["turn-1", "turn-2"]))

    async def completed_turns(self, tid):
        events = (await self.call("events", task_id=tid))["events"]
        return [event["turn_id"] for event in events if event["kind"] == "turn_completed"]

    async def close_after_failure(self, tid):
        try:
            outcome = (await self.control("close", tid))["status"]
        except (OSError, AttributeError) as exc:
            outcome = type(exc).__name__
        return outcome, tid in self.service.sessions, bool(self.store.task(tid)["claims"])

    async def test_ag03_transient_acp_command_artifact_failure(self):
        with self.fail_first_artifact():
            tid = (await self.start("#fake:command"))["task_id"]
            await self.wait_until(lambda: self.store.task(tid)["status"] != "running")
        self.service.files.retry()
        state = self.store.task(tid)
        result = await self.call("get", task_id=tid, view="result")
        completed = await self.completed_turns(tid)
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:command")])
        closed = await self.close_after_failure(tid)
        self.assertFalse(process_running(state["process"]["pid"]))
        self.check("AG-03", (state["status"], result["status"], result["stop_reason"], completed, closed),
                   baseline=("needs_resume", "unknown", None, [], ("OSError", True, True)),
                   repaired=("completed", "completed", "end_turn", ["turn-1"], ("closed", False, False)))
        if "AG-03" in self.repairs:
            artifact = await self.call("get", task_id=tid, view="artifact", artifact_id=result["commands"][0]["artifact_id"])
            self.assertEqual(artifact["content"], "a" * 4500)

    async def headless_exit(self, expected_error):
        tid = (await self.start(engine="headless"))["task_id"]
        session = self.service.sessions.get(tid)
        error = None
        if session:
            done, _ = await asyncio.wait([session.consumer], timeout=8)
            self.assertIn(session.consumer, done)
            if exception := session.consumer.exception():
                error = type(exception).__name__
            self.assertEqual(session.run.wait(timeout=1)["exit_code"], 0)
        self.service.files.retry()
        state = self.store.task(tid)
        self.assertFalse(process_running(state["process"]["pid"]))
        self.assertEqual(self.trace(), [PRINT, ("user", "hello"), {"completed_conversation": state["session_id"]}])
        result = await self.call("get", task_id=tid, view="result")
        completed = await self.completed_turns(tid)
        closed = await self.close_after_failure(tid)
        self.check("AG-03", dict(consumer=error, status=state["status"], alive=state["process"]["alive"],
                                 exit_code=state["process"]["exit_code"], claims=[c["kind"] for c in state["claims"]],
                                 reason=result["stop_reason"], result_artifact="result_artifact" in result,
                                 ended=result["ended_at"] is not None, completed=completed, close=closed),
                   baseline=dict(consumer=expected_error, status="running", alive=True, exit_code=None,
                                 claims=["headless", "turn"], reason=None, result_artifact=False, ended=False,
                                 completed=[], close=(expected_error, True, True)),
                   repaired=dict(consumer=None, status="completed", alive=False, exit_code=0,
                                 claims=[], reason="end_turn", result_artifact=True, ended=True,
                                 completed=["turn-1"], close=("closed", False, False)))
        if "AG-03" in self.repairs:
            artifact = await self.call("get", task_id=tid, view="artifact", artifact_id=result["result_artifact"]["artifact_id"])
            self.assertEqual(json.loads(artifact["content"])["response"], "apple\n")

    async def test_ag03_headless_malformed_usage(self):
        with patch.dict(os.environ, FAKE_AGY_AUDIT_FAULT="bad_usage"):
            await self.headless_exit("AttributeError")

    async def test_ag03_transient_headless_result_artifact_failure(self):
        with self.fail_first_artifact():
            await self.headless_exit("OSError")


def repair_contract():
    """Run the same observations against only the repaired signatures."""
    class Repaired(LifecycleTests):
        repairs = {"AG-01", "AG-02", "AG-03"}

    return unittest.defaultTestLoader.loadTestsFromTestCase(Repaired)
