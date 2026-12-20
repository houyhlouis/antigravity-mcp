"""One supervised print-mode process per turn, with journal writes on the broker loop."""
import asyncio
import os
import threading
import time

from . import headless, lifecycle as life
from .agy_cli import agy_argv
from .errors import BridgeError
from .deferred_files import schema_file
from .events import Journal
from .security import json_text, preview, private_file
from .tools import SETTINGS


async def finish_before_cancellation(coro):
    """Keep the caller's reservation through worker completion, even on repeated cancellation."""
    task = asyncio.create_task(coro)
    cancelled = None
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled and not task.cancelled():
        raise cancelled from task.exception()
    return task.result()


class PrintSession:
    def __init__(self, task, service):
        self.task, self.service, self.store = task, service, service.store
        self.journal = Journal(task, self.store, service.wake, service.workspaces.observe_claims, files=service.files)
        self.outstanding = 0
        self.closing = False
        self.reason = None
        self.identity_error = None
        self.identity_verified = False
        self.run = self.consumer = self.waiter = None
        self.loop = asyncio.get_running_loop()
        self.queue = asyncio.Queue(maxsize=16)
        self.ready = asyncio.Event()

    def owns_process(self, pid):
        return self.run is not None and self.run.owns_process(pid)

    def enqueue(self, kind, data):
        # stdout is drained on a native thread. Bound its backlog even if a task
        # produces thousands of steps before SQLite can journal them.
        put = self.queue.put((kind, data))
        try:
            delivery = asyncio.run_coroutine_threadsafe(put, self.loop)
        except RuntimeError:
            put.close()
            raise
        while True:
            try:
                delivery.result(timeout=0.1)
                return
            except TimeoutError:
                if self.run.output_stopped or (self.consumer is not None and self.consumer.done()):
                    delivery.cancel()
                    raise OSError("Headless output delivery stopped at the pipe deadline")

    def wait(self):
        try:
            item = ("exit", self.run.wait())
        except Exception as exc:
            item = ("lost", exc)
        # wait() has joined every native pump, so this is queued after every
        # data item. The waiter thread can exit immediately after posting it.
        asyncio.run_coroutine_threadsafe(self.queue.put(item), self.loop)

    async def wait_in_pool(self):
        # If the dedicated waiter could not start, the launch worker is
        # available again. Observe this same process, never start it twice.
        try:
            await self.service.workers.run(self.wait)
        except Exception as exc:
            await self.queue.put(("lost", exc))

    async def launch(self, args, text, executable):
        t, j = self.task, self.journal
        if t["turn_id"] and not t["session_id"]:
            raise BridgeError("state_conflict", "The previous run did not supply a conversation ID")
        settings = {**t.get("_headless_settings", {}), **{k: args[k] for k in SETTINGS if k in args}}
        token = life.next_turn_id(t) if "output_schema" in args else None
        schema = schema_file(self.store, t["task_id"], token)
        argv = headless.build_argv(agy_argv(executable.path), **settings,
            agent=t["agent"], sandbox=t["sandbox"], add_dirs=t["add_dirs"], conversation_id=t["session_id"],
            schema_path=schema if "output_schema" in args else None, timeout_seconds=args.get("timeout_seconds"))
        self.run = headless.HeadlessRun(argv, cwd=t["workdir"], env=None, prompt_text=text,
                                       on_event=lambda event:self.enqueue("event", event), prompt_limit=2 << 20,
                                       capture_tool_outputs=True, defer_prompt=True)
        t["_headless_settings"] = settings
        t["_schema_turn"] = token
        t.update(settings)
        # The previous print process cannot identify this launch. Keep the
        # reservation durable until the worker publishes the new PID.
        with self.store.atomic():
            j.turn = life.start_turn(t, args["prompt"], text)
            t["status"] = "starting"
            t["process"] = {"pid": None, "started_at": None, "alive": False, "exit_code": None}
            for field in ("previous_pid", "previous_start_identity", "_process_job", "_cleanup_started_ns"):
                t.pop(field, None)
            self.outstanding = 1
            j.emit("turn_started", {"prompt_preview": j.turn["prompt_preview"]})
            j.save()
        try:
            if "output_schema" in args:
                with os.fdopen(private_file(schema, os.O_CREAT | os.O_TRUNC | os.O_WRONLY), "wb") as out:
                    out.write(json_text(args["output_schema"]).encode())
            def start():
                # Keep stdin gated if the selected executable changed during launch.
                executable.verify(self.service.config)
                pid = self.run.start()
                executable.verify(self.service.config)
                return pid
            pid = await finish_before_cancellation(self.service.workers.run(start))
            with self.store.atomic():
                t["status"] = "running"
                self.record_launch(pid)
                j.save()
        except asyncio.CancelledError:
            await finish_before_cancellation(self.discard_launch())
            raise
        except Exception as exc:
            error = exc if isinstance(exc, BridgeError) else BridgeError("transport_unavailable", "Could not start the headless turn")
            await finish_before_cancellation(self.discard_launch(error))
            if t["process"].get("cleanup_pending"):
                raise self.cleanup_error() from exc
            if error is not exc:
                raise error from exc
            raise
        self.consumer = asyncio.create_task(self.consume())
        try:
            self.waiter = threading.Thread(target=self.wait, name=f"agy-wait-{pid}", daemon=True)
            self.waiter.start()
        except RuntimeError:
            self.waiter = asyncio.create_task(self.wait_in_pool())
        self.run.release_prompt()

    async def discard_launch(self, error=None):
        """The prompt gate is still closed. Reap the root and settle this turn exactly once."""
        t, j = self.task, self.journal
        if self.run.pid is not None and self.run.exit_code is None:
            try:
                await self.service.process_control.run(self.run.terminate)
                await self.service.process_control.run(self.run.wait, 5)
            except (BridgeError, OSError, RuntimeError):
                pass  # Unconfirmed cleanup retains the session and claim.
        self.restore_projection()
        with self.store.atomic():
            if self.run.pid is not None and t["process"]["pid"] != self.run.pid:
                self.record_launch(self.run.pid)
            if j.turn["ended_at"] is None:
                reason = "error" if error else "cancelled"
                j.turn["evidence_lost"] = True
                life.finish_turn(t, j.turn, reason, {}, error)
                j.emit("turn_completed", {"status": t["status"], "stop_reason": reason, "usage": {}}, "turn")
            if self.run.exit_code is not None and t["process"]["exit_code"] is None:
                self.exited(self.run.exit_code)
            else:
                if self.run.pid is not None and not self.run.cleanup_confirmed:
                    self.cleanup_pending()
                else:
                    self.service.files.schema(t)
                j.save()
        self.outstanding = 0
        self.ready.set()
        if not t["process"].get("cleanup_pending"):
            self.service.depart(self)

    def record_launch(self, pid):
        t = self.task
        t["process"] = {"pid": pid, "started_at": time.time(), "alive": True, "exit_code": None,
                        "start_identity": self.run.start_identity, "cleanup_method": self.run.cleanup_method}
        if self.run.job_name:
            t["_process_job"] = self.run.job_name
        if os.name == "nt":
            t["_cleanup_started_ns"] = time.monotonic_ns()
        self.journal.emit("process_started", {"pid": pid, "start_identity": self.run.start_identity}, "system")

    def cleanup_pending(self):
        t = self.task
        if not t["process"].get("cleanup_pending"):
            receipt = life.shutdown(self.run.cleanup_method)
            t["process"].update(cleanup_pending=True, shutdown=receipt)
            life.lost(t, self.journal.turn, uncertain=True)
            self.journal.emit("warning", self.cleanup_error().to_dict(), "system")

    def cleanup_error(self):
        failure = self.run.cleanup_error
        message = failure.message if failure else "Could not verify that the owned headless process tree stopped"
        return BridgeError("transport_unavailable", message,
                           uncertain=True, shutdown=self.task["process"]["shutdown"],
                           next_steps=["Retry agy_close with a new operation ID to verify local cleanup."])

    async def consume(self):
        while True:
            kind, data = await self.queue.get()
            if kind in ("exit", "lost"):
                self.settle(data if kind == "exit" else None)
                return
            try:
                with self.store.atomic():
                    stop = self.event(data)
                if stop is not None:
                    await self.service.process_control.run(stop)
            except Exception:
                # An unexpected event projection failure must not kill the
                # reader and strand the exit notification behind a full queue.
                self.restore_projection()
                with self.store.atomic():
                    self.malformed_event()

    def restore_projection(self):
        """Discard mutations from a rolled-back frame before the next save."""
        t, j = self.task, self.journal
        if j.timer:
            j.timer.cancel()
        j.timer, j.kind, j.buffer, j.buffer_redacted = None, None, "", False
        saved = self.store.task(t["task_id"])
        t.clear()
        t.update(saved)
        j.turn = self.store.turn(t["task_id"], t["turn_id"])

    def settle(self, report):
        t, j = self.task, self.journal
        code = self.run.exit_code
        if type(code) is not int:
            code = report = None
        if report is not None:
            try:
                with self.store.atomic():
                    self.finish(report)
                    if report.get("stderr_tail"):
                        self.service.files.queue(t, "stderr", report["stderr_tail"])
                    self.exited(code)
            except Exception:
                # The native root has already exited. A conversion failure
                # cannot invalidate that observation or repeat the native work.
                report = None
        if report is None:
            self.restore_projection()
            with self.store.atomic():
                if code is None:
                    life.lost(t, j.turn)
                    j.emit("error", {"code": "transport_unavailable", "message": "Lost the headless process"}, "system")
                    j.save()
                else:
                    life.finish_turn(t, j.turn, None, {}, unknown=True)
                    j.emit("turn_completed", {"stop_reason": None, "status": t["status"], "usage": {}}, "turn")
                    j.emit("error", t["error"], "turn")
                    self.exited(code)
        self.outstanding = 0
        self.ready.set()
        if code is not None:
            if self.run.cleanup_confirmed:
                self.service.depart(self)
            self.service.files.retry(task_id=t["task_id"])

    def exited(self, code):
        t, j = self.task, self.journal
        self.service.files.schema(t)
        t["process"].update(alive=False, exit_code=code)
        t["session_open"] = False
        t["background"] = life.background()
        j.emit("process_exited", {"exit_code": code}, "system")
        if self.run.cleanup_confirmed:
            t.pop("_process_job", None)
            t.pop("_cleanup_started_ns", None)
        else:
            self.cleanup_pending()
        j.save()

    def malformed_event(self):
        self.journal.turn["evidence_lost"] = True
        self.journal.emit("warning", {"message": "Dropped malformed headless event"})
        self.journal.save()

    def bind_conversation(self, cid):
        t = self.task
        if self.identity_verified and cid == t["session_id"]:
            return True
        if (not isinstance(cid, str) or not cid or (t["session_id"] and t["session_id"] != cid)
                or self.store.db.execute("SELECT id FROM tasks WHERE session=? AND id!=?", (cid, t["task_id"])).fetchone()):
            self.identity_error = BridgeError("invalid_response", "Antigravity reported an invalid or conflicting conversation ID")
            return False
        t["session_id"] = cid
        life.bind_session(self.journal.turn, cid)
        self.identity_verified = True
        return True

    def event(self, event):
        """Journal the event and return any stop call to run after the transaction."""
        t, j, kind = self.task, self.journal, event["kind"]
        if self.identity_error:
            return
        if kind == "init" or "conversation_id" in event:
            if not self.bind_conversation(event.get("conversation_id")):
                self.malformed_event()
                return self.run.interrupt
        if kind == "step_identity":
            return
        j.touch()
        if kind == "message_delta":
            j.chunk("message", event["text"])
            return
        j.flush()
        if kind == "init":
            cid = event["conversation_id"]
            t["session_open"] = True
            # Only explicit settings become overrides on subsequent runs.
            t["model"] = event.get("model") or t["model"]
            j.emit("session_ready", {"session_id": cid, "model": t["model"]}, "system")
            self.ready.set()
        elif kind in ("tool_started", "tool_finished"):
            info = event.get("tool_info") or {}
            name = event.get("tool_name")
            args = info.get("parameters") or {}
            call = {"toolCallId": f"step-{event.get('step_index')}", "name": name, "title": name, "args": args,
                    "kind": "execute" if name == "run_command" else "edit" if name in ("write_to_file", "replace_file_content", "multi_replace_file_content") else "other",
                    "status": "in_progress" if kind == "tool_started" else "failed" if info.get("error") else "completed"}
            output = event.get("_exact_tool_output", info.get("output"))
            if isinstance(output, dict) and {"output", "exit_code", "error"} & output.keys():
                call["rawOutput"] = dict(output)
            else:
                call["rawOutput"] = {"output": output or "", "exit_code": info.get("exit_code")}
            if info.get("error"):
                call["rawOutput"] = {**call["rawOutput"], "error": info["error"]}
            j.tool(call)
            if kind == "tool_finished" and call["kind"] == "edit" and not info.get("error"):
                path = args.get("TargetFile") or args.get("Path")
                if path:
                    evidence = {"path": path, "tool_call_id": call["toolCallId"]}
                    j.turn["files"].append(evidence)
                    if path not in t["files"]:
                        t["files"].append(path)
                    j.emit("file_change", evidence)
        elif kind == "subagents":
            for child in event["subagents"]:
                if not isinstance(child, dict):
                    continue
                record = {k: child[k] for k in ("conversation_id", "role", "type_name", "workspace_uris") if k in child}
                record.update(turn_id=t["turn_id"], launched_at=time.time(), tool_call_id=f"step-{event.get('step_index')}")
                if not any(x.get("conversation_id") == record.get("conversation_id") for x in t["subagents"]):
                    t["subagents"].append(record)
                    j.emit("native_update", {"subagent": record})
        elif kind == "warning":
            j.turn["evidence_lost"] = True
            j.emit("warning", {"message": event["message"]})
        elif kind in ("unknown", "step"):
            j.unknown(event)
        j.save()

    def finish(self, report):
        t, j = self.task, self.journal
        j.flush()
        verdict = report["outcome"]
        native = report["result"]
        turn = j.turn
        if native and "conversation_id" in native and not self.identity_error:
            self.bind_conversation(native["conversation_id"])
        if verdict["status"] == "completed" and not self.identity_verified and not self.identity_error:
            self.identity_error = BridgeError("invalid_response", "Antigravity did not confirm the conversation ID for this run")
        if not native or self.identity_error:
            turn["evidence_lost"] = True
        if (not native and not self.identity_error and not self.reason and not report["interrupted"] and not report["stderr_tail"]
                and report["exit_code"] not in (0, 1, 2, 3)):
            life.lost(t, turn)
            return
        if native and not self.identity_error:
            try:
                turn["result_artifact"] = j.artifact(json_text(native))
            except (ValueError, TypeError, RecursionError):
                # Non-finite numbers or invalid Unicode cannot be preserved as
                # a UTF-8 JSON artifact. They do not change an authoritative stop.
                turn["evidence_lost"] = True
                j.emit("warning", {"message": "The native result could not be encoded as UTF-8 JSON"}, "turn")
            for field in ("num_turns", "duration_seconds"):
                if field in verdict:
                    turn[field] = verdict[field]
        turn["structured_output"] = None if self.identity_error else verdict.get("structured_output")
        turn["denied_actions"] = verdict["denied_actions"]
        turn["finished_reason"] = verdict.get("finished_reason")
        if "forced" in verdict:
            turn["forced"] = verdict["forced"]
            turn["native_interrupt_acknowledged"] = verdict.get("native_interrupt_acknowledged", False)
        if "interrupt_detail" in verdict:
            turn["interrupt_detail"] = verdict["interrupt_detail"]
        turn["next_steps"] = verdict.get("next_steps", [])
        if verdict.get("redacted"):
            turn["redacted"] = True
        if self.identity_error:
            turn["final_message"] = t["summary"] = ""
        elif isinstance(verdict["response"], str):
            turn["final_message"] = verdict["response"]
            t["summary"] = preview(turn["final_message"], 16384)
        status = verdict["status"]
        error = None
        if status == "failed":
            error = BridgeError(verdict["error_code"], verdict["message"], native_code=verdict.get("native_code"),
                                next_steps=turn["next_steps"])
        if self.identity_error:
            error = self.identity_error
            status = "failed"
        unknown = not self.reason and bool(verdict.get("unknown") or self.identity_error)
        reason = self.reason or {"completed": "end_turn", "interrupted": "cancelled",
                                 "failed": None if unknown else verdict.get("finished_reason", "error")}[status]
        previous = life.usage_values(t["usage"]["cumulative"])
        delta = {k: max(0, v-previous.get(k, 0)) for k, v in verdict["usage"].items()}
        life.finish_turn(t, turn, reason, delta, None if self.reason else error, unknown=unknown)
        if t["status"] == "completed" and verdict.get("warnings"):
            turn["warnings"] = verdict["warnings"]
            for warning in turn["warnings"]:
                j.emit("warning", warning, "turn")
        j.emit("turn_completed", {"stop_reason": reason, "status": t["status"], "usage": delta,
                                  **({"forced": turn["forced"]} if "forced" in turn else {})}, "turn")
        if t["error"]:
            j.emit("error", t["error"], "turn")

    async def interrupt(self):
        life.interrupt(self.task)
        self.journal.save()
        await self.service.process_control.run(self.run.interrupt)

    async def close(self, reason, *, force=False):
        self.closing = True
        try:
            return await self.stop(reason, force)
        except (TimeoutError, OSError) as exc:
            raise BridgeError("transport_unavailable", "Could not confirm headless shutdown", uncertain=True) from exc
        finally:
            self.closing = False

    async def stop(self, reason, force):
        t = self.task
        retry = t["process"].get("cleanup_pending")
        if self.consumer is None and not retry:
            if self.run and self.run.pid is not None and not self.run.cleanup_confirmed:
                await finish_before_cancellation(self.discard_launch())
                if t["process"].get("cleanup_pending"):
                    raise self.cleanup_error()
                return
            self.service.depart(self)
            return
        if self.consumer is not None and not self.consumer.done():
            if self.run.exit_code is None:
                self.reason = reason
                stop = self.run.terminate if force and t["status"] in life.LOST else self.run.interrupt
                await self.service.process_control.run(stop)
            _, pending = await asyncio.wait((self.consumer,), timeout=15)
            if pending and self.run.exit_code is None:
                await self.service.process_control.run(self.run.terminate)
        # Wait for the terminal transaction before releasing the session.
        if self.consumer is not None:
            await asyncio.wait_for(asyncio.shield(self.consumer), 5)
        if t["process"]["alive"]:
            # The waiter itself failed before observing exit. Keep control of
            # the live process until an explicit close can confirm termination.
            await self.service.process_control.run(self.run.terminate)
            try:
                await self.service.process_control.run(self.run.wait, 5)
            except (OSError, BridgeError):
                if self.run.exit_code is None:
                    raise
            if type(self.run.exit_code) is not int:
                raise BridgeError("transport_unavailable", "Could not confirm headless exit", uncertain=True)
            with self.store.atomic():
                self.exited(self.run.exit_code)
            self.service.files.retry(task_id=t["task_id"])
        if t["process"].get("cleanup_pending"):
            if retry and not self.run.cleanup_confirmed:
                try:
                    await self.service.process_control.run(self.run.retry_cleanup)
                except (OSError, BridgeError) as exc:
                    raise self.cleanup_error() from exc
            if not self.run.cleanup_confirmed:
                raise self.cleanup_error()
            with self.store.atomic():
                t["process"]["cleanup_pending"] = False
                t["process"]["shutdown"]["cleanup_confirmed"] = True
                t.pop("_process_job", None)
                t.pop("_cleanup_started_ns", None)
                life.closed(t)
                self.journal.save()
        self.service.depart(self)
        return t["process"].get("shutdown")
