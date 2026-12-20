"""The same action and selector cases run in process and through the MCP clients."""
import unittest
from unittest.mock import patch

from antigravity_local_mcp.contract import MCP_VERSIONS
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.schema import validate
from antigravity_local_mcp.tools import arguments, catalog, failure, success
from tests import catalog_trial
from tests.helpers import Harness


def input_cases(workdir):
    """Yield (tool, arguments, valid shape). Missing IDs avoid launching turns."""
    folder = {"workdir": str(workdir)}
    project = {"project_id": "missing-project"}
    task = {"task_id": "missing-task"}
    turn = {"expected_turn_id": "turn-1"}
    start = {**project, "prompt": "Start"}
    send = {**task, "prompt": "Continue"}
    session = {**project, "action": "import", "session_id": "missing-session", "confirm_not_open": True}
    tree = {"action": "plan", "name": "branch"}
    result = {**task, "view": "result"}
    page = {**task, "view": "artifact", "artifact_id": "missing-artifact"}
    both = {"operation_id": "same", "request_id": "same"}
    pending = {"request_id": "missing-request", "pending_request_id": "missing-request"}
    rows = {
        "status": ([{}], [{"requests_limit": 0}]),
        "projects": (
            [{}, {"action": "list", "offset": 0, "limit": 1},
             {"action": "select", "path": str(workdir)}, {"action": "create", "path": str(workdir)}],
            [{"path": str(workdir)}, {"action": "list", "path": str(workdir)}, {"action": "select"},
             {"action": "create"}, {"action": "select", "path": str(workdir), "offset": 0},
             {"action": "create", "path": str(workdir), "limit": 2}]),
        "agents": ([{}, folder, project], [{**folder, **project}]),
        "models": ([{}], [{"refresh": 1}]),
        "usage": ([{}], [{"refresh": "true"}]),
        "skills": ([folder, project], [{}, {**folder, **project}]),
        "capabilities": ([task], [{}]),
        "start": (
            [{**start, **both}, {**start, "engine": "headless", "timeout_seconds": 1, "images": [],
                                "operation_id": "headless", "output_schema": {"type": "object"}},
             {"prompt": "Start", "request_id": "tree", "worktree": {**project, "name": "branch"}}],
            [start, {**start, **both, **folder}, {**start, **both, "worktree": {"repo": str(workdir), "name": "a"}},
             {"prompt": "Start", **both}, {"prompt": "Start", **both, "worktree": {"name": "a"}},
             {"prompt": "Start", **both, "worktree": {"name": "a", "repo": str(workdir), **project}},
             {**start, **both, "timeout_seconds": 1},
             {**start, **both, "engine": "headless", "images": ["attachment.png"]},
             {**start, **both, "engine": "acp", "output_schema": {"type": "object"}}]),
        "send": (
            [{**send, "request_id": "send", "steer": False, **turn},
             {**send, "operation_id": "structured", "images": [], "output_schema": {"type": "object"}},
             {**send, "operation_id": "deadline", "timeout_seconds": 17},
             {**send, "request_id": "timed", "operation_id": "timed", "timeout_seconds": 1, "steer": False,
              **turn, "images": [], "output_schema": {"type": "object"}},
             {**send, "operation_id": "steer", "steer": True, **turn}],
            [send, {**send, **both, "steer": True},
             *[{**send, **both, "timeout_seconds": v} for v in (0, -1, True, False, 1.5, "17", None, [], {})],
             {**send, **both, "steer": True, **turn, "timeout_seconds": 17},
             {**send, **both, "images": ["attachment.png"], "timeout_seconds": 17},
             {**send, **both, "engine": "headless", "timeout_seconds": 17},
             {**send, **both, "steer": True, **turn, "output_schema": {"type": "object"}},
             {**send, **both, "images": ["attachment.png"], "output_schema": {"type": "object"}}]),
        "interrupt": ([{**task, **turn, "request_id": "interrupt"}], [{**task, **both}, {**task, **turn}]),
        "events": (
            [{}, {**task, "view": "compact"}, {"view": "outcome", "task_ids": ["missing-task"]},
             {"view": "default", "after": 0, "cursor": 0}],
            [{"task_ids": []}, {**task, "task_ids": ["other"]}]),
        "get": (
            [task, {**task, "view": "default"}, {**task, "view": "compact"}, result,
             {**result, "turn_id": "turn-1"}, {**page, "offset": 0, "limit": 20}],
            [{**task, "view": "artifact"}, {**task, "artifact_id": "a"}, {**task, "turn_id": "turn-1"},
             {**task, "view": "default", "offset": 0}, {**task, "view": "compact", "limit": 1},
             {**result, "artifact_id": "a"}, {**result, "limit": 1}, {**page, "turn_id": "turn-1"}]),
        "list": ([{}], [{"limit": True}]),
        "requests": ([{}], [{"cursor": -1}]),
        "respond": ([{**pending, "response": {"decision": "deny"}}], [pending, {"response": {}}]),
        "review_request": ([pending], [{}]),
        "settings": ([{**task, "operation_id": "settings", "mode": "plan"}], [{**task, **both}, {**task, "mode": "plan"}]),
        "resume": ([{**task, "operation_id": "resume", "replay_history": True}], [task]),
        "close": ([{**task, "action": a, "operation_id": a} for a in ("close", "archive", "unarchive", "forget")], [task]),
        "sessions": (
            [{**folder, "action": "list"}, {**session, "request_id": "import", "operation_id": "import"}],
            [folder, {"action": "list"}, {**folder, **project, "action": "list"},
             {**project, "action": "list", "operation_id": "k"}, {**project, "action": "list", "confirm_not_open": False},
             session, {**session, **both, "confirm_not_open": False}, {**session, **both, **folder},
             {**project, "action": "import", "confirm_not_open": True, **both}]),
        "history": ([task], [{**task, "offset": -1}]),
        "diff": ([task], [{**task, "format": "unknown"}]),
        "worktrees": (
            [{**tree, **project, "base": "HEAD"}, {**tree, "repo": str(workdir)},
             {"action": "create", "plan_id": "missing-plan", "operation_id": "create", "request_id": "create"},
             {"action": "inspect", **project}, {"action": "inspect", "path": str(workdir)},
             {"action": "handoff", **task}, {"action": "handoff", **project},
             {"action": "cleanup", **project, "keep_branch": True, "request_id": "cleanup", "operation_id": "cleanup"}],
            [tree, {"action": "plan", **project}, {**tree, **project, "repo": str(workdir)}, {**tree, **project, **both},
             {"action": "create"}, {"action": "create", "plan_id": "p"}, {"action": "create", **both},
             {"action": "create", **both, "plan_id": "p", **project},
             {"action": "inspect"}, {"action": "inspect", **project, "path": str(workdir)},
             {"action": "inspect", **project, "operation_id": "k"}, {"action": "handoff"},
             {"action": "handoff", **task, **project}, {"action": "handoff", **task, "keep_branch": False},
             {"action": "cleanup", **project}, {"action": "cleanup", **both},
             {"action": "cleanup", **project, **both, "plan_id": "p"}]),
    }
    for tool, (good, bad) in rows.items():
        for values in good:
            yield "agy_" + tool, values, True
        for values in bad:
            yield "agy_" + tool, values, False


