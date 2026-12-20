<a name="installation-details"></a>

# 安装详解

[English](installation.md) · **简体中文**

[返回 README](../README.zh-CN.md)

[README](../README.zh-CN.md#installation) 中有简明安装步骤。本页介绍其他 MCP 客户端的接入方法、各操作系统的注意事项，以及如何以 Python 包的形式安装。

<a name="the-one-rule"></a>

## 安装和登录时使用同一环境

Antigravity MCP 使用运行后台代理进程（broker）的操作系统账号启动 `agy`。CLI 使用该账号的登录信息或[已配置的环境](configuration.zh-CN.md#antigravitys-own-settings)。

- 在运行 MCP 客户端的**同一台计算机上**安装并登录 Antigravity CLI。
- 使用**同一操作系统账号**登录，不要使用 root 或其他用户的账号。
- 如果 MCP 客户端在 WSL、容器中或通过 SSH 远程运行，请在对应环境中安装并登录 `agy`。

在同一环境中使用该账号，进入源码目录检查安装情况。

```bash
agy --version
python3 server.py doctor
```

`doctor` 通过 `agy -p /model` 查询默认模型。此操作不会启动智能体轮次，也不消耗配额。请分别检查[安装是否就绪以及是否已登录](troubleshooting.zh-CN.md#run-the-doctor-first)。

<a name="other-mcp-clients"></a>

## 其他 MCP 客户端

如果本地 stdio 客户端从源码目录启动服务器，请为它指定 `server.py` 的完整路径。

```text
python3 /absolute/path/to/antigravity-mcp/server.py serve
```

（在 Windows 上使用 `py -3 C:\path\to\antigravity-mcp\server.py serve`。）

| 客户端 | 添加方法 |
|---|---|
| Claude Code | `claude mcp add --transport stdio --scope user antigravity -- python3 "$PWD/server.py" serve` |
| Claude Desktop | 依次选择 **Settings → Developer → Edit Config**，添加 [examples/mcp.json](../examples/mcp.json) 中的 JSON，再重启客户端 |
| Codex CLI | `codex mcp add antigravity -- python3 /absolute/path/to/antigravity-mcp/server.py serve` |
| 其他客户端 | 在客户端的 MCP 配置文件中填写相同的命令和参数 |

桌面应用启动服务器时，往往不会继承 shell 的 `PATH`。如果 `doctor` 在该环境中找不到 `agy`，请按[配置步骤](configuration.zh-CN.md#before-changing-settings)将 `agy_binary` 设为其绝对路径。

<a name="windows-notes"></a>

## Windows 注意事项

- 在 PowerShell 中运行 `irm https://antigravity.google/cli/install.ps1 | iex` 安装 Antigravity CLI。再打开一个新终端，让包含 `agy` 的 `PATH` 生效。用 `where.exe agy` 查看程序位置。它必须是原生的 `agy.exe`，服务器会拒绝 `.cmd`、`.bat` 和 `.ps1` 启动脚本。
- 在命令中使用 `py` 启动器，例如 `py -3 server.py doctor`。
- 代理进程监听命名管道 `\\.\pipe\antigravity-mcp-…`。只有你的账号能打开该管道，远程连接会被拒绝。
- Antigravity 的 Auto 模式和终端沙箱需要已安装 2026 年八月更新的 Windows 11 24H2 或更高版本。在更早的系统版本上，Antigravity 不提供 `mode: "auto"`。
- 如果系统未启用长路径支持，请尽量缩短仓库和项目的路径。

<a name="macos-notes"></a>

## macOS 注意事项

- 运行 `curl -fsSL https://antigravity.google/cli/install.sh | bash` 安装。`agy` 将登录信息保存在钥匙串中，首次运行时可能会请求访问钥匙串。
- 代理进程的套接字位于状态目录中。完整路径不得超过 100 字节，默认目录 `~/.local/state/antigravity-mcp` 符合要求。如果设置的 `state_dir` 过长，`doctor` 会提示你。
- APFS 通常不区分大小写，因此比较文件夹名称时也不区分大小写。`~/Code/App` 和 `~/code/app` 视为同一个文件夹。

<a name="linux-notes"></a>

## Linux 注意事项

- 运行 `curl -fsSL https://antigravity.google/cli/install.sh | bash` 安装。
- 通过 SSH 连接时，`agy` 无法打开浏览器。它会显示一个链接，提示你粘贴验证码。`agy acp --login` 也能这样登录，且无需启动终端界面。
- 没有桌面会话（无 D-Bus）时，`agy` 会将登录信息保存在私有文件中，不使用系统密钥环。这是 Antigravity 自身的行为。
- Antigravity 的终端沙箱需要非特权用户命名空间，因此 Auto 模式也依赖这一功能。如果发行版通过 AppArmor 限制这种命名空间（例如设置了 `kernel.apparmor_restrict_unprivileged_userns = 1`），就无法使用 Auto 模式。

## WSL

把 WSL 当作独立的 Linux 计算机。如果 Claude Code 在 WSL 中运行，请在 WSL 中安装 Python、Antigravity CLI 和本服务器，在其中登录 `agy`，并使用 Linux 路径。WSL 不能使用 Windows 的 `agy.exe`，Windows 客户端也不能使用 WSL 中的 `agy`。

<a name="installing-as-a-python-package-optional"></a>

## 安装为 Python 包（可选）

可以从源码目录直接运行 `server.py`。如果还想使用控制台命令，请先激活所选的 Python 环境，在新解压的源码目录或干净的克隆目录中运行以下命令。若使用之前构建过的目录，Setuptools 可能会复用 `build/` 或 `*.egg-info/` 中的过期文件。

```bash
python3 -m pip install .
antigravity-local-mcp --version
antigravity-local-mcp doctor --json
```

对于这个候选版本，`--version` 和诊断字段 `bridge_version` 都应显示 `0.2.0`。请单独检查 `agy_version`。如果使用自定义配置，请运行 `antigravity-local-mcp --config /path/to/config.toml doctor --json`。

在客户端配置中使用 `antigravity-local-mcp serve`。对于桌面客户端，请填写已安装命令的绝对路径。也可以在安装该包的 Python 环境中使用 `python3 -m antigravity_local_mcp serve`。此包尚未在 PyPI 上发布。

<a name="running-the-broker-by-hand"></a>

## 手动运行代理进程

首次调用工具时，系统会按需启动代理进程。以下示例均从源码目录运行。如果已安装 Python 包，请将 `python3 server.py` 替换为 `antigravity-local-mcp`。

| 命令 | 作用 |
|---|---|
| `python3 server.py start` | 如果代理进程尚未运行，就启动它 |
| `python3 server.py status` | 按需启动代理进程，然后运行 `agy_status`。以 JSON 格式显示代理进程、`agy`、活跃会话的信息和一页待处理请求摘要 |
| `python3 server.py stop` | 要求代理进程关闭会话并等待它退出。恢复工作前，请检查[被中断的任务](troubleshooting.zh-CN.md#after-a-restart) |
| `python3 server.py doctor --json` | 检查安装情况、状态和所选端点，不启动代理进程。省略 `--json` 可获取纯文本输出 |
| `python3 server.py review REQUEST_ID` | 在交互式终端中显示[待处理请求](troubleshooting.zh-CN.md#pending-questions-and-approvals)，由你决定如何处理。请使用对应的 `request_id`，可从 `agy_requests` 获取 |
| `python3 server.py call agy_list --args '{}'` | 从命令行调用一个工具（`--args -` 从标准输入读取 JSON） |

如果启动时在 `--config PATH` 后接 `serve`，请在每个子命令前传入相同的绝对路径。

<a name="updating"></a>

## 更新

升级桥接服务、更改配置或调整启动环境时，请按以下顺序操作。更改 `state_dir` 会选用另一个套接字或管道，不会移动数据库，也不会停止原来的代理进程。

1. **记录当前端点**。使用当前安装的版本和设置运行 `doctor --json`。记下 `state_dir`、`endpoint`、`database_schema`，以及正在运行的代理进程的 `pid`（如有）。完成正在进行的工作，检查 `agy_requests` 并[核对状态不确定的任务](usage.zh-CN.md#recovery)。退出所有 MCP 客户端和 stdio 适配器，以免它们重启代理进程。
2. **在做任何改动前，先用原配置停止代理进程**。根据安装方式选择下方相应的命令。如果代理进程正在运行，确认返回了 `stopped: true`，且 `pid` 符合预期。如果返回 `stopped: false`，请用 `doctor --json` 检查原端点。即使其他端点没有代理进程，原端点上的代理进程也可能仍在运行。
3. **在代理进程停止后备份整个状态目录**。保留仅限所有者访问的权限。备份应涵盖 `state.sqlite3`、所有相关的 `state.sqlite3-wal`、`state.sqlite3-shm` 或 `state.sqlite3-journal` 附属文件、产物、日志、架构文件和工作树的私有回执。另行保存原配置。备份期间保持所有客户端关闭，避免运行 `status` 或调用工具。
4. **应用更新**。更新检出目录（例如在干净的克隆目录中执行 `git pull`）或替换解压出的源码。如果以 Python 包的形式安装，请用原来的 Python 环境，在全新解压或克隆的目标版本源码目录中运行 `python3 -m pip install --upgrade .`。按计划更改配置。
5. **在首次调用工具前检查新设置**。在预期环境中运行 `doctor --json`，核对 `state_dir` 和 `endpoint`。新的状态目录可能显示 `database_schema: null`。如果你预期能看到原有任务，请先核对路径，再继续操作。重启每个 MCP 客户端和 stdio 适配器。
6. **核验正在运行的代理进程**。在每个客户端中调用 `agy_status`，对比 `broker.pid` 和 `broker.fingerprint`。再次运行 `doctor --json`。确认连接的是同一代理进程，`bridge_version` 和 `agy_version` 符合预期，`database_schema` 与 `schema_version` 一致（当前为 6）。查看 `installation_ready`、`signed_in` 和其他诊断结果。

执行第 2 步时，请使用原来的解释器或控制台命令和原配置文件。将以下示例中的路径替换为你自己的绝对路径后，即可在任意目录中运行。如果一直使用默认配置，请省略 `--config` 及其路径。

| 安装方式 | macOS 或 Linux 示例 |
|---|---|
| 源码 | `'/path/to/python3' '/path/to/antigravity-mcp/server.py' --config '/path/to/config.toml' stop` |
| 已安装的包 | `'/path/to/venv/bin/antigravity-local-mcp' --config '/path/to/config.toml' stop` |

在 Windows PowerShell 中，如果可执行文件路径用引号括起，请使用调用运算符，例如 `& 'C:\Tools\Python\python.exe' 'C:\Tools\antigravity-mcp\server.py' --config 'C:\Private\config.toml' stop`。如果已安装 Python 包，请使用该环境中的 `Scripts\antigravity-local-mcp.exe`。

要用同一套程序和配置执行诊断或在终端中审核请求，请将末尾的 `stop` 替换为 `doctor --json` 或 `review REQUEST_ID`。审核时使用[待处理请求 ID](troubleshooting.zh-CN.md#pending-questions-and-approvals)。

0.2.0 的代理进程首次启动时，会[在事务中升级旧数据库](architecture.zh-CN.md#retention-and-upgrades)，其中包括 0.1.2 使用的架构版本 3。升级会保留注册信息、历史 ID 和项目别名。迁移到架构版本 6 时，系统会分批处理所有已保存的任务以构建索引。恢复工作前，请阅读[继续任务和错误处理方式的变更](../CHANGELOG.zh-CN.md#continuing-a-task)。[遗忘任务](troubleshooting.zh-CN.md#files-and-logs)会改变之前使用过的操作键所返回的内容。

**降级时**，请先退出所有客户端，再用当前配置停止当前代理进程。另行保存这次停机后的状态数据。同时还原旧版桥接服务、对应配置和**与之匹配的完整停机备份**。旧版代理进程会拒绝使用新版数据库架构。还原代理进程的状态不会改动仓库，请单独检查 Git 分支和工作树。

<a name="uninstalling"></a>

## 卸载

1. 完成工作，退出所有客户端，并[使用原配置停止代理进程](#updating)。
2. 从客户端移除服务器，例如运行 `claude mcp remove antigravity --scope user`。
3. 如果已安装 Python 包，请在其环境中运行 `python3 -m pip uninstall antigravity-local-mcp`。如果不再需要源码目录，可将其移除。
4. 如果不再需要任务、产物或托管工作树的回执，还可以移除私有状态目录 `state_dir`（用 `doctor` 确认路径）和你的配置文件。

Antigravity 的历史记录仍会保留原有对话。
