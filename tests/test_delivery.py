"""Broker delivery faults with the real MCP result adapter and disposable peers."""
import asyncio
import ctypes
import json
import stat
import threading
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from antigravity_local_mcp import broker, ipc, windows
from antigravity_local_mcp.contract import MCP_VERSIONS
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.mcp import MCP
from antigravity_local_mcp.schema import validate
from antigravity_local_mcp.service import Service
from antigravity_local_mcp.tools import BY_NAME
from tests.helpers import Files


class Calls:
    async def invoke(self, name, args, answer=None):
        results = []

        def write(**message):
            if message.get("method") == "elicitation/create":
                self.bridge.pending_ui[message["id"]].set_result({"result": answer})
            else:
                results.append(message)

        with patch.object(self.bridge, "write", write):
            await self.bridge.call(42, {"name": name, "arguments": args})
        message, = results
        self.assertEqual(message["id"], 42)
        result = message["result"]
        envelope = json.loads(result["content"][0]["text"])
        self.assertIs(result.get("isError", False), not envelope["ok"])
        if self.bridge.version >= "2025-06-18":
            self.assertEqual(result["structuredContent"], envelope)
        else:
            self.assertNotIn("structuredContent", result)
        validate(envelope, BY_NAME[name]["outputSchema"])
        return envelope


