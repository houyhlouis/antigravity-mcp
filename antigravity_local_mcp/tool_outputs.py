"""Version 1 response contracts. Keep public properties flat and extensions open."""

STRING = {"type": "string"}
BOOL = {"type": "boolean"}
ARRAY = {"type": "array"}
OBJ = {"type": "object"}
INTEGER = {"type": "integer"}
ERROR = {"type": "object", "required": ["code", "message", "retryable", "uncertain", "next_steps", "ids"],
         "properties": {"code": {**STRING, "minLength": 1}, "message": STRING, "retryable": BOOL,
                        "uncertain": BOOL, "next_steps": {"type": "array", "items": STRING}, "ids": OBJ}}


def requires(*fields):
    return {"required": list(fields)}


def output(fields, *variants, extra=()):
    # Each alternative represents a complete payload. Extra required fields
    # can describe a variant without changing the released root property set.
    success = {"properties": {"ok": {"const": True}}}
    if variants:
        success["anyOf"] = list(variants)
    else:
        success.update(requires(*fields, *extra))
    failure = {"properties": {"ok": {"const": False}, "error": ERROR}, "required": ["error"]}
    return {"type": "object", "properties": {"ok": BOOL, "result_version": {"const": 1},
                                             "error": {"type": ["object", "null"]}, **fields},
            "required": ["ok", "result_version"], "oneOf": [success, failure]}


# A forgotten task has the same minimal receipt on every previously bound key.
FORGOTTEN = {**requires("task_id", "forgotten"), "properties": {"forgotten": {"const": True}}}
TASK = requires("task_id", "status")
TASK_RESULT = output({"task_id": STRING, "status": STRING}, TASK, FORGOTTEN)
ENCODED = {"encoding": {"enum": ["utf-8", "base64"]}, "sha256": STRING}
PATCH = {**ENCODED, "patch": STRING}
OUTPUTS = {
    "status": output({"agy_path": STRING, "version": {"type": ["string", "null"]}, "acp_available": BOOL,
                      "live_sessions": INTEGER, "pending_requests": ARRAY, "signed_in": {"type": ["boolean", "null"]}},
                     extra=("requests_cursor", "requests_has_more")),
    "projects": output({"projects": ARRAY, "project_id": STRING, "path": STRING},
                       requires("projects", "has_more"), requires("project_id", "path")),
    "models": output({"models": ARRAY, "defaults": OBJ}),
    "agents": output({"agents": ARRAY}),
    "usage": output({"groups": ARRAY}, extra=("credits", "credits_error")),
    "skills": output({"skills": ARRAY}),
    "capabilities": output({"task_id": STRING, "available_modes": ARRAY, "available_models": ARRAY,
                            "session_capabilities": OBJ}, extra=("available_commands",)),
    "start": TASK_RESULT,
    "send": TASK_RESULT,
    "interrupt": TASK_RESULT,
    "events": output({"events": ARRAY, "cursor": INTEGER, "has_more": BOOL, "tasks": ARRAY}, extra=("pending_requests",)),
    "get": output({"task_id": STRING, "status": STRING, "final_message": STRING, "evidence_complete": BOOL,
                   "artifact_id": STRING, "content": STRING, **ENCODED},
                  requires("task_id", "status", "project_id"),
                  requires("task_id", "status", "turn_id", "final_message", "evidence_complete"),
                  requires("artifact_id", "content", "encoding", "sha256", "offset", "next_offset", "total_chars")),
    "list": output({"tasks": ARRAY, "has_more": BOOL}),
    "requests": output({"requests": ARRAY, "cursor": INTEGER, "has_more": BOOL}),
    "respond": output({"request_id": STRING, "answered": BOOL, "decision": OBJ}),
    "review_request": output({"request_id": STRING, "answered": BOOL},
                             {**requires("request_id", "answered"), "properties": {"answered": {"const": False}}},
                             requires("request_id", "answered", "decision")),
    "settings": output({"task_id": STRING}, requires("task_id", "mode", "model", "effort"), FORGOTTEN),
    "resume": output({"task_id": STRING, "reconciliation": OBJ}, requires("task_id", "status", "reconciliation"), FORGOTTEN),
    "close": output({"task_id": STRING}, TASK, FORGOTTEN),
    "sessions": output({"sessions": ARRAY, "task_id": STRING}, requires("sessions"), TASK, FORGOTTEN),
    "history": output({"turns": ARRAY, "has_more": BOOL}),
    "diff": output({"files": ARRAY, "artifact_id": STRING, **PATCH},
                   requires("files", "sha256", "offset", "next_offset", "patch", "encoding"),
                   requires("files", "sha256", "offset", "next_offset", "stat")),
    "worktrees": output({"project_id": STRING, "plan_id": STRING, **PATCH},
                        requires("plan_id", "path", "branch", "base_commit"),
                        requires("project_id", "path", "kind", "branch", "base_commit"),
                        requires("project_id", "path", "dirty", "changes"),
                        requires("project_id", "artifact_id", "encoding", "sha256", "patch"),
                        requires("project_id", "path", "removed", "branch_kept")),
}
