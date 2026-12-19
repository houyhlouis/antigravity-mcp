"""JSON-RPC replies for a single inbound stdio frame."""
import asyncio
from functools import partial

from .security import json_text
from .tools import FRAME_LIMIT

_TOO_LARGE = {"code": -32603, "message": "Response exceeds the frame limit. Check operation state before retrying."}


def encode(**message):
    # json.loads can retain a lone escaped surrogate in a string request ID.
    return json_text({"jsonrpc": "2.0", **message}).encode("utf-8", "backslashreplace")


class Responses:
    """Reserve IDs until the entire frame is sent. Only running calls can be cancelled."""

    def __init__(self, active, send, *, batch):
        self.active = active
        self.send = send
        self.batch = batch
        self.ids = []
        self.waiting = 0
        self.parts = []
        self.results = []
        self.size = 2 if batch else 0  # Brackets, then one delimiter per response.

    def reserve(self, rid):
        if rid in self.active:
            self.error(rid, -32600, "Duplicate active request ID")
            return False
        self.active[rid] = None
        self.ids.append(rid)
        return True

    def error(self, rid, code, message):
        self.reply(id=rid, error={"code": code, "message": message})

    def reply(self, index=None, **message):
        if self.size > FRAME_LIMIT:
            return
        part = encode(**message)
        if index is None:
            index = len(self.parts)
            self.parts.append(part)
        else:
            self.parts[index] = part
        self.size += len(part) + 1
        if "result" in message:
            self.results.append((index, message["id"]))
        # A large result that just fits on its own must leave room for later
        # replies too. Each candidate is considered at most once.
        while self.size > FRAME_LIMIT and self.results:
            slot, rid = self.results.pop()
            compact = encode(id=rid, error=_TOO_LARGE)
            saving = len(self.parts[slot]) - len(compact)
            if saving > 0:
                self.size -= saving
                self.parts[slot] = compact

    def submit(self, rid, call, params):
        index = len(self.parts)
        self.parts.append(None)
        self.waiting += 1
        task = asyncio.create_task(call(rid, params, reply=partial(self.reply, index)))
        self.active[rid] = task
        # A task may be cancelled before its coroutine gets its first turn.
        task.add_done_callback(partial(self._done, rid, index))

    def _done(self, rid, index, task):
        if not task.cancelled() and task.exception() is not None:
            self.reply(index, id=rid, error={"code": -32603, "message": "Cannot encode the tool response"})
        self.waiting -= 1
        self.flush()

    def flush(self):
        if self.waiting:
            return
        for rid in self.ids:
            del self.active[rid]
        # Even the IDs and compact errors may exceed the transport limit.
        if self.size > FRAME_LIMIT:
            body = encode(id=None, error=_TOO_LARGE)
        else:
            body = b",".join(part for part in self.parts if part is not None)
        if body:
            self.send(b"[" + body + b"]" if self.batch else body)
