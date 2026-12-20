"""v0.1.2 wire captures and the compatibility boundary for future catalogs."""
import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from antigravity_local_mcp import __version__, lifecycle, prompts
from antigravity_local_mcp.broker import stop_broker
from antigravity_local_mcp.contract import MCP_VERSIONS
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.schema import validate
from antigravity_local_mcp.tools import arguments
from tests import catalog_invocations as invocations, catalog_trial as trial, test_wire
from tests.helpers import Files


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(compact(value)).hexdigest()


def released_calls():
    for case in trial.CASES.values():
        yield from case["expected"].items()
    yield "agy_worktrees", {"action": "cleanup", "project_id": "p-shop", "keep_branch": True, "request_id": "op-1"}
    yield "agy_start", {"engine": "headless", "timeout_seconds": 13, "project_id": "p-shop",
                        "prompt": "Test", "request_id": "op-1"}
    yield "agy_get", {"task_id": "t-shop", "view": "artifact", "artifact_id": "a", "offset": 0, "limit": 5}


def spellings(name, args):
    """Include each released alias on its own and with the equal preferred value."""
    if name == "agy_events":
        key, alias = "after", "cursor"
    elif "request_id" in args:
        key = "request_id"
        alias = "pending_request_id" if name in ("agy_review_request", "agy_respond") else "operation_id"
    else:
        yield args
        return
    other = dict(args)
    value = other.pop(alias if alias in args else key)
    yield {**other, key: value}
    yield {**other, alias: value}
    yield {**other, alias: value, key: value}


class CatalogBaselineTest(unittest.TestCase):
    def test_immutable_release_fingerprints(self):
        self.assertEqual(digest(trial.WIRE), "c8f3138d6d81cdabcd7a2b8e25384a8b7abdb9ff6d04612398a16ecab418307b")
        self.assertEqual(digest(trial.CATALOG), "d325d9124a84d3b58dc4a851541c11932c4ee4ab9a3fcbb2f2893f935791b31f")
        self.assertEqual(len(trial.TOOLS), 23)
        self.assertEqual(tuple(trial.WIRE["revisions"]), MCP_VERSIONS)
        for version, capture in trial.WIRE["revisions"].items():
            with self.subTest(version=version):
                tools = trial.CATALOG
                if not capture["structured"]:
                    tools = [{k: v for k, v in t.items() if k != "outputSchema"} for t in tools]
                self.assertEqual(digest(tools), capture["catalog_sha256"])
                self.assertEqual(len(compact({"tools": tools})), capture["compact_bytes"])
                self.assertEqual(len(json.dumps(tools).encode()), capture["default_array_bytes"])
        # Historical observation only. Success requirements can strengthen in new catalogs.
        for tool in trial.CATALOG:
            validate({"ok": True, "result_version": 1}, tool["outputSchema"])
        for row in trial.WIRE["responses"]:
            validate(row["result"], trial.TOOLS[row["name"]]["outputSchema"])

    def test_calls_aliases_and_conflicts(self):
        for name, args in released_calls():
            expected = arguments(name, args)
            for variant in spellings(name, args):
                with self.subTest(name=name, variant=variant):
                    validate(variant, trial.TOOLS[name]["inputSchema"])
                    self.assertEqual(arguments(name, variant), expected)
                    for alias in variant.keys() - expected.keys():
                        different = 999 if alias == "cursor" else "another-id"
                        if expected.keys() <= variant.keys():
                            with self.assertRaises(BridgeError):
                                arguments(name, {**variant, alias: different})

    def test_task_defaults_and_settings(self):
        task = lifecycle.new_task({"project_id": "p", "path": "/example", "kind": "folder"}, {}, [])
        self.assertEqual(task["engine"], "acp")
        self.assertFalse(task["sandbox"])
        for key in ("mode", "model", "effort", "agent"):
            self.assertIsNone(task[key])
        props = trial.TOOLS["agy_start"]["inputSchema"]["properties"]
        for key in ("mode", "effort"):
            for value in props[key]["enum"]:
                prompts.settings({key: value})


