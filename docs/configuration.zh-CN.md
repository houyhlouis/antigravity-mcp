<a name="configuration"></a>

# 配置

[English](configuration.md) · **简体中文**

[返回 README](../README.zh-CN.md)

**无需配置文件即可使用**。主智能体在运行时通过 `agy_projects` 或 `workdir` 参数选择项目。模型、权限规则、规则文件、技能和 MCP 服务器等 Antigravity 自身的设置仍由 Antigravity 管理。

只有需要更改默认值时才需要创建配置文件。请参阅[带注释的配置示例](../config.example.zh-CN.toml)。如果服务已在运行，请[先停止后台代理进程（broker），再创建或编辑配置文件](#before-changing-settings)。

<a name="where-the-file-is"></a>

## 配置文件位置

| 系统 | 默认路径 |
|---|---|
| macOS、Linux | `~/.config/antigravity-mcp/config.toml`（或 `$XDG_CONFIG_HOME/antigravity-mcp/config.toml`） |
| Windows | `%APPDATA%\AntigravityMCP\config.toml` |

如果默认配置文件存在，服务器会读取它。要选择其他文件，请在子命令前传入 `--config`，例如 `python3 /path/to/server.py --config /path/to/config.toml serve`。对 `stop`、`status`、`doctor` 和 `review` 使用同一个配置文件的绝对路径。详见[源码安装和软件包安装对应的命令](installation.zh-CN.md#running-the-broker-by-hand)。

请将配置文件设为仅自己可访问（在 macOS 和 Linux 上使用 `chmod 600`），并存放在交给 Antigravity 的所有项目文件夹之外。遇到未知的配置项，服务器会报错，避免拼写错误被悄悄忽略。

<a name="settings"></a>

## 配置项

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `agy_binary` | `"agy"` | Antigravity CLI 的可执行程序。可填写命令名（仅在 `PATH` 中以绝对路径指定的目录内查找）或绝对路径。Windows 上必须使用原生的 `agy.exe`。详见[如何查找 agy](#how-agy-is-found) |
| `state_dir` | macOS/Linux 使用 `~/.local/state/antigravity-mcp`（或 `$XDG_STATE_HOME/antigravity-mcp`），Windows 使用 `%LOCALAPPDATA%\AntigravityMCP` | 存放代理进程的数据库、日志和套接字的私有目录，必须使用绝对路径。目录内套接字路径的长度上限在 macOS 上是 100 字节，Linux 上则是 107 |
| `max_live_sessions` | `4` | 可同时运行的 `agy` 进程数（1–16）。每个进程约占用 230 MB 内存，并消耗你的 Antigravity 配额。达到上限时，服务器会在没有活动的任务中关闭最久未使用的一个（之后可以恢复）。如果没有可关闭的任务，`agy_start` 会失败并返回 `too_many_tasks` |
| `approval_relay` | `false` | 设为 `true` 后，如果有**单次授权**选项，主智能体可以代你批准。除非你完全信任主智能体，否则请保持关闭。Antigravity 自带的 Auto 模式独立运行 |
| `idle_close_minutes` | `30` | 如果文件夹没有被占用，`agy` 进程在连续空闲指定分钟数后关闭。下次调用 `agy_send` 时会重新打开对话。设为 `0` 可让进程一直运行，直到任务关闭 |
| `background_quiet_seconds` | `15` | 智能体在后台自行工作后，连续多久没有更新才视为活动已结束 |
| `subagent_stall_seconds` | `300` | 连续多久没有更新后，服务器可以发出[子智能体可能正在等待的警告](usage.zh-CN.md#background-work-and-native-subagents)。请用 `agy_requests` 核实是否有问题或权限请求 |
| `worktrees` | `true` | 启用 `agy_worktrees` 工具和 `worktree` 参数（用于 `agy_start`）。需要 Git 2.36 或更高版本 |
| `worktree_root` | 未设置 | 为新工作树另选存放目录，取代仓库旁的 `REPO.worktrees/NAME`。必须指定一个独立目录的绝对路径 |
| `disable_telemetry` | `false` | 添加 Antigravity 文档中的 `--disable-telemetry` 标志，在服务器启动 `agy acp` 时生效 |
| `git_binary` | `"git"` | 操作工作树和查看差异时使用的 Git 程序，查找规则与 `agy_binary` 相同 |

配置示例

```toml
# ~/.config/antigravity-mcp/config.toml
agy_binary = "/home/me/.local/bin/agy"
max_live_sessions = 2
idle_close_minutes = 60
worktree_root = "/home/me/worktrees"
```

Windows 上使用 TOML 单引号字符串即可省去反斜杠转义。

```toml
agy_binary = 'C:\Users\me\AppData\Local\Programs\agy\agy.exe'
```

配置文件中的路径**不得**以 `~` 开头。`state_dir` 和 `worktree_root` 必须是绝对路径，`agy_binary` 和 `git_binary` 必须是绝对路径或能在 `PATH` 中找到的命令名。如果值以 `~` 开头，例如 `agy_binary = "~/.local/bin/agy"` 或 `state_dir = "~/state"`，服务器会在启动时拒绝这些设置并返回 `invalid_arguments`。命令行中 `--config` 指定的文件路径和工具的文件夹参数（如 `workdir`、`path` 和 `repo`）则会展开开头的 `~`。文件夹参数展开后仍须是绝对路径，且不能指向你的主目录本身。`$HOME`、`%USERPROFILE%` 等环境变量一律不会展开。

<a name="before-changing-settings"></a>

## 更改设置前

每个 stdio 适配器会保留启动时加载的配置指纹和端点。编辑文件后，原有客户端可能仍在与旧代理进程通信。新客户端如果在同一端点使用了不同的设置，可能会收到 `broker_identity_mismatch`。更改 `state_dir` 会选用独立的端点和数据库，原代理进程和任务仍会保留。

请按[升级检查清单和停止命令](installation.zh-CN.md#updating)操作。先完成工作或核对状态，退出所有客户端，再使用**原配置和原环境**停止代理进程。在代理进程停止期间，完整备份受保护的状态目录。然后更改设置，重启所有客户端和 stdio 适配器，用 `doctor --json` 核验端点，用 `agy_status` 核验运行中的配置。

<a name="how-agy-is-found"></a>

## 如何查找 agy

- **只填写命令名**时，例如使用默认值 `agy`，服务器只在 `PATH` 中以绝对路径指定的目录内查找。它会跳过空条目和 `.` 等相对路径，因此不会因 MCP 客户端从某个目录启动就选用其中的 `agy` 文件。在 macOS 和 Linux 上，该文件必须有可执行权限。
- 如果 MCP 客户端和终端使用的 `PATH` 不同（桌面应用常见），请填写**绝对路径**。用 `which agy`（macOS、Linux）或 `where.exe agy`（Windows）查找该路径。
- 代理进程从另一个目录运行，因此会拒绝 `./agy` 等相对路径。
- 在 Windows 上，服务器会拒绝 `.cmd`、`.bat` 和 `.ps1` 启动脚本。请使用原生的 `agy.exe`。

查找到的可执行文件发生变化时，代理进程会刷新版本信息和功能列表。升级后请检查 `agy_status`。两种引擎都要求 `agy` 版本可识别，且为 1.5.0 或更高版本。[向无头任务发送后续消息](tools.zh-CN.md#native-identity-and-history-replay)需要 1.5.20 或更高的稳定版。

<a name="antigravitys-own-settings"></a>

## Antigravity 自身的设置

服务器保留 Antigravity 的全局设置和权限规则。任务设置可以覆盖该对话的默认值。更改 ACP 任务的[权限模式、模型或思考深度](tools.zh-CN.md#acp-settings)前，请用 `agy_capabilities` 查看该任务提供的选项。

- **权限规则**决定哪些操作需要询问。可通过 `/permissions` 设置，也可配置 `permissions.allow` / `ask` / `deny`（位于 `~/.gemini/antigravity-cli/settings.json`）。设置允许规则可以安全地减少询问次数。
- **Agent Mode**（`/config`）用于设置新任务的默认模式。调用 `agy_start` 时省略 `mode` 参数即可使用该模式。
- **规则、技能、插件、MCP 服务器和自定义智能体**由 `agy` 管理。向 `agy_skills` 和 `agy_agents` 传入绝对路径 `workdir` 或已注册的 `project_id` 即可查看。[查询文件夹中的配置](tools.zh-CN.md#discovering-a-folder)不会更改项目列表。
- **登录方式**由 CLI 针对你的操作系统账号管理。如果使用 Gemini API 密钥（`GEMINI_API_KEY`）或 Google Cloud 凭据（`AGY_ADC_AUTH=true`），请[先停止代理进程](#before-changing-settings)。在启动客户端和代理进程的环境中设置变量。请勿将凭据写入 TOML 文件或作为工具参数传递。代理进程会继承最先启动它的那个进程的环境，请在该环境和客户端中分别[核实登录状态](troubleshooting.zh-CN.md#run-the-doctor-first)。
