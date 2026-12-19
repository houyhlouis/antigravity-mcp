<a name="security"></a>

# 安全指南

[English](security.md) · **简体中文**

[返回 README](../README.zh-CN.md)

Antigravity MCP 允许另一个 AI 智能体在你的计算机上操控 Antigravity CLI。本页说明各方有哪些权限、服务器能提供哪些保护，以及这些保护的局限。

<a name="trust-model"></a>

## 信任模型

| 参与方 | 可交由其执行的操作 | 不可交由其执行的操作 |
|---|---|---|
| **你**（使用这台计算机的人） | 全部操作，包括批准操作、选择设置和登录 | — |
| **主智能体**（你的 MCP 客户端，例如 Claude Code） | 启动任务、发送提示词、回答 Antigravity 智能体的问题、**拒绝**权限请求 | **批准**权限请求（除非你设置了 `approval_relay = true`）、自行决定如何标注自己的答复来源 |
| **Antigravity 智能体**（`agy`） | 在 Antigravity 自身的权限引擎和沙箱约束下，在任务文件夹中工作 | 权限规则要求先征得同意的任何操作 |
| **服务器** | 转发请求、应用任务设置、私密保存状态、执行本页的规则 | 编辑 Antigravity 的全局设置或权限规则 |

<a name="what-needs-a-person"></a>

## 哪些操作需要人工决定

