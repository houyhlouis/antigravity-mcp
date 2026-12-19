"""Routing guidance for MCP initialize and tools/list."""
from .agy_cli import HEADLESS_CONTINUATION


INSTRUCTIONS = (
    "Delegate new work with agy_start. Watch its task_id with agy_events until the turn ends, "
    "then read agy_get(view=result). A successful read (ok=true) can reveal a failed or unknown turn. "
    "Check status, stop_reason, evidence_complete, denied_actions and errors. "
    "Choose a fresh request_id (alias operation_id) per keyed operation. Reuse it only for the identical call. "
    "If delivery is uncertain, inspect agy_get before sending more work. "
    "For agy_respond and agy_review_request, use the pending request_id (alias pending_request_id) "
    "from agy_requests or agy_events. Route human approvals to agy_review_request. "
    "Aliases must match when supplied together. "
    "Use absolute paths. Starting or importing by workdir registers it. "
    "Omitted mode, model and effort follow CLI defaults at launch. "
    f"Headless follow-ups require stable agy {'.'.join(map(str, HEADLESS_CONTINUATION))} or later. "
    "sandbox=true requests native sandboxing. The bridge cannot verify containment. "
    "Attach only project files. context_files must be UTF-8. Images require ACP and share its 8 MiB "
    "encoded prompt limit with text and context. "
    "Artifacts, patches and structured output may contain unredacted data."
)

_PATCH = (
    "Exact Git patches include untracked files except .gitignore or info/exclude matches. "
    "Git skips personal/system config and core.excludesFile."
)
_WRITES = "May edit or delete files and run commands."

DESCRIPTIONS = {
    "status": (
        "Check broker slots, CLI readiness and pending summaries. Uses --version, acp --help "
        "and cached /model (signed_in=null if unknown). Missing CLI fails with agy_not_found. "
        "Use agy_requests for forms."
    ),
    "projects": (
        "List folders (default, offset=0, limit=100). Select(path) registers existing folders. "
        "Create(path) adds missing folders without Git init. Both give project_id."
    ),
    "models": (
        "Find CLI account model IDs and defaults before launch. refresh=true clears the 10-minute cache. "
        "See agy_capabilities for task offers."
    ),
    "agents": (
        "List configured agents for agy_start by workdir or project_id (default scratch folder). "
        "See agy_list for tasks, agy_sessions for chats."
    ),
    "usage": (
        "Diagnose account quota errors. Credits may fail separately. refresh=true clears the 60s cache."
    ),
    "skills": "List workspace skills by workdir or project_id without registration.",
    "capabilities": (
        "Read a task's last offered modes, models and commands. See agy_models for account defaults."
    ),
    "start": (
        "Launch a new task and get task_id. Choose workdir, project_id or worktree. ACP supports approvals, "
        "questions and steering. Headless denies actions needing approval. "
        "Follow up with agy_send or recover with agy_resume. "
        + _WRITES
    ),
    "send": (
        "Follow up with inherited settings, reopening if closed. If lost, use agy_resume first. "
        "Steer live ACP with steer=true and expected_turn_id. Answer via agy_respond. "
        + _WRITES
    ),
    "interrupt": (
        "Cancel one turn and pending requests. Edits and completed commands remain. "
        "ACP cancels asynchronously. Watch agy_events for terminal status. Use agy_close for background work."
    ),
    "events": (
        "Poll updates for task_id or task_ids (default all) with wait_seconds. "
        "Reuse cursor with unchanged filters until terminal status. See agy_get for snapshots."
    ),
    "get": (
        "Read a task snapshot (default), summary (compact) or turn evidence (result). "
        "Check status and evidence_complete even if ok=true. Only artifact takes artifact_id "
        "(required) and offset/limit. Join utf-8 or base64 pages before decoding."
    ),
    "list": (
        "Recover local task IDs, newest first. Use agy_history for turns and agy_sessions for native conversations."
    ),
    "requests": (
        "Read pending questions and permissions for one task or all. "
        "Pass request_id to agy_respond (agent) or agy_review_request (human)."
    ),
    "respond": (
        "Answer a question or deny permission. Agent grants are one-time and require operator-enabled approval_relay. "
        "Use agy_review_request for human approval. Repeats fail with stale_request."
    ),
    "review_request": (
        "Ask a human. Use agy_respond for agent answers. Dismissal, decline or timeout (300s) "
        "returns answered=false without denial. Recheck agy_requests. human_review_required gives a terminal fallback."
    ),
    "settings": (
        "Persist task mode, model or effort (at least one) now in live ACP or next run for closed/headless tasks."
    ),
    "resume": (
        "Reconcile closed, interrupted, needs_resume or uncertain tasks without prompts. "
        "Use agy_close first for owned uncertain sessions. Headless defaults to local recovery."
    ),
    "close": (
        "Close (default) stops owned processes, cancels requests and frees the folder. Archive also hides the task. "
        "Unarchive restores to closed. Forget removes local task data. Native history and worktrees survive."
    ),
    "sessions": (
        "List native conversations by workdir or project_id. To import as a task add session_id, "
        "request_id and confirm_not_open=true. For linked tasks use agy_list or agy_resume."
    ),
    "history": (
        "Browse one task's turns and answer previews, newest first. "
        "Pass turn_id to agy_get(view=result) for evidence."
    ),
    "diff": (
        "Read workspace patch or stat outside turns and reservations. Git compares to HEAD or worktree base. "
        "Without Git check coverage for missing hunks. Page by character with next_offset. "
        "Use agy_worktrees for handoff. " + _PATCH
    ),
    "worktrees": (
        "Plan(name, repo or project_id[, base]) gives plan_id. "
        "Create(plan_id, request_id) gives project_id. Inspect(project_id or path) shows state. "
        "Handoff(task_id or project_id) saves a full patch artifact against base for agy_get. "
        "Cleanup(project_id, request_id) removes checkout and normally its branch. "
        "Refuses reserved, locked or dirty checkouts including ignored files. No merge or push. " + _PATCH
    ),
}

