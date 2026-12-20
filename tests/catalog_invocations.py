"""Replay a JSON array of blind choices in disposable fake states.

python -m tests.catalog_invocations choices.json > receipts.json
python -m tests.catalog_invocations --baseline > replay.json

The CLI version probe reports 1.5.21. The recorded fake ACP handshake
identifies 1.5.13. No other CLI, real account or human grant is used.
"""
import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.mcp import MCP
from antigravity_local_mcp.platforms import configure_child_watcher
from antigravity_local_mcp.schema import validate
from antigravity_local_mcp.tools import BY_NAME, arguments
from tests import catalog_trial as trial
from tests.helpers import FAKE, Harness
from tests.test_phase2_workspaces import WorkspaceTests


CLI_VERSION = "1.5.21"
GIT_CASES = {"q14", "q20", "q22", "q33"}
# Restrict replay independently of the answer key. No file selectors, attachments,
# additional directories, native flags, executable names or arbitrary fake directives.
LITERALS = {
    "task_id": ("t-shop",), "task_ids": (["t-shop"],), "project_id": ("p-shop",),
    "session_id": ("s-cart",), "plan_id": ("plan-cart",), "request_id": ("op-1", "r-build"),
    "operation_id": ("op-1",), "pending_request_id": ("r-build",), "engine": ("acp",), "mode": ("plan",),
    "prompt": ("Fix the cart total.", "Cover refunds too.", "Skip refunds."),
    "action": ("close", "list", "import", "create", "inspect", "handoff"),
    "response": ({"decision": "deny"}, {"option_id": "deny"}),
    "turn_id": ("turn-1", "turn-2", "turn-3"), "expected_turn_id": ("turn-2",),
}
SCALARS = {"after", "cursor", "wait_seconds", "limit", "offset", "requests_cursor", "requests_limit",
           "view", "include_archived", "include_thoughts", "refresh", "steer", "confirm_not_open",
           "format", "replay_history"}


def refusal(name, args):
    if not isinstance(name, str) or name not in trial.TOOLS:
        return "unknown_tool"
    try:
        validate(args, BY_NAME[name]["inputSchema"])
        arguments(name, args)
    except BridgeError as exc:
        return exc.code
    if any(key not in SCALARS and value not in LITERALS.get(key, ()) for key, value in args.items()):
        return "outside_fixture"
    return None


