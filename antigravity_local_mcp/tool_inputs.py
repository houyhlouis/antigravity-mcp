"""Action and selector predicates for tools/list and tools/call."""
from .errors import BridgeError
from .schema import validate


def choices(*fields):
    return [{"required": [field]} for field in fields]


OP_FIELDS = ("request_id", "operation_id")
WORKSPACE_FIELDS = ("workdir", "project_id")
OP_KEYS = {"anyOf": choices(*OP_FIELDS)}
LOCATION = {"oneOf": choices(*WORKSPACE_FIELDS)}
START_LOCATION = {"oneOf": choices(*WORKSPACE_FIELDS, "worktree")}
PENDING = {"anyOf": choices("request_id", "pending_request_id")}
REPO = {"oneOf": choices("project_id", "repo")}


def without(*fields):
    return {"properties": dict.fromkeys(fields, False)}


def worktree_action(action, required=(), *, selector=(), optional=(), keyed=False):
    """Close each branch over its own fields. Root properties supply the types."""
    fields = (*required, *selector, *optional)
    if keyed:
        fields += OP_FIELDS
    branch = {"properties": {"action": {"const": action}}}
    if selector and not (required or optional or keyed):
        # Inspect and handoff have exactly an action and one selector.
        branch["maxProperties"] = 2
    else:
        branch["properties"].update({field: {} for field in fields})
        branch["additionalProperties"] = False
    if required:
        branch["required"] = list(required)
    if selector:
        branch["oneOf"] = choices(*selector)
    if keyed:
        branch.update(OP_KEYS)
    return branch


WORKTREES = [
    worktree_action("plan", ("name",), selector=("repo", "project_id"), optional=("base",)),
    worktree_action("create", ("plan_id",), keyed=True),
    worktree_action("inspect", selector=("project_id", "path")),
    worktree_action("handoff", selector=("task_id", "project_id")),
    worktree_action("cleanup", ("project_id",), optional=("keep_branch",), keyed=True),
]


def worktree_error(values):
    action = values["action"]
    branch = next(b for b in WORKTREES if b["properties"]["action"]["const"] == action)
    selectors = [v["required"][0] for v in branch.get("oneOf", ())]
    if values.keys() - branch["properties"].keys() - set(selectors):
        return f"Unexpected field for {action}"
    if "oneOf" in branch:
        try:
            validate(values, {"oneOf": branch["oneOf"]})
        except BridgeError:
            return "Supply exactly one of " + ", ".join(selectors)
    return f"Missing required field for {action}"


VIEWS = [
    {"properties": {"view": {"enum": ["default", "compact"]}, "turn_id": False,
                    "artifact_id": False, "offset": False, "limit": False}},
    {"properties": {"view": {"const": "result"}, "artifact_id": False, "offset": False, "limit": False},
     "required": ["view"]},
    {"properties": {"view": {"const": "artifact"}, "turn_id": False}, "required": ["view", "artifact_id"]},
]


def view_error(values):
    for branch in VIEWS:
        props = branch["properties"]
        try:
            validate(values.get("view", "default"), props["view"])
        except BridgeError:
            continue
        if set(branch.get("required", ())) - values.keys() or ("artifact_id" in values and props.get("artifact_id") is False):
            return "artifact view requires artifact_id"
        if "turn_id" in values and props.get("turn_id") is False:
            return "turn_id applies to result view"
        return "Paging applies to artifact view"


