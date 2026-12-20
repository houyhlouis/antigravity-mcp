# Tool reference

**English** · [简体中文](tools.zh-CN.md)

[Back to README](../README.md) · [Usage guide](usage.md)

The server exposes 23 tools. Arguments are JSON objects and unknown fields are rejected. Results are JSON text and, on MCP 2025-06-18 and newer, also `structuredContent` with a published output schema. There is deliberately no tool for arbitrary shell commands, file access, global settings changes, sign-in or raw ACP calls.

For new work, call `agy_start`, poll `agy_events` with its `task_id` and read `agy_get` with `view: "result"` when the turn ends. If a question or permission comes up, open the full request with `agy_requests`. See [which tool to use](usage.md#choosing-a-tool) for existing work.

- [Results and errors](#results-and-errors)
- [Two kinds of `request_id`](#two-kinds-of-request_id)
- [Annotations and input schemas](#annotations-and-input-schemas)
- [Status, projects and the account](#status-projects-and-the-account)
- [Tasks](#tasks)
- [Progress, results and history](#progress-results-and-history)
- [Questions and approvals](#questions-and-approvals)
- [Session controls](#session-controls)
- [Worktrees and diffs](#worktrees-and-diffs)
- [Folder reservations](#folder-reservations)
- [Limits](#limits)
- [Calling tools from the command line](#calling-tools-from-the-command-line)

## Results and errors

Every successful result has `"ok": true` and `"result_version": 1`. `ok` describes the call. Reading a task whose turn failed is a successful call with `status: "failed"`.

All 23 output schemas reject a bare `{"ok": true, "result_version": 1}`. Each success must include data for one of the tool's result types. For example, `agy_history` returns `turns` and `has_more` even for an empty page. An ordinary `agy_start` returns `task_id` and `status`. Replaying that start after [forgetting the task](#forgetting-a-task) returns `task_id` and `forgotten: true`. Allow additional fields on both successes and errors.

A failed tool call sets `isError: true` and returns a structured error like this one.

```json
{"ok": false, "result_version": 1,
 "error": {"code": "workspace_busy", "message": "...", "retryable": false, "uncertain": false,
           "next_steps": ["Wait for the task, use agy_close, or select a separate worktree."],
           "ids": {"blocking_task_id": "TASK"}}}
```

| Field | Meaning |
|---|---|
| `code` | Stable name of the failure. Decide from the code, never from the message |
| `message` | For people; wording may change |
| `retryable` | `true` only when repeating the identical call is safe and may succeed |
| `uncertain` | `true` when the action may or may not have happened. Inspect before doing anything else |
| `next_steps` | Short suggestions |
| `ids` | The IDs the error is about |

Some errors add fields, for example `native_code` (Antigravity's JSON-RPC code), `claims` or `available_modes`. Results whose text was redacted carry `"redacted": true`.

### Stdio batches

Send `initialize` on its own. Only a client that negotiates MCP `2025-03-26` can then send a nonempty JSON-RPC batch on one line. Send `notifications/initialized` before using tools. An empty array or a batch on any other revision returns one `-32600` error with `id: null`.

The adapter checks each item and groups replies in an array. Match them by JSON-RPC `id`. Duplicate active IDs are rejected, malformed items get individual errors and notifications get no reply. A notifications-only batch produces no output. Cancelling a pending poll can omit its reply. March tool results still use JSON in `content[0].text`. Only `2025-06-18` and `2025-11-25` also return `structuredContent`.

### Error codes

| Code | Meaning | What to do |
|---|---|---|
| `invalid_arguments` | An argument is missing, unknown, out of range or does not fit the action | Correct the call |
| `invalid_response` | Invalid pending answer, inconsistent native settings or unverified conversation ID | Check the request's options, [settings receipt](#acp-settings) or [conversation identity](#native-identity-and-history-replay) |
| `not_found` | Unknown task, request, project, worktree or artifact | Refresh with `agy_list`, `agy_requests`, `agy_projects` |
| `operation_conflict` | The `request_id` was already used with different arguments | Use a new key for new work |
| `result_too_large` | The page or patch does not fit in one result | Ask for a smaller page |
| `state_conflict` | The task's state does not allow the action | Read the task with `agy_get` |
| `stale_turn` | `expected_turn_id` is not the current turn | Refresh with `agy_get` |
| `stale_request` | The request was already answered, cancelled or expired | Refresh with `agy_requests` |
| `human_review_required` | Only a person may approve, or the client cannot show the form | Use `agy_review_request` or show the user the [terminal command](#human-review) in `error.next_steps` |
| `workspace_busy` | Another task reserves an overlapping folder | See [Folder reservations](#folder-reservations) |
| `too_many_tasks` | The live-session limit is reached | Close a task |
| `operation_uncertain` | The operation is in progress or its outcome is unknown | Inspect the task and events. Never substitute a fresh key to repeat the operation |
| `native_timeout` | `agy` did not answer in time | Inspect the task |
| `transport_unavailable` | Contact with the broker or `agy` failed, or local cleanup is unconfirmed | Check `uncertain`, `ids` and `next_steps`. Distinguish [lost broker replies](#lost-broker-replies) from [pending cleanup](#session-controls) |
| `internal_error` | Unexpected failure | Inspect before repeating; see `broker.log` |
| `native_rejected` | Antigravity refused the request (for example an unavailable mode) | Read the message |
| `optional_capability_unavailable` | The installed `agy` lacks a needed feature | Update `agy` or use another tool |
| `not_signed_in` | `agy` is not signed in for this OS account | Sign in with `agy` in a terminal |
| `quota_exhausted` | The account's quota for this model group is used up | Wait for the reset (`agy_usage`); never retry in a loop |
| `rate_limited` | Antigravity asked to slow down | Wait |
| `agent_refused` | The model refused the turn | Rephrase |
| `turn_truncated` | The turn reached a token or step limit | Send a follow-up |
| `turn_timeout` | `agy` reported a headless print timeout | [Inspect the failed turn and its result artifact](troubleshooting.md#headless-print-timeouts) before sending more work |
| `agy_not_found`, `agy_unsupported` | `agy` is missing, its version is unrecognized or below 1.5.0, or ACP is incompatible | See [troubleshooting](troubleshooting.md) |
| `unsafe_headless_continuation` | The bridge cannot confirm the missing-ID fix for `--conversation`. No prompt was sent | Upgrade to stable `agy` 1.5.20 or newer and check `agy_status` |
| `broker_identity_mismatch` | A broker from another version or configuration runs | Check the endpoint and [stop the old broker with its original configuration](installation.md#updating) |
| `state_newer_schema`, `state_invalid` | The database requires a newer broker, stored state is inconsistent or an artifact failed verification | Preserve the state folder and [check the error](troubleshooting.md#after-a-restart) |
| `git_unavailable`, `worktree_refused` | Git missing or too old; unsafe repository or unsaved work | See [Worktrees](#worktrees-and-diffs) |
| `bridge_error` | Any other refusal | Read the message |

## Two kinds of `request_id`

| Where | Meaning |
|---|---|
| Keyed operations (`agy_start`, `agy_send`, `agy_interrupt`, `agy_settings`, `agy_resume`, `agy_close`, `agy_sessions import`, `agy_worktrees create/cleanup`) | An **operation key** you choose (alias `operation_id`). An identical call with a recorded key returns the saved result, error or `operation_uncertain`. [Forgetting a task](#forgetting-a-task) replaces its receipts. Changing the call under that key gives `operation_conflict` |
| `agy_respond`, `agy_review_request` | The **pending request ID** of a question or permission from `agy_requests` or `agy_events` (alias `pending_request_id`) |

Supply either spelling or both with the same value. The same rule applies to `after` and its alias `cursor` on `agy_events`. Conflicting values give `invalid_arguments`.

### Lost broker replies

On both Unix sockets and Windows named pipes, a connection refusal before the first write gives `transport_unavailable` with `uncertain: false`. Once a write is attempted, a missing or unreadable reply to a mutation gives `uncertain: true`. A complete broker response, including an error, takes precedence even if the connection then drops.

- Read `error.next_steps` and `error.ids` for known IDs such as `operation_id`, `task_id`, `project_id`, `plan_id` or `session_id`. Find the task with `agy_list` if needed and inspect `agy_get` and `agy_events`. For project or worktree changes, check the registration and checkout.
- If repeating a keyed call, use **the original key and identical arguments**. If it never reached the broker, this can be the first execution.
- After an unacknowledged answer, look for the `pending_request_id` in `agy_requests` (page if needed) and check `agy_events` for `request_resolved` before answering again. A repeat answer can return `stale_request`.
- Reads, including `agy_events` long polls, stay `uncertain: false`. Repeat a poll with the same cursor and filters.

## Annotations and input schemas

Every tool in `tools/list` publishes MCP hint annotations:

| Tools | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` |
|---|---|---|---|---|
| `agy_start`, `agy_send` | `false` | `true` | `true` | `true` |
| `agy_respond`, `agy_review_request` | `false` | `true` | `false` | `true` |
| `agy_close` | `false` | `true` | `true` | `false` |
| `agy_worktrees` | `false` | `true` | `false` | `false` |
| `agy_projects`, `agy_interrupt`, `agy_settings` | `false` | `false` | `true` | `false` |
| `agy_resume` | `false` | `false` | `true` | `true` |
| `agy_sessions` | `false` | `false` | `false` | `true` |
| `agy_models`, `agy_agents`, `agy_usage`, `agy_skills` | `true` | `false` | `true` | `true` |
| `agy_status`, `agy_capabilities`, `agy_events`, `agy_get`, `agy_list`, `agy_requests`, `agy_history`, `agy_diff` | `true` | `false` | `true` | `false` |

In MCP, `destructiveHint: false` means only additive changes. Starting or continuing a coding task (`agy_start`, `agy_send`) can modify or delete files and run commands, `agy_respond` and `agy_review_request` can forward an approval of such an action, `agy_close` stops owned processes or (`forget`) deletes the local task record, and `agy_worktrees` (`cleanup`) removes a worktree and branch. `agy_settings` (replaces stored `mode`, `model` or `effort`) and `agy_resume` (reconciles and reopens without resending a prompt) stay non-destructive. Hints are information for clients; Antigravity's permission rules and the server's human-review rules still decide what may run.

Some clients flatten input schemas and hide nested conditions. The catalog keeps argument names and types in a single `properties` object. Each input has at most one top-level `oneOf` or `anyOf` choice, with only `required` fields in its alternatives. For example, `agy_start` takes exactly one workspace selector. Its operation key is still required even if the client shows only the workspace choice.

The catalog and server share the rules under `allOf`. If your client hides them, use the argument tables below.

- Selectors and action fields must fit the call. For example, `agy_projects` accepts paging only for `list`. A worktree `create` requires both `plan_id` and an operation key. Session `list` excludes import fields.
- In `agy_get`, only `result` accepts `turn_id`. Only `artifact` accepts paging and requires `artifact_id`.
- Images require ACP. A headless start with images fails before project registration or worktree creation. Steering requires `expected_turn_id` and excludes both `output_schema` and `timeout_seconds`.
- `agy_settings` requires at least one setting. `agy_start`, `agy_send` and `agy_settings` publish the [mode and effort choices](#tasks) as enums. Model IDs are strings because the CLI supplies them.

The server also checks [alias agreement](#two-kinds-of-request_id), prompt length in UTF-8 bytes, the task's engine, native offers, session identity and whether a turn or request is still active. Tool schema rules do not expand the [forms](#human-review) the bridge can answer.

The `instructions` field in the MCP `initialize` result reads as follows.

> Delegate new work with agy_start. Watch its task_id with agy_events until the turn ends, then read agy_get(view=result). A successful read (ok=true) can reveal a failed or unknown turn. Check status, stop_reason, evidence_complete, denied_actions and errors. Choose a fresh request_id (alias operation_id) per keyed operation. Reuse it only for the identical call. If delivery is uncertain, inspect agy_get before sending more work. For agy_respond and agy_review_request, use the pending request_id (alias pending_request_id) from agy_requests or agy_events. Route human approvals to agy_review_request. Aliases must match when supplied together. Use absolute paths. Starting or importing by workdir registers it. Omitted mode, model and effort follow CLI defaults at launch. Headless follow-ups require stable agy 1.5.20 or later. sandbox=true requests native sandboxing. The bridge cannot verify containment. Attach only project files. context_files must be UTF-8. Images require ACP and share its 8 MiB encoded prompt limit with text and context. Artifacts, patches and structured output may contain unredacted data.

## Status, projects and the account

| Tool | Required | Optional | Returns |
|---|---|---|---|
| `agy_status` | — | `requests_cursor` (0), `requests_limit` (50) | `agy` path, versions, `compatibility` (`tested`/`untested`/`unsupported`), ACP availability and flags, sign-in evidence, latest session tier, broker, live sessions and limit, `approval_relay`, `worktrees`, [pending request summaries and journal cursor](#reading-status-and-doctor) |
| `agy_projects` | `path` for `select`/`create` | `action` (`list`), `offset` (0) and `limit` (100) for `list` only | Registered projects by path and `has_more`, or the selected/created folder with its `project_id`. `create` makes missing folders without running `git init` |
| `agy_models` | — | `refresh` | Models from `agy models` (`id`, `name`) and the current default model and thinking level. A listed model may still be unavailable to your account |
| `agy_agents` | — | `workdir` or `project_id` (at most one) | Configured agents for `agy_start` from `agy agents`, including the workspace's `.agents/agents/`. Without a selector the CLI runs in the broker's scratch folder |
| `agy_skills` | exactly one of `workdir`, `project_id` | — | Skills available in that folder (from `agy -p /skills`) |
| `agy_usage` | — | `refresh` | Quota groups and buckets (`remaining_fraction`, `reset_time`) from `agy -p /usage`. If `/credits` fails separately, check `credits_error` alongside `credits: null` |
| `agy_capabilities` | `task_id` | — | The task's last known settings, `available_modes`, `available_models`, `config_options`, `available_commands`, prompt and session capabilities, tier |

Use `agy_models` before launch. For an existing task, pass the `task_id` from `agy_start` or `agy_list` to `agy_capabilities` to see its last recorded offers. To change a setting, use [`agy_settings`](#acp-settings).

The broker caches usage and credits for 60 seconds, models and defaults for 10 minutes and sign-in evidence for 5 minutes. Use `refresh: true` on `agy_usage` or `agy_models` to clear that query's cache and ask again. A balance cannot guarantee that a turn will run. Replacing the executable invalidates cached version, ACP flag and account data. The `tested` label refers to recorded 1.5.13 fixtures.

### Discovering a folder

`agy_agents`, `agy_skills` and the `list` action of `agy_sessions` can query an absolute `workdir` without registering it. They also accept an existing `project_id`, including a historical alias. These reads still check folder access and conflicting checkout identities. They leave project registrations and aliases unchanged, even when the native query fails.

To get a reusable `project_id`, use `agy_projects` with `action: "select"` for an existing folder or `"create"` for a missing one. Starting a task or importing a session by `workdir` also registers the folder.

### Reading status and doctor

Use `agy_status` for broker capacity and CLI readiness. The broker probes `agy --version` and `agy acp --help` and checks sign-in with `agy -p /model`. A missing executable fails the call with `agy_not_found`.

While `requests_has_more` is true, pass the returned `requests_cursor` to `agy_status` for summaries after that position. The separate `cursor` is the current journal position. Read full prompts with [`agy_requests`](#questions-and-approvals) before answering.

- `bridge_version` identifies the server and `agy_version` identifies Antigravity CLI. The legacy `version` matches `agy_version` after a completed probe, even when the version is unrecognized (`null`). If `doctor` fails before the probe completes, `version` retains the bridge version.
- `installation_ready` checks the CLI version and ACP availability. Check `signed_in` separately. A successful `agy -p /model` check gives `true`, a known sign-out gives `false` and an inconclusive check gives `null`. Read `sign_in_reason`. Even with `ok: true`, `agy_status` can report unknown sign-in.
- After the probe, `doctor` lists `not_signed_in` for `false` or `sign_in_unknown` for `null` in `findings`. A degraded report has `ok: false` and exit status 1. An earlier failure such as `agy_not_found` has its own finding.

Each running stdio adapter keeps its loaded fingerprint and endpoint. Follow the [update procedure](installation.md#updating) before editing the configuration or changing `state_dir`. A new directory does not transfer the database.

## Tasks

| Tool | Required | Optional (default) | What it does |
|---|---|---|---|
| `agy_start` | `prompt`, `request_id`, exactly one of `workdir`, `project_id`, `worktree` | `name`, `engine` (`acp`), `model`, `effort`, `mode`, `agent`, `add_dirs` (≤ 8), `sandbox` (`false`), `context_files`, `images`, `output_schema` (headless), `timeout_seconds` (headless, ≥ 1) | Creates a task and starts its first turn. Returns within about 20 seconds with `task_id`, `status`, `session_id` and `turn_id` (or `starting` if `agy` is still starting) |
| `agy_send` | `task_id`, `prompt`, `request_id` | `steer` (`false`), `expected_turn_id` (required with `steer: true`), `model`, `effort`, `mode`, `context_files`, `images`, `output_schema` (headless), `timeout_seconds` (headless, ≥ 1) | Starts a follow-up once the turn settles and pending requests clear. Only ACP accepts steering during a running turn. Can reopen a `closed` task. [Headless continuation](#native-identity-and-history-replay) requires stable `agy` 1.5.20 or newer |
| `agy_interrupt` | `task_id`, `expected_turn_id`, `request_id` | — | Starts cancellation of the running turn and cancels open requests. Edits and completed commands remain. Poll `agy_events` for terminal status. Use `agy_close` to stop background work |
| `agy_list` | — | `offset` (0), `limit` (50), `include_archived` (`false`) | Compact local tasks, newest first. Skip `offset` tasks to find an older `task_id`. For native conversations use [`agy_sessions`](#session-controls) |

| Argument | Meaning |
|---|---|
| `worktree` | Requires `name` and exactly one of `repo` (`"/abs/path"`) or `project_id`, plus optional `base` (`HEAD`): creates a Git worktree first and starts the task in it (see [Worktrees](#worktrees-and-diffs)) |
| `engine` | `acp` (default): a long-running `agy acp` session with approvals, questions and steering. `headless`: one `agy -p` run per turn, with `output_schema` and `timeout_seconds`, no approvals (Antigravity denies what would need one) and no steering |
| `mode` | `default`, `accept-edits`, `plan` or `auto`, subject to the task's offers and [mode confirmation](#acp-settings) |
| `model`, `effort` | Discover model IDs with `agy_models`. Choose an offered thinking level (`low`, `medium`, `high`, `xhigh` or `max`). Check `agy_capabilities` for an existing ACP task |
| `agent`, `add_dirs`, `sandbox` | Antigravity's documented `--agent`, `--add-dir` and `--sandbox` options. `add_dirs` are reserved like the main folder |
| `context_files` | Up to 20 UTF-8 files inside the project (256 KiB each, 1 MiB in total), sent as embedded resources in ACP or inline text in headless mode |
| `images` | Up to 10 PNG, JPEG, WebP or GIF files inside the project, about 6 MiB raw in total (the encoded prompt must fit 8 MiB). ACP engine only |
| `timeout_seconds` | Optional integer of at least 1 second on headless `agy_start` and `agy_send`. The bridge passes `--print-timeout` to `agy` for [this turn only](usage.md#headless-print-deadlines). Omission sends no flag, even after a turn with a deadline |

Choose `engine: "headless"` on `agy_start`. `agy_send` uses the task's engine. On ACP, the bridge rejects `timeout_seconds` with `invalid_arguments` before reopening a session, applying settings or dispatching a prompt.

The [operation key](#two-kinds-of-request_id) covers the timeout. Repeating a successful call with the same key and identical arguments returns the saved receipt without resending the prompt. Adding, changing or dropping `timeout_seconds` under that key gives `operation_conflict`.

## Progress, results and history

| Tool | Required | Optional (default) | Returns |
|---|---|---|---|
| `agy_events` | — | `task_id` or nonempty `task_ids` (≤ 50), `after`/`cursor` (0), `limit` (100), `wait_seconds` (0, ≤ 25), `view` (`default`, `compact`, `outcome`), `include_thoughts` (`false`) | Waits for matching journal events. Returns [three independent pages](#events) of events, current task states and pending request summaries |
| `agy_get` | `task_id` | `view` (`default`, `compact`, `result`, `artifact`), `turn_id` (`result` only), `artifact_id` (required for `artifact`, only there), `offset` and `limit` (`artifact` only) | Current task record by default, a shorter snapshot with `compact`, one turn's evidence with `result` or a page of stored content with `artifact` |
| `agy_history` | `task_id` | `offset` (0), `limit` (20) | Turn summaries, newest first, with `turn_id`, prompt and answer previews, times, stop reason, file and command counts, usage and a page-level `has_more` |

To inspect an earlier turn, use the `task_id` from `agy_start` or `agy_list`. In `agy_history`, `offset` skips turns from the newest. While `has_more` is true, advance it by the number of turns returned. Pass the chosen `turn_id` to `agy_get` with the same `task_id` and `view: "result"`.

### Events

`agy_events` without a task selector reads across all tasks. Its `limit` applies to journal entries. **`has_more: false` means only that the journal is caught up** for this selection and filter.

| Global result | What it covers | How to continue |
|---|---|---|
| `events`, `event_task_ids` | Matching entries with `seq` greater than `after`. `event_task_ids` lists distinct task IDs in order of first appearance on this page, including archived tasks | Pass the returned `cursor` as `after` (alias `cursor`) with the same selection and filters. Poll again immediately while `has_more` is true |
| `tasks` | Up to 50 newest non-archived tasks, independent of the events. Use `agy_get` for each ID in `event_task_ids` missing from `tasks` | If `tasks_truncated` is true, use `tasks_next_offset` as `offset` in `agy_list`. Keep the default archive filter and advance by the number of tasks returned while that list has more |
| `pending_requests` | Up to 50 pending summaries, oldest first, even for tasks outside the snapshot. Get the full questions and permissions with `agy_requests` | If `requests_has_more` is true, pass `requests_cursor` as `cursor` to `agy_requests` for the next page. Then use that tool's own `cursor` and `has_more`. Start at 0 to read details for the first page too |

`view: "compact"` previews large event bodies. `view: "outcome"` consumes the matching entries and returns `events: []` while retaining `event_task_ids`. Save the returned journal cursor even after an empty page. It can advance past filtered entries. See the [51-task example](usage.md#watching-several-tasks).

With `task_id` or `task_ids`, `tasks` follows the requested order and can include archived tasks. Pending summaries cover only the selected tasks. If `pending_requests_truncated: true`, page through `agy_requests` separately for each `task_id`. The global queue fields `requests_cursor` and `requests_has_more` are absent on scoped polls.

Large results can contain fewer events or global task states than the count limit. Check `next_steps`. A summary with `truncated: true` lists shortened or omitted fields in `truncated_fields`. Read a shortened task with `agy_get` and `view: "compact"`. For a shortened request, page through `agy_requests` with its `task_id` and `limit: 1`.

| Kind | Meaning |
|---|---|
| `task_created`, `process_started`, `session_ready`, `process_exited` | Lifecycle of the task and its `agy` process |
| `turn_started`, `steer`, `prompt_result`, `turn_completed` | A turn, steering input, Antigravity's reply to each prompt (`stop_reason`, `ends_turn`), and the end of the turn |
| `message`, `thought` | The agent's text (consecutive chunks joined); thoughts only with `include_thoughts` |
| `tool_call`, `tool_update`, `file_change`, `plan` | Tool calls with their status and bounded output, edits, the agent's plan |
| `request_opened`, `request_resolved` | Questions and permission prompts and how they were answered |
| `background_started`, `background_settled` | Work the agent did on its own after a turn |
| `title`, `mode`, `config`, `commands_available` | Session metadata changes |
| `warning`, `error`, `system`, `history`, `native_update` | Diagnostics, closes, imported history, unknown Antigravity updates (bounded) |

Every event has `seq` (its journal position), `task_id`, `turn_id`, `ts`, `kind`, `origin` (`turn`, `background`, `history`, `system`) and `data`.

### The task record

| Field | Meaning |
|---|---|
| `status`, `turn_id`, `turn_status`, `stop_reason`, `activity` | Where the task stands; `turn_status` is `running`, `completed`, `failed`, `cancelled`, `truncated`, `refused` or `unknown` |
| `summary`, `title` | The latest agent message and the session title |
| `mode`, `model`, `effort`, `available_modes`, `available_models`, `config_options` | Last known settings and offers. A setting can be `null` when unknown |
| `mode_confirmation_required` | When `true`, explicitly set the intended permission mode before continuing. See [ACP settings](#acp-settings) |
| `files`, `commands`, `plan`, `subagents` | Edits, commands with exit codes (latest 100), the agent's plan, native subagents it started |
| `pending_requests`, `claims`, `background` | Open requests, folder reservations, background state and hints |
| `usage`, `context` | Token usage (last turn and total) and the context window use |
| `process`, `session_open`, `session_id`, `engine`, `tier`, `error` | Process state, Antigravity's conversation ID, engine, account tier, the last error |

### Turn results

`agy_get` with `view: "result"` (latest turn, or `turn_id`) returns `final_message` (what the agent said), `files` and `commands` (what Antigravity reported doing), `denied_actions`, `tool_errors`, `steers`, `background_segments` (text the agent wrote on its own after the turn), `structured_output` (headless with a schema), `warnings`, `stop_reason`, `usage` and `evidence_complete`. `warnings` contains, for example, `structured_output_missing` when a headless turn with an `output_schema` ended without output (Antigravity ends a headless run without output when it denies an action). A headless turn that had to be stopped by ending its process tree, instead of through Antigravity's own interrupt, has `forced: true`. `evidence_complete` is `false` when events were dropped, contact was lost or the turn has not finished. A command's exit code 0 does not prove that the requested tests passed; read the output and the final message.

#### Artifact pages

Long command output, final messages over 256 KiB and patches can be returned as artifacts. To retrieve the exact bytes, call `agy_get` with the associated `task_id`, `view: "artifact"` and the returned `artifact_id`.

1. Start at `offset: 0`. The default `limit` is 65,536 characters and the allowed range is 1 to 1,048,576. For `encoding: "utf-8"`, positions count Unicode code points. For `encoding: "base64"`, they count base64 characters. `total_chars` uses the same units.
2. Join the `content` strings in order, passing each `next_offset` as the next `offset` until it is `null`. A base64 page can end partway through a four-character group.
3. Encode the joined text as UTF-8 or decode the joined base64 string. Check the SHA-256 of those bytes against `sha256` before using the result.

The [first read verifies the whole file](architecture.md#artifact-verification) even for a single character. If a page returns `state_invalid`, discard the partial result and [check the stored artifact](troubleshooting.md#after-a-restart).

#### Terminal evidence and pending pages

- Check `turn_status` and `stop_reason` for the outcome. Null ACP options or malformed optional usage leave a valid stop reason intact.
- Invalid essential results normally leave the task `failed` with `turn_status: "unknown"`, result `status: "unknown"` and `evidence_complete: false`. An unrecognized ACP `stop_reason` may remain for diagnosis. A lost acknowledgement or unconfirmed cleanup can leave the task `uncertain`.
- The broker saves the turn outcome independently of file writes. It queues private artifact content durably before publication and retries across restarts.
- While writes are pending, `agy_get` with `view: "result"` stays readable with `evidence_pending: true` and `evidence_complete: false`. Only a request for an unavailable queued artifact returns retryable `state_conflict`. Retry the artifact read. Successful writes cannot restore lost evidence.
- A successful `agy_get` or `agy_history` call says only that the read succeeded. If the outcome is unknown or evidence is incomplete, inspect the task without resubmitting the prompt.

## Questions and approvals

| Tool | Required | What it does |
|---|---|---|
| `agy_requests` | — (`task_id`, `cursor`, `limit` optional) | Full pending questions and permission prompts in `requests`, oldest first. Start with `cursor: 0` and page using this tool's `cursor` and `has_more` (default limit 50) |
| `agy_respond` | `request_id`, `response` | Answers a request (formats below) |
| `agy_review_request` | `request_id` | Asks a person to review a pending permission or question in the MCP client. See [human review](#human-review) for outcomes and terminal fallback |

Omit `task_id` in `agy_requests` for the whole queue or supply it to see one task's open decisions. Keep that selection when paging. The exclusive queue `cursor` is independent of the event journal. A past `request_opened` event can describe a request that has since closed.

Use the pending request ID for both answer tools. An `agy_respond` call always counts as an agent answer. The `response` object must match the request. Answering consumes the pending request. A duplicate answer can give `stale_request`.

| Request | `response` | Effect |
|---|---|---|
| Permission | `{"decision": "deny"}` | Selects `reject_once` if offered, otherwise `reject_always` if offered |
| Permission | `{"decision": "allow"}` | Requires an offered `allow_once` and the operator's explicit `approval_relay = true` setting |
| Permission | `{"option_id": "..."}` | Selects an offered rejection or an authorized one-time grant. An agent can never grant `allow_always` |
| Question | `{"answers": {"q1": "Spaces", "q1_other": "free text"}}` | Accepts labels or values and lists for multi-select fields |
| Question | `{"content": {...}}` matching the form, or `{"action": "decline"}` / `{"action": "cancel"}` | Sends the corresponding answer or action to Antigravity |

### Human review

On MCP `2025-11-25` the server sends `mode: "form"` with the full schema (titled `oneOf` single choices, multi-select arrays and defaults). On MCP `2025-06-18` it converts titled single choices (including **Allow once** / **Deny**) to `enum` and `enumNames` with the same values, keeps flat string (`minLength`, `maxLength`, `format` `date` / `date-time` / `email` / `uri`), number and integer (integer `minimum` / `maximum`), boolean (`default`) and string-enum fields, and drops non-boolean defaults and form-level `title` and `description`.

| `agy_review_request` outcome | What happened |
|---|---|
| `answered: true` | The bridge sent the validated answer. An explicit **Deny** is an answer |
| `answered: false` | The person declined or cancelled the form, or the 300-second wait expired. The request stays pending |
| `human_review_required` | The client lacks form support, negotiated `2024-11-05` or `2025-03-26`, or reported an elicitation error such as `-32601`. This also covers questions that June cannot represent faithfully, such as a multi-select field, `pattern` or non-integer bound. The request stays pending |
| `invalid_response` | The reply was malformed or the answer failed validation. The bridge sends no answer |
| `stale_request` | The request was already resolved or the session ended. Check `agy_requests` and `agy_events`. Late or duplicate replies cannot answer a new form |

For `human_review_required`, show the person the quoted `review` command in `error.next_steps`. It uses the active installation, includes `--config` when a file is in use and selects `error.ids.pending_request_id`. The person should check the command and run it in their own interactive terminal (PowerShell on Windows). See the [review workflow](usage.md#permission-prompts). No fallback grants permission automatically.

Each answer records a `decision` with `by` (`human_client`, `human_terminal` or `agent`), the option or action, and the time.

## Session controls

| Tool | Required | Optional | What it does |
|---|---|---|---|
| `agy_settings` | `task_id`, `request_id`, at least one of `mode`, `model`, `effort` | — | Applies [settings](#acp-settings) now for live ACP or saves them for the next run on headless or closed tasks |
| `agy_resume` | `task_id`, `request_id` | `replay_history` (`false`) | Reconciles a `needs_resume`, `uncertain`, `closed` or `interrupted` task after verifying previous process cleanup. Returns `reconciliation` with `before`, `previous_process`, `after`, `native_identity_verified`, `unknown` and `next_steps` |
| `agy_close` | `task_id`, `request_id` | `action` (`close`, `archive`, `unarchive`, `forget`) | `close` cancels open requests and attempts to stop the owned process tree, including subagents and background commands. It releases the folder after confirmed cleanup. `archive` also hides the task. `unarchive` restores an `archived` task to `closed`. `forget` removes the server record and returns a minimal result. The conversation stays in Antigravity |
| `agy_sessions` | `action`, exactly one of `workdir`, `project_id`. For `import` also supply `session_id`, `request_id`, `confirm_not_open: true` | — | `list` shows native conversations for that folder. `import` adopts one as a local task and loads its history. For a linked task, find its ID with `agy_list` and recover with `agy_resume` |

When this broker still owns a lost task's live `agy` process, `agy_resume`, `agy_send`, `agy_settings` and `agy_interrupt` return `state_conflict`. Inspect the task first. Use `agy_close` to stop the owned process and cancel pending requests without answering them.

Explicit close, idle and LRU eviction, and `server.py stop` check for surviving owned processes, even after clean headless EOF. ACP attempts `session/close` only when advertised. Live `close` and `archive` calls can return a `shutdown` receipt with `method`, `native_close`, `native_acknowledged`, `cleanup_confirmed` and `uncertain`.

- **Confirmed local cleanup.** The broker releases the slot and folder claims. If native close was unavailable, refused, timed out or lost, the receipt can show `cleanup_confirmed: true`, `native_acknowledged: false` and `uncertain: true`. Check the turn result separately.
- **Unconfirmed local cleanup.** The broker can return `transport_unavailable` with `error.shutdown.cleanup_confirmed: false`. The task can remain `uncertain` and retain a live-session slot and a [`cleanup` claim](#folder-reservations). Inspect host processes and task state before starting a new cleanup attempt with a fresh `request_id`. If the broker reply itself was lost, follow [lost broker replies](#lost-broker-replies). If a Windows root exited without a verifiable job identity, cleanup may remain unresolved even after inspection and retry.
- **Previous broker.** A restart alone cannot confirm exit. The broker checks prior POSIX process groups and named Windows Job Objects without signaling stored PIDs. Until it can verify exit, `agy_close` and `agy_resume` return `state_conflict`.

An intentional cancellation normally records `turn_status: "cancelled"`. On `server.py stop` the task normally becomes `interrupted`. If contact is lost before settlement, a turn can instead have `turn_status: "unknown"` and `evidence_complete: false`.

### Forgetting a task

`agy_close` with `action: "forget"` removes the local task, turns, journal, requests and artifact references. In one SQLite transaction the broker also records file cleanup and replaces each operation receipt bound to the task with `{"task_id": "TASK_ID", "forgotten": true}`. The normal success envelope still applies.

- Repeating an identical keyed call, including an earlier start, import, settings change, close or forget, returns that minimal receipt without executing the operation again. This also applies to failed or uncertain operations linked to the task. Check `forgotten` before reading the usual result fields.
- Changed arguments under an old key still give `operation_conflict`. A fresh key targeting the missing task gives `not_found`. Pending request IDs are separate from operation keys. A forgotten question or permission can no longer be answered.
- Forget leaves the native conversation, working files, project registration, managed checkout and its operation receipts in place. Use [worktree cleanup](#worktree-cleanup) separately.

The broker retries physical deletion of exclusively owned artifacts, logs and schemas across restarts. Release open file handles and restore private file access if needed. The broker rechecks references and file identity, preserving shared artifacts, replacements and older files whose ownership it cannot establish. A successful receipt confirms logical removal only. It cannot guarantee forensic erasure.

If the broker explicitly reports that it could not verify file ownership or commit removal, restore access and verify the task still exists with `agy_get` before making a new forget attempt with a fresh key. For a [lost broker reply](#lost-broker-replies), use the original key and identical arguments.

### ACP settings

The bridge checks all locally known constraints before the first settings change, including saved and requested values on reopen. If the requested model is already known to be unavailable, the mode stays unchanged. ACP then applies fields in order (`mode`, `model`, `effort`). Changing models can replace the effort choices, so the bridge checks them again. If validation fails or settings conflict before dispatch, the bridge withholds the prompt.

A rejection or lost reply partway through can leave earlier changes in effect. Even a definite refusal (`uncertain: false`) can have partial effects. Check `error.settings_receipt` on the original call or an `operation_uncertain` retry. A successful ACP resume can include `reconciliation.settings_receipt` when it restored settings.

| Field | Meaning |
|---|---|
| `acknowledged` | Fields the peer confirmed during this operation |
| `observed` | Latest values of `mode`, `model` and `effort` at the time of the receipt |
| `unknown` | Fields with no confirmed value (`null`). A lost model reply can also leave effort unknown |
| `failed_field` | Field where the change failed or conflicted, or `null` |
| `conflicting_observation` | A contradictory update, when recorded, even if a later update changed the value again |

Inspect `agy_get` and `agy_capabilities` before making another change. There is no automatic rollback. If `mode_confirmation_required: true` follows a lost acknowledgement or a conflicting update, confirm the intended `mode` with `agy_settings` or explicitly include it in `agy_send`. Use `expected_turn_id` to guard against a stale turn. Resume alone does not confirm the mode.

### Native identity and history replay

`agy_resume` never submits a prompt. Ordinary ACP resume uses `session/resume` when supported. Ordinary headless resume checks local state only, with `reconciliation.native_identity_verified: false`. An idle task can still lack a native conversation. Successful ACP resume or history load reports `true` for that check.

An existing headless conversation requires stable `agy` 1.5.20 or newer for **every send**, even after a successful load. [Google's 1.5.20 fix](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.20) makes `--conversation` reject a missing ID. Older, prerelease or unrecognized versions return `unsafe_headless_continuation` before dispatch. The bridge never substitutes a new conversation. Fresh headless tasks and supported ACP operations remain available on older supported versions.

Headless success requires a conversation ID observed during that run, consistent with the task and all other reported IDs. A mismatch can interrupt the run and invalidate its result. Work may already have started. Inspect the task and workspace before taking further action.

For either engine, `replay_history: true` requests ACP `session/load` when offered. Check `reconciliation.history` for `source: "session/load"`, the local `turn_id`, `reason` and `status`. When known, `native_ordinal` gives the input's position in the replay, starting at 1. Messages sent outside the bridge can shift this position.

| Status | Effect |
|---|---|
| `restored` | Uniquely matched assistant text supplies `final_message` and its `summary` preview for the current unknown turn |
| `unattributed` | Evidence is insufficient or contradictory. Existing text stays intact and replayed events remain in the journal |
| `preserved` | No unknown turn needed recovery. Settled results stay intact |

The bridge checks the conversation and a private fingerprint of the full prepared input, including attachments. Recorded native message or turn IDs must agree. Without a target ID, earlier inputs and the matching occurrence must align in order. Ambiguous repeats, unverifiable legacy records, steered turns and text that would shorten or replace the observed answer stay unattributed.

The report includes `agent_version` and adds `version_warning` if it cannot confirm the [1.5.15 fix for early load replies and truncated history](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.15). Even with that fix, `completeness` is `"unverified"`. History supplies no authoritative timing or stop reason. An unknown outcome stays `unknown` with incomplete evidence. Follow `reconciliation.next_steps` and inspect `agy_get` and `agy_history` before sending new work.

## Worktrees and diffs

Use [`agy_diff`](#diff-coverage) to inspect current changes. For a managed worktree, `agy_worktrees` with `action: "handoff"` saves a full patch artifact against the base commit. To create a checkout and launch a task together, use the [`worktree` argument of `agy_start`](#tasks).

| `agy_worktrees` action | Arguments | What it does |
|---|---|---|
| `plan` | `name`, exactly one of `repo`, `project_id`, optional `base` (`HEAD`) | Saves a plan with the folder, branch `agy/NAME`, base commit and `plan_id`. A `repo` path registers the project. The checkout is created separately |
| `create` | `plan_id`, `request_id` | Creates the worktree if nothing changed since the plan and returns its `project_id` |
| `inspect` | exactly one of `project_id`, `path` | Branch, head, base, unsaved changes, commits ahead |
| `handoff` | exactly one of `task_id`, `project_id` | Stores every change since the base (tracked, staged, unstaged and untracked files not ignored by the repository's `.gitignore` files or `info/exclude`, plus branch commits; ≤ 1 MiB) with exact bytes as a patch artifact and returns `artifact_id`, `sha256`, `files`, `commits` |
| `cleanup` | `project_id`, `request_id`, optional `keep_branch` (`false`) | Removes a clean managed worktree and normally its branch. Reports `removed` and `branch_kept` |

Names: 1–64 of `A-Z a-z 0-9 . _ -`, not starting with `.` or `-`, without `..`, not ending with `.` or `.lock`. Worktrees go to `REPO.worktrees/NAME` or under `worktree_root`. Git 2.36 or newer is required; `worktrees = false` in the settings turns the feature off.

The server's Git ignores your system and personal Git configuration and any `core.excludesFile` setting, disables hooks, the file-system monitor and external helpers, and refuses repositories whose configuration could run programs (see [security](security.md#the-servers-own-git)). Existing checkouts whose files rely on an inherited `core.autocrlf` setting can show whole-file line-ending diffs unless normalization is configured in the repository itself (see [troubleshooting](troubleshooting.md#worktrees-and-diffs)). It runs only while no task reserves the repository or worktree. It never merges, pushes, rebases or deletes unsaved work.

### Worktree cleanup

Inspect and review the handoff first. Cleanup refuses a locked, replaced or dirty checkout, including one with untracked or ignored files. Set `keep_branch: true` to preserve the branch. This is required for commits ahead of the base and leaves all other checks in force.

The broker records the intended checkout before removal and retains its private identity receipt until SQLite acknowledges cleanup. Recovery can confirm completed work without repeating a destructive Git command.

- **Git finished, acknowledgement pending.** For `operation_uncertain`, restore private state access and retry the identical cleanup with the original key. A broker restart also retries acknowledgement. After success, that key replays the original result. A new call against the removed registration can return `not_found`.
- **Only the branch remains.** After an interruption such as `worktree_refused` with `uncertain: true`, check the checkout, Git registration and branch with `inspect`. If `directory_exists: false`, `registered: false` and `head` identifies the remaining branch tip, a **new** cleanup with the same `project_id`, a fresh key and `keep_branch: true` can retire the local project registration. Expect `removed: false` and `branch_kept: true`. The original operation can remain uncertain.
- **Identity unclear.** If the path has been reused, the Git registration still points to a missing directory or the receipt cannot be verified, stop and inspect manually. Never force-delete a branch, discard the private proof or remove a replacement checkout.

### Diff coverage

`agy_diff` takes `task_id` and optional `turn_id`, `format` (`patch` or `stat`), `offset` and `limit`. Wait until the turn settles and workspace reservations clear. Read `engine` for the task engine (`acp` or `headless`). The legacy `source` distinguishes Git comparisons (`git`) from reported edits (`acp`), even for a headless task.

| `coverage.hunks` | `coverage.scope` | What the result shows |
|---|---|---|
| `git` | `workspace` | The entire current working tree against `HEAD` or the managed worktree's base. Includes untracked files unless the repository's `.gitignore` files or `info/exclude` ignore them. A supplied `turn_id` only checks that the turn exists |
| `observed` | `task` or `turn` | Recorded edit content for all reported paths in scope |
| `partial` | `task` or `turn` | Recorded edit content for some reported paths |
| `paths_only` | `task` or `turn` | Only path names are known |
| `none` | `task` or `turn` | No in-scope edits were reported |

Outside Git, supplying `turn_id` selects that turn and sets `coverage.turn_id`. Otherwise observations span the task. Read `warning` and `observed_paths`. Any path with a missing hunk in scope appears in `path_only_paths` and is omitted from `files`, `patch` and `stat`. Only `coverage.verified_empty: true` confirms an empty Git comparison. An empty page, an empty observed patch or `truncated: false` alone cannot establish this.

Page by character using `next_offset` as `offset` until it is `null`. For patches, join pages before decoding `base64` or encoding `utf-8`. Verify `sha256` over the original bytes. If the digest changes between pages, restart the read. A patch over 4 KiB or any handoff also returns an `artifact_id`. With the associated `task_id`, use [`agy_get` artifact pages](#artifact-pages) for the stored bytes.

## Folder reservations

A task or Git action reserves its folder and `add_dirs` while it holds any of the following claims.

| `claims[].kind` | Held while |
|---|---|
| `turn` | The `agy` process is alive (or starting) and a turn is starting, running or being interrupted |
| `request` | The `agy` process is alive and a question or permission prompt waits for an answer |
| `background` | The `agy` process is alive and the agent works on its own after a turn, or a tool call is still open (for example a timer) |
| `subagents` | The `agy` process is alive and the task started native subagents that may still run (until the task is closed) |
| `headless` | A headless run is alive |
| `recovery` | The task is `needs_resume` or `uncertain`. Recorded launch intent preserves this reservation across a broker restart until a successful close or resume |
| `cleanup` | The broker has yet to confirm that the owned process tree exited. The separate Boolean `process.cleanup_pending` is `true`. A task can hold both `cleanup` and `recovery` |
| `starting` | A task is being admitted into the folder (a few seconds) |
| `worktree` | The server's own Git runs a worktree action or a diff in that repository |

While a claim is held, another task in the same folder, a parent or a subfolder is refused with `workspace_busy`. Paths are compared case-insensitively on Windows and macOS.

For an ordinary `agy_send` follow-up on the same task, wait for the current turn to settle and all pending requests to clear. Only ACP accepts input during a running turn. Use `steer: true` and set `expected_turn_id` to the current `turn_id`. Pending cleanup or recovery blocks follow-ups with `state_conflict` until the task is closed or reconciled.

## Limits

| Limit | Value |
|---|---|
| Live `agy` processes | `max_live_sessions` (4); quiet ones are closed to make room |
| Prompt | 256 KiB of text |
| ACP line in either direction | 8 MiB |
| MCP stdio frame, including a batch | 32 MiB |
| Event data | Message text up to 16 KiB per event (longer text continues in the next event); tool output previews 4 KiB (the full output is an artifact); unknown Antigravity updates 8 KiB, marked `truncated` |
| Tool result | 8 MiB (page through artifacts) |
| Handoff patch | 1 MiB |
| `agy_events` wait | 25 seconds |

## Calling tools from the command line

These examples use a source checkout and the default configuration. From another directory, replace `server.py` with its quoted absolute path. For an installed package use `antigravity-local-mcp` in place of `python3 server.py`. For a selected configuration, insert `--config "/absolute/path/config.toml"` before `call`.

```bash
python3 server.py call agy_status
python3 server.py call agy_get --args '{"task_id": "TASK_ID", "view": "result"}'
echo '{"task_id": "TASK_ID"}' | python3 server.py call agy_history --args -
```

The command starts the broker if needed and prints the same JSON a client would receive. `agy_review_request` needs an MCP client. In a terminal, use the [generated review command](#human-review).