class DeliveryTest(Calls, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = SimpleNamespace(fingerprint="fixture", endpoint="fixture", socket=Mock(), state_dir=Mock())
        self.config.socket.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=123)
        self.bridge = MCP(self.config)
        self.bridge.version = MCP_VERSIONS[-1]
        self.args = {"task_id": "task", "operation_id": "op", "prompt": "secret prompt"}
        self.startup = self.enterContext(patch("antigravity_local_mcp.mcp.ensure_broker"))

    def check_lost_send(self, error):
        self.assertEqual(error["code"], "transport_unavailable")
        self.assertFalse(error["retryable"])
        self.assertTrue(error["uncertain"])
        self.assertEqual(error["ids"], {"task_id": "task", "operation_id": "op"})
        steps = " ".join(error["next_steps"])
        for word in ("agy_get", "identical", "operation_id", "arguments"):
            self.assertIn(word, steps)
        self.assertNotIn("secret", str(error))

    async def test_lost_rpc_by_revision_and_key_spelling(self):
        for version in MCP_VERSIONS:
            self.bridge.version = version
            for alias in ("operation_id", "request_id"):
                args = {"task_id": "task", alias: "op", "prompt": "secret prompt"}
                with self.subTest(version=version, alias=alias), \
                        patch("antigravity_local_mcp.mcp.rpc", side_effect=TimeoutError("secret")) as rpc:
                    self.check_lost_send((await self.invoke("agy_send", args))["error"])
                    rpc.assert_awaited_once_with(self.config, "tool", name="agy_send", poll_id=None,
                                                args={"task_id": "task", "request_id": "op", "prompt": "secret prompt"})

    async def test_failed_startup_or_ping_cannot_dispatch_a_tool(self):
        for failure in (TimeoutError("secret"), ConnectionRefusedError(), broker.ensure_broker):
            with self.subTest(failure=failure), self.unix("reply", TimeoutError()) as writer, \
                    patch("antigravity_local_mcp.mcp.rpc") as rpc, patch.object(broker, "private_dir"):
                self.startup.side_effect = failure
                error = (await self.invoke("agy_send", self.args))["error"]
                self.assertEqual(error["code"], "transport_unavailable")
                self.assertFalse(error["uncertain"])
                self.assertEqual(error["ids"], {"task_id": "task", "operation_id": "op"})
                self.assertNotIn("secret", str(error))
                rpc.assert_not_awaited()
                if failure is broker.ensure_broker:
                    writer.write.assert_called_once()
                    self.assertEqual(json.loads(writer.write.call_args.args[0])["method"], "ping")

    @contextmanager
    def unix(self, phase, failure):
        reader, writer = AsyncMock(), Mock(drain=AsyncMock(), wait_closed=AsyncMock())
        connect = AsyncMock(return_value=(reader, writer))
        reader.readline.return_value = b""
        if phase == "data":
            reader.readline.return_value = failure
        else:
            {"connect": connect, "write": writer.write, "drain": writer.drain,
             "reply": reader.readline}[phase].side_effect = failure
        with patch.object(ipc, "sys", SimpleNamespace(platform="linux")), \
                patch.object(ipc, "os", SimpleNamespace(getuid=lambda: 123)), \
                patch.object(ipc, "unix_peer_uid", return_value=123), \
                patch.object(asyncio, "open_unix_connection", connect, create=True):
            yield writer

    async def test_unix_faults_around_the_first_write(self):
        for phase in ("connect", "write", "drain", "reply"):
            for exc in (TimeoutError, BrokenPipeError, ConnectionResetError):
                with self.subTest(phase=phase, error=exc), self.unix(phase, exc("secret")) as writer:
                    error = (await self.invoke("agy_send", self.args))["error"]
                    if phase == "connect":
                        self.assertEqual(error["code"], "transport_unavailable")
                        self.assertFalse(error["uncertain"])
                        writer.write.assert_not_called()
                    else:
                        self.check_lost_send(error)
                        writer.write.assert_called_once()
                        writer.close.assert_called_once()

    @contextmanager
    def pipe(self, phase, failure, reply=b""):
        """Run the named-pipe client and worker, replacing only the Win32 calls."""
        api, calls = Mock(), []
        api.kernel.CreateFileW.return_value = 123
        api.kernel.GetNamedPipeServerProcessId.return_value = True
        api.process_sid.return_value = "foreign" if phase == "identity" else "owner"
        api.handle.return_value = 456
        count = 0

        def transfer(at, size):
            nonlocal count
            calls.append(at)
            if at == phase:
                raise failure
            count = size
            return True

        def write(handle, buffer, size, synchronous, overlapped):
            return transfer("ACK" if buffer.raw == b"ACK\n" else "write", size)

        def read(handle, buffer, size, synchronous, overlapped):
            ctypes.memmove(buffer, reply, len(reply))
            return transfer("reply", len(reply))

        def result(handle, overlapped, actual, wait):
            actual._obj.value = count
            return True

        api.kernel.WriteFile.side_effect = write
        api.kernel.ReadFile.side_effect = read
        api.kernel.GetOverlappedResult.side_effect = result
        if phase == "connect":
            api.kernel.CreateFileW.side_effect = failure
        if phase == "event":
            api.kernel.CreateEventW.side_effect = failure
        with patch.object(ipc, "sys", SimpleNamespace(platform="win32")), \
                patch.object(windows, "api", return_value=api), patch.object(windows, "current_sid", return_value="owner"):
            yield calls
        self.assertEqual((windows.CLIENT_BUDGET.active, windows.IO_BUDGET.active), (0, 0))

    async def test_pipe_faults_around_the_first_write(self):
        for phase in ("connect", "event", "identity", "write", "reply"):
            for exc in (TimeoutError, BrokenPipeError):
                with self.subTest(phase=phase, error=exc), self.pipe(phase, exc("secret")) as calls:
                    error = (await self.invoke("agy_send", self.args))["error"]
                    if phase in ("connect", "event", "identity"):
                        self.assertEqual(error["code"], "transport_unavailable")
                        self.assertFalse(error["uncertain"])
                        self.assertEqual(calls, [])
                    else:
                        self.check_lost_send(error)
                        self.assertEqual(calls.count("write"), 1)

    async def test_no_write_when_connection_uses_up_the_budget(self):
        for transport in (self.unix, self.pipe):
            with self.subTest(peer=transport.__name__), transport("data", b"") as peer:
                with self.assertRaises(BridgeError) as caught:
                    await ipc.rpc(self.config, "tool", name="agy_send", args=self.args, timeout=0)
                self.assertFalse(caught.exception.uncertain)
                self.assertEqual(caught.exception.ids, {"operation_id": "op", "task_id": "task"})
                if transport == self.unix:
                    peer.write.assert_not_called()
                else:
                    self.assertEqual(peer, [])

    def test_cancel_during_pipe_setup_prevents_a_late_write(self):
        writing, cancelled = threading.Event(), threading.Event()
        with self.pipe("data", None) as calls:
            windows.api().kernel.CreateEventW.side_effect = lambda *_: cancelled.set()
            with self.assertRaises(ConnectionAbortedError):
                windows.write_line(windows.OwnedPipe(123), b"request", cancelled=cancelled, writing=writing)
            self.assertFalse(writing.is_set())
            self.assertEqual(calls, [])

    async def test_interrupted_reply(self):
        for raw in (b"", b"\xff", b'{"result":', b'{}', b'{"error":{}}'):
            with self.subTest(raw=raw), self.unix("data", raw):
                self.check_lost_send((await self.invoke("agy_send", self.args))["error"])
            with self.subTest(pipe=raw), self.pipe("data", None, raw + b"\n" if raw else b""):
                self.check_lost_send((await self.invoke("agy_send", self.args))["error"])

    async def test_broker_rejection_survives_a_late_disconnect(self):
        refusal = BridgeError("transport_unavailable", "Refused", retryable=True, ids={"project_id": "known"},
                              next_steps=["Inspect the checkout."], detail={"stage": 3}).to_dict()
        raw = json.dumps({"error": refusal}).encode() + b"\n"
        with self.unix("data", raw) as writer:
            writer.wait_closed.side_effect = BrokenPipeError("disconnect")
            self.assertEqual((await self.invoke("agy_send", self.args))["error"], refusal)
        with self.pipe("ACK", TimeoutError(), raw) as calls:
            self.assertEqual((await self.invoke("agy_send", self.args))["error"], refusal)
            self.assertEqual(calls, ["write", "reply", "ACK"])

    async def test_identity_and_ownership_checks_precede_the_write(self):
        with self.unix("data", b"") as writer, patch.object(ipc, "unix_peer_uid", return_value=999):
            error = (await self.invoke("agy_send", self.args))["error"]
            self.assertIn("another OS account", error["message"])
            self.assertFalse(error["uncertain"])
            writer.write.assert_not_called()
        with self.unix("data", b"") as writer:
            self.config.socket.lstat.return_value.st_mode |= 0o004
            error = (await self.invoke("agy_send", self.args))["error"]
            self.assertIn("private", error["message"])
            self.assertFalse(error["uncertain"])
            writer.write.assert_not_called()

    async def test_reads_and_long_poll_do_not_imply_a_write(self):
        cases = [("agy_get", {"task_id": "task"}), ("agy_events", {"cursor": 13, "wait_seconds": 25}),
                 ("agy_status", {}), ("agy_projects", {}), ("agy_sessions", {"action": "list", "project_id": "p"}),
                 ("agy_worktrees", {"action": "inspect", "project_id": "p"})]
        for transport in (self.unix, self.pipe):
            for name, args in cases:
                with self.subTest(peer=transport.__name__, name=name), transport("reply", TimeoutError()):
                    error = (await self.invoke(name, args))["error"]
                    self.assertEqual(error["code"], "transport_unavailable")
                    self.assertFalse(error["uncertain"])
                    self.assertNotIn("operation_id", error["ids"])
                    self.assertNotIn("key", " ".join(error["next_steps"]))
                    if name == "agy_events":
                        self.assertIn("cursor", " ".join(error["next_steps"]))
            with transport("reply", BrokenPipeError()), self.assertRaises(BridgeError) as caught:
                await ipc.rpc(self.config, "cancel_poll", poll_id="poll")
            self.assertFalse(caught.exception.uncertain)
            self.assertEqual(caught.exception.ids, {})

    async def test_keyed_and_unkeyed_actions(self):
        cases = [("agy_start", {"operation_id": "op", "workdir": "/fixture", "prompt": "secret"}, "agy_list"),
                 ("agy_sessions", {"action": "import", "request_id": "op", "session_id": "s",
                                   "confirm_not_open": True, "project_id": "p"}, "agy_list"),
                 ("agy_worktrees", {"action": "cleanup", "project_id": "p", "request_id": "op"}, "agy_worktrees"),
                 ("agy_worktrees", {"action": "create", "plan_id": "plan", "operation_id": "op"}, "agy_worktrees"),
                 ("agy_worktrees", {"action": "plan", "name": "name", "project_id": "p"}, "agy_projects"),
                 ("agy_projects", {"action": "create", "path": "/fixture"}, "agy_projects"),
                 ("agy_projects", {"action": "select", "path": "/fixture"}, "agy_projects")]
        for name, args, inspect in cases:
            with self.subTest(name=name, args=args), self.unix("reply", EOFError()):
                error = (await self.invoke(name, args))["error"]
                self.assertTrue(error["uncertain"])
                self.assertFalse(error["retryable"])
                steps = " ".join(error["next_steps"])
                self.assertIn(inspect, steps)
                if "request_id" in args or "operation_id" in args:
                    self.assertEqual(error["ids"]["operation_id"], "op")
                    self.assertIn("identical", steps)
                else:
                    self.assertNotIn("operation_id", error["ids"])
                    self.assertNotIn("key", steps)

    async def test_terminal_answer_and_redacted_keys(self):
        for transport in (self.unix, self.pipe):
            with self.subTest(peer=transport.__name__), transport("reply", TimeoutError()):
                with self.assertRaises(BridgeError) as caught:
                    await ipc.rpc(self.config, "human_terminal", args={"request_id": "pending",
                                                                       "response": {"decision": "deny"}})
                self.assertTrue(caught.exception.uncertain)
                self.assertEqual(caught.exception.ids, {"pending_request_id": "pending"})
                self.assertIn("agy_requests", " ".join(caught.exception.next_steps))
        with self.unix("reply", BrokenPipeError("private")):
            reply = await self.invoke("agy_send", {**self.args, "operation_id": "sk-private"})
            self.assertTrue(reply["redacted"])
            self.assertEqual(reply["error"]["ids"]["operation_id"], "[REDACTED]")
            self.assertNotIn("private", str(reply))


