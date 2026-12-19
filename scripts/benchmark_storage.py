"""Offline storage measurements. Supply --package PATH/antigravity_local_mcp
for a trusted source snapshot and --tmpdir DIR to choose the test disk.
Counts are logical stream/field bytes. Timings depend on the local host.
"""
import argparse
import asyncio
import base64
import hashlib
import json
import multiprocessing
import os
import platform
import sqlite3
import statistics
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch


SUMMARY = "s" * 4096
FRAME = 16 << 10
INTERVAL = 16
IDENTITY = ("dummy", 1, 2, 3, 4, 5)


def check(condition, message):
    if not condition:
        raise AssertionError(message)


@contextmanager
def trace(db):
    """Measure reads separately so callbacks do not distort the timing samples."""
    statements, stats = [], {"task_decodes": 0}
    loads = json.loads

    def decode(*args, **kwargs):
        value = loads(*args, **kwargs)
        if isinstance(value, dict) and "task_id" in value and "claims" in value:
            stats["task_decodes"] += 1
        return value

    db.set_trace_callback(statements.append)
    try:
        with patch.object(json, "loads", decode):
            yield stats
    finally:
        db.set_trace_callback(None)
    queries = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    stats.update(selects=len(queries), plans=sorted({
        row[3] for sql in set(queries) for row in db.execute("EXPLAIN QUERY PLAN " + sql)}))


def claims(service, path):
    from antigravity_local_mcp import lifecycle
    from antigravity_local_mcp.errors import BridgeError

    task = service.store.task("t0")
    for kind in ("turn", "starting"):
        if kind == "turn":
            task["status"] = "starting"
        else:
            task["status"] = "completed"
            service.reserved["t0"] = [path]
        lifecycle.claims(task)
        service.store.save_task(task)
        child = [str(Path(path) / "child")]
        try:
            service.check_folders(child)
        except BridgeError as exc:
            check(exc.code == "workspace_busy" and exc.ids["blocking_task_id"] == "t0"
                  and exc.extra["claims"][0]["kind"] == kind, "incorrect folder blocker")
        else:
            raise AssertionError("overlapping folder accepted")
        service.check_folders(child, own="t0")
    del service.reserved["t0"]
    service.check_folders([path])


async def preflight(service, task):
    """Exercise only the local settings lookup. All stored sessions are unrelated."""
    results = {}
    with (patch.object(service, "native") as native,
          patch.object(service.workers, "run", side_effect=lambda fn, *a, **kw: fn(*a, **kw))):
        native.check_engine.return_value = IDENTITY
        for key, args in (("omitted", {}), ("model", {"model": "dummy"}), ("effort", {"effort": "low"})):
            native.check_settings.reset_mock()
            with trace(service.store.db) as results[key]:
                await service.preflight_native_settings(task, args)
            if args:
                native.check_settings.assert_called_once_with(args.get("model"), args.get("effort"), set())
            else:
                native.check_settings.assert_not_called()
    return results


async def tasks(root, count):
    from antigravity_local_mcp import lifecycle
    from antigravity_local_mcp.config import Config
    from antigravity_local_mcp.service import Service
    from antigravity_local_mcp.store import Store

    path = str(root / "workspace")
    with closing(Store(root / f"tasks-{count}")) as store:
        service = Service(Config(None, store.directory, agy_binary=str(root / "unavailable")), store)
        try:
            project = store.project(path)
            with store.atomic():
                for index in range(count):
                    task = lifecycle.new_task(project, {}, [])
                    task.update(task_id=f"t{index}", session_id=f"s{index}", _agy_identity=list(IDENTITY),
                                created_at=index, summary=SUMMARY,
                                status="completed", turn_status="completed")
                    store.save_task(task)
            with trace(store.db) as poll:
                response = await service.events({"view": "outcome"})
            states = response["tasks"]
            expected = [(f"t{i}", SUMMARY) for i in reversed(range(max(0, count - 50), count))]
            check([(t["task_id"], t["summary"]) for t in states] == expected, "poll results")
            poll["snapshots"] = len(states)
            with trace(store.db) as admission:
                service.check_folders([path])
            samples = []
            for _ in range(7):
                start = time.perf_counter_ns()
                service.check_folders([path])
                samples.append((time.perf_counter_ns() - start) / 1e6)
            admission.update(samples=len(samples), median_ms=statistics.median(samples))
            with trace(store.db) as workspaces:
                service.workspaces.check_claims([path])
            with trace(store.db) as orphans:
                check(not service.live_orphans(), "unexpected orphan")
            settings = await preflight(service, lifecycle.new_task(store.project(root / "other"), {}, []))
            claims(service, path)
            return dict(tasks=count, summary_bytes=len(SUMMARY), poll=poll, admission=admission,
                        workspaces=workspaces, orphans=orphans, preflight=settings, claims_checked=True)
        finally:
            await service.close()


