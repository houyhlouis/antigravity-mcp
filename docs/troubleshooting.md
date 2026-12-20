# Troubleshooting

**English** · [简体中文](troubleshooting.zh-CN.md)

[Back to README](../README.md)

## Run the doctor first

From the source folder, use the same OS account, environment and [configuration](configuration.md#where-the-file-is) as your client.

```bash
python3 server.py doctor --json
```

On Windows use `py -3 server.py doctor --json`. For a package installation use `antigravity-local-mcp doctor --json`. If needed, insert `--config PATH` before `doctor`.

`doctor` checks Python, SQLite, the state folder, the CLI and the selected broker endpoint. It can create private directories but starts no broker or agent turn. A clean report exits 0. A degraded report has `ok: false`, lists `findings` and exits 1. Use `error.code` for tool failures.

| Check | How to read the result |
|---|---|
| `bridge_version`, `agy_version` | The server and native CLI versions. The legacy top-level `version` holds the CLI version after a completed probe, including `null` for an unrecognized version. It holds the bridge version if `doctor` fails before finishing the probe |
| `installation_ready` | `true` means the CLI passed the version and ACP availability checks. Sign-in is a separate check |
| `signed_in`, `sign_in_reason` | `true` means `agy` answered the quota-free `/model` query. `false` indicates a sign-in requirement. `null` means the check was inconclusive or could not run. Read the reason and findings |
| `state_dir`, `endpoint`, `broker` | Confirm the intended socket or pipe. `broker: null` means no broker was reported there. Check `database_schema` against the bridge's `schema_version` after startup |

`status` and the MCP tool `agy_status` can start a broker. A successful status call can still report unknown sign-in. The broker caches sign-in evidence for up to 300 seconds and refreshes its probes when the resolved executable changes. Run `doctor` for a fresh check in your terminal's environment.

## Installation and sign-in

| Problem | What to do |
|---|---|
| `agy_not_found` | Check `agy --version` in a **new** terminal. Desktop clients may have a shorter `PATH`. Find the full path with `which agy` or `where.exe agy`, then follow the [configuration steps](configuration.md#before-changing-settings) to set `agy_binary` |
| `agy_unsupported` | Both engines require a recognizable `agy` version of 1.5.0 or newer. ACP also requires protocol version 1. Check `agy --version` and `agy_status` |
| `compatibility: "untested"` in `agy_status` | Only 1.5.13 carries the historical fixture label `tested`. Check the version for headless follow-ups and `agy_capabilities` for the task's offers |
| `state_conflict` after replacing `agy` | A change during launch can stop dispatch. Check the refreshed path and version with `agy_status` and inspect the task before issuing a new operation |
| `not_signed_in` | Run `agy` in a terminal on this computer **as the same OS account** that runs your MCP client and sign in. Over SSH use `agy acp --login`. For an API key or Google Cloud credentials, check the [broker's launch environment](configuration.md#antigravitys-own-settings) |
| `sign_in_unknown` | The `/model` probe was inconclusive. `doctor` exits 1 even if installation checks passed. Check `sign_in_reason`, `agy_path` and the launch environment. Resolve the reported problem and repeat `doctor` |
| `agy_usage` or credits unavailable | Some accounts, including API-key accounts, may lack `/usage` or `/credits`. Missing data alone proves neither sign-out nor quota exhaustion. Check the account's own limits and respect any restriction |
| `.cmd` / `.bat` refused on Windows | Point `agy_binary` at the native `agy.exe` |
| `antigravity` does not appear in `/mcp` | Check the path in your client's configuration and run the same command by hand: `python3 /path/to/server.py doctor` |
| `broker_identity_mismatch` | A different configuration or version is running at this endpoint. Verify the stop command in `error.next_steps` against the original endpoint. Follow the [upgrade checklist](installation.md#updating) and restart every stdio adapter |
| Tasks disappeared after a settings change, or `stop` reports `stopped: false` | Compare `doctor --json` with the old `state_dir` and `endpoint`. A different endpoint may have its own broker. Use the original configuration and environment to locate the original broker before stopping it |
| "The Unix socket path is too long" | Follow the [configuration steps](configuration.md#before-changing-settings) to choose a shorter `state_dir` (macOS allows 100 bytes, Linux 107) |
| A JSON-RPC batch returns `-32600` | Only stdio clients that negotiated MCP `2025-03-26` may send incoming batches. An empty batch is invalid. A batch of notifications alone gets no reply. Use single messages on other revisions |

## Starting and running tasks

| Problem | What to do |
|---|---|
| `workspace_busy` | Another task still reserves this folder or one inside/around it. The error names the task and its `claims`. Wait for it, close it with `agy_close`, or give the new task its own worktree (`worktree` argument of `agy_start`) |
| `too_many_tasks` | `max_live_sessions` `agy` processes are running and none is quiet enough to close automatically. Close tasks you no longer need, or raise the limit (each process uses about 230 MB) |
| `invalid_arguments` despite following the client's input hints | Some clients hide [nested schema rules](tools.md#annotations-and-input-schemas). Check the selector and the fields for your action or view. For example, a worktree `create` needs a plan ID and an operation key. In `agy_get`, only `artifact` takes paging and requires `artifact_id` |
| A folder is missing from `agy_projects` after listing agents, skills or native sessions | [Discovery by path](tools.md#discovering-a-folder) leaves registrations unchanged. To register an existing folder, call `agy_projects` with `action: "select"` and its absolute `path` |
| `invalid_arguments` for a mode, model or thinking level, or `native_rejected` for Auto mode | Check `agy_capabilities` for that ACP task. The model can change the effort choices. Use only an offered mode the operator intends |
| A failed change includes `error.settings_receipt` | Check [acknowledged, observed and unknown fields](tools.md#acp-settings) before making another change. A mode can take effect before a model is rejected. Avoid automatic rollback |
| `state_conflict` with `mode_confirmation_required: true` in `agy_get` | Confirm the intended permission mode with `agy_settings`, or explicitly pass `mode` and the current `expected_turn_id` on the next `agy_send`. Resuming alone leaves the guard in place |
| `unsafe_headless_continuation` | No prompt was sent. Upgrade to stable `agy` 1.5.20 or newer and check `agy_status`. A local headless resume or session listing cannot establish that a later send is safe |
| `invalid_arguments` for `timeout_seconds` | Use an integer of at least 1 on a [headless turn](usage.md#headless-print-deadlines). Omit the field on ACP, including steering. The bridge rejects an ACP override before reopening a session, changing settings or sending the prompt |
| Headless task fails with `invalid_response` about the conversation ID | The run lacked a matching ID or reported conflicting IDs. Work may already have begun. Inspect `agy_get`, `agy_events` and the workspace before continuing |
| Attachment refused | `context_files` and `images` must be regular files inside the project (no links). At most 20 text files (256 KiB each, 1 MiB in total) and 10 images (about 6 MiB raw in total, so that the encoded prompt fits 8 MiB) |
| A task stays `waiting` or a review returns `human_review_required` | Check [pending questions and approvals](#pending-questions-and-approvals) with `agy_requests` |
| The turn finished but the task says `activity: "background"` | The Antigravity agent continues by itself (a timer, a subagent). Keep polling `agy_events` |
| A `possible_subagent_wait` warning | Inspect the parent with `agy_get`. [Forwarding changed in `agy` 1.5.16](usage.md#background-work-and-native-subagents). Check `agy_requests` for actual requests and use `agy_review_request` for human decisions. To stop work, interrupt the active turn or close the task for background work |
| A finished task still holds its folder | Native subagents may still be running (the server cannot tell). `agy_get` shows `claims` with `kind: "subagents"`. Close the task with `agy_close` when you are sure, which also stops them |
| `agy_interrupt` refuses during background activity | Interrupt cancels a running prompt. To stop work the agent started on its own, close the task with `agy_close` |
| `quota_exhausted` | Your Antigravity quota for this model group is used up. Check `agy_usage` for a reset time if available. Wait for quota to reset. The server never retries for you |
| `rate_limited` | Antigravity asked to slow down. Wait before sending more work |
| `turn_truncated` | The turn hit a token or step limit. Send a follow-up such as "Continue" |
| `turn_timeout` | `agy` reported a [headless print timeout](#headless-print-timeouts). Inspect the result and workspace before continuing |
| `agent_refused` | The model refused the request. Rephrase it |
| `denied_actions` in a headless result | Headless mode cannot ask, so Antigravity denied those actions. Review the result. Use the default ACP engine for work that needs interactive approvals |

### Headless print timeouts

When `agy` reports `print_timeout`, the latest task snapshot in `agy_get` can show `error.code: "turn_timeout"`, `turn_status: "failed"` and `stop_reason: "print_timeout"`. The agent may already have edited files or run commands. Do not automatically resend the prompt.

1. Call `agy_get` with the `task_id`, `view: "result"` and the affected `turn_id`. Check `status: "failed"`, `finished_reason: "print_timeout"`, `evidence_complete`, files and commands. A failed turn can have complete evidence.
2. To inspect the retained native result, call `agy_get` with the same `task_id`, `view: "artifact"` and the `artifact_id` from `result_artifact` when present. Follow the [artifact paging instructions](tools.md#artifact-pages).
3. Check the workspace before deciding whether to send a new follow-up. Use a fresh operation key for new work. Changing or omitting a recorded timeout under the original key gives `operation_conflict`.

## Pending questions and approvals

Use `agy_requests` for the full pending forms, optionally filtered by `task_id`. In [global event results](tools.md#events), `has_more: false` only describes the journal.

- If `requests_has_more` is true, pass `requests_cursor` as `cursor` to `agy_requests` for the next page. For a shortened summary, read the task's requests from the beginning with a small `limit`.
- Look up IDs in `event_task_ids` missing from `tasks` with `agy_get`. This includes archived tasks, even in outcome view. If `tasks_truncated` is true, use `tasks_next_offset` as the `agy_list` offset for older snapshots.

The main agent can answer questions with `agy_respond` and deny permissions. By default, grants require your decision. Use `agy_review_request` to review a request in your client.

| Review result | What to do |
|---|---|
| `human_review_required` | The request stays pending. A client may reject `elicitation/create` with `-32601` or be unable to display the form, such as a multi-select question on MCP `2025-06-18`. Use the terminal instructions below |
| `answered: false` | The person declined or cancelled the form, or the 300-second wait expired. No decision was sent. Check `agy_requests` before opening another review |
| `invalid_response` or `stale_request` | A malformed answer is rejected. A late or duplicate answer cannot change a resolved decision. Refresh `agy_requests` and check `agy_events` before acting |

**For terminal review**, check the quoted command in `error.next_steps`. It uses the source interpreter and absolute `server.py` path or the installed console or module. It includes the selected configuration file when present. Confirm the paths still target the original broker.

The ID after `review` is `error.ids.pending_request_id`, the same `request_id` that `agy_requests` lists for the native prompt. An operation key or a form's JSON-RPC ID cannot identify that prompt. Run the command yourself in an interactive terminal (PowerShell on Windows). Check the task, workspace and requested action before typing your decision.

## After a restart

| Problem | What to do |
|---|---|
| A task is `needs_resume` | Call `agy_resume` once the earlier process tree has exited. Inspect `reconciliation` (`native_identity_verified`, `unknown`, `next_steps`), `agy_get` and `agy_history` before sending new work |
| `reconciliation.history.status` is `unattributed` after `replay_history: true` | Check `reason`, any `version_warning` and the replay events. [History replay](tools.md#native-identity-and-history-replay) leaves existing text intact when evidence is ambiguous. Even a restored reply leaves an unknown outcome unknown |
| `transport_unavailable` with no usable broker reply | Check `error.uncertain`, `error.ids` and [delivery guidance](tools.md#lost-broker-replies). Inspect the task before repeating a keyed call with the same key and identical arguments. For a pending answer, check `agy_requests` and `agy_events` before answering again |
| `state_conflict` on an earlier process or process tree | Check `error.next_steps`. If this broker still owns the session, inspect the task and call `agy_close` before `agy_resume`. Otherwise, wait for the previous process tree to exit. The server never signals earlier brokers' PIDs. A broker restart alone cannot prove exit |
| `agy_close` returns `transport_unavailable` with `error.shutdown.cleanup_confirmed: false` | Check `process.cleanup_pending`. When this Boolean is `true`, the task can retain a live-session slot and a `cleanup` claim alongside `recovery`. Inspect host processes and task state before a new cleanup attempt with a fresh `request_id`. A Windows root that exited without a verifiable job identity can leave cleanup unresolved even after inspection and retry |
| `state_conflict` when reading an unavailable queued artifact | Retry the artifact read without resending the prompt. The broker queues private content durably before publication and retries across restarts. [Turn results](tools.md#terminal-evidence-and-pending-pages) stay readable with `evidence_pending: true` and `evidence_complete: false`. Successful retries cannot restore lost evidence |
| `state_invalid` with an artifact SHA-256 mismatch | Discard the partial result. Preserve the [private state](security.md#stored-data) for inspection and check for changes to the file. Do not apply a patch that failed verification |
| Missing task admission fields or an invalid admission index at startup | A partial restore can leave schema 6 incomplete. Keep the state directory intact and check that the database and sidecars came from the same [stopped-state backup](installation.md#updating). Avoid editing the schema by hand |
| Broker refuses to start because the database schema is newer | Older brokers refuse newer schemas. The current schema version is 6. Check the [upgrade and downgrade steps](installation.md#updating). Restore the matching full backup only while stopped |
| `uncertain` / `operation_uncertain` | A lost reply or unconfirmed cleanup can leave the task `uncertain`. Retrying an uncertain operation with the same key returns `operation_uncertain` without resending. Inspect `agy_get` and `agy_events` first. If this broker owns the process, use `agy_close` to cancel pending requests without answering them. After a successful close, call `agy_resume` and inspect before sending new work |
| A task is `closed` | The session was closed by you, by idle close or to make room. A follow-up with `agy_send` can reopen it |
| Tasks are `interrupted` after `server.py stop` | Intentional cancellation normally records `turn_status: "cancelled"`. Inspect the result before sending a follow-up with `agy_send`. Unconfirmed cleanup can leave a task `uncertain` |

## Worktrees and diffs

| Problem | What to do |
|---|---|
| `agy_diff` shows an empty patch | Check `engine` and `coverage`. Only `coverage.verified_empty: true` confirms an empty Git comparison of the current workspace. A Git result covers the workspace even when you pass `turn_id` |
| `source: "acp"` on a headless task | This legacy label covers both engines outside Git. Check `coverage.scope` for task or turn, then `coverage.hunks`, `warning`, `observed_paths` and `path_only_paths`. Inspect the files directly. Paths alone, partial hunks or absent observations can leave edits out of the patch and stat even with `truncated: false` |
| `git_unavailable` | Install Git 2.36 or newer, or set `git_binary` |
| `worktree_refused` | The repository uses features that could make the server's Git run programs (filters such as Git LFS, `include`, aliases, command settings, partial clones, alternates, sparse checkouts), or a cleanup would remove unsaved work. Prepare such a worktree by hand and select it with `agy_projects` |
| `workspace_busy` from `agy_worktrees` or `agy_diff` | A task still works in that repository or worktree; Git only runs while nothing reserves it |
| `result_too_large` on handoff | The patch is larger than 1 MiB. Commit in the worktree yourself or split the work |
| A handoff patch or `agy_diff` contains a file ignored by your personal Git configuration | The server's Git ignores personal and system Git configuration and any `core.excludesFile` setting, and includes untracked files with exact bytes unless the repository's `.gitignore` files or `info/exclude` ignore them. Put shared patterns in `.gitignore`, or put local-only patterns in the repository's shared exclude file (`echo "local-settings.env" >> "$(git rev-parse --git-path info/exclude)"` on macOS/Linux; `Add-Content -Path (git rev-parse --git-path info/exclude) -Value "local-settings.env"` in PowerShell; see [security](security.md#the-servers-own-git)) |
| `worktree_refused` on `cleanup` ("The worktree has changes, ignored files, index flags or submodule files.") for a local file | `cleanup` keeps the worktree and deletes nothing while untracked or ignored files exist, including files that ordinary Git hides only through your personal `core.excludesFile` (or that match `info/exclude`). Inspect with `agy_worktrees` (`action: "inspect"`), move or remove the local file from the worktree when you no longer need it there, and rerun `cleanup` with a fresh operation key |
| `agy_diff` or `handoff` shows every line of a file changed because of line endings in an existing checkout | Personal and system `core.autocrlf=true` settings are ignored by the server's Git, so an existing CRLF checkout appears modified against LF blobs. Configure normalization in the repository itself: run `git config core.autocrlf true` inside the repository (stored in `.git/config`), or commit a `.gitattributes` rule such as `* text=auto` or `*.py text eol=crlf`. Worktrees created by the server are checked out under its own policy and do not show this mismatch |

### Interrupted worktree cleanup

If `operation_uncertain` says Git finished but SQLite could not confirm cleanup, keep the private receipt intact. Restore access to the protected state directory and repeat the identical `agy_worktrees` cleanup with the **same operation key**. The broker can also retry acknowledgement after restart. It checks the original checkout's identity and never automatically repeats a destructive Git command.

If cleanup is still uncertain, inspect the worktree, Git registration and branch. If **only the branch remains**, use the original `project_id`, **a fresh operation key** and `keep_branch: true` to finish cleanup while preserving the branch. Use `keep_branch: true` for commits ahead of the base as well. If the checkout was replaced or ownership is unclear, leave it intact. Never force-delete a branch or remove a replacement checkout.

## Files and logs

With `agy_close(action="forget")`, the broker removes the task, replaces its operation receipts and records private file cleanup in one transaction. Identical retries of those operations, including a prior start, settings change or close, return only the task ID and `forgotten: true`. Changed arguments under the same key give `operation_conflict`. A new key targeting the missing task gives `not_found`.

If private files remain after success, close any open file handles and restore owner-only access. Broker maintenance retries pending deletions, including after restart. It preserves shared artifacts and replacement files. Older orphaned files can remain when ownership cannot be established. Forgetting leaves native conversations and managed worktrees in place and cannot guarantee forensic erasure.

If the broker **could not commit** removal, check `agy_get` and `error.next_steps`. After fixing private state access, use a fresh operation key to retry a refused removal for a task that still exists.

| File | Where |
|---|---|
| Broker log | `broker.log` in the state folder (`~/.local/state/antigravity-mcp`, `%LOCALAPPDATA%\AntigravityMCP`) |
| `agy` diagnostics per task | `logs/TASK_ID.stderr.log` in the state folder |
| Antigravity's own logs | `~/.gemini/antigravity-cli/log/` (Antigravity's, may contain your e-mail address; read before sharing) |

All of them are private to your account. Read them before you share anything, and never share the state database.
