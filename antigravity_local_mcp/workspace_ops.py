"""Repository-wide claim checks, managed worktree receipts and exact patch artifacts."""
import hashlib
import json
import os
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .checkout_cleanup import CheckoutCleanup
from .errors import BridgeError
from .observed_diff import git_evidence, observed_diff
from .security import json_text, overlaps, private_file, project_path
from .store import encoded_content
from .worktrees import WorktreeHelper, repository_location


def intersects(left, right):
    return any(overlaps(a, b) for a in left for b in right)


def scope(paths):
    """Persist the checkout identity at admission, before an agent can change metadata."""
    roots = set(map(str, paths))
    for path in paths:
        try:
            location = repository_location(path)
        except BridgeError:
            # A coding task may legitimately repair a broken repository. Git
            # operations themselves require a successfully verified location.
            continue
        if location:
            roots.update(location.values())
    return sorted(roots)


class Workspaces:
    def __init__(self, service):
        self.service, self.store = service, service.store
        self._helper = None
        self.busy = {}
        self.guards = ContextVar("worktree_claim_guards", default=())
        self.cleanup = CheckoutCleanup(self)

    @property
    def helper(self):
        if self._helper is None:
            config = self.service.config
            self._helper = WorktreeHelper(git_binary=config.git_binary, worktree_root=config.worktree_root,
                                          private_dir=self.store.directory)
        return self._helper

    def project(self, args):
        if "project_id" in args:
            return self.store.project_for_id(args["project_id"])
        return self.store.project(project_path(self.service.config, args.get("workdir") or args["repo"]))

    def discovery_path(self, args):
        """Check a native query's scope without registering a folder or merging old IDs."""
        if "project_id" in args:
            project = self.store.project_for_id(args["project_id"], merge_aliases=False)
            return str(project_path(self.service.config, project["path"]))
        if "workdir" in args:
            path = project_path(self.service.config, args["workdir"])
            # Preserve the collision checks on case-insensitive path spellings.
            self.store.project_at_path(path, merge_aliases=False)
            return str(path)
        return None

    def check_admission(self, paths):
        if self.busy:
            roots = scope(paths)
            for active in self.busy.values():
                if intersects(roots, active):
                    raise BridgeError("workspace_busy", "A repository operation is using this workspace",
                                      next_steps=["Wait for the operation to finish."])

    def observe_claims(self, task):
        if not self.busy or not task["claims"]:
            return
        paths = [c["path"] for c in task["claims"]] + task.get("_repo_scope", [])
        for interrupted, roots in self.busy.items():
            if intersects(roots, paths):
                interrupted.set()

    def active_claims(self):
        """Include a reservation even between session allocation and the first task save."""
        reserved = self.service.reserved
        owners = {t["task_id"]: t for t in self.store.claimants(reserved)}
        for tid, session in self.service.sessions.items():
            task = session.task
            if task["status"] != "archived" and (tid in reserved or task["claims"]):
                owners.setdefault(tid, task)
        for tid, task in owners.items():
            claims = list(task["claims"])
            claims.extend({"path": p, "kind": "starting"} for p in reserved.get(tid, ()))
            if claims:
                yield task, claims

    async def git(self, method, *args, **kwargs):
        guards = self.guards.get()
        def check():
            if any(guard.is_set() for guard in guards):
                raise BridgeError("workspace_busy", "Native background activity claimed this repository during the operation")
        try:
            value = await self.service.workers.run(self.helper.guarded, check, method, *args, **kwargs)
        except BridgeError as exc:
            if any(g.is_set() for g in guards):
                raise BridgeError("workspace_busy", "Native background activity claimed this repository",
                                  uncertain=exc.uncertain, **exc.extra) from exc
            raise
        # A completed create/cleanup is authoritative and must be registered.
        if method not in (self.helper.create, self.helper.cleanup):
            check()
        return value

    def check_claims(self, roots):
        if any(intersects(roots, other) for other in self.busy.values()):
            raise BridgeError("workspace_busy", "Another repository operation is in progress")
        for task, claims in self.active_claims():
            paths = [c["path"] for c in claims]
            held = [*task.get("_repo_scope", []), *scope(paths)]
            if intersects(roots, held):
                raise BridgeError("workspace_busy", f"{task['name']} reserves this repository or one of its worktrees",
                                  ids={"blocking_task_id": task["task_id"]}, claims=claims,
                                  next_steps=["Wait for the task or close it with agy_close."])

    @contextmanager
    def fence(self, roots):
        roots = list(roots)
        self.check_claims(roots)
        interrupted = threading.Event()
        self.busy[interrupted] = roots
        token = self.guards.set((*self.guards.get(), interrupted))
        try:
            yield
        finally:
            self.guards.reset(token)
            del self.busy[interrupted]

    def protected_location(self, path):
        path = project_path(self.service.config, path)
        location = repository_location(path)
        if location:
            project_path(self.service.config, location["repo"])
        return location

    def require_enabled(self):
        if not self.service.config.worktrees:
            raise BridgeError("optional_capability_unavailable", "Worktrees are disabled in the operator configuration")

    async def plan(self, args, *, create=False, operation=None):
        self.require_enabled()
        repo = self.project(args)["path"]
        self.check_claims([repo])
        location = self.protected_location(repo)
        if not location:
            raise BridgeError("worktree_refused", "Select a Git working tree")
        with self.fence(location.values()):
            plan = await self.git(self.helper.plan, repo, args["name"], args.get("base", "HEAD"))
            self.check_target(plan["path"])
            self.store.db.execute("INSERT OR REPLACE INTO worktree_plans VALUES(?,?)", (plan["plan_id"], json_text(plan)))
            if create:
                # The destination may be underneath a separately claimed add_dir.
                with self.fence([plan["path"]]):
                    return await self.create(plan, operation)
            return plan

    def check_target(self, path):
        project_path(self.service.config, path, allow_missing=True)

    async def create(self, plan, operation):
        self.check_target(plan["path"])
        metadata = {k: plan[k] for k in ("repo", "branch", "base_commit", "git_common_dir")}
        metadata["checkout_id"] = str(uuid.uuid4())
        if operation:
            existing = self.store.project_at_path(plan["path"])
            project_id = existing["project_id"] if existing else self.store.project_id(plan["path"])
            self.store.finish(operation, "uncertain", {"ids": {"project_id": project_id}})
        try:
            result = await self.git(self.helper.create, plan, checkout_id=metadata["checkout_id"])
        except BridgeError as exc:
            if exc.uncertain:
                project = self.store.project(plan["path"], metadata)
                exc.ids["project_id"] = project["project_id"]
            raise
        with self.store.atomic():
            project = self.store.project(result["path"], metadata)
            if operation:
                self.store.finish(operation, "uncertain", {"ids": {"project_id": project["project_id"]}})
        return project

    async def worktrees(self, a):
        self.require_enabled()
        action = a["action"]
        if action == "plan":
            return await self.plan(a)
        if action == "create":
            plan = self.store.one("SELECT data FROM worktree_plans WHERE id=?", a["plan_id"])
            with self.fence([plan["repo"], plan["git_common_dir"], plan["path"]]):
                return await self.create(plan, a["request_id"])
        tid = a.get("task_id")
        if tid:
            task = self.service.task(tid)
            self.service.check_checkout(task)
            project = self.project({"project_id": task["project_id"]})
        elif "project_id" in a:
            project = self.project(a)
        else:
            path = str(project_path(self.service.config, a["path"], allow_missing=True))
            registered = self.store.project_at_path(path)
            if registered and registered["kind"] == "worktree":
                project = registered
            else:
                info = self.helper.registration(path)
                project = {**info, "project_id": self.store.project_id(path), "kind": "worktree"}
        if project["kind"] != "worktree":
            raise BridgeError("worktree_refused", "Select a registered managed worktree")
        path = project["path"]
        with self.fence([path, project["repo"], project["git_common_dir"]]):
            if action == "inspect":
                inspected = await self.git(self.helper.inspect, path)
                if "path" in a and (not registered or not registered.get("checkout_id")):
                    self.store.project(path, {**{k: project[k] for k in ("repo", "branch", "base_commit", "git_common_dir")},
                                             "checkout_id": project.get("checkout_id") or str(uuid.uuid4())})
                return {**inspected, "project_id": project["project_id"]}
            if action == "cleanup":
                return await self.cleanup.run(project, a["request_id"], a.get("keep_branch", False))
            change = await self.git(self.helper.handoff, path, project["base_commit"])
            return {**self.patch_result(change, tid, project["project_id"], a, always_store=True),
                    "project_id": project["project_id"], **({"task_id": tid} if tid else {})}

    def patch_result(self, change, tid, project_id, args, *, always_store=False):
        patch = change["patch"]
        text, encoding = encoded_content(patch)
        offset = args.get("offset", 0)
        end = min(len(text), offset + args.get("limit", len(text)))
        result = {**change, "patch": text[offset:end], "encoding": encoding, "offset": offset,
                  "next_offset": end if end < len(text) else None, "total_chars": len(text), "size_bytes": len(patch)}
        if always_store or len(patch) > 4096:
            result.update(self.store.artifact(tid, patch, project_id=project_id))
        return result

    async def diff(self, a):
        task = self.service.task(a["task_id"])
        self.service.check_checkout(task)
        if task["activity"] == "turn" or task["status"] in ("starting", "interrupting"):
            raise BridgeError("state_conflict", "Wait for the turn to finish before requesting a diff")
        path = task["workdir"]
        turn = self.store.turn(task["task_id"], a["turn_id"]) if "turn_id" in a else None
        # Refuse known claims before opening any repository metadata.
        self.check_claims([path, *task.get("_repo_scope", [])])
        location = self.protected_location(path)
        roots = [*task.get("_repo_scope", []), *(location or {}).values()]
        with self.fence([path, *roots]):
            stat = a.get("format") == "stat"
            if location:
                change = await self.git(self.helper.diff, path,
                    base=(task.get("worktree") or {}).get("base_commit"), stat_only=stat)
                change.update(git_evidence(task, change))
            else:
                change = self.observed_diff(task, turn, stat)
            if "patch" in change:
                return self.patch_result(change, task["task_id"], None, a)
            text = change["stat"]
            offset = a.get("offset", 0)
            end = min(len(text), offset+a.get("limit", len(text)))
            return {**change, "stat": text[offset:end], "offset": offset, "next_offset": end if end < len(text) else None}

    def observed_diff(self, task, turn, stat_only):
        tid = task["task_id"]
        turns = [turn] if turn else self.store.rows("SELECT data FROM turns WHERE task=? ORDER BY number", tid)
        return observed_diff(Path(task["workdir"]), task["engine"], turn["turn_id"] if turn else None,
                             self.observations(tid, turns), stat_only)

    def observations(self, tid, turns):
        for turn in turns:
            for file in turn["files"]:
                if "artifact_id" not in file:
                    yield {"path": file.get("path")}
                    continue
                blob = self.store.artifact_path(tid, file["artifact_id"])
                with os.fdopen(private_file(blob, os.O_RDONLY), "rb") as stream:
                    data = stream.read()
                if hashlib.sha256(data).hexdigest() != file["artifact_id"]:
                    raise BridgeError("state_invalid", "Stored artifact does not match its SHA-256")
                yield json.loads(data)