class Meter:
    def __init__(self, stream):
        self.stream, self.bytes = stream, 0

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def read(self, *args):
        data = self.stream.read(*args)
        self.bytes += len(data)
        return data

    def readinto(self, buffer):
        size = self.stream.readinto(buffer)
        self.bytes += size
        return size


def pages(store, raw, limit, count=None, encoding="utf-8"):
    from antigravity_local_mcp.security import private_file

    digest = hashlib.sha256(raw).hexdigest()
    text = raw.decode() if encoding == "utf-8" else base64.b64encode(raw).decode()
    pieces, reads = [], []
    for offset in range(0, len(text), limit):
        path = store.artifact_path("t", digest)
        with os.fdopen(private_file(path, os.O_RDONLY, share_delete=True), "rb", buffering=0) as stream:
            meter = Meter(stream)
            page = store.artifact_page(meter, digest, offset, limit)
            reads.append(meter.bytes)
        end = offset + limit
        check(page == dict(artifact_id=digest, sha256=digest, encoding=encoding, offset=offset,
                           content=text[offset:end], total_chars=len(text),
                           next_offset=end if end < len(text) else None), "page mismatch")
        pieces.append(page["content"])
        if len(pieces) == count:
            break
    if count is None:
        full = "".join(pieces)
        check((full.encode() if encoding == "utf-8" else base64.b64decode(full, validate=True)) == raw,
              "artifact reassembly")
    return dict(size_bytes=len(raw), limit_chars=limit, pages=len(reads), first_bytes=reads[0],
                subsequent_bytes=sum(reads[1:]), total_bytes=sum(reads), reassembled=count is None)


def artifacts(root):
    from antigravity_local_mcp import lifecycle
    from antigravity_local_mcp.store import Store

    cases = {"ascii": (b"x" * (4 << 20), 65536, 2), "tiny": (b"y" * (2 << 20), 1, 3),
             "utf8": (("aé水🦊" * 22003).encode(), 6007),
             "binary": (bytes(range(256)) * 701, 5003, None, "base64")}
    with closing(Store(root / "pages")) as store:
        task = lifecycle.new_task(store.project(root / "workspace"), {}, [])
        store.save_task(dict(task, task_id="t"))
        for raw, *_ in cases.values():
            store.artifact("t", raw)
    with closing(Store(root / "pages")) as store:
        return {name: pages(store, *case) for name, case in cases.items()}


def chunk(index):
    return str(index).ljust(FRAME, "x")


