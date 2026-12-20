# Usage guide

**English** · [简体中文](usage.zh-CN.md)

[Back to README](../README.md) · [Tool reference](tools.md)

You normally talk to your main agent in plain language. It calls the `agy_` tools. For a new task, the usual sequence is **`agy_start` → `agy_events` → `agy_get` with `view: "result"`**.

## The basic workflow

1. **Choose the folder.** You can pass an absolute `workdir` directly to `agy_start`. To register a folder first, use `agy_projects` with `action: "select"` (or `"create"`) and an absolute `path`. Keep the returned `project_id`. The bridge rejects your home folder, filesystem roots and private folders such as `~/.gemini`.
2. **Start the task.** Call `agy_start` with one workspace selector, a `prompt` and a fresh [operation key](tools.md#two-kinds-of-request_id). This example uses a registered folder.

   ```json
   {"project_id": "PROJECT_ID", "request_id": "start-tests-1",
    "prompt": "Find out why the unit tests fail, fix the cause and run the tests again."}
   ```

   Keep the returned `task_id`. If the task is still `starting`, watch for the `turn_id` in the events.
3. **Watch progress.** Start polling `agy_events` at `after: 0` with `wait_seconds` up to 25.

   ```json
   {"task_id": "TASK_ID", "after": 0, "wait_seconds": 25, "view": "compact"}
   ```

   Pass the returned `cursor` as `after` on the next poll. Read again immediately while `has_more` is true. Each page also shows the task's state and `pending_requests`.
4. **Answer what comes up.** Read full questions and permission prompts with `agy_requests` for this `task_id`. Use each pending `request_id` for the [answer or review](#questions-and-approvals).
5. **Read the result.** When the turn ends, call `agy_get` with `view: "result"`. Even with `ok: true`, check the turn's `status`, `stop_reason`, `denied_actions`, `tool_errors` and `evidence_complete`. Review the final message, reported edits, commands, exit codes and usage.
6. **Continue.** Wait for the turn to settle and all pending requests to clear. Call `agy_send` with the same `task_id` and a new `request_id` for a follow-up.
7. **Close.** `agy_close` releases the folder and live-session slot once the broker confirms local cleanup. Live `close` and `archive` calls can include a [`shutdown` receipt](tools.md#session-controls) even without native acknowledgement. On `transport_unavailable`, check for [unconfirmed cleanup](#recovery) before retrying.

Omit `model`, `effort` and `mode` at launch to use Antigravity's defaults. Follow-ups inherit task settings. Use `agy_models` for account defaults and `agy_capabilities` for the options the ACP task last offered.

## Choosing a tool

| What you need | Where to look |
|---|---|
| Check the installation or available session slots | `agy_status` reports broker readiness and pending summaries. Use `agy_usage` to investigate quota |
| See configured agents or skills in a folder | `agy_agents` and `agy_skills` accept an absolute `workdir` [without registering it](tools.md#discovering-a-folder) |
| Find a local task | `agy_list` returns task IDs, newest first. Set `include_archived: true` to include archived tasks |
| Find a conversation started in Antigravity | `agy_sessions` with `action: "list"` shows native session IDs for a folder. [Import](#recovery) only if the conversation is unlinked and closed elsewhere |
| See what's happening now | Use `agy_get` for a snapshot or `agy_events` to wait for the next update |
| Find a previous answer | `agy_history` lists turn previews for one task. Pass the chosen `turn_id` to `agy_get` with `view: "result"` |
| See what still needs a decision | `agy_requests` shows current questions and permissions for one task or all tasks. Follow the [review rules](#questions-and-approvals) for each pending ID |
| Reopen a known task | `agy_resume` reconciles it without submitting a prompt. Use `agy_send` for new work once the task is ready |
| Review workspace changes | `agy_diff` reads a patch or stat. For a managed worktree, [handoff](#parallel-work-with-worktrees) stores the patch against its base commit |

## Task states

| `status` | Meaning |
|---|---|
| `starting` | The `agy` process is starting and the session is being created |
| `running` | A turn is in progress |
| `waiting` | A question or permission prompt needs an answer |
| `interrupting` | Cancel was sent; waiting for Antigravity to confirm |
| `completed` | The latest turn finished (`turn_status` tells how) |
| `failed` | The latest turn or the start failed. Check `error`. Invalid essential results usually leave `turn_status: "unknown"`, result `status: "unknown"` and `evidence_complete: false` |
| `interrupted` | Intentional cancellation normally records `turn_status: "cancelled"`, including when `server.py stop` cancels a running turn |
| `idle` | No turn is running. After resume, the last turn can still be `unknown` and a headless task has no open session |
| `closed` | The `agy` process was closed. A follow-up can reopen the conversation if supported |
| `needs_resume` | Contact with `agy` was lost while the task was active; reconcile with `agy_resume` (see [Recovery](#recovery)) |
| `uncertain` | A native acknowledgement was lost or local cleanup is unconfirmed. Inspect `agy_get` and `agy_history` without resending the prompt. A successful read alone cannot establish the outcome. See [Recovery](#recovery) |
| `archived` | Hidden from `agy_list`; `agy_close` with `action: "unarchive"` brings it back |

`activity` is `turn` while a turn runs, `background` while the agent works on its own after a turn, and `none` otherwise.

## Questions and approvals

### Questions

When the Antigravity agent uses `ask_question`, look for `kind: "question"` in `agy_requests`. An entry in the request's `questions` list might look like this.

```json
{"field": "q1", "question": "Do you prefer tabs or spaces?",
 "options": [{"value": "1", "label": "(Recommended) Tabs"}, {"value": "2", "label": "Spaces"}],
 "multi_select": false, "other_field": "q1_other"}
```

The main agent can use `agy_respond` with an option label or value, or enter free text in the `other_field`.

```json
{"request_id": "PENDING_ID", "response": {"answers": {"q1": "Spaces"}}}
```

Using `{"action": "decline"}` as the `response` explicitly declines the question. An invalid field or value gives `invalid_response` and nothing is sent.

### Permission prompts

For `kind: "permission"`, inspect the tool, command or paths, preview and offered options in `agy_requests`. The main agent can deny an action with `agy_respond` and `{"request_id": "PENDING_ID", "response": {"decision": "deny"}}`. The turn records the denial in `denied_actions`. By default, **only you can approve**. The main agent may grant one-time approvals only if you set `approval_relay = true` in the [settings file](configuration.md).

The main agent can call `agy_review_request` for either a permission or a question. For permissions, review the proposed action and select **Allow once** or **Deny**. A submitted denial answers the request. Closing or declining the form, or waiting past 300 seconds, returns `answered: false` and leaves it pending.

If your client cannot show the form, you get `human_review_required` and the request stays pending. This includes clients that advertised support but replied `-32601`. Check the quoted command in `error.next_steps` and run it yourself in an interactive terminal (PowerShell on Windows). Keep its paths, quoting, pending ID and `--config` if present. The command works from another directory. This example shows the format for a source installation with a configuration file.

```bash
/usr/bin/python3 '/path/to/bridge source/server.py' --config '/path/to/bridge settings/config.toml' review PENDING_ID
```

An installed package uses its console command or the installed interpreter with `-m antigravity_local_mcp`. Check the displayed task, folder and request. For permissions type `allow` or `deny`. For questions enter the requested answers. Without an interactive terminal, only `--deny` works. It denies a permission or declines a question.

On `invalid_response` or `stale_request`, refresh `agy_requests` and check `agy_events` for an existing decision before doing anything else. See [human review](tools.md#human-review) for form support by MCP revision.

To be asked less often, add allow rules in Antigravity (`/permissions`), start tasks with `mode: "accept-edits"` (file edits in the folder are accepted), or use Antigravity's Auto mode (`mode: "auto"`) where Antigravity offers it.

## Steering, interrupting and settings

- **Steer** a running ACP turn with `agy_send`, `steer: true` and `expected_turn_id` set to the current `turn_id`. Antigravity takes the new input into the running turn. The journal shows a `prompt_result` event for the first prompt (Antigravity answers it at once with `ends_turn: false`) and one `turn_completed` at the end.
- **Interrupt** with `agy_interrupt` and `expected_turn_id`. Wait for `status: "interrupted"`. Open requests of that turn are cancelled.
- **Change settings** with `agy_settings` (`mode`, `model`, `effort`). Live ACP sessions apply changes immediately. Closed and headless tasks save them for the next run. A new model can change the available thinking levels.
- **Check partial changes.** If an ACP settings change fails, inspect [`error.settings_receipt`](tools.md#acp-settings), `agy_get` and `agy_capabilities` before correcting anything. An earlier field may already have changed even if the prompt was withheld. If `mode_confirmation_required` is true, confirm the intended `mode` explicitly with `agy_settings` or supply it on a new `agy_send` with the current `expected_turn_id`.
- **Slash commands.** Send an agent command such as `/compact` as a prompt when listed by `agy_capabilities`. Use `agy_models` and `agy_usage` for the corresponding CLI queries.

## Background work and native subagents

The Antigravity agent can keep working after a turn ends: it may set a timer, start its own subagents, or run background commands. The server records such updates as background activity (`origin: "background"` on events, `activity: "background"` on the task) and keeps the task's folder reserved until it is quiet again.

Follow native subagents through the parent task's events (`invoke_subagent`, `manage_subagents`). The bridge cannot reliably determine when each child finishes, so the parent keeps its folder reserved until close.

Google [documented a forwarding fix in `agy` 1.5.16](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.16) for subagent questions and permissions. The bridge accepts requests tied to the task's ACP session and rejects requests with an unverified child session ID.

After 5 quiet minutes by default, a `possible_subagent_wait` warning can appear. Check `agy_get` and `agy_requests` for the parent task. Use `agy_review_request` for human decisions. If no request appears, the warning alone cannot confirm what a subagent is doing. Use `agy_interrupt` to cancel an active turn or `agy_close` to stop owned background work.

## Parallel work with worktrees

Two tasks cannot work in the same folder at the same time. To run several tasks on one Git repository, give each its own worktree:

```json
{"request_id": "start-a", "prompt": "Implement approach A and add tests.",
 "worktree": {"repo": "/home/me/project", "name": "approach-a"}}
```

With the default worktree root, this creates `/home/me/project.worktrees/approach-a` on a new branch `agy/approach-a` (from `HEAD`, or `base`) and starts the task there. Before handoff, wait for tasks in the repository to release their [reservations](tools.md#folder-reservations).

1. `agy_worktrees` with `action: "handoff"` and the `task_id` stores every change since the base (including untracked files not ignored by the repository's `.gitignore` files or `info/exclude`, with exact bytes, and commits on the branch) as a patch and returns its `artifact_id` and `sha256`.
2. `agy_get` with the same `task_id`, `view: "artifact"` and that `artifact_id` returns the exact patch. Pass each `next_offset` as `offset` until it is `null`. Join the `content` pages before decoding `base64` or encoding `utf-8`, then check `sha256` against the bytes.
3. Review it, then apply it yourself, for example with `git apply` in the main checkout. The server never merges, pushes or rebases.
4. Inspect the worktree with `agy_worktrees`, `action: "inspect"` and its `project_id`. Cleanup requires a clean, unlocked checkout, even for ignored files. Once you have reviewed and saved the work, use `action: "cleanup"` with the worktree's `project_id` and a new `request_id`. By default the server tries to delete the branch too. Use `keep_branch: true` to retain it, which is required for commits ahead of the base.

After an interruption, follow [worktree cleanup recovery](tools.md#worktree-cleanup). Use the original key and arguments for pending database acknowledgement. If inspection confirms that only the branch remains, use a fresh key with `keep_branch: true` to preserve it. Never force-delete the branch or remove a replacement checkout.

`agy_worktrees` with `action: "plan"` previews a worktree without creating it, and `inspect` shows its state. Unlike some other agents, Antigravity can usually run `git` inside the worktree itself.

Because the server's Git ignores personal and system Git configuration (including any `core.excludesFile` setting), put machine-local ignore patterns in the repository's shared exclude file (`git rev-parse --git-path info/exclude`; see [security](security.md#the-servers-own-git)) so local-only files do not appear in diffs or handoff patches. Likewise, an inherited `core.autocrlf` setting is not applied: if an existing checkout uses CRLF line endings, configure normalization in the repository itself (`git config core.autocrlf true` inside the repository, or a committed `.gitattributes`; worktrees created by the server are checked out under its own policy).

## Headless tasks and structured output

`engine: "headless"` runs each turn as one `agy -p` process instead of a long-running session, like a script or CI job would:

```json
{"workdir": "/home/me/project", "request_id": "hl-1", "engine": "headless",
 "prompt": "List the public functions in src/api.py.",
 "output_schema": {"type": "object", "properties": {"functions": {"type": "array", "items": {"type": "string"}}},
                   "required": ["functions"]},
 "timeout_seconds": 600}
```

Check `structured_output`, `warnings` and `denied_actions`. Headless mode **cannot ask for permission**. Antigravity denies actions that require approval and may return no structured output. Headless tasks accept text and inline context files. They cannot be steered.

Outside Git, a headless write can report a path without the before-and-after text. In `agy_diff`, you might see `engine: "headless"`, legacy `source: "acp"`, `coverage.hunks: "paths_only"` and an empty patch. Check `observed_paths`, `path_only_paths` and `warning`. Only [`coverage.verified_empty: true`](tools.md#diff-coverage) confirms an empty Git comparison.

**Follow-ups require stable `agy` 1.5.20 or newer.** Check `agy_status` before relying on `agy_send` to continue with `--conversation`. On older supported releases, fresh headless tasks and ACP remain available. A local headless resume alone does not check whether the conversation exists. See [native identity and history replay](tools.md#native-identity-and-history-replay).

### Headless print deadlines

Set `timeout_seconds` independently on each headless turn. Use a whole number of seconds, at least 1. The CLI handles the deadline. The bridge adds no watchdog and saves no timeout preference.

Start a new task with `agy_start`. This call passes `--print-timeout 13s`.

```json
{"project_id": "PROJECT_ID", "request_id": "api-list", "engine": "headless",
 "prompt": "List the public functions in src/api.py.", "timeout_seconds": 13}
```

Wait for each turn to finish and check its result before continuing. On [stable `agy` 1.5.20 or newer](tools.md#native-identity-and-history-replay), use the returned `task_id` for both follow-ups and a fresh `request_id` for each. This `agy_send` passes `--print-timeout 17s`.

```json
{"task_id": "TASK_ID", "request_id": "api-errors",
 "prompt": "Which of those functions can raise ValueError?", "timeout_seconds": 17}
```

The next `agy_send` omits `--print-timeout`. Both follow-ups pass the same native conversation ID to `--conversation`.

```json
{"task_id": "TASK_ID", "request_id": "api-example",
 "prompt": "Show one example of handling that error."}
```

If a turn times out, [inspect the failed turn](troubleshooting.md#headless-print-timeouts) before deciding how to proceed.

## Watching several tasks

Use `agy_events` with up to 50 selected tasks. This example resumes from a saved cursor.

```json
{"task_ids": ["TASK_A", "TASK_B"], "after": 1234, "wait_seconds": 25, "view": "outcome"}
```

`outcome` returns one compact state per selected task and `events: []`. It still advances through matching events. Read `event_task_ids` for the affected tasks, then keep the returned `cursor` for the next call with the same selection and filters.

For a global poll, omit both task selectors. Suppose you have 51 tasks. The oldest is waiting for permission and the 50 newer ones are closed. If its request is the only new event, `has_more` can be false while the waiting task is absent from `tasks`. Check all [three parts of the result](tools.md#events).

1. **Journal.** Look up any ID in `event_task_ids` missing from `tasks` with `agy_get`, including archived tasks.
2. **Current tasks.** If `tasks_truncated` is true, call `agy_list` with `tasks_next_offset` as `offset`. Large task summaries can reduce the page below 50.
3. **Pending requests.** Look for the older task in `pending_requests`. Call `agy_requests` with its `task_id` to read the full prompt. If `requests_has_more` is true, continue the global queue with `agy_requests` using `requests_cursor` as `cursor` and no task selector.

## Account usage

In `agy_status`, check `agy_version` for the CLI version. `installation_ready` can be true while `signed_in` is `null`. In that case, sign-in is unknown. Check `sign_in_reason` and the [doctor findings](tools.md#reading-status-and-doctor).

When the account offers `agy -p /usage`, `agy_usage` shows the remaining share of each quota group and when it resets. Use `refresh: true` to refresh the 60-second cache. Credits can be unavailable separately. Check `credits_error` if `credits` is `null`.

An unavailable usage report alone cannot establish quota exhaustion or sign-out. Parallel tasks share the same account limits. The server never retries failed turns and stops at `quota_exhausted` or `rate_limited`.

## Recovery

- **Forgotten task.** Repeating any recorded operation bound to a [forgotten task](tools.md#forgetting-a-task), even its original start, returns only the task ID and `forgotten: true` in the success envelope. A new key against that missing task gives `not_found`. Private file cleanup can continue after restart. The native conversation and any worktree remain separate.
- **Lost broker reply.** With `transport_unavailable` and `uncertain: true`, the broker may already have acted. Check `error.ids` and `error.next_steps`, then inspect the task and events. If repeating a keyed call, use the original `request_id` and identical arguments. A recorded operation returns its receipt or `operation_uncertain` without repeating the work. See [lost broker replies](tools.md#lost-broker-replies).
- **Unacknowledged answer.** Before answering again, page through `agy_requests` for the pending ID and check `agy_events` for its resolution. Keep the original approval requirements.
- **Owned `uncertain` session.** While this broker still owns the live process, `agy_resume`, `agy_send`, `agy_settings` and `agy_interrupt` return `state_conflict`. Inspect the task with `agy_get` and `agy_events`. Call `agy_close` to cancel pending requests without answering them and stop the owned process tree. After a successful close, use `agy_resume` to reopen the conversation without replaying a prompt.
- **Unconfirmed cleanup.** If the broker returns `transport_unavailable` with `error.shutdown.cleanup_confirmed: false`, it can retain a `cleanup` claim and a live-session slot. Inspect host processes and task state. When safe, start a new `agy_close` cleanup attempt with a fresh `request_id`. On Windows, cleanup can remain unresolved after inspection and retry if the root exited without a verifiable job identity.
- **Broker restart and history replay.** After unexpected loss of contact, a task may need `agy_resume`. The broker never signals an earlier broker's PIDs. If it cannot verify that the previous process tree exited, `agy_resume` and `agy_close` return `state_conflict`.
- **Recovered text.** On either engine, `agy_resume` with `replay_history: true` loads native history without sending a prompt. Check `reconciliation.native_identity_verified` and [`reconciliation.history`](tools.md#native-identity-and-history-replay). If you sent `continue` twice and only the first reply is identifiable, the second turn stays unattributed. A unique match restores that turn's `final_message` and updates `summary`. An interrupted turn with an unknown outcome keeps `turn_status: "unknown"`, `stop_reason: null` and `evidence_complete: false`. Inspect `agy_get` and `agy_history` before sending new work.
- **Existing Antigravity conversations.** Use `agy_sessions` with `action: "list"` and one `workdir` or `project_id`. Listing leaves project registrations unchanged. To adopt an unlinked conversation, first verify it is closed elsewhere. Use the same selector with `action: "import"`, the native `session_id`, a new `request_id` and `confirm_not_open: true`. Import by `workdir` registers that folder.
- **Finding out what happened.** To read the journal from the beginning, call `agy_events` with `task_id` and `after: 0`. Keep polling with the returned cursor while `has_more` is true.
