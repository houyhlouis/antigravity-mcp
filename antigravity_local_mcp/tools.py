"""MCP catalog, argument normalization and result envelopes."""
from .catalog_guidance import DESCRIPTIONS, PROPERTY_HELP
from .errors import BridgeError
from .prompts import ATTACHMENT_LIMIT, EFFORTS, MODES
from .security import json_text
from .tool_inputs import CONDITIONS, LOCATION, OP_KEYS, PENDING, REPO, START_LOCATION, normalize
from .tool_outputs import OUTPUTS

RESULT_LIMIT = 8 << 20
FRAME_LIMIT = 32 << 20
TEXT = {"type": "string", "minLength": 1}
KEY = {**TEXT, "maxLength": 200}
BOOL = {"type": "boolean"}
OFFSET = {"type": "integer", "minimum": 0, "maximum": 2**63-1}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 200}
TASK = {"task_id": KEY}
OP = {"request_id": KEY, "operation_id": KEY}
REQUEST = {"request_id": KEY, "pending_request_id": KEY}
WORKSPACE = {"workdir": TEXT, "project_id": KEY}


def enum(*values):
    return {"type": "string", "enum": list(values)}


def array(items, maximum):
    return {"type": "array", "items": items, "maxItems": maximum}


def obj(props, required=()):
    schema = {"type": "object", "properties": props}
    if required:
        schema["required"] = list(required)
    schema["additionalProperties"] = False
    return schema


def page(limit):
    return {"offset": {**OFFSET, "default": 0}, "limit": {**LIMIT, "default": limit}}


def tool(name, props, required=(), *, read=False, destructive=False, choice=None):
    schema = obj(dict(props), required)
    for field, description in PROPERTY_HELP.get(name, {}).items():
        schema["properties"][field] = {**props[field], "description": description}
    if choice:
        schema.update(choice)
    if name in CONDITIONS:
        schema["allOf"] = [condition for condition, _ in CONDITIONS[name]]
    return {"name": "agy_" + name, "description": DESCRIPTIONS[name], "inputSchema": schema,
            "annotations": {"readOnlyHint": read, "destructiveHint": destructive,
                            "idempotentHint": read or name in ("projects", "start", "send", "interrupt", "settings", "resume", "close"),
                            "openWorldHint": name in ("start", "send", "resume", "respond", "review_request", "sessions",
                                                      "models", "agents", "skills", "usage")},
            "outputSchema": OUTPUTS[name]}


WORKTREE = {**obj({"repo": TEXT, "project_id": KEY, "name": TEXT, "base": TEXT}, ("name",)), **REPO}
INPUT = {"prompt": {**TEXT, "maxLength": 262144}, "context_files": array(TEXT, 20), "images": array(TEXT, 10),
         "output_schema": {"type": "object", "required": ["type"], "properties": {"type": {"const": "object"}}}}