class Invocation(WorkspaceTests):
    """One fresh HOME, history, database, fake CLI and event loop per choice."""

    async def asyncSetUp(self):
        if self.choice["id"] in GIT_CASES:
            await super().asyncSetUp()
        else:
            await Harness.asyncSetUp(self)
        self.assertEqual(self.config.agy_binary, str(FAKE))
        self.assertFalse(self.config.approval_relay)

    async def prepare(self, case):
        if case in {"q13", "q17", "q21"}:
            return {}
        project = await self.call("projects", action="select", path=str(self.work))
        ids = {"p-shop": project["project_id"]}
        if case in {"q03", "q04", "q31", "q34"}:
            second = await self.call("projects", action="create", path=str(self.root / "docs"))
            if case != "q04":
                prompt = "Earlier" if case == "q03" else "#fake:permission"
                other = await self.start(prompt, project_id=second["project_id"])
                await self.wait_for(other["task_id"], "completed" if case == "q03" else "waiting")
                if case == "q03":
                    await self.control("close", other["task_id"], action="archive")
        if case in {"q04", "q07", "q15"}:
            return ids
        if case in {"q05", "q08"}:
            ids["s-cart"] = "native-cart"
            entries = [["cwd", str(self.work)], ["user_message_chunk", "Earlier"], ["agent_message_chunk", "Done."]]
            (self.history / "native-cart").write_text("".join(json.dumps(x) + "\n" for x in entries), encoding="utf-8")
            return ids
        if case in {"q20", "q22", "q33"}:
            plan = await self.worktree("plan", project_id=project["project_id"], name="cart")
            ids["plan-cart"] = plan["plan_id"]
            if case == "q20":
                return ids
            project = await self.worktree("create", plan_id=plan["plan_id"])
        if case in {"q09", "q19", "q29", "q31", "q34"}:
            task, req = await self.pending("#fake:permission")
            return {**ids, "t-shop": task["task_id"], "r-build": req["request_id"]}

        prompt, status = {
            "q02": ("#fake:crash", "needs_resume"),
            "q28": ("#fake:quota", "failed"),
            "q32": ("#fake:steer-wait", "running"),
        }.get(case, ("Earlier", "completed"))
        task = await self.start(prompt, project_id=project["project_id"])
        tid = ids["t-shop"] = task["task_id"]
        await self.wait_for(tid, status)
        if case in {"q24", "q27"}:
            await self.control("send", tid, prompt="#fake:steer-wait")
            await self.wait_for(tid, "running", turn_id="turn-2")
        if case in {"q12", "q16", "q25"}:
            for number in range(2, 7):
                await self.control("send", tid, prompt=f"Step {number}")
                await self.wait_for(tid, "completed", turn_id=f"turn-{number}")
            if case == "q12":
                today = int(time.time()) // 86400 * 86400
                for number, days in enumerate((2, 1, 1, 1, 1, 0), 1):
                    turn = self.store.turn(tid, f"turn-{number}")
                    stamp = today - days * 86400 + 60 * number
                    turn.update(started_at=stamp, ended_at=stamp + 1)
                    self.store.save_turn(tid, turn)
        if case in {"q01", "q10"}:
            # A real page past the fixed cursor avoids a wall-clock wait.
            while self.store.cursor() <= 42:
                self.store.event(task, "system", "system", {"message": "Progress"})
        if case in GIT_CASES:
            (Path(project["path"]) / "base.txt").write_text("Changed\n", encoding="utf-8")
        return ids

    async def runTest(self):
        ids = await self.prepare(self.choice["id"])
        args = dict(self.choice["arguments"])
        for key in ("project_id", "task_id", "session_id", "plan_id", "request_id", "pending_request_id"):
            if key in args:
                args[key] = ids.get(args[key], args[key])
        if "task_ids" in args:
            args["task_ids"] = [ids.get(i, i) for i in args["task_ids"]]

        # Exercise the MCP adapter and broker dispatch with only IPC and UI replaced.
        adapter = MCP(self.config)
        adapter.version = trial.CONDITIONS["protocol_version"]
        adapter.capabilities = {"elicitation": {"form": {}}}
        replies = []

        async def exchange(config, method, *, args, name=None, **kwargs):
            if method == "review_form":
                return self.service.pending_request(args["request_id"])
            self.assertEqual(method, "tool")
            return await self.service.call(name, args)

        def receive(**msg):
            if msg.get("method") == "elicitation/create":
                adapter.pending_ui[msg["id"]].set_result({"result": {"action": "cancel"}})
            else:
                replies.append(msg["result"]["structuredContent"])

        name = self.choice["name"]
        with patch("antigravity_local_mcp.mcp.ensure_broker", AsyncMock(return_value={})), \
             patch("antigravity_local_mcp.mcp.rpc", exchange), patch.object(adapter, "write", receive):
            await adapter.call(1, {"name": name, "arguments": args})
        value, = replies
        validate(value, BY_NAME[name]["outputSchema"])
        if name == "agy_review_request" and value["ok"]:
            self.assertFalse(value["answered"])
            self.assertEqual(self.service.pending_request(value["request_id"])["status"], "pending")
        self.receipt = {**self.choice, "ok": value["ok"], "result_version": value["result_version"]}
        if not value["ok"]:
            self.receipt["code"] = value["error"]["code"]


def replay(choices):
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TMPDIR", "TEMP", "TMP",
               "LANG", "LC_ALL", "AGY_MCP_TEST_TMP"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(FAKE_AGY_VERSION=CLI_VERSION, PYTHONDONTWRITEBYTECODE="1")
    receipts = []
    seen = set()
    # On Windows the fixture root's privacy check needs Path.home() before
    # Harness installs the individual choice's home. Never use the caller's.
    with tempfile.TemporaryDirectory(dir=env.get("AGY_MCP_TEST_TMP")) as home, \
         patch.dict(os.environ, env, clear=True, HOME=home, USERPROFILE=home):
        for row in choices:
            if set(row) != {"id", "name", "arguments"} or row["id"] not in trial.CASES or row["id"] in seen:
                raise ValueError("Expected unique trial choices with id, name and arguments")
            seen.add(row["id"])
            reason = refusal(row["name"], row["arguments"])
            if reason:
                receipts.append({**row, "ok": False, "code": reason, "dispatched": False})
                continue
            case = Invocation()
            case.choice = row
            outcome = case.run()
            if not outcome.wasSuccessful() or outcome.skipped:
                raise RuntimeError(outcome.errors + outcome.failures + outcome.skipped)
            receipts.append(case.receipt)
    return receipts


def baseline_choices():
    saved = trial.load(trial.FIXTURES / "reader_receipts.json")
    return [{k: r[k] for k in ("id", "name", "arguments")} for r in saved["receipts"]]


if __name__ == "__main__":
    configure_child_watcher()
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("choices", type=Path, nargs="?")
    inputs.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    print(json.dumps(replay(baseline_choices() if args.baseline else trial.load(args.choices)), indent=2))