由 Antigravity 决定哪些操作需要批准。它的权限引擎会评估你的 `deny`、`ask`、`allow` 规则和当前模式（见 [Antigravity 权限文档](https://antigravity.google/docs/permissions)）。当 Antigravity 询问是否允许某项操作时，服务器会将其转为待处理请求。

- 任何人都可以选择**拒绝**（Deny）。拒绝始终是安全的。
- 默认情况下，**允许**（Allow）需要你亲自决定。服务器会记录决定来自哪个渠道，工具参数无法指定这个来源。
  - 你的 MCP 客户端为 `agy_review_request` 显示表单（`by: "human_client"`）。
  - 你在**交互式终端**中运行提供的 `review` 命令（`by: "human_terminal"`）。没有终端时，该命令只能拒绝（`--deny`）。
- 服务器绝不会替你选择**始终允许**（Allow always），因为这会授予持续有效的权限。收到 `{"decision": "allow"}` 时，服务器会选择 Antigravity 的单次授权选项。
- 在设置文件中配置 **`approval_relay = true`** 后，主智能体也可以批准单次授权。只有你能通过编辑该文件启用此设置。
- 请求记录会注明答复人、所选选项和答复时间。

Antigravity 智能体通过 `ask_question` 工具提出的**问题**不涉及授权。主智能体是任务的委托方，可以回答这些问题。服务器会在发送前按提问表单校验答案，拒绝格式有误的答案，避免在没有提示的情况下将其视为已跳过（"skipped"）。

`agy_review_request` 根据 MCP `2025-11-25` 显示的表单或 `2025-06-18` 转换后的表单校验你的答复。如果无法使用表单、转换会改变有效答案的范围，或客户端返回 `-32601` 等错误，工具会返回 `human_review_required`。请求仍处于待处理状态。请检查任务，然后亲自在终端（Windows 上用 PowerShell）运行 `error.next_steps` 中已加好引号的命令。该命令使用源码入口或已安装的入口以及选定的配置。

如果你拒绝填写或取消表单，或等待时间达到 300 秒的上限，工具会返回 `answered: false`，不会发送任何决定。选择**拒绝**（Deny）则会发送决定。答复格式有误时会返回 `invalid_response`。迟到或重复的答复不能覆盖已有决定。遇到 `stale_request` 时，请用 `agy_requests` 检查还有哪些请求待处理。

<a name="a-limit-you-should-know"></a>

### 需要了解的限制

审批规则保护的是 MCP 通道。主智能体通过工具调用发送的任何内容都不能算作你本人的批准。这些规则无法防范以你的操作系统账号运行的程序。这类程序可以打开后台代理进程（broker）的私有套接字或命名管道（操作系统只检查账号，不检查具体程序），冒充终端审核程序，自行运行 `agy`，或伪造交互式终端。如果主智能体能以你的身份运行 Shell 命令（Claude Code 经你授权后就能这样做），请保持 MCP 客户端自身的命令审批功能开启，这样你就能在执行前看到 `server.py review` 等命令。

<a name="antigravitys-protections-stay-on"></a>

## Antigravity 的保护机制始终生效

- 服务器从不传入 `--dangerously-skip-permissions`，从不选择 Turbo 预设，也从不编辑 Antigravity 的全局设置或权限规则。
- 后续某项设置失败时，任务的权限模式可能已经改变。请检查 [ACP 设置回执](tools.zh-CN.md#acp-settings)和 `agy_get`。如果 `mode_confirmation_required` 为 true，请明确确认要使用的模式。切换模式不会答复待处理的权限请求。
- `mode: "auto"` 使用 Antigravity 自带的 Auto 模式，由其沙箱提供保护，并由 Antigravity 自行审核高风险命令。只有在 Antigravity 提供该模式时才能使用。
- `sandbox: true` 会添加 Antigravity 文档列出的 `--sandbox` 参数。
- Antigravity 的管理员策略（Gemini Enterprise）仍照常生效。

<a name="credentials-and-privacy"></a>

## 凭据与隐私

- 登录和向 Google 验证身份都由官方 CLI 负责。桥接服务从不提取 Antigravity 的登录令牌，也不直接调用 Google 的模型服务。详见[使用条款](../README.zh-CN.md#terms-of-use)。如果项目文件夹与 `~/.gemini`、`~/.ssh`、`~/.aws` 或服务器自己的状态文件夹重叠，服务器会拒绝该文件夹。提示词不能附带来自 `~/.gemini` 的文件。
- 桥接服务向 `agy` 声明自己的身份为 `antigravity-mcp`，不会冒充其他编辑器。
- 桥接服务不读取 `agy` 自身的日志。分享原始输出前，请先检查其中是否含有私人信息。
- 预览、摘要、请求详情、错误消息和代理进程日志都会脱敏。私钥、Google API 密钥和 OAuth 令牌、GitHub/Slack/`sk-` 令牌、`Bearer` 值、`key=…`/`token=…`/`password=…` 键值对以及电子邮件地址会替换为 `[REDACTED]`，发生替换的结果会标有 `"redacted": true`。对于你明确请求且必须保持原样的内容（产物分页、差异、交接补丁和结构化输出），服务器会原样返回。
- 为了[回放历史记录](tools.zh-CN.md#native-identity-and-history-replay)，桥接服务会在私有存储中保留预备输入的指纹，以及已记录的原生消息 ID 或轮次 ID。回放的用户事件会省略附件内容，跨多个分块的敏感文本也会脱敏。请将数据库、产物和备份视为敏感数据。

<a name="stored-data"></a>

## 存储的数据

| 数据 | 存储位置 | 保护措施 |
|---|---|---|
| 任务、轮次、事件、请求和答复、操作回执、排队等待处理的私有内容及清理记录 | 状态文件夹中的 `state.sqlite3` 及其辅助文件 | 文件夹权限为 `0700`，文件权限为 `0600`（macOS/Linux），仅所有者可访问（Windows） |
| 原始产物、输出 Schema 和托管检出目录的回执 | 状态文件夹中的 `artifacts/`、`schemas/` 和 `worktrees/` | 同上 |
| 代理进程日志 | `broker.log`，采用日志轮转 | 同上，并做脱敏处理 |
| 各任务的 `agy` 诊断信息（stderr） | `logs/TASK.stderr.log`，保留两代，每代 512 KiB | 同上，并做脱敏处理 |
| Antigravity 的对话 | Antigravity 在 `~/.gemini` 下的自有存储 | 由 Antigravity 管理，服务器不负责管理 |

请勿修改私有产物。[跨页校验](architecture.zh-CN.md#artifact-verification)依赖文件系统报告已打开文件的变化。以你的账号运行的程序有可能修改请求页面以外的数据块，而文件元数据没有可见变化。代理进程可能要等到读取受影响的块或再次扫描整个文件时才能发现修改。使用补丁前，请[重新拼接并校验原始字节](tools.zh-CN.md#artifact-pages)。

[以 `action: "forget"` 调用 `agy_close`](tools.zh-CN.md#forgetting-a-task) 会移除本地任务、轮次、事件、请求及其答复。与该任务关联的每项操作（包括先前的启动、修改设置和关闭操作）已保存的结果都会替换为 `{"task_id": "TASK_ID", "forgotten": true}`。操作键、工具和参数指纹会保留，用于防止重复执行。请勿在键中写入机密信息。

重复完全相同的调用时，服务器会返回上述最简回执，不会再次执行操作。同一个键配合不同的参数会得到 `operation_conflict`。用新键访问已不存在的任务会得到 `not_found`。项目操作会保留各自的回执。

同一事务还会将该任务独占的产物、任务日志、Schema 文件和相关临时文件加入删除队列。如果代理进程在提交前无法确认归属，可能会拒绝操作并返回可重试的 `state_conflict`。请恢复私有文件的访问权限，确认任务仍然存在，再使用新键重试。

提交后，文件可能仍在等待删除，例如在 Windows 上，读取文件的程序可能尚未关闭文件。私有删除记录包含文件标识符、属性或摘要，不复制文件内容。代理进程会在重启后继续重试，并重新核对文件的归属和身份。它会跳过仍有任务或项目引用的产物，以及检测到已被替换的文件。

升级时，服务器会将先前已遗忘任务中仍能确认归属的回执精简到最低限度。无法确定归属时，旧回执或孤立文件可能会保留下来。遗忘任务不会移除 Antigravity 的原生对话、项目文件、托管工作树、代理进程日志和备份，也不保证数据无法通过取证手段恢复。

<a name="local-transport-only"></a>

## 仅限本地通信

- MCP 客户端通过 stdin/stdout 与 `server.py serve` 通信。
- `serve` 通过私有状态文件夹里的 Unix 套接字或 Windows 命名管道与代理进程通信。Unix 套接字的权限为 `0600`，在 Linux 上通过 `SO_PEERCRED` 检查对端，在 macOS 上通过 `getpeereid` 检查对端。Windows 命名管道的 DACL 仅允许所有者访问，管道拒绝远程客户端，并检查发起连接的进程所属的用户。
- 代理进程通过子进程的 stdin/stdout 与 `agy` 通信。
- 服务器不开启任何网络端口，从不使用 Remote Control 或 Remote Agents。

<a name="folder-boundaries"></a>

## 文件夹边界

- 项目必须指向一个已存在的文件夹，使用绝对路径，且不能是你的主目录或文件系统根目录。
- 两个独立任务不能同时在同一文件夹或互相嵌套的文件夹中工作（见[文件夹占用](tools.zh-CN.md#folder-reservations)）。在同一仓库中并行工作时，请使用[工作树](usage.zh-CN.md#parallel-work-with-worktrees)。
- 附件（`context_files`、`images`）必须是项目内的常规文件。服务器拒绝符号链接和目录联接点。

<a name="the-servers-own-git"></a>

## 服务器如何运行 Git

清理托管工作树需要原检出目录的私有回执。仅凭重复使用的路径无法确认归属。请保留回执，直到代理进程与 SQLite 核对完移除状态。清理后，与原检出目录关联的任务可以保留对交接产物的访问权限。替换它的检出目录不会继承这些权限。详见[工作树恢复](troubleshooting.zh-CN.md#worktrees-and-diffs)。

工作树操作、交接和 `agy_diff` 在运行 Git 时会忽略系统和个人 Git 配置，禁用钩子和文件系统监视器，不使用外部差异比较程序、凭据助手或任何网络协议。如果仓库自身的配置可能让 Git 运行程序或从其他位置读取数据，服务器会拒绝该仓库并明确说明原因。这类配置包括过滤器（含 Git LFS）、`include`/`includeIf`、别名、`core.sshCommand` 等命令设置、部分克隆、备用对象库和稀疏检出。服务器从不合并、推送、变基或删除未保存的工作。由于智能体可能修改 `.git/config`，服务器只在没有任务占用文件夹时才会在其中运行 Git。

按照设计，服务器运行 Git 时从不读取个人或系统 Git 配置，包括个人的 `core.excludesFile` 和 `core.attributesFile`。即使仓库本地设置了 `core.excludesFile` 或 `core.attributesFile`，服务器也会覆盖这些设置。服务器运行 Git 时只遵循仓库自己的 `.gitignore` 文件和共享排除文件 `.git/info/exclude` 中的忽略规则。对于这些规则未忽略的未跟踪文件，Git 模式下的 `agy_diff` 输出和工作树的 `handoff` 补丁会逐字节保留其内容。补丁是执行证据，必须能顺利应用，因此不会脱敏。若只交接已跟踪的文件，新建的源文件就会在没有提示的情况下丢失。服务器还可能计算这些文件的哈希值或为其创建快照。因此，如果某个本地文件（例如本地的 `.env` 文件）仅因个人 `core.excludesFile` 的设置而没有出现在常规 `git status` 输出中，它仍会完整出现在 `agy_diff` 和 `handoff` 中。只要它还在，`cleanup` 就会拒绝清理（`worktree_refused`），不会将其删除。

所有贡献者共用的忽略规则应写入 `.gitignore`，仅适用于本机的规则则应写入仓库的共享排除文件。在关联工作树中，`.git` 是一个指针文件，请用 `git rev-parse --git-path info/exclude` 定位共享排除文件。仓库的所有工作树共用这个文件。

在 macOS / Linux 上运行

```bash
echo "local-settings.env" >> "$(git rev-parse --git-path info/exclude)"
```

在 Windows（PowerShell）上运行

```powershell
Add-Content -Path (git rev-parse --git-path info/exclude) -Value "local-settings.env"
```

<a name="reporting-a-vulnerability"></a>

## 报告漏洞

详见[安全政策](../SECURITY.zh-CN.md)。