def writer(directory, count, prototype, pipe):
    """Run real Journal.flush transactions. The prototype covers one ASCII message only."""
    from antigravity_local_mcp import lifecycle
    from antigravity_local_mcp.events import Journal
    from antigravity_local_mcp.security import json_text
    from antigravity_local_mcp.store import Store

    store = Store(directory)
    task = lifecycle.new_task(store.project(directory.parent / "workspace"), {}, [])
    task["task_id"] = "t"
    task["process"]["alive"] = True
    journal = Journal(task, store, lambda: None)
    journal.turn = lifecycle.start_turn(task, "test")
    journal.save()
    save_turn = store.save_turn
    stats = dict(final_message_bytes=0, append_bytes=0, checkpoint_bytes=0)
    if prototype:
        store.db.execute("CREATE TABLE parts(n INTEGER PRIMARY KEY, value TEXT)")

    def project(tid, turn):
        check(store.db.in_transaction, "flush must commit all projections together")
        message = turn["final_message"]
        n = len(message) // FRAME
        if prototype:
            # Keep the task, public event, turn metadata, exact text and optional
            # checkpoint in the same transaction. Row zero holds the latest checkpoint.
            part = message[-FRAME:]
            store.db.execute("INSERT INTO parts VALUES(?,?)", (n, json_text(part)))
            stats["append_bytes"] += len(part)
            if n % INTERVAL == 0:
                store.db.execute("INSERT OR REPLACE INTO parts VALUES(0,?)", (json_text(message),))
                stats["checkpoint_bytes"] += len(message)
            turn = dict(turn, final_message="", through=n - n % INTERVAL)
        stats["final_message_bytes"] += len(turn["final_message"])
        save_turn(tid, turn)
        if n == count + 1:
            os._exit(77)  # All writes applied, still inside Journal.flush before COMMIT.

    def flush(index):
        journal.kind, journal.buffer = "message", chunk(index)
        journal.flush()

    store.save_turn = project
    start = time.perf_counter_ns()
    for index in range(count):
        flush(index)
        check(not store.db.in_transaction, "flush did not commit")
    stats["elapsed_ms"] = (time.perf_counter_ns() - start) / 1e6
    pipe.send(stats)
    flush(count)


def journal(root, count, prototype):
    from antigravity_local_mcp.store import Store

    directory = root / f"journal-{count}-{prototype}"
    ctx = multiprocessing.get_context("spawn")
    reader, sender = ctx.Pipe(duplex=False)
    with reader, sender:
        process = ctx.Process(target=writer, args=(directory, count, prototype, sender))
        process.start()
        sender.close()
        try:
            process.join(120)
            if process.is_alive():
                raise TimeoutError("journal writer did not finish")
            check(process.exitcode == 77, f"writer exited {process.exitcode}")
            check(reader.poll(5), "missing writer measurements")
            stats = reader.recv()
        finally:
            if process.is_alive():
                process.kill()
                process.join(5)
            process.close()
    with closing(Store(directory)) as store:
        task, turn = store.task("t"), store.turn("t", "turn-1")
        text = turn["final_message"]
        if prototype:
            rows = store.db.execute("SELECT value FROM parts WHERE n=0 OR n>? ORDER BY n", (turn["through"],))
            text = "".join(json.loads(row[0]) for row in rows)
        expected = "".join(chunk(i) for i in range(count))
        events, more = store.events(0, ["t"], count, False)
        check(text == expected and turn["status"] == "running", "recovered turn")
        check(task["revision"] == count + 1 and task["summary"] == chunk(0), "recovered task")
        check([c["kind"] for c in task["claims"]] == ["turn"], "recovered claim")
        check(not more and [e["data"]["text"] for e in events] == [chunk(i) for i in range(count)],
              "recovered events")
        return dict(chunks=count, chunk_bytes=FRAME, prototype=prototype, recovered_bytes=len(text),
                    recovered_events=len(events), **stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=Path(__file__).resolve().parents[1] / "antigravity_local_mcp")
    parser.add_argument("--tmpdir", type=Path, default=os.environ.get("AGY_MCP_TEST_TMP"))
    args = parser.parse_args()
    package = args.package.resolve()
    if package.name != "antigravity_local_mcp" or not (package / "__init__.py").is_file():
        parser.error("--package must point to an antigravity_local_mcp source directory")
    sys.path.insert(0, str(package.parent))
    from antigravity_local_mcp import store
    check(Path(store.__file__).resolve().parent == package, "wrong package imported")
    with tempfile.TemporaryDirectory(dir=args.tmpdir) as tmp:
        root = Path(tmp).resolve()
        (root / "workspace").mkdir()
        (root / "other").mkdir()
        report = dict(platform=platform.platform(), python=platform.python_version(), sqlite=sqlite3.sqlite_version,
                      schema=store.SCHEMA_VERSION, checkpoint_interval=INTERVAL,
                      queries=[asyncio.run(tasks(root, n)) for n in (1000, 10000)],
                      artifacts=artifacts(root),
                      journal=[journal(root, n, mode) for n in (15, 17, 64, 128) for mode in (False, True)])
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
