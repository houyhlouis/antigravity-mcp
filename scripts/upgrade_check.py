"""Offline v0.1.2 wheel upgrade using only disposable state and the repository fake."""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from antigravity_local_mcp.security import private_dir, private_file
from scripts import release_check as release
from scripts.live_smoke import environment, key
from scripts.release_check import require
from scripts.release_smoke import check_stdio, checkout_files, git_inputs, isolated_env, source_files, write_files

BASE = "83c901e9641b27ab2b469aefc6d6e1947a98ac91"
BASE_INPUTS = "08d351134f57de7b753e41e9546c50185fd9dd706f00e6769580659624f9cbef"


def previous_files(archive, root, env):
    if archive is None:
        archive = root / "previous.zip"
        subprocess.run(["git", "--no-replace-objects", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                        "archive", "--format=zip", "--output", str(archive), BASE],
                       cwd=ROOT, env={**env, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
                       check=True, timeout=30)
    files = git_inputs(source_files(archive))
    # Pin every input we will write or build, independently of the ZIP name and Git comment.
    manifest = "".join(f"{name} {hashlib.sha256(content).hexdigest()}\n"
                       for name, content in sorted(files.items()))
    require(hashlib.sha256(manifest.encode()).hexdigest() == BASE_INPUTS,
            f"Expected source files from v0.1.2 commit {BASE}")
    return files


def build_wheel(files, version, root, env):
    source = root / ("previous" if version == "0.1.2" else "candidate")
    dist = source / "dist"
    write_files(source, files)
    subprocess.run([sys.executable, "-Im", "build", "--no-isolation", "--wheel", "--outdir", dist, source],
                   cwd=root, env=env, check=True, timeout=180)
    wheel, = dist.glob("*.whl")
    modules = {name for name in files if name.startswith(release.PACKAGE + "/")}
    release.inspect_wheel(wheel, version, modules, root=source)
    return wheel


@contextmanager
def broker(setup, env, python, console, version, schema):
    def run(*command, data=None, error=None):
        result = subprocess.run(command, input=data or b"", stdout=subprocess.PIPE, cwd=setup.work, env=env, timeout=75)
        require(result.returncode == (1 if error else 0), f"Unexpected command result: {result.stdout!r}")
        return result.stdout

    def cli(*args, **options):
        reply = json.loads(run(console, "--config", setup.config, *args, **options))
        require(reply["ok"] is (not options.get("error")), "Wrong result envelope")
        if args[0] != "doctor":
            require(type(reply["result_version"]) is int and reply["result_version"] == 1, "Changed result_version")
        if options.get("error"):
            require(reply["error"]["code"] == options["error"], "Wrong error code")
        return reply

    def call(tool, *, error=None, **args):
        return cli("call", "agy_" + tool, "--args", "-", data=json.dumps(args).encode(), error=error)

    for command in ([console], [python, "-Im", release.PACKAGE]):
        require(run(*command, "--version").decode().strip() == version, "Wrong entry point version")
    try:
        status = cli("status")
        info = status["broker"]
        require(info["version"] == version and status["approval_relay"] is False, "Wrong broker or policy")
        report = cli("doctor", "--json")
        require(report["broker"]["pid"] == info["pid"] and report["database_schema"] == schema
                and report["schema_version"] == schema, "Unexpected broker or state version")
        for value in (report, status):
            require(value["version"] == "1.5.13" and Path(value["agy_path"]).samefile(setup.binary),
                    "Expected the repository fake CLI")
            if schema == 6:
                require(value["bridge_version"] == version and value["agy_version"] == "1.5.13"
                        and value["installation_ready"] is True, "Wrong installation diagnostics")
        yield call
    finally:
        stopped = cli("stop")
    require(stopped["stopped"] and stopped["pid"] == info["pid"], "Wrong broker stopped")
    print(f"PASS {version} console, module, doctor, schema {schema}, approval_relay=false, broker stopped")


def wait_for(call, task, status):
    cursor = 0
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        page = call("events", task_id=task, cursor=cursor, wait_seconds=2)
        if page["tasks"][0]["status"] == status:
            return
        cursor = page["cursor"]
    raise TimeoutError(f"Task failed to reach {status}")


def database(state):
    private_dir(state)
    path = state / "state.sqlite3"
    os.close(private_file(path, os.O_RDONLY))
    return closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True))


