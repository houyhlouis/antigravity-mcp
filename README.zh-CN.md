# Antigravity MCP

[English](README.md) · **简体中文**

**让 Claude Code 或其他 MCP 客户端把编程任务交给本机的 Google Antigravity CLI，并与它保持双向沟通。**

Antigravity MCP 是一个轻量级的本地 MCP 服务器。通过它，你的主 AI 智能体可以将本机的 [Antigravity CLI](https://antigravity.google/product/antigravity-cli)（`agy`）用作能持续对话的编程子智能体。

- **持续对话**。启动任务后，可以跟踪进度、发送后续消息、向当前轮次追加指令或中断该轮次，重启后也可以恢复。
- **任务设置**。可选择模型、思考深度和权限模式。用 `agy_models` 查看账号的默认设置，用 `agy_capabilities` 查看 ACP 任务上次提供的选项和斜杠命令。还可通过 `agy_agents` 和 `agy_skills` [查看文件夹中的配置，无需注册该文件夹](docs/tools.zh-CN.md#discovering-a-folder)。
- **双向沟通**。Antigravity 智能体提出问题时，由主智能体回答。
- **审批**。Antigravity 的权限引擎决定哪些操作需要批准。默认情况下，主智能体可以拒绝请求，只有你能批准。如果 CLI 支持，也可使用 Antigravity 自带的 Auto 模式。
- **在 Git 工作树中并行工作**。为每个任务分配独立的工作树，完成后以补丁形式获取结果，方便审查。
- **账号限制**。服务器会在能获取配额时显示配额信息，默认最多同时运行四个 Antigravity 会话。它不会自行重试失败的轮次。
- **无需额外依赖**。仅使用 Python 标准库，支持 Windows、macOS 和 Linux。通信仅使用本地管道和套接字，绝不开启网络端口。

桥接服务通过 [`agy acp`](https://antigravity.google/docs/cli/acp/)、[无头模式](https://antigravity.google/docs/cli/headless)和文档列出的 CLI 命令运行官方 CLI。身份验证由 CLI 负责。详见[使用条款](#terms-of-use)。

本指南适用于 **0.2.0（尚未发布）**。如果已有任务，请在启动新版后台代理进程（broker）前阅读[升级说明](CHANGELOG.zh-CN.md#upgrading-from-012)并[备份状态数据](docs/installation.zh-CN.md#updating)。

<a name="contents"></a>

## 目录

- [环境要求](#requirements)
- [安装](#installation)
- [第一个任务](#your-first-task)
- [审批与问答](#approvals-and-questions)
- [使用条款](#terms-of-use)
- [更新与卸载](#updating-and-uninstalling)
- [故障排查](#troubleshooting)
- [工作原理](#how-it-works)
- [文档](#documentation)
- [开发](#development)

<a name="requirements"></a>

## 环境要求

| 所需组件 | 版本或要求 | 检查方法 |
|---|---|---|
| Python | 3.11 或更高版本 | `python3 --version`（Windows 上用 `py -3 --version`） |
| Antigravity CLI | 1.5.0 或更高版本。[向无头任务发送后续消息](docs/usage.zh-CN.md#headless-tasks-and-structured-output)需要 1.5.20 或更高的稳定版 | `agy --version` |
| Antigravity 登录方式 | Google 账号、Gemini Enterprise、Gemini API 密钥或 Google Cloud 凭据 | 运行一次 `agy` |
| MCP 客户端 | Claude Code、Claude Desktop 或其他 stdio 客户端 | |
| Git（仅使用工作树时需要） | 2.36 或更高版本 | `git --version` |

**必须在运行 MCP 服务器的同一台计算机上，使用同一操作系统账号安装并登录 Antigravity CLI。** 如果使用 API 密钥或 Cloud 凭据，请检查[启动环境](docs/configuration.zh-CN.md#antigravitys-own-settings)。

<a name="installation"></a>

## 安装

以下步骤以 Claude Code 为例。使用其他客户端时，请参阅[第 5 步](#step-5-connect-your-mcp-client)和[安装详解](docs/installation.zh-CN.md)。

<a name="step-1-install-python"></a>

### 第 1 步　安装 Python

- **Windows** 用户可从 [python.org](https://www.python.org/downloads/) 安装 Python 3.11+，并勾选 **Add python.exe to PATH**。这样也会安装下文用到的 `py` 启动器。
- **macOS** 用户可运行 `brew install python`，也可使用 python.org 提供的安装程序。
- **Linux** 用户可使用发行版提供的软件包，例如运行 `sudo apt install python3`。

<a name="step-2-install-and-sign-in-to-antigravity-cli"></a>

### 第 2 步　安装并登录 Antigravity CLI

请按 [Google 快速入门指南](https://antigravity.google/docs/getting-started)操作。下面列出主要步骤。

在 macOS / Linux 上运行

```bash
curl -fsSL https://antigravity.google/cli/install.sh | bash
```

在 Windows 的 PowerShell 中运行

```powershell
irm https://antigravity.google/cli/install.ps1 | iex
```

然后**新开一个终端**，运行一次 `agy` 并登录。通过 SSH 连接时，`agy` 会显示链接并提示你输入验证码。你也可以运行 `agy acp --login`。用以下命令检查版本。

```bash
agy --version
```

<a name="step-3-download-antigravity-mcp"></a>

### 第 3 步　下载 Antigravity MCP

从 [antigravity-mcp 仓库](https://github.com/houyhlouis/antigravity-mcp)获取代码，将文件夹放在固定位置，例如 `~/tools/antigravity-mcp` 或 `C:\Tools\antigravity-mcp`。MCP 客户端会从该位置启动服务器。

```bash
git clone https://github.com/houyhlouis/antigravity-mcp.git
cd antigravity-mcp
```

克隆后检出的是仓库的默认分支。要试用候选版本，请在 GitHub 上选择包含本指南的修订版本，再选择 **Code → Download ZIP**。要使用已发布的版本，请从[最新发布页](https://github.com/houyhlouis/antigravity-mcp/releases/latest)下载 **Source code (zip)**，按随附的 README 操作。将 ZIP 解压到新文件夹后，即可直接运行 `server.py`。

<a name="step-4-check-that-it-works"></a>

### 第 4 步　检查安装

在 `antigravity-mcp` 文件夹中运行以下命令。

```bash
python3 server.py --version
python3 server.py doctor
```

在 Windows 上，用 `py -3` 代替 `python3`。`doctor` 检查 Python、状态目录、`agy` 和 ACP 支持情况。它不会启动代理进程，也不消耗配额。请同时检查 `installation_ready` 和 `signed_in`。如果登录状态未知，请[查看原因](docs/troubleshooting.zh-CN.md#run-the-doctor-first)。

<a name="step-5-connect-your-mcp-client"></a>

### 第 5 步　连接 MCP 客户端

使用 **Claude Code** 时，在 `antigravity-mcp` 文件夹中运行以下命令。

在 macOS / Linux 上运行

```bash
claude mcp add --transport stdio --scope user antigravity -- python3 "$PWD/server.py" serve
```

在 Windows 的 PowerShell 中运行

```powershell
claude mcp add --transport stdio --scope user antigravity -- py -3 "$PWD\server.py" serve
```

运行 `claude mcp list` 或在 Claude Code 中输入 `/mcp` 检查连接。`antigravity` 应显示为已连接。

使用 **Claude Desktop 或其他客户端**时，将以下内容添加到客户端的 MCP 配置中，然后重启客户端。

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

在 Windows 上，使用 `"command": "py"` 和 `"args": ["-3", "C:\\Tools\\antigravity-mcp\\server.py", "serve"]`。也可以直接使用配置示例 [examples/mcp.json](examples/mcp.json) 和 [examples/mcp.windows.json](examples/mcp.windows.json)。

<a name="step-6-optional-teach-your-agent-the-workflow"></a>

### 第 6 步（可选）让智能体了解工作流程

将 [examples/CLAUDE.zh-CN.md](examples/CLAUDE.zh-CN.md) 的内容复制到项目的 `CLAUDE.md` 或智能体指令中。该示例说明了如何轮询、回答问题、处理审批和使用工作树。

无需创建配置文件。可选设置详见[配置指南](docs/configuration.zh-CN.md)。

<a name="your-first-task"></a>

## 第一个任务

用自然语言告诉主智能体你想做什么。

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

主智能体调用 `agy_start` 启动任务，用返回的 `task_id` 调用 `agy_events` 跟踪进度，再调用 `agy_get` 并指定 `view: "result"` 读取结果。即使读取成功，对应的轮次仍可能已失败。采信回答前，请核对结果和执行证据。

遇到问题或权限请求时，`agy_requests` 会显示完整内容。主智能体可用 `agy_respond` 回答问题，也可用 `agy_review_request` 请你决定。要查找之前的轮次、继续本地任务或导入 Antigravity 对话，请参阅[使用指南](docs/usage.zh-CN.md#choosing-a-tool)。

对于[无头任务](docs/usage.zh-CN.md#headless-print-deadlines)，`agy_start` 和 `agy_send` 都接受可选参数 `timeout_seconds`（整数，最小为 1）。桥接服务将 `--print-timeout` 传给 `agy`，时限仅对当前轮次生效，后续轮次不会继承。

<a name="approvals-and-questions"></a>

## 审批与问答

如果[权限规则](https://antigravity.google/docs/permissions)没有放行某项操作，Antigravity 会在执行前询问，例如在 `default` 模式下执行大多数终端命令时。服务器会把每次询问转成一个待处理请求。

| 参与方 | 可执行的操作 |
|---|---|
| 主智能体 | 始终可以**拒绝**请求。可以回答 Antigravity 智能体提出的**问题** |
| 你 | 可以在 MCP 客户端弹出的提示框（`agy_review_request`）或自己的交互式终端中**允许**或拒绝 |
| Antigravity 的 Auto 模式（`mode: "auto"`） | 在 Antigravity 提供 Auto 模式时，由其自带的审核机制决定 |

如果客户端无法显示表单，请求会保持待处理状态。遇到 `human_review_required` 时，请查看 `error.next_steps` 中的[终端审核命令](docs/troubleshooting.zh-CN.md#pending-questions-and-approvals)并亲自运行。

只有你在[配置文件](docs/configuration.zh-CN.md)中设置 `approval_relay = true` 后，主智能体才能给予单次授权。服务器从不使用 `--dangerously-skip-permissions`。

<a name="terms-of-use"></a>

## 使用条款

[Google 的 Antigravity 附加条款](https://antigravity.google/terms/)第 6 节允许通过受支持的接口运行未经修改的官方运行时。这些方式包括使用 [ACP 客户端](https://antigravity.google/docs/cli/acp/)、通过受支持的 CLI 和无头模式调用，以及由其他智能体框架将 Antigravity 作为工具或子智能体调用。

条款限制在运行时之外直接使用凭据或权益，也限制修改或绕过运行时。为其他智能体的执行循环或推理后端提供直接访问底层模型的代理服务，以及共享、合并使用或转售个人权益，也受条款限制。

请查阅适用于你所用账号的条款，包括企业或 Cloud 使用场景下的管理员条款。账号限制和[权限检查](docs/security.zh-CN.md)依然适用。请监督你启动的智能体。本项目独立开发，与 Google 无隶属关系，也未获 Google 背书。

<a name="updating-and-uninstalling"></a>

## 更新与卸载

**更新前**，请完成正在进行的工作或核对其状态，退出所有 MCP 客户端，并使用**原配置**停止代理进程。停机期间，完整备份受保护的状态目录。完成备份后才能更新文件或设置。新版代理进程首次启动时会[将旧数据库迁移到架构版本 6](docs/architecture.zh-CN.md#retention-and-upgrades)。重启所有客户端，按[升级检查清单](docs/installation.zh-CN.md#updating)核验代理进程。降级需要使用与旧版本匹配的停机备份。

**卸载时**，用相同配置停止代理进程，从客户端中移除服务器（Claude Code 使用 `claude mcp remove antigravity --scope user`），然后按[卸载步骤](docs/installation.zh-CN.md#uninstalling)操作。Antigravity 中的对话会原样保留。

<a name="troubleshooting"></a>

## 故障排查

| 问题 | 处理方法 |
|---|---|
| 不清楚问题出在哪里 | `python3 server.py doctor` |
| `agy executable not found` | 确认能在新终端中运行 `agy --version`，或在[配置文件](docs/configuration.zh-CN.md)中将 `agy_binary` 设为其完整路径 |
| `not_signed_in` | 在这台计算机上用同一操作系统账号打开终端，运行 `agy` 并登录（通过 SSH 连接时运行 `agy acp --login`） |
| `quota_exhausted` | 用 `agy_usage` 查看是否提供了重置时间，等待配额重置 |
| 任务一直处于 `waiting` 状态 | 用 `agy_requests` 查看待回答的问题或待审批的请求 |
| 任务完成后文件夹仍被占用 | 任务可能仍有后台工作或原生子智能体，关闭操作可能尚未确认，任务也可能处于恢复状态。查看占用记录 `claims`（由 `agy_get` 返回），用 `agy_close` 释放由代理进程管理的会话 |

更多信息见[故障排查指南](docs/troubleshooting.zh-CN.md)。

<a name="how-it-works"></a>

## 工作原理

```mermaid
flowchart LR
    A[Main agent<br/>e.g. Claude Code] <-->|MCP over stdio| B[server.py serve]
    B <-->|private local socket / pipe| C[Background broker]
    C <-->|ACP over stdio| D["agy acp<br/>(one per task)"]
    D --> E[Your project]
```

客户端启动的 MCP 服务器是一个轻量级适配器。后台的*代理进程*负责管理 `agy` 进程，把任务和事件保存在私有 SQLite 数据库中。即使客户端断开连接，代理进程也会继续运行，客户端重新连接后即可获取期间的更新。详见[系统架构](docs/architecture.zh-CN.md)和[安全与隐私](docs/security.zh-CN.md)。

<a name="documentation"></a>

## 文档

| 指南 | 内容 |
|---|---|
| [安装详解](docs/installation.zh-CN.md) | 其他 MCP 客户端、Windows 和 macOS 注意事项、以软件包形式安装 |
| [使用指南](docs/usage.zh-CN.md) | 任务流程、审批、工作树、无头运行与恢复 |
| [工具参考](docs/tools.zh-CN.md) | 所有工具及其参数、任务状态和错误 |
| [配置](docs/configuration.zh-CN.md) | 可选配置文件 |
| [故障排查](docs/troubleshooting.zh-CN.md) | 常见错误及解决方法 |
| [安全与隐私](docs/security.zh-CN.md) | 信任模型、审批、存储的数据和条款 |
| [系统架构](docs/architecture.zh-CN.md) | 组件、消息流程及系统提供的保障 |
| [功能限制](docs/limitations.zh-CN.md) | 不支持的功能及原因 |
| [开发指南](docs/development.zh-CN.md) | 测试、CI、真实环境检查及版本发布 |
| [更新日志](CHANGELOG.zh-CN.md) | 版本说明 |

<a name="development"></a>

## 开发

```bash
python3 scripts/run_tests.py
```

离线测试套件使用模拟的 `agy`，不消耗配额。CI 在 Windows、macOS 和 Linux 上分别使用 Python 3.11 和 3.14 运行测试。请参阅[开发指南](docs/development.zh-CN.md)中的测试说明、[各版本的验证结果](docs/development.zh-CN.md#validation-status)和[离线存储基准测试](docs/development.zh-CN.md#storage-benchmark)。

<a name="license"></a>

## 许可证

[MIT](LICENSE)
