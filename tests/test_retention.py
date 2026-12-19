"""Task retention and interrupted file maintenance, using only private test state."""
import asyncio
import os
import stat
import sys
from contextlib import AsyncExitStack, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from antigravity_local_mcp import lifecycle, retention
from antigravity_local_mcp.engine_acp import Session
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.security import private_file
from antigravity_local_mcp.service import Service
from antigravity_local_mcp.store import Store
from tests.helpers import Harness


class Retention(Harness):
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

    def closed(self):
        task = lifecycle.new_task(self.store.project(self.work), {"name": "private owner"}, [])
        lifecycle.closed(task)
        self.store.save_task(task)
        return task["task_id"]

    def private(self, folder, name, data=b"private bytes"):
        path = self.store.directory / folder / name
        with os.fdopen(private_file(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL), "wb") as stream:
            stream.write(data)
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        return path

    def due(self):
        self.store.db.execute("UPDATE pending_io SET retry_after=0")

    def pending_count(self):
        return self.store.db.execute("SELECT count(*) FROM pending_io").fetchone()[0]

    async def forget(self, tid, key="forget"):
        return await self.call("close", task_id=tid, action="forget", operation_id=key)

    async def test_refused_uncertain_failed_and_pending_keys_cannot_resurrect_content(self):
        tid, other = self.closed(), self.closed()
        args = {"task_id": tid, "prompt": "private input"}
        for status in ("refused", "uncertain", "failed", "pending"):
            values = {**args, "request_id": status}
            self.assertIsNone(self.store.begin(status, "agy_send", values))
            if status != "pending":
                error = BridgeError("native_rejected", "private message", ids={"task_id": tid},
                                    settings_receipt={"mode": "private mode"})
                self.store.finish(status, status, error.to_dict())
        unrelated = {"request_id": "other", "task_id": other}
        self.store.begin("other", "agy_close", unrelated)
        data = {"task_id": other, "name": tid, "error": {"ids": {"task_id": tid}}}
        self.store.finish("other", "done", data)
        project = {"request_id": "project", "project_id": tid}
        self.store.begin("project", "agy_worktrees", project)
        self.store.finish("project", "done", {"project_id": tid})
        forgotten = await self.forget(tid)
        self.assertEqual(forgotten, {"task_id": tid, "forgotten": True})
        self.assertEqual(self.store.finish("pending", "done", {"name": "late secret"}), forgotten)
        await self.restart()
        for status in ("refused", "uncertain", "failed", "pending"):
            self.assertEqual(await self.call("send", **args, operation_id=status), forgotten)
            self.assertEqual(self.store.one("SELECT result FROM operations WHERE id=?", status), forgotten)
            with self.assert_code("operation_conflict"):
                await self.control("send", tid, prompt="different", request_id=status)
        self.assertEqual(self.store.begin("other", "agy_close", unrelated), data)
        self.assertEqual(self.store.begin("project", "agy_worktrees", project), {"project_id": tid})
        self.assertEqual(self.native(), [])

    async def test_late_start_and_waiting_control_return_tombstones(self):
        query, begin, control = self.service.query, self.store.begin, self.service.control
        ready, released, pending = asyncio.Event(), asyncio.Event(), asyncio.Event()
        closing = asyncio.Event()
        tasks = []

        async def delayed(name, args):
            result = await query(name, args)
            if name == "start":
                tasks.append(result["task_id"])
                ready.set()
                await released.wait()
            return result

        def entered(key, *args):
            result = begin(key, *args)
            if key == "waiting":
                pending.set()
            return result

        async def hold_close(name, args):
            if name == "close":
                closing.set()
                await pending.wait()
            return await control(name, args)

        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            with patch.object(self.service, "query", delayed), patch.object(self.store, "begin", entered):
                starting = group.create_task(self.start("private input", request_id="opening"))
                await ready.wait()
                tid, = tasks
                async with self.service.condition:
                    await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == "completed")
                with patch.object(self.service, "control", hold_close):
                    removing = group.create_task(self.forget(tid))
                    await closing.wait()
                    waiting = group.create_task(self.control("send", tid, prompt="must not run", request_id="waiting"))
                    forgotten = await removing
                released.set()
        self.assertEqual((starting.result(), waiting.result()), (forgotten, forgotten))
        self.assertEqual(await self.start("private input", request_id="opening"), forgotten)
        self.assertEqual(await self.control("send", tid, prompt="must not run", request_id="waiting"), forgotten)
        self.assertEqual(sum(line.get("method") == "session/prompt" for line in self.native()), 1)
        self.assertFalse((await self.call("list"))["tasks"])

    async def test_import_is_forgotten_locally_and_native_history_remains(self):
        started = await self.start(request_id="original")
        tid = started["task_id"]
        async with asyncio.timeout(10), self.service.condition:
            await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == "completed")
        sid = self.service.task(tid)["session_id"]
        original = await self.forget(tid)
        args = {"action": "import", "session_id": sid, "confirm_not_open": True, "request_id": "import",
                "workdir": str(self.work)}
        imported = await self.call("sessions", **args)
        self.assertEqual(imported["summary"], "Done.")
        forgotten = await self.forget(imported["task_id"], "forget-import")
        self.assertNotEqual(forgotten, original)
        await self.restart()
        trace = self.native()
        self.assertEqual(await self.start(request_id="original"), original)
        self.assertEqual(await self.call("sessions", **args), forgotten)
        self.assertEqual(self.native(), trace)
        sessions = await self.call("sessions", action="list", workdir=str(self.work))
        self.assertEqual([s["session_id"] for s in sessions["sessions"]], [sid])

    async def test_forget_during_late_failed_start_or_import_rollback(self):
        rollback = self.service.rollback_launch
        for action in ("start", "import"):
            entered, release = asyncio.Event(), asyncio.Event()
            tids = []

            async def delayed(session, reason):
                await rollback(session, reason)
                tids.append(session.task["task_id"])
                entered.set()
                await release.wait()

            async def open_task():
                if action == "start":
                    return await self.start(request_id="opening")
                return await self.call("sessions", action="import", session_id="fixture", workdir=str(self.work),
                                       confirm_not_open=True, request_id="importing")

            failure = BridgeError("native_rejected", "fixture error", uncertain=action == "import")
            target = (self.service, "preflight_native_settings") if action == "start" else (Session, "open")
            with self.subTest(action=action), patch.object(*target, side_effect=failure), \
                    patch.object(self.service, "rollback_launch", delayed):
                async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                    opening = group.create_task(open_task())
                    await entered.wait()
                    forgotten = await self.forget(tids[0], "forget-" + action)
                    release.set()
                self.assertEqual(opening.result(), forgotten)
                self.assertEqual(await open_task(), forgotten)
                for table in ("tasks", "events", "turns", "artifacts", "pending_io"):
                    self.assertFalse(self.store.db.execute(f"SELECT 1 FROM {table}").fetchone())
        self.assertEqual(self.native(), [])

    async def test_logical_rollback_then_crash_after_commit(self):
        tid = self.closed()
        old = await self.control("close", tid, request_id="old")
        digest = self.store.artifact(tid, b"exact")["artifact_id"]
        path = self.store.artifact_path(tid, digest)
        self.store.stage_artifact(tid, "turn-1", "held", after_exit=True)
        self.store.db.execute("""CREATE TEMP TRIGGER refuse_queue BEFORE INSERT ON pending_io
            WHEN NEW.kind GLOB 'delete:*' BEGIN SELECT RAISE(ABORT, 'queue unavailable'); END""")
        with self.assert_code("state_invalid"):
            await self.forget(tid)
        self.assertEqual(old, await self.control("close", tid, request_id="old"))
        self.assertEqual(self.store.task(tid)["name"], "private owner")
        self.assertEqual(self.store.artifact_path(tid, digest).read_bytes(), b"exact")
        self.assertEqual(self.store.db.execute("SELECT value FROM pending_io").fetchone()[0], "held")
        self.store.db.execute("DROP TRIGGER refuse_queue")
        with patch.object(retention, "drain", side_effect=RuntimeError("broker stopped")):
            with self.assertRaisesRegex(RuntimeError, "broker stopped"):
                await self.forget(tid, "again")
        self.assertTrue(path.exists())
        self.assertEqual(self.pending_count(), 1)
        self.assertFalse(self.store.db.execute("SELECT 1 FROM tasks").fetchone())
        await self.restart()
        self.assertFalse(path.exists())
        self.assertEqual(self.pending_count(), 0)
        for key in ("forget", "again"):
            self.assertEqual(await self.forget(tid, key), {"task_id": tid, "forgotten": True})
        with self.assert_code("not_found"):
            await self.forget(tid, "fresh")

    async def test_ack_failure_after_unlink_is_idempotent(self):
        tid = self.closed()
        log = self.private("logs", tid + ".stderr.log")
        self.store.db.execute("""CREATE TEMP TRIGGER retain_queue BEFORE DELETE ON pending_io
            WHEN OLD.kind GLOB 'delete:*' BEGIN SELECT RAISE(ABORT, 'ack unavailable'); END""")
        forgotten = await self.forget(tid)
        self.assertFalse(log.exists())
        self.assertEqual(self.pending_count(), 1)
        self.due()
        await self.restart()
        self.assertEqual(await self.forget(tid), forgotten)
        self.assertEqual(self.pending_count(), 0)

    async def test_windows_path_and_handle_must_identify_the_same_generation(self):
        # Existing Windows receipts record creation time as the fifth field.
        # Newer fstat can report a different NT change time in st_ctime_ns.
        fields = dict(st_dev=5, st_ino=91, st_size=7, st_mtime_ns=300)
        legacy = SimpleNamespace(**fields, st_ctime_ns=100)
        named = SimpleNamespace(**fields, st_ctime_ns=100, st_birthtime_ns=100)
        opened = SimpleNamespace(**fields, st_ctime_ns=400, st_birthtime_ns=100)
        reused = SimpleNamespace(**fields, st_ctime_ns=100, st_birthtime_ns=50)
        for case, path_info, handle_info, keep in (
            ("legacy", legacy, legacy, False), ("modern", named, opened, False),
            ("upgrade", legacy, opened, False), ("reused", named, reused, True),
        ):
            with self.subTest(case=case):
                tid = self.closed()
                path = self.private("logs", tid + ".stderr.log", b"private")
                lstat = Path.lstat
                windows = SimpleNamespace(name="nt", O_RDONLY=os.O_RDONLY, fdopen=os.fdopen,
                                          scandir=os.scandir, fstat=lambda fd: handle_info)
                with patch.object(Path, "lstat", lambda p: path_info if p == path else lstat(p)), \
                        patch.object(retention, "os", windows):
                    self.assertEqual(retention._stamp(legacy), [5, 91, 7, 300, 100])
                    await self.forget(tid, "forget-" + case)
                self.assertEqual(path.exists(), keep)
                self.assertEqual(self.pending_count(), 0)

    async def test_busy_private_files_shared_owners_and_replacements(self):
        tid, other = self.closed(), self.closed()
        held = self.store.stage_artifact(tid, "turn-1", "private payload", after_exit=True)["artifact_id"]
        files = [self.private("artifacts", f".artifact-{held}.pending"),
                 self.private("logs", tid + ".stderr.log"), self.private("logs", tid + ".stderr.log.1"),
                 self.private("logs", f".{tid}.turn-1.stderr.pending"), self.private("schemas", tid + ".json"),
                 self.private("schemas", tid + ".turn-1.json")]
        unrelated = self.private("logs", other + ".stderr.log")
        task = {**self.store.task(tid), "turn_id": "turn-1"}
        self.service.files.queue(task, "stderr", "private stderr")
        self.service.files.queue(task, "schema", "turn-1")
        for data in (b"task", b"project", b"pending"):
            digest = self.store.artifact(tid, data)["artifact_id"]
            files.append(self.store.artifact_path(tid, digest))
        unlink = Path.unlink

        def busy(path, *args, **kwargs):
            if path in files:
                self.assertFalse(self.store.db.in_transaction)
                raise PermissionError("sharing violation")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", busy):
            self.assertTrue((await self.forget(tid))["forgotten"])
        self.assertEqual(self.pending_count(), len(files))
        for row in self.store.db.execute("SELECT kind,value FROM pending_io"):
            self.assertTrue(row["kind"].startswith("delete:"))
            self.assertNotIn("private", row["value"])
        files[1].unlink()
        replacement = self.private("logs", files[1].name, b"replacement")
        self.store.artifact(other, b"task")
        self.store.artifact(None, b"project", project_id=self.store.task(other)["project_id"])
        self.store.stage_artifact(other, "turn-2", "pending", after_exit=True)
        self.store.db.execute("UPDATE pending_io SET retry_after=0 WHERE kind GLOB 'delete:*'")
        await self.restart()
        self.assertEqual(replacement.read_bytes(), b"replacement")
        self.assertEqual(unrelated.read_bytes(), b"private bytes")
        for p in [files[0], *files[2:6]]:
            self.assertFalse(p.exists())
        self.assertEqual([p.read_bytes() for p in files[-3:]], [b"task", b"project", b"pending"])
        self.assertEqual(self.pending_count(), 1)
        self.assertFalse((self.store.directory / "artifacts" / held).exists())

    async def test_rescan_after_incomplete_directory_enumeration(self):
        tid = self.closed()
        log = self.private("logs", tid + ".stderr.log")
        schema = self.private("schemas", tid + ".turn-4.json")
        scan = os.scandir

        @contextmanager
        def incomplete(directory):
            with scan(directory) as files:
                if directory != schema.parent:
                    yield files
                    return

                def interrupted():
                    yield next(files)
                    raise PermissionError("incomplete directory listing")

                yield interrupted()

        unlink = Path.unlink

        def held(path, *args, **kwargs):
            if path == schema:
                raise PermissionError("schema busy")
            return unlink(path, *args, **kwargs)

        with patch.object(os, "scandir", incomplete), patch.object(Path, "unlink", held):
            await self.forget(tid)
        self.assertFalse(log.exists())
        self.assertTrue(schema.exists())
        self.assertEqual(self.pending_count(), 1)
        new = self.private("logs", log.name, b"new generation")
        self.due()
        await self.restart()
        self.assertEqual(new.read_bytes(), b"new generation")
        self.assertFalse(schema.exists())
        self.assertEqual(self.pending_count(), 0)

    async def test_inaccessible_inventory_is_a_retryable_precommit_refusal(self):
        tid = self.closed()
        schema = self.private("schemas", tid + ".turn-1.json")
        scan = os.scandir

        def incomplete(directory):
            if directory == schema.parent:
                raise PermissionError("directory busy")
            return scan(directory)

        with patch.object(os, "scandir", incomplete), patch.object(os, "listdir", side_effect=PermissionError), \
                self.assertRaises(BridgeError) as refused:
            await self.forget(tid, "denied")
        self.assertTrue(refused.exception.retryable)
        self.assertEqual(self.store.task(tid)["task_id"], tid)
        self.assertTrue(schema.exists())
        self.assertEqual(self.pending_count(), 0)
        await self.forget(tid)
        self.assertFalse(schema.exists())

    async def test_generation_capture_when_lstat_fails_never_unlinks_replacements(self):
        tid = self.closed()
        digest = self.store.stage_artifact(tid, "turn-1", "held", after_exit=True)["artifact_id"]
        paths = {self.private("logs", tid + ".stderr.log"), self.private("schemas", tid + ".turn-1.json"),
                 self.private("logs", f".{tid}.turn-1.stderr.pending"),
                 self.private("artifacts", f".artifact-{digest}.pending")}
        lstat = Path.lstat

        def unavailable(path):
            if path in paths:
                raise PermissionError("cannot stat")
            return lstat(path)

        with patch.object(Path, "lstat", unavailable), patch.object(retention, "private_file", side_effect=PermissionError), \
                self.assertRaises(BridgeError) as refused:
            await self.forget(tid, "unproven")
        self.assertTrue(refused.exception.retryable)
        self.assertEqual(self.store.task(tid)["task_id"], tid)
        self.assertEqual(self.pending_count(), 1)
        with patch.object(Path, "lstat", unavailable):
            await self.forget(tid)
        self.assertEqual(self.pending_count(), len(paths))
        for path in paths:
            path.unlink()
            self.private(path.parent.name, path.name, b"replacement")
        self.due()
        await self.restart()
        for path in paths:
            self.assertEqual(path.read_bytes(), b"replacement")
        self.assertEqual(self.pending_count(), 0)

    async def test_retry_when_windows_reader_releases_file(self):
        tid = self.closed()
        digest = self.store.artifact(tid, b"private")["artifact_id"]
        path = self.store.artifact_path(tid, digest)
        # Use a real Windows reader without FILE_SHARE_DELETE on Windows.
        # Other systems inject just the equivalent sharing violation.
        reader = os.fdopen(private_file(path, os.O_RDONLY), "rb")
        unlink = Path.unlink

        def sharing_violation(file, *args, **kwargs):
            if file == path and not reader.closed:
                raise PermissionError("file is open for reading")
            return unlink(file, *args, **kwargs)

        with reader, (nullcontext() if sys.platform == "win32" else patch.object(Path, "unlink", sharing_violation)):
            await self.forget(tid)
            self.due()
            self.service.files.retry()
            self.assertEqual(reader.read(), b"private")
            self.assertEqual(self.pending_count(), 1)
        self.due()
        self.service.files.retry()
        self.assertFalse(path.exists())
        self.assertEqual(self.pending_count(), 0)
