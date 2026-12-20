"""One ACP peer per conversation. All callbacks run on the broker's event loop."""
import asyncio
import time
from contextlib import asynccontextmanager

from . import __version__, authority, lifecycle as life
from .acp import Peer
from .acp_settings import SettingsChange, check_dispatch
from .agy_cli import agy_argv, compatibility
from .contract import ACP_VERSION, CLIENT_CAPABILITIES, object_field, session_capabilities
from .errors import BridgeError
from .path_identity import same_object
from .process_identity import start_identity
from .events import Journal, options
from .prompts import check_capabilities
from .security import preview
from .security import json_text
from .store import transactional

CLOSE_TIMEOUT = 5


def optional(feature):
    return BridgeError("optional_capability_unavailable", f"{feature} is unavailable")


def choices(section, field, key):
    entries = section.get(field)
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict) and isinstance(entry.get(key), str) and entry[key]]


async def initialize(peer):
    init = await peer.request("initialize", {"protocolVersion": ACP_VERSION, "clientCapabilities": CLIENT_CAPABILITIES,
                                 "clientInfo": {"name": "antigravity-mcp", "version": __version__}})
    if type(init.get("protocolVersion")) is not int or init["protocolVersion"] != ACP_VERSION:
        raise BridgeError("agy_unsupported", "Antigravity must support ACP protocol version 1")
    version = object_field(init, "agentInfo").get("version")
    info = compatibility(version)
    if version is not None and info["status"] == "unsupported":
        raise BridgeError("agy_unsupported", "Antigravity 1.5.0 or later is required")
    capabilities = object_field(init, "agentCapabilities")
    if "promptCapabilities" in capabilities:
        capabilities["promptCapabilities"] = object_field(capabilities, "promptCapabilities")
    return capabilities, info["version"]


@asynccontextmanager
async def query_peer(service, cwd, update=None):
    def reject(msg):
        if "id" in msg:
            if msg["method"] == "session/request_permission":
                answer = {"result": {"outcome": {"outcome": "cancelled"}}}
            elif msg["method"] == "elicitation/create" and msg.get("params", {}).get("mode", "form") == "form":
                answer = {"result": {"action": "cancel"}}
            else:
                answer = {"error": {"code": -32601, "message": "Read-only session query has no client tools"}}
            peer.write({"id": msg["id"], **answer})
        elif update and msg["method"] == "session/update":
            update(msg["params"])
    peer = Peer(reject, lambda _:None, lambda _:None)
    executable = await service.workers.run(service.native.check_engine, "acp")
    argv = [*agy_argv(executable.path), "acp"]
    if service.config.disable_telemetry:
        argv.append("--disable-telemetry")
    try:
        await peer.start(argv, cwd, None)
        capabilities, version = await initialize(peer)
        await service.workers.run(executable.verify, service.config)
        yield peer, session_capabilities(capabilities), version
    finally:
        await peer.close()


async def list_sessions(service, cwd):
    async with query_peer(service, cwd) as (peer, caps, _):
        if "list" not in caps:
            raise optional("session/list")
        return await session_entries(peer, cwd)


async def replay_conversation(service, task, journal):
    """Use ACP solely to read native history. No native prompt or setting is sent."""
    sid, cwd = task["session_id"], task["workdir"]
    def update(params):
        if journal.history_mode and params.get("sessionId") == sid:
            journal.history(params["update"])
    def loaded(reply):
        journal.history_mode = False
        if reply.get("sessionId", sid) != sid:
            raise BridgeError("invalid_response", "Loaded conversation ID differs from the requested ID")
    async with query_peer(service, cwd, update) as (peer, caps, version):
        if "load" not in caps:
            raise optional("session/load")
        journal.history_mode = True
        try:
            await peer.request("session/load", {"sessionId": sid, "cwd": cwd, "mcpServers": []}, on_result=loaded)
            if "close" in caps:
                await peer.request("session/close", {"sessionId": sid})
            return version
        finally:
            journal.history_mode = False


