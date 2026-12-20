"""AG-03. Inject broker-side faults around the recorded offline CLI fixtures."""
import asyncio
import hashlib
import json
import os
import sqlite3
import stat
import sys
import threading
import unittest
from contextlib import AsyncExitStack, closing, contextmanager, nullcontext
from unittest.mock import patch

from antigravity_local_mcp import headless, lifecycle as life, store
from antigravity_local_mcp.engine_headless import PrintSession
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.platforms import process_running
from antigravity_local_mcp.security import json_text, private_dir, private_file
from antigravity_local_mcp.service import Service
from antigravity_local_mcp.store import Store
from tests.audit_lifecycle_helpers import LifecycleHarness
from tests.helpers import Files, key


@contextmanager
def terminal_fields(**fields):
    """Corrupt only the input to the bridge parser, never the CLI simulation."""
    parse = headless.StreamParser._event

    def inject(parser, record):
        if record.get("event") == "result":
            record["result"].update(fields)
        return parse(parser, record)

    with patch.object(headless.StreamParser, "_event", inject):
        yield


class TerminalEvidence(LifecycleHarness):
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

    async def ended(self, tid, turn="turn-1"):
        await self.wait_until(lambda: self.store.task(tid)["turn_id"] == turn and
                              self.store.turn(tid, turn)["ended_at"] is not None)
        return await self.call("get", task_id=tid, view="result", turn_id=turn)

    async def check_exit(self, tid, turn="turn-1"):
        state = self.store.task(tid)
        self.assertFalse(state["claims"])
        self.assertFalse(state["process"]["alive"])
        self.assertEqual(state["process"]["exit_code"], 0)
        self.assertNotIn(tid, self.service.sessions)
        events = (await self.call("events", task_id=tid))["events"]
        kinds = [row["kind"] for row in events if row["turn_id"] == turn]
        self.assertEqual(kinds.count("turn_completed"), 1)
        self.assertEqual(kinds.count("process_exited"), 1)

    async def launch_snapshot(self, *, follow):
        if follow:
            tid = (await self.start("first", engine="headless"))["task_id"]
            await self.ended(tid)
            previous = self.store.task(tid)["process"]
            self.assertIsNotNone(previous["pid"])
            method, args = "agy_send", {"task_id": tid, "prompt": "second", "request_id": key()}
            turn = "turn-2"
        else:
            method, args = "agy_start", {"workdir": str(self.work), "engine": "headless",
                                         "prompt": "first", "request_id": key()}
            turn = "turn-1"
        calls = self.native()
        loop, entered, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

        def fail_before_pid(run):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(15):
                raise RuntimeError("Snapshot gate timed out")
            raise OSError("Synthetic process creation failure")

        with patch.object(headless.HeadlessRun, "start", fail_before_pid):
            operation = asyncio.create_task(self.service.call(method, args))
            try:
                await asyncio.wait_for(entered.wait(), 8)
                task = self.store.tasks(1)[0]
                tid = task["task_id"]
                self.assertEqual((task["status"], task["turn_id"], task["turn_status"]), ("starting", turn, "running"))
                self.assertEqual([c["kind"] for c in task["claims"]], ["turn"])
                self.assertIsNone(task["process"]["pid"])
                self.assertIsNone(task.get("previous_pid"))
                for version in (3, 4):
                    with self.subTest(version=version):
                        path = self.root / f"launch-v{version}"
                        with closing(Store(path)) as snapshot:
                            self.store.db.backup(snapshot.db)
                            if version == 3:
                                old = snapshot.task(tid)
                                old.update(status="running", claims=[])
                                if follow:
                                    old["process"] = {k: previous[k] for k in
                                                      ("pid", "alive", "started_at", "exit_code", "start_identity")}
                                snapshot.save_task(old)
                                snapshot.db.execute("DROP INDEX pending_io_due")
                                snapshot.db.execute("PRAGMA user_version=3")
                        with closing(Store(path)) as db, patch("antigravity_local_mcp.service.process_running") as probe:
                            recovered = Service(self.config, db)
                            try:
                                lost = db.task(tid)
                                self.assertEqual((lost["status"], lost["turn_status"]), ("needs_resume", "unknown"))
                                self.assertIsNone(lost["previous_pid"])
                                self.assertIsNone(lost["process"]["pid"])
                                self.assertTrue(lost["claims"])
                                ended = db.turn(tid, turn)
                                self.assertIsNotNone(ended["ended_at"])
                                self.assertFalse(ended["evidence_complete"])
                                with self.assert_code("operation_uncertain"):
                                    await recovered.call(method, args)
                                with self.assert_code("state_conflict"):
                                    await recovered.call("agy_send", {"task_id": tid, "prompt": "new", "request_id": key()})
                                await recovered.call("agy_close", {"task_id": tid, "request_id": key()})
                                self.assertFalse(db.task(tid)["claims"])
                                self.assertEqual(db.turn(tid, turn), ended)
                                recovered.recover()
                                events = [e for e in db.events(0, [tid], 100, False)[0] if e["turn_id"] == turn]
                                self.assertEqual([e["kind"] for e in events].count("turn_completed"), 1)
                                probe.assert_not_called()
                            finally:
                                await recovered.close()
            finally:
                release.set()
                with self.assert_code("transport_unavailable"):
                    await operation
        self.assertNotIn(tid, self.service.sessions)
        self.assertFalse(self.store.task(tid)["claims"])
        self.assertEqual(self.store.turn(tid, turn)["status"], "failed")
        if not follow:
            calls.append({"argv": ["--version"], "cwd": str(self.config.state_dir / "scratch")})
        self.assertEqual(calls, self.native())

    async def test_first_launch_snapshot_before_pid_publication(self):
        await self.launch_snapshot(follow=False)

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_followup_snapshot_before_pid_publication(self):
        await self.launch_snapshot(follow=True)

    async def cancel_held_launch(self, *, follow, failed_cleanup=False):
        args = {"prompt": "must not be sent", "request_id": key()}
        if follow:
            tid = (await self.start("first", engine="headless"))["task_id"]
            await self.ended(tid)
            method = "agy_send"
            args["task_id"] = tid
        else:
            method = "agy_start"
            args.update(workdir=str(self.work), engine="headless")
        loop, entered, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()
        start = headless.HeadlessRun.start

        def held(run):
            pid = start(run)
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(10):
                raise RuntimeError("Launch gate timed out")
            return pid

        proof = patch.object(headless.HeadlessRun, "_verify_tree", side_effect=OSError("busy"))
        with patch.object(headless.HeadlessRun, "start", held), proof if failed_cleanup else nullcontext():
            operation = asyncio.create_task(self.service.call(method, args))
            try:
                await asyncio.wait_for(entered.wait(), 8)
                tid = self.store.tasks(1)[0]["task_id"]
                session = self.service.sessions[tid]
                run = session.run
                self.assertTrue(run.owns_process(run.pid))
                self.assertTrue(self.store.task(tid)["claims"])
                # First launches have an independent service job. Follow-ups
                # run directly in the caller's task.
                target = operation if follow else next(iter(self.service.jobs))
                target.cancel()
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(operation, 8)
        self.assertFalse(run.owns_process(run.pid))
        self.assertFalse(process_running(run.pid))
        self.assertFalse(any(t.is_alive() for t in run._threads))
        self.assertEqual(session.outstanding, 0)
        self.assertNotIn(tid, self.service.reserved)
        task = self.store.task(tid)
        self.assertEqual(task["process"]["pid"], run.pid)
        self.assertEqual(task["process"]["exit_code"], run.exit_code)
        self.assertFalse(task["process"]["alive"])
        turn = self.store.turn(tid, task["turn_id"])
        self.assertEqual((turn["status"], turn["stop_reason"], turn["evidence_complete"]), ("cancelled", "cancelled", False))
        self.assertIsNotNone(turn["ended_at"])
        self.assertEqual(task["turn_status"], "cancelled")
        with self.assert_code("operation_uncertain"):
            await self.service.call(method, args)
        if failed_cleanup:
            self.assertTrue(task["process"]["cleanup_pending"])
            self.assertEqual(task["status"], "uncertain")
            self.assertTrue(task["claims"])
            self.assertIs(self.service.sessions[tid], session)
            with self.assert_code("workspace_busy"):
                await self.start("overlap")
        else:
            self.assertEqual(task["status"], "interrupted")
            self.assertFalse(task["claims"])
            self.assertNotIn(tid, self.service.sessions)
        self.assertEqual((await self.control("close", tid))["status"], "closed")
        self.assertTrue(run.cleanup_confirmed)
        self.assertNotIn(tid, self.service.sessions)
        self.assertFalse(self.store.task(tid)["claims"])
        self.assertEqual(self.store.turn(tid, task["turn_id"]), turn)
        events = (await self.call("events", task_id=tid))["events"]
        kinds = [e["kind"] for e in events if e["turn_id"] == turn["turn_id"]]
        for kind in ("turn_completed", "process_started", "process_exited"):
            self.assertEqual(kinds.count(kind), 1, kind)
        self.assertEqual([r["message"]["content"] for r in self.native() if r.get("event") == "user"],
                         ["first"] if follow else [])

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_cancel_followup_after_spawn_before_pid_commit(self):
        await self.cancel_held_launch(follow=True)

    async def test_cancel_first_launch_job_after_spawn_before_pid_commit(self):
        await self.cancel_held_launch(follow=False)

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_cancelled_followup_keeps_unconfirmed_cleanup_until_explicit_close(self):
        await self.cancel_held_launch(follow=True, failed_cleanup=True)

    @contextmanager
    def reject_pid_commit(self):
        save = self.store.save_task
        observed = []
        denied = False

        def deny_once(operation, name, *_):
            nonlocal denied
            if not denied and operation == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
                denied = True
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def intercept(task):
            save(task)
            if not observed and task["status"] == "running" and task["process"]["alive"]:
                observed.append(self.service.sessions[task["task_id"]])
                self.store.db.set_authorizer(deny_once)

        try:
            with patch.object(self.store, "save_task", intercept):
                yield observed
        finally:
            self.store.db.set_authorizer(None)
        self.assertTrue(denied)
        self.assertFalse(self.store.db.in_transaction)

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_pid_commit_failure_discards_held_input_and_reaps_first_and_later_processes(self):
        for follow in (False, True):
            with self.subTest(follow=follow):
                if follow:
                    tid = (await self.start("first", engine="headless"))["task_id"]
                    await self.ended(tid)
                with self.reject_pid_commit() as sessions, self.assert_code("transport_unavailable"):
                    if follow:
                        await self.control("send", tid, prompt="never accepted")
                    else:
                        await self.start("never accepted", engine="headless")
                session, = sessions
                run, tid = session.run, session.task["task_id"]
                self.assertFalse(process_running(run.pid))
                self.assertTrue(run.cleanup_confirmed)
                self.assertFalse(any(thread.is_alive() for thread in run._threads))
                self.assertNotIn(tid, self.service.sessions)
                task = self.store.task(tid)
                self.assertFalse(task["claims"])
                self.assertFalse(task["process"]["alive"])
                self.assertEqual(task["process"]["exit_code"], run.exit_code)
                self.assertEqual(task["turn_status"], "failed")
                events = (await self.call("events", task_id=tid))["events"]
                kinds = [e["kind"] for e in events if e["turn_id"] == task["turn_id"]]
                for kind in ("turn_started", "process_started", "turn_completed", "process_exited"):
                    self.assertEqual(kinds.count(kind), 1, kind)
        self.assertEqual([r["message"]["content"] for r in self.native() if r.get("event") == "user"], ["first"])

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_failed_followup_keeps_partial_launch_until_cleanup_is_verified(self):
        tid = (await self.start("first", engine="headless"))["task_id"]
        await self.ended(tid)
        with self.reject_pid_commit(), patch.object(headless.HeadlessRun, "_verify_tree", side_effect=OSError("busy")):
            with self.assertRaises(BridgeError) as failed:
                await self.control("send", tid, prompt="never accepted")
            self.assertTrue(failed.exception.uncertain)
            self.assertIn(tid, self.service.sessions)
            self.assertTrue(self.store.task(tid)["process"]["cleanup_pending"])
            self.assertTrue(self.store.task(tid)["claims"])
        closed = await self.control("close", tid)
        self.assertTrue(closed["shutdown"]["cleanup_confirmed"])
        self.assertNotIn(tid, self.service.sessions)
        self.assertFalse(self.store.task(tid)["claims"])
        self.assertEqual([r["message"]["content"] for r in self.native() if r.get("event") == "user"], ["first"])

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_waiter_thread_start_failure_observes_the_same_print_run(self):
        start = threading.Thread.start
        failures = []

        def refuse_waiter(thread):
            if thread.name.startswith("agy-wait-"):
                failures.append(thread.name)
                raise RuntimeError("Synthetic thread creation failure")
            return start(thread)

        with patch.object(threading.Thread, "start", refuse_waiter):
            tid = (await self.start("first", engine="headless"))["task_id"]
            self.assertEqual((await self.ended(tid))["status"], "completed")
            await self.check_exit(tid)
            await self.control("send", tid, prompt="second")
            self.assertEqual((await self.ended(tid, "turn-2"))["status"], "completed")
            await self.check_exit(tid, "turn-2")
        self.assertEqual(len(failures), 2)
        self.assertEqual([r["message"]["content"] for r in self.native() if r.get("event") == "user"], ["first", "second"])
        self.assertEqual((await self.control("close", tid))["status"], "closed")

    async def test_unconfirmed_cleanup_retains_slot_and_authoritative_turn_until_close(self):
        with patch.object(headless.HeadlessRun, "_verify_tree", side_effect=OSError("synthetic proof failure")):
            tid = (await self.start(engine="headless"))["task_id"]
            result = await self.ended(tid)
            self.assertEqual((result["status"], result["stop_reason"]), ("completed", "end_turn"))
            pending = self.store.task(tid)
            self.assertEqual((pending["status"], pending["process"]["exit_code"]), ("uncertain", 0))
            self.assertFalse(pending["process"]["alive"])
            self.assertTrue(pending["process"]["cleanup_pending"])
            self.assertIn("cleanup", [claim["kind"] for claim in pending["claims"]])
            self.assertEqual(self.service.sessions[tid].outstanding, 0)
            with self.assert_code("workspace_busy"):
                await self.start("other")
            with self.assert_code("state_conflict"):
                await self.control("send", tid, prompt="next")
            with self.assertRaises(BridgeError) as blocked:
                await self.control("close", tid)
            self.assertTrue(blocked.exception.uncertain)
            self.assertIn("synthetic proof failure", blocked.exception.message)
            self.assertFalse(blocked.exception.extra["shutdown"]["cleanup_confirmed"])
            self.assertIn(tid, self.service.sessions)
        closed = await self.control("close", tid)
        self.assertEqual(closed["status"], "closed")
        self.assertTrue(closed["shutdown"]["cleanup_confirmed"])
        self.assertEqual(self.store.turn(tid, "turn-1")["ended_at"], result["ended_at"])
        await self.check_exit(tid)
        self.assertEqual(sum(row.get("event") == "user" for row in self.native()), 1)

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_optional_accounting_and_immediate_followup(self):
        for usage, expected in ((None, {}), ([], {}), ("bad", {}),
                                ({"input_tokens": 7, "bad": True, "negative": -2, "other": [], "huge": 10**400},
                                 {"input_tokens": 7}),
                                ({"input_tokens": 8, "invalid": float("inf")}, {"input_tokens": 8})):
            with self.subTest(usage=usage):
                with terminal_fields(usage=usage, duration_seconds=[], num_turns="wrong"):
                    launch = await self.start(engine="headless")
                    tid = launch["task_id"]
                    first = await self.ended(tid)
                self.assertEqual((first["status"], first["stop_reason"], first["usage"]),
                                 ("completed", "end_turn", expected))
                self.assertEqual(first["evidence_complete"], "result_artifact" in first)
                self.assertNotIn("duration_seconds", first)
                self.assertNotIn("num_turns", first)
                await self.check_exit(tid)
                follow = dict(prompt="next", expected_turn_id="turn-1", request_id=key())
                receipt = await self.control("send", tid, **follow)
                self.assertEqual(receipt, await self.control("send", tid, **follow))
                second = await self.ended(tid, "turn-2")
                self.assertEqual(second["usage"]["input_tokens"], 17794 - expected.get("input_tokens", 0))
                self.assertEqual(self.store.task(tid)["usage"]["cumulative"]["input_tokens"], 17794)
                await self.check_exit(tid, "turn-2")
                self.assertEqual(self.store.turn(tid, "turn-1")["ended_at"], first["ended_at"])
        self.assertEqual([row["message"]["content"] for row in self.native() if row.get("event") == "user"],
                         ["hello", "next"] * 5)

    async def test_unknown_essential_result_never_reports_success(self):
        for fields in ({"status": "FUTURE"}, {"status": None}, {"status": {}}, {"response": []},
                       {"finished_reason": "unexpected"}, {"finished_reason": {}}, {"finished_reason": None}):
            with self.subTest(fields=fields):
                with terminal_fields(**fields):
                    tid = (await self.start(engine="headless"))["task_id"]
                    result = await self.ended(tid)
                await self.check_exit(tid)
                self.assertEqual((result["status"], result["evidence_complete"]), ("unknown", False))
                self.assertEqual(self.store.task(tid)["error"]["code"], "invalid_response")
                self.assertNotEqual(result["stop_reason"], "end_turn")
                self.assertEqual((await self.control("close", tid))["status"], "closed")

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_multiple_pending_blobs_recover_on_restart_without_repeating_work(self):
        observations = []
        reader = Store(self.config.state_dir)
        self.addCleanup(reader.close)

        def unavailable(tid, content):
            task = reader.task(tid)
            observations.append((self.store.db.in_transaction, task["status"], task["process"]["alive"],
                                 reader.turn(tid, "turn-1")["evidence_complete"]))
            raise PermissionError("synthetic file lock")

        with patch.object(self.store, "artifact", side_effect=unavailable):
            tid = (await self.start("#fake:tool #fake:long-output", engine="headless"))["task_id"]
            result = await self.ended(tid)
            await self.check_exit(tid)
            self.assertTrue(result["evidence_pending"])
            self.assertFalse(result["evidence_complete"])
            self.assertFalse(result["evidence_lost"])
            self.assertGreaterEqual(len(observations), 2)
            self.assertEqual(set(observations), {(False, "completed", False, False)})
            command = result["commands"][0]
            self.assertNotIn("exact-output", str(result))
            with self.assertRaises(BridgeError) as raised:
                await self.call("get", task_id=tid, view="artifact", artifact_id=command["artifact_id"])
            self.assertEqual((raised.exception.code, raised.exception.retryable), ("state_conflict", True))
            self.service.files.retry()
            self.assertEqual(self.store.db.execute("SELECT count(*) FROM pending_io").fetchone()[0], 2)
            self.store.db.execute("UPDATE pending_io SET retry_after=1e20")
        await self.control("send", tid, prompt="next")
        second = await self.ended(tid, "turn-2")
        self.assertTrue(second["evidence_complete"])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM pending_io").fetchone()[0], 2)
        self.store.db.execute("UPDATE pending_io SET retry_after=0")
        before = self.native()
        await self.restart()
        self.service.files.retry()
        recovered = await self.call("get", task_id=tid, view="result", turn_id="turn-1")
        self.assertTrue(recovered["evidence_complete"])
        self.assertNotIn("evidence_pending", recovered)
        self.assertEqual(recovered["ended_at"], result["ended_at"])
        self.assertEqual(recovered["result_artifact"], result["result_artifact"])
        self.assertEqual(recovered["commands"], result["commands"])
        for info in (command, recovered["result_artifact"]):
            page = await self.call("get", task_id=tid, view="artifact", artifact_id=info["artifact_id"])
            self.assertEqual(hashlib.sha256(page["content"].encode()).hexdigest(), info["sha256"])
            if info is command:
                self.assertIn("password = exact-output", page["content"])
            else:
                self.assertEqual(json.loads(page["content"])["response"], "apple\n")
        self.assertFalse(self.store.db.execute("SELECT 1 FROM pending_io").fetchone())
        self.assertEqual(before, self.native())
        await self.check_exit(tid)
        await self.check_exit(tid, "turn-2")
        events = (await self.call("events", task_id=tid))["events"]
        self.assertNotIn("exact-output", str(events))
        self.assertEqual(sum(row["data"].get("code") == "artifact_write_pending" for row in events), 2)

    async def test_acp_recovery_survives_a_live_journal_save(self):
        with patch.object(self.store, "artifact", side_effect=OSError("busy")):
            tid = (await self.start("#fake:command #fake:edit"))["task_id"]
            first = await self.ended(tid)
            self.assertTrue(first["evidence_pending"])
            self.assertFalse(first["evidence_complete"])
        self.store.db.execute("UPDATE pending_io SET retry_after=0")
        self.service.files.retry()
        self.service.sessions[tid].journal.save()
        saved = self.store.turn(tid, "turn-1")
        self.assertTrue(saved["evidence_complete"])
        self.assertNotIn("evidence_pending", saved)
        for info in (first["commands"][0], first["files"][0]):
            content = (await self.call("get", task_id=tid, view="artifact", artifact_id=info["artifact_id"]))["content"]
            self.assertEqual(hashlib.sha256(content.encode()).hexdigest(), info["artifact_id"])
        self.assertEqual((await self.control("close", tid))["status"], "closed")
        await self.restart()
        self.assertEqual(saved, self.store.turn(tid, "turn-1"))

    async def test_restart_before_exit_releases_held_evidence_but_keeps_live_claim(self):
        tid = (await self.start("#fake:slow=30", engine="headless"))["task_id"]
        output = "Ω" * 4096
        await self.service.sessions[tid].queue.put(("event", {
            "kind": "tool_finished", "step_index": 2, "tool_name": "run_command",
            "tool_info": {"parameters": {"CommandLine": "echo headless"}, "output": output}}))
        await self.wait_until(lambda: self.store.turn(tid, "turn-1").get("evidence_pending"))
        self.service.files.retry()
        self.assertIsNone(self.store.db.execute("SELECT retry_after FROM pending_io").fetchone()[0])
        snapshot = Store(self.root / "restarted")
        self.addCleanup(snapshot.close)
        self.store.db.backup(snapshot.db)
        recovered = Service(self.config, snapshot)
        self.addAsyncCleanup(recovered.close)
        self.assertTrue(snapshot.task(tid)["claims"])
        result = snapshot.turn(tid, "turn-1")
        self.assertEqual((result["status"], result["evidence_complete"]), ("unknown", False))
        self.assertNotIn("evidence_pending", result)
        digest = result["commands"][0]["artifact_id"]
        artifact = await recovered.call("agy_get", {"task_id": tid, "view": "artifact", "artifact_id": digest})
        self.assertEqual(artifact["content"], output)
        with self.assert_code("state_conflict"):
            await recovered.call("agy_close", {"task_id": tid, "request_id": key()})
        await self.control("close", tid)
        await recovered.call("agy_close", {"task_id": tid, "request_id": key()})
        self.assertFalse(snapshot.task(tid)["claims"])
        self.assertFalse(snapshot.db.execute("SELECT 1 FROM pending_io").fetchone())
        self.assertEqual(sum(row.get("event") == "user" for row in self.native()), 1)

    async def test_crash_after_publication_and_forget_while_pending(self):
        write = self.store.artifact

        def published(tid, content):
            write(tid, content)
            raise OSError("synthetic failure after atomic rename")

        with patch.object(self.store, "artifact", side_effect=published):
            tid = (await self.start(engine="headless"))["task_id"]
            pending = await self.ended(tid)
            self.assertFalse(pending["evidence_complete"])
            path = self.store.directory / "artifacts" / pending["result_artifact"]["artifact_id"]
            self.assertTrue(path.exists())
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.store.db.execute("UPDATE pending_io SET retry_after=0")
        await self.restart()
        self.assertTrue(self.store.turn(tid, "turn-1")["evidence_complete"])
        await self.check_exit(tid)
        with patch.object(self.store, "artifact", side_effect=OSError("busy")):
            other = (await self.start(engine="headless"))["task_id"]
            forgotten = await self.ended(other)
            self.assertTrue(forgotten["evidence_pending"])
            await self.control("close", other, action="forget")
        await self.restart()
        self.assertFalse(self.store.db.execute("SELECT 1 FROM pending_io WHERE task=?", (other,)).fetchone())
        self.assertFalse(self.store.db.execute("SELECT 1 FROM artifacts WHERE task=?", (other,)).fetchone())
        self.assertFalse((path.parent / forgotten["result_artifact"]["artifact_id"]).exists())
        self.assertTrue(path.exists())

    async def test_pending_and_published_owners_protect_a_shared_blob(self):
        first = (await self.start("#fake:command"))["task_id"]
        digest = (await self.ended(first))["commands"][0]["artifact_id"]
        self.service.files.retry()
        path = self.store.artifact_path(first, digest)
        self.assertTrue(path.exists())
        # Simulate a stop before the first maintenance pass. The reservation
        # must protect the blob when the first, already published owner leaves.
        with patch.object(self.service.files, "retry"):
            second = (await self.start("#fake:command"))["task_id"]
            waiting = await self.ended(second)
            self.assertEqual(waiting["commands"][0]["artifact_id"], digest)
            self.assertTrue(waiting["evidence_pending"])
            await self.control("close", first, action="forget")
            self.assertTrue(path.exists())
            await self.restart()
        self.assertTrue(self.store.turn(second, "turn-1")["evidence_complete"])
        # The reverse ordering must drop only the pending owner and its queue.
        with patch.object(self.service.files, "retry"):
            third = (await self.start("#fake:command"))["task_id"]
            waiting = await self.ended(third)
            self.assertTrue(waiting["evidence_pending"])
            self.assertEqual(waiting["commands"][0]["artifact_id"], digest)
            await self.control("close", third, action="forget")
        await self.restart()
        self.assertFalse(self.store.db.execute("SELECT 1 FROM pending_io").fetchone())
        owners = self.store.db.execute("SELECT task FROM artifacts WHERE digest=?", (digest,))
        self.assertEqual([row[0] for row in owners], [second])
        page = await self.call("get", task_id=second, view="artifact", artifact_id=digest)
        self.assertEqual(page["content"], "a" * 4500)
        self.assertEqual(sum(row.get("method") == "session/prompt" for row in self.native()), 3)

    async def test_projection_faults_do_not_escape_consumer_or_poison_close(self):
        original = PrintSession.event

        def fail_message(session, event):
            if event["kind"] == "message_delta":
                raise RuntimeError("synthetic consumer failure")
            return original(session, event)

        with patch.object(PrintSession, "event", fail_message):
            tid = (await self.start(engine="headless"))["task_id"]
            result = await self.ended(tid)
        self.assertEqual((result["status"], result["stop_reason"]), ("completed", "end_turn"))
        self.assertFalse(result["evidence_complete"])
        await self.check_exit(tid)
        await self.control("close", tid)
        with patch.object(PrintSession, "finish", side_effect=RuntimeError("synthetic conversion failure")):
            tid = (await self.start(engine="headless"))["task_id"]
            result = await self.ended(tid)
        self.assertEqual((result["status"], result["evidence_complete"]), ("unknown", False))
        await self.check_exit(tid)
        self.assertEqual((await self.control("close", tid))["status"], "closed")

    async def test_live_waiter_failure_keeps_a_retryable_close(self):
        with patch.object(headless.HeadlessRun, "wait", side_effect=OSError("fixture waiter failure")):
            tid = (await self.start("#fake:slow=30", engine="headless"))["task_id"]
            await self.wait_until(lambda: self.store.task(tid)["status"] == "needs_resume")
        session = self.service.sessions[tid]
        self.assertEqual(session.outstanding, 0)
        with patch.object(session.run, "terminate", side_effect=OSError("busy")), self.assert_code("transport_unavailable"):
            await self.control("close", tid)
        self.assertFalse(session.closing)
        self.assertTrue(self.store.task(tid)["claims"])
        self.assertEqual((await self.control("close", tid))["status"], "closed")
        self.assertFalse(self.store.task(tid)["process"]["alive"])
        self.assertNotIn(tid, self.service.sessions)

    async def test_unknown_queue_row_is_never_logged_as_stderr(self):
        tid = (await self.start(engine="headless"))["task_id"]
        await self.ended(tid)
        self.service.files.queue(self.store.task(tid), "future_kind", "private fixture")
        self.service.files.retry()
        self.assertFalse((self.store.directory / "logs" / (tid + ".stderr.log")).exists())
        events = (await self.call("events", task_id=tid))["events"]
        self.assertNotIn("private fixture", str(events))
        self.assertEqual(events[-1]["data"]["code"], "file_maintenance_invalid")


