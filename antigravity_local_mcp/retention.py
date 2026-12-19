"""Forget task receipts and retire only files owned by the committed removal."""
import hashlib
import json
import os
import re
import sqlite3
import time

from .errors import BridgeError
from .security import json_text, private_dir, private_file


TASK_TOOLS = {"agy_start", "agy_sessions", "agy_close", "agy_resume", "agy_settings", "agy_send", "agy_interrupt"}
DELETE_KINDS = {"delete:artifacts", "delete:logs", "delete:schemas", "delete:worktrees"}


def tombstone(db, tid):
    result = {"task_id": tid, "forgotten": True}
    db.execute("UPDATE operations SET status='forgotten',result=? WHERE task=?", (json_text(result), tid))
    return result


def migrate(db):
    """Backfill ownership from the former task envelopes, never arbitrary nested IDs."""
    if "task" not in {r[1] for r in db.execute("PRAGMA table_info(operations)")}:
        db.execute("ALTER TABLE operations ADD COLUMN task TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS operations_task ON operations(task)")
    db.execute("""CREATE TABLE IF NOT EXISTS worktree_cleanup(
        project TEXT PRIMARY KEY, operation TEXT UNIQUE NOT NULL REFERENCES operations(id), intent TEXT NOT NULL)""")
    missing = set()
    for key, tool, status, raw in db.execute("SELECT id,tool,status,result FROM operations NOT INDEXED WHERE task IS NULL"):
        if tool not in TASK_TOOLS or not raw:
            continue
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise BridgeError("state_invalid", "Cannot read a stored operation") from exc
        if not isinstance(value, dict):
            continue
        # A rejected import can name the existing session's owner. It never
        # created or changed that task. A fresh miss is also not an owner.
        if tool == "agy_sessions" and status not in ("done", "uncertain"):
            continue
        ids = value if status == "done" else value.get("ids", {})
        tid = ids.get("task_id") if isinstance(ids, dict) else None
        if not isinstance(tid, str) or not tid:
            continue
        present = db.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone()
        # A v4 start assigned its ID in the same transaction as task creation,
        # before native preflight. It may have no successful receipt at all.
        created = tool == "agy_start" or (tool == "agy_sessions" and status == "uncertain")
        if not present and not created and status == "refused" and value.get("code") == "not_found":
            continue
        db.execute("UPDATE operations SET task=? WHERE id=?", (tid, key))
        if (created or status == "done") and not present:
            # Older forgets could already have removed the task but left the
            # earlier successful start, send and close receipts behind.
            missing.add(tid)
    for tid in missing:
        tombstone(db, tid)
    db.execute("""UPDATE operations SET task=NULL WHERE task IS NOT NULL AND status!='forgotten'
        AND NOT EXISTS(SELECT 1 FROM tasks WHERE tasks.id=operations.task)""")
    return missing


def _owned(db, digest):
    return db.execute("""SELECT 1 FROM artifacts WHERE digest=?
        UNION ALL SELECT 1 FROM project_artifacts WHERE digest=? LIMIT 1""", (digest, digest)).fetchone()


def _stamp(info):
    # Windows receipts use creation time. On newer CPython, lstat can
    # report creation in st_ctime_ns while fstat reports NT change time.
    if os.name == "nt" and hasattr(info, "st_birthtime_ns"):
        generation = info.st_birthtime_ns
    else:
        generation = info.st_ctime_ns
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, generation]


def _unverified():
    return BridgeError("state_conflict", "Cannot establish ownership of private files for cleanup",
                       retryable=True, next_steps=["Restore private file access and retry with a fresh operation key."])


def enqueue(store, owner, folder, name, *, digest=None):
    """Capture the generation before releasing ownership. Never store arbitrary paths."""
    path = store.directory / folder / name
    try:
        stamp = _stamp(path.lstat())
    except FileNotFoundError:
        return
    except OSError:
        try:
            with os.fdopen(private_file(path, os.O_RDONLY, share_delete=True), "rb") as stream:
                stamp = _stamp(os.fstat(stream.fileno()))
        except FileNotFoundError:
            return
        except (OSError, BridgeError) as exc:
            # An exact blob also has a durable content identity. For all
            # other files fail before committing the loss of ownership.
            if folder != "artifacts" or not digest:
                raise _unverified() from exc
            stamp = None
    value = json_text({"stamp": stamp, "digest": digest})
    store.db.execute("INSERT OR IGNORE INTO pending_io(task,turn,kind,value) VALUES(?,?,?,?)",
                     (owner, name, "delete:" + folder, value))


