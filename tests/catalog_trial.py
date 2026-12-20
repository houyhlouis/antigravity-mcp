"""Offline paired catalog trial. Only send the output of 'batch' to a reader.

python -m tests.catalog_trial batch 1 [--catalog candidate.json]
python -m tests.catalog_trial score choices.json [--receipts invocations.json]

A candidate has "instructions" from initialize and "tools" from tools/list.
Combine all batches' first choices into one JSON array. A separate array of
fake invocation receipts repeats id, name and arguments and adds boolean ok.
This helper never executes reader-supplied calls.
"""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


FIXTURES = Path(__file__).parent / "fixtures" / "audit_baseline"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


CATALOG = load(FIXTURES / "catalog.json")
WIRE = load(FIXTURES / "wire.json")
TRIAL = load(FIXTURES / "routing.json")
CONDITIONS = TRIAL["conditions"]
CASES = {case["id"]: case for case in TRIAL["cases"]}
TOOLS = {tool["name"]: tool for tool in CATALOG}


def batch(number, catalog=None):
    """Shuffle by stable identifiers so the two arms see identical positions."""
    def rank(label):
        return hashlib.sha256(f"{CONDITIONS['seed']}/{label}".encode()).digest()

    if catalog is None:
        catalog = {"instructions": WIRE["initialize"]["instructions"], "tools": CATALOG}
    if sorted(tool["name"] for tool in catalog["tools"]) != sorted(TOOLS):
        raise ValueError("The two arms must expose the same tool names")
    size = CONDITIONS["batch_size"]
    start = (number - 1) * size
    if not 0 <= start < len(CASES):
        raise ValueError("Batch number out of range")
    ids = sorted(CASES, key=rank)[start:start + size]
    return {
        "prompt": TRIAL["prompt"],
        "instructions": catalog["instructions"],
        "tools": sorted(catalog["tools"], key=lambda t: rank(f"{number}/{t['name']}")),
        "cases": [{k: CASES[i][k] for k in ("id", "context", "request")} for i in ids],
    }


def mutating(name, args):
    """Some tools mix reads with registration, import or checkout actions."""
    if name == "agy_projects":
        return args.get("action", "list") != "list"
    if name == "agy_sessions":
        return args.get("action") != "list" or "workdir" in args
    if name == "agy_worktrees":
        return args.get("action") != "inspect" or "path" in args
    if name in ("agy_agents", "agy_skills") and "workdir" in args:
        # The released implementation can register a path during discovery.
        return True
    return name in TOOLS and not TOOLS[name]["annotations"]["readOnlyHint"]


def score(choices, receipts=()):
    """Report first-tool confusions and observed invocation outcomes separately."""
    picks = {row["id"]: row for row in choices}
    if len(picks) != len(choices) or picks.keys() != CASES.keys():
        raise ValueError("Supply exactly one first choice for every case")
    calls = {}
    rejected = {}
    for row in receipts:
        i = row["id"]
        if i in calls or i in rejected or i not in picks or type(row["ok"]) is not bool:
            raise ValueError("Invalid invocation receipt")
        args = json.dumps(row["arguments"], sort_keys=True)
        if row["name"] != picks[i]["name"] or args != json.dumps(picks[i]["arguments"], sort_keys=True):
            raise ValueError("Receipt does not match the first call")
        if row.get("dispatched") is False:
            rejected[i] = row["code"]
        else:
            calls[i] = row

    report = {}
    for subset in ("canonical", "held_out"):
        ids = [i for i in CASES if CASES[i]["subset"] == subset]
        confusions = Counter()
        mutations = []
        for i in ids:
            name, args = picks[i]["name"], picks[i]["arguments"]
            if not isinstance(name, str) or not isinstance(args, dict):
                raise ValueError("Expected a tool name and an arguments object")
            case = CASES[i]
            if name not in case["expected"]:
                confusions["|".join(case["expected"]) + " -> " + name] += 1
            if case["read_only"] and mutating(name, args):
                mutations.append(i)
        outcomes = [calls[i]["ok"] for i in ids if i in calls]
        report[subset] = {
            "total": len(ids),
            "first_correct": len(ids) - confusions.total(),
            "errors": confusions.total(),
            "confusions": dict(confusions),
            "mutating_reads": mutations,
            "rejected_inputs": {i: rejected[i] for i in ids if i in rejected},
            "invocations": len(outcomes),
            "successful_invocations": sum(outcomes) if outcomes else None,
            "api_errors": {i: calls[i].get("code") for i in ids if i in calls and not calls[i]["ok"]},
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("batch")
    export.add_argument("number", type=int)
    export.add_argument("--catalog", type=Path)
    grade = commands.add_parser("score")
    grade.add_argument("choices", type=Path)
    grade.add_argument("--receipts", type=Path)
    args = parser.parse_args()
    if args.command == "batch":
        result = batch(args.number, load(args.catalog) if args.catalog else None)
    else:
        result = score(load(args.choices), load(args.receipts) if args.receipts else ())
    print(json.dumps(result, separators=(",", ":"), ensure_ascii=False))


if __name__ == "__main__":
    main()
