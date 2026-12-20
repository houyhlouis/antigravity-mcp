"""Workspace admission must depend on current claims, including those of old turns."""
import asyncio
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from dataclasses import replace
from unittest.mock import patch

from antigravity_local_mcp import lifecycle as life
from antigravity_local_mcp.engine_acp import Session
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.event_views import compact
from antigravity_local_mcp.store import Store
from tests.helpers import Harness, key


class Admission(Harness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # The default temporary directory may itself be inside a Git checkout.
        self.enterContext(patch("antigravity_local_mcp.workspace_ops.repository_location", return_value=None))

    def task(self, path=None, *, status="completed", dirs=()):
        project = {"path": str(path or self.work), "kind": "folder", "project_id": key()}
        task = life.new_task(project, {"name": "owner"}, list(map(str, dirs)))
        task["status"] = status
        return task

    def blocked(self, task, path, claims, *, repository=False):
        if repository:
            check = self.service.workspaces.check_claims
            reason = "reserves this repository or one of its worktrees"
            step = "Wait for the task or close it with agy_close."
        else:
            check = self.service.check_folders
            reason = "reserves an overlapping folder"
            step = "Wait for the task, use agy_close, or select a separate worktree."
        with self.assertRaises(BridgeError) as refused:
            check([str(path)])
        self.assertEqual(refused.exception.to_dict(), {
            "code": "workspace_busy", "message": f"{task['name']} {reason}", "retryable": False,
            "uncertain": False, "ids": {"blocking_task_id": task["task_id"]},
            "next_steps": [step], "claims": claims,
        })

    async def test_retained_claims_from_every_state_keep_details_until_released(self):
        for status, kind in (
            ("starting", "turn"), ("running", "turn"), ("interrupting", "turn"),
            ("waiting", "request"), ("completed", "background"), ("interrupted", "background"),
            ("completed", "subagents"), ("failed", "cleanup"), ("needs_resume", "recovery"),
            ("uncertain", "recovery"), ("completed", "headless"),
        ):
            with self.subTest(status=status, kind=kind):
                task = self.task(self.work / "child", status=status, dirs=[self.history])
                task["process"].update(alive=True, cleanup_pending=(kind == "cleanup"))
                if status == "running":
                    task["activity"] = "turn"
                if kind == "request":
                    task["pending_requests"] = [{"request_id": key()}]
                if kind == "background":
                    task["background"]["open_tool_calls"] = ["unfinished"]
                if kind == "subagents":
                    task["background"]["subagents_possibly_running"] = True
                if kind == "headless":
                    task["engine"] = "headless"
                life.claims(task)
                self.assertEqual([c["kind"] for c in task["claims"]], [kind, kind])
                # Persisted claims stay authoritative even after process state changes.
                task["process"]["alive"] = False
                self.store.save_task(task)
                self.blocked(task, self.work, task["claims"][:1])
                self.blocked(task, self.history / "below", task["claims"][1:])
                self.blocked(task, self.history, task["claims"], repository=True)
                self.service.check_folders([self.work, self.history], task["task_id"])
                task["status"] = "archived"
                self.store.save_task(task)
                self.service.check_folders([self.work])
                self.service.workspaces.check_claims([self.history])

    async def test_reservations_and_claims_keep_first_blocker_and_reported_order(self):
        first, second = self.task(), self.task(status="uncertain")
        self.store.save_task(first)
        life.claims(second)
        self.store.save_task(second)
        tid = first["task_id"]
        self.service.reserved[tid] = [str(self.work), str(self.history)]
        starting = [{"path": p, "kind": "starting"} for p in self.service.reserved[tid]]
        self.blocked(first, self.work, starting[:1])
        self.blocked(first, self.work, starting, repository=True)
        with self.assertRaises(BridgeError) as other:
            self.service.check_folders([self.work], tid)
        self.assertEqual(other.exception.ids, {"blocking_task_id": second["task_id"]})
        first["status"] = "starting"
        life.claims(first)
        self.store.save_task(first)
        self.blocked(first, self.work, first["claims"] + starting[:1])
        self.blocked(first, self.work, first["claims"] + starting, repository=True)
        self.service.reserved.pop(tid)
        life.closed(first)
        life.claims(first)
        self.store.save_task(first)
        self.blocked(second, self.work, second["claims"])

    async def test_unpublished_reservation_fences_folders_and_repository(self):
        task = self.task(status="starting", dirs=[self.history])
        session = await self.service.reserve(task)
        try:
            claims = [{"path": str(p), "kind": "starting"} for p in (self.work, self.history)]
            self.blocked(task, self.history, claims[1:])
            self.blocked(task, self.work, claims, repository=True)
            self.assertFalse(self.store.tasks(1))
        finally:
            self.service.reserved.pop(task["task_id"])
            self.service.depart(session)
        self.service.check_folders([self.work])
        self.service.workspaces.check_claims([self.history])

    async def test_frame_after_cancellation_blocks_diff_until_background_settles(self):
        # Delay the fixture's actual update until the cancellation reply has
        # finished the turn, the other possible ordering of these two frames.
        frame = asyncio.get_running_loop().create_future()
        message = Session.message

        def delay(session, msg):
            update = msg.get("params", {}).get("update", {})
            if update.get("sessionUpdate") == "agent_message_chunk" and not frame.done():
                frame.set_result(msg)
                return
            message(session, msg)

        with patch.object(Session, "message", delay):
            tid = (await self.start("#fake:steer-wait"))["task_id"]
            late = await asyncio.wait_for(frame, 5)
        self.assertEqual(late["params"]["update"]["content"]["text"], "Original ")
        await self.control("interrupt", tid, expected_turn_id="turn-1")
        await self.wait_for(tid, "interrupted", activity="none", claims=[])
        self.assertNotIn(tid, self.service.reserved)
        self.service.sessions[tid].message(late)
        task = self.store.task(tid)
        self.assertEqual((task["status"], task["activity"]), ("interrupted", "background"))
        self.assertEqual([c["kind"] for c in task["claims"]], ["background"])
        with self.assertRaises(BridgeError) as refused:
            await self.call("diff", task_id=tid, turn_id="turn-1")
        self.assertEqual(refused.exception.code, "workspace_busy")
        self.assertEqual(refused.exception.ids, {"task_id": tid, "blocking_task_id": tid})
        self.assertEqual(refused.exception.extra["claims"], task["claims"])
        await self.wait_for(tid, "interrupted", activity="none", claims=[])
        events = (await self.call("events", task_id=tid))["events"]
        self.assertEqual([e["kind"] for e in events if e["kind"] in (
            "turn_completed", "background_started", "background_settled")],
            ["turn_completed", "background_started", "background_settled"])
        result = await self.call("diff", task_id=tid, turn_id="turn-1")
        self.assertEqual(result["source"], "acp")

    async def test_failed_first_publication_releases_never_launched_reservation(self):
        def deny_commit(code, name, *_):
            if code == sqlite3.SQLITE_TRANSACTION and name == "COMMIT" and self.service.reserved:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        operation = key()
        self.store.db.set_authorizer(deny_commit)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                await self.start(request_id=operation)
        finally:
            self.store.db.set_authorizer(None)
        with self.assert_code("operation_uncertain"):
            await self.start(request_id=operation)
        self.assertFalse(self.native())
        self.assertFalse(self.service.reserved)
        self.assertFalse(self.service.sessions)
        self.assertFalse(self.store.tasks(1))
        self.service.workspaces.check_claims([self.work])
        session = await self.service.reserve(self.task(status="starting"))
        self.assertEqual(self.service.reserved.pop(session.task["task_id"]), [str(self.work)])
        self.service.depart(session)

    async def test_task_save_rollback_and_forget_keep_both_indexes_atomic(self):
        task = self.task(status="starting")
        original = ["fixture", 1, 2, 3, 4, 5]
        task.update(session_id=key(), _agy_identity=original)
        life.claims(task)
        self.store.save_task(task)
        tid = task["task_id"]
        with closing(Store(self.store.directory)) as reader:
            before = reader.task(tid)
            life.closed(task)
            life.claims(task)
            task["_agy_identity"] = ["replacement"]
            with self.assertRaisesRegex(RuntimeError, "rollback"), self.store.atomic():
                self.store.save_task(task)
                self.assertEqual(self.store.claimants(()), [])
                self.assertIsNone(self.store.previous_offer(task, original))
                self.assertEqual(reader.claimants(()), [before])
                self.assertEqual(reader.previous_offer(task, original), before)
                raise RuntimeError("rollback")
            self.assertEqual(self.store.claimants(()), [before])
            self.assertEqual(self.store.previous_offer(task, original), before)
            self.store.save_task(task)
            self.assertEqual(reader.claimants(()), [])
            self.assertIsNone(reader.previous_offer(task, original))
            self.assertEqual(reader.previous_offer(task, task["_agy_identity"]), task)
            self.store.forget(tid)
            self.assertIsNone(reader.previous_offer(task, task["_agy_identity"]))

    async def test_missing_or_mismatched_indexes_refuse_admission(self):
        checks = {
            "tasks_claims": lambda: self.service.check_folders([self.work]),
            "tasks_recovery": self.service.live_orphans,
            "tasks_offers": lambda: self.store.previous_offer(self.task(), ["fixture"]),
        }
        for name, check in checks.items():
            with self.subTest(index=name):
                self.store.db.execute(f"DROP INDEX {name}")
                try:
                    with self.assert_code("state_invalid"):
                        check()
                    with self.assert_code("state_invalid"), closing(Store(self.store.directory)):
                        self.fail("opened with missing index")
                    self.store.db.execute(f"CREATE INDEX {name} ON tasks(status) WHERE status='starting'")
                    with self.assert_code("state_invalid"), closing(Store(self.store.directory)):
                        self.fail("opened with mismatched index")
                finally:
                    self.store.db.execute(f"DROP INDEX IF EXISTS {name}")
                    self.store.admission_indexes(create=True)

    async def test_scope_and_alias_checks_remain_read_only(self):
        task = self.task(status="needs_resume")
        task["_repo_scope"] = [str(self.history)]
        life.claims(task)
        self.store.save_task(task)
        self.blocked(task, self.history, task["claims"], repository=True)
        with patch.object(sys, "platform", "darwin" if sys.platform != "win32" else "win32"):
            self.blocked(task, self.work.parent / "WORK" / "child", task["claims"])
        self.service.check_folders([self.history])
        with self.service.workspaces.fence([str(self.root / "elsewhere")]):
            with self.assert_code("workspace_busy"):
                self.service.check_folders([self.root / "elsewhere" / "nested"])
            with self.assert_code("workspace_busy"):
                self.service.workspaces.check_claims([str(self.root / "elsewhere")])
        self.assertFalse(self.store.db.execute("SELECT id FROM projects").fetchall())

    async def test_previous_process_or_tree_counts_towards_capacity_only_once(self):
        self.service.config = replace(self.config, max_live_sessions=2)
        prior, pending = self.task(status="uncertain"), self.task(status="needs_resume")
        prior["previous_pid"] = 321
        pending["process"]["cleanup_pending"] = True
        for task in (prior, pending):
            life.claims(task)
            self.store.save_task(task)
        with (patch("antigravity_local_mcp.service.process_running", return_value=True),
              patch("antigravity_local_mcp.process_identity.start_identity", return_value=None),
              patch("antigravity_local_mcp.service.previous_tree_absent", return_value=False)):
            self.assertEqual(self.service.live_orphans(), [prior, pending])
            with self.assertRaises(BridgeError) as error:
                await self.service.reserve(self.task(self.history))
            self.assertEqual(error.exception.code, "too_many_tasks")
            self.assertEqual(error.exception.extra["tasks"], [compact(prior), compact(pending)])
            with patch.dict(self.service.sessions, {prior["task_id"]: object()}):
                self.assertEqual(self.service.live_orphans(), [pending])
        self.assertFalse(self.service.sessions)
        self.assertFalse(self.service.reserved)

    async def test_recheck_under_lock_after_awaiting_eviction_or_cancel(self):
        self.service.config = replace(self.config, max_live_sessions=1)
        idle = self.task()
        idle.update(session_open=True, last_activity=0)
        entered, release = asyncio.Event(), asyncio.Event()
        victim = await self.service.reserve(idle)
        self.service.reserved.pop(idle["task_id"])

        async def close(reason):
            self.assertEqual(reason, "lru_close")
            self.assertTrue(self.service.admission.locked())
            self.assertFalse(self.store.db.in_transaction)
            entered.set()
            await release.wait()
            self.service.depart(victim)

        blocked = asyncio.Event()

        async def wait_for_lock():
            blocked.set()
            await self.service.reserve(self.task(self.history))

        with patch.object(victim, "close", close):
            operation = asyncio.create_task(self.service.reserve(self.task(self.history)))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                waiting = asyncio.create_task(wait_for_lock())
                await asyncio.wait_for(blocked.wait(), 3)
                waiting.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiting
                late = self.task(self.history, status="uncertain")
                life.claims(late)
                self.store.save_task(late)
            finally:
                release.set()
            with self.assertRaises(BridgeError) as error:
                await operation
        self.assertEqual(error.exception.code, "workspace_busy")
        self.assertEqual(error.exception.ids, {"blocking_task_id": late["task_id"]})
        self.assertFalse(self.service.sessions)
        self.assertFalse(self.service.reserved)
        self.assertFalse(self.service.admission.locked())

    async def test_capacity_rechecked_when_orphan_appears_during_eviction(self):
        self.service.config = replace(self.config, max_live_sessions=1)
        idle = self.task()
        idle.update(session_open=True, last_activity=0)
        victim = await self.service.reserve(idle)
        self.service.reserved.pop(idle["task_id"])

        async def close(reason):
            self.service.depart(victim)
            idle["process"]["cleanup_pending"] = True
            life.lost(idle)
            life.claims(idle)
            self.store.save_task(idle)

        with (patch.object(victim, "close", close),
              patch("antigravity_local_mcp.service.previous_tree_absent", return_value=False),
              self.assert_code("too_many_tasks")):
            await self.service.reserve(self.task(self.history))
        self.assertFalse(self.service.sessions)
        self.assertFalse(self.service.reserved)

    @contextmanager
    def cost(self, expected, *, index="tasks_claims", reads=1):
        statements, decoded = [], 0
        loads = json.loads

        def counted(*args, **kwargs):
            nonlocal decoded
            value = loads(*args, **kwargs)
            if isinstance(value, dict) and "task_id" in value:
                decoded += 1
            return value

        self.store.db.set_trace_callback(statements.append)
        try:
            with patch.object(json, "loads", counted):
                yield
        finally:
            self.store.db.set_trace_callback(None)
        self.assertEqual(len(statements), reads, statements)
        for sql in statements:
            plan = [row[3] for row in self.store.db.execute("EXPLAIN QUERY PLAN " + sql)]
            self.assertTrue(any(f"USING INDEX {index}" in step for step in plan), plan)
            self.assertFalse(any(step.startswith("SCAN tasks") and "INDEX" not in step for step in plan), plan)
        self.assertEqual(decoded, expected)

    async def offered(self, target, args, expected, *, decoded):
        identity = ("fixture", 1, 2, 3, 4, 5)
        with (patch.object(self.service.native, "check_engine", return_value=identity),
              patch.object(self.service.native, "check_settings") as check,
              patch.object(self.service.workers, "run", side_effect=lambda f, *a, **kw: f(*a, **kw)),
              self.cost(decoded, index="tasks_offers", reads=int(bool(args)))):
            self.assertEqual(await self.service.preflight_native_settings(target, args), identity)
        if args:
            check.assert_called_once_with(args.get("model"), args.get("effort"), expected)
        else:
            check.assert_not_called()

    async def test_latest_exact_acp_offer_including_archived_and_tied_records(self):
        target = self.task()
        target["engine"] = "headless"
        for number, changes in enumerate([
            {}, {"status": "archived"}, {"created_at": 1}, {"_agy_identity": ["other"]},
            {"workdir": str(self.history)}, {"agent": "different"}, {"engine": "headless"},
            {"session_id": None}, {"_agy_identity": None},
        ]):
            task = self.task()
            task.update(session_id=key(), created_at=number, _agy_identity=["fixture", 1, 2, 3, 4, 5],
                        available_models=[{"modelId": str(number)}])
            task.update(changes)
            if task["_agy_identity"] is None:
                del task["_agy_identity"]
            self.store.save_task(task)
        await self.offered(target, {"model": "1"}, {"1"}, decoded=1)
        await self.offered(target, {"effort": "high"}, {"1"}, decoded=1)
        await self.offered(target, {}, set(), decoded=0)
        # Inject stale keys on non-matching rows. No unchecked model offer may leak through.
        self.store.db.execute("""UPDATE tasks SET session=coalesce(session, 'mismatch'),
            offer_key=(SELECT offer_key FROM tasks ORDER BY created LIMIT 1)""")
        await self.offered(target, {"model": "1"}, {"1"}, decoded=7)

    async def test_indexed_cost_with_retained_history_and_real_blockers(self):
        blocker = self.task()
        blocker["process"]["alive"] = True
        blocker["background"]["subagents_possibly_running"] = True
        life.claims(blocker)
        self.store.save_task(blocker)
        previous = 0
        for count in (1000, 10000):
            with self.subTest(completed=count):
                with self.store.atomic():
                    for _ in range(previous, count):
                        old = self.task()
                        old.update(session_id=key(), _agy_identity=["fixture", 1, 2, 3, 4, 5])
                        self.store.save_task(old)
                previous = count
                with self.cost(1):
                    self.service.check_folders([self.history])
                with self.cost(1):
                    self.service.workspaces.check_claims([str(self.history)])
                with self.cost(0, index="tasks_recovery"):
                    self.assertEqual(self.service.live_orphans(), [])
                await self.offered(self.task(self.history), {"model": "absent"}, set(), decoded=0)
                self.blocked(blocker, self.work, blocker["claims"])
                held = self.task(self.history)
                self.store.save_task(held)
                self.service.reserved[held["task_id"]] = [str(self.history)]
                with self.cost(2):
                    self.service.check_folders([self.root / "free"])
                self.blocked(held, self.history, [{"path": str(self.history), "kind": "starting"}])
                self.service.reserved.pop(held["task_id"])
                held["process"]["cleanup_pending"] = True
                life.lost(held)
                life.claims(held)
                self.store.save_task(held)
                with (patch("antigravity_local_mcp.service.previous_tree_absent", return_value=False),
                      self.cost(1, index="tasks_recovery")):
                    self.assertEqual(self.service.live_orphans(), [held])
                self.store.forget(held["task_id"])
