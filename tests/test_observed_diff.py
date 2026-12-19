"""Evidence coverage for native edits and real Git snapshots of disposable projects."""
import base64
import hashlib
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from antigravity_local_mcp import lifecycle, worktrees
from antigravity_local_mcp.engine_headless import PrintSession
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.path_identity import path_key
from tests import test_worktrees
from tests.fake_agy_headless import _test_env
from tests.helpers import Harness, key


class DiffFixture(Harness):
    def task(self, project, engine="acp"):
        task = lifecycle.new_task(project, {"engine": engine}, [])
        self.store.save_task(task)
        return task

    def turn(self, task, *observations):
        turn = lifecycle.start_turn(task, "fixture")
        for observation in observations:
            file = {"path": observation["path"]}
            if observation.get("type") == "diff":
                file.update(self.store.artifact(task["task_id"], json.dumps(observation)))
            turn["files"].append(file)
        lifecycle.finish_turn(task, turn, "end_turn", {})
        self.store.save_turn(task["task_id"], turn)
        self.store.save_task(task)
        return turn

    async def pages(self, tool, task, field, limit, **args):
        pieces = []
        offset = 0
        while offset is not None:
            page = await self.call(tool, task_id=task["task_id"], offset=offset, limit=limit, **args)
            self.assertEqual(page["offset"], offset)
            if pieces:
                self.assertEqual(page["sha256"], digest)
            digest = page["sha256"]
            pieces.append(page[field])
            offset = page["next_offset"]
        text = "".join(pieces)
        data = base64.b64decode(text) if page.get("encoding") == "base64" else text.encode()
        self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
        return data


