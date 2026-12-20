"""Task and turn transitions, including durable folder reservations."""
import math
import time
import uuid

from .errors import BridgeError
from .history import provenance
from .security import preview

LOST = {"needs_resume", "uncertain"}
STALL_HINT = ("A subagent may be waiting. ACP forwarding of questions and permissions changed in agy 1.5.16. "
              "Check agy_requests for requests offered to this session. Use agy_review_request for human decisions. "
              "Inspect the task with agy_get. Use agy_interrupt to cancel an active turn or agy_close to stop background work.")


def background():
    return {"state": "none", "since": None, "open_tool_calls": [], "subagents_possibly_running": False, "hint": None}


def new_task(project, args, dirs):
    now = time.time()
    return dict(task_id=str(uuid.uuid4()), project_id=project["project_id"], workdir=project["path"],
                name=args.get("name") or project["path"], engine=args.get("engine", "acp"), add_dirs=dirs, agent=args.get("agent"),
                sandbox=args.get("sandbox", False), session_id=None, status="starting", activity="none",
                turn_id=None, turn_status=None, stop_reason=None, revision=0, summary="", title=None,
                mode=None, model=None, effort=None, config_options=[], available_modes=[], available_models=[],
                available_commands=[], context={}, usage={"last_turn": {}, "cumulative": {}}, files=[], commands=[],
                plan=[], subagents=[], background=background(), pending_requests=[], claims=[], error=None,
                process={"pid": None, "alive": False, "started_at": None, "exit_code": None}, session_open=False,
                tier=None, created_at=now, updated_at=now, capabilities={}, last_activity=now,
                worktree=({k: project[k] for k in ("repo", "branch", "base_commit", "git_common_dir", "checkout_id") if k in project}
                          if project["kind"] == "worktree" else None))


def claims(task):
    reasons = []
    if task["status"] in LOST:
        reasons.append(("recovery", "Verify the previous process and resume or close the task"))
    elif task["process"]["alive"] or task["status"] == "starting":
        if task["engine"] == "headless" and task["process"]["alive"]:
            reasons.append(("headless", "A native print-mode process is alive"))
        if task["status"] in ("starting", "interrupting") or task["activity"] == "turn":
            reasons.append(("turn", "A turn is starting, running or being interrupted"))
        if task["pending_requests"]:
            reasons.append(("request", "A native request is waiting for an answer"))
        if task["activity"] == "background" or task["background"]["open_tool_calls"]:
            reasons.append(("background", "Antigravity has active background work"))
        if task["background"]["subagents_possibly_running"]:
            reasons.append(("subagents", "Native subagents may still be running"))
    if task["process"].get("cleanup_pending"):
        reasons.append(("cleanup", "Owned process cleanup has not been confirmed"))
    task["claims"] = [{"path": path, "kind": k, "reason": v}
                      for path in (task["workdir"], *task["add_dirs"]) for k, v in reasons]


def snapshot(t):
    return {k: t[k] for k in ("status", "turn_id", "turn_status", "activity")}


def shutdown(method, native_close="not_requested", *, confirmed=False):
    acknowledged = native_close == "acknowledged"
    return dict(method=method, native_close=native_close, native_acknowledged=acknowledged,
                cleanup_confirmed=confirmed, uncertain=not (confirmed and acknowledged))


def ready(t):
    t.update(status="idle", activity="none", session_open=True, error=None)


def imported_turn(t, turn):
    # A replay contains content, but has no authoritative stop reason or timing.
    turn.update(started_at=None, ended_at=None, status="unknown", evidence_complete=False, evidence_lost=True)
    t.update(status="starting", activity="none", turn_status="unknown")


def opening(t):
    t.update(status="starting", activity="none", session_open=False)


def next_turn_id(t):
    number = int(t["turn_id"][5:]) + 1 if t["turn_id"] else 1
    return f"turn-{number}"


def start_turn(t, prompt, content=None):
    t.update(status="running", activity="turn", turn_status="running", turn_id=next_turn_id(t),
             stop_reason=None, error=None, summary="")
    return dict(turn_id=t["turn_id"], prompt_preview=preview(prompt, 500), started_at=time.time(),
                _input=provenance(t["session_id"], prompt if content is None else content),
                ended_at=None, stop_reason=None, usage={}, final_message="", files=[], commands=[], steers=[],
                background_segments=[], denied_actions=[], tool_errors=[], structured_output=None,
                evidence_complete=False, evidence_lost=False, status="running")


