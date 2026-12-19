"""Exercise tag-push evidence offline without creating a tag or using the Actions API."""

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from antigravity_local_mcp import __version__
from antigravity_local_mcp.tools import catalog
from scripts import release_gate as gate


class ReleaseEvidenceTests(unittest.TestCase):
    def test_fresh_stdio_fingerprint_is_the_canonical_array(self):
        tools = catalog("2025-11-25")
        encoded = json.dumps(tools, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.assertEqual(gate.catalog_sha256(__version__), hashlib.sha256(encoded).hexdigest())

    def test_read_only_workflow_wiring(self):
        workflow = (gate.ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
        self.assertIn("on: [push, pull_request, workflow_dispatch]", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertNotIn("continue-on-error", workflow)
        self.assertNotIn(": write", workflow)
        self.assertEqual(workflow.count("persist-credentials: false"), 2)
        matrix, ready = workflow.split("\n  release-ready:\n")
        self.assertIn("fetch-depth: 0", matrix)
        self.assertIn("os: [ubuntu-latest, windows-latest, macos-latest]", matrix)
        self.assertIn("python: ['3.11', '3.14']", matrix)
        self.assertEqual(re.findall(r"^        id: (\w+)$", matrix, re.M), [*gate.STEPS, "receipt"])
        self.assertIn("python scripts/run_tests.py", matrix)
        self.assertIn("python -m pip install mcp==1.26.0", matrix)
        self.assertIn("python scripts/sdk_check.py", matrix)
        self.assertIn("python scripts/release_check.py --require-build --require-install", matrix)
        self.assertIn("archive --format=zip", matrix)
        self.assertIn("python scripts/release_smoke.py --source-zip", matrix)
        self.assertIn("python scripts/upgrade_check.py", matrix)
        self.assertIn("python scripts/release_gate.py record", matrix)
        for name in gate.MATRIX:
            self.assertIn(name + ": ${{ steps.receipt.outputs." + name + " }}", matrix)
        self.assertIn("needs: offline", ready)
        self.assertIn("github.event_name == 'push' && github.ref_type == 'tag'", ready)
        self.assertIn("RELEASE_NEEDS: ${{ toJSON(needs) }}", ready)
        self.assertIn("python scripts/release_gate.py verify", ready)


class GateTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AGY_MCP_TEST_TMP"))))
        self.output, self.summary = root / "output", root / "summary"
        self.sha = "0123456789abcdef" * 2 + "12345678"
        self.ref = f"refs/tags/v{__version__}"
        self.steps = {name: {"outcome": "success", "conclusion": "success", "outputs": {}} for name in gate.STEPS}
        self.enterContext(patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "houyhlouis/antigravity-mcp", "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF_TYPE": "tag", "GITHUB_REF": self.ref, "GITHUB_REF_NAME": f"v{__version__}",
            "GITHUB_SHA": self.sha, "GITHUB_WORKFLOW_SHA": self.sha,
            "GITHUB_WORKFLOW_REF": f"houyhlouis/antigravity-mcp/.github/workflows/tests.yml@{self.ref}",
            "GITHUB_RUN_ID": "12345", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_JOB": "release-ready",
            "GITHUB_OUTPUT": str(self.output), "GITHUB_STEP_SUMMARY": str(self.summary),
            "RELEASE_STEPS": json.dumps(self.steps), "RELEASE_MATRIX": json.dumps(gate.MATRIX["ubuntu_311"]),
        }))
        self.checkout = {("rev-parse", "--verify", name + "^{commit}"): self.sha for name in ("HEAD", self.ref)}
        self.checkout[("status", "--porcelain", "--untracked-files=normal")] = ""
        self.enterContext(patch.object(gate, "git", side_effect=lambda *args: self.checkout[args]))
        self.enterContext(patch.object(gate, "catalog_sha256", return_value="d" * 64))
        self.runtime = self.enterContext(patch.object(gate, "runtime", return_value=gate.MATRIX["ubuntu_311"]))
        build = gate.candidate()
        self.outputs = {name: gate.receipt(build, cell) for name, cell in gate.MATRIX.items()}
        self.needs = {"offline": {"result": "success", "outputs": self.outputs}}

    def run_gate(self, command="verify", *, success=False):
        os.environ["RELEASE_NEEDS"] = json.dumps(self.needs)
        os.environ["GITHUB_JOB"] = "offline" if command == "record" else "release-ready"
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = gate.main([command])
        self.assertEqual(code, 0 if success else 1, stderr.getvalue())
        if success:
            return json.loads(stdout.getvalue())
        self.assertIn("FAIL release gate", stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")
        self.assertFalse(self.output.exists() or self.summary.exists())

    def test_collect_six_outputs_then_verify_summary(self):
        for cell in reversed(list(gate.MATRIX.values())):
            self.runtime.return_value = cell
            os.environ["RELEASE_MATRIX"] = json.dumps(cell)
            result = self.run_gate("record", success=True)
            self.assertEqual(result["matrix"], cell)
            self.assertEqual(result["result"], "success")
            self.assertFalse(self.summary.exists())
        self.needs["offline"]["outputs"] = dict(line.split("=", 1) for line in self.output.read_text().splitlines())
        result = self.run_gate(success=True)
        self.assertIs(result["ready"], True)
        self.assertEqual(len(result["matrix"]), 6)
        self.assertEqual(result["package"], "antigravity-local-mcp")
        self.assertEqual(result["version"], __version__)
        self.assertEqual(result["sha"], self.sha)
        self.assertEqual(result["catalog_sha256"], "d" * 64)
        self.assertEqual(result["protocol"], "2025-11-25")
        self.assertEqual(result, json.loads(self.summary.read_text().split("```json")[1].split("```")[0]))

    def test_reject_wrong_event_tag_workflow_and_run(self):
        for name, value in (("EVENT_NAME", "workflow_dispatch"), ("REF_TYPE", "branch"),
                            ("REF", "refs/heads/main"), ("REF", self.ref + "-rc1"), ("REF_NAME", "v9.9.9"),
                            ("REPOSITORY", "fork/antigravity-mcp"), ("WORKFLOW_REF", "other"),
                            ("RUN_ATTEMPT", ""), ("RUN_ID", "0"), ("WORKFLOW_SHA", "a" * 40)):
            with self.subTest(name=name, value=value), patch.dict(os.environ, {"GITHUB_" + name: value}):
                with self.assertRaises(ValueError):
                    gate.candidate()
        for version in ("0.2", "0.2.0-dev", "0.02.0", "0.2.0.0", "0.2.0\n"):
            with self.subTest(version=version), patch.object(gate, "release_version", return_value=version):
                with self.assertRaisesRegex(ValueError, "package version X.Y.Z"):
                    gate.candidate()

    def test_exact_tag_target_head_and_clean_checkout_required(self):
        for sha in ("", self.sha[:7], "a" * 40, "x" * 40):
            with self.subTest(sha=sha), patch.dict(os.environ, GITHUB_SHA=sha, GITHUB_WORKFLOW_SHA=sha):
                with self.assertRaises(ValueError):
                    gate.candidate()
        for key in self.checkout.copy():
            with self.subTest(key=key), patch.dict(self.checkout, {key: "f" * 40}):
                self.run_gate()
        with patch.object(gate, "git", side_effect=subprocess.CalledProcessError(128, "git")):
            self.run_gate()

    def test_no_receipt_for_a_missing_skipped_cancelled_or_failed_step(self):
        for name in gate.STEPS:
            for outcome in (None, "skipped", "cancelled", "failure"):
                steps = self.steps.copy()
                if outcome is None:
                    del steps[name]
                else:
                    steps[name] = {"outcome": outcome, "conclusion": "success"}
                with self.subTest(step=name, outcome=outcome), patch.dict(os.environ, RELEASE_STEPS=json.dumps(steps)):
                    self.run_gate("record")

    def test_wrong_runner_or_unexpected_python_cannot_claim_a_cell(self):
        self.runtime.return_value = gate.MATRIX["macos_311"]
        self.run_gate("record")
        self.runtime.return_value = {"os": "ubuntu-latest", "python": "3.13"}
        os.environ["RELEASE_MATRIX"] = json.dumps(self.runtime.return_value)
        self.run_gate("record")

    def test_missing_or_unsuccessful_dependency_always_blocks_readiness(self):
        for result in (None, "failure", "skipped", "cancelled", "pending"):
            with self.subTest(result=result):
                self.needs["offline"]["result"] = result
                self.run_gate()
        for needs in ({}, {"offline": None}, {"offline": {"result": "success"}}, []):
            self.needs = needs
            self.run_gate()

    def test_malformed_or_duplicate_dependency_results_fail(self):
        valid = json.dumps(self.needs)
        for raw in ("", "{", '{"offline":{"result":"failure"},' + valid[1:]):
            with self.subTest(raw=raw[:30]), patch.dict(os.environ, RELEASE_NEEDS=raw), self.assertRaises(ValueError):
                gate.verify()
        self.assertFalse(self.summary.exists())

    def test_missing_or_unsuccessful_matrix_cell_despite_successful_aggregate(self):
        for name in self.outputs.copy():
            for result in (None, "failure", "skipped", "cancelled"):
                with self.subTest(name=name, result=result), patch.dict(self.outputs):
                    row = json.loads(self.outputs.pop(name))
                    if result:
                        row["result"] = result
                        self.outputs[name] = gate.release_smoke.canonical(row).decode()
                    self.run_gate()

    def test_replays_from_another_runner_build_or_attempt_fail(self):
        self.outputs["windows_314"] = self.outputs["ubuntu_314"]
        self.run_gate()
        for field in ("sha", "tag", "version", "workflow", "run_id", "run_attempt", "protocol", "catalog_sha256"):
            with self.subTest(field=field):
                build = gate.candidate()
                build[field] = "other"
                self.outputs["windows_314"] = gate.receipt(build, gate.MATRIX["windows_314"])
                self.run_gate()
