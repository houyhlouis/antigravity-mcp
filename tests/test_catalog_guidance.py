"""Check advertised read routes, request ownership and runtime guidance."""
from dataclasses import replace
from unittest.mock import Mock, patch

from antigravity_local_mcp import authority, lifecycle
from antigravity_local_mcp.agy_cli import AgyCli, HEADLESS_CONTINUATION
from antigravity_local_mcp.contract import MCP_VERSIONS
from antigravity_local_mcp.engine_acp import Session
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.mcp import MCP
from antigravity_local_mcp.tools import BY_NAME
from tests.fake_agy import FORM, OPTIONS
from tests.helpers import Harness


class CatalogGuidance(Harness):
    def test_initialize_routes_new_work_and_distinguishes_operation_and_pending_ids(self):
        replies = Mock()
        params = {"protocolVersion": MCP_VERSIONS[-1], "capabilities": {},
                  "clientInfo": {"name": "fixture", "version": "1"}}
        MCP(self.config).initialize(1, params, replies)
        instructions = replies.reply.call_args.kwargs["result"]["instructions"]
        self.assertLess(instructions.index("agy_start"), instructions.index("agy_events"))
        self.assertLess(instructions.index("agy_events"), instructions.index("agy_get"))
        for field in ("request_id", "operation_id", "pending_request_id", "agy_review_request", "sandbox"):
            self.assertIn(field, instructions)
        self.assertIn(".".join(map(str, HEADLESS_CONTINUATION)), instructions)

    def properties(self, tool):
        fields = BY_NAME["agy_" + tool]["inputSchema"]["properties"]
        for name, field in fields.items():
            self.assertTrue(field.get("description"), (tool, name))
        return fields

    def test_native_deadline_is_an_optional_headless_turn_input(self):
        for name in ("agy_start", "agy_send"):
            schema = BY_NAME[name]["inputSchema"]
            field = schema["properties"]["timeout_seconds"]
            self.assertEqual((field["type"], field["minimum"]), ("integer", 1))
            self.assertNotIn("default", field)
            self.assertNotIn("timeout_seconds", schema["required"])
            for cue in ("headless", "native", "--print-timeout", "this turn"):
                self.assertIn(cue, field["description"].lower())
        self.assertNotIn("timeout_seconds", BY_NAME["agy_settings"]["inputSchema"]["properties"])

    async def test_history_offset_selects_an_earlier_turn_for_result(self):
        fields = self.properties("history")
        self.assertEqual((fields["offset"]["default"], fields["limit"]["default"]), (0, 20))
        self.assertIn("agy_list", fields["task_id"]["description"])
        self.assertIn("has_more", fields["limit"]["description"])
        self.assertIn("agy_get(view=result)", BY_NAME["agy_history"]["description"])

        task = lifecycle.new_task(self.store.project(self.work), {}, [])
        self.store.save_task(task)
        for number in range(1, 22):
            turn = lifecycle.start_turn(task, "fixture")
            turn["final_message"] = str(number) * 600
            lifecycle.finish_turn(task, turn, "end_turn", {})
            self.store.save_turn(task["task_id"], turn)
        self.store.save_task(task)
        tid = (await self.call("list"))["tasks"][0]["task_id"]
        page = await self.call("history", task_id=tid)
        self.assertTrue(page["has_more"])
        self.assertEqual([t["turn_id"] for t in page["turns"]], [f"turn-{n}" for n in range(21, 1, -1)])
        last = await self.call("history", task_id=tid, offset=len(page["turns"]))
        self.assertFalse(last["has_more"])
        older, = last["turns"]
        full = await self.call("get", task_id=tid, view="result", turn_id=older["turn_id"])
        self.assertEqual(full["final_message"], "1" * 600)
        self.assertLess(len(older["final_message_preview"]), len(full["final_message"]))

    async def test_status_summaries_and_request_forms_have_exclusive_queue_cursors(self):
        for tool, prefix in (("status", "requests_"), ("requests", "")):
            fields = self.properties(tool)
            cursor, limit = fields[prefix + "cursor"], fields[prefix + "limit"]
            self.assertEqual((cursor["default"], limit["default"]), (0, 50))
            self.assertIn(prefix + "has_more", cursor["description"])
        self.assertIn("agy_requests", BY_NAME["agy_status"]["description"])
        for tool in ("agy_respond", "agy_review_request"):
            self.assertIn(tool, BY_NAME["agy_requests"]["description"])

        task = lifecycle.new_task(self.store.project(self.work), {}, [])
        self.store.save_task(task)
        for _ in range(51):
            req = authority.request_record(task, "elicitation/create", {"message": "Choose", "requestedSchema": FORM})
            self.store.save_request(req)
        status = await self.call("status")
        queue = await self.call("requests", task_id=task["task_id"])
        self.assertTrue(status["requests_has_more"] and queue["has_more"])
        self.assertEqual(len(queue["requests"]), 50)
        self.assertEqual(status["pending_requests"], [authority.summary(r) for r in queue["requests"]])
        self.assertNotIn("requestedSchema", status["pending_requests"][0])
        self.assertEqual(status["requests_cursor"], queue["cursor"])
        self.assertNotEqual(status["requests_cursor"], status["cursor"])
        summary = await self.call("status", requests_cursor=status["requests_cursor"])
        self.assertFalse(summary["requests_has_more"])
        self.assertEqual(summary["pending_requests"], [authority.summary(req)])
        next_page = await self.call("requests", cursor=queue["cursor"])
        self.assertFalse(next_page["has_more"])
        self.assertEqual(next_page["requests"], [req])

    async def test_unknown_sign_in_is_distinct_from_missing_cli(self):
        guidance = BY_NAME["agy_status"]["description"]
        self.assertIn("signed_in", guidance)
        self.assertIn("agy_not_found", guidance)
        with patch.object(AgyCli, "_data", side_effect=BridgeError("native_timeout", "fixture")):
            self.assertIsNone((await self.call("status"))["signed_in"])
        missing = replace(self.config, agy_binary=str(self.root / "missing"))
        with patch.object(self.service.native, "config", missing), self.assert_code("agy_not_found"):
            await self.call("status")

    async def test_subagent_warning_and_synthetic_parent_child_request_boundaries(self):
        # Exercise the adapter's session check without assuming a native child message format.
        task = lifecycle.new_task(self.store.project(self.work), {}, [])
        tid = task["task_id"]
        session = Session(task, self.service)
        session.journal.save()
        session.session_ready({"sessionId": "synthetic-parent"}, None)
        session.journal.turn = lifecycle.start_turn(task, "fixture")
        session.journal.update({"sessionUpdate": "tool_call", "toolCallId": "launch", "name": "invoke_subagent",
                                "status": "completed"})
        session.journal.tick(self.config, task["last_activity"] + self.config.subagent_stall_seconds + 1)
        events = (await self.call("events", task_id=tid))["events"]
        hint, = [e["data"]["message"] for e in events if e["data"].get("code") == "possible_subagent_wait"]
        for cue in ("1.5.16", "agy_requests", "agy_review_request", "agy_get", "agy_interrupt", "agy_close"):
            self.assertIn(cue, hint)

        offers = (
            ("session/request_permission", {"toolCall": {"toolCallId": "action"}, "options": OPTIONS},
             {"decision": "deny"}),
            ("elicitation/create", {"message": "Choose", "requestedSchema": FORM}, {"action": "decline"}),
        )
        with patch.dict(self.service.sessions, {tid: session}):
            for method, fields, response in offers:
                replies = []
                with self.subTest(method=method), patch.object(session.peer, "write", side_effect=replies.append):
                    child = {**fields, "sessionId": "synthetic-child"}
                    with patch.object(self.service, "config", replace(self.config, approval_relay=True)):
                        session.message({"id": "child", "method": method, "params": child})
                        self.assertEqual(replies[0]["error"]["code"], -32602)
                        self.assertFalse(session.pending)
                        self.assertFalse((await self.call("requests"))["requests"])
                        with self.assert_code("not_found"):
                            await self.call("respond", pending_request_id="child", response={"decision": "allow"})

                    parent = {**fields, "sessionId": "synthetic-parent"}
                    session.message({"id": "parent", "method": method, "params": parent})
                    req, = (await self.call("requests", task_id=tid))["requests"]
                    rid = req["request_id"]
                    if req["kind"] == "permission":
                        with self.assert_code("human_review_required"):
                            await self.call("respond", pending_request_id=rid, response={"decision": "allow"})
                    await self.call("respond", pending_request_id=rid, response=response)
                    self.assertEqual([reply["id"] for reply in replies if "result" in reply], ["parent"])
                    self.assertFalse(session.pending)
