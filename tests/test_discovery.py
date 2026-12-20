"""Discovery may query the native CLI without registering or merging projects."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from antigravity_local_mcp import store
from tests.helpers import Harness, key


class DiscoveryTests(Harness):
    def registry(self):
        return {table: [tuple(row) for row in self.store.db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("projects", "project_aliases", "project_artifacts")}

    async def discover(self, tool, **args):
        before = self.registry()
        changes = self.store.db.total_changes
        try:
            return await self.call(tool, **args)
        finally:
            self.assertEqual(self.registry(), before)
            self.assertEqual(self.store.db.total_changes, changes)

    async def test_native_queries_keep_scope_and_leave_empty_registry(self):
        other = self.root / "other"
        other.mkdir()
        for name, folder in (("agents", self.work), ("skills", other), ("agents", None)):
            args = {"workdir": str(folder)} if folder else {}
            self.assertTrue((await self.discover(name, **args))[name])
            self.assertEqual(Path(self.native()[-1]["cwd"]), folder or self.config.state_dir / "scratch")
            self.assertEqual((await self.call("projects"))["projects"], [])

    def legacy_alias(self, project):
        old = {**project, "project_id": "old", "path": project["path"] + os.sep + "."}
        db = self.store.db
        db.execute("INSERT INTO projects VALUES(?,?,?)", ("old", old["path"], json.dumps(old)))
        db.execute("INSERT INTO project_aliases VALUES('alias','old')")
        db.execute("INSERT INTO project_artifacts VALUES('old','digest')")
        # Run the legacy spelling lookup even on a Linux test host.
        self.enterContext(patch.object(store, "sys", SimpleNamespace(platform="darwin")))

    async def test_selected_created_and_historical_ids_are_readable_without_merging(self):
        first = await self.call("projects", action="select", path=str(self.work))
        second = await self.call("projects", action="create", path=str(self.root / "created"))
        self.legacy_alias(first)
        for selector in (first["project_id"], "alias", "old", second["project_id"]):
            expected = second if selector == second["project_id"] else first
            for name in ("agents", "skills"):
                self.assertTrue((await self.discover(name, project_id=selector))[name])
                self.assertEqual(Path(self.native()[-1]["cwd"]), Path(expected["path"]))
        await self.discover("sessions", action="list", project_id="alias")
        await self.discover("agents", workdir=str(self.work))
        self.assertEqual(len(self.registry()["projects"]), 3)
        # An explicit registration can still reconcile the same two spellings.
        self.assertEqual(await self.call("projects", action="select", path=str(self.work)), first)
        self.assertEqual(len(self.registry()["projects"]), 2)
        self.assertEqual(self.store.project_for_id("alias"), first)

    async def test_managed_identity_conflicts_still_block_discovery(self):
        tree = self.store.project(self.work, {"checkout_id": "original"})
        self.legacy_alias({**tree, "checkout_id": "different"})
        for selector in ({"project_id": "alias"}, {"workdir": str(self.work)}):
            with self.assert_code("state_conflict"):
                await self.discover("agents", **selector)
        self.assertFalse(self.native())

    async def test_denied_and_failed_reads_do_not_register(self):
        # A stored ID may point at a folder the current configuration protects.
        private = self.store.project(self.config.state_dir)
        for tool, args in (("agents", {}), ("skills", {}), ("sessions", {"action": "list"})):
            with self.subTest(tool=tool):
                with self.assert_code("not_found"):
                    await self.discover(tool, project_id="unknown", **args)
                with self.assert_code("invalid_arguments"):
                    await self.discover(tool, project_id=private["project_id"], **args)
                for path in (self.home, self.home / ".ssh", self.config.state_dir, self.root / "missing"):
                    with self.assert_code("invalid_arguments"):
                        await self.discover(tool, workdir=str(path), **args)
        self.assertFalse(self.native())
        with patch.dict(os.environ, FAKE_AGY_AUTH="missing"), self.assert_code("not_signed_in"):
            await self.discover("skills", workdir=str(self.work))
        with patch.dict(os.environ, FAKE_AGY_CAPS="close"), self.assert_code("optional_capability_unavailable"):
            await self.discover("sessions", action="list", workdir=str(self.work))
        absent = self.configure(agy_binary=str(self.root / "missing.py"))
        with patch.object(self.service.native, "config", absent), self.assert_code("agy_not_found"):
            await self.discover("agents", workdir=str(self.work))
        self.assertEqual((await self.call("projects"))["projects"], [private])

    async def test_list_only_reads_import_and_start_register(self):
        for sid, folder in (("mine", self.work), ("other", self.root / "other")):
            rows = [["cwd", str(folder)], ["user_message_chunk", "Earlier"], ["agent_message_chunk", "Done."]]
            (self.history / sid).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        listed = await self.discover("sessions", action="list", workdir=str(self.work))
        self.assertEqual([s["session_id"] for s in listed["sessions"]], ["mine"])
        with self.assert_code("invalid_arguments"):
            await self.discover("sessions", action="import", session_id="mine", confirm_not_open=False,
                                operation_id=key(), workdir=str(self.work))
        self.assertEqual((await self.call("projects"))["projects"], [])
        imported = await self.call("sessions", action="import", session_id="mine", confirm_not_open=True,
                                   operation_id=key(), workdir=str(self.work))
        self.assertEqual(imported["session_id"], "mine")
        self.assertEqual(self.store.project_for_id(imported["project_id"])["path"], str(self.work))
        self.assertFalse(any(row.get("method") == "session/prompt" for row in self.native()))
        other = self.root / "other"
        other.mkdir()
        started = await self.start(workdir=str(other))
        self.assertEqual(self.store.project_for_id(started["project_id"])["path"], str(other))
        self.assertEqual(len((await self.call("projects"))["projects"]), 2)