PROJECTS = {"oneOf": [
    {"properties": {"action": {"const": "list"}, "path": False}},
    {"properties": {"action": {"enum": ["select", "create"]}}, "maxProperties": 2,
     "required": ["action", "path"]},
]}
SESSIONS = {"oneOf": [
    {"properties": {"action": {"const": "list"}}, "maxProperties": 2},
    {"properties": {"action": {"const": "import"}, "confirm_not_open": {"const": True}},
     "required": ["session_id", "confirm_not_open"], **OP_KEYS},
]}
HEADLESS = {"anyOf": [
    {"properties": {"engine": {"const": "headless"}, "images": {"maxItems": 0}}, "required": ["engine"]},
    {"properties": {"engine": {"const": "acp"}, "timeout_seconds": False, "output_schema": False}},
]}
STEERING = {"anyOf": [{"properties": {"steer": {"const": False}}}, {"required": ["expected_turn_id"]}]}
SEND_HEADLESS = {"anyOf": [without("output_schema", "timeout_seconds"),
                           {"properties": {"steer": {"const": False}, "images": {"maxItems": 0}}}]}

# Keep the single, required-only root choice for clients that flatten alternatives.
# Additional conditions appear under allOf. Messages accompany their predicates
# so runtime diagnostics need no second implementation of the accepted shapes.
CONDITIONS = {
    "projects": [(PROJECTS, "List takes paging. Select/create takes path.")],
    "agents": [({"maxProperties": 1}, "Choose project_id or workdir")],
    "start": [(OP_KEYS, "arguments: no supported anyOf shape"),
              (HEADLESS, lambda a: "Images require the ACP engine" if a.get("engine") == "headless"
               else "output_schema and timeout_seconds require headless")],
    "send": [(STEERING, "Steering requires expected_turn_id"),
             (SEND_HEADLESS, lambda a: "output_schema and timeout_seconds require headless" if a.get("steer")
              else "Images require the ACP engine")],
    "events": [({"anyOf": [without("task_id"), without("task_ids")]}, "Choose task_id or a nonempty task_ids")],
    "get": [({"oneOf": VIEWS}, view_error)],
    "settings": [({"anyOf": choices("mode", "effort", "model")}, "Provide at least one setting")],
    "sessions": [(SESSIONS, lambda a: "List accepts only a workspace" if a["action"] == "list"
                  else "Import needs session_id, request_id and confirm_not_open=true")],
    "worktrees": [({"oneOf": WORKTREES}, worktree_error)],
}


def aliases(name, values):
    args = dict(values)
    for alias, preferred in (("operation_id", "request_id"), ("pending_request_id", "request_id"), ("cursor", "after")):
        if alias in args and (alias != "cursor" or name == "events"):
            if preferred in args and args[preferred] != args[alias]:
                raise BridgeError("invalid_arguments", f"{alias} and {preferred} must match")
            args[preferred] = args.pop(alias)
    return args


def explain(name, values, schema):
    """On invalid input retain field diagnostics before the action-specific errors."""
    base = dict(schema)
    base.pop("allOf", None)
    if name == "start":
        base.update(OP_KEYS)
    if name in ("skills", "sessions"):
        del base["oneOf"]
    if name == "events" and isinstance(values, dict) and values.get("task_ids") == []:
        raise BridgeError("invalid_arguments", "Choose task_id or a nonempty task_ids")
    validate(values, base)
    aliases(name, values)
    if name in ("skills", "sessions"):
        try:
            validate(values, LOCATION)
        except BridgeError as exc:
            raise BridgeError("invalid_arguments", "Supply exactly one of workdir, project_id") from exc
    for condition, reason in CONDITIONS.get(name, ()):
        try:
            validate(values, condition)
        except BridgeError as exc:
            raise BridgeError("invalid_arguments", reason(values) if callable(reason) else reason) from exc


def normalize(name, values, schema):
    # Invalid settings still need a durable refusal under the original operation
    # key. prompts.settings checks the advertised enums after Store.begin.
    props = schema["properties"]
    if isinstance(values, dict) and "mode" in props and any(
            values[key] not in props[key]["enum"] for key in ("mode", "effort") if key in values):
        text = {"type": "string", "minLength": 1}
        schema = {**schema, "properties": {**props, "mode": text, "effort": text}}
    try:
        validate(values, schema)
    except BridgeError:
        explain(name, values, schema)
        raise
    return aliases(name, values)