def conflicts():
    """JSON Schema cannot compare sibling values. The adapter and broker must."""
    yield "agy_events", {"after": 1, "cursor": 2}
    yield "agy_send", {"task_id": "missing-task", "prompt": "Continue", "timeout_seconds": 17,
                       "request_id": "a", "operation_id": "b"}
    yield "agy_close", {"task_id": "missing-task", "request_id": "a", "operation_id": "b"}
    yield "agy_review_request", {"request_id": "a", "pending_request_id": "b"}
    yield "agy_respond", {"request_id": "a", "pending_request_id": "b", "response": {"decision": "deny"}}
    yield "agy_worktrees", {"action": "cleanup", "project_id": "p", "request_id": "a", "operation_id": "b"}
    yield "agy_sessions", {"action": "import", "session_id": "s", "project_id": "p", "confirm_not_open": True,
                           "request_id": "a", "operation_id": "b"}


class ToolInputs(Harness):
    async def test_impossible_options_never_register_plan_or_dispatch(self):
        key = {"prompt": "Start", "request_id": "safe-to-reuse"}
        with patch.object(self.service.workspaces, "plan") as plan:
            for location in ({"workdir": str(self.work)}, {"worktree": {"repo": str(self.work), "name": "branch"}}):
                for options in ({"engine": "headless", "images": ["attachment.png"]},
                                {"output_schema": {"type": "object"}}, {"engine": "acp", "timeout_seconds": 1}):
                    with self.subTest(location=location, options=options), self.assert_code("invalid_arguments"):
                        await self.service.call("agy_start", {**key, **location, **options})
            plan.assert_not_called()
        self.assertEqual((await self.call("projects"))["projects"], [])
        self.assertEqual((await self.call("list"))["tasks"], [])
        self.assertFalse(self.native())

    async def test_emitted_shapes_normalization_and_broker_dispatch(self):
        schemas = [{t["name"]: t["inputSchema"] for t in catalog(v)} for v in MCP_VERSIONS]
        for name, args, valid in input_cases(self.work):
            with self.subTest(name=name, args=args):
                if valid:
                    normalized = arguments(name, args)
                    for revision in schemas:
                        validate(args, revision[name])
                        validate(normalized, revision[name])
                    self.assertEqual(arguments(name, normalized), normalized)
                    try:
                        await self.call(name[4:], **args)
                    except BridgeError as exc:
                        # Valid shapes still require real tasks, requests and managed checkouts.
                        self.assertIn(exc.code, {"not_found", "optional_capability_unavailable", "worktree_refused"})
                else:
                    for revision in schemas:
                        with self.assert_code("invalid_arguments"):
                            validate(args, revision[name])
                    with self.assert_code("invalid_arguments"):
                        arguments(name, args)
                    with self.assert_code("invalid_arguments"):
                        await self.service.call(name, args)
        for name, args in conflicts():
            with self.subTest(name=name, args=args):
                for revision in schemas:
                    validate(args, revision[name])
                with self.assert_code("invalid_arguments"):
                    arguments(name, args)
                with self.assert_code("invalid_arguments"):
                    await self.service.call(name, args)


