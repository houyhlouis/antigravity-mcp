# Security

**English** · [简体中文](security.zh-CN.md)

[Back to README](../README.md)

Antigravity MCP lets another AI agent drive Antigravity CLI on your computer. This page explains who can do what, what the server protects, and what it cannot protect.

## Trust model

| Party | Trusted for | Not trusted for |
|---|---|---|
| **You** (the person at the computer) | Everything: approving actions, choosing settings, signing in | — |
| **The main agent** (your MCP client, for example Claude Code) | Starting tasks, sending prompts, answering the Antigravity agent's questions, **denying** permission prompts | **Approving** permission prompts (unless you set `approval_relay = true`), deciding how its own answers are labelled |
| **The Antigravity agent** (`agy`) | Working in the task's folder under Antigravity's own permission engine and sandbox | Anything its permission rules do not allow without asking |
| **The server** | Relaying requests, applying task settings, storing state privately, enforcing the rules on this page | Editing Antigravity's global settings or permission rules |

## What needs a person

Antigravity decides which actions need approval: its permission engine evaluates your `deny`, `ask` and `allow` rules and the current mode (see [Antigravity's permission docs](https://antigravity.google/docs/permissions)). When it asks, the server turns the prompt into a pending request.

- **Deny** can come from anyone. A denial is always safe.
- **Allow** needs you by default. The server records which channel supplied the decision. A tool argument cannot set it.
  - Your MCP client shows a form for `agy_review_request` (`by: "human_client"`).
  - You run the supplied `review` command in an **interactive terminal** (`by: "human_terminal"`). Without a terminal the command can only deny (`--deny`).
- **Allow always** (a persistent grant) is never chosen for you. With `{"decision": "allow"}` the server picks Antigravity's one-time option.
- **`approval_relay = true`** in the settings file lets the main agent approve one-time options too. Only you can enable it by editing the file.
- The request records who answered, which option they chose and when.

**Questions** from the Antigravity agent (its `ask_question` tool) are not permissions. The main agent may answer them, because it delegated the work. Answers are checked against the question's form before anything is sent, so a malformed answer is refused instead of silently becoming "skipped".

`agy_review_request` checks your answer against the form shown on MCP `2025-11-25` or the converted form on `2025-06-18`. If forms are unavailable, conversion would change the valid answers, or the client returns an error such as `-32601`, the tool returns `human_review_required`. The request stays pending. Check the task and run the quoted command from `error.next_steps` yourself in a terminal (PowerShell on Windows). It uses the source or installed entry point and the selected configuration.

Declining or cancelling the form, or reaching the 300-second timeout, returns `answered: false` without sending any decision. Choosing **Deny** sends a decision. Malformed replies give `invalid_response`. Late or duplicate answers cannot override a decision. On `stale_request`, check `agy_requests` for requests still open.

### A limit you should know

The approval rules protect the MCP channel: nothing the main agent sends as a tool call can count as your approval. They do not protect against programs that run as your own OS account. Such a program can open the broker's private socket or named pipe (the operating system checks only the account, not the program), present itself as the terminal review, run `agy` itself, or fake an interactive terminal. If your main agent can run shell commands as you (Claude Code can, with your permission), keep your MCP client's own command approvals on, so that you see commands such as `server.py review` before they run.

## Antigravity's protections stay on

- The server never passes `--dangerously-skip-permissions`, never selects the Turbo preset and never edits Antigravity's global settings or permission rules.
- A task's permission mode can change before a later setting fails. Inspect the [ACP settings receipt](tools.md#acp-settings) and `agy_get`. If `mode_confirmation_required` is true, explicitly confirm the intended mode. Changing a mode does not answer a pending permission request.
- `mode: "auto"` is Antigravity's own Auto mode, with its sandbox and its own review of risky commands. It is offered only where Antigravity offers it.
- `sandbox: true` adds Antigravity's documented `--sandbox` flag.
- Antigravity's administrator policies (Gemini Enterprise) apply unchanged.

## Credentials and privacy

- The official CLI handles sign-in and authenticates to Google. The bridge never extracts Antigravity's sign-in token or calls Google's model services directly. See [Terms of use](../README.md#terms-of-use). A project folder that overlaps `~/.gemini`, `~/.ssh`, `~/.aws` or the server's own state folder is refused, and files from `~/.gemini` cannot be attached to prompts.
- It identifies itself to `agy` as `antigravity-mcp`. It does not imitate another editor.
- The bridge does not read `agy`'s own logs. Review exact outputs for private information before sharing them.
- Previews, summaries, request details, error messages and the broker log are redacted: private keys, Google API keys and OAuth tokens, GitHub/Slack/`sk-` tokens, `Bearer` values, `key=…`/`token=…`/`password=…` pairs and e-mail addresses become `[REDACTED]`, and results that were changed say `"redacted": true`. Content that you ask for explicitly and that must stay exact (artifact pages, diffs, handoff patches, structured output) is returned unchanged.
- For [history replay](tools.md#native-identity-and-history-replay), the bridge keeps private fingerprints of prepared inputs and any recorded native message or turn IDs. Replayed user events omit attachment content and redact sensitive text across chunks. Treat the database, artifacts and backups as sensitive.

## Stored data

| Data | Where | Protection |
|---|---|---|
| Tasks, turns, events, requests and answers, operation receipts, queued private content and cleanup records | `state.sqlite3` and its sidecar files in the state folder | Folder `0700`, files `0600` (macOS/Linux), owner-only access (Windows) |
| Exact artifacts, output schemas and managed checkout receipts | `artifacts/`, `schemas/` and `worktrees/` in the state folder | Same |
| Broker log | `broker.log`, rotated | Same; redacted |
| `agy` diagnostics (stderr) per task | `logs/TASK.stderr.log`, two generations of 512 KiB | Same; redacted |
| Antigravity's conversations | Antigravity's own storage under `~/.gemini` | Managed by Antigravity, not by the server |

Keep private artifacts immutable. [Verification across pages](architecture.md#artifact-verification) relies on the filesystem reporting changes to the open file. A program running as your account could alter a block outside the requested page without a visible metadata change. The broker might detect that edit only when it reads the affected block or scans the entire file again. [Reassemble and verify the original bytes](tools.md#artifact-pages) before using a patch.

[`agy_close` with `action: "forget"`](tools.md#forgetting-a-task) removes the local task, turns, events, requests and their answers. It replaces the saved result of each operation tied to the task, including earlier starts, settings changes and closes, with `{"task_id": "TASK_ID", "forgotten": true}`. The operation key, tool and argument fingerprint remain for duplicate protection. Keep secrets out of keys.

Repeating the identical call returns that minimal receipt without running it again. Changing arguments under the same key gives `operation_conflict`. A fresh key targeting the missing task gives `not_found`. Project operations keep their own receipts.

The same transaction queues deletion of exclusively owned artifacts, task logs, schemas and associated temporary files. If the broker cannot establish ownership before commit, it can refuse with a retryable `state_conflict`. Restore private file access, verify the task still exists and retry with a fresh key.

After commit, physical deletion can remain pending, for example while a Windows reader holds a file open. The private deletion records contain file identifiers, attributes or digests without copying file contents. The broker retries across restarts, rechecking ownership and file identity. It skips artifacts still referenced by a task or project and files it detects have been replaced.

Upgrades minimize identifiable receipts for previously forgotten tasks. Older receipts or orphaned files can remain when ownership cannot be established. Forgetting leaves native Antigravity conversations, project files, managed worktrees, broker logs and backups in place. It offers no guarantee of forensic erasure.

## Local transport only

- The MCP client talks to `server.py serve` over stdin/stdout.
- `serve` talks to the background broker over a Unix socket in the private state folder (mode `0600`, peer checked with `SO_PEERCRED` on Linux and `getpeereid` on macOS) or a Windows named pipe with an owner-only DACL that rejects remote clients and checks the connecting process's user.
- The broker talks to `agy` over the child process's stdin/stdout.
- No network port is opened. Remote Control and Remote Agents are never used.

## Folder boundaries

- A project must be an absolute, existing folder that is not your home folder or a filesystem root.
- Two independent tasks never work in the same folder, or in folders inside each other, at the same time ([folder reservations](tools.md#folder-reservations)). Use a [worktree](usage.md#parallel-work-with-worktrees) for parallel work on one repository.
- Attachments (`context_files`, `images`) must be regular files inside the project; symbolic links and junctions are refused.

## The server's own Git

Managed worktree cleanup requires the original checkout's private receipt. A reused path alone cannot establish ownership. Keep the receipt until the broker reconciles the removal with SQLite. Tasks linked to the original checkout can retain access to handoff artifacts after cleanup. A replacement checkout does not inherit them. See [worktree recovery](troubleshooting.md#worktrees-and-diffs).

Worktrees, handoffs and `agy_diff` run Git with your system and personal Git configuration ignored, hooks and the file-system monitor disabled, no external diff or credential helpers, and no network protocols. Repositories whose own configuration could make Git run programs or read data from elsewhere (filters including Git LFS, `include`/`includeIf`, aliases, command settings such as `core.sshCommand`, partial clones, alternates, sparse checkouts) are refused with a plain message. The server never merges, pushes, rebases or deletes unsaved work, and it runs Git in a folder only while no task reserves it, because an agent can change `.git/config`.

By design, the server's Git never reads your personal or system Git configuration. This includes your personal `core.excludesFile` and `core.attributesFile`, and even a repository-local `core.excludesFile` or `core.attributesFile` setting is overridden; the server's Git honours only the repository's own `.gitignore` files and its shared exclude file `.git/info/exclude` for ignores. Git `agy_diff` output and worktree `handoff` patches preserve the exact bytes of untracked files that those repository rules do not ignore (without redaction, because patches are evidence and must apply cleanly; keeping handoffs tracked-only would silently drop newly created source files), and the server may hash or snapshot such files. Consequently, a local file hidden from ordinary `git status` only by your personal `core.excludesFile` (for example a local `.env` file) appears in full in `agy_diff` and `handoff`, and `cleanup` refuses (`worktree_refused`) while it exists without deleting it.

Put patterns that every contributor shares in `.gitignore`, and put machine-local patterns in the repository's shared exclude file. In a linked worktree `.git` is a pointer file, so locate the shared exclude file with `git rev-parse --git-path info/exclude` (all worktrees of the repository share it).

macOS / Linux:

```bash
echo "local-settings.env" >> "$(git rev-parse --git-path info/exclude)"
```

Windows (PowerShell):

```powershell
Add-Content -Path (git rev-parse --git-path info/exclude) -Value "local-settings.env"
```

## Reporting a vulnerability

See [SECURITY.md](../SECURITY.md).
