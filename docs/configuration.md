# Configuration

**English** · [简体中文](configuration.zh-CN.md)

[Back to README](../README.md)

**No configuration file is needed.** Projects are chosen by the main agent at run time with `agy_projects` or a `workdir` argument, and Antigravity's own settings (models, permission rules, rules files, skills, MCP servers) stay in Antigravity.

Create a settings file only to change a default. See the [annotated configuration example](../config.example.toml). For a running installation, [stop the broker before creating or editing the file](#before-changing-settings).

## Where the file is

| System | Default path |
|---|---|
| macOS, Linux | `~/.config/antigravity-mcp/config.toml` (or `$XDG_CONFIG_HOME/antigravity-mcp/config.toml`) |
| Windows | `%APPDATA%\AntigravityMCP\config.toml` |

The default file is read when it exists. To select another file, pass `--config` before the command, for example `python3 /path/to/server.py --config /path/to/config.toml serve`. Use the same absolute configuration path for `stop`, `status`, `doctor` and `review`. See the [source and package commands](installation.md#running-the-broker-by-hand).

Keep the file private (`chmod 600` on macOS and Linux) and outside every project folder that you give to Antigravity. Unknown keys are errors, so a typo is never silently ignored.

## Settings

| Setting | Default | Description |
|---|---|---|
| `agy_binary` | `"agy"` | The Antigravity CLI program: a plain command name, looked up only in the absolute folders of `PATH`, or an absolute path. On Windows it must be the native `agy.exe`. See [How agy is found](#how-agy-is-found) |
| `state_dir` | `~/.local/state/antigravity-mcp` (macOS/Linux, or `$XDG_STATE_HOME/antigravity-mcp`); `%LOCALAPPDATA%\AntigravityMCP` (Windows) | Private folder for the broker's database, logs and socket. An absolute path. On macOS the socket path inside it must fit in 100 bytes, on Linux in 107 |
| `max_live_sessions` | `4` | How many `agy` processes may run at the same time (1–16). Each uses about 230 MB of memory and your Antigravity quota. When the limit is reached, the least recently used quiet task is closed (it can be resumed); if none can be closed, `agy_start` fails with `too_many_tasks` |
| `approval_relay` | `false` | If `true`, the main agent may grant an offered **one-time approval** on your behalf. Leave it off unless you fully trust the main agent. Antigravity's own Auto mode works independently |
| `idle_close_minutes` | `30` | Close an `agy` process after this many minutes without activity, when nothing reserves its folder. The next `agy_send` reopens the conversation. `0` keeps processes open until the task is closed |
| `background_quiet_seconds` | `15` | After the agent's own background activity, how long without updates before it counts as settled |
| `subagent_stall_seconds` | `300` | Quiet time before the server can warn of a [possible subagent wait](usage.md#background-work-and-native-subagents). Check `agy_requests` for actual questions or permissions |
| `worktrees` | `true` | Enables `agy_worktrees` and the `worktree` argument of `agy_start` (needs Git 2.36 or newer) |
| `worktree_root` | not set | Where new worktrees go instead of `REPO.worktrees/NAME` next to the repository. An absolute folder of its own |
| `disable_telemetry` | `false` | Adds Antigravity's documented `--disable-telemetry` flag when the server starts `agy acp` |
| `git_binary` | `"git"` | The Git program used for worktrees and diffs; same lookup rules as `agy_binary` |

Example:

```toml
# ~/.config/antigravity-mcp/config.toml
agy_binary = "/home/me/.local/bin/agy"
max_live_sessions = 2
idle_close_minutes = 60
worktree_root = "/home/me/worktrees"
```

On Windows, use TOML single-quoted strings so that backslashes need no escaping:

```toml
agy_binary = 'C:\Users\me\AppData\Local\Programs\agy\agy.exe'
```

Paths in the settings file must **not** start with `~`: `state_dir` and `worktree_root` must be absolute paths, and `agy_binary` and `git_binary` must be an absolute path or a plain command name looked up in `PATH` (values starting with `~`, such as `agy_binary = "~/.local/bin/agy"` or `state_dir = "~/state"`, are rejected at startup with `invalid_arguments`). The `--config` file path on the command line and folder arguments of the tools (for example `workdir`, `path` and `repo`, which must still be absolute after expansion and must not be your home folder itself) do expand a leading `~`. Environment variables such as `$HOME` or `%USERPROFILE%` are never expanded.

## Before changing settings

Each stdio adapter keeps the configuration fingerprint and endpoint it loaded at startup. An existing client may keep talking to the old broker after a file edit. A new client with different settings at the same endpoint can get `broker_identity_mismatch`. A different `state_dir` selects a separate endpoint and database, leaving the old broker and its tasks in place.

Follow the [upgrade checklist and stop commands](installation.md#updating). Finish or reconcile work, quit all clients and stop the broker with the **original configuration and environment**. Back up the entire protected state directory while stopped. Then change settings, restart every client and stdio adapter, and verify the endpoint with `doctor --json` and the running configuration with `agy_status`.

## How agy is found

- **A plain command name** such as `agy` (the default) is searched only in `PATH` entries that are absolute paths. Empty and relative entries such as `.` are skipped, so an `agy` file in whatever folder your MCP client starts in is never picked up. On macOS and Linux the file must be executable.
- **An absolute path** works when your MCP client does not see the same `PATH` as your terminal (common with desktop apps). Find it with `which agy` (macOS, Linux) or `where.exe agy` (Windows).
- A relative path such as `./agy` is rejected, because the broker runs from a different folder.
- On Windows, `.cmd`, `.bat` and `.ps1` launchers are refused; use the native `agy.exe`.

When the resolved executable changes, the broker refreshes its version and capability information. Check `agy_status` after upgrading. Both engines need a recognizable `agy` version of 1.5.0 or newer. [Headless follow-ups](tools.md#native-identity-and-history-replay) require stable 1.5.20 or newer.

## Antigravity's own settings

The server leaves Antigravity's global settings and permission rules in place. Task settings can override defaults for that conversation. Use `agy_capabilities` to check the options offered to an ACP task before changing its [mode, model or effort](tools.md#acp-settings).

- **Permission rules** (`/permissions`, or `permissions.allow` / `ask` / `deny` in `~/.gemini/antigravity-cli/settings.json`) decide which actions ask. Allow rules are the safe way to get fewer prompts.
- **Agent Mode** (`/config`) is the default mode of new tasks when `agy_start` has no `mode` argument.
- **Rules, skills, plugins, MCP servers and custom agents** are managed by `agy`. Check `agy_skills` and `agy_agents` with an absolute `workdir` or a registered `project_id`. [Discovery](tools.md#discovering-a-folder) leaves the project list unchanged.
- **Sign-in method.** The CLI manages sign-in for your OS account. For a Gemini API key (`GEMINI_API_KEY`) or Google Cloud credentials (`AGY_ADC_AUTH=true`), [stop the broker first](#before-changing-settings). Set the variables in the environment that launches the clients and broker. Keep credentials out of TOML and tool arguments. The first process to start the broker supplies its environment, so check [sign-in evidence](troubleshooting.md#run-the-doctor-first) from that environment and from your client.