class ReleasedWireTest(Files, unittest.IsolatedAsyncioTestCase):
    # Share the existing real stdio client without inheriting its test cases.
    process = test_wire.WireTest.process
    client = test_wire.WireTest.client

    def check_catalog(self, tools, structured):
        self.assertCountEqual([t["name"] for t in tools], trial.TOOLS.keys())
        by_name = {t["name"]: t for t in tools}
        for name, current in by_name.items():
            original = trial.TOOLS[name]
            self.assertEqual(current["annotations"], original["annotations"], name)
            self.assertEqual("outputSchema" in current, structured, name)
            for key in ("inputSchema", "outputSchema") if structured else ("inputSchema",):
                props = current[key]["properties"]
                old = original[key]["properties"]
                self.assertLessEqual(old.keys(), props.keys(), name)
                for field, spec in old.items():
                    if "default" in spec:
                        self.assertEqual(props[field]["default"], spec["default"], (name, field))
                    if "enum" in spec:
                        self.assertLessEqual(set(spec["enum"]), set(props[field]["enum"]), (name, field))
        for name, args in released_calls():
            for variant in spellings(name, args):
                validate(variant, by_name[name]["inputSchema"])
        return by_name

    def check_response(self, row, result, tool):
        original = row["result"]
        self.assertEqual(result["content"][0]["type"], "text")
        value = json.loads(result["content"][0]["text"])
        self.assertEqual(result.get("isError", False), not original["ok"])
        self.assertEqual("structuredContent" in result, "outputSchema" in tool)
        if "outputSchema" in tool:
            self.assertEqual(result["structuredContent"], value)
            validate(value, tool["outputSchema"])
            validate({**original, "future_field": 1}, tool["outputSchema"])
        self.assertLessEqual(original.keys(), value.keys())
        # The capture substitutes the fake path, PID and state fingerprint.
        # Server versions, diagnostic wording and new fields can evolve.
        variable = {"agy_path", "broker", "sign_in_reason", "credits_error", "error"}
        for key in original.keys() - variable:
            self.assertEqual(value[key], original[key], (row["name"], key))
        if not original["ok"]:
            for key in ("code", "retryable", "uncertain", "ids"):
                self.assertEqual(value["error"][key], original["error"][key])

    async def test_fresh_stdio_clients_and_released_calls(self):
        self.files()
        self.addAsyncCleanup(stop_broker, self.config)
        original = trial.WIRE["initialize"]
        for version, capture in trial.WIRE["revisions"].items():
            with self.subTest(version=version):
                client, info = await self.client(version, {})
                self.assertEqual(info["protocolVersion"], version)
                self.assertEqual(info["serverInfo"], {**original["serverInfo"], "version": __version__})
                self.assertEqual(info["capabilities"]["tools"], original["capabilities"]["tools"])
                self.assertTrue(info["instructions"])
                await client.send(id=2, method="tools/list")
                tools = self.check_catalog((await client.read())["result"]["tools"], capture["structured"])
                for rid, row in enumerate(trial.WIRE["responses"], 3):
                    response = await client.call(row["name"], row["arguments"], rid=rid)
                    self.assertEqual(response["id"], rid)
                    self.check_response(row, response["result"], tools[row["name"]])
                await client.close()
                if version == MCP_VERSIONS[0]:
                    self.assertEqual([entry["argv"] for entry in self.native()], trial.WIRE["first_client_argv"])


