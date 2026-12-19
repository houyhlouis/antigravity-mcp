"""AG-09. Run tests.test_audit_cleanup.repair_contract to check recovery."""
import asyncio
import shutil
import sqlite3
import subprocess
import unittest
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import patch

from antigravity_local_mcp import lifecycle
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.service import Service
from antigravity_local_mcp.store import Store
from tests.fake_agy_headless import _test_env
from tests.helpers import Harness


class AuditCleanup(Harness):
    repaired = False

    async def asyncSetUp(self):
        self.files()
        self.resources = AsyncExitStack()
        self.addAsyncCleanup(self.resources.aclose)
        await self.reopen()

    async def reopen(self):
        await self.resources.aclose()
        self.store = Store(self.config.state_dir)
        self.resources.callback(self.store.close)
        self.service = Service(self.config, self.store)
        self.resources.push_async_callback(self.service.close)

    def closed_task(self):
        task = lifecycle.new_task(self.store.project(self.work), {}, [])
        lifecycle.closed(task)
        self.store.save_task(task)
        return task["task_id"]

    async def test_ag09_transient_unlink(self):
        tid, other = self.closed_task(), self.closed_task()
        shared = self.store.artifact(tid, b"shared")["artifact_id"]
        self.store.artifact(other, b"shared")
        digest = self.store.artifact(tid, b"private")["artifact_id"]
        blob = self.store.artifact_path(tid, digest)
        unlink = Path.unlink
        failed = []

        def busy_once(path, *args, **kwargs):
            if path == blob and not failed:
                failed.append(path)
                raise PermissionError("synthetic sharing violation")
            return unlink(path, *args, **kwargs)

        async def forget(key):
            try:
                result = await self.control("close", tid, action="forget", request_id=key)
            except PermissionError:
                return "PermissionError"
            except BridgeError as exc:
                return exc.code
            self.assertTrue(result["forgotten"])
            return "forgotten"

        with patch.object(Path, "unlink", busy_once):
            first = await forget("forget")
        self.assertEqual(failed, [blob])
        self.assertIsNone(self.store.db.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone())
        self.assertIsNone(self.store.db.execute("SELECT 1 FROM artifacts WHERE digest=?", (digest,)).fetchone())
        pending = self.store.db.execute("SELECT count(*) FROM pending_io").fetchone()[0]
        # Make the existing maintenance queue due without waiting on a wall clock.
        self.store.db.execute("UPDATE pending_io SET retry_after=0")
        await self.reopen()
        same = await forget("forget")
        fresh = await forget("fresh")
        page = await self.call("get", task_id=other, view="artifact", artifact_id=shared)
        self.assertEqual(page["content"], "shared")
        self.assertEqual(self.native(), [])
        observed = (first, same, fresh, pending, blob.exists())
        self.assertEqual(observed, ("forgotten", "forgotten", "not_found", 1, False) if self.repaired
                         else ("PermissionError", "operation_uncertain", "not_found", 0, True))

    async def test_ag09_prior_operation_after_forget(self):
        start = {"prompt": "fixture prompt", "name": "private fixture name", "request_id": "start"}
        task = await self.start(**start)
        tid = task["task_id"]
        async with asyncio.timeout(10), self.service.condition:
            await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == "completed")
        prior = await self.control("close", tid, request_id="prior")
        self.assertEqual((prior["name"], prior["summary"]), ("private fixture name", "Done."))
        forgotten = await self.control("close", tid, request_id="forget", action="forget")
        self.assertEqual(forgotten, {"task_id": tid, "forgotten": True})
        await self.reopen()
        self.assertEqual(await self.control("close", tid, request_id="forget", action="forget"), forgotten)
        replay_start = await self.start(**start)
        replay_close = await self.control("close", tid, request_id="prior")
        with self.assert_code("operation_conflict"):
            await self.control("close", tid, request_id="prior", action="archive")
        self.assertEqual([row["method"] for row in self.native() if "method" in row],
                         ["initialize", "session/new", "session/prompt", "session/close"])
        self.assertEqual((await self.call("list"))["tasks"], [])
        saved = [self.store.one("SELECT result FROM operations WHERE id=?", key) for key in ("start", "prior")]
        expected = [forgotten, forgotten] if self.repaired else [task, prior]
        self.assertEqual([replay_start, replay_close], expected)
        self.assertEqual(saved, expected)

    async def git(self, *args):
        env = {**_test_env(self.home), "GIT_CEILING_DIRECTORIES": str(self.root)}
        process = await self.service.workers.run(subprocess.run, [self.git_binary, *args], cwd=self.work,
                                                 env=env, capture_output=True, check=True, timeout=10)
        return process.stdout

    async def check_cleanup(self, *, replace):
        binary = shutil.which("git")
        if binary is None:
            self.skipTest("Git 2.36 or newer required")
        self.git_binary = str(Path(binary).resolve())
        try:
            await self.service.workers.run(self.service.workspaces.helper.git_version)
        except BridgeError as exc:
            if exc.code == "git_unavailable":
                self.skipTest(exc.message)
            raise
        # Files.files() owns this empty directory and its sibling worktrees.
        await self.git("init", "--initial-branch=main")
        await self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                       "commit", "--allow-empty", "-m", "base")
        plan = await self.call("worktrees", action="plan", repo=str(self.work), name="topic")
        tree = await self.call("worktrees", action="create", plan_id=plan["plan_id"], operation_id="create")
        pid, target = tree["project_id"], Path(tree["path"])
        receipt = self.service.workspaces.helper._receipt(target)
        self.assertTrue(receipt.is_file())
        self.assertTrue(target.is_dir())
        branches = await self.git("branch", "--list", "--format=%(refname:short)", tree["branch"])
        self.assertEqual(branches.splitlines(), [b"agy/topic"])
        # Only unregister fails. Real Git has already removed the checkout and branch.
        self.store.db.execute("""CREATE TEMP TRIGGER refuse_unregister BEFORE DELETE ON projects
                              BEGIN SELECT RAISE(ABORT, 'synthetic unregister failure'); END""")
        try:
            await self.call("worktrees", action="cleanup", project_id=pid, request_id="cleanup")
        except sqlite3.IntegrityError as exc:
            self.assertEqual(str(exc), "synthetic unregister failure")
            fault = "raw SQLite error"
        except BridgeError as exc:
            self.assertEqual(exc.ids["operation_id"], "cleanup")
            self.assertTrue(exc.uncertain)
            self.assertTrue(exc.next_steps)
            fault = "recoverable"
        else:
            self.fail("SQLite refused to acknowledge cleanup")
        self.assertFalse(target.exists())
        self.assertFalse(await self.git("branch", "--list", tree["branch"]))
        self.assertEqual(self.store.project_for_id(pid)["checkout_id"], tree["checkout_id"])
        retained = receipt.is_file()
        if replace:
            # Leave the new checkout clean so dirty-file guards cannot mask a
            # retry that incorrectly treats a reused path as the old checkout.
            await self.git("worktree", "add", "-b", "replacement", "--", str(target), "HEAD")
            registration = await self.git("worktree", "list", "--porcelain")
            pointer = (target/".git").read_bytes()
        await self.reopen()  # The TEMP trigger belongs only to the first connection.
        results = []
        for args in ({"action": "inspect"}, {"action": "cleanup", "request_id": "cleanup"},
                     {"action": "cleanup", "request_id": "retry"}):
            try:
                reply = await self.call("worktrees", project_id=pid, **args)
            except BridgeError as exc:
                results.append(exc.code)
            else:
                results.append((reply["project_id"], reply.get("removed"), reply.get("branch_kept")))
        if replace:
            self.assertEqual((target/".git").read_bytes(), pointer)
            self.assertEqual(await self.git("worktree", "list", "--porcelain"), registration)
        registered = pid in {p["project_id"] for p in (await self.call("projects"))["projects"]}
        self.assertEqual(self.native(), [])
        if self.repaired:
            self.assertTrue(retained, "Keep the private receipt until SQLite acknowledges removal")
            self.assertEqual(fault, "recoverable")
            # Recovery acknowledges the original operation. Only its own key
            # may replay that result, including when the path is now reused.
            self.assertEqual(results, ["not_found", (pid, True, False), "not_found"])
            self.assertFalse(registered)
            self.assertFalse(receipt.exists())
        else:
            self.assertEqual(fault, "raw SQLite error")
            self.assertEqual((retained, registered, results),
                             (False, True, ["worktree_refused", "operation_uncertain", "worktree_refused"]))

    async def test_ag09_unregister_after_cleanup(self):
        await self.check_cleanup(replace=False)

    async def test_ag09_replacement_after_unregister_failure(self):
        await self.check_cleanup(replace=True)


def repair_contract():
    class Repaired(AuditCleanup):
        repaired = True

    return unittest.defaultTestLoader.loadTestsFromTestCase(Repaired)