def successful_shapes():
    """Minimal witnesses for each result variant, independent of the schema builders."""
    task = {"task_id": "task", "status": "running"}
    encoded = {"encoding": "utf-8", "sha256": "0" * 64}
    page = {"offset": 0, "next_offset": None}
    project = {"project_id": "p", "path": "/checkout"}
    branch = {"path": "/checkout", "branch": "agy/name", "base_commit": "base"}
    answered = {"request_id": "request", "answered": True, "decision": {}}
    yield "status", {"agy_path": "/agy", "version": None, "acp_available": False, "signed_in": None,
                     "live_sessions": 0, "pending_requests": [], "requests_cursor": 0, "requests_has_more": False}
    yield "projects", {"projects": [], "has_more": False}
    yield "projects", project
    yield "models", {"models": [], "defaults": {}}
    yield "agents", {"agents": []}
    yield "usage", {"groups": [], "credits": None, "credits_error": None}
    yield "skills", {"skills": []}
    yield "capabilities", {"task_id": "task", "available_modes": [], "available_models": [],
                            "session_capabilities": {}, "available_commands": []}
    for name in ("start", "send", "interrupt", "close", "sessions"):
        yield name, task
    for name in ("start", "send", "interrupt", "close", "sessions", "settings", "resume"):
        yield name, {"task_id": "task", "forgotten": True}
    yield "events", {"tasks": [], "events": [], "pending_requests": [], "cursor": 0, "has_more": False}
    yield "get", {**task, "project_id": "p"}
    yield "get", {**task, "turn_id": "turn-1", "final_message": "", "evidence_complete": False}
    yield "get", {**page, **encoded, "artifact_id": "a", "content": "", "total_chars": 0}
    yield "list", {"tasks": [], "has_more": False}
    yield "requests", {"requests": [], "cursor": 0, "has_more": False}
    yield "respond", answered
    yield "review_request", answered
    yield "review_request", {"request_id": "request", "answered": False}
    yield "settings", {"task_id": "task", "mode": None, "model": None, "effort": None}
    yield "resume", {**task, "reconciliation": {}}
    yield "sessions", {"sessions": []}
    yield "history", {"turns": [], "has_more": False}
    yield "diff", {**page, **encoded, "files": [], "patch": ""}
    yield "diff", {**page, "sha256": "0" * 64, "files": [], "stat": ""}
    yield "worktrees", {**branch, "plan_id": "plan"}
    yield "worktrees", {**branch, **project, "kind": "worktree"}
    yield "worktrees", {**project, "dirty": None, "changes": []}
    yield "worktrees", {**encoded, "project_id": "p", "artifact_id": "a", "patch": ""}
    yield "worktrees", {**project, "removed": False, "branch_kept": True}


class ToolOutputs(unittest.TestCase):
    def test_released_properties_and_error_branches(self):
        error = failure(BridgeError("invalid_arguments", "Invalid input"))
        for version in MCP_VERSIONS:
            for tool in catalog(version):
                name = tool["name"]
                original = catalog_trial.TOOLS[name]
                with self.subTest(version=version, name=name):
                    released = original["inputSchema"]["properties"].keys()
                    expected = released | {"timeout_seconds"} if name == "agy_send" else released
                    self.assertEqual(tool["inputSchema"]["properties"].keys(), expected)
                    if version < "2025-06-18":
                        self.assertNotIn("outputSchema", tool)
                        continue
                    schema = tool["outputSchema"]
                    self.assertEqual(schema["properties"].keys(), original["outputSchema"]["properties"].keys())
                    with self.assertRaises(BridgeError):
                        validate(success({}), schema)
                    validate({**error, "new_field": 1}, schema)
                    for field in error["error"]:
                        incomplete = dict(error["error"])
                        del incomplete[field]
                        with self.assertRaises(BridgeError):
                            validate({**error, "error": incomplete}, schema)
                    for change in ({"error": None}, {"error": {"code": "x"}}, {"ok": 0}, {"result_version": 2}):
                        with self.assertRaises(BridgeError):
                            validate({**error, **change}, schema)

    def test_all_success_variants_need_their_own_fields(self):
        for revision in ("2025-06-18", "2025-11-25"):
            schemas = {t["name"][4:]: t["outputSchema"] for t in catalog(revision)}
            seen = set()
            for name, fields in successful_shapes():
                seen.add(name)
                schema = schemas[name]
                with self.subTest(revision=revision, name=name, fields=fields):
                    validate(success(fields), schema)
                    validate(success({**fields, "future_field": True, "error": None}), schema)
                    for key in fields:
                        reduced = dict(fields)
                        del reduced[key]
                        with self.assertRaises(BridgeError, msg=f"Missing {key}"):
                            validate(success(reduced), schema)
                    if "forgotten" in fields:
                        for other in (1, None, False):
                            with self.assertRaises(BridgeError):
                                validate(success({**fields, "forgotten": other}), schema)
            self.assertEqual(seen, schemas.keys())