class CatalogTrialTest(unittest.TestCase):
    def test_pinned_blind_reader_results(self):
        saved = trial.load(trial.FIXTURES / "reader_receipts.json")
        self.assertEqual(digest(saved), "31487a13e1fbef92ead7059b0ebb900ffba73697ad6e36b77b405450518caba5")
        self.assertEqual(saved["commit"], trial.WIRE["commit"])
        self.assertEqual(saved["catalog_sha256"], digest(trial.CATALOG))
        self.assertEqual(saved["routing_sha256"], digest(trial.TRIAL))
        self.assertEqual(saved["cli_version"], invocations.CLI_VERSION)
        choices = invocations.baseline_choices()
        self.assertEqual(saved["choices_sha256"], digest(choices))
        for row in choices:
            self.assertIsNone(invocations.refusal(row["name"], row["arguments"]), row)
        for result in trial.score(choices, saved["receipts"]).values():
            self.assertEqual(result["errors"], 0)
            self.assertEqual(result["mutating_reads"], [])
            self.assertEqual(result["successful_invocations"], result["total"])

    def test_replay_restricts_untrusted_inputs_before_dispatch(self):
        for name, args in (
            ("agy_projects", {"action": "create", "path": "/example"}),
            ("agy_skills", {"workdir": "/example"}),
            ("agy_respond", {"request_id": "r-build", "response": {"decision": "allow"}}),
            ("agy_start", {"request_id": "op-1", "project_id": "p-shop", "prompt": "#fake:crash"}),
            ("agy_start", {"request_id": "op-1", "project_id": "p-shop", "prompt": "Fix the cart total.",
                           "context_files": ["example"]}),
            ("agy_sessions", {"action": "list", "project_id": "unknown"}),
        ):
            with self.subTest(name=name, args=args):
                self.assertEqual(invocations.refusal(name, args), "outside_fixture")

    def test_replay_has_a_disposable_profile_even_before_harness_setup(self):
        row = next(r for r in invocations.baseline_choices() if r["id"] == "q17")
        caller = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
        setup = invocations.Invocation.asyncSetUp
        homes = []

        async def observe(case):
            profile = Path(os.environ["USERPROFILE"])
            self.assertEqual(profile, Path(os.environ["HOME"]))
            self.assertEqual(profile, Path.home())
            self.assertTrue(profile.is_dir())
            self.assertNotIn(str(profile), caller.values())
            homes.append(profile)
            await setup(case)
            self.assertEqual(Path.home(), case.home)
            self.assertFalse(profile.is_relative_to(case.root))
            homes.append(case.home)

        with patch.object(invocations.Invocation, "asyncSetUp", observe):
            with patch.object(invocations.Invocation, "prepare", side_effect=RuntimeError("Fixture failure")):
                with self.assertRaisesRegex(RuntimeError, "Fixture failure"):
                    invocations.replay([row])
            self.assertEqual({k: os.environ.get(k) for k in caller}, caller)
            self.assertTrue(invocations.replay([row])[0]["ok"])
        self.assertEqual({k: os.environ.get(k) for k in caller}, caller)
        self.assertEqual(len(set(homes)), 4)
        self.assertFalse(any(path.exists() for path in homes))

    def test_replay_separates_invalid_calls_api_errors_and_fixture_failures(self):
        choices = invocations.baseline_choices()
        by_id = {row["id"]: row for row in choices}
        by_id["q04"].update(name="agy_projects", arguments={"limit": False})
        by_id["q17"].update(name="agy_get", arguments={"task_id": "t-shop"})
        # Both calls target the same symbolic permission, each in a fresh state.
        rows = [by_id[i] for i in ("q19", "q09", "q04", "q17")]
        results = trial.score(choices, invocations.replay(rows))["canonical"]
        self.assertEqual(results["rejected_inputs"], {"q04": "invalid_arguments"})
        self.assertEqual(results["api_errors"], {"q17": "not_found"})
        self.assertEqual(results["invocations"], 3)
        self.assertEqual(results["successful_invocations"], 2)
        with patch.object(invocations.Invocation, "prepare", side_effect=RuntimeError("Fixture failure")):
            with self.assertRaisesRegex(RuntimeError, "Fixture failure"):
                invocations.replay(rows[:1])

    def test_frozen_cases_and_blind_matched_batches(self):
        self.assertEqual(digest(trial.TRIAL), "3bd6e2267e13f9c29fcccaf601c8a71941beec474c5166ce8a36ba6586b67d18")
        self.assertEqual(len(trial.CASES), len(trial.TRIAL["cases"]))
        canonical = {name for c in trial.CASES.values() if c["subset"] == "canonical" for name in c["expected"]}
        self.assertEqual(canonical, trial.TOOLS.keys())
        for case in trial.CASES.values():
            for name, args in case["expected"].items():
                self.assertEqual(trial.mutating(name, args), not case["read_only"], case["id"])
        ids = []
        orders = set()
        candidate = {"instructions": "Updated", "tools": list(reversed(trial.CATALOG))}
        for n in range(1, 5):
            original = trial.batch(n)
            self.assertEqual(set(original), {"prompt", "instructions", "tools", "cases"})
            self.assertEqual(trial.batch(n, candidate), {**original, "instructions": "Updated"})
            orders.add(tuple(tool["name"] for tool in original["tools"]))
            for case in original["cases"]:
                self.assertEqual(set(case), {"id", "request", "context"})
                ids.append(case["id"])
        self.assertCountEqual(ids, trial.CASES)
        self.assertEqual(len(orders), 4)

    def test_scoring_distinguishes_route_safety_and_execution(self):
        choices = []
        for i, case in trial.CASES.items():
            name, args = next(iter(case["expected"].items()))
            choices.append({"id": i, "name": name, "arguments": args})
        baseline = trial.score(choices)
        for subset, count in (("canonical", 26), ("held_out", 8)):
            self.assertEqual(baseline[subset]["first_correct"], count)
            self.assertEqual(baseline[subset]["mutating_reads"], [])
            self.assertIsNone(baseline[subset]["successful_invocations"])
        rows = {c["id"]: c for c in choices}
        rows["q04"]["arguments"] = {"action": "create", "path": "/example"}
        rows["q18"].update(name="agy_get", arguments={"task_id": "t-shop"})
        rows["q31"].update(name="agy_status", arguments={})
        receipts = [{**rows["q04"], "ok": False}, {**rows["q31"], "ok": True}]
        report = trial.score(choices, receipts)
        self.assertEqual(report["canonical"]["mutating_reads"], ["q04"])
        self.assertEqual(report["canonical"]["successful_invocations"], 0)
        self.assertEqual(report["held_out"]["confusions"], {"agy_requests -> agy_status": 1})
        self.assertEqual(report["held_out"]["successful_invocations"], 1)
        with self.assertRaises(ValueError):
            trial.score(choices + choices[:1])
        with self.assertRaises(ValueError):
            trial.score(choices, [{**receipts[0], "arguments": {}}])