class ObservedDiff(DiffFixture):
    async def asyncSetUp(self):
        self.outer = Path(self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AGY_MCP_TEST_TMP"))))
        self.enterContext(patch.dict(os.environ, AGY_MCP_TEST_TMP=str(self.outer)))
        await super().asyncSetUp()
        # A runner can add or remove Git metadata above the temporary tree.
        # Keep discovery and its real filesystem checks inside this fixture.
        root = Path(path_key(self.root))

        class FixturePath(type(self.root)):
            @property
            def parents(self):
                return tuple(p for p in super().parents if Path(path_key(p)).is_relative_to(root))

        self.enterContext(patch.object(worktrees, "Path", FixturePath))
        self.assertIsNone(self.service.workspaces.protected_location(str(self.work)))
        self.project = self.store.project(self.work)

    async def test_discovery_ignores_changes_outside_fixture_and_checks_private_storage_inside(self):
        task = self.task(self.project, "headless")
        self.turn(task, {"path": "note"})
        # An enclosing checkout appears between the initial check and the read.
        (self.outer / ".git").mkdir()
        with patch.object(worktrees, "Path", Path), self.assertRaisesRegex(BridgeError, "private storage") as caught:
            self.service.workspaces.protected_location(str(self.work))
        self.assertEqual(caught.exception.code, "worktree_refused")
        data = await self.call("diff", task_id=task["task_id"])
        self.assertEqual(data["observed_paths"], ["note"])
        self.assertEqual(data["coverage"]["hunks"], "paths_only")
        # A repository at the fixture root would include this test's HOME.
        (self.root / ".git").mkdir()
        with self.assertRaisesRegex(BridgeError, "private storage") as caught:
            await self.call("diff", task_id=task["task_id"])
        self.assertEqual(caught.exception.code, "worktree_refused")

    async def test_successful_headless_write_only_reports_a_path(self):
        task = self.task(self.project, "headless")
        session = PrintSession(task, self.service)
        session.journal.turn = lifecycle.start_turn(task, "fixture")
        target = self.work / "result.txt"
        target.write_bytes(b"contents on disk are not an edit hunk")
        # Exercise the normalized event handler without changing the CLI simulator.
        for index, error in enumerate((None, "denied")):
            session.event({"kind": "tool_finished", "tool_name": "write_to_file", "step_index": index,
                           "tool_info": {"parameters": {"TargetFile": str(target) if not error else "failed"},
                                         "error": error}})
        lifecycle.finish_turn(task, session.journal.turn, "end_turn", {})
        session.journal.save()
        tid = task["task_id"]
        turn = await self.call("get", task_id=tid, view="result")
        self.assertEqual([file["path"] for file in turn["files"]], [str(target)])
        for fmt in ("patch", "stat"):
            data = await self.call("diff", task_id=tid, format=fmt, turn_id=turn["turn_id"])
            self.assertEqual((data["source"], data["engine"]), ("acp", "headless"))
            self.assertEqual(data["coverage"], {"scope": "turn", "turn_id": "turn-1",
                                               "hunks": "paths_only", "verified_empty": False})
            self.assertEqual(data["observed_paths"], ["result.txt"])
            self.assertEqual(data["path_only_paths"], ["result.txt"])
            self.assertIn("Missing", data["warning"])
            self.assertEqual((data[fmt], data["files"], data["next_offset"]), ("", [], None))
            self.assertNotIn("artifact_id", data)
            self.assertNotIn("contents on disk", json.dumps(data))

    async def test_mixed_scope_does_not_infer_a_patch_across_unknown_hunks(self):
        task = self.task(self.project)
        edit = {"type": "diff", "path": str(self.work / "one"), "oldText": "old\n", "newText": "new\n"}
        self.turn(task, edit, {**edit, "path": "two"})
        self.turn(task, {"path": "one"}, {"path": "three", "type": "diff"}, {"path": "one"})
        self.turn(task, {**edit, "oldText": "unseen", "newText": "later"})
        tid = task["task_id"]
        full = await self.call("diff", task_id=tid)
        self.assertEqual((full["source"], full["engine"]), ("acp", "acp"))
        self.assertEqual(full["coverage"], {"scope": "task", "hunks": "partial", "verified_empty": False})
        self.assertEqual(full["observed_paths"], ["one", "two", "three"])
        self.assertEqual(full["path_only_paths"], ["one", "three"])
        self.assertEqual(full["files"], ["two"])
        self.assertNotIn("one", full["patch"])
        self.assertIn("-old\n+new\n", full["patch"])
        first = await self.call("diff", task_id=tid, turn_id="turn-1")
        self.assertEqual(first["files"], ["one", "two"])
        self.assertEqual(first["coverage"]["hunks"], "observed")
        self.assertEqual(first["path_only_paths"], [])
        with self.assert_code("not_found"):
            await self.call("diff", task_id=tid, turn_id="turn-4")

    async def test_hunks_keep_exact_patch_bytes_and_character_pages(self):
        task = self.task(self.project)
        self.turn(task, {"type": "diff", "path": "notes", "newText": "intermediate"})
        self.turn(task, {"type": "diff", "path": "notes", "oldText": "intermediate",
                         "newText": "résumé\r\npassword = literal"})
        content = await self.pages("diff", task, "patch", 11)
        self.assertEqual(content, ("diff --git a/notes b/notes\nnew file mode 100644\n"
                                   "--- /dev/null\n+++ b/notes\n@@ -0,0 +1,2 @@\n"
                                   "+résumé\r\n+password = literal\n\\ No newline at end of file\n").encode())
        stat = await self.pages("diff", task, "stat", 4, format="stat")
        self.assertEqual(stat, b"notes | +2 -0\n")

    async def test_no_observations_and_observed_noop_never_prove_an_empty_workspace(self):
        task = self.task(self.project)
        (self.work / "unobserved").write_bytes(b"on disk")
        self.turn(task, {"path": str(self.root / "outside")},
                  {"type": "diff", "path": str(self.root / "elsewhere"), "newText": "private"})
        empty = await self.call("diff", task_id=task["task_id"])
        self.assertEqual(empty["coverage"], {"scope": "task", "hunks": "none", "verified_empty": False})
        self.assertEqual((empty["files"], empty["observed_paths"], empty["patch"]), ([], [], ""))
        self.assertIn("No in-scope edits", empty["warning"])
        self.turn(task, {"type": "diff", "path": "unchanged", "oldText": "same", "newText": "same"})
        noop = await self.call("diff", task_id=task["task_id"])
        self.assertEqual(noop["coverage"]["hunks"], "observed")
        self.assertFalse(noop["coverage"]["verified_empty"])
        self.assertEqual((noop["observed_paths"], noop["files"], noop["patch"]), (["unchanged"], [], ""))

    async def test_all_observations_check_paths_and_artifact_integrity(self):
        task = self.task(self.project)
        for path in ("", ".", "../outside", "folder/../file", "bad\x00name", None):
            for fields in ({}, {"type": "diff", "newText": "data"}):
                with self.subTest(path=path, fields=fields):
                    turn = self.turn(task, {"path": path, **fields})
                    with self.assert_code("worktree_refused"):
                        await self.call("diff", task_id=task["task_id"], turn_id=turn["turn_id"])
        safe = str(self.work / "name")
        turn = self.turn(task, {"path": safe}, {"type": "diff", "path": safe, "newText": "test"})
        args = {"task_id": task["task_id"], "turn_id": turn["turn_id"]}
        with patch("antigravity_local_mcp.prompts.same_object", return_value=False):
            self.assertEqual((await self.call("diff", **args))["observed_paths"], [])
        blob = self.store.artifact_path(task["task_id"], turn["files"][1]["artifact_id"])
        blob.write_bytes(b'{"path":"tampered","newText":"wrong"}')
        with self.assert_code("state_invalid"):
            await self.call("diff", **args)

    async def test_in_progress_and_reserved_workspaces_cannot_use_observations(self):
        task = self.task(self.project)
        self.turn(task, {"path": "name"})
        with self.service.workspaces.fence([str(self.work)]), self.assert_code("workspace_busy"):
            await self.call("diff", task_id=task["task_id"])
        lifecycle.start_turn(task, "busy")
        self.store.save_task(task)
        with self.assert_code("state_conflict"):
            await self.call("diff", task_id=task["task_id"])


class GitDiff(DiffFixture):
    git = test_worktrees.GitTests.git

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.repo = self.work
        self.env = _test_env(self.root)
        try:
            self.service.workspaces.helper.git_version()
        except BridgeError as exc:
            if exc.code == "git_unavailable":
                self.skipTest(exc.message)
            raise
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Offline fixture")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.autocrlf", "false")
        (self.work / "base").write_bytes(b"base\n")
        (self.work / ".gitignore").write_bytes(b"*.ignored\n")
        self.git("add", "--", "base", ".gitignore")
        self.git("commit", "-m", "base")

    async def test_git_compares_repository_root_even_with_turn_id_or_ignored_files(self):
        nested = self.work / "nested"
        nested.mkdir()
        task = self.task(self.store.project(nested), "headless")
        turn = self.turn(task, {"path": "note.ignored"})
        args = {"task_id": task["task_id"], "turn_id": turn["turn_id"]}
        (nested / "note.ignored").write_bytes(b"ignored")
        clean = await self.call("diff", **args)
        self.assertEqual((clean["source"], clean["engine"]), ("git", "headless"))
        self.assertEqual(clean["coverage"], {"scope": "workspace", "hunks": "git", "verified_empty": True})
        self.assertEqual((clean["files"], clean["patch"]), ([], ""))
        (self.work / "base").write_bytes(b"changed\n")
        for fmt in ("stat", "patch"):
            beyond = await self.call("diff", format=fmt, offset=9999, **args)
            self.assertEqual((beyond["files"], beyond[fmt]), (["base"], ""))
            self.assertFalse(beyond["coverage"]["verified_empty"])
        with self.assert_code("not_found"):
            await self.call("diff", task_id=task["task_id"], turn_id="turn-2")

    async def test_managed_base_diff_and_binary_handoff_are_byte_identical(self):
        plan = await self.call("worktrees", action="plan", repo=str(self.work), name="proof")
        project = await self.call("worktrees", action="create", plan_id=plan["plan_id"], request_id=key())
        target = Path(project["path"])
        task = self.task(project)
        self.turn(task)
        (target / "base").write_bytes(b"commit\n")
        self.git("add", "--", "base", cwd=target)
        self.git("commit", "-m", "edit", cwd=target)
        (target / "image.bin").write_bytes(b"\0\1\2")
        (target / "invalid.txt").write_bytes(b"\xff\r\n")
        (target / "extra.ignored").write_bytes(b"ignored")
        handoff = await self.call("worktrees", action="handoff", task_id=task["task_id"])
        self.assertEqual(handoff["encoding"], "base64")
        self.assertCountEqual(handoff["files"], ["base", "image.bin", "invalid.txt"])
        self.assertEqual(len(handoff["commits"]), 1)
        raw = base64.b64decode(handoff["patch"])
        self.assertIn(b"GIT binary patch", raw)
        self.assertIn(b"+\xff\r\n", raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), handoff["sha256"])
        self.git("apply", "--check", "-", data=raw)
        self.assertEqual(await self.pages("get", task, "content", 19, view="artifact",
                                          artifact_id=handoff["artifact_id"]), raw)
        self.assertEqual(await self.pages("diff", task, "patch", 191), raw)
