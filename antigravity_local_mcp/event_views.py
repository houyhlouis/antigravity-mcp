"""Read the journal, current task states and pending decisions independently."""
import asyncio
import time

from . import authority
from .errors import BridgeError
from .security import json_text, preview, redact
from .tools import RESULT_LIMIT

SNAPSHOTS = 50
# Account for the result envelope, continuation hints and up to 200 task UUIDs.
PAGE_BYTES = RESULT_LIMIT - (32 << 10)
# Store.event bounds the body at 62,000 bytes. Leave space for one complete
# event even when it needs both an escaped text copy and a structured copy.
EVENT_BYTES = 192 << 10
REQUEST_BYTES = RESULT_LIMIT // 4


def compact(t):
    return {k: t[k] for k in ("task_id", "project_id", "engine", "name", "session_id", "status", "turn_id", "turn_status",
                              "activity", "summary", "stop_reason", "session_open", "error", "revision", "redacted") if k in t}


def selected_tasks(service, ids):
    """Use live session state and one lookup for the remaining requested IDs."""
    tasks = {tid: service.sessions[tid].task for tid in ids if tid in service.sessions}
    saved = [tid for tid in ids if tid not in tasks]
    if saved:
        params = ",".join("?" for _ in saved)
        for row in service.store.rows(f"SELECT data FROM tasks WHERE id IN ({params})", *saved):
            tasks[row["task_id"]] = row
    try:
        return [tasks[tid] for tid in ids]
    except KeyError as exc:
        raise BridgeError("not_found", "No matching local record") from exc


def wire_bytes(value):
    # JSON has already escaped control characters. Embedding that JSON in
    # content[].text escapes each quote and backslash once more.
    raw = json_text(value).encode()
    return 2 * len(raw) + raw.count(b'"') + raw.count(b"\\")


def bounded_row(row, budget):
    """Keep generated IDs and statuses intact. Mark any shortened details."""
    row = redact(row)
    size = wire_bytes(row) + 2  # include the array separator in both copies
    if size > budget:
        shortened = []
        for key in ("summary", "name", "message", "title", "tool_name", "session_id", "stop_reason", "error"):
            if key not in row or wire_bytes(row[key]) <= 2048:
                continue
            # A partial identifier or error object could be mistaken for a
            # usable one. Only free text can safely be shortened in place.
            if key in ("summary", "name", "message", "title") and isinstance(row[key], str):
                text = preview(row[key], 500)
                if text == row[key]:
                    continue
                row[key] = text
            else:
                del row[key]
            shortened.append(key)
        if shortened:
            row.update(truncated=True, truncated_fields=shortened)
            size = wire_bytes(row) + 2
    return row, size


def snapshot(store, selected):
    steps, queue = [], {}
    if selected:
        rows = selected
        requests = (r for t in selected for r in t["pending_requests"])
        request_count = sum(len(t["pending_requests"]) for t in selected)
    else:
        rows = store.tasks(SNAPSHOTS + 1)
        page = store.pending()
        requests = page["requests"]
        request_count = len(requests)
        queue = {"requests_cursor": page["cursor"], "requests_has_more": page["has_more"]}

    pending, used = [], 0
    request_budget = REQUEST_BYTES // max(SNAPSHOTS, request_count)
    for req in requests:
        summary, size = bounded_row(authority.summary(req), request_budget)
        if selected and used + size > REQUEST_BYTES:
            queue["pending_requests_truncated"] = True
            steps.append("Page agy_requests for each selected task_id to see all pending requests.")
            break
        pending.append(summary)
        used += size
    if pending:
        steps.append("Use agy_requests for questions or permissions requiring a decision.")
        if any(r.get("truncated") for r in pending):
            steps.append("Read shortened requests with agy_requests using the task_id and limit=1.")
        if queue.get("requests_has_more"):
            steps.append("Continue pending requests with agy_requests using requests_cursor as cursor.")

    remaining = PAGE_BYTES - used
    # Global state is a contiguous prefix of agy_list. A scoped read keeps
    # every requested task in caller order.
    budget = min(1 << 20, (remaining - EVENT_BYTES) // len(rows)) if selected else 1 << 20
    tasks = []
    for task in rows[:SNAPSHOTS]:
        state, size = bounded_row(compact(task), budget)
        if not selected and remaining - size < EVENT_BYTES:
            break
        tasks.append(state)
        remaining -= size
    truncated = len(tasks) < len(rows)
    if truncated:
        steps.append("Continue older task states with agy_list using tasks_next_offset as offset and a small limit.")
    if any(t.get("truncated") for t in tasks):
        steps.append("Use agy_get with task_id and view=compact for the full fields of each shortened task.")
    return {"tasks": tasks, "tasks_truncated": truncated,
            "tasks_next_offset": len(tasks) if truncated else None,
            "pending_requests": pending, **queue, "next_steps": steps}, remaining


def journal_page(events, view, remaining):
    if view == "compact":
        for event in events:
            data = event["data"]
            if len(str(data)) > 500:
                event["data"] = {"preview": preview(data, 500), **({"redacted": True} if data.get("redacted") else {})}
    if view != "outcome" and len(events) > 1:
        for index, event in enumerate(events):
            remaining -= wire_bytes(event) + 2
            if remaining < 0 and index:
                return events[:index]
    return events


async def read_events(service, args):
    ids = args.get("task_ids") or ([args["task_id"]] if "task_id" in args else [])
    after, limit = args.get("after", 0), args.get("limit", 100)
    deadline = time.monotonic() + args.get("wait_seconds", 0)
    async with service.condition:
        selected = selected_tasks(service, ids) if ids else []
        while True:
            events, more = service.store.events(after, ids, limit, args.get("include_thoughts", False))
            remaining = deadline - time.monotonic()
            if events or remaining <= 0 or service.stopping:
                break
            if ids:
                # Many unrelated notifications can wake one long poll.
                selected = None
            try:
                async with asyncio.timeout(remaining):
                    await service.condition.wait()
            except TimeoutError:
                # Always read again after reacquiring the lock. An event may
                # have arrived just as the timeout fired.
                continue
    if selected is None:
        selected = selected_tasks(service, ids)
    state, remaining = snapshot(service.store, selected)
    page = journal_page(events, args.get("view"), remaining)
    more = more or len(page) < len(events)
    cursor = page[-1]["seq"] if more else max(after, service.store.cursor())
    event_ids = list(dict.fromkeys(e["task_id"] for e in page))
    if set(event_ids).difference(t["task_id"] for t in state["tasks"]):
        state["next_steps"].append("Use agy_get for each ID in event_task_ids missing from tasks, including archived tasks.")
    return {"events": [] if args.get("view") == "outcome" else page, "cursor": cursor, "has_more": more,
            "event_task_ids": event_ids, **state}
