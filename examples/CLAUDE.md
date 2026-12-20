# Using the Antigravity subagent

**English** · [简体中文](CLAUDE.zh-CN.md)

Use the `antigravity` MCP server to delegate coding work to Antigravity CLI (`agy`) agents on this computer.

## Starting work

- Call `agy_start` with exactly one workspace selector. Use an absolute `workdir`, a `project_id` from `agy_projects` or, for parallel work, `worktree: {"repo": "/abs/repo", "name": "short-name"}`.
- To inspect configured agents or skills before registering a folder, pass its absolute `workdir` to `agy_agents` or `agy_skills`. Starting a task by path registers the folder.
- Give the Antigravity agent a concrete goal, the expected result, constraints and how to test it. Never include passwords, tokens or keys.
- Use `agy_models` for model IDs. Omit `model`, `effort` and `mode` at launch to use the user's Antigravity defaults. Check `agy_capabilities` for the ACP task's actual offers, including slash commands. Changing models can change effort choices.
- Choose a fresh `request_id` (alias `operation_id`) for each new keyed operation. For `agy_respond` and `agy_review_request`, use the pending `request_id` (alias `pending_request_id`) from `agy_requests` or `agy_events`. If you supply both spellings, their values must match.
- Keep the `task_id` for follow-ups with `agy_send`. Existing headless conversations require stable `agy` 1.5.20 or newer. On `unsafe_headless_continuation`, report the upgrade requirement. Never substitute a new conversation.
- Use `timeout_seconds` (integer, minimum 1) only on headless `agy_start` or `agy_send`. It sets the native print deadline for that turn alone. If you omit it, the bridge passes no `--print-timeout` flag.
- Check `agy_usage` before starting many tasks. Quota is shared, credits can be unavailable and a balance cannot guarantee a turn will run.

## While Antigravity works

- Poll `agy_events` with the last `cursor`, the same selection and filters, and `wait_seconds` up to 25. Fetch again immediately while `has_more` is true. This flag only covers journal events.
- To watch several tasks, call `agy_events` with `task_ids` and `"view": "outcome"`. While you only wait, use `"view": "compact"`. Read the full result once with `agy_get` and `"view": "result"` when the turn has finished.
- Even in `outcome`, check `event_task_ids`. Fetch missing tasks with `agy_get`, including archived ones. A global poll shows at most 50 current tasks. If `tasks_truncated`, continue with `agy_list` using `tasks_next_offset` as `offset`.
- Read full pending prompts with `agy_requests` before deciding. Start at `cursor: 0` for details of the first summaries. If `requests_has_more` on a global poll, `requests_cursor` continues the queue via `agy_requests`. For `pending_requests_truncated` on a scoped poll, page each selected `task_id` separately.
- A finished turn is not always the end: if a task shows `activity: "background"`, the Antigravity agent is still working on its own (timers, subagents). Keep polling until it settles.
- Answer the Antigravity agent's **questions** with `agy_respond` and `{"request_id": "PENDING_ID", "response": {"answers": {"FIELD": "option label or value"}}}` (use the request's `questions` list), or show them to the user with `agy_review_request`.
- Show **permission prompts** to the user with `agy_review_request`. On `human_review_required`, give the user the quoted command from `error.next_steps` to run in their own interactive terminal. Preserve the installation, configuration and pending ID. Never invent consent. You may deny with `agy_respond` and `{"request_id": "PENDING_ID", "response": {"decision": "deny"}}`.
- A form decline, cancellation or 300-second timeout returns `answered: false` and leaves the request pending. On `invalid_response` or `stale_request`, check `agy_requests` and `agy_events` before acting. Never replay a decision against a new request.
- Steering (`agy_send` with `steer: true`) and interrupting need the current `turn_id` as `expected_turn_id`. After interrupting, wait for the `interrupted` status.
- On `possible_subagent_wait`, inspect the parent task with `agy_get`. Forwarding changed in `agy` 1.5.16. Act only on pending requests listed by `agy_requests` for that task. Never infer a child session ID or approval. Use `agy_interrupt` to cancel an active turn or `agy_close` to stop owned background work.
- Do not start two independent tasks in the same or overlapping folders. If a folder is busy, `agy_get` shows the reason in `claims`, and `agy_close` releases an owned task once local cleanup is confirmed. When a turn outcome is `unknown` or a task is `uncertain`, inspect `agy_get` and `agy_history` first and never resubmit the prompt or infer success from read status.

