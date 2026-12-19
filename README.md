# Antigravity MCP

**English** · [简体中文](README.zh-CN.md)

**Let Claude Code (or another MCP client) hand coding work to Google's Antigravity CLI on your computer, and keep a two-way conversation with it.**

Antigravity MCP is a small local MCP server. It turns the [Antigravity CLI](https://antigravity.google/product/antigravity-cli) (`agy`) on your computer into persistent coding subagents for your main AI agent:

- **Persistent conversations.** Start a task, follow its progress, send follow-ups, steer or interrupt a running turn, and resume after a restart.
- **Task settings.** Choose a model, thinking level and permission mode. Check `agy_models` for account defaults and `agy_capabilities` for the options and slash commands last offered to your ACP task. Use `agy_agents` and `agy_skills` to [explore a folder without registering it](docs/tools.md#discovering-a-folder).
- **Two-way communication.** When the Antigravity agent asks a question, the main agent answers it.
- **Approvals.** Antigravity's permission engine decides what needs approval. By default, the main agent can deny a request and only you can grant it. Antigravity's own Auto mode is available where the CLI offers it.
- **Parallel work in Git worktrees.** Give each task its own worktree, then take the result as a reviewable patch.
- **Account limits.** Shows quota when available, never retries a failed turn on its own, and runs at most four Antigravity sessions at once by default.
- **No extra dependencies.** Python standard library only. Windows, macOS and Linux, local pipes and sockets only (never a network port).

The bridge runs the official CLI through [`agy acp`](https://antigravity.google/docs/cli/acp/), [headless mode](https://antigravity.google/docs/cli/headless) and documented CLI commands. The CLI manages authentication. See [Terms of use](#terms-of-use).

This guide covers **0.2.0 (unreleased)**. If you have existing tasks, read the [upgrade notes](CHANGELOG.md#upgrading-from-012) and [back up your state](docs/installation.md#updating) before starting the new broker.

## Contents

- [Requirements](#requirements)
- [Installation](#installation)
- [Your first task](#your-first-task)
- [Approvals and questions](#approvals-and-questions)
- [Terms of use](#terms-of-use)
- [Updating and uninstalling](#updating-and-uninstalling)
- [Troubleshooting](#troubleshooting)
- [How it works](#how-it-works)
- [Documentation](#documentation)
- [Development](#development)

## Requirements

| You need | Version | Check with |
|---|---|---|
| Python | 3.11 or newer | `python3 --version` (Windows: `py -3 --version`) |
| Antigravity CLI | 1.5.0 or newer. [Headless follow-ups](docs/usage.md#headless-tasks-and-structured-output) require stable 1.5.20 or newer | `agy --version` |
| An Antigravity sign-in | Google account, Gemini Enterprise, Gemini API key or Google Cloud credentials | run `agy` once |
| An MCP client | Claude Code, Claude Desktop, or another stdio client | |
| Git (only for worktrees) | 2.36 or newer | `git --version` |

**Antigravity CLI must be installed and signed in on the same computer and under the same OS account that runs the MCP server.** For API keys or Cloud credentials, check the [launch environment](docs/configuration.md#antigravitys-own-settings).

## Installation

The steps below use Claude Code. For other clients, see [Step 5](#step-5-connect-your-mcp-client) and [docs/installation.md](docs/installation.md).

### Step 1: Install Python

- **Windows:** install Python 3.11+ from [python.org](https://www.python.org/downloads/) and tick **Add python.exe to PATH**. This also installs the `py` launcher used below.
- **macOS:** `brew install python`, or the installer from python.org.
- **Linux:** your distribution's package, for example `sudo apt install python3`.

### Step 2: Install and sign in to Antigravity CLI

Follow [Google's quickstart](https://antigravity.google/docs/getting-started). In short:

macOS / Linux:

```bash
curl -fsSL https://antigravity.google/cli/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://antigravity.google/cli/install.ps1 | iex
```

Then open a **new** terminal, run `agy` once and sign in. Over SSH, `agy` prints a link and asks for a code; alternatively run `agy acp --login`. Check:

```bash
agy --version
```

### Step 3: Download Antigravity MCP

Get the code from the [antigravity-mcp repository](https://github.com/houyhlouis/antigravity-mcp) and keep the folder in a permanent place (for example `~/tools/antigravity-mcp` or `C:\Tools\antigravity-mcp`), because your MCP client runs the server from there.

```bash
git clone https://github.com/houyhlouis/antigravity-mcp.git
cd antigravity-mcp
```

The clone starts on the default branch. To try the candidate, select the revision containing this guide on GitHub and use **Code → Download ZIP**. For a published version, use **Source code (zip)** from the [latest release](https://github.com/houyhlouis/antigravity-mcp/releases/latest) and follow its bundled README. Extract the ZIP into a fresh folder. You can run `server.py` directly.

### Step 4: Check that it works

In the `antigravity-mcp` folder:

```bash
python3 server.py --version
python3 server.py doctor
```

On Windows use `py -3` instead of `python3`. `doctor` checks Python, the state folder, `agy` and ACP support without starting a broker or spending quota. Check both `installation_ready` and `signed_in`. If sign-in is unknown, [check the reason](docs/troubleshooting.md#run-the-doctor-first).

### Step 5: Connect your MCP client

**Claude Code.** Run this inside the `antigravity-mcp` folder.

macOS / Linux:

```bash
claude mcp add --transport stdio --scope user antigravity -- python3 "$PWD/server.py" serve
```

Windows (PowerShell):

```powershell
claude mcp add --transport stdio --scope user antigravity -- py -3 "$PWD\server.py" serve
```

Check with `claude mcp list` or `/mcp` inside Claude Code: `antigravity` should be connected.

**Claude Desktop and other clients.** Add this to the client's MCP configuration and restart it:

```json
{
  "mcpServers": {
    "antigravity": {
      "command": "python3",
      "args": ["/absolute/path/to/antigravity-mcp/server.py", "serve"]
    }
  }
}
```

On Windows use `"command": "py"` and `"args": ["-3", "C:\\Tools\\antigravity-mcp\\server.py", "serve"]`. Ready-made files: [examples/mcp.json](examples/mcp.json) and [examples/mcp.windows.json](examples/mcp.windows.json).

### Step 6 (optional): Teach your agent the workflow

Copy [examples/CLAUDE.md](examples/CLAUDE.md) into your project's `CLAUDE.md` (or your agent's instructions). It explains polling, questions, approvals and worktrees.

No configuration file is needed. Optional settings are described in [docs/configuration.md](docs/configuration.md).

## Your first task

Ask your main agent in plain language:

```text
Use Antigravity in this project to find out why the tests fail and fix them.
Keep me updated and answer its questions.
```

```text
Start two Antigravity tasks in separate worktrees: one tries approach A, the
other approach B. Show me both patches when they are done.
```

```text
Continue the same Antigravity conversation: add a --json flag and run the tests again.
```

Your main agent starts work with `agy_start`, watches the returned `task_id` with `agy_events`, then reads `agy_get` with `view: "result"`. A successful read can reveal a failed turn. Check the outcome and the evidence before relying on the answer.

If a question or permission comes up, `agy_requests` shows the full prompt. The main agent can answer questions with `agy_respond` or ask you to decide with `agy_review_request`. See the [usage guide](docs/usage.md#choosing-a-tool) to find an earlier turn, continue a local task or import an Antigravity conversation.

For [headless tasks](docs/usage.md#headless-print-deadlines), `agy_start` and `agy_send` each accept an optional `timeout_seconds` (integer, minimum 1). The bridge passes `--print-timeout` to `agy` for that turn only. Later turns inherit no deadline.

## Approvals and questions

Antigravity asks before actions that its [permission rules](https://antigravity.google/docs/permissions) do not allow, for example most terminal commands in `default` mode. The server turns each prompt into a pending request:

| Who | May |
|---|---|
| The main agent | Always **deny**. Answer the Antigravity agent's **questions** |
| You | **Allow** or deny in your MCP client's prompt (`agy_review_request`) or in your own interactive terminal |
| Antigravity's Auto mode (`mode: "auto"`) | Let Antigravity's own reviewer decide, where Antigravity offers Auto mode |

If the client cannot show the form, the request stays pending. For `human_review_required`, check the [terminal review command](docs/troubleshooting.md#pending-questions-and-approvals) in `error.next_steps` and run it yourself.

The main agent can grant one-time approvals only if you set `approval_relay = true` in the [settings file](docs/configuration.md). The server never uses `--dangerously-skip-permissions`.

## Terms of use

Section 6 of [Google's Antigravity Additional Terms](https://antigravity.google/terms/) permits running the unmodified official runtime through supported interfaces. These include [ACP clients](https://antigravity.google/docs/cli/acp/), supported CLI and headless calls, and another agent harness invoking Antigravity as a tool or subagent.

The terms restrict using credentials or entitlements directly outside the runtime, modifying or bypassing it, proxying raw model access for another agent loop or inference backend, and sharing, pooling or reselling individual entitlements.

Check the terms that apply to your account, including administrator terms for business or Cloud use. Account limits and [permission checks](docs/security.md) still apply. Supervise the agents you start. This is an independent project with no Google affiliation or endorsement.

## Updating and uninstalling

**Before updating**, finish or reconcile active work, quit all MCP clients and stop the broker with its **original configuration**. Back up the entire protected state directory while stopped. Only then update the files or settings. The first broker startup [migrates older databases to schema 6](docs/architecture.md#retention-and-upgrades). Restart all clients and verify the broker with [the upgrade checklist](docs/installation.md#updating). A downgrade requires the matching stopped-state backup.

**To uninstall**, stop the broker with the same configuration, remove the server from your client (`claude mcp remove antigravity --scope user` for Claude Code) and follow the [removal steps](docs/installation.md#uninstalling). Antigravity's own conversations stay in Antigravity.

## Troubleshooting

| Problem | What to do |
|---|---|
| Anything unclear | `python3 server.py doctor` |
| `agy executable not found` | Make sure `agy --version` works in a new terminal, or set `agy_binary` to its full path in the [settings file](docs/configuration.md) |
| `not_signed_in` | Run `agy` in a terminal on this computer as the same OS account and sign in (over SSH: `agy acp --login`) |
| `quota_exhausted` | Check `agy_usage` for a reset time if available. Wait for quota to reset |
| A task stays `waiting` | Check `agy_requests` for pending questions or approvals |
| A folder stays reserved after a task finished | The task may still have background work, native subagents, an unconfirmed close, or recovery state. Check `claims` in `agy_get` and release an owned session with `agy_close` |

More in [docs/troubleshooting.md](docs/troubleshooting.md).

## How it works

```mermaid
flowchart LR
    A[Main agent<br/>e.g. Claude Code] <-->|MCP over stdio| B[server.py serve]
    B <-->|private local socket / pipe| C[Background broker]
    C <-->|ACP over stdio| D["agy acp<br/>(one per task)"]
    D --> E[Your project]
```

The MCP server that your client starts is a thin adapter. A background *broker* owns the `agy` processes, stores tasks and events in a private SQLite database, and keeps running when the client disconnects, so a reconnecting client can catch up. See [architecture](docs/architecture.md) and [security](docs/security.md).

## Documentation

| Guide | What it covers |
|---|---|
| [Installation details](docs/installation.md) | Other MCP clients, Windows and macOS notes, package install |
| [Usage guide](docs/usage.md) | The task workflow, approvals, worktrees, headless runs, recovery |
| [Tool reference](docs/tools.md) | All tools, their arguments, task states and errors |
| [Configuration](docs/configuration.md) | Optional settings file |
| [Troubleshooting](docs/troubleshooting.md) | Common errors and fixes |
| [Security](docs/security.md) | Trust model, approvals, stored data, terms |
| [Architecture](docs/architecture.md) | Components, message flow and guarantees |
| [Limitations](docs/limitations.md) | What is not supported, and why |
| [Development](docs/development.md) | Tests, CI, live checks and releases |
| [Changelog](CHANGELOG.md) | Release notes |

## Development

```bash
python3 scripts/run_tests.py
```

The offline suite uses a simulated `agy` and no quota. CI runs it on Windows, macOS and Linux with Python 3.11 and 3.14. See [docs/development.md](docs/development.md) for test instructions, [validation results by version](docs/development.md#validation-status) and the [offline storage benchmark](docs/development.md#storage-benchmark).

## License

[MIT](LICENSE)
