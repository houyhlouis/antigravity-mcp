"""Reconcile private Git checkout receipts with the broker's SQLite journal."""
import json
import os
import sqlite3
import uuid

from . import retention
from .errors import BridgeError
from .security import json_text


class CheckoutCleanup:
    def __init__(self, workspaces):
        self.workspaces = workspaces
        self.store = workspaces.store
        self.pending = {pid: (key, json.loads(data)) for pid, key, data in
                        self.store.db.execute("SELECT project,operation,intent FROM worktree_cleanup")}
        # Completed Git work can be acknowledged at startup without opening
        # the checkout, running Git or touching a replacement at the same path.
        for pid, (key, intent) in list(self.pending.items()):
            try:
                self.completed(pid, key, intent)
            except (BridgeError, sqlite3.DatabaseError):
                continue

    def acknowledge(self, pid, key, intent, result, digest):
        data = {**result, "project_id": pid}
        checkout = intent["checkout_id"]
        with self.store.atomic():
            changed = self.store.db.execute("""DELETE FROM worktree_cleanup WHERE project=? AND operation=?
                AND EXISTS(SELECT 1 FROM operations WHERE id=? AND tool='agy_worktrees' AND status='uncertain')""",
                (pid, key, key))
            if changed.rowcount != 1:
                raise BridgeError("state_conflict", "This checkout cleanup is no longer pending")
            self.store.unregister_project(pid, checkout)
            self.store.finish(key, "done", data)
            retention.enqueue(self.store, checkout, "worktrees", intent["receipt"], digest=digest)
        self.pending.pop(pid, None)
        retention.drain(self.store, checkout)
        return data

    def completed(self, pid, key, intent):
        proof = self.workspaces.helper.cleanup_proof(intent)
        if proof:
            return self.acknowledge(pid, key, intent, *proof)
        return None

    async def reconcile(self):
        """Only inspect an interrupted removal. Never replay destructive Git commands."""
        ws = self.workspaces
        for pid, (key, intent) in list(self.pending.items()):
            try:
                project = self.store.one("SELECT data FROM projects WHERE id=?", pid)
                if project.get("checkout_id") != intent["checkout_id"]:
                    continue
                with ws.fence([project["path"], project["repo"], project["git_common_dir"]]):
                    if self.completed(pid, key, intent):
                        continue
                    # A stop immediately after Git exited can predate the
                    # completed marker. Never delete a remaining branch here.
                    if not ws.service.config.worktrees or os.path.lexists(intent["path"]):
                        continue
                    if await ws.git(ws.helper.confirm_cleanup, intent):
                        self.completed(pid, key, intent)
            except (BridgeError, sqlite3.DatabaseError):
                # An inaccessible repository, active claim or changed identity
                # cannot authorize automatic recovery. Keep the original proof.
                continue

    async def run(self, project, key, keep_branch):
        ws = self.workspaces
        pid = project["project_id"]
        intent = {**ws.helper.cleanup_binding(project), "ticket": str(uuid.uuid4()), "keep_branch": keep_branch}
        if pid in self.pending:
            _, previous = self.pending[pid]
            if any(intent[k] != previous[k] for k in ("receipt", "binding", "checkout_id")):
                raise BridgeError("worktree_refused", "The pending cleanup belongs to a different checkout")
        try:
            with self.store.atomic():
                self.store.db.execute("""INSERT INTO worktree_cleanup VALUES(?,?,?)
                    ON CONFLICT(project) DO UPDATE SET operation=excluded.operation,intent=excluded.intent""",
                    (pid, key, json_text(intent)))
                self.store.finish(key, "uncertain", {"ids": {"project_id": pid}})
        except sqlite3.DatabaseError as exc:
            raise BridgeError("state_invalid", "Cannot record checkout cleanup. Git has not run.",
                              ids={"project_id": pid}, next_steps=["Check private state and use a fresh key."]) from exc
        self.pending[pid] = (key, intent)
        try:
            await ws.git(ws.helper.cleanup, project["path"], keep_branch=keep_branch, intent=intent)
        except BridgeError as exc:
            exc.ids["project_id"] = pid
            if not exc.uncertain:
                self.store.db.execute("DELETE FROM worktree_cleanup WHERE operation=?", (key,))
                self.pending.pop(pid, None)
            raise
        try:
            result = self.completed(pid, key, intent)
            if result is None:
                raise BridgeError("state_conflict", "Missing confirmation of worktree cleanup")
            return result
        except (BridgeError, sqlite3.DatabaseError) as exc:
            raise BridgeError("operation_uncertain", "Git finished but local worktree cleanup is pending",
                              uncertain=True, ids={"operation_id": key, "project_id": pid},
                              next_steps=["Retry the same cleanup key after local state is accessible. "
                                          "Restarting the broker also retries acknowledgement."]) from exc