def upgrade(archive=None):
    version = release.release_version()
    for name in ("fake_agy.py", "fake_agy_headless.py"):
        path = ROOT / "tests" / name
        require(path.resolve() == path and path.is_file(), f"Expected regular repository fixture {name}")
    with environment(dry_run=True) as setup:
        root, state = setup.root, setup.root / "s"
        config = setup.config.read_bytes()
        log = root / "native.ndjson"
        env = isolated_env(root)
        env.update(FAKE_AGY_LOG=str(log), FAKE_AGY_HISTORY=str(root / "history"), FAKE_AGY_VERSION="1.5.13")
        previous = build_wheel(previous_files(archive, root, env), "0.1.2", root, env)
        candidate = build_wheel(checkout_files(), version, root, env)
        python, console = release.install_wheel(previous, root, env)
        with broker(setup, env, python, console, "0.1.2", 3) as call:
            project = call("projects", action="select", path=str(setup.work))
            args = {"project_id": project["project_id"], "prompt": "#fake:permission"}
            opening, closing_key, alias = key(), key(), key()
            start = call("start", request_id=opening, **args)
            task = start["task_id"]
            wait_for(call, task, "waiting")
            request, = call("requests", task_id=task)["requests"]
            pending = request["request_id"]
            answer = call("respond", pending_request_id=pending, response={"decision": "deny"})
            wait_for(call, task, "completed")
            closed = call("close", task_id=task, request_id=closing_key)
            require(call("start", operation_id=opening, **args) == start and
                    call("close", task_id=task, operation_id=closing_key) == closed, "Missing v0.1.2 receipts")

        # Model a historical alternate path spelling on every platform.
        with database(state) as db:
            require(db.execute("PRAGMA user_version").fetchone() == (3,), "Expected stopped v3 state")
            db.execute("INSERT INTO project_aliases VALUES (?, ?)", (alias, project["project_id"]))
            db.commit()
        backup = shutil.copytree(state, root / "backup")
        subprocess.run([python, "-Im", "pip", "install", "--no-index", "--no-deps", "--upgrade", candidate],
                       cwd=setup.work, env=env, check=True, timeout=120)
        with broker(setup, env, python, console, version, 6) as call:
            registration = {k: project[k] for k in ("project_id", "kind", "path")}
            require(call("projects")["projects"] == [registration], "Lost project registration")
            call("agents", project_id=alias)
            require(call("start", operation_id=opening, **args) == start, "Changed start receipt")
            require(call("close", task_id=task, operation_id=closing_key) == closed, "Changed close receipt")
            call("start", operation_id=opening, project_id=project["project_id"], prompt="different",
                 error="operation_conflict")
            stale = call("review_request", request_id=pending, error="stale_request")
            require(stale["error"]["decision"] == answer["decision"], "Lost denial")
            turn = call("get", task_id=task, view="result", turn_id=start["turn_id"])
            require(turn["final_message"] == "Denied", "Lost turn result")
            resumed = call("resume", task_id=task, operation_id=key(), replay_history=True)
            require(resumed["reconciliation"]["native_identity_verified"] is True and
                    all(start[k] == resumed[k] for k in ("task_id", "turn_id", "project_id", "session_id")),
                    "Changed identity on resume")
            call("close", task_id=task, request_id=key())
        for directory, schema in ((backup, 3), (state, 6)):
            with database(directory) as db:
                require(db.execute("PRAGMA user_version").fetchone() == (schema,)
                        and db.execute("PRAGMA quick_check").fetchone() == ("ok",), "Invalid stopped state")
        native = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        require(setup.config.read_bytes() == config, "Changed operator configuration")
        require([row["params"]["sessionId"] for row in native if row.get("method") == "session/load"]
                == [start["session_id"]], "Expected one load of the original session")
        require(sum(row.get("method") == "session/prompt" for row in native) == 1, "Unexpected prompt count")
        print(f"PASS {BASE} v0.1.2 -> {version} backup v3, migration v6, IDs, alias, v1 receipts, denial, one prompt")
        check_stdio([console], root, version, label="upgraded wheel")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous-zip", type=Path, help=f"local git archive of {BASE} for use without Git history")
    upgrade(parser.parse_args().previous_zip)
