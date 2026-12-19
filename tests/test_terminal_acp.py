"""ACP shutdown, accounting and settlement at real offline stdio boundaries."""
import asyncio
import os
import sys
from contextlib import AsyncExitStack
from dataclasses import replace
from unittest.mock import patch

from antigravity_local_mcp import acp, engine_acp, lifecycle
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.platforms import process_running
from antigravity_local_mcp.service import Service
from antigravity_local_mcp.store import Store
from tests.audit_lifecycle_helpers import LifecycleHarness
from tests.helpers import key

NEW = ["initialize", "session/new"]
NO_CLOSE = "load,list,resume"


class TerminalACP(LifecycleHarness):
    async def asyncSetUp(self):
        self.files()
        self.resources = AsyncExitStack()
        self.addAsyncCleanup(self.resources.aclose)
        await self.restart()

    async def restart(self):
        await self.resources.aclose()
        self.store = Store(self.config.state_dir)
        self.resources.callback(self.store.close)
        self.service = Service(self.config, self.store)
        self.resources.push_async_callback(self.service.close)

    async def settled(self, tid):
        session = self.service.sessions[tid]
        await self.wait_until(lambda: not session.outstanding)
        task = self.store.task(tid)
        result = self.store.turn(tid, task["turn_id"])
        self.assertIsNotNone(result["ended_at"])
        self.assertEqual(task["turn_status"], result["status"])
        return result

    async def completions(self, tid):
        events = (await self.call("events", task_id=tid))["events"]
        return [e["turn_id"] for e in events if e["kind"] == "turn_completed"]

    def snapshot(self):
        copy = Store(self.root / "snapshot")
        self.addCleanup(copy.close)
        self.store.db.backup(copy.db)
        return copy

    def recovered(self, copy):
        service = Service(self.service.config, copy)
        self.addAsyncCleanup(service.close)
        return service

    async def test_unusable_session_options_do_not_advertise_a_method(self):
        with patch.dict(os.environ, FAKE_AGY_AUDIT_FAULT="bad_session"):
            tid = (await self.start(mode="plan"))["task_id"]
        self.assertEqual((await self.settled(tid))["status"], "completed")
        caps = await self.call("capabilities", task_id=tid)
        self.assertEqual((caps["mode"], caps["model"], caps["tier"]), ("plan", None, None))
        self.assertEqual(caps["available_modes"], [{"id": "plan"}])
        self.assertEqual(caps["available_models"], [])
        self.assertEqual(caps["prompt_capabilities"], {})
        self.assertNotIn("close", caps["session_capabilities"])
        with self.assert_code("invalid_arguments"):
            await self.control("settings", tid, model="unavailable")
        closed = await self.control("close", tid)
        self.assertEqual(closed["shutdown"]["native_close"], "unavailable")
        self.assertEqual(self.trace(), [*NEW, "session/set_mode", ("session/prompt", "hello")])

    async def test_authoritative_reason_survives_unusable_usage_and_duplicate_result(self):
        for fault, prompt, status, reason, usage in (
            ("bad_usage", "#fake:refusal", "refused", "refusal", {}),
            ("mixed_usage", "#fake:truncate", "truncated", "max_tokens", {"inputTokens": 2}),
            ("duplicate", "hello", "completed", "end_turn", None),
        ):
            with self.subTest(fault=fault), patch.dict(os.environ, FAKE_AGY_AUDIT_FAULT=fault):
                offset = len(self.native())
                tid = (await self.start(prompt))["task_id"]
                first = await self.settled(tid)
                self.assertEqual((first["status"], first["stop_reason"]), (status, reason))
                if usage is not None:
                    self.assertEqual(first["usage"], usage)
                if fault == "mixed_usage":
                    self.assertEqual(self.store.task(tid)["context"], {"size": 1048576})
                op = key()
                await self.control("send", tid, prompt="again", request_id=op)
                self.assertEqual((await self.settled(tid))["status"], "completed")
                await self.control("send", tid, prompt="again", request_id=op)
                self.assertEqual(first, self.store.turn(tid, "turn-1"))
                self.assertEqual(await self.completions(tid), ["turn-1", "turn-2"])
                self.assertEqual(self.trace(offset), [*NEW, ("session/prompt", prompt), ("session/prompt", "again")])
                await self.control("close", tid)

    async def test_invalid_terminal_is_unknown_and_incomplete_across_restart(self):
        ids = []
        for fault in ("bad_result", "missing_reason", "bad_reason", "unknown_reason", "local_reason"):
            with self.subTest(fault=fault), patch.dict(os.environ, FAKE_AGY_AUDIT_FAULT=fault):
                tid = (await self.start())["task_id"]
                result = await self.settled(tid)
                self.assertEqual((self.store.task(tid)["status"], result["status"]), ("failed", "unknown"))
                self.assertEqual(result["stop_reason"], "future_stop" if fault == "unknown_reason" else None)
                self.assertEqual(self.store.task(tid)["error"]["code"], "invalid_response")
                self.assertFalse(result["evidence_complete"])
                await self.control("close", tid)
                self.assertFalse(self.store.task(tid)["claims"])
                ids.append((tid, result))
        await self.restart()
        for tid, result in ids:
            self.assertEqual(result, self.store.turn(tid, "turn-1"))
            self.assertEqual(await self.completions(tid), ["turn-1"])
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "hello"), "session/close"] * 5)

    async def test_pending_command_evidence_survives_followup_and_restart(self):
        with patch.object(self.store, "artifact", side_effect=OSError("disk unavailable")) as write:
            tid = (await self.start("#fake:command"))["task_id"]
            first = await self.settled(tid)
            self.assertFalse(first["evidence_complete"])
            digest = first["commands"][0]["artifact_id"]
            with self.assert_code("state_conflict"):
                await self.call("get", task_id=tid, view="artifact", artifact_id=digest)
            await self.control("send", tid, prompt="again")
            self.assertTrue((await self.settled(tid))["evidence_complete"])
            self.assertTrue(write.called)
        self.store.db.execute("UPDATE pending_io SET retry_after=0")
        await self.restart()
        recovered = self.store.turn(tid, "turn-1")
        self.assertEqual((recovered["ended_at"], recovered["stop_reason"]), (first["ended_at"], "end_turn"))
        self.assertTrue(recovered["evidence_complete"])
        page = await self.call("get", task_id=tid, view="artifact", artifact_id=digest)
        self.assertEqual(page["content"], "a" * 4500)
        self.assertEqual(await self.completions(tid), ["turn-1", "turn-2"])
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:command"), ("session/prompt", "again"), "session/close"])

    def buffered_command(self):
        task = lifecycle.new_task(self.store.project(self.work), {}, [])
        tid = task["task_id"]
        task["session_id"] = tid
        session = engine_acp.Session(task, self.service)
        session.outstanding = 1
        session.journal.turn = lifecycle.start_turn(task, "command")
        session.journal.save()
        text = tid * 128
        update = {"sessionUpdate": "tool_call", "toolCallId": "id", "kind": "execute",
                  "status": "completed", "rawOutput": {"output": text, "exit_code": 0}}
        session.message({"method": "session/update", "params": {"sessionId": tid, "update": update}})
        return session, tid, text

    async def test_buffered_command_and_terminal_frames_publish_evidence_after_commit(self):
        # The ACP reader can consume both frames before a scheduled write runs.
        # A caller already waiting to poll can observe completion in that same tick.
        self.service.monitor.cancel()  # Drive periodic maintenance explicitly.
        for blocked in (False, True):
            with self.subTest(blocked=blocked):
                session, tid, text = self.buffered_command()
                artifact = self.store.artifact

                def write(*args):
                    self.assertFalse(self.store.db.in_transaction)
                    saved = self.store.turn(tid, "turn-1")
                    self.assertEqual((saved["status"], saved["evidence_pending"]), ("completed", True))
                    if blocked:
                        raise PermissionError("sharing violation")
                    return artifact(*args)

                with patch.object(self.store, "artifact", side_effect=write) as writes:
                    session.prompt_done({"stopReason": "end_turn"}, None, "turn-1")
                    result = await self.call("get", task_id=tid, view="result")
                    self.assertEqual((result["status"], result["evidence_complete"]), ("completed", not blocked))
                    self.assertEqual(bool(result.get("evidence_pending")), blocked)
                    writes.assert_called_once_with(tid, text)
                    await asyncio.sleep(0)
                    writes.assert_called_once_with(tid, text)
                if blocked:
                    self.service.files.retry(task_id=tid)
                    self.assertTrue(self.store.turn(tid, "turn-1")["evidence_complete"])
                digest = result["commands"][0]["artifact_id"]
                page = await self.call("get", task_id=tid, view="artifact", artifact_id=digest)
                self.assertEqual(page["content"], text)
                self.assertEqual(await self.completions(tid), ["turn-1"])

    async def test_buffered_command_ack_failure_leaves_the_scheduled_retry(self):
        self.service.monitor.cancel()
        session, tid, text = self.buffered_command()
        self.store.db.execute("""CREATE TEMP TRIGGER hold_ack BEFORE DELETE ON pending_io
            WHEN OLD.kind GLOB 'artifact:*' BEGIN SELECT RAISE(ABORT, 'ack unavailable'); END""")
        session.prompt_done({"stopReason": "end_turn"}, None, "turn-1")
        result = self.store.turn(tid, "turn-1")
        self.assertEqual((result["status"], result["evidence_complete"]), ("completed", False))
        self.assertTrue(result["evidence_pending"])
        self.assertEqual(self.store.artifact_path(tid, result["commands"][0]["artifact_id"]).read_bytes(), text.encode())
        self.store.db.execute("DROP TRIGGER hold_ack")
        await asyncio.sleep(0)
        self.assertTrue(self.store.turn(tid, "turn-1")["evidence_complete"])
        self.assertEqual(await self.completions(tid), ["turn-1"])

    async def check_close(self, outcome):
        async with self.task_with_helper() as (tid, alive):
            await self.settled(tid)
            op = key()
            with patch.object(engine_acp, "CLOSE_TIMEOUT", 0.25):
                result = await self.control("close", tid, request_id=op)
            self.assertEqual(result["status"], "closed")
            self.assertFalse(alive())
            self.assertNotIn(tid, self.service.sessions)
            state = self.store.task(tid)
            self.assertEqual(state["claims"], [])
            receipt = result["shutdown"]
            self.assertEqual(receipt, state["process"]["shutdown"])
            self.assertEqual(receipt["native_close"], outcome)
            self.assertTrue(receipt["cleanup_confirmed"] and receipt["uncertain"])
            self.assertFalse(receipt["native_acknowledged"])
            self.assertEqual(receipt["method"], "windows_job" if sys.platform == "win32" else "posix_process_group")
            await self.restart()
            self.assertEqual(await self.control("close", tid, request_id=op), result)
            expected = [*NEW, ("session/prompt", "#fake:subagent")]
            if outcome != "unavailable":
                expected.append("session/close")
            self.assertEqual(self.trace(), expected)

    @patch.dict(os.environ, FAKE_AGY_CAPS=NO_CLOSE)
    async def test_missing_close_still_stops_independent_helper(self):
        await self.check_close("unavailable")

    @patch.dict(os.environ, FAKE_AGY_AUDIT_CLOSE="timeout")
    async def test_close_timeout_is_visible_after_local_cleanup(self):
        await self.check_close("native_timeout")

    @patch.dict(os.environ, FAKE_AGY_AUDIT_CLOSE="refuse")
    async def test_close_refusal_is_visible_after_local_cleanup(self):
        await self.check_close("native_rejected")

    @patch.dict(os.environ, FAKE_AGY_AUDIT_CLOSE="disconnect")
    async def test_missing_ack_is_visible_after_local_cleanup(self):
        await self.check_close("transport_unavailable")

    @patch.dict(os.environ, FAKE_AGY_CAPS=NO_CLOSE)
    async def test_lru_and_idle_close_without_native_method(self):
        self.service.config = replace(self.config, max_live_sessions=1, idle_close_minutes=0)
        async with self.task_with_helper() as (tid, alive):
            await self.settled(tid)
            await self.control("send", tid, prompt="#fake:kill_all")
            await self.settled(tid)
            self.assertTrue(alive())
            self.service.sessions[tid].task["last_activity"] -= 61
            replacement = (await self.start("next"))["task_id"]
            self.assertFalse(alive())
            self.assertEqual(self.store.task(tid)["status"], "closed")
            await self.settled(replacement)
            self.service.config = replace(self.service.config, idle_close_minutes=1)
            self.service.sessions[replacement].task["last_activity"] -= 61
            await self.wait_until(lambda: not self.service.sessions)
            self.assertEqual(self.store.task(replacement)["status"], "closed")
            self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:subagent"), ("session/prompt", "#fake:kill_all"),
                                            *NEW, ("session/prompt", "next")])

    async def test_broker_stop_confirms_cleanup_before_releasing_claims(self):
        async with self.task_with_helper() as (tid, alive):
            await self.settled(tid)
            await self.restart()
            self.assertFalse(alive())
            task = self.store.task(tid)
            self.assertEqual(task["claims"], [])
            receipt = task["process"]["shutdown"]
            self.assertTrue(receipt["native_acknowledged"] and receipt["cleanup_confirmed"])
            self.assertFalse(receipt["uncertain"])
            self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:subagent"), "session/close"])

    @patch.dict(os.environ, FAKE_AGY_CAPS=NO_CLOSE)
    async def test_unacknowledged_close_cancels_only_once_and_forget_is_minimal(self):
        task, request = await self.pending("#fake:permission")
        tid = task["task_id"]
        await self.control("close", tid)
        turn = self.store.turn(tid, "turn-1")
        self.assertEqual(turn["status"], "cancelled")
        self.assertFalse(turn["evidence_complete"])
        self.assertEqual(await self.completions(tid), ["turn-1"])
        self.assertEqual(self.store.one("SELECT data FROM requests WHERE id=?", request["request_id"])["status"], "cancelled")
        self.assertIn({"outcome": {"outcome": "cancelled"}}, [item.get("result") for item in self.native()])
        tid = (await self.start())["task_id"]
        await self.settled(tid)
        self.assertEqual(await self.control("close", tid, action="forget"), {"task_id": tid, "forgotten": True})
        self.assertNotIn("session/close", self.trace())

    async def test_root_exit_without_cleanup_retains_workspace_and_retry_control(self):
        self.service.config = replace(self.config, max_live_sessions=1)
        async with self.task_with_helper() as (tid, alive):
            await self.settled(tid)
            session = self.service.sessions[tid]
            entered, release = asyncio.Event(), asyncio.Event()
            async def fail_cleanup(*args, **kwargs):
                entered.set()
                await release.wait()
                raise OSError("synthetic cleanup failure")

            op = key()
            with patch.object(acp, "terminate_tree", fail_cleanup):
                close = asyncio.create_task(self.control("close", tid, request_id=op))
                try:
                    await asyncio.wait_for(entered.wait(), 8)
                    self.assertIsNotNone(session.peer.process.returncode)
                    self.assertTrue(alive())
                    pending = self.store.task(tid)
                    self.assertIn("cleanup", [claim["kind"] for claim in pending["claims"]])
                    self.assertTrue(pending["process"]["shutdown"]["native_acknowledged"])
                    self.assertFalse(pending["process"]["shutdown"]["cleanup_confirmed"])
                    with self.assert_code("workspace_busy"):
                        await self.start()
                finally:
                    release.set()
                with self.assertRaises(BridgeError) as error:
                    await close
            self.assertTrue(error.exception.uncertain)
            self.assertFalse(error.exception.extra["shutdown"]["cleanup_confirmed"])
            self.assertFalse(self.store.task(tid)["process"]["alive"])
            self.assertIs(self.service.sessions[tid], session)
            with self.assert_code("operation_uncertain"):
                await self.control("close", tid, request_id=op)
            other = self.root / "other"
            other.mkdir()
            with self.assert_code("too_many_tasks"):
                await self.start(workdir=str(other))

            copy = self.snapshot()
            recovered = self.recovered(copy)
            self.assertEqual([t["task_id"] for t in recovered.live_orphans()], [tid])
            for tool in ("agy_close", "agy_resume"):
                with self.assert_code("state_conflict"):
                    await recovered.call(tool, {"task_id": tid, "request_id": key()})
            self.assertTrue(alive())
            receipt = await self.control("close", tid)
            self.assertTrue(receipt["shutdown"]["cleanup_confirmed"])
            self.assertFalse(alive())
            prior = await recovered.call("agy_close", {"task_id": tid, "request_id": key()})
            self.assertTrue(prior["shutdown"]["cleanup_confirmed"])
            self.assertFalse(copy.task(tid)["claims"])
            self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:subagent"), "session/close"])

    async def test_restart_between_unsolicited_root_exit_and_tree_cleanup(self):
        self.service.config = replace(self.config, max_live_sessions=1)
        async with self.task_with_helper() as (tid, alive):
            first = await self.settled(tid)
            peer = self.service.sessions[tid].peer
            entered, release = asyncio.Event(), asyncio.Event()
            terminate = acp.terminate_tree

            async def pause_cleanup(*args, **kwargs):
                entered.set()
                await release.wait()
                await terminate(*args, **kwargs)

            with patch.object(acp, "terminate_tree", pause_cleanup):
                try:
                    peer.process.stdin.close()
                    await asyncio.wait_for(entered.wait(), 8)
                    self.assertEqual(peer.process.returncode, 0)
                    before = self.store.task(tid)
                    self.assertTrue(before["process"]["alive"])
                    self.assertNotIn("cleanup_pending", before["process"])
                    self.assertEqual(before["process"]["cleanup_method"], peer.cleanup_method)
                    copy = self.snapshot()
                    recovered = self.recovered(copy)
                    self.assertEqual([item["task_id"] for item in recovered.live_orphans()], [tid])
                    public = await recovered.call("agy_get", {"task_id": tid})
                    self.assertNotIn("_process_job", public)
                    if before.get("_process_job"):
                        self.assertNotIn(before["_process_job"], str(public))
                    for name in ("agy_close", "agy_resume"):
                        with self.assert_code("state_conflict"):
                            await recovered.call(name, {"task_id": tid, "request_id": key()})
                    for folder, code in ((self.work, "workspace_busy"), (self.history, "too_many_tasks")):
                        with self.assert_code(code):
                            await recovered.call("agy_start", {"workdir": str(folder), "prompt": "blocked", "request_id": key()})
                    self.assertTrue(copy.task(tid)["claims"])
                    self.assertTrue(alive())
                finally:
                    release.set()
                    await asyncio.wait_for(asyncio.shield(peer.finished), 10)
            self.assertFalse(alive())
            self.assertFalse(recovered.live_orphans())
            receipt = await recovered.call("agy_close", {"task_id": tid, "request_id": key()})
            self.assertEqual(receipt["status"], "closed")
            self.assertTrue(receipt["shutdown"]["cleanup_confirmed"])
            self.assertFalse(copy.task(tid)["claims"])
            self.assertEqual(first, copy.turn(tid, "turn-1"))
            next_task = await recovered.call("agy_start", {"workdir": str(self.work), "prompt": "next", "request_id": key()})
            async with asyncio.timeout(8), recovered.condition:
                await recovered.condition.wait_for(lambda: copy.task(next_task["task_id"])["status"] == "completed")
            self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:subagent"), *NEW, ("session/prompt", "next")])

    async def test_restart_after_healthy_root_disappears_without_helpers(self):
        tid = (await self.start())["task_id"]
        turn = await self.settled(tid)
        copy = self.snapshot()
        await self.service.sessions[tid].peer.close()
        recovered = self.recovered(copy)
        self.assertFalse(recovered.live_orphans())
        result = await recovered.call("agy_resume", {"task_id": tid, "request_id": key()})
        self.assertEqual((result["status"], result["turn_status"]), ("idle", "completed"))
        self.assertEqual(copy.turn(tid, "turn-1"), turn)
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "hello"), "initialize", "session/resume"])

    async def test_recovery_uses_only_a_private_job_query_and_refuses_unknown_liveness(self):
        tid = (await self.start())["task_id"]
        await self.settled(tid)
        copy = self.snapshot()
        await self.control("close", tid)
        task = copy.task(tid)
        task["process"]["cleanup_method"] = "windows_job"
        task["_process_job"] = "synthetic private job name"
        copy.save_task(task)
        with patch("antigravity_local_mcp.platforms.job_running", return_value=True) as query:
            recovered = self.recovered(copy)
            public = await recovered.call("agy_get", {"task_id": tid})
            self.assertNotIn(task["_process_job"], str(public))
            for failure in (None, OSError("unavailable")):
                query.side_effect = failure
                self.assertEqual(len(recovered.live_orphans()), 1)
                with self.assert_code("state_conflict"):
                    await recovered.call("agy_resume", {"task_id": tid, "request_id": key()})
                self.assertTrue(copy.task(tid)["claims"])
            query.side_effect, query.return_value = None, False
            receipt = await recovered.call("agy_resume", {"task_id": tid, "request_id": key()})
            self.assertEqual(receipt["turn_status"], "completed")
            query.assert_called_with(task["_process_job"])
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "hello"), "session/close", "initialize", "session/resume"])

    async def test_late_exit_after_failed_local_close_finishes_once(self):
        tid = (await self.start("#fake:steer-wait"))["task_id"]
        session = self.service.sessions[tid]
        with patch.object(session.peer, "close", side_effect=OSError("synthetic local failure")), self.assert_code("transport_unavailable"):
            await self.control("close", tid)
        lost = self.store.task(tid)
        self.assertEqual(lost["status"], "uncertain")
        self.assertTrue(lost["claims"] and process_running(lost["process"]["pid"]))
        await session.peer.close()
        self.assertNotIn(tid, self.service.sessions)
        self.assertFalse(self.store.task(tid)["claims"])
        self.assertEqual(await self.completions(tid), ["turn-1"])
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "#fake:steer-wait"), "session/close"])

    async def test_failed_startup_rollback_retains_new_process_until_verified(self):
        with patch.dict(os.environ, FAKE_AGY_AUTH="missing"), patch.object(acp.Peer, "close", side_effect=OSError("busy")):
            with self.assertRaises(BridgeError) as error:
                await self.start()
        tid = error.exception.ids["task_id"]
        task = self.store.task(tid)
        self.assertTrue(error.exception.uncertain)
        self.assertTrue(process_running(task["process"]["pid"]))
        with self.assert_code("workspace_busy"):
            await self.start()
        await self.control("close", tid)
        self.assertFalse(process_running(task["process"]["pid"]))
        self.assertEqual(self.trace(), NEW)
        await self.settled((await self.start())["task_id"])

    async def test_failed_resume_and_import_rollback_retain_new_process(self):
        tid = (await self.start())["task_id"]
        prior = await self.settled(tid)
        await self.control("close", tid)
        for action in ("resume", "import"):
            with self.subTest(action=action):
                with (patch.dict(os.environ, FAKE_AGY_CAPS="load,list"), patch.object(acp.Peer, "close", side_effect=OSError("busy")),
                      self.assertRaises(BridgeError) as error):
                    if action == "resume":
                        await self.control("resume", tid)
                    else:
                        await self.call("sessions", workdir=str(self.work), action="import", session_id="absent",
                                        confirm_not_open=True, request_id=key())
                failed = error.exception.ids["task_id"]
                self.assertEqual(failed == tid, action == "resume")
                current = self.store.task(failed)
                self.assertEqual(current["status"], "uncertain")
                self.assertTrue(current["claims"])
                pid = current["process"]["pid"]
                self.assertTrue(process_running(pid))
                await self.control("close", failed, action="forget" if action == "import" else "close")
                self.assertFalse(process_running(pid))
                self.assertNotIn(failed, self.service.sessions)
        self.assertEqual(prior, self.store.turn(tid, "turn-1"))
        self.assertEqual(self.trace(), [*NEW, ("session/prompt", "hello"), "session/close", "initialize", "initialize", "session/list"])