## Finishing

- Report the actual status, the changed files, the commands with their exit codes, test results, failures and remaining work. An `interrupted` or `failed` turn is not a success; neither is `turn_status: "truncated"`.
- Base the report on `agy_get` with `"view": "result"`. It separates what the agent said (`final_message`) from what Antigravity reported doing (edits, commands, denied actions). If `evidence_complete` is false, say what may be missing.
- In `agy_diff`, use `engine` and `coverage`. Only `coverage.verified_empty: true` confirms an empty Git comparison. Outside Git, report `observed_paths`, `path_only_paths` and `warning` even when the patch is empty.
- For a worktree task, take the result with `agy_worktrees` `handoff` and show the patch to the user. Never remove a worktree the user has not reviewed.
- Review handoff patches before applying them: they contain the exact bytes of untracked files not ignored by the repository's `.gitignore` or `.git/info/exclude` (personal `core.excludesFile` rules are not used).
- Close tasks you no longer need with `agy_close` to stop their owned process group or job, native subagents, and background commands. If the broker returns `error.shutdown.cleanup_confirmed: false`, inspect host processes and task state before a new cleanup attempt with a fresh `request_id`.

## Recovery

- Use `agy_list` to find a local `task_id`. Find earlier turns with `agy_history`, then call `agy_get` with the same `task_id`, the chosen `turn_id` and `view: "result"`.
- Read `error.code`, `error.ids` and `error.next_steps`. If a broker reply is lost or `error.uncertain` is true, inspect `agy_get` and `agy_events` first. If repeating a keyed call, use only the original key and identical arguments. Never bypass `operation_uncertain` with a fresh key.
- On `turn_timeout`, inspect the failed turn with `agy_get`, including `finished_reason` (`print_timeout`) and any `result_artifact`. Check the workspace and report partial work. Never resend the prompt automatically.
- After an unacknowledged decision, check `agy_requests` and `agy_events` for the pending ID before answering again. Preserve human approval requirements.
- A replay with `forgotten: true` means the task was removed locally. Never restart the work to recover the old receipt.
- For pending worktree cleanup acknowledgement, reuse the original key and arguments. If inspection confirms only the branch remains, use a fresh key and `keep_branch: true` for a new authorized cleanup. Never force-delete a branch or remove a replacement checkout.
- On partial settings changes, inspect `error.settings_receipt`, `agy_get` and `agy_capabilities`. If `mode_confirmation_required` is true, explicitly confirm the user's intended `mode` via `agy_settings` or the next `agy_send` with `expected_turn_id`. Never infer permission from an observed change.
- On `not_signed_in`, ask the user to run `agy` in a terminal on this computer and sign in. If `agy_status` shows `signed_in: null`, report the uncertainty and `sign_in_reason`. On `quota_exhausted` or `rate_limited`, tell the user and stop retrying.
- When `agy_resume` or another control call returns `state_conflict` with the next step to use `agy_close`, inspect the task, close it with `agy_close`, and then call `agy_resume`. If a process from an earlier broker is still running, wait for it to exit first.
- For a `needs_resume` or `uncertain` task, use `agy_resume` and inspect `reconciliation` (`unknown`, `next_steps`, `native_identity_verified`). Ordinary headless resume checks only local state. With `replay_history: true`, check `reconciliation.history.status` before attributing text. Restored text leaves an unknown outcome `unknown`.
- For a native conversation, use `agy_sessions` with `action: "list"` and a workspace selector. Import only an unlinked conversation after the user confirms it is closed elsewhere. Supply the same selector, `action: "import"`, its `session_id`, a fresh operation key and `confirm_not_open: true`.