SETTINGS = {"mode": enum(*MODES), "effort": enum(*EFFORTS), "model": TEXT}
CATALOG = [
    tool("status", {"requests_cursor": {**OFFSET, "default": 0}, "requests_limit": {**LIMIT, "default": 50}}, read=True),
    tool("projects", {"action": enum("list", "select", "create"), "path": TEXT, "offset": OFFSET, "limit": LIMIT}),
    tool("models", {"refresh": BOOL}, read=True),
    tool("agents", WORKSPACE, read=True),
    tool("usage", {"refresh": BOOL}, read=True),
    tool("skills", WORKSPACE, read=True, choice=LOCATION),
    tool("capabilities", TASK, ("task_id",), read=True),
    tool("start", {**OP, **INPUT, **WORKSPACE, **SETTINGS, "worktree": WORKTREE, "name": TEXT,
                   "engine": {**enum("acp", "headless"), "default": "acp"},
                   "add_dirs": array(TEXT, 8), "agent": TEXT, "sandbox": BOOL,
                   "timeout_seconds": {"type": "integer", "minimum": 1}},
         ("prompt",), destructive=True, choice=START_LOCATION),
    tool("send", {**TASK, **OP, **INPUT, **SETTINGS, "steer": BOOL, "expected_turn_id": KEY},
         ("task_id", "prompt"), destructive=True, choice=OP_KEYS),
    tool("interrupt", {**TASK, **OP, "expected_turn_id": KEY}, ("task_id", "expected_turn_id"), choice=OP_KEYS),
    tool("events", {**TASK, "task_ids": {**array(KEY, 50), "minItems": 1}, "after": OFFSET, "cursor": OFFSET,
                    "limit": LIMIT, "wait_seconds": {"type": "number", "minimum": 0, "maximum": 25, "default": 0},
                    "view": enum("default", "compact", "outcome"), "include_thoughts": {**BOOL, "default": False}}, read=True),
    tool("get", {**TASK, "view": enum("default", "compact", "result", "artifact"),
                 "turn_id": KEY, "artifact_id": KEY, "offset": OFFSET,
                 "limit": {"type": "integer", "minimum": 1, "maximum": 1048576}}, ("task_id",), read=True),
    tool("list", {**page(50), "include_archived": {**BOOL, "default": False}}, read=True),
    tool("requests", {**TASK, "cursor": {**OFFSET, "default": 0}, "limit": {**LIMIT, "default": 50}}, read=True),
    tool("respond", {**REQUEST, "response": {"type": "object"}}, ("response",), choice=PENDING, destructive=True),
    tool("review_request", REQUEST, choice=PENDING, destructive=True),
    tool("settings", {**TASK, **OP, **SETTINGS}, ("task_id",), choice=OP_KEYS),
    tool("resume", {**TASK, **OP, "replay_history": BOOL}, ("task_id",), choice=OP_KEYS),
    tool("close", {**TASK, **OP, "action": enum("close", "archive", "unarchive", "forget")},
         ("task_id",), destructive=True, choice=OP_KEYS),
    tool("sessions", {**WORKSPACE, **OP, "action": enum("list", "import"), "session_id": KEY, "confirm_not_open": BOOL},
         ("action",), choice=LOCATION),
    tool("history", {**TASK, **page(20)}, ("task_id",), read=True),
    tool("diff", {**TASK, "offset": OFFSET, "limit": LIMIT, "turn_id": KEY, "format": enum("patch", "stat")},
         ("task_id",), read=True),
    tool("worktrees", {**OP, **TASK, "action": enum("plan", "create", "inspect", "handoff", "cleanup"),
                       "repo": TEXT, "project_id": KEY, "name": TEXT, "base": TEXT,
                       "plan_id": KEY, "path": TEXT, "keep_branch": BOOL}, ("action",), destructive=True),
]
BY_NAME = {t["name"]: t for t in CATALOG}


def catalog(version):
    return CATALOG if version >= "2025-06-18" else [{k: v for k, v in t.items() if k != "outputSchema"} for t in CATALOG]


def arguments(name, values):
    if not isinstance(name, str) or name not in BY_NAME:
        raise BridgeError("invalid_arguments", "Unknown tool")
    if isinstance(values, dict) and isinstance(values.get("images"), list) and len(values["images"]) > 10:
        raise BridgeError("invalid_arguments", ATTACHMENT_LIMIT)
    args = normalize(name[4:], values, BY_NAME[name]["inputSchema"])
    if "prompt" in args:
        try:
            size = len(args["prompt"].encode())
        except UnicodeEncodeError as exc:
            raise BridgeError("invalid_arguments", "Prompt must be valid UTF-8 text") from exc
        if size > 262144:
            raise BridgeError("invalid_arguments", "Prompt exceeds 256 KiB")
    return args


def result(value, structured=True):
    payload = {"content": [{"type": "text", "text": json_text(value)}]}
    if structured:
        payload["structuredContent"] = value
    if not value["ok"]:
        payload["isError"] = True
    if len(json_text(payload).encode()) > RESULT_LIMIT:
        return result(failure(BridgeError("result_too_large", "Request a smaller page or an artifact")), structured)
    return payload


def success(data):
    return {"ok": True, "result_version": 1, **data}


def failure(exc):
    return {"ok": False, "result_version": 1, "error": exc.to_dict()}
