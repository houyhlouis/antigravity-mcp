"""Record and verify read-only readiness evidence for a GitHub tag push."""

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from antigravity_local_mcp.platforms import configure_child_watcher
from scripts import release_smoke
from scripts.release_check import PROJECT, release_version, require

REPOSITORY = "houyhlouis/antigravity-mcp"
PROTOCOL = "2025-11-25"
STEPS = ("checkout", "runtime", "compile", "tests", "client", "sdk", "backend", "frontend",
         "archives", "source_zip", "upgrade")
RUNNERS = {"linux": "ubuntu-latest", "win32": "windows-latest", "darwin": "macos-latest"}
MATRIX = {f"{runner.split('-')[0]}_{python.replace('.', '')}": {"os": runner, "python": python}
          for runner in RUNNERS.values() for python in ("3.11", "3.14")}


def git(*args):
    return subprocess.run(["git", "--no-optional-locks", "--no-replace-objects", *args], cwd=ROOT, check=True,
                          stdout=subprocess.PIPE, text=True, timeout=15).stdout.strip()


def catalog_sha256(version):
    """Hash the tools/list array as emitted by this checkout over stdio."""
    with tempfile.TemporaryDirectory(dir=os.getenv("AGY_MCP_TEST_TMP")) as temp:
        root = Path(temp).resolve()
        command = [sys.executable, "-B", "-E", "-s", "-S", str(ROOT / "server.py")]
        init, page = asyncio.run(release_smoke.exchange(command, root, release_smoke.isolated_env(root), PROTOCOL))
        return release_smoke.verify_catalog(init, page, version, PROTOCOL)


def candidate():
    env = os.environ
    require(env["GITHUB_EVENT_NAME"] == "push" and env["GITHUB_REF_TYPE"] == "tag", "Expected a tag push")
    version = release_version()
    require(re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", version), "Expected package version X.Y.Z")
    tag = f"v{version}"
    ref = f"refs/tags/{tag}"
    require(env["GITHUB_REF"] == ref and env["GITHUB_REF_NAME"] == tag, "Tag and package version differ")
    workflow = f"{REPOSITORY}/.github/workflows/tests.yml@{ref}"
    require(env["GITHUB_REPOSITORY"] == REPOSITORY and env["GITHUB_WORKFLOW_REF"] == workflow,
            "Unexpected repository or workflow")
    sha = env["GITHUB_SHA"]
    require(re.fullmatch("[0-9a-f]{40}", sha) and env["GITHUB_WORKFLOW_SHA"] == sha, "Invalid workflow commit")
    for revision in ("HEAD", ref):
        require(git("rev-parse", "--verify", revision + "^{commit}") == sha, f"{revision} differs from push SHA")
    require(not git("status", "--porcelain", "--untracked-files=normal"), "Dirty release checkout")
    run_id, attempt = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"]
    require(all(re.fullmatch("[1-9][0-9]*", value) for value in (run_id, attempt)), "Invalid workflow run or attempt")
    return {"workflow": workflow, "run_id": run_id, "run_attempt": attempt, "tag": tag, "sha": sha,
            "package": PROJECT, "version": version, "protocol": PROTOCOL, "catalog_sha256": catalog_sha256(version)}


def context(name):
    def unique_keys(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), f"Duplicate key in {name}")
        return result

    data = json.loads(os.environ[name], object_pairs_hook=unique_keys)
    require(isinstance(data, dict), f"Invalid {name}")
    return data


def receipt(build, cell):
    return release_smoke.canonical({"build": build, "matrix": cell, "checks": STEPS, "result": "success"}).decode()


def runtime():
    return {"os": RUNNERS[sys.platform], "python": f"{sys.version_info.major}.{sys.version_info.minor}"}


def record():
    require(os.environ["GITHUB_JOB"] == "offline", "Expected an offline matrix job")
    steps = context("RELEASE_STEPS")
    for name in STEPS:
        step = steps.get(name)
        require(isinstance(step, dict) and step.get("outcome") == step.get("conclusion") == "success",
                f"Missing or unsuccessful step: {name}")
    cell = context("RELEASE_MATRIX")
    require(cell == runtime() and cell in MATRIX.values(), "Unexpected runner or Python version")
    key = next(name for name, value in MATRIX.items() if value == cell)
    evidence = receipt(candidate(), cell)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"{key}={evidence}", file=output)
    print(evidence)


def verify():
    require(os.environ["GITHUB_JOB"] == "release-ready", "Expected the release-ready job")
    needs = context("RELEASE_NEEDS")
    offline = needs.get("offline")
    require(set(needs) == {"offline"} and isinstance(offline, dict) and offline.get("result") == "success",
            "The offline matrix must complete successfully")
    outputs = offline.get("outputs")
    require(isinstance(outputs, dict) and outputs.keys() == MATRIX.keys(), "Expected all six matrix results")
    build = candidate()
    for key, cell in MATRIX.items():
        require(outputs[key] == receipt(build, cell), f"Invalid evidence for {key}. Re-run all jobs together.")
    evidence = {"ready": True, **build, "checks": STEPS, "matrix": MATRIX}
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print("## Release readiness\n\n```json", json.dumps(evidence, indent=2), "```", sep="\n", file=summary)
    print(json.dumps(evidence))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("record", "verify"))
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            record()
        else:
            verify()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print("FAIL release gate:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    configure_child_watcher()
    raise SystemExit(main())