def artifacts(store, owner, digests):
    for digest in digests:
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise BridgeError("state_invalid", "Invalid stored artifact identity")
        if not _owned(store.db, digest):
            enqueue(store, owner, "artifacts", digest, digest=digest)
            enqueue(store, owner, "artifacts", f".artifact-{digest}.pending")


def _task_file(tid, folder, name):
    if not re.fullmatch("[a-f0-9-]{36}", tid):
        return False
    if folder == "logs":
        return (name in (tid + ".stderr.log", tid + ".stderr.log.1")
                or re.fullmatch(rf"\.{tid}\.(?:turn-[0-9]+)?\.stderr\.pending", name))
    return folder == "schemas" and re.fullmatch(rf"{tid}(?:\.turn-[0-9]+)?\.json", name)


def task_files(store, tid):
    """Include older schema names, rotations and unfinished stderr replacements."""
    for folder in ("logs", "schemas"):
        root = store.directory / folder
        try:
            with os.scandir(root) as files:
                names = [entry.name for entry in files if _task_file(tid, folder, entry.name)]
        except OSError:
            # Discard the partial enumeration. A future rescan after commit
            # cannot prove which generations belonged to the forgotten task.
            try:
                names = [name for name in os.listdir(root) if _task_file(tid, folder, name)]
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise _unverified() from exc
        for name in names:
            enqueue(store, tid, folder, name)


def _unlink(store, row):
    folder = row["kind"].removeprefix("delete:")
    owner, name = row["task"], row["turn"]
    expected = json.loads(row["value"])
    digest = expected["digest"]
    if expected["stamp"] is None and (folder != "artifacts" or not digest):
        raise _unverified()
    if folder == "artifacts":
        key = name.removeprefix(".artifact-").removesuffix(".pending")
        if (not re.fullmatch("[0-9a-f]{64}", key)
                or (name, digest) not in ((key, key), (f".artifact-{key}.pending", None))
                or _owned(store.db, key)):
            return
    elif folder == "worktrees":
        if not re.fullmatch(r"[0-9a-f]{64}\.json", name) or not digest:
            return
    elif not _task_file(owner, folder, name) or store.db.execute("SELECT 1 FROM tasks WHERE id=?", (owner,)).fetchone():
        return
    path = store.directory / folder / name
    private_dir(path.parent)
    try:
        with os.fdopen(private_file(path, os.O_RDONLY, share_delete=True), "rb") as stream:
            stamp = _stamp(os.fstat(stream.fileno()))
            if expected["stamp"] is not None and stamp != expected["stamp"]:
                return
            if digest and hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return
        if _stamp(path.lstat()) == stamp:
            path.unlink(missing_ok=True)
    except FileNotFoundError:
        pass  # A crash between unlink and acknowledgement is harmless.


def retry(store, row):
    """A failed unlink or failed acknowledgement always leaves a durable retry."""
    try:
        _unlink(store, row)
        store.db.execute("DELETE FROM pending_io WHERE rowid=?", (row["rowid"],))
    except (OSError, BridgeError, ValueError, RuntimeError, sqlite3.DatabaseError):
        try:
            store.db.execute("UPDATE pending_io SET retry_after=?,warned=1 WHERE rowid=?",
                             (time.time() + 1, row["rowid"]))
        except sqlite3.DatabaseError:
            pass  # The intent is already committed. Retry on the next pass.


def drain(store, owner):
    if store.db.in_transaction:
        return
    rows = store.db.execute("""SELECT rowid,* FROM pending_io WHERE task=? AND kind GLOB 'delete:*'
        AND retry_after<=? ORDER BY rowid LIMIT 32""", (owner, time.time())).fetchall()
    for row in rows:
        retry(store, row)