class EvidenceMigration(Files, unittest.IsolatedAsyncioTestCase):
    def version_three(self):
        """Construct the former SQLite schema without any v4 objects."""
        folder = self.config.state_dir
        private_dir(folder)
        private_dir(folder / "schemas")
        path = folder / "state.sqlite3"
        os.close(private_file(path, os.O_CREAT | os.O_RDWR))
        project = {"project_id": key(), "path": str(self.work), "kind": "folder"}
        task = life.new_task(project, {}, [])
        task["session_id"] = key()
        turn = life.start_turn(task, "earlier")
        life.finish_turn(task, turn, "end_turn", {"inputTokens": 22})
        life.closed(task)
        tid = task["task_id"]
        schema = folder / "schemas" / (tid + ".turn-1.json")
        os.close(private_file(schema, os.O_CREAT | os.O_WRONLY))
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            for statement in (*store.DDL, *store.WORKTREE_TABLES):
                db.execute(statement)
            db.execute("""CREATE TABLE pending_io(task TEXT, turn TEXT, kind TEXT, value TEXT NOT NULL,
                retry_after REAL DEFAULT 0, warned INTEGER DEFAULT 0, PRIMARY KEY(task,turn,kind))""")
            db.execute("""CREATE TABLE project_aliases(alias TEXT PRIMARY KEY, project TEXT NOT NULL
                REFERENCES projects(id) ON DELETE CASCADE)""")
            db.execute(f"PRAGMA application_id={store.APPLICATION_ID}")
            db.execute("PRAGMA user_version=3")
            db.execute("INSERT INTO projects VALUES(?,?,?)", (project["project_id"], project["path"], json_text(project)))
            db.execute("INSERT INTO project_aliases VALUES('old-spelling',?)", (project["project_id"],))
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?)", (tid, task["session_id"], "closed", 1, json_text(task)))
            db.execute("INSERT INTO turns VALUES(?,1,?)", (tid, json_text(turn)))
            db.execute("INSERT INTO pending_io(task,turn,kind,value) VALUES(?,'turn-1','schema','turn-1')", (tid,))
            db.execute("INSERT INTO pending_io(task,turn,kind,value) VALUES(?,'turn-1','stderr','old stderr')", (tid,))
            digest = hashlib.sha256(json_text({"task_id": tid}).encode()).hexdigest()
            db.execute("INSERT INTO operations VALUES('old','agy_close',?,'done',?)",
                       (digest, json_text({"task_id": tid, "status": "closed"})))
        return path, schema, task, turn

    async def test_v3_rollback_then_upgrade_preserves_identity_and_pending_work(self):
        self.files()
        path, schema, task, turn = self.version_three()
        tid = task["task_id"]
        connect = sqlite3.connect

        def fail_version_write(operation, name, value, *_):
            if operation == sqlite3.SQLITE_PRAGMA and name == "user_version" and value == "4":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def interrupted(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connection.set_authorizer(fail_version_write)
            return connection

        with patch.object(sqlite3, "connect", interrupted), self.assertRaises(BridgeError) as failed:
            Store(path.parent)
        self.assertEqual(failed.exception.code, "state_invalid")
        with closing(connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='pending_io_due'").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM pending_io").fetchone()[0], 2)
        with patch.object(Store, "project_at_path", side_effect=AssertionError("re-ran v2 alias migration")):
            db = Store(path.parent)
        self.addCleanup(db.close)
        self.assertEqual(db.db.execute("PRAGMA user_version").fetchone()[0], store.SCHEMA_VERSION)
        self.assertTrue(db.db.execute("SELECT 1 FROM sqlite_master WHERE name='pending_io_due'").fetchone())
        self.assertEqual(db.project_for_id("old-spelling")["project_id"], task["project_id"])
        self.assertEqual(db.task(tid), task)
        self.assertEqual(db.turn(tid, "turn-1"), turn)
        self.assertEqual(db.begin("old", "agy_close", {"task_id": tid}), {"task_id": tid, "status": "closed"})
        service = Service(self.config, db)
        self.addAsyncCleanup(service.close)
        self.assertFalse(schema.exists())
        self.assertFalse(db.db.execute("SELECT 1 FROM pending_io").fetchone())
        log = path.parent / "logs" / (tid + ".stderr.log")
        self.assertEqual(log.read_bytes(), b"[turn-1]\nold stderr")
        if sys.platform != "win32":
            for private in (log, *path.parent.glob("state.sqlite3*")):
                self.assertEqual(stat.S_IMODE(private.stat().st_mode), 0o600)
        with patch.object(store, "SCHEMA_VERSION", 3), self.assertRaises(BridgeError) as older:
            Store(path.parent)
        self.assertEqual(older.exception.code, "state_newer_schema")

    async def test_v4_cleanup_migration_is_atomic_and_preserves_aliases_and_pending_writers(self):
        self.files()
        path, _, task, turn = self.version_three()
        tid, forgotten = task["task_id"], key()
        private_dir(path.parent / "logs")
        orphan_log = path.parent / "logs" / (forgotten + ".stderr.log")
        os.close(private_file(orphan_log, os.O_CREAT | os.O_WRONLY))
        private_dir(path.parent / "artifacts")
        orphan_blob = path.parent / "artifacts" / hashlib.sha256(b"unattributed").hexdigest()
        with os.fdopen(private_file(orphan_blob, os.O_CREAT | os.O_WRONLY), "wb") as out:
            out.write(b"unattributed")
        receipts = [
            ("import", "agy_sessions", "done", {"task_id": tid, "name": "private import"}),
            ("opening", "agy_start", "uncertain", {"ids": {"task_id": tid, "project_id": task["project_id"]}}),
            ("failed", "agy_send", "failed", {"ids": {"task_id": tid}, "message": "private failure"}),
            ("prior", "agy_start", "done", {"task_id": forgotten, "summary": "private prior task"}),
            ("removed", "agy_close", "done", {"task_id": forgotten, "forgotten": True}),
            ("other", "agy_worktrees", "done", {"project_id": tid}),
        ]
        digest = hashlib.sha256(b"staged result").hexdigest()
        connect = sqlite3.connect
        with closing(connect(path, isolation_level=None)) as db:
            db.execute("CREATE INDEX pending_io_due ON pending_io(retry_after)")
            db.execute("PRAGMA user_version=4")
            db.execute("INSERT INTO artifacts VALUES(?,?)", (tid, digest))
            db.execute("INSERT INTO pending_io(task,turn,kind,value) VALUES(?,'turn-1',?,'staged result')",
                       (tid, "artifact:" + digest))
            db.executemany("INSERT INTO operations VALUES(?,?,'fixture',?,?)",
                           ((k, tool, status, json_text(value)) for k, tool, status, value in receipts))

        def deny_version_change(code, name, value, *_):
            if code == sqlite3.SQLITE_PRAGMA and name == "user_version" and value == "5":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def interrupted(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_authorizer(deny_version_change)
            return conn

        with patch.object(sqlite3, "connect", interrupted), self.assertRaises(BridgeError) as failure:
            Store(path.parent)
        self.assertEqual(failure.exception.code, "state_invalid")
        with closing(connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT count(*) FROM pending_io").fetchone()[0], 3)
            self.assertNotIn("task", {r[1] for r in db.execute("PRAGMA table_info(operations)")})
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='worktree_cleanup'").fetchone())
            self.assertIn("private prior task", db.execute("SELECT result FROM operations WHERE id='prior'").fetchone()[0])
        self.assertTrue(orphan_log.exists())
        db = Store(path.parent)
        self.addCleanup(db.close)
        self.assertEqual(db.db.execute("PRAGMA user_version").fetchone()[0], store.SCHEMA_VERSION)
        self.assertEqual(db.project_for_id("old-spelling")["project_id"], task["project_id"])
        self.assertEqual(db.task(tid), task)
        self.assertEqual(db.turn(tid, "turn-1"), turn)
        self.assertEqual(db.one("SELECT result FROM operations WHERE id='prior'"), {"task_id": forgotten, "forgotten": True})
        service = Service(self.config, db)
        self.addAsyncCleanup(service.close)
        self.assertFalse(orphan_log.exists())
        self.assertEqual(orphan_blob.read_bytes(), b"unattributed")
        self.assertEqual(db.artifact_path(tid, digest).read_bytes(), b"staged result")
        result = await service.call("agy_close", {"task_id": tid, "request_id": "forget", "action": "forget"})
        for name in ("old", "import", "opening", "failed", "forget"):
            self.assertEqual(db.one("SELECT result FROM operations WHERE id=?", name), result)
        self.assertEqual(db.one("SELECT result FROM operations WHERE id='other'"), {"project_id": tid})
        self.assertFalse((path.parent / "artifacts" / digest).exists())
        self.assertTrue(orphan_blob.exists())
        with patch.object(store, "SCHEMA_VERSION", 4), self.assertRaises(BridgeError) as older:
            Store(path.parent)
        self.assertEqual(older.exception.code, "state_newer_schema")

    async def test_v4_interrupted_forget_without_any_successful_operation(self):
        self.files()
        path, _, existing, _ = self.version_three()
        private_dir(path.parent / "logs")
        failed, uncertain, unrelated = key(), key(), key()
        logs = {}
        for tid in (failed, uncertain, unrelated):
            logs[tid] = path.parent / "logs" / (tid + ".stderr.log")
            os.close(private_file(logs[tid], os.O_CREAT | os.O_WRONLY))
        owned = [
            ("failed", "agy_start", "failed", failed),
            ("interrupted", "agy_close", "uncertain", failed),
            ("starting", "agy_start", "uncertain", uncertain),
        ]
        other = [
            ("control", "agy_close", {"code": "state_conflict", "ids": {"task_id": unrelated}}),
            ("conflict", "agy_sessions", {"code": "state_conflict", "ids": {"task_id": failed, "session_id": key()}}),
            ("miss", "agy_close", {"code": "not_found", "ids": {"task_id": uncertain}}),
            ("busy", "agy_start", {"code": "workspace_busy", "ids": {"blocking_task_id": failed}}),
        ]
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute("CREATE INDEX pending_io_due ON pending_io(retry_after)")
            db.execute("PRAGMA user_version=4")
            for name, tool, status, tid in owned:
                value = {"code": "native_rejected", "message": "private failure",
                         "ids": {"task_id": tid, "project_id": existing["project_id"]}}
                db.execute("INSERT INTO operations VALUES(?,?,'fixture',?,?)", (name, tool, status, json_text(value)))
            for name, tool, value in other:
                db.execute("INSERT INTO operations VALUES(?,?,'fixture','refused',?)", (name, tool, json_text(value)))
        db = Store(path.parent)
        self.addCleanup(db.close)
        for name, _, _, tid in owned:
            self.assertEqual(db.one("SELECT result FROM operations WHERE id=?", name), {"task_id": tid, "forgotten": True})
        for name, _, value in other:
            self.assertEqual(db.one("SELECT result FROM operations WHERE id=?", name), value)
            self.assertIsNone(db.db.execute("SELECT task FROM operations WHERE id=?", (name,)).fetchone()[0])
        self.assertEqual(db.db.execute("SELECT count(*) FROM pending_io WHERE kind='delete:logs'").fetchone()[0], 2)
        service = Service(self.config, db)
        self.addAsyncCleanup(service.close)
        self.assertFalse(logs[failed].exists())
        self.assertFalse(logs[uncertain].exists())
        self.assertTrue(logs[unrelated].exists())
        self.assertEqual(db.task(existing["task_id"]), existing)

    async def test_v5_claim_and_offer_backfill_is_atomic_for_existing_readers(self):
        self.files()
        path, schema, task, turn = self.version_three()
        tid = task["task_id"]
        identity = ["fixture", 1, 2, 3, 4, 5]
        task.update(_agy_identity=identity, available_models=[{"modelId": "prior"}])
        blocker = life.new_task({"path": str(self.work), "kind": "folder", "project_id": task["project_id"]}, {}, [])
        blocker["status"] = "completed"
        blocker["process"]["alive"] = True
        blocker["background"]["subagents_possibly_running"] = True
        life.claims(blocker)
        blocker["process"]["alive"] = False
        digest = hashlib.sha256(b"staged result").hexdigest()
        connect = sqlite3.connect
        with closing(connect(path, isolation_level=None)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE INDEX pending_io_due ON pending_io(retry_after)")
            store.retention.migrate(db)
            db.execute("UPDATE tasks SET data=? WHERE id=?", (json_text(task), tid))
            db.execute("INSERT INTO tasks VALUES(?,NULL,'completed',2,?)", (blocker["task_id"], json_text(blocker)))
            db.execute("INSERT INTO artifacts VALUES(?,?)", (tid, digest))
            db.execute("INSERT INTO pending_io(task,turn,kind,value) VALUES(?,'turn-1',?,'staged result')",
                       (tid, "artifact:" + digest))
            db.execute("PRAGMA user_version=5")

        def prior_state(db):
            return {table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in (
                "projects", "project_aliases", "turns", "requests", "operations", "pending_io",
                "worktree_cleanup", "project_artifacts", "artifacts")}

        def interrupted(*args, **kwargs):
            def deny_commit(code, name, value, *_):
                if code == sqlite3.SQLITE_PRAGMA and name == "user_version" and value == "6":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            conn = connect(*args, **kwargs)
            conn.set_authorizer(deny_commit)
            return conn

        with closing(connect(path, isolation_level=None)) as reader:
            before = prior_state(reader)
            tables = reader.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()
            with patch.object(sqlite3, "connect", interrupted), self.assertRaises(BridgeError) as failed:
                Store(path.parent)
            self.assertEqual(failed.exception.code, "state_invalid")
            self.assertEqual(reader.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(reader.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall(), tables)
            self.assertEqual(prior_state(reader), before)
            reader.execute("BEGIN")
            original = reader.execute("SELECT * FROM tasks ORDER BY rowid").fetchall()
            with patch.object(store.retention, "migrate", side_effect=AssertionError("Repeated v5 migration")):
                db = Store(path.parent)
            self.addCleanup(db.close)
            self.assertEqual(reader.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(reader.execute("SELECT * FROM tasks ORDER BY rowid").fetchall(), original)
            reader.rollback()
            self.assertEqual(reader.execute("PRAGMA user_version").fetchone()[0], store.SCHEMA_VERSION)
            self.assertEqual(reader.execute("SELECT id,session,status,created,data FROM tasks ORDER BY rowid").fetchall(),
                             original)
            self.assertEqual(prior_state(reader), before)

        self.assertTrue(schema.exists())
        self.assertEqual(db.project_for_id("old-spelling")["project_id"], task["project_id"])
        self.assertEqual(db.turn(tid, "turn-1"), turn)
        self.assertEqual(db.begin("old", "agy_close", {"task_id": tid}), {"task_id": tid, "status": "closed"})
        self.assertEqual(db.claimants(()), [blocker])
        self.assertEqual(db.previous_offer(task, identity), task)
        with patch.object(store, "SCHEMA_VERSION", 5), self.assertRaises(BridgeError) as older:
            Store(path.parent)
        self.assertEqual(older.exception.code, "state_newer_schema")