_TASK = "From agy_start or agy_list."
_KEY = "New key or exact retry."
_PENDING = "From agy_requests or agy_events."
_TURN = "From agy_get or agy_events."
_PROMPT = {
    "images": "ACP only.",
    "output_schema": "Headless only.",
    "timeout_seconds": "Headless only. Native --print-timeout for this turn.",
}

PROPERTY_HELP = {
    "status": {
        "requests_cursor": "Exclusive queue position. Reuse when requests_has_more.",
        "requests_limit": "Pending summaries per page.",
    },
    "capabilities": {"task_id": _TASK},
    "start": {
        **_PROMPT,
        "request_id": _KEY,
        "worktree": "Create a branch and checkout first.",
        "sandbox": "Native request. Enforcement varies.",
    },
    "send": {**_PROMPT, "request_id": _KEY, "expected_turn_id": _TURN},
    "interrupt": {"request_id": _KEY, "expected_turn_id": _TURN},
    "events": {
        "after": "Exclusive journal position (alias cursor, default 0).",
        "view": "Compact shortens data. Outcome omits event bodies.",
    },
    "get": {
        "turn_id": "Result only. Defaults to latest.",
        "offset": "Characters. Continue at next_offset.",
    },
    "list": {"offset": "Skip tasks from newest."},
    "requests": {
        "task_id": "Omit for all tasks.",
        "cursor": "Exclusive queue position. Reuse when has_more.",
        "limit": "Pending forms per page.",
    },
    "respond": {
        "request_id": _PENDING,
        "response": "Use decision (allow/deny) or offered option_id for permissions. For questions send answers, "
                    "content or action (decline/cancel).",
    },
    "review_request": {"request_id": _PENDING},
    "settings": {"request_id": _KEY},
    "resume": {
        "request_id": _KEY,
        "replay_history": "Recover matched text. Unknown outcomes stay unknown. Inspect agy_get first.",
    },
    "close": {"task_id": _TASK, "request_id": _KEY},
    "sessions": {"request_id": _KEY, "confirm_not_open": "Verify closed elsewhere."},
    "history": {
        "task_id": _TASK,
        "offset": "Skip turns from newest.",
        "limit": "Turns per page. Increase offset when has_more.",
    },
    "diff": {"turn_id": "Git checks existence. Otherwise filters observed edits."},
    "worktrees": {
        "request_id": _KEY + " Alias operation_id.",
        "keep_branch": "Required for commits ahead of base.",
    },
}
