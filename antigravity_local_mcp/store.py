"""Private SQLite journal. The broker event loop owns one connection."""
import hashlib
import json
import os
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

from . import retention
from .artifact_pages import ArtifactPages, encoded_content
from .errors import BridgeError
from .path_identity import identity_keys, path_key, same_path
from .security import has_redaction, json_text, preview, private_dir, private_file, public_result

# v4 protects private pending_io payloads from older stderr writers. v5 adds
# task-bound operation receipts, durable checkout intents and deletion work.
# v6 keeps admission indexes in step with the task JSON on every write.
SCHEMA_VERSION = 6
APPLICATION_ID = 0x41474D43
DDL = (
    "CREATE TABLE projects(id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE tasks(id TEXT PRIMARY KEY, session TEXT UNIQUE, status TEXT NOT NULL, created REAL NOT NULL, data TEXT NOT NULL)",
    "CREATE INDEX tasks_created ON tasks(created DESC)",
    "CREATE TABLE turns(task TEXT REFERENCES tasks ON DELETE CASCADE, number INTEGER, data TEXT NOT NULL, PRIMARY KEY(task,number))",
    "CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT REFERENCES tasks ON DELETE CASCADE, turn TEXT, ts REAL, kind TEXT, origin TEXT, data TEXT NOT NULL)",
    "CREATE INDEX events_task ON events(task,seq)",
    "CREATE TABLE requests(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, task TEXT REFERENCES tasks ON DELETE CASCADE, status TEXT, data TEXT NOT NULL)",
    "CREATE INDEX requests_status ON requests(status,seq)",
    "CREATE TABLE operations(id TEXT PRIMARY KEY, tool TEXT NOT NULL, fingerprint TEXT NOT NULL, status TEXT NOT NULL, result TEXT)",
    "CREATE TABLE artifacts(task TEXT REFERENCES tasks ON DELETE CASCADE, digest TEXT NOT NULL, PRIMARY KEY(task,digest))",
)
WORKTREE_TABLES = (
    "CREATE TABLE worktree_plans(id TEXT PRIMARY KEY, data TEXT NOT NULL)",
    "CREATE TABLE project_artifacts(project TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(project,digest))",
)
ADMISSION_INDEXES = {
    "tasks_claims": "ON tasks(has_claims) WHERE has_claims=1 AND status!='archived'",
    "tasks_recovery": "ON tasks(status) WHERE status IN ('needs_resume','uncertain')",
    "tasks_offers": "ON tasks(offer_key,created DESC) WHERE offer_key IS NOT NULL",
}


def offer_key(task, identity):
    # Only a candidate selector. Verify the original fields before using an offer.
    return hashlib.sha256(json_text([task["workdir"], task["agent"], identity]).encode()).digest()


def admission_keys(task):
    # Completed and interrupted turns may retain background or cleanup claims.
    if not isinstance(task["claims"], list):
        raise BridgeError("state_invalid", "Cannot index stored workspace claims")
    identity = task.get("_agy_identity")
    offer = (offer_key(task, identity) if identity and task["session_id"] is not None
             and task["engine"] == "acp" else None)
    return int(bool(task["claims"])), offer


