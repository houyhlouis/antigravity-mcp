"""Run the operator workflow from an unrelated directory with a private fake CLI."""
import asyncio
import json
import os
import shlex
import shutil
import sys
import unittest
from pathlib import Path

import antigravity_local_mcp

if __name__ == "__main__":
    # release_check invokes the wheel's interpreter in isolated mode. Verify
    # the actual import before making the checkout's test helpers available.
    if not Path(antigravity_local_mcp.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("Expected the bridge from the temporary wheel installation")
    sys.path.append(str(Path(__file__).resolve().parents[1]))

from antigravity_local_mcp.broker import stop_broker
from antigravity_local_mcp.platforms import configure_child_watcher
from antigravity_local_mcp.store import SCHEMA_VERSION
from tests import test_wire
from tests.helpers import Files, ROOT, key


class OperatorTest(Files, unittest.IsolatedAsyncioTestCase):
    console = None
    process = test_wire.WireTest.process
    cli = test_wire.WireTest.cli
    tool = test_wire.WireTest.tool
    waiting = test_wire.WireTest.waiting
    client = test_wire.WireTest.client

    async def asyncSetUp(self):
        self.files()
        for name in ("PYTHONHOME", "PYTHONPATH"):
            os.environ.pop(name, None)
        self.path = self.root / "operator's $settings & config.toml"
        self.config = self.configure()
        self.addAsyncCleanup(stop_broker, self.config)
        if self.console:
            self.command = (self.console,)
            self.alternate = (sys.executable, "-m", "antigravity_local_mcp")
        else:
            source = self.root / "operator's source & tools"
            package = source / "antigravity_local_mcp"
            package.mkdir(parents=True)
            for path in (ROOT / package.name).glob("*.py"):
                shutil.copyfile(path, package / path.name)
            shutil.copyfile(ROOT / "server.py", source / "server.py")
            self.command = self.alternate = (sys.executable, str(source / "server.py"))

    async def run_instruction(self, instruction, expected_argv, *, deny=False, expected=0):
        # Verify the complete command against fixture-owned paths before running it.
        if sys.platform == "win32":
            rendered = "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in expected_argv)
            self.assertEqual(instruction.casefold(), rendered.casefold())
            argv = ("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    instruction + (" --deny" if deny else "") + "; exit $LASTEXITCODE")
        else:
            self.assertEqual(instruction, shlex.join(expected_argv))
            argv = ("/bin/sh", "-c", instruction + (" --deny" if deny else ""))
        proc = await asyncio.create_subprocess_exec(*argv, cwd=self.home, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 20)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        self.assertEqual(proc.returncode, expected, (out+err).decode(errors="replace"))
        return json.loads(out)

    async def test_review_and_mismatch_stop_commands_select_active_installation_and_config(self):
        for version, command in (("2025-06-18", self.command), ("2025-11-25", self.alternate)):
            with self.subTest(version=version, command=command):
                self.config = self.configure(max_live_sessions=4)
                client, _ = await self.client(version, {"elicitation": {"form": {}}}, command=command, cwd=self.work)
                status = (await client.call("agy_status", {}))["result"]["structuredContent"]
                self.assertEqual(status["bridge_version"], antigravity_local_mcp.__version__)
                self.assertEqual((status["version"], status["agy_version"]), ("1.5.13", "1.5.13"))
                self.assertTrue(status["installation_ready"])
                self.assertFalse(status["approval_relay"])
                task, request = await self.waiting()
                rid = request["request_id"]
                args = {"name": "agy_review_request", "arguments": {"pending_request_id": rid}}
                await client.send(id=3, method="tools/call", params=args)
                form = await client.read()
                self.assertEqual(form["method"], "elicitation/create")
                self.assertEqual("mode" in form["params"], version == "2025-11-25")
                await client.send(id=form["id"], error={"code": -32601, "message": "Method not found"})
                reply = (await client.read())["result"]
                self.assertTrue(reply["isError"])
                error = reply["structuredContent"]["error"]
                self.assertEqual(error["code"], "human_review_required")
                self.assertEqual(error["ids"], {"pending_request_id": rid})
                # A late duplicate reply to that form must never answer a subsequent review.
                deny = {"action": "accept", "content": {"decision": "deny"}}
                await client.send(id=form["id"], result=deny)
                await client.send(id=4, method="tools/call", params=args)
                second = await client.read()
                self.assertEqual(second["method"], "elicitation/create")
                self.assertNotEqual(form["id"], second["id"])
                terminal = "PowerShell terminal" if sys.platform == "win32" else "terminal"
                step, = error["next_steps"]
                instruction = step.removeprefix("Ask the user to run ").removesuffix(f" in their own {terminal}.")
                argv = (*command, "--config", str(self.path), "review", rid)
                noninteractive = await self.run_instruction(instruction, argv, expected=1)
                self.assertEqual(noninteractive["error"]["next_steps"], [step])
                self.assertEqual((await self.tool("requests"))["requests"], [request])
                denied = await self.run_instruction(instruction, argv, deny=True)
                decision = denied["decision"]
                self.assertGreater(decision["time"], 0)
                self.assertEqual((decision["by"], decision["option_id"]), ("human_terminal", "deny"))
                self.assertEqual(decision["outcome"], {"outcome": "selected", "optionId": "deny"})
                await client.send(id=second["id"], result=deny)
                stale = (await client.read())["result"]["structuredContent"]["error"]
                self.assertEqual((stale["code"], stale["status"]), ("stale_request", "answered"))
                self.assertEqual(stale["decision"], decision)
                self.assertEqual((await self.tool("requests"))["requests"], [])
                await self.tool("close", task_id=task["task_id"], request_id=key())
                await client.close()
                self.configure(max_live_sessions=2)
                out, _ = await self.cli("status", command=command, cwd=self.work, expected=1)
                mismatch = json.loads(out)["error"]
                self.assertEqual(mismatch["code"], "broker_identity_mismatch")
                stopped = await self.run_instruction(mismatch["next_steps"][0], (*command, "--config", str(self.path), "stop"))
                self.assertEqual(stopped["pid"], status["broker"]["pid"])
                self.assertTrue(stopped["stopped"])

    async def test_adapters_keep_their_endpoint_until_restart(self):
        async def connect():
            client, _ = await self.client("2025-11-25", {}, command=self.command, cwd=self.work)
            return client

        async def status(client):
            return (await client.call("agy_status", {}))["result"]["structuredContent"]

        async def doctor():
            return json.loads((await self.cli("doctor", "--json", command=self.command, cwd=self.home))[0])

        if sys.platform != "win32":
            self.path.chmod(0o666)
            out, _ = await self.cli("doctor", "--json", command=self.command, cwd=self.home, expected=1)
            self.assertEqual(json.loads(out)["error"]["code"], "invalid_arguments")
            self.assertEqual(self.native(), [])
            self.path.chmod(0o600)
            self.assertEqual(self.path.stat().st_uid, os.getuid())
        old = await connect()
        initial = await status(old)
        old_report = await doctor()
        self.assertEqual(old_report["endpoint"], self.config.endpoint)
        self.assertEqual(old_report["database_schema"], SCHEMA_VERSION)
        self.assertEqual(initial["broker"]["fingerprint"], self.config.fingerprint)
        await self.waiting()
        updated = self.configure(state_dir=str(self.root / "new"), max_live_sessions=2)
        self.addAsyncCleanup(stop_broker, updated)
        empty = await doctor()
        self.assertEqual(empty["endpoint"], updated.endpoint)
        self.assertIsNone(empty["broker"])
        self.assertIsNone(empty["database_schema"])
        self.assertFalse(json.loads((await self.cli("stop", command=self.command, cwd=self.home))[0])["stopped"])
        new = await connect()
        current = await status(new)
        self.assertEqual(current["max_live_sessions"], 2)
        self.assertEqual(current["pending_requests"], [])
        self.assertEqual(current["broker"]["fingerprint"], updated.fingerprint)
        self.assertNotEqual(current["broker"]["pid"], initial["broker"]["pid"])
        report = await doctor()
        self.assertEqual(report["broker"]["pid"], current["broker"]["pid"])
        self.assertEqual(report["bridge_version"], antigravity_local_mcp.__version__)
        self.assertEqual(report["agy_version"], "1.5.13")
        self.assertEqual(report["database_schema"], SCHEMA_VERSION)
        retained = await status(old)
        self.assertEqual(retained["broker"], initial["broker"])
        self.assertEqual(len(retained["pending_requests"]), 1)
        await old.close()
        restarted = await connect()
        self.assertEqual((await status(restarted))["broker"], current["broker"])


if __name__ == "__main__":
    configure_child_watcher()
    OperatorTest.console = sys.argv.pop(1)
    unittest.main(verbosity=2)
