"""Concurrent stdio MCP adapter with request-scoped cancellation and form review."""
import asyncio
import json
import sys
import uuid

from . import __version__, authority
from .broker import ensure_broker
from .contract import MCP_VERSIONS
from .dispatch import NoReply
from .errors import BridgeError
from .ipc import rpc
from .mcp_frames import Responses, encode
from .platforms import stdio_lines
from .review_forms import client_answer, client_form
from .security import public_result
from .tools import BY_NAME, FRAME_LIMIT, arguments, catalog, failure, result, success


def reject_constant(value):
    raise ValueError("Non-finite JSON number")


class MCP:
    def __init__(self, config):
        self.config = config
        self.version = None
        self.ready = False
        self.capabilities = {}
        self.requests = {}
        self.pending_ui = {}

    def send(self, data):
        frame = data + b"\n"
        if len(frame) > FRAME_LIMIT:
            raise BridgeError("result_too_large", "MCP frame exceeds the transport limit")
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()

    def write(self, **message):
        self.send(encode(**message))

    async def run(self):
        lines = stdio_lines(sys.stdin.buffer, FRAME_LIMIT)
        try:
            async for line in lines:
                try:
                    msg = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
                except (ValueError, UnicodeError, RecursionError):
                    self.write(id=None, error={"code": -32700, "message": "Invalid JSON"})
                    continue
                # Empty arrays and arrays outside March are one invalid request.
                batch = self.version == "2025-03-26" and isinstance(msg, list) and bool(msg)
                responses = Responses(self.requests, self.send, batch=batch)
                for item in msg if batch else (msg,):
                    self.receive(item, responses)
                responses.flush()
        except ValueError:
            self.write(id=None, error={"code": -32700, "message": "Input frame exceeds the transport limit"})
        finally:
            await lines.aclose()
            active = [task for task in self.requests.values() if task is not None]
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)

    def receive(self, msg, responses):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return responses.error(None, -32600, "Expected a JSON-RPC 2.0 object")
        rid = msg.get("id")
        if "id" in msg and type(rid) not in (str, int):
            return responses.error(None, -32600, "Invalid request ID")
        if "method" not in msg and "id" in msg:
            future = self.pending_ui.get(rid)
            if future and not future.done():
                future.set_result(msg)
            if future or "result" in msg or "error" in msg:
                return
        method, params = msg.get("method"), msg.get("params", {})
        if not isinstance(method, str) or "result" in msg or "error" in msg:
            return responses.error(rid, -32600, "Invalid request")
        if "id" not in msg:
            if isinstance(params, dict):
                self.notify(method, params)
            return
        if not responses.reserve(rid):
            return
        if not isinstance(params, dict):
            responses.error(rid, -32602, "Invalid request parameters")
        elif method == "initialize":
            self.initialize(rid, params, responses)
        elif method == "ping":
            responses.reply(id=rid, result={})
        elif not self.ready:
            responses.error(rid, -32002, "Initialize and send notifications/initialized first")
        elif method == "tools/list":
            if params.get("cursor"):
                responses.error(rid, -32602, "No tools/list cursor is available")
            else:
                responses.reply(id=rid, result={"tools": catalog(self.version)})
        elif method == "tools/call":
            responses.submit(rid, self.call, params)
        else:
            responses.error(rid, -32601, "Method not found")

    def notify(self, method, params):
        if method == "notifications/initialized" and self.version:
            self.ready = True
        if method == "notifications/cancelled":
            key = params.get("requestId")
            target = self.requests.get(key) if type(key) in (int, str) else None
            if target:
                target.cancel()

    def initialize(self, rid, p, responses):
        if self.version:
            responses.error(rid, -32600, "Already initialized")
            return
        client = p.get("clientInfo")
        if (not isinstance(p.get("protocolVersion"), str) or not isinstance(p.get("capabilities"), dict)
                or not isinstance(client, dict) or not all(isinstance(client.get(k), str) for k in ("name", "version"))):
            responses.error(rid, -32602, "Invalid initialize parameters")
            return
        self.version = p["protocolVersion"] if p["protocolVersion"] in MCP_VERSIONS else MCP_VERSIONS[-1]
        self.capabilities = p["capabilities"]
        responses.reply(id=rid, result={"protocolVersion": self.version, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "antigravity-mcp", "version": __version__},
                   "instructions": "Watch the task_id from agy_start with agy_events and use agy_review_request for human approvals. "
                   "Choose a new request_id (alias operation_id) for each operation and reuse it only for an identical call. "
                   "For agy_respond and agy_review_request, request_id (alias pending_request_id) comes from agy_events or agy_requests. "
                   "Inspect uncertain results with agy_get before sending new work. "
                   "Check the turn status and evidence for the coding outcome even when the read returns ok=true."})

    async def _request(self, method, *, args, **options):
        try:
            return await rpc(self.config, method, args=args, **options)
        except (OSError, EOFError) as exc:
            # A timeout around the entire RPC can also occur after the broker committed.
            refused = isinstance(exc, (FileNotFoundError, ConnectionRefusedError, PermissionError))
            raise NoReply(method, args, name=options.get("name"), attempted=not refused) from exc

    async def call(self, rid, p, *, reply=None):
        reply = reply or self.write
        name = p.get("name")
        if not isinstance(name, str) or name not in BY_NAME:
            reply(id=rid, error={"code": -32602, "message": "Unknown tool"})
            return
        tag = None
        try:
            a = arguments(name, p.get("arguments", {}))
            try:
                await ensure_broker(self.config)
            except (OSError, EOFError, NoReply) as exc:
                # A failed startup probe precedes any attempt to send this tool call.
                raise NoReply("tool", a, name=name, attempted=False) from exc
            if name == "agy_review_request":
                value = await self.review(a["request_id"])
            else:
                if name == "agy_events" and a.get("wait_seconds", 0)>0:
                    tag = str(uuid.uuid4())
                value = await self._request("tool", name=name, args=a, poll_id=tag)
            envelope = success(public_result(value, name, a))
        except asyncio.CancelledError:
            if tag:
                try:
                    await rpc(self.config, "cancel_poll", poll_id=tag, timeout=2)
                except (OSError, EOFError, BridgeError):
                    pass
            return
        except Exception as exc:
            error = exc if isinstance(exc, BridgeError) else BridgeError(
                "transport_unavailable" if isinstance(exc, (OSError, EOFError)) else "internal_error", "Unable to complete the local tool call")
            envelope = public_result(failure(error))
        reply(id=rid, result=result(envelope, self.version >= "2025-06-18"))

    async def review(self, rid):
        req = await self._request("review_form", args={"request_id": rid})
        form = client_form(req, self.version, self.capabilities)
        if form is None:
            raise authority.human_required(rid, config=self.config)
        key = "review:" + str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        self.pending_ui[key] = future
        try:
            self.write(id=key, method="elicitation/create", params=form)
            try:
                reply = await asyncio.wait_for(future, 300)
            except TimeoutError:
                return {"request_id": rid, "answered": False}
            error = reply.get("error")
            if ("result" not in reply and isinstance(error, dict) and type(error.get("code")) is int
                    and isinstance(error.get("message"), str)):
                # The client could not present the form. Its error text is untrusted.
                raise authority.human_required(rid, "The MCP client could not show the review form", config=self.config)
            response = client_answer(reply, form, req["kind"])
            if response is None:
                return {"request_id": rid, "answered": False}
            try:
                return await self._request("human_client", args={"request_id": rid, "response": response})
            except NoReply as exc:
                if "task_id" in req:
                    exc.ids["task_id"] = req["task_id"]
                raise
        finally:
            self.pending_ui.pop(key, None)