def transactional(function):
    """Commit a synchronous frame's journal entries and projections together."""
    @wraps(function)
    def apply(owner, *args, **kwargs):
        with owner.store.atomic():
            return function(owner, *args, **kwargs)
    return apply


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self._artifact_pages = ArtifactPages()
        private_dir(self.directory)
        for name in ("artifacts", "logs", "scratch", "schemas"):
            private_dir(self.directory / name)
        path = self.directory / "state.sqlite3"
        os.close(private_file(path, os.O_CREAT | os.O_RDWR))
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = path.with_name(path.name + suffix)
            if os.path.lexists(sidecar):
                os.close(private_file(sidecar, os.O_RDWR))
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        try:
            self.migrate()
        except BaseException:
            self.db.close()
            raise

    def migrate(self):
        try:
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise BridgeError("state_newer_schema", f"Database schema {version} requires a newer server")
            application = self.db.execute("PRAGMA application_id").fetchone()[0]
            tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            expected = {"projects", "tasks", "events", "turns", "requests", "operations", "artifacts"}
            if version >= 2:
                expected.update(("worktree_plans", "project_artifacts"))
            if version >= 3:
                expected.update(("pending_io", "project_aliases"))
            if version >= 5:
                expected.add("worktree_cleanup")
                if "task" not in {r[1] for r in self.db.execute("PRAGMA table_info(operations)")}:
                    raise BridgeError("state_invalid", "Missing task ownership for operation receipts")
            if version >= 6:
                if not {"has_claims", "offer_key"} <= {r[1] for r in self.db.execute("PRAGMA table_info(tasks)")}:
                    raise BridgeError("state_invalid", "Missing task admission fields")
                self.admission_indexes()
            if (version and (application != APPLICATION_ID or not expected <= tables)) or (not version and (tables or application)):
                raise BridgeError("state_invalid", "Unexpected database format")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            if version < SCHEMA_VERSION:
                with self.atomic():
                    for statement in (*(() if version else DDL), *(WORKTREE_TABLES if version < 2 else ())):
                        self.db.execute(statement)
                    self.db.execute("""CREATE TABLE IF NOT EXISTS pending_io(task TEXT, turn TEXT, kind TEXT,
                        value TEXT NOT NULL, retry_after REAL DEFAULT 0, warned INTEGER DEFAULT 0,
                        PRIMARY KEY(task,turn,kind))""")
                    self.db.execute("""CREATE TABLE IF NOT EXISTS project_aliases(
                        alias TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE)""")
                    if 0 < version < 3 and sys.platform in ("win32", "darwin"):
                        seen = set()
                        for project in self.rows("SELECT data FROM projects"):
                            keys = set(identity_keys(project["path"]))
                            possible_alias = not seen.isdisjoint(keys)
                            seen.update(keys)
                            if not possible_alias:
                                continue
                            try:
                                self.project_at_path(project["path"])
                            except BridgeError as exc:
                                if exc.code != "state_conflict":
                                    raise
                    self.db.execute("CREATE INDEX IF NOT EXISTS pending_io_due ON pending_io(retry_after)")
                    self.db.execute(f"PRAGMA application_id={APPLICATION_ID}")
                    if version < 4:
                        self.db.execute("PRAGMA user_version=4")
                    if version < 5:
                        for tid in retention.migrate(self.db):
                            self.db.execute("DELETE FROM pending_io WHERE task=?", (tid,))
                            retention.task_files(self, tid)
                        self.db.execute("PRAGMA user_version=5")
                    self.migrate_admission()
                    self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except sqlite3.DatabaseError as exc:
            raise BridgeError("state_invalid", "Cannot open the Antigravity bridge database") from exc

    def migrate_admission(self):
        """Backfill in bounded batches, preserving the original records and revisions."""
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(tasks)")}
        if "has_claims" not in columns:
            self.db.execute("ALTER TABLE tasks ADD COLUMN has_claims INTEGER NOT NULL DEFAULT 1 CHECK(has_claims IN (0,1))")
        if "offer_key" not in columns:
            self.db.execute("ALTER TABLE tasks ADD COLUMN offer_key BLOB")
        last = None
        while True:
            query = "SELECT rowid,data FROM tasks" + ("" if last is None else " WHERE rowid>?")
            rows = self.db.execute(query + " ORDER BY rowid LIMIT 64", () if last is None else (last,)).fetchall()
            if not rows:
                break
            try:
                self.db.executemany("UPDATE tasks SET has_claims=?,offer_key=? WHERE rowid=?",
                                    ((*admission_keys(json.loads(raw)), rid) for rid, raw in rows))
            except (KeyError, TypeError, ValueError) as exc:
                raise BridgeError("state_invalid", "Cannot index a stored task") from exc
            last = rows[-1][0]
        self.admission_indexes(create=True)

    def admission_indexes(self, *, create=False):
        # INDEXED BY makes the plans a hard dependency. Reject a partial restore
        # at open, before any workspace or native preflight can proceed.
        indexes = dict(self.db.execute("SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name='tasks'"))
        for name, definition in ADMISSION_INDEXES.items():
            sql = f"CREATE INDEX {name} {definition}"
            if create and name not in indexes:
                self.db.execute(sql)
            elif indexes.get(name) != sql:
                raise BridgeError("state_invalid", "Missing or invalid task admission index")

    @contextmanager
    def atomic(self):
        """No await inside the transaction. Nested store calls share the transaction."""
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def close(self):
        self.db.close()

    def rows(self, sql, *args):
        try:
            return [json.loads(r[0]) for r in self.db.execute(sql, args)]
        except (sqlite3.DatabaseError, ValueError, UnicodeError) as exc:
            raise BridgeError("state_invalid", "Cannot read the local database record") from exc

    def one(self, sql, *args):
        rows = self.rows(sql, *args)
        if not rows:
            raise BridgeError("not_found", "No matching local record")
        return rows[0]

    def project_id(self, path):
        existing = self.project_at_path(path)
        return existing["project_id"] if existing else str(uuid.uuid5(uuid.NAMESPACE_URL, path_key(path)))

    def project_at_path(self, path, *, merge_aliases=True):
        if sys.platform not in ("win32", "darwin"):
            rows = self.rows("SELECT data FROM projects WHERE path=?", str(path))
            return rows[0] if rows else None
        # Old databases used literal path spellings as their unique index.
        # Retain the old public ID and prefer an existing managed receipt.
        matches = [p for p in self.rows("SELECT data FROM projects ORDER BY rowid")
                   if same_path(p["path"], path)]
        identities = set()
        for candidate in (path, *(p["path"] for p in matches)):
            try:
                info = os.stat(candidate)
                if info.st_ino:
                    identities.add((info.st_dev, info.st_ino))
            except OSError:
                pass
        if len(identities) > 1:
            raise BridgeError("state_conflict", "Distinct project directories have colliding platform spellings")
        primary = next((p for p in matches if p["kind"] == "worktree"), matches[0] if matches else None)
        if len(matches) > 1:
            checkouts = {p.get("checkout_id") for p in matches if p["kind"] == "worktree" and p.get("checkout_id")}
            if len(checkouts) > 1:
                raise BridgeError("state_conflict", "Conflicting managed checkouts share this path spelling")
            if not merge_aliases:
                return primary
            with self.atomic():
                for other in matches:
                    old, new = other["project_id"], primary["project_id"]
                    if old == new:
                        continue
                    self.db.execute("UPDATE project_aliases SET project=? WHERE project=?", (new, old))
                    self.db.execute("INSERT OR REPLACE INTO project_aliases VALUES(?,?)", (old, new))
                    self.db.execute("INSERT OR IGNORE INTO project_artifacts SELECT ?,digest FROM project_artifacts WHERE project=?", (new, old))
                    self.db.execute("DELETE FROM project_artifacts WHERE project=?", (old,))
                    for t in self.rows("SELECT data FROM tasks"):
                        if t["project_id"] == old:
                            t["project_id"] = new
                            self.db.execute("UPDATE tasks SET data=? WHERE id=?", (json_text(t), t["task_id"]))
                    self.db.execute("DELETE FROM projects WHERE id=?", (old,))
        return primary

    def project_for_id(self, project_id, *, merge_aliases=True):
        row = self.one("""SELECT data FROM projects WHERE id=? OR id=(
            SELECT project FROM project_aliases WHERE alias=?)""", project_id, project_id)
        return self.project_at_path(row["path"], merge_aliases=merge_aliases) or row

    def project(self, path, worktree=None):
        path = str(path)
        spelling_id = str(uuid.uuid5(uuid.NAMESPACE_URL, path_key(path)))
        project = self.project_at_path(path) or {"project_id": spelling_id, "path": path, "kind": "folder"}
        if not os.path.exists(project["path"]):
            project["path"] = path
        if worktree is not None:
            project.update(kind="worktree", **worktree)
        with self.atomic():
            self.db.execute("INSERT INTO projects VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET path=excluded.path,data=excluded.data",
                            (project["project_id"], project["path"], json_text(project)))
            if spelling_id != project["project_id"]:
                self.db.execute("INSERT OR IGNORE INTO project_aliases VALUES(?,?)", (spelling_id, project["project_id"]))
        return self.one("SELECT data FROM projects WHERE id=?", project["project_id"])

    def save_task(self, task):
        if has_redaction(task):
            task["redacted"] = True
        task["revision"] += 1
        task["updated_at"] = time.time()
        self.db.execute("""INSERT INTO tasks(id,session,status,created,data,has_claims,offer_key)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET session=excluded.session,
            status=excluded.status,data=excluded.data,has_claims=excluded.has_claims,offer_key=excluded.offer_key""",
            (task["task_id"], task["session_id"], task["status"], task["created_at"], json_text(task),
             *admission_keys(task)))

    def claimants(self, reserved):
        """Read actual claimants and reserved IDs in original blocker order."""
        query = """SELECT data,rowid AS ordinal FROM tasks INDEXED BY tasks_claims
            WHERE has_claims=1 AND status!='archived'"""
        if reserved:
            params = ",".join("?" for _ in reserved)
            query += f""" UNION ALL SELECT data,rowid FROM tasks
                WHERE id IN ({params}) AND has_claims=0 AND status!='archived'"""
        return self.rows(query + " ORDER BY ordinal", *reserved)

    def previous_offer(self, task, identity):
        """Most recently created matching ACP session, including archived ones."""
        query = """SELECT data,session FROM tasks INDEXED BY tasks_offers
            WHERE offer_key=? AND session IS NOT NULL ORDER BY created DESC,rowid"""
        try:
            for raw, session in self.db.execute(query, (offer_key(task, identity),)):
                old = json.loads(raw)
                if (old["workdir"] == task["workdir"] and old["agent"] == task["agent"] and old["engine"] == "acp"
                        and old["session_id"] == session and old.get("_agy_identity") == identity):
                    return old
        except (sqlite3.DatabaseError, KeyError, TypeError, ValueError) as exc:
            raise BridgeError("state_invalid", "Cannot read a stored model offer") from exc
        return None

    def unregister_project(self, project_id, checkout_id):
        with self.atomic():
            project = self.one("SELECT data FROM projects WHERE id=?", project_id)
            if not checkout_id or checkout_id != project.get("checkout_id"):
                raise BridgeError("state_conflict", "This worktree registration has changed")
            digests = [r[0] for r in self.db.execute("SELECT digest FROM project_artifacts WHERE project=?", (project_id,))]
            aliases = {r[0] for r in self.db.execute("SELECT alias FROM project_aliases WHERE project=?", (project_id,))}
            # Existing task records keep access after cleanup. A subsequently
            # recreated checkout at the same path starts with fresh artifacts.
            for task in self.rows("SELECT data FROM tasks"):
                if ((task["project_id"] == project_id or task["project_id"] in aliases)
                        and (task.get("worktree") or {}).get("checkout_id") == checkout_id):
                    self.db.executemany("INSERT OR IGNORE INTO artifacts VALUES(?,?)",
                                        ((task["task_id"], digest) for digest in digests))
            self.db.execute("DELETE FROM project_artifacts WHERE project=?", (project_id,))
            self.db.execute("DELETE FROM projects WHERE id=?", (project_id,))
            retention.artifacts(self, checkout_id, digests)
        retention.drain(self, checkout_id)

    def task(self, task_id):
        return self.one("SELECT data FROM tasks WHERE id=?", task_id)

    def tasks(self, limit, offset=0, archived=False):
        return self.rows("SELECT data FROM tasks WHERE (? OR status!='archived') ORDER BY created DESC LIMIT ? OFFSET ?",
                         archived, limit, offset)

    def latest_tier(self):
        for row in self.db.execute("SELECT data FROM tasks WHERE session IS NOT NULL ORDER BY created DESC"):
            tier = json.loads(row[0]).get("tier")
            if tier is not None:
                return tier
        return None

    def save_turn(self, task_id, turn):
        # A live ACP journal can save the same object again after a retry has
        # already updated the stored turn. Consult its own turn's queue only.
        if turn.get("evidence_pending"):
            if turn["ended_at"] is not None:
                # An active print-mode run holds its writes until the same
                # transaction that commits termination or broker recovery.
                self.db.execute("""UPDATE pending_io SET retry_after=0
                    WHERE task=? AND turn=? AND kind GLOB 'artifact:*' AND retry_after IS NULL""",
                    (task_id, turn["turn_id"]))
            if self.db.execute("""SELECT 1 FROM pending_io
                    WHERE task=? AND turn=? AND kind GLOB 'artifact:*' LIMIT 1""",
                    (task_id, turn["turn_id"])).fetchone():
                turn["evidence_complete"] = False
            else:
                turn.pop("evidence_pending")
                turn["evidence_complete"] = (turn["ended_at"] is not None and turn["status"] != "unknown"
                                             and not turn["evidence_lost"])
        if has_redaction({k: v for k, v in turn.items() if k != "structured_output"}):
            turn["redacted"] = True
        number = int(turn["turn_id"].removeprefix("turn-"))
        self.db.execute("INSERT INTO turns VALUES(?,?,?) ON CONFLICT(task,number) DO UPDATE SET data=excluded.data",
                        (task_id, number, json_text(turn)))

    def turn(self, task_id, turn_id):
        if not isinstance(turn_id, str) or not turn_id.startswith("turn-") or not turn_id[5:].isdigit():
            raise BridgeError("not_found", "No matching turn")
        return self.one("SELECT data FROM turns WHERE task=? AND number=?", task_id, int(turn_id[5:]))

    def event(self, task, kind, origin, data):
        data = public_result(data)
        if len(json_text(data).encode()) > 62000:
            data = {"preview": preview(data, 8000), "truncated": True, **({"redacted": True} if data.get("redacted") else {})}
        self.db.execute("INSERT INTO events(task,turn,ts,kind,origin,data) VALUES(?,?,?,?,?,?)",
                        (task["task_id"], task["turn_id"], time.time(), kind, origin, json_text(data)))
        return data.get("truncated", False)

    def cursor(self):
        return self.db.execute("SELECT coalesce((SELECT seq FROM sqlite_sequence WHERE name='events'),0)").fetchone()[0]

    def events(self, after, ids, limit, thoughts):
        sql = "SELECT seq,task AS task_id,turn AS turn_id,ts,kind,origin,data FROM events WHERE seq>?"
        args = [after]
        if ids:
            sql += " AND task IN (" + ",".join("?" for _ in ids) + ")"
            args.extend(ids)
        if not thoughts:
            sql += " AND kind!='thought'"
        rows = self.db.execute(sql + " ORDER BY seq LIMIT ?", (*args, limit + 1)).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows[:limit]], len(rows) > limit

    def save_request(self, req):
        if has_redaction(req):
            req["redacted"] = True
        self.db.execute("""INSERT INTO requests(id,task,status,data) VALUES(?,?,?,?) ON CONFLICT(id)
            DO UPDATE SET status=excluded.status,data=excluded.data""",
            (req["request_id"], req["task_id"], req["status"], json_text(req)))

    def pending(self, task_id=None, cursor=0, limit=50):
        rows = self.db.execute("""SELECT seq,data FROM requests WHERE status='pending' AND seq>?
            AND (? IS NULL OR task=?) ORDER BY seq LIMIT ?""", (cursor, task_id, task_id, limit + 1)).fetchall()
        return {"requests": [json.loads(r["data"]) for r in rows[:limit]],
                "cursor": rows[min(len(rows), limit)-1]["seq"] if rows else cursor, "has_more": len(rows) > limit}

    def begin(self, key, tool, args):
        digest = hashlib.sha256(json.dumps(args, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.atomic():
            row = self.db.execute("SELECT * FROM operations WHERE id=?", (key,)).fetchone()
            if row is None:
                ids = {"task_id": args["task_id"]} if "task_id" in args else {}
                owner = args.get("task_id") if tool in retention.TASK_TOOLS else None
                self.db.execute("INSERT INTO operations(id,tool,fingerprint,status,result,task) VALUES(?,?,?,'uncertain',?,?)",
                                (key, tool, digest, json_text({"ids": ids}), owner))
                return None
            if row["tool"] != tool or row["fingerprint"] != digest:
                raise BridgeError("operation_conflict", "The operation key belongs to a different call", ids={"operation_id": key})
            if row["status"] == "uncertain":
                detail = json.loads(row["result"]) if row["result"] else {}
                settings = detail.get("settings_receipt")
                raise BridgeError("operation_uncertain", "Inspect the task before issuing another operation",
                                  uncertain=True, ids={"operation_id": key, **detail.get("ids", {})},
                                  **({"settings_receipt": settings, "next_steps": detail.get("next_steps", [])}
                                     if settings else {}))
            value = json.loads(row["result"])
            if row["status"] not in ("done", "forgotten"):
                raise BridgeError.from_dict(value)
            return value

    def finish(self, key, status, result, *, owner=None):
        # A start may still be returning its snapshot when the task is
        # forgotten. Its late reply must never undo the committed tombstone.
        changed = self.db.execute("""UPDATE operations SET status=?,result=?,task=coalesce(task,?)
            WHERE id=? AND status='uncertain'""", (status, json_text(result), owner, key))
        if not changed.rowcount:
            records = self.rows("SELECT result FROM operations WHERE id=? AND status IN ('done','forgotten')", key)
            if records:
                return records[0]

    def forgotten(self, key):
        records = self.rows("SELECT result FROM operations WHERE id=? AND status='forgotten'", key)
        return records[0] if records else None

    @staticmethod
    def artifact_info(data):
        digest = hashlib.sha256(data).hexdigest()
        return {"artifact_id": digest, "sha256": digest, "size_bytes": len(data)}

    def stage_artifact(self, task_id, turn_id, content, *, after_exit=False):
        """Reserve exact text and its owner in the same commit as the referencing evidence."""
        info = self.artifact_info(content.encode("utf-8"))
        digest = info["artifact_id"]
        with self.atomic():
            self.db.execute("INSERT OR IGNORE INTO artifacts VALUES(?,?)", (task_id, digest))
            self.db.execute("INSERT OR IGNORE INTO pending_io(task,turn,kind,value,retry_after) VALUES(?,?,?,?,?)",
                            (task_id, turn_id or "", "artifact:" + digest, content, None if after_exit else 0))
        return info

    def artifact(self, task_id, content, *, project_id=None):
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        info = self.artifact_info(data)
        digest = info["artifact_id"]
        path = self.directory / "artifacts" / digest
        # Reserve ownership before publishing bytes. A late patch cannot
        # resurrect an artifact after its task's foreign key has gone.
        with self.atomic():
            if task_id is not None:
                if not self.db.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
                    raise BridgeError("not_found", "No matching local task")
                self.db.execute("INSERT OR IGNORE INTO artifacts VALUES(?,?)", (task_id, digest))
            if project_id is not None:
                self.db.execute("INSERT OR IGNORE INTO project_artifacts VALUES(?,?)", (project_id, digest))
        if path.exists():
            with os.fdopen(private_file(path, os.O_RDONLY), "rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise BridgeError("state_invalid", "Stored artifact does not match its SHA-256")
        else:
            temporary = path.parent / f".artifact-{digest}.pending"
            fd = private_file(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return info

    def artifact_path(self, task_id, digest):
        own = self.db.execute("SELECT 1 FROM artifacts WHERE task=? AND digest=?", (task_id, digest)).fetchone()
        if not own:
            task = self.task(task_id)
            shared = self.rows("SELECT p.data FROM projects p JOIN project_artifacts a ON a.project=p.id WHERE p.id=? AND a.digest=?",
                               task["project_id"], digest)
            if not shared or shared[0].get("checkout_id") != (task.get("worktree") or {}).get("checkout_id"):
                raise BridgeError("not_found", "Unknown artifact for this task")
        path = self.directory / "artifacts" / digest
        if not path.exists() and self.db.execute("SELECT 1 FROM pending_io WHERE task=? AND kind=?",
                                                  (task_id, "artifact:" + digest)).fetchone():
            raise BridgeError("state_conflict", "The artifact write is pending. Retry after broker maintenance.",
                              retryable=True)
        return path

    def artifact_page(self, stream, digest, offset, limit):
        return self._artifact_pages.read(stream, digest, offset, limit)

    def forget(self, task_id, *, failed_import=False):
        with self.atomic():
            digests = [r[0] for r in self.db.execute("SELECT digest FROM artifacts WHERE task=?", (task_id,))]
            self.db.execute("DELETE FROM pending_io WHERE task=? AND kind NOT GLOB 'delete:*'", (task_id,))
            self.db.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            result = None if failed_import else retention.tombstone(self.db, task_id)
            retention.artifacts(self, task_id, digests)
            retention.task_files(self, task_id)
        retention.drain(self, task_id)
        return result
