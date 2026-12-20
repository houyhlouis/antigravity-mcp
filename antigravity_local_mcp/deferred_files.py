"""Retry private file maintenance after its journal transaction is durable."""
import os
import re
import time

from . import retention
from .errors import BridgeError
from .security import private_file


def schema_file(store, task_id, turn_id=None):
    if not re.fullmatch(r"[0-9a-f-]{36}", task_id) or (turn_id and not re.fullmatch(r"turn-[0-9]+", turn_id)):
        raise BridgeError("state_invalid", "Invalid stored task or turn identity for a private schema")
    name = task_id + ("." + turn_id if turn_id else "") + ".json"
    return store.directory / "schemas" / name


def append_tail(store, tid, turn_id, text):
    path = store.directory / "logs" / (tid + ".stderr.log")
    entry = (f"[{turn_id}]\n" + text).encode("utf-8")
    try:
        with os.fdopen(private_file(path, os.O_RDONLY), "rb") as source:
            old = source.read((512 << 10)+1)
    except FileNotFoundError:
        old = b""
    if old.endswith(entry):
        return
    if len(old)+len(entry) > 512 << 10:
        path.replace(path.with_suffix(".log.1"))
        old = b""
    temporary = path.with_name(f".{tid}.{turn_id}.stderr.pending")
    fd = private_file(temporary, os.O_CREAT|os.O_TRUNC|os.O_WRONLY)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(old)
            output.write(entry)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class DeferredFiles:
    def __init__(self, store, wake):
        self.store, self.wake = store, wake

    def queue(self, task, kind, value):
        self.store.db.execute("INSERT OR IGNORE INTO pending_io(task,turn,kind,value) VALUES(?,?,?,?)",
                              (task["task_id"], task.get("turn_id") or "", kind, value))

    def schema(self, task):
        token = task.get("_schema_turn", "")
        if token is not None:
            self.queue(task, "schema", token)
            task["_schema_turn"] = None

    def artifact(self, row):
        digest = row["kind"].removeprefix("artifact:")
        if (not isinstance(row["value"], str) or
                self.store.artifact_info(row["value"].encode("utf-8"))["sha256"] != digest):
            raise BridgeError("state_invalid", "Queued artifact does not match its SHA-256")
        # Never recreate an owner or publish a blob for a forgotten task.
        if self.store.db.execute("SELECT 1 FROM artifacts WHERE task=? AND digest=?",
                                 (row["task"], digest)).fetchone():
            self.store.artifact(row["task"], row["value"])
        elif self.store.db.execute("SELECT 1 FROM tasks WHERE id=?", (row["task"],)).fetchone():
            raise BridgeError("state_invalid", "Missing owner for queued artifact")

    def complete_artifact(self, row):
        with self.store.atomic():
            self.store.db.execute("DELETE FROM pending_io WHERE rowid=?", (row["rowid"],))
            if re.fullmatch(r"turn-[0-9]+", row["turn"] or "") and not self.store.db.execute(
                    "SELECT 1 FROM pending_io WHERE task=? AND turn=? AND kind GLOB 'artifact:*'",
                    (row["task"], row["turn"])).fetchone():
                turns = self.store.rows("SELECT data FROM turns WHERE task=? AND number=?",
                                        row["task"], int(row["turn"][5:]))
                if turns and turns[0].get("evidence_pending"):
                    self.store.save_turn(row["task"], turns[0])
                    self.wake()

    def failed(self, row, operation):
        with self.store.atomic():
            if not row["warned"]:
                tasks = self.store.rows("SELECT data FROM tasks WHERE id=?", row["task"])
                if tasks:
                    code = {"schema": "schema_cleanup_pending", "stderr": "stderr_log_pending",
                            "artifact": "artifact_write_pending", "unknown": "file_maintenance_invalid"}[operation]
                    data = {"code": code, "message": "Private file maintenance failed. The broker will retry.",
                            "operation": operation}
                    if operation == "artifact":
                        data["artifact_id"] = row["kind"].removeprefix("artifact:")
                    self.store.event({**tasks[0], "turn_id": row["turn"] or None}, "warning", "system", data)
                    if operation in ("schema", "stderr") and re.fullmatch(r"turn-[0-9]+", row["turn"] or ""):
                        turns = self.store.rows("SELECT data FROM turns WHERE task=? AND number=?",
                                                row["task"], int(row["turn"][5:]))
                        if turns:
                            turns[0].setdefault("warnings", []).append(data)
                            self.store.save_turn(row["task"], turns[0])
                    self.wake()
            # Permit an immediate first retry after a transient artifact error.
            retry_after = 0 if operation == "artifact" and not row["warned"] else time.time()+1
            self.store.db.execute("UPDATE pending_io SET retry_after=?,warned=1 WHERE rowid=?",
                                  (retry_after, row["rowid"]))

    def retry(self, *, task_id=None):
        # Snapshot just the keys. A batch can contain many multi-megabyte
        # result artifacts, but only one private payload is needed at a time.
        due = time.time()
        rows = self.store.db.execute("""SELECT rowid,task,turn,kind FROM pending_io WHERE retry_after<=?
            AND (? IS NULL OR task=?) ORDER BY rowid LIMIT 32""", (due, task_id, task_id)).fetchall()
        for key in rows:
            row = self.store.db.execute("""SELECT rowid,* FROM pending_io
                WHERE rowid=? AND task IS ? AND turn IS ? AND kind IS ? AND retry_after<=?""", (*key, due)).fetchone()
            if row is None:
                continue
            operation = row["kind"]
            if operation in retention.DELETE_KINDS:
                retention.retry(self.store, row)
                continue
            if isinstance(operation, str) and re.fullmatch(r"artifact:[0-9a-f]{64}", operation):
                operation = "artifact"
            elif operation not in ("schema", "stderr") or not isinstance(row["value"], str):
                self.failed(row, "unknown")
                continue
            try:
                if operation == "schema":
                    schema_file(self.store, row["task"], row["value"]).unlink(missing_ok=True)
                elif operation == "stderr":
                    append_tail(self.store, row["task"], row["turn"], row["value"])
                elif operation == "artifact":
                    self.artifact(row)
            except (OSError, BridgeError, ValueError, RuntimeError):
                self.failed(row, operation)
            else:
                if operation == "artifact":
                    self.complete_artifact(row)
                else:
                    self.store.db.execute("DELETE FROM pending_io WHERE rowid=?", (row["rowid"],))