async def session_entries(peer, cwd):
    params, sessions, seen, size = {"cwd": str(cwd)}, [], set(), 0
    while True:
        page = await peer.request("session/list", params)
        for entry in page["sessions"]:
            if same_object(entry["cwd"], cwd):
                item = {"session_id": entry["sessionId"], **{k: entry[k] for k in ("cwd", "title") if k in entry}}
                if "updatedAt" in entry:
                    item["updated_at"] = entry["updatedAt"]
                size += len(json_text(item).encode())
                if size > 8 << 20:
                    raise BridgeError("result_too_large", "Native session list exceeds 8 MiB")
                sessions.append(item)
        cursor = page.get("nextCursor")
        if not cursor:
            return {"sessions": sessions}
        if not isinstance(cursor, str) or cursor in seen:
            raise BridgeError("invalid_response", "Invalid or repeated native session cursor")
        seen.add(cursor)
        params["cursor"] = cursor


class Session:
    def __init__(self, task, service):
        self.task, self.service, self.store = task, service, service.store
        self.journal = Journal(task, self.store, service.wake, service.workspaces.observe_claims, files=service.files)
        self.peer = Peer(self.message, self.exited, self.warning, self.log_warning)
        self.pending = {}
        self.outstanding = 0
        self.usage = {}
        self.closing = False
        self.close_reason = None
        self.native_close = "not_requested"
        self.applying = None
        self.confirmed_mode = None
        self.interrupt_timer = None
        self.early = []

    def owns_process(self, pid):
        process = self.peer.process
        return process is not None and process.pid == pid and process.returncode is None

    def require(self, method):
        if method not in session_capabilities(self.task["capabilities"]):
            raise optional("session/" + method)

    async def open(self, method, args=None, *, executable=None):
        t, journal = self.task, self.journal
        if executable is None:
            executable = await self.service.workers.run(self.service.native.check_engine, "acp")
        argv = agy_argv(executable.path) + ["acp"]
        for path in t["add_dirs"]:
            argv += ["--add-dir", path]
        if t["agent"]:
            if t["agent"].startswith("-") or "\x00" in t["agent"]:
                raise BridgeError("invalid_arguments", "Invalid agent name")
            argv += ["--agent", t["agent"]]
        if t["sandbox"]:
            argv.append("--sandbox")
        if self.service.config.disable_telemetry:
            argv.append("--disable-telemetry")
        log = self.store.directory / "logs" / (t["task_id"] + ".stderr.log")
        try:
            await self.peer.start(argv, t["workdir"], log)
        finally:
            # A failed startup can itself leave an owned process needing cleanup.
            if self.peer.process:
                process = self.peer.process
                t["process"] = {"pid": process.pid, "alive": True, "started_at": time.time(),
                                "exit_code": None, "start_identity": start_identity(process.pid),
                                "cleanup_method": self.peer.cleanup_method}
                if self.peer.cleanup_method in ("windows_job", "taskkill"):
                    t["_cleanup_started_ns"] = time.monotonic_ns()
                if self.peer.cleanup_method == "windows_job":
                    t["_process_job"] = self.peer.job_name
                journal.emit("process_started", {"pid": process.pid, "start_identity": t["process"]["start_identity"]}, "system")
                if process.returncode is not None:
                    self.record_exit(process.returncode)
                journal.save()
        t["capabilities"], self.agent_version = await initialize(self.peer)
        await self.service.workers.run(executable.verify, self.service.config)
        t["_agy_identity"] = list(executable)
        check_capabilities(t["capabilities"], args or {})
        params = {"cwd": t["workdir"], "mcpServers": []}
        if method != "new":
            self.require(method)
            if journal.importing and "list" in session_capabilities(t["capabilities"]):
                listing = await session_entries(self.peer, t["workdir"])
                if not any(item["session_id"] == t["session_id"] for item in listing["sessions"]):
                    raise BridgeError("not_found", "No native conversation with this ID belongs to the selected project")
            params["sessionId"] = t["session_id"]
        journal.history_mode = method == "load"
        await self.peer.request("session/" + method, params, on_result=lambda value: self.session_ready(value, params.get("sessionId")))

    @transactional
    def session_ready(self, result, expected_id):
        # Run at the response frame boundary. A buffered update immediately
        # after session/load belongs to the live session, after all replay.
        t, journal = self.task, self.journal
        journal.history_mode = False
        sid = result.get("sessionId", expected_id)
        if not isinstance(sid, str) or not sid or (expected_id and sid != expected_id):
            raise BridgeError("native_rejected", "Antigravity returned an invalid session ID")
        t["session_id"] = sid
        modes, models = object_field(result, "modes"), object_field(result, "models")
        t["available_modes"] = choices(modes, "availableModes", "id")
        t["available_models"] = choices(models, "availableModels", "modelId")
        mode, model = modes.get("currentModeId"), models.get("currentModelId")
        t["mode"] = mode if isinstance(mode, str) else None
        t["model"] = model if isinstance(model, str) else None
        t["effort"] = None
        options(t, result.get("configOptions"))
        t["tier"] = object_field(object_field(result, "_meta"), "antigravity").get("tier")
        t["session_open"] = True
        journal.emit("session_ready", {"session_id": sid}, "system")
        for msg in self.early:
            self.message(msg)
        self.early.clear()
        journal.save()

    def log_warning(self, message):
        self.journal.emit("warning", {"code": "stderr_log_unavailable", "message": message}, "system")

    def warning(self, message):
        if self.journal.turn:
            self.journal.turn.update(evidence_lost=True, evidence_complete=False)
        self.journal.emit("warning", {"code": "protocol_error", "message": message}, "system")
        self.journal.save()

    @transactional
    def message(self, msg):
        t, j = self.task, self.journal
        method, params = msg["method"], msg.get("params", {})
        if "id" not in msg:
            if self.closing or t["process"].get("cleanup_pending"):
                return
            if method == "session/update":
                if not t["session_id"] and len(self.early) < 64:
                    self.early.append(msg)
                elif params.get("sessionId") == t["session_id"]:
                    update = params["update"]
                    j.update(update)
                    if not j.history_mode and update.get("sessionUpdate") in ("config_option_update", "current_mode_update"):
                        guarded = t.get("mode_confirmation_required")
                        if self.applying:
                            self.applying.observe()
                        elif self.confirmed_mode is not None and t["mode"] != self.confirmed_mode:
                            t["mode_confirmation_required"] = True
                        if not guarded and t.get("mode_confirmation_required"):
                            # Commit the guard with this notification's observed mode.
                            self.store.save_task(t)
            else:
                j.flush()
                j.unknown({"method": method, "params": params})
            return
        key = msg["id"]
        error = None
        if method not in ("session/request_permission", "elicitation/create"):
            error = (-32601, "Client method not supported")
        elif method == "elicitation/create" and params.get("mode", "form") != "form":
            error = (-32602, "Only form elicitation is supported")
        elif not t["session_id"] or params.get("sessionId") != t["session_id"]:
            error = (-32602, "Unknown session")
        elif self.closing or t["process"].get("cleanup_pending") or t["status"] == "interrupting":
            self.peer.write({"id": key, "result": self.cancel_answer(method == "session/request_permission")})
            return
        else:
            try:
                req = authority.request_record(t, method, params)
                if any(native == key for _, native in self.pending.values()):
                    raise ValueError("Duplicate request ID")
                j.flush()
                j.work()
                rid = req["request_id"]
                self.pending[rid] = (req, key)
                with self.store.atomic():
                    self.store.save_request(req)
                    t["pending_requests"].append(authority.summary(req))
                    life.waiting(t)
                    j.emit("request_opened", {"request_id": rid, "kind": req["kind"]})
                    j.save()
            except (KeyError, TypeError, ValueError, AttributeError):
                error = (-32602, "Invalid request parameters or unsupported elicitation mode")
        if error:
            self.peer.write({"id": key, "error": {"code": error[0], "message": error[1]}})

    @staticmethod
    def cancel_answer(permission):
        return {"outcome": {"outcome": "cancelled"}} if permission else {"action": "cancel"}

    def resolve(self, rid, status, decision=None):
        req, _ = self.pending.pop(rid)
        req.update(status=status, decision=decision)
        t, j = self.task, self.journal
        j.touch()
        t["pending_requests"] = [r for r in t["pending_requests"] if r["request_id"] != rid]
        with self.store.atomic():
            self.store.save_request(req)
            life.waiting(t)
            j.emit("request_resolved", {"request_id": rid, "status": status, "decision": decision})
            j.save()

    def respond(self, rid, response, who):
        if rid not in self.pending:
            raise BridgeError("stale_request", "The request has already been resolved")
        req, key = self.pending[rid]
        value = authority.answer(req, response, who, self.service.config.approval_relay, config=self.service.config)
        self.peer.write({"id": key, "result": value})
        decision = {"by": who, "time": time.time(), **value}
        if req["kind"] == "permission":
            decision["option_id"] = value["outcome"]["optionId"]
            rejected = [o["optionId"] for o in req["options"] if o["kind"].startswith("reject")]
            if decision["option_id"] in rejected and self.journal.turn:
                self.journal.turn["denied_actions"].append({"tool": req["tool_name"], "title": req["title"]})
        self.resolve(rid, "answered", decision)
        return {"answered": True, "request_id": rid, "decision": decision}

    async def settings(self, args, restore=False):
        self.applying = SettingsChange(self, args.get("request_id"))
        try:
            return await self.applying.apply(args, restore=restore)
        finally:
            # Keep the agreed mode beyond this request. A later notification
            # is evidence of a change, never the caller's confirmation.
            if self.applying.acknowledged or (restore and args.get("mode") == self.task["mode"]):
                self.confirmed_mode = self.applying.expected.get("mode")
            self.applying = None

    def prompt(self, args, content, receipt=None):
        t, j = self.task, self.journal
        steer = bool(args.get("steer"))
        if self.closing or not t["session_open"] or self.peer.process.returncode is not None:
            raise BridgeError("state_conflict", "The native session is no longer open")
        if not steer and (self.outstanding or t["turn_status"] == "running"):
            raise BridgeError("state_conflict", "The previous turn has not settled")
        try:
            check_dispatch(t, args, receipt)
        except BridgeError:
            j.save()
            raise
        j.flush()
        j.touch()
        if not steer:
            j.settle("follow_up")
            j.turn = life.start_turn(t, args["prompt"], content)
            j.new_message = True
            self.usage = {}
        else:
            j.turn["steers"].append({"prompt_preview": preview(args["prompt"], 500), "time": time.time()})
        j.emit("steer" if steer else "turn_started", {"prompt_preview": preview(args["prompt"], 500)})
        j.save()
        turn_id = t["turn_id"]
        self.outstanding += 1
        try:
            self.peer.begin("session/prompt", {"sessionId": t["session_id"], "prompt": content},
                            lambda value, error: self.prompt_done(value, error, turn_id, steer=steer))
        except BridgeError as exc:
            self.prompt_done({}, exc, turn_id, steer=steer, sent=False)
            raise

    def prompt_done(self, value, error, turn_id, *, steer=False, sent=True):
        with self.store.atomic():
            self._prompt_done(value, error, turn_id, steer, sent)
        # Buffered updates and the terminal reply may arrive in one read.
        # Run the scheduled file pass after commit, before pollers see completion.
        if not self.outstanding:
            self.journal.flush_artifacts()

    def _prompt_done(self, value, error, turn_id, steer, sent):
        t, j = self.task, self.journal
        if not self.outstanding or t["turn_id"] != turn_id:
            return
        self.outstanding -= 1
        active = not self.closing and t["status"] not in life.LOST and j.turn and j.turn["ended_at"] is None
        disconnected = value is None and error and error.code == "transport_unavailable" and error.uncertain
        value = value if isinstance(value, dict) else {}
        # A malformed reply is not an authoritative rejection of the turn.
        failure = error if error and not error.extra.get("invalid_result") else None
        reason = "error" if failure else life.native_reason(value.get("stopReason"))
        usage = life.usage_values(value.get("usage"))
        if sent and not disconnected:
            j.flush()
            data = {"stop_reason": reason, "steer": steer, "ends_turn": bool(active and not self.outstanding)}
            if "usage" in value:
                data["usage"] = usage
            if error:
                data["error"] = error.to_dict()
            j.emit("prompt_result", data, "turn")
        if not active:
            return
        life.add_usage(self.usage, usage)
        if self.outstanding:
            return
        j.flush()
        if self.interrupt_timer:
            self.interrupt_timer.cancel()
            self.interrupt_timer = None
        life.finish_turn(t, j.turn, reason, self.usage, failure)
        if t["stop_reason"] == "cancelled":
            t["background"]["open_tool_calls"].clear()
        j.touch()
        j.emit("turn_completed", {"stop_reason": t["stop_reason"], "status": t["status"], "usage": self.usage, "context": t["context"]}, "turn")
        if t["error"]:
            j.emit("error", t["error"], "turn")
        if t["background"]["open_tool_calls"] or self.pending:
            j.start_background()
        life.waiting(t)
        j.save()

    def cancel_pending(self, *, force=False):
        for rid, (req, key) in tuple(self.pending.items()):
            try:
                self.peer.write({"id": key, "result": self.cancel_answer(req["kind"] == "permission")})
            except BridgeError as exc:
                # Closure cancels the local request even if the native pipe has already gone away.
                if not force or exc.code != "transport_unavailable":
                    raise
            self.resolve(rid, "cancelled")

    def interrupt(self):
        life.interrupt(self.task)
        self.journal.flush()
        self.peer.write({"method": "session/cancel", "params": {"sessionId": self.task["session_id"]}})
        self.cancel_pending()
        self.journal.save()
        self.interrupt_timer = asyncio.get_running_loop().call_later(30, self.interrupt_warning)

    def interrupt_warning(self):
        if self.task["status"] == "interrupting":
            self.journal.emit("warning", {"code": "interrupt_pending", "message": "Still waiting for the cancelled turn"}, "system")

    def record_shutdown(self):
        """Native acknowledgement and local process ownership are independent."""
        if not self.peer.process:
            return None
        process = self.task["process"]
        # Publish confirmation together with settlement, never in an earlier save.
        confirmed = self.peer.cleanup_confirmed and not self.closing
        receipt = life.shutdown(self.peer.cleanup_method, self.native_close, confirmed=confirmed)
        process.update(shutdown=receipt, cleanup_pending=not confirmed)
        if confirmed:
            self.task.pop("_cleanup_started_ns", None)
            self.task.pop("_process_job", None)
        return receipt

    def record_exit(self, code):
        process = self.task["process"]
        if code is None:
            self.journal.emit("warning", {"code": "transport_unavailable",
                                         "message": "Antigravity stdout closed while the process is alive"}, "system")
        elif process["exit_code"] is None:
            self.journal.emit("process_exited", {"exit_code": code}, "system")
        process.update(alive=code is None, exit_code=code)
        self.task["session_open"] = False

    @transactional
    def exited(self, code):
        t, j = self.task, self.journal
        j.flush()
        active = bool(self.outstanding or t["claims"] or self.pending)
        self.record_exit(code)
        if self.closing:
            # close() still needs the result of its native request, and retains the claim.
            j.save()
            return
        if code is not None and self.close_reason is not None:
            # A previously failed local stop has now observed the root exit.
            self.finish_close()
            return
        if code is not None and not self.peer.cleanup_confirmed:
            life.lost(t, j.turn, uncertain=True)
            j.emit("warning", {"code": "transport_unavailable", "shutdown": self.record_shutdown()}, "system")
        elif t["status"] not in life.LOST:
            if active or code is None:
                life.lost(t, j.turn)
            else:
                life.closed(t)
        for rid in list(self.pending):
            self.resolve(rid, "expired")
        if self.peer.cleanup_confirmed:
            self.record_shutdown()
        j.save()
        if code is not None and self.peer.cleanup_confirmed:
            self.service.depart(self)

    @transactional
    def prepare_close(self, reason, stop_tree):
        t, j = self.task, self.journal
        self.close_reason = reason
        if not stop_tree and t["session_open"] and self.peer.process and self.peer.process.returncode is None:
            self.native_close = "pending" if "close" in session_capabilities(t["capabilities"]) else "unavailable"
        self.record_shutdown()
        j.flush()
        if self.interrupt_timer:
            self.interrupt_timer.cancel()
            self.interrupt_timer = None
        if self.outstanding and j.turn and j.turn["ended_at"] is None:
            life.interrupt(t)
        j.settle(reason)
        self.cancel_pending(force=True)
        j.save()

    @transactional
    def finish_close(self):
        t, j = self.task, self.journal
        reason = self.close_reason
        # Startup can fail before the peer installed its exit callback.
        if self.peer.process and self.peer.process.returncode is not None:
            self.record_exit(self.peer.process.returncode)
        receipt = self.record_shutdown()
        if j.turn and j.turn["status"] == "running" and j.turn["ended_at"] is None:
            if self.native_close != "acknowledged":
                j.turn["evidence_lost"] = True
            life.finish_turn(t, j.turn, reason, self.usage)
            j.emit("turn_completed", {"reason": reason, "status": t["status"], "stop_reason": reason, "usage": self.usage}, "turn")
        if receipt and not receipt["cleanup_confirmed"]:
            life.lost(t, j.turn, uncertain=True)
            j.emit("warning", {"code": "transport_unavailable", "reason": reason, "shutdown": receipt}, "system")
        else:
            life.closed(t, preserve_interrupted=t["status"] == "interrupted" and reason == t["stop_reason"] == "broker_stopped")
            if receipt:
                j.emit("system", {"reason": reason, "shutdown": receipt}, "system")
        j.save()
        if not receipt or receipt["cleanup_confirmed"]:
            self.service.depart(self)
        return receipt

    async def close(self, reason, *, force=False):
        t = self.task
        if self.close_reason is not None and not t["process"].get("cleanup_pending"):
            return t["process"].get("shutdown")
        stop_tree = force and t["status"] in life.LOST
        self.closing = True
        start = time.monotonic()
        try:
            if self.close_reason is None:
                self.prepare_close(reason, stop_tree)
                if self.native_close == "pending":
                    try:
                        await self.peer.request("session/close", {"sessionId": t["session_id"]}, CLOSE_TIMEOUT)
                    except BridgeError as exc:
                        self.native_close = exc.code
                    except asyncio.CancelledError:
                        self.native_close = "unacknowledged"
                        raise
                    else:
                        self.native_close = "acknowledged"
                    self.record_shutdown()
                    self.journal.save()
        finally:
            failure = None
            try:
                await self.peer.close(max(0.1, 15 - (time.monotonic()-start)), force=stop_tree)
            except (BridgeError, OSError) as exc:
                failure = exc
            finally:
                self.closing = False
                receipt = self.finish_close()
            if receipt and not receipt["cleanup_confirmed"]:
                error = failure if isinstance(failure, BridgeError) else BridgeError(
                    "transport_unavailable", "Could not verify that the owned process tree stopped")
                error.uncertain = True
                error.ids["task_id"] = t["task_id"]
                error.extra["shutdown"] = receipt
                error.next_steps.append("Retry agy_close with a new operation ID to verify local cleanup.")
                raise error
            if failure:
                raise failure
        return receipt