class LocalDeliveryTest(Calls, Files, unittest.IsolatedAsyncioTestCase):
    """Fault a real socket or named pipe on the host OS, around the actual broker dispatcher."""

    async def asyncSetUp(self):
        self.files()
        self.bridge = MCP(self.config)
        self.bridge.version = MCP_VERSIONS[-1]
        self.bridge.capabilities = {"elicitation": {"form": {}}}
        self.requests = []
        self.drop = None
        listening = asyncio.Event()

        def service(config, store):
            self.service = Service(config, store)
            return self.service

        async def listen(config, handle):
            async def dispatch(data):
                req = json.loads(data)
                self.requests.append(req)
                target = req["name"] or req["method"]
                if self.drop == (target, "before"):
                    raise ConnectionResetError("Disconnected before the handler ran")
                reply = await handle(data)
                if self.drop == (target, "after"):
                    self.lost = json.loads(reply)
                    raise ConnectionResetError("Disconnected after commit")
                return reply

            server = await ipc.listen(config, dispatch)
            listening.set()
            return server

        self.enterContext(patch.object(broker, "listen", listen))
        self.enterContext(patch.object(broker, "Service", service))
        self.enterContext(patch("os.umask"))
        self.enterContext(patch.object(asyncio.get_running_loop(), "add_signal_handler"))
        self.enterContext(patch("signal.signal"))
        self.broker = asyncio.create_task(broker.run_broker(self.config))
        self.addAsyncCleanup(self.stop)
        await asyncio.wait_for(listening.wait(), 5)

    async def stop(self):
        if not self.broker.done():
            await ipc.rpc(self.config, "stop", timeout=5)
        await asyncio.wait_for(self.broker, 15)

    async def state(self, tid, status):
        async with asyncio.timeout(10), self.service.condition:
            await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == status)

    def prompts(self):
        return [r["params"]["prompt"][0]["text"] for r in self.native() if r.get("method") == "session/prompt"]

    async def test_before_handler_and_after_commit_then_identical_replay(self):
        start = {"operation_id": "start", "workdir": str(self.work), "prompt": "first"}
        self.drop = ("agy_start", "before")
        lost = (await self.invoke("agy_start", start))["error"]
        self.assertTrue(lost["uncertain"])
        self.assertEqual(lost["ids"], {"operation_id": "start"})
        self.assertEqual(self.prompts(), [])
        self.assertEqual((await self.invoke("agy_list", {}))["tasks"], [])
        self.drop = None
        tid = (await self.invoke("agy_start", start))["task_id"]
        await self.state(tid, "completed")
        args = {"task_id": tid, "operation_id": "op", "prompt": "second"}
        self.drop = ("agy_send", "after")
        lost = (await self.invoke("agy_send", args))["error"]
        self.assertTrue(lost["uncertain"])
        self.assertEqual(lost["ids"], {"task_id": tid, "operation_id": "op"})
        self.assertEqual(sum(req["name"] == "agy_send" for req in self.requests), 1)
        self.drop = None
        await self.state(tid, "completed")
        args["request_id"] = args.pop("operation_id")
        replay = await self.invoke("agy_send", args)
        self.assertEqual(replay, {"ok": True, "result_version": 1, **self.lost["result"]})
        conflict = (await self.invoke("agy_send", {**args, "prompt": "different"}))["error"]
        self.assertEqual((conflict["code"], conflict["ids"], conflict["uncertain"]),
                         ("operation_conflict", {"operation_id": "op"}, False))
        self.assertEqual(self.prompts(), ["first", "second"])

    async def test_concurrent_key_returns_broker_uncertainty_without_a_second_dispatch(self):
        start = {"request_id": "start", "workdir": str(self.work), "prompt": "first"}
        tid = (await self.invoke("agy_start", start))["task_id"]
        await self.state(tid, "completed")
        args = {"task_id": tid, "request_id": "op", "prompt": "second"}
        entered, release = asyncio.Event(), asyncio.Event()
        control = self.service.control

        async def held(action, values):
            entered.set()
            await asyncio.wait_for(release.wait(), 8)
            return await control(action, values)

        with patch.object(self.service, "control", held):
            first = asyncio.create_task(ipc.rpc(self.config, "tool", name="agy_send", args=args))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                error = (await self.invoke("agy_send", args))["error"]
                self.assertEqual(error["code"], "operation_uncertain")
                self.assertTrue(error["uncertain"])
                self.assertEqual(error["ids"], {"task_id": tid, "operation_id": "op"})
                self.assertEqual(self.prompts(), ["first"])
            finally:
                release.set()
                await asyncio.wait_for(first, 8)
        await self.state(tid, "completed")
        self.assertEqual(self.prompts(), ["first", "second"])

    async def test_reply_loss_for_agent_and_explicit_human_answers(self):
        for name, target, authority in (("agy_respond", "agy_respond", "agent"),
                                        ("agy_review_request", "human_client", "human_client")):
            with self.subTest(name=name):
                start = {"request_id": name, "workdir": str(self.work), "prompt": "#fake:permission"}
                tid = (await self.invoke("agy_start", start))["task_id"]
                await self.state(tid, "waiting")
                request, = (await self.invoke("agy_requests", {"task_id": tid}))["requests"]
                rid = request["request_id"]
                refused = await self.invoke("agy_respond", {"request_id": rid, "response": {"decision": "allow"}})
                self.assertEqual(refused["error"]["code"], "human_review_required")
                self.assertEqual(refused["error"]["ids"], {"pending_request_id": rid})
                ids = {"pending_request_id": rid}
                if name == "agy_review_request":
                    self.drop = ("review_form", "after")
                    read = (await self.invoke(name, ids))["error"]
                    self.assertFalse(read["uncertain"])
                    self.assertEqual(read["ids"], ids)
                    self.assertIn("agy_requests", " ".join(read["next_steps"]))
                    self.assertEqual(self.service.pending_request(rid)["status"], "pending")
                    args = {"request_id": rid}
                    ids["task_id"] = tid
                else:
                    args = {**ids, "response": {"decision": "deny"}}
                self.drop = (target, "after")
                answer = {"action": "accept", "content": {"decision": "deny"}}
                error = (await self.invoke(name, args, answer))["error"]
                self.assertTrue(error["uncertain"])
                self.assertFalse(error["retryable"])
                self.assertEqual(error["ids"], ids)
                self.assertIn("agy_requests", " ".join(error["next_steps"]))
                self.assertNotIn("operation_id", str(error))
                self.assertEqual(self.lost["result"]["decision"]["by"], authority)
                self.assertEqual(self.bridge.pending_ui, {})
                self.drop = None
                await self.state(tid, "completed")
                self.assertEqual((await self.invoke("agy_requests", {"task_id": tid}))["requests"], [])
                events = (await self.invoke("agy_events", {"task_id": tid}))["events"]
                resolved = [e["data"] for e in events if e["kind"] == "request_resolved"]
                self.assertEqual(resolved, [{"request_id": rid, "status": "answered",
                                             "decision": self.lost["result"]["decision"]}])
                closed = await self.invoke("agy_close", {"request_id": name + "-close", "task_id": tid})
                self.assertTrue(closed["ok"])
        native = [m["result"] for m in self.native() if "result" in m]
        self.assertEqual(native, [{"outcome": {"outcome": "selected", "optionId": "deny"}}] * 2)

    async def test_client_cancellation_releases_a_poll_even_when_cancel_reply_is_lost(self):
        entered, released = asyncio.Event(), asyncio.Event()
        events = self.service.events

        async def waiting(args):
            entered.set()
            try:
                return await events(args)
            finally:
                released.set()

        self.drop = ("cancel_poll", "after")
        with patch.object(self.service, "events", waiting), patch.object(self.bridge, "write") as write:
            poll = asyncio.create_task(self.bridge.call(17, {"name": "agy_events", "arguments": {"wait_seconds": 25}}))
            await asyncio.wait_for(entered.wait(), 5)
            poll.cancel()
            await asyncio.wait_for(poll, 8)
            await asyncio.wait_for(released.wait(), 5)
            write.assert_not_called()
        query, cancel = [req for req in self.requests if req["method"] != "ping"]
        self.assertEqual((query["name"], cancel["method"]), ("agy_events", "cancel_poll"))
        self.assertTrue(query["poll_id"])
        self.assertEqual(query["poll_id"], cancel["poll_id"])
        self.assertEqual(self.prompts(), [])
