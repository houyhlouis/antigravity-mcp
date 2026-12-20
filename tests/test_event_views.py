"""The journal cursor, task snapshots and pending queue have separate boundaries."""
import json
from unittest.mock import patch

from antigravity_local_mcp import authority, lifecycle
from antigravity_local_mcp.contract import MCP_VERSIONS
from antigravity_local_mcp.service import Service
from antigravity_local_mcp.store import Store
from antigravity_local_mcp.tools import result, success
from tests.helpers import Harness


def ids(tasks):
    return [t["task_id"] for t in tasks]


class EventViews(Harness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.project = self.store.project(self.work)

    def task(self, created, *, archived=False):
        task = lifecycle.new_task(self.project, {}, [])
        task["created_at"] = created
        lifecycle.closed(task, archive=archived)
        self.store.save_task(task)
        return task

    def question(self, task):
        if not task["turn_id"]:
            turn = lifecycle.start_turn(task, "Ask for input")
            self.store.save_turn(task["task_id"], turn)
        request = authority.request_record(task, "elicitation/create", {
            "message": "Pick one for user@example.org",
            "requestedSchema": {"type": "object", "properties": {"choice": {"type": "string"}}}})
        self.store.save_request(request)
        task["pending_requests"].append(authority.summary(request))
        lifecycle.waiting(task)
        self.store.save_task(task)
        return request

    def assert_wire(self, data):
        for structured in (False, True):
            wire = result(success(data), structured)
            self.assertFalse(wire.get("isError"), wire.get("structuredContent", {}).get("error"))
            self.assertEqual("structuredContent" in wire, structured)
            self.assertEqual(json.loads(wire["content"][0]["text"]), success(data))

    async def test_control_heavy_global_states_cannot_hide_the_only_event_or_request(self):
        old = self.task(0)
        question = self.question(old)
        self.store.event(old, "system", "system", {})
        with self.store.atomic():
            recent = [self.task(i) for i in range(1, 51)]
            for task in recent:
                task["summary"] = "\x1b" * 16384
                self.store.save_task(task)
        for view in ("outcome", "compact", "default"):
            with self.subTest(view=view):
                trace = []
                self.store.db.set_trace_callback(trace.append)
                try:
                    data = await self.call("events", limit=1, view=view)
                finally:
                    self.store.db.set_trace_callback(None)
                self.assert_wire(data)
                self.assertLessEqual(sum(s.startswith("SELECT") for s in trace), 4)
                self.assertEqual((data["cursor"], data["has_more"], data["event_task_ids"]),
                                 (1, False, [old["task_id"]]))
                self.assertEqual(data["pending_requests"][0]["request_id"], question["request_id"])
                self.assertEqual(data["requests_cursor"], 1)
                self.assertFalse(data["requests_has_more"])
                count = len(data["tasks"])
                self.assertTrue(0 < count < 50)
                self.assertEqual(ids(data["tasks"]), ids(recent[::-1][:count]))
                self.assertTrue(data["tasks_truncated"])
                self.assertEqual(data["tasks_next_offset"], count)
                more = await self.call("list", offset=data["tasks_next_offset"], limit=1)
                self.assertEqual(ids(more["tasks"]), [recent[::-1][count]["task_id"]])

    async def test_scoped_large_states_keep_selection_and_individual_retrieval(self):
        with self.store.atomic():
            tasks = [self.task(i) for i in reversed(range(50))]
            for task in tasks:
                task["summary"] = "\x1b" * 16384
                self.store.save_task(task)
            first = tasks[0]
            first["name"] = '"\x1b' * 70000
            first["error"] = {"message": "diagnostic" * 8000}
            self.store.save_task(first)
            self.store.event(first, "system", "system", {"message": '"' * 30500})
        for args in ({"task_id": first["task_id"]}, {"task_ids": ids(tasks)}, {}):
            data = await self.call("events", limit=1, **args)
            self.assert_wire(data)
            self.assertEqual(data["event_task_ids"], ids(tasks[:1]))
            if args:
                self.assertEqual(ids(data["tasks"]), args.get("task_ids", ids(tasks[:1])))
                self.assertFalse(data["tasks_truncated"])
                self.assertIsNone(data["tasks_next_offset"])
            state = data["tasks"][0]
            self.assertEqual(state["task_id"], first["task_id"])
            self.assertTrue(state["truncated"])
            self.assertCountEqual(state["truncated_fields"], ["summary", "name", "error"])
            self.assertNotIn("error", state)
            self.assertIn("agy_get", " ".join(data["next_steps"]))
        full = await self.call("get", task_id=first["task_id"], view="compact")
        self.assert_wire(full)
        for field in ("name", "summary", "error"):
            self.assertEqual(full[field], first[field])

    async def test_large_decision_summaries_keep_ids_and_independent_request_cursor(self):
        requests = []
        message = "user@example.org " + '"\x1b' * 12000
        with self.store.atomic():
            for i in range(51):
                task = self.task(i)
                if i % 2:
                    request = authority.request_record(task, "session/request_permission", {
                        "toolCall": {"title": message, "name": "run_command"},
                        "options": [{"kind": "reject_once", "optionId": "deny"}]})
                else:
                    request = authority.request_record(task, "elicitation/create", {
                        "message": message, "requestedSchema": {"type": "object", "properties": {}}})
                self.store.save_request(request)
                task["pending_requests"] = [authority.summary(request)]
                lifecycle.waiting(task)
                self.store.save_task(task)
                requests.append(request)
                if not i:
                    self.store.event(task, "request_opened", "turn", {"request_id": request["request_id"]})
        for view in ("default", "compact", "outcome"):
            page = await self.call("events", limit=1, view=view)
            self.assert_wire(page)
            self.assertEqual((page["cursor"], page["has_more"]), (1, False))
            self.assertTrue(page["requests_has_more"])
            self.assertEqual(page["requests_cursor"], 50)
            self.assertEqual([req["request_id"] for req in page["pending_requests"]],
                             [req["request_id"] for req in requests[:50]])
            for summary in page["pending_requests"]:
                key = "message" if summary["kind"] == "question" else "title"
                self.assertEqual(summary["truncated_fields"], [key])
                self.assertTrue(summary["truncated"])
                self.assertIn("[REDACTED]", summary[key])
                self.assertNotIn("user@example.org", summary[key])
            self.assertIn("limit=1", " ".join(page["next_steps"]))
        full = await self.call("requests", task_id=requests[0]["task_id"], limit=1)
        self.assert_wire(full)
        self.assertEqual(full["requests"][0]["message"], message.replace("user@example.org", "[REDACTED]"))
        last = await self.call("requests", cursor=page["requests_cursor"], limit=1)
        self.assertEqual(last["requests"][0]["request_id"], requests[-1]["request_id"])
        self.assertFalse(last["has_more"])

    async def test_scoped_pending_overflow_is_explicit_and_points_to_full_queue(self):
        task = self.task(0)
        for _ in range(3):
            self.question(task)
        with patch("antigravity_local_mcp.event_views.REQUEST_BYTES", 750):
            data = await self.call("events", task_id=task["task_id"], view="outcome")
        self.assertTrue(data["pending_requests_truncated"])
        self.assertIn("agy_requests", " ".join(data["next_steps"]))
        self.assertFalse(data["tasks_truncated"])
        self.assertFalse(data["has_more"])
        full = await self.call("requests", task_id=task["task_id"])
        self.assertEqual(len(full["requests"]), 3)

    async def test_only_event_and_pending_request_are_older_than_snapshot(self):
        oldest = self.task(0)
        request = self.question(oldest)
        self.store.event(oldest, "request_opened", "turn", {"request_id": request["request_id"]})
        recent = [self.task(i) for i in range(1, 51)]
        data = await self.call("events", view="outcome")
        self.assertEqual((data["events"], data["cursor"], data["has_more"]), ([], 1, False))
        self.assertEqual(data["event_task_ids"], [oldest["task_id"]])
        self.assertEqual(ids(data["tasks"]), ids(recent[::-1]))
        self.assertTrue(data["tasks_truncated"])
        older = await self.call("list", offset=data["tasks_next_offset"])
        self.assertEqual(ids(older["tasks"]), [oldest["task_id"]])
        summary, = data["pending_requests"]
        self.assertEqual(summary["request_id"], request["request_id"])
        self.assertEqual(summary["task_id"], oldest["task_id"])
        self.assertEqual(summary["message"], "Pick one for [REDACTED]")
        self.assertTrue({"requestedSchema", "questions", "decision", "workdir"}.isdisjoint(summary))
        for tool in ("agy_list", "agy_get", "agy_requests"):
            self.assertIn(tool, " ".join(data["next_steps"]))
        for version in MCP_VERSIONS:
            wire = result(success(data), structured=version >= "2025-06-18")
            self.assertEqual(json.loads(wire["content"][0]["text"]), success(data))
            self.assertNotIn("user@example.org", json.dumps(wire))
        again = await self.call("events", cursor=data["cursor"])
        self.assertEqual(again["event_task_ids"], [])
        self.assertEqual(again["pending_requests"], [summary])
        self.assertFalse(again["requests_has_more"])

    async def test_global_request_continuation_is_independent_of_journal(self):
        tasks = [self.task(i) for i in range(107)]
        expected = []
        for index, task in enumerate(tasks):
            req = self.question(task)
            if index in (0, 49, 80):
                self.store.save_request({**req, "status": "cancelled"})
            else:
                expected.append(req["request_id"])
        data = await self.call("events", limit=1, after=37, cursor=37, view="outcome")
        self.assertEqual((data["cursor"], data["has_more"], data["event_task_ids"]), (37, False, []))
        self.assertTrue(data["requests_has_more"])
        self.assertIn("requests_cursor", " ".join(data["next_steps"]))
        self.assertEqual([r["request_id"] for r in data["pending_requests"]], expected[:50])
        cursor = data["requests_cursor"]
        seen = []
        while True:
            page = await self.call("requests", cursor=cursor, limit=17)
            seen.extend(r["request_id"] for r in page["requests"])
            self.assertGreater(page["cursor"], cursor)
            cursor = page["cursor"]
            if not page["has_more"]:
                break
        self.assertEqual(seen, expected[50:])
        with self.assert_code("invalid_arguments"):
            await self.call("events", cursor=37, after=38)

    async def test_more_event_tasks_than_snapshots_archives_filters_and_reconnect(self):
        with self.store.atomic():
            tasks = [self.task(i, archived=i == 2) for i in range(129)]
            hidden = self.task(130, archived=True)
            for task in tasks:
                self.store.event(hidden, "thought", "turn", {"text": "private"})
                self.store.event(task, "system", "system", {})
            self.store.event(tasks[-1], "system", "system", {})
            self.store.event(hidden, "thought", "turn", {"text": "tail"})
        first = await self.call("events", limit=100, view="outcome")
        self.assertEqual(first["event_task_ids"], ids(tasks[:100]))
        self.assertEqual((first["cursor"], first["has_more"]), (200, True))
        self.assertEqual(len(first["tasks"]), 50)
        self.assertNotIn(tasks[2]["task_id"], ids(first["tasks"]))
        await self.service.close()
        self.store.close()
        self.store = Store(self.config.state_dir)
        self.addCleanup(self.store.close)
        self.service = Service(self.config, self.store)
        self.addAsyncCleanup(self.service.close)
        rest = await self.call("events", cursor=first["cursor"], view="compact")
        self.assertEqual(ids(rest["events"]), ids(tasks[100:]) + ids(tasks[-1:]))
        self.assertEqual(rest["event_task_ids"], ids(tasks[100:]))
        self.assertEqual((rest["cursor"], rest["has_more"]), (self.store.cursor(), False))
        thoughts = await self.call("events", include_thoughts=True, limit=1)
        self.assertEqual(thoughts["event_task_ids"], [hidden["task_id"]])
        self.assertEqual((thoughts["cursor"], thoughts["has_more"]), (1, True))
        archived = await self.call("events", task_id=tasks[2]["task_id"], view="outcome")
        self.assertEqual(archived["tasks"][0]["status"], "archived")
        self.assertFalse(archived["tasks_truncated"])
        self.assertIsNone(archived["tasks_next_offset"])

    async def test_scoped_state_order_live_request_and_missing_task(self):
        live, req = await self.pending("#fake:permission")
        other = self.task(0)
        self.question(other)
        archived = self.task(1, archived=True)
        self.store.event(archived, "system", "system", {})
        order = [archived["task_id"], live["task_id"]]
        data = await self.call("events", task_ids=order, view="outcome")
        self.assertEqual(ids(data["tasks"]), order)
        self.assertEqual(data["event_task_ids"], order[::-1])
        self.assertEqual([r["request_id"] for r in data["pending_requests"]], [req["request_id"]])
        self.assertNotIn("command", data["pending_requests"][0])
        with self.assert_code("not_found"):
            await self.call("events", task_ids=[*order, "unknown"], wait_seconds=25)

    async def test_snapshot_query_count_is_independent_of_task_count(self):
        tasks = []
        for count in (1, 50, 1000):
            with self.store.atomic():
                tasks.extend(self.task(i) for i in range(len(tasks), count))
            for args in ({}, {"task_ids": ids(tasks[:50])}):
                trace = []
                self.store.db.set_trace_callback(trace.append)
                try:
                    page = await self.call("events", view="outcome", **args)
                finally:
                    self.store.db.set_trace_callback(None)
                reads = [s for s in trace if s.startswith("SELECT")]
                self.assertLessEqual(len(reads), 3 if args else 4, reads)
                self.assertEqual(len(page["tasks"]), min(count, 50))
                self.assertEqual(page["tasks_truncated"], not args and count > 50)

    async def test_timeout_cannot_skip_an_event_committed_while_reacquiring_the_lock(self):
        task = self.task(0)

        async def at_timeout():
            self.store.event(task, "system", "system", {})
            raise TimeoutError

        with patch.object(self.service.condition, "wait", at_timeout):
            page = await self.call("events", wait_seconds=1)
        self.assertEqual([e["seq"] for e in page["events"]], [1])
        self.assertEqual(page["cursor"], 1)

    async def test_scoped_wait_refreshes_once_after_unrelated_events(self):
        selected, unrelated = self.task(0), self.task(1)
        wakeups = iter([unrelated, unrelated, unrelated, selected])

        async def notify():
            task = next(wakeups)
            task["summary"] = "updated"
            self.store.save_task(task)
            self.store.event(task, "system", "system", {})

        trace = []
        self.store.db.set_trace_callback(trace.append)
        try:
            with patch.object(self.service.condition, "wait", notify):
                page = await self.call("events", task_id=selected["task_id"], wait_seconds=25)
        finally:
            self.store.db.set_trace_callback(None)
        self.assertEqual(page["tasks"][0]["summary"], "updated")
        self.assertEqual([e["seq"] for e in page["events"]], [4])
        self.assertLessEqual(sum(s.startswith("SELECT data FROM tasks") for s in trace), 2)

    async def test_large_event_pages_fit_both_wire_views_without_dropping_ids(self):
        tasks = [self.task(i) for i in range(34)]
        with self.store.atomic():
            for task in tasks:
                # The legacy text copy escapes an already encoded JSON string.
                task["summary"] = '"' * 16384
                self.store.save_task(task)
                self.store.event(task, "plan", "turn", {"entries": ['"' * 30500]})
        cursor = 0
        seen = []
        while True:
            data = await self.call("events", after=cursor, limit=200)
            self.assertFalse(result(success(data)).get("isError"))
            self.assertEqual(data["event_task_ids"], ids(data["events"]))
            self.assertGreater(data["cursor"], cursor)
            seen.extend(data["event_task_ids"])
            cursor = data["cursor"]
            if not data["has_more"]:
                break
        self.assertEqual(seen, ids(tasks))
        for view in ("compact", "outcome"):
            page = await self.call("events", limit=200, view=view)
            self.assertFalse(result(success(page)).get("isError"))
            self.assertEqual(page["event_task_ids"], seen)
            self.assertFalse(page["has_more"])
