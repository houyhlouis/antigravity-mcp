"""Run the action and selector cases through real stdio and broker dispatch."""
import asyncio
import json
import unittest

from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.schema import validate
from antigravity_local_mcp.tools import BY_NAME, arguments
from scripts.live_smoke import environment, key
from tests.catalog_capture import connection
from tests.catalog_trial import TOOLS
from tests.test_catalog_baseline import spellings
from tests.test_tool_shapes import conflicts, input_cases


def wire_cases(workdir):
    """Yield the shared cases with expected schema and fixture dispatch outcomes."""
    for name, args, valid in input_cases(workdir):
        error = None
        if not valid:
            error = "invalid_arguments"
        elif name == "agy_worktrees" and ("path" in args or "repo" in args):
            error = "worktree_refused"  # Plain directory without a managed receipt.
        elif {"task_id", "task_ids", "project_id", "worktree", "pending_request_id", "plan_id"} & args.keys():
            error = "not_found"  # Deliberately absent fixture IDs.
        yield name, args, valid, error
    for name, args in conflicts():
        yield name, args, True, "invalid_arguments"


class CatalogWireTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, name, args, *, error=None, valid=True, engine_refusal=False):
        schema = self.tools[name]
        if valid:
            validate(args, schema["inputSchema"])
        else:
            with self.assertRaises(BridgeError):
                validate(args, schema["inputSchema"])
        if error == "invalid_arguments" and not engine_refusal:
            with self.assertRaises(BridgeError):
                arguments(name, args)
        else:
            validate(arguments(name, args), schema["inputSchema"])
        reply = await self.client.request("tools/call", {"name": name, "arguments": args})
        text, = reply["content"]
        self.assertEqual(text["type"], "text")
        value = json.loads(text["text"])
        self.assertEqual(value["result_version"], 1)
        self.assertIs(reply.get("isError", False), error is not None, (name, value))
        self.assertIs(value["ok"], error is None)
        if error:
            self.assertEqual(value["error"]["code"], error, (name, value))
        self.assertEqual("structuredContent" in reply, self.structured)
        if self.structured:
            self.assertEqual(reply["structuredContent"], value)
        validate(value, schema["outputSchema"] if self.structured else BY_NAME[name]["outputSchema"])
        return value

    async def operation(self, name, **args):
        # A preferred ID, its alias and an equal pair must replay one receipt.
        variants = spellings(name, {**args, "request_id": key()})
        first = await self.call(name, next(variants))
        for variant in variants:
            self.assertEqual(await self.call(name, variant), first)
        return first

    async def wait_for(self, task, status):
        cursor = 0
        async with asyncio.timeout(10):
            while True:
                page = await self.call("agy_events", {**task, "cursor": cursor, "wait_seconds": 1})
                if page["tasks"][0]["status"] == status:
                    return
                cursor = page["cursor"]

    async def exercise_aliases(self, work):
        start = await self.operation("agy_start", workdir=str(work), prompt="#fake:permission")
        task = {"task_id": start["task_id"]}
        await self.wait_for(task, "waiting")
        pages = [await self.call("agy_events", v) for v in spellings("agy_events", {**task, "after": 0})]
        self.assertEqual(pages, [pages[0]] * 3)
        pending, = (await self.call("agy_requests", task))["requests"]
        rid = {"request_id": pending["request_id"]}
        for variant in spellings("agy_review_request", rid):
            await self.call("agy_review_request", variant, error="human_review_required")
        answer = {"pending_request_id": rid["request_id"], "response": {"decision": "deny"}}
        self.assertTrue((await self.call("agy_respond", {**rid, **answer}))["answered"])
        await self.call("agy_respond", answer, error="stale_request")
        await self.wait_for(task, "completed")
        result = await self.call("agy_get", {**task, "view": "result", "turn_id": start["turn_id"]})
        self.assertEqual(result["final_message"], "Denied")
        await self.operation("agy_settings", **task, mode="plan")
        follow = await self.operation("agy_send", **task, prompt="#fake:steer-wait")
        await self.operation("agy_interrupt", **task, expected_turn_id=follow["turn_id"])
        await self.wait_for(task, "interrupted")
        turns = (await self.call("agy_history", task))["turns"]
        self.assertEqual([row["turn_id"] for row in turns], [follow["turn_id"], start["turn_id"]])
        await self.operation("agy_close", **task)
        await self.call("agy_send", {**task, "operation_id": key(), "prompt": "refuse", "timeout_seconds": 17},
                        error="invalid_arguments", engine_refusal=True)
        self.assertEqual((await self.call("agy_get", task))["status"], "closed")
        await self.operation("agy_resume", **task)
        await self.operation("agy_close", **task, action="forget")
        imported = await self.operation("agy_sessions", workdir=str(work), action="import",
                                        session_id=start["session_id"], confirm_not_open=True)
        self.assertNotEqual(imported["task_id"], task["task_id"])
        await self.operation("agy_close", task_id=imported["task_id"])

    async def exercise_deadline(self, work):
        first = await self.operation("agy_start", engine="headless", workdir=str(work), prompt="first", timeout_seconds=13)
        task = {"task_id": first["task_id"]}
        await self.wait_for(task, "completed")
        second = await self.operation("agy_send", **task, expected_turn_id=first["turn_id"],
                                      prompt="#fake:print-timeout", timeout_seconds=17)
        await self.wait_for(task, "failed")
        failed = await self.call("agy_get", task)
        self.assertEqual((failed["error"]["code"], failed["stop_reason"]), ("turn_timeout", "print_timeout"))
        third = await self.operation("agy_send", **task, expected_turn_id=second["turn_id"], prompt="third")
        await self.wait_for(task, "completed")
        result = await self.call("agy_get", {**task, "view": "result", "turn_id": second["turn_id"]})
        self.assertEqual((result["status"], result["finished_reason"]), ("failed", "print_timeout"))
        self.assertTrue(result["evidence_complete"])
        turns = (await self.call("agy_history", task))["turns"]
        self.assertEqual([t["turn_id"] for t in turns], [third["turn_id"], second["turn_id"], first["turn_id"]])

    async def exercise(self, version):
        with environment(dry_run=True) as setup:
            log = setup.root / "native.ndjson"
            setup.env.update(FAKE_AGY_LOG=str(log), FAKE_AGY_VERSION="1.5.20")
            async with connection(setup, version) as (self.client, _, page):
                self.structured = version >= "2025-06-18"
                self.tools = {t["name"]: t for t in page["tools"]}
                self.assertEqual(self.tools.keys(), TOOLS.keys())
                for name, tool in self.tools.items():
                    self.assertEqual(tool["annotations"], TOOLS[name]["annotations"])
                    self.assertEqual("outputSchema" in tool, self.structured)
                    if self.structured:
                        with self.assertRaises(BridgeError, msg=tool["name"]):
                            validate({"ok": True, "result_version": 1}, tool["outputSchema"])
                try:
                    cases = list(wire_cases(setup.work))
                    self.assertEqual({name for name, *_ in cases}, self.tools.keys())
                    for name, args, valid, error in cases:
                        with self.subTest(name=name, args=args):
                            await self.call(name, args, error=error, valid=valid)
                    await self.exercise_aliases(setup.work)
                    await self.exercise_deadline(setup.work)
                    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
                    self.assertEqual(sum(r.get("method") == "session/prompt" for r in entries), 2)
                    self.assertEqual([r["message"]["content"] for r in entries if r.get("event") == "user"],
                                     ["first", "#fake:print-timeout", "third"])
                finally:
                    await setup.stop()

    async def test_november_2024(self):
        await self.exercise("2024-11-05")

    async def test_march_2025(self):
        await self.exercise("2025-03-26")

    async def test_june_2025(self):
        await self.exercise("2025-06-18")

    async def test_november_2025(self):
        await self.exercise("2025-11-25")