def bind_session(turn, session_id):
    # A first print-mode turn receives its conversation ID only after launch.
    if turn and "_input" in turn and turn["_input"]["session_id"] is None:
        turn["_input"]["session_id"] = session_id


def native_reason(value):
    """Keep diagnostic text for future stop reasons, excluding local close signals."""
    if not isinstance(value, str) or not value.strip() or value in ("closed", "broker_stopped"):
        return None
    try:
        return value if preview(value, 128) == value else None
    except UnicodeError:
        return None


def accounting_number(value):
    # Both engines can mix integers and floating point counters across turns.
    # Exclude values that cannot be represented during addition or subtraction.
    try:
        return type(value) in (int, float) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def usage_values(value):
    if not isinstance(value, dict):
        return {}
    return {key: amount for key, amount in value.items()
            if isinstance(key, str) and key.isprintable() and accounting_number(amount)}


def add_usage(total, delta):
    for key, value in usage_values(delta).items():
        previous = total.get(key, 0)
        amount = previous + value if accounting_number(previous) else value
        if accounting_number(amount):
            total[key] = amount


def finish_turn(t, turn, reason, usage, error=None, *, unknown=False):
    status, ts = "completed", "completed"
    if unknown or (not error and reason not in ("end_turn", "cancelled", "closed", "broker_stopped",
                                                "refusal", "max_tokens", "max_turn_requests")):
        status, ts = "failed", "unknown"
        error = error or BridgeError("invalid_response", "Antigravity returned an invalid terminal result")
        turn["evidence_lost"] = True
    elif error:
        status, ts = "failed", "failed"
    elif reason in ("cancelled", "closed", "broker_stopped"):
        status, ts = "interrupted", "cancelled"
    elif reason == "refusal":
        status, ts, error = "failed", "refused", BridgeError("agent_refused", "Antigravity refused this turn")
    elif reason in ("max_tokens", "max_turn_requests"):
        status, ts = "failed", "truncated"
        error = BridgeError("turn_truncated", "The turn reached its limit", next_steps=["Send a follow-up to continue."])
    t.update(status=status, activity="none", turn_status=ts, stop_reason=reason, error=error.to_dict() if error else None)
    turn.update(ended_at=time.time(), stop_reason=reason, usage=usage, status=ts,
                evidence_complete=not turn["evidence_lost"] and not turn.get("evidence_pending"))
    t["usage"]["last_turn"] = usage
    add_usage(t["usage"]["cumulative"], usage)


def waiting(t):
    if t["status"] in LOST or t["status"] == "interrupting":
        return
    if t["pending_requests"]:
        if t["status"] != "waiting":
            t["before_wait"] = t["status"]
        t["status"] = "waiting"
    elif t["status"] == "waiting":
        t["status"] = t.pop("before_wait", "running" if t["activity"] == "turn" else "completed")


def interrupt(t):
    t["status"] = "interrupting"


def background_state(t, active):
    t["activity"] = "background" if active else "none"
    t["background"].update(state="active" if active else "settled", since=time.time() if active else None)


def lost(t, turn=None, uncertain=False):
    t.setdefault("before_loss", snapshot(t))
    t["previous_pid"] = t["process"]["pid"]
    t["previous_start_identity"] = t["process"].get("start_identity")
    t.update(status="uncertain" if uncertain else "needs_resume", activity="none", session_open=False)
    if turn and not turn["ended_at"]:
        turn.update(status="unknown", ended_at=time.time(), evidence_complete=False, evidence_lost=True)
        t["turn_status"] = "unknown"


def restored(t, turn, replayed):
    report = {}
    if replayed is not None:
        status = "preserved"
        if turn and turn["status"] == "unknown":
            status = "unattributed"
            if replayed.text:
                # History can supply text, never authoritative timing, completion or a stop reason.
                turn["final_message"] = replayed.text
                t["summary"] = preview(replayed.text, 16384)
                status = "restored"
        report["history"] = {"source": "session/load", "status": status, "turn_id": t["turn_id"],
                             "reason": replayed.reason, "native_ordinal": replayed.native_ordinal,
                             "completeness": "unverified"}
    t.pop("before_loss", None)
    previous = t["background"]
    t["background"] = {**background(), "subagents_possibly_running": previous["subagents_possibly_running"],
                       "hint": previous["hint"]}
    ready(t)
    return report


def failed(t, error):
    t.update(status="failed", error=error.to_dict(), activity="none")


def closed(t, archive=False, preserve_interrupted=False):
    t.update(session_open=False, activity="none", background=background())
    if archive:
        t["status"] = "archived"
    elif not preserve_interrupted:
        t["status"] = "closed"
