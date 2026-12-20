# Installation details

**English** · [简体中文](installation.zh-CN.md)

[Back to README](../README.md)

The [README](../README.md#installation) has the short version. This page covers other MCP clients, notes for each operating system, and installing as a Python package.

## The one rule

Antigravity MCP starts `agy` under the OS account that runs the broker. The CLI uses that account's sign-in or its [configured environment](configuration.md#antigravitys-own-settings).

- Install Antigravity CLI and sign in **on the same computer** that runs the MCP client.
- Sign in **as the same OS account** (not as root, not as another user).
- If the MCP client runs inside WSL, a container or over SSH, install and sign in to `agy` there.

From the source folder, check the installation as that account in the same environment.

```bash
agy --version
python3 server.py doctor
```

`doctor` requests the default model with `agy -p /model`. This starts no agent turn and spends no quota. Check [installation readiness and sign-in](troubleshooting.md#run-the-doctor-first) separately.

## Other MCP clients

For a local stdio client using the source folder, give it the full path to `server.py`.

```text
python3 /absolute/path/to/antigravity-mcp/server.py serve
```

(Windows: `py -3 C:\path\to\antigravity-mcp\server.py serve`.)

| Client | Where to add it |
|---|---|
| Claude Code | `claude mcp add --transport stdio --scope user antigravity -- python3 "$PWD/server.py" serve` |
| Claude Desktop | **Settings → Developer → Edit Config**, add the JSON from [examples/mcp.json](../examples/mcp.json), restart |
| Codex CLI | `codex mcp add antigravity -- python3 /absolute/path/to/antigravity-mcp/server.py serve` |
| Other clients | Their MCP configuration file, with the same command and arguments |

Desktop applications often start servers without your shell's `PATH`. If `doctor` cannot find `agy` in that environment, follow the [configuration steps](configuration.md#before-changing-settings) to set `agy_binary` to its absolute path.

## Windows notes

- Install Antigravity CLI with `irm https://antigravity.google/cli/install.ps1 | iex` in PowerShell, then open a new terminal so that `agy` is on `PATH`. `where.exe agy` shows its location; it must be the native `agy.exe` (the server refuses `.cmd`, `.bat` and `.ps1` launchers).
- Use the `py` launcher in commands: `py -3 server.py doctor`.
- The broker listens on a named pipe `\\.\pipe\antigravity-mcp-…` that only your user can open; remote connections are rejected.
- Antigravity's Auto mode and terminal sandbox need Windows 11 24H2 with the August 2026 update or later. On older versions Antigravity does not offer `mode: "auto"`.
- Long paths: keep the repository and your projects at reasonably short paths if your system does not have long-path support enabled.

## macOS notes

- Install with `curl -fsSL https://antigravity.google/cli/install.sh | bash`. `agy` stores its sign-in in the Keychain; the first run may ask for Keychain access.
- The broker's socket lives in the state folder. Its full path must fit in 100 bytes; the default `~/.local/state/antigravity-mcp` does. If you set a long `state_dir`, `doctor` tells you.
- Folder names are compared case-insensitively, because APFS usually is: `~/Code/App` and `~/code/app` count as the same folder.

## Linux notes

- Install with `curl -fsSL https://antigravity.google/cli/install.sh | bash`.
- Over SSH, `agy` cannot open a browser: it prints a link and asks you to paste a code. `agy acp --login` does the same without starting the terminal UI.
- Without a desktop session (no D-Bus), `agy` keeps its sign-in in a private file instead of the system keyring. That is Antigravity's own behaviour.
- Antigravity's terminal sandbox, and therefore Auto mode, needs unprivileged user namespaces. Distributions that restrict them through AppArmor (for example `kernel.apparmor_restrict_unprivileged_userns = 1`) do not get Auto mode.

## WSL

Treat WSL as a separate Linux computer. If Claude Code runs in WSL, install Python, Antigravity CLI and this server inside WSL, sign in to `agy` there, and use Linux paths. A Windows `agy.exe` cannot be used from WSL, and a WSL `agy` cannot be used from a Windows client.

## Installing as a Python package (optional)

`server.py` runs directly from the source folder. For the optional console command, activate your chosen Python environment. Run these commands in a fresh source extraction or a clean clone. Setuptools can reuse stale files from `build/` or `*.egg-info/` in a previously built tree.

```bash
python3 -m pip install .
antigravity-local-mcp --version
antigravity-local-mcp doctor --json
```

For this candidate, both `--version` and the diagnostic field `bridge_version` should show `0.2.0`. Check `agy_version` separately. With a custom configuration, run `antigravity-local-mcp --config /path/to/config.toml doctor --json`.

Use `antigravity-local-mcp serve` in your client configuration. Give desktop clients the absolute path to the installed command. You can also use `python3 -m antigravity_local_mcp serve` with the Python environment where you installed the package. The package is not published on PyPI.

## Running the broker by hand

The first tool call starts the broker if needed. These examples run from the source folder. For an installed package, replace `python3 server.py` with `antigravity-local-mcp`.

| Command | What it does |
|---|---|
| `python3 server.py start` | Starts the broker if it is not running |
| `python3 server.py status` | Starts the broker if needed and runs `agy_status`. Shows the broker, `agy`, live sessions and a page of pending request summaries in JSON |
| `python3 server.py stop` | Asks the broker to close sessions and waits for it to exit. Check [interrupted tasks](troubleshooting.md#after-a-restart) before resuming work |
| `python3 server.py doctor --json` | Checks the installation, state and selected endpoint without starting a broker. Omit `--json` for plain text |
| `python3 server.py review REQUEST_ID` | Shows a [pending request](troubleshooting.md#pending-questions-and-approvals) for your decision in an interactive terminal. Use its `request_id` from `agy_requests` |
| `python3 server.py call agy_list --args '{}'` | Calls one tool from the command line (`--args -` reads JSON from stdin) |

If you use `--config PATH` with `serve`, pass the same absolute path before every subcommand.

## Updating

Use this order for a bridge upgrade or a change to the configuration or launch environment. Changing `state_dir` selects a different socket or pipe. It does not move the database or stop the previous broker.

1. **Record the current endpoint.** Run `doctor --json` with the current installation and settings. Note `state_dir`, `endpoint`, `database_schema` and the running broker's `pid`, if present. Finish active work, check `agy_requests` and [reconcile uncertain tasks](usage.md#recovery). Quit all MCP clients and stdio adapters so they cannot restart the broker.
2. **Stop with the original configuration before editing anything.** Use the appropriate command below. For a running broker, verify `stopped: true` and the expected `pid`. If you see `stopped: false`, check the original endpoint with `doctor --json`. A different endpoint may have no broker while the original one is still running.
3. **Back up the entire stopped state directory.** Preserve owner-only access. Include `state.sqlite3`, any `state.sqlite3-wal`, `state.sqlite3-shm` or `state.sqlite3-journal` sidecars, artifacts, logs, schemas and private worktree receipts. Save the original configuration separately. Keep clients closed and avoid `status` and tool calls during backup.
4. **Apply the update.** Update the checkout (for example, `git pull` in a clean clone) or replace the extracted source. For a package installation, run `python3 -m pip install --upgrade .` from a fresh copy of the target source in the same Python environment. Apply any intended configuration changes.
5. **Check the new settings before the first tool call.** Run `doctor --json` in the intended environment and verify `state_dir` and `endpoint`. A new state directory can show `database_schema: null`. If you expected existing tasks, check the path before proceeding. Restart every MCP client and stdio adapter.
6. **Verify the running broker.** Call `agy_status` from each client and compare `broker.pid` and `broker.fingerprint`. Run `doctor --json` again. Verify the same broker, the intended `bridge_version` and `agy_version`, and `database_schema` matching `schema_version` (currently 6). Check `installation_ready`, `signed_in` and any findings.

For step 2, use the original interpreter or console command and the original settings file. These examples work from any directory once you substitute your own absolute paths. Omit `--config` and its path if you used the defaults.

| Installation | Example for macOS or Linux |
|---|---|
| Source | `'/path/to/python3' '/path/to/antigravity-mcp/server.py' --config '/path/to/config.toml' stop` |
| Installed package | `'/path/to/venv/bin/antigravity-local-mcp' --config '/path/to/config.toml' stop` |

In Windows PowerShell, use the call operator for quoted executables, for example `& 'C:\Tools\Python\python.exe' 'C:\Tools\antigravity-mcp\server.py' --config 'C:\Private\config.toml' stop`. For an installed package use the environment's `Scripts\antigravity-local-mcp.exe`.

For diagnostics or terminal review with the same installation and configuration, replace the final `stop` with `doctor --json` or `review REQUEST_ID`. Use the [pending request ID](troubleshooting.md#pending-questions-and-approvals) for review.

On the first broker startup, 0.2.0 [upgrades older databases transactionally](architecture.md#retention-and-upgrades), including schema 3 from 0.1.2. It preserves registrations, historical IDs and project aliases. The schema 6 migration processes all saved tasks in batches to build indexes. Review the [changes to continuation and error handling](../CHANGELOG.md#continuing-a-task) before resuming work. [Forgetting a task](troubleshooting.md#files-and-logs) changes what earlier operation keys return.

**To downgrade**, stop all clients and the current broker using its current configuration. Save the current stopped state separately. Restore the older bridge, its configuration and the **matching complete stopped-state backup** together. Older brokers reject newer schemas. Check Git branches and worktrees separately because restoring broker state leaves the repositories unchanged.

## Uninstalling

1. Finish work, quit all clients and [stop the broker with its original settings](#updating).
2. Remove the server from your client, for example `claude mcp remove antigravity --scope user`.
3. For a package installation, run `python3 -m pip uninstall antigravity-local-mcp` in its environment. Remove the source folder if you no longer need it.
4. If you no longer need the tasks, artifacts or managed worktree receipts, you may also remove the private `state_dir` identified by `doctor` and your settings file.

Antigravity's conversations remain in Antigravity's own history.
