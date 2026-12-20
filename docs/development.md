# Development

**English** · [简体中文](development.zh-CN.md)

[Back to README](../README.md) · [Contributing](../CONTRIBUTING.md)

## Layout

| Path | What it is |
|---|---|
| `antigravity_local_mcp/` | The server package (standard library only). See [architecture](architecture.md) |
| `server.py` | Runs the package from the folder without installing it |
| `tests/` | The offline test suite, `tests/fake_agy.py` (simulated `agy acp`) and `tests/fake_agy_headless.py` (simulated headless mode and read-only commands) |
| `scripts/run_tests.py` | Runs the suite sequentially with a per-test watchdog and an isolated home folder |
| `scripts/benchmark_storage.py` | Measures [offline storage operations and crash recovery](#storage-benchmark) |
| `scripts/sdk_check.py` | Drives the server with the official MCP Python SDK |
| `scripts/release_check.py` | Builds and inspects the wheel and sdist, with optional installation checks |
| `scripts/release_smoke.py` | Checks the installed and source ZIP catalogs over stdio |
| `scripts/upgrade_check.py` | Upgrades a disposable v0.1.2 installation |
| `scripts/release_gate.py` | Records and verifies the six [tag-push results](#release-checklist) |
| `scripts/live_smoke.py` | Live checks against a real, signed-in `agy` |
| `.github/workflows/tests.yml` | CI on Ubuntu, Windows and macOS with Python 3.11 and 3.14 |

## Offline tests

```bash
python3 scripts/run_tests.py
```

The suite never starts the real `agy`, never touches `~/.gemini` and uses no quota. It sets `HOME`, `USERPROFILE`, `XDG_*`, `APPDATA`, `LOCALAPPDATA` and the temporary folder to a private folder for the run (under `.tmp/` in the checkout, or `AGY_MCP_TEST_TMP`). Run a subset by naming tests:

```bash
python3 scripts/run_tests.py tests.test_tasks tests.test_wire.WireTest
```

Tests that need a real Windows named pipe, Windows process groups or native Windows Git paths run only on Windows and are skipped elsewhere; CI runs them on `windows-latest`. Some tests bind a Unix socket and fail in sandboxes that forbid it.

### The simulated agy

`tests/fake_agy.py` speaks ACP like `agy` 1.5.13: the same capabilities (including the duplicated snake_case fields), chunked messages, Antigravity's `name`/`args` extensions on tool calls, `usage_update`, `session_info_update`, permission requests with `allow`/`deny` options, question forms, background activity after `end_turn`, the early `end_turn` of a steered prompt, `cancelled` after `session/cancel`, and the `-32000`/`-32602` errors. Its behaviour is chosen by `#fake:` markers in the prompt text (for example `#fake:permission`, `#fake:question`, `#fake:background`, `#fake:subagent`, `#fake:slow=5`, `#fake:crash`, `#fake:quota`) and by `FAKE_AGY_*` environment variables. Headless mode and the read-only commands are handled by `tests/fake_agy_headless.py`.

These shapes were recorded from real `agy` sessions on Linux. Four real headless runs of `agy` 1.5.13 (a plain reply, a JSON-schema answer, a denied command and a follow-up) are kept in `tests/fixtures/agy-1.5.13/`, with conversation IDs replaced and paths anonymized, and `tests/test_headless.py` replays them. When Antigravity changes its protocol, update the fakes and the recordings only after checking the new behaviour with the real `agy`.

### CLI compatibility checks

`tests/test_continuation.py` uses synthetic version reports to check which calls 0.2.0 accepts. These profiles exercise the bridge's version checks. Only 1.5.13 carries the `tested` label in the bridge, based on the recorded fixtures. See [validation status](#validation-status) for signed-in coverage by bridge version.

| Simulated `agy` version | ACP | New headless task | Headless `agy_send` with an existing ID |
|---|---|---|---|
| 1.4.9, 1.5.0-rc.1, unreadable or ambiguous version | Start refused | Start refused | Requires a verified stable version |
| 1.5.0, 1.5.13 | Start, resume and send pass. Replay warns about possible history truncation | Passes | `unsafe_headless_continuation` |
| 1.5.15, 1.5.16, 1.5.19 | Start, resume and send pass | Passes | `unsafe_headless_continuation` |
| 1.5.20-rc.1, 1.5.21-dev | Start, resume and send pass | Passes | `unsafe_headless_continuation` |
| Stable 1.5.20, 1.5.21 | No ACP handshake in this case | Passes | Same ID retained. The CLI rejects a missing ID without starting a new conversation |

An ordinary [local headless resume](tools.md#native-identity-and-history-replay) sends no prompt. A headless follow-up requires stable 1.5.20 or newer even after a history load. `tests/test_followup_timeout.py` also checks per-turn [print deadlines](usage.md#headless-print-deadlines), omission and ACP refusal.

## Storage benchmark

From the checkout root, substitute an existing private directory on the disk you want to test. The script creates disposable SQLite databases and synthetic tasks, simulates CLI settings checks and prints JSON. It never starts `agy`.

```bash
python3 scripts/benchmark_storage.py --tmpdir /path/to/private-test-directory
```

To compare a trusted source snapshot, add `--package /path/to/source/antigravity_local_mcp`. The script imports and runs code from that package directory.

These local Linux runs used Python 3.11.18 and 3.14.11 with SQLite 3.55.0. The task fixtures contained completed tasks with 4 KiB summaries and no active claims. Counts describe logical operations. Physical disk traffic and elapsed time depend on the host.

| Operation | v0.1.2 | 0.2.0 candidate |
|---|---:|---:|
| Unrelated tasks decoded per folder admission check with 1,000 tasks | 1,000 | 0 |
| Unrelated tasks decoded per folder admission check with 10,000 tasks | 10,000 | 0 |
| SQL `SELECT` statements for one global `agy_events` poll with `view: "outcome"`, `wait_seconds: 0` and 50 snapshots at either size | 53 | 4 |
| Stream bytes read for two 65,536-character pages of a 4 MiB ASCII artifact | 8,388,608 | 4,259,840 |
| Stream bytes read for three one-character pages of a 2 MiB ASCII artifact | 6,291,456 | 2,105,344 |

The byte totals include the [first full verification](architecture.md#artifact-verification). The script also checks returned snapshots, folder blockers and exact reassembly of multi-byte UTF-8 and base64 pages.

**Journal experiment.** For a 1 MiB ASCII answer in 64 chunks of 16 KiB, both versions serialized the growing `final_message` field on every flush, totaling 34,078,720 bytes of input to serialization. An experimental writer appended chunks and saved a checkpoint every 16 chunks. With either layout, reopening the database after the writer exited during the next uncommitted flush recovered the committed text, events, task revision and claim.

The prototype serialized less text but took longer in some runs. The experiment covered only one ASCII message per turn. The candidate keeps the current journal layout pending stronger evidence that a migration is worthwhile.

## Audit baseline and blind catalog trial

`tests/fixtures/audit_baseline/` pins the `v0.1.2` (`83c901e`) wire, routing, and 23-tool catalog baseline. Run `python3 scripts/run_tests.py` for the isolated regression suite, and run [the official MCP SDK check](#the-official-mcp-sdk-check) after wire changes.

- `tests/test_audit_cleanup.py`, `tests/test_audit_delivery.py`, and `tests/test_audit_lifecycle.py` are the three `repair_contract` suites (21 tests), covering cleanup, delivery, and in-process lifecycle fault injection (`tests/fixtures/audit_lifecycle/fault_peer.py`).
- `tests/test_catalog_baseline.py` checks the captured `agy` 1.5.13 status data. `tests/test_catalog_wire.py` exercises stdio on all four revisions, including alias spellings, rejected arguments and the version 1 result envelope.
- `tests/test_tool_shapes.py` checks accepted and rejected inputs and required success fields. `tests/test_discovery.py` checks that scoped reads preserve SQLite registrations and aliases. A separate compatibility comparison covered 13,056 input combinations.
- `tests/test_catalog_guidance.py` uses synthetic questions and permissions to check that the bridge accepts requests for the parent session and rejects unverified foreign session IDs. The historical live checks did not establish how a native child identifies itself.

### Catalog size

The limit is **strictly below 40,000 bytes** for the compact UTF-8 `tools/list` result (`{"tools":[...]}`). Measure with unescaped Unicode and no extra whitespace. Exclude the JSON-RPC frame and initialization instructions. The pinned modern array alone was 36,770 bytes.

| Negotiated MCP revisions | v0.1.2 bytes | 0.2.0 candidate bytes |
|---|---:|---:|
| `2024-11-05`, `2025-03-26` | 21,013 | 21,817 |
| `2025-06-18`, `2025-11-25` (include output schemas) | 36,780 | 39,958 |

### Comparing tool choices

The trial compared both `2025-11-25` catalogs on the same 34 requests from `routing.json`. Readers saw identical task contexts, settings and shuffled tool order.

| Catalog | Canonical first choices | Held-out first choices | Mutating choices on reads | Simulated calls returning `ok: true` |
|---|---:|---:|---:|---:|
| v0.1.2 | 26/26 | 8/8 | 0/22 | 34/34 |
| 0.2.0 candidate | 26/26 | 8/8 | 0/22 | 34/34 |

Neither run had a first-choice error, so the trial shows no measured improvement on these requests. The replay used no live account or human grant. A successful simulated call included a dismissed review form with `answered: false`.

The [official Glama inspection](#glama-inspection) is a separate, pending check.

From the checkout root, capture the stdio catalogs and generate four matched batches per catalog. The capture uses a fresh simulated environment per revision. It writes the `2025-11-25` instructions and tools to `candidate.json` and prints revision sizes and SHA-256 fingerprints. Each `catalog_sha256` covers the compact, recursively key-sorted tool array. `candidate_sha256` covers the exact candidate file.

```bash
python3 -m tests.catalog_capture candidate.json > revisions.json
for n in 1 2 3 4
do
    python3 -m tests.catalog_trial batch "$n" > "baseline-$n.json"
    python3 -m tests.catalog_trial batch "$n" --catalog candidate.json > "candidate-$n.json"
done
```

Give only one exported batch to each fresh independent reader (`gpt-6.3-astra`, reasoning effort `max`). Keep the model, settings, request contexts and shuffled order identical across catalogs. Take the first JSON array without feedback or retries. Combine the four arrays per catalog into `baseline-choices.json` and `candidate-choices.json`, each with 34 objects containing `id`, `name` and `arguments`.

```bash
for catalog in baseline candidate
do
    python3 -m tests.catalog_invocations "$catalog-choices.json" > "$catalog-receipts.json"
    python3 -m tests.catalog_trial score "$catalog-choices.json" --receipts "$catalog-receipts.json"
done
```

`catalog_trial` scores first tool names, confusions and mutating choices without executing calls. It counts discovery by `workdir` conservatively because v0.1.2 could register a project. The SQLite tests check the candidate's [discovery behavior](tools.md#discovering-a-folder) directly.

`catalog_invocations` tests allowed arguments against isolated fixtures in the **current checkout** for both catalogs. It sets a temporary home and Windows user profile before fixture setup, then uses a synthetic 1.5.21 version probe and the recorded 1.5.13 ACP handshake. Check rejected inputs and call failures separately. To replay the saved v0.1.2 choices without new readers, run `python3 -m tests.catalog_invocations --baseline > replay.json`.

## The official MCP SDK check

```bash
python3 -m pip install mcp==1.26.0
python3 scripts/sdk_check.py
```

The check starts `server.py serve` with simulated `agy` in a temporary state folder and negotiates `2025-11-25`. It uses `jsonschema` Draft 2020-12 to check all 23 input and output schemas, including rejection of bare success envelopes. It verifies text and structured results for successes and errors across 148 schema, selector, action and alias calls plus a task lifecycle. Without the SDK it exits with code 2 (`--allow-missing-sdk` turns that into a skip).

## Release check

Run these commands from the root of a clean, committed checkout in an activated development environment. The ZIP command writes `source.zip` from `HEAD`. Choose a different output path in both commands if you need to keep an existing ZIP.

```bash
python3 -m pip install "setuptools>=77.0.3" wheel build
python3 scripts/release_check.py --require-build --require-install
git --no-replace-objects -c core.autocrlf=false -c core.eol=lf archive --format=zip --prefix=antigravity-mcp/ --output=source.zip HEAD
python3 scripts/release_smoke.py --source-zip source.zip
python3 scripts/upgrade_check.py
```

The upgrade requires local Git history for v0.1.2 (`83c901e9641b27ab2b469aefc6d6e1947a98ac91`). Without that history, supply a trusted source ZIP of that commit with `python3 scripts/upgrade_check.py --previous-zip /path/to/v0.1.2.zip`. The script checks the pinned build inputs before use.

- **Build and install.** `release_check.py` copies only declared inputs to a fresh tree and builds without fetching dependencies. It verifies exact file lists, metadata, source bytes and the wheel's `RECORD` hashes and sizes. It installs the wheel in a temporary environment, checks `antigravity-local-mcp --version` and tests review and stop instructions through both the console command and `python -m antigravity_local_mcp`.
- **Run from source.** `release_smoke.py` validates the Git ZIP against checkout inputs, extracts the launcher and required source files, then runs `server.py serve`. This checks the source download path separately from the Python source distribution (sdist).
- **Upgrade in place.** `upgrade_check.py` builds both wheels, installs v0.1.2, backs up stopped schema 3 state and upgrades to 0.2.0. With a simulated 1.5.13 CLI, it checks schema 6, project registration, a synthetic historical alias, project/task/turn/session IDs, denial and result receipts, operation replay and conflicts. It expects one prompt and one load of the original session across the whole exercise. SQLite checks run on both the backup and the migrated state.

The installed wheel, extracted source and upgraded wheel each start from an unrelated working directory. Real stdio clients send `initialize` and `tools/list` for [all four revisions](#catalog-size) and compare the server identity, instructions, capabilities and 23 definitions with the checkout. No signed-in CLI is involved.

For 0.2.0, both Python archives contain 47 runtime modules and zero tests. The wheel has 53 files and the sdist has 54 regular files. Keep `py-modules` in `pyproject.toml` and `MANIFEST.in` in sync. Use a fresh extraction for `python3 -m pip install .` or a direct wheel build (`python3 -m build --wheel`). Setuptools can reuse stale `build/` or `*.egg-info/` files in an existing tree.

## Live checks with a real agy

`scripts/live_smoke.py` drives a throw-away broker against the real `agy` on `PATH`. **It spends your Antigravity quota** and needs a signed-in `agy`. It is never run in CI.

```bash
python3 scripts/live_smoke.py --model gemini-3.8-flash --effort low
python3 scripts/live_smoke.py --only start question worktree
python3 scripts/live_smoke.py --dry-run          # the same checks against the simulation
```

| Option | Meaning |
|---|---|
| `--agy PATH` | The `agy` to test (default: the one on `PATH`) |
| `--model`, `--effort` | Model and thinking level for every turn (default `gemini-3.8-flash`, `low`) |
| `--only`, `--skip` | Select checks: `status`, `models`, `usage`, `skills`, `start`, `follow-up`, `permission-denied`, `approval-relay`, `terminal-review`, `question`, `steering`, `interrupt`, `close-resume`, `restart-resume`, `sessions`, `headless`, `worktree` |
| `--json-out FILE` | Evidence file (default `live-smoke.json`) |
| `--dry-run` | Use the simulated `agy` and an isolated home folder |

The script uses a temporary project and state folder, caps the run at 12 model turns, records the remaining quota before and after (unless `usage` is skipped), and enables `approval_relay` only in its own temporary configuration to approve one harmless `echo`. It never passes `--dangerously-skip-permissions` and never signs in or out.

## Validation status

### 0.2.0 candidate

All six matrix jobs in [GitHub Actions run 50513777080](https://github.com/houyhlouis/antigravity-mcp/actions/runs/50513777080) passed on branch commit `40c920824cca3d5c34435d5036675691fe0b504d`. The tests used the real operating systems and a simulated `agy`. Counts include skips and apply to **each** Python version. Every run had zero failures and zero errors.

| Environment | CPython versions | Offline tests | Skipped |
|---|---|---:|---:|
| Local Ubuntu 26.04.1 x86-64 | 3.11.18 and 3.14.11 | 541 | 10 |
| GitHub Actions `ubuntu-latest` | 3.11.18 and 3.14.11 | 541 | 10 |
| GitHub Actions `windows-latest` | 3.11.9 and 3.14.11 | 541 | 15 |
| GitHub Actions `macos-latest` | 3.11.9 and 3.14.11 | 541 | 12 |

The local and hosted checks passed SDK interoperability, both installed entry points, archive validation, wheel and source ZIP stdio, and the disposable v0.1.2 upgrade. On each local Python version, SDK 1.26.0 passed 15 checks including the 148-call comparison. The separate `live_smoke.py --dry-run` passed all 18 simulated checks.

For MCP `2025-11-25` at this commit, the 23-tool array has SHA-256 `0226b3eac24d2a44c8ad783751bec20220bd02ea9067dfd20272012cd0e21f3f`. Hash the array in emitted order as compact UTF-8 JSON with recursively sorted object keys and unescaped Unicode. The [wrapper size](#catalog-size) includes the surrounding `{"tools":...}` object.

The branch push skipped `release-ready`, which runs only on tag pushes. The 0.2.0 candidate is unreleased. A signed-in smoke test and a matching registry inspection are still pending.

### Earlier versions

| What | Where | Result |
|---|---|---|
| Offline suite, Python 3.11.18 and 3.14.4, 0.1.0 | Linux (Ubuntu 26.04) | 235 tests each, 0 failures, 10 Windows-only skips |
| Official MCP SDK 1.26.0 check, release check, 0.1.0 and 0.1.1 | Linux | Passed (13 of 13 SDK checks) |
| Static check of the Windows and macOS code paths (`mypy --platform win32` / `darwin`, errors that appear only on those platforms) | Linux | None on macOS; two typing false positives on Windows |
| Live checks with `agy` 1.5.13 (`scripts/live_smoke.py`), 0.1.0 | Linux | 18 of 18 passed, 3.1 % of a free-tier weekly Gemini quota; 0.1.1: `status` and `start` passed |
| Offline suite, SDK check and release check on macOS (Python 3.11, 3.14) | GitHub Actions, 0.1.0 | Passed (235 tests) |
| Offline suite on Windows (Python 3.11, 3.14) | GitHub Actions, 0.1.0 | Failed: worktree permissions on Python 3.11 and three test fixtures; fixed in 0.1.1 |
| Offline suite, Python 3.11.18 and 3.14.4, 0.1.1 | Linux | 239 tests each, 0 failures, 10 Windows-only skips |
| Offline suite on Windows, 0.1.1 | GitHub Actions | Runs on every push |
| Offline suite, Python 3.11.18 and 3.14.4, 0.1.2 | Linux (Ubuntu 26.04) | 263 tests each, 0 failures, 10 Windows-only skips |
| Official MCP SDK 1.26.0 check, release check (`0.1.2`), `live_smoke.py --dry-run`, 0.1.2 | Linux (Ubuntu 26.04) | SDK check 13 of 13, wheel/sdist/installed command passed, dry run 18 of 18 |
| Static check of the Windows and macOS code paths (`mypy --platform win32` / `darwin`), 0.1.2 | Linux (Ubuntu 26.04) | None on macOS; the same two typing false positives on Windows |
| Live check with `agy` 1.5.16 (`scripts/live_smoke.py --only status usage start close-resume headless`, `gemini-3.8-flash`, `low`), 0.1.2 | Linux (Ubuntu 26.04) | 6 of 6 passed (`status`, `usage`, `start`, `close-resume`, `headless-schema`, `headless-denied`), about 0.04 % of the weekly Gemini quota |
| Offline suite, SDK check and release check on Windows and macOS (Python 3.11, 3.14), 0.1.2 | GitHub Actions | Six CI jobs after the push |
| Live use on Windows and macOS | — | Not yet verified |

## Release checklist

1. Match the version in `pyproject.toml` and `antigravity_local_mcp/__init__.py`. Check the README, `--version`, `bridge_version` and [changelog](../CHANGELOG.md) against it.
2. Run the [offline suite](#offline-tests), [official SDK check](#the-official-mcp-sdk-check), [release checks](#release-check) and `python3 scripts/live_smoke.py --dry-run` on Python 3.11 and 3.14.
3. With the account holder's permission, run [the signed-in smoke test](#live-checks-with-a-real-agy) against the current CLI. Record OS, bridge and CLI versions, checks, results and quota used in the changelog.
4. Wait for all six branch jobs to pass. After merging, check out the intended release commit, record the full SHA with `git rev-parse --verify HEAD` and [capture its catalog](#comparing-tool-choices). Push the exact tag `vX.Y.Z` for that commit, matching the package version.
5. **Wait for all six jobs on the tag push and a successful `release-ready` job.** Look for `"ready": true` in the job summary. Branch, pull request and manual workflow runs cannot provide this evidence. If retrying, choose **Re-run all jobs**. Missing, failed, skipped, cancelled or mixed-attempt results cannot establish readiness.
6. Verify that the summary and all six receipts identify the same repository, workflow, run ID and attempt, tag, full SHA, `antigravity-local-mcp` version, MCP `2025-11-25` and `catalog_sha256`. The workflow SHA, checked-out `HEAD` and commit behind the tag must match the push SHA. Compare the fingerprint with the one captured for that commit.
7. Recheck the tag's target on GitHub against the full SHA immediately before publishing. Only then should a maintainer publish the GitHub release with its changelog section. The [read-only workflow](../.github/workflows/tests.yml) neither publishes nor blocks manual publication in GitHub's UI. The project does not publish on PyPI.

## Glama inspection

The recorded [Glama baseline](https://glama.ai/mcp/servers/houyhlouis/antigravity-mcp/schema) is **3.0/5.0**. The TDQS goal remains open until a successful inspection of the intended release shows an official overall score **strictly above 3.0/5.0**. An unchanged 3.0 falls short even if the letter grade changes. The local tool-choice trial and GitHub checks cannot certify a registry result.

After publication, link the inspection and record its time, release version, build identity, commit and negotiated MCP revision. Match the inspected definitions to the captured catalog. Compare changed fields and per-tool hashes separately from the local whole-array fingerprint. If the build is stale or its identity cannot be verified, keep the result pending.

Record before-and-after scores for all 23 tools, the four coherence scores (Disambiguation, Naming Consistency, Tool Count and Completeness) and the official overall value. Check the lowest-scoring tools, especially `agy_history`, `agy_status` and `agy_requests`. If results are unchanged, check evaluator version, individual tool and coherence refresh times and rounding before revising definitions.
