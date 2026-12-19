<a name="troubleshooting"></a>

# 故障排查

[English](troubleshooting.md) · **简体中文**

[返回 README](../README.zh-CN.md)

<a name="run-the-doctor-first"></a>

## 先运行 doctor 诊断

在源码目录下，使用与客户端相同的操作系统账号、环境和[配置](configuration.zh-CN.md#where-the-file-is)运行以下命令。

```bash
python3 server.py doctor --json
```

Windows 用户请运行 `py -3 server.py doctor --json`。如果是通过软件包安装的，请运行 `antigravity-local-mcp doctor --json`。需要指定配置文件时，在 `doctor` 前加上 `--config PATH`。

`doctor` 会检查 Python、SQLite、状态目录、CLI 和选定的后台代理进程（broker）端点。检查时可能会创建私有目录，但不会启动代理进程，也不会让智能体开始新轮次。一切正常时退出码为 0。存在异常时，报告会显示 `ok: false` 并列出 `findings`，退出码为 1。工具调用失败时，请查看 `error.code`。

| 检查项 | 如何解读结果 |
|---|---|
| `bridge_version`、`agy_version` | 分别为服务器和原生 CLI 的版本。探测完成后，旧版顶层字段 `version` 保存 CLI 版本，无法识别时为 `null`。如果 `doctor` 在探测完成前失败，该字段保存桥接服务的版本 |
| `installation_ready` | `true` 表示 CLI 已通过版本和 ACP 可用性检查。登录状态需单独检查 |
| `signed_in`、`sign_in_reason` | `true` 表示 `agy` 已响应不消耗配额的 `/model` 查询。`false` 表示需要登录。`null` 表示无法判定或无法执行检查。请查看原因和检查结果 |
| `state_dir`、`endpoint`、`broker` | 确认所用的套接字或管道是否符合预期。`broker: null` 表示该端点没有报告代理进程。启动后，请对照桥接服务的 `schema_version` 检查 `database_schema` |

`status` 和 MCP 工具 `agy_status` 都可能启动代理进程。即使状态查询成功，登录状态也可能显示为未知。代理进程对登录状态检查结果的缓存最长保留 300 秒。解析到的可执行文件发生变化时，代理进程会重新探测。如需在当前终端环境中重新检查，请运行 `doctor`。

<a name="installation-and-sign-in"></a>

## 安装与登录

| 问题 | 处理方法 |
|---|---|
| `agy_not_found` | 在**新终端**中运行 `agy --version`。桌面客户端的 `PATH` 可能比终端中的少一些目录。用 `which agy` 或 `where.exe agy` 查出完整路径，然后按[配置步骤](configuration.zh-CN.md#before-changing-settings)设置 `agy_binary` |
| `agy_unsupported` | 两种引擎都要求 `agy` 版本可识别且至少为 1.5.0。ACP 还要求协议版本为 1。请检查 `agy --version` 和 `agy_status` |
| `agy_status` 显示 `compatibility: "untested"` | 只有 1.5.13 标有 `tested`，该标记依据的是历史测试样本。在无头模式下发送后续消息前请检查版本，并通过 `agy_capabilities` 查看任务提供的选项 |
| 替换 `agy` 后出现 `state_conflict` | 启动期间发生变更可能阻止提示词发出。请用 `agy_status` 检查更新后的路径和版本，查看任务后再发起新操作 |
| `not_signed_in` | 在本机打开终端，**使用运行 MCP 客户端的同一操作系统账号**运行 `agy` 并登录。通过 SSH 连接时请使用 `agy acp --login`。使用 API 密钥或 Google Cloud 凭据时，请检查[代理进程的启动环境](configuration.zh-CN.md#antigravitys-own-settings) |
| `sign_in_unknown` | `/model` 探测无法确定登录状态。即使安装检查通过，`doctor` 的退出码仍为 1。检查 `sign_in_reason`、`agy_path` 和启动环境。解决报告中指出的问题后，重新运行 `doctor` |
| `agy_usage` 或点数信息不可用 | 部分账号（包括使用 API 密钥的账号）可能无法使用 `/usage` 或 `/credits`。仅凭缺少数据无法断定账号未登录或配额已用尽。请查看并遵守账号本身的各项限制 |
| Windows 上的 `.cmd` / `.bat` 被拒绝 | 将 `agy_binary` 指向原生可执行文件 `agy.exe` |
| `/mcp` 中没有 `antigravity` | 检查客户端配置中的路径，并手动运行同一命令 `python3 /path/to/server.py doctor` |
| `broker_identity_mismatch` | 该端点上的代理进程使用了其他配置或版本。请对照原端点核实 `error.next_steps` 中的停止命令。按[升级检查清单](installation.zh-CN.md#updating)操作并重启所有 stdio 适配器 |
| 更改设置后任务消失，或 `stop` 报告 `stopped: false` | 将 `doctor --json` 的结果与原来的 `state_dir` 和 `endpoint` 比较。其他端点可能有自己的代理进程。先用原来的配置和环境找到原代理进程，再将其停止 |
| "The Unix socket path is too long" | 按[配置步骤](configuration.zh-CN.md#before-changing-settings)选择路径更短的 `state_dir`（macOS 最多允许 100 字节，Linux 为 107） |
| JSON-RPC 批量请求返回 `-32600` | 只有协商使用 MCP `2025-03-26` 的 stdio 客户端才能向服务器发送批量消息。空批次无效。仅含通知的批次不会收到响应。使用其他协议版本时，请逐条发送消息 |

<a name="starting-and-running-tasks"></a>

## 启动和运行任务

| 问题 | 处理方法 |
|---|---|
| `workspace_busy` | 另一个任务仍占用此文件夹、其上级目录或子目录。错误信息中列出了该任务及其 `claims`。可以等待该任务结束，用 `agy_close` 将其关闭，或为新任务分配单独的工作树（使用 `agy_start` 的 `worktree` 参数） |
| `too_many_tasks` | 正在运行的 `agy` 进程数已达 `max_live_sessions`，且没有进程符合自动关闭的空闲条件。请关闭不再需要的任务或提高上限（每个进程约占 230 MB） |
| 按客户端的输入提示操作仍出现 `invalid_arguments` | 部分客户端会隐藏[嵌套的输入校验规则](tools.zh-CN.md#annotations-and-input-schemas)。请检查选择器和对应操作或视图的字段。例如，工作树的 `create` 操作需要计划 ID 和操作键。`agy_get` 只有 `artifact` 视图接受分页参数，并且必须提供 `artifact_id` |
| 列出智能体、技能或原生会话后，`agy_projects` 中仍没有相应的文件夹 | [按路径查询](tools.zh-CN.md#discovering-a-folder)不会更改注册记录。如需注册已有文件夹，请调用 `agy_projects`，传入 `action: "select"` 并将 `path` 设为绝对路径 |
| 模式、模型或思考深度触发 `invalid_arguments`，或 Auto 模式触发 `native_rejected` | 查看该 ACP 任务的 `agy_capabilities`。思考深度的可选值可能随模型而变。只能从可用模式中选择操作人员希望使用的模式 |
| 变更失败，错误中包含 `error.settings_receipt` | 再次变更前，检查[哪些字段已确认、哪些值已观测到、哪些值仍未知](tools.zh-CN.md#acp-settings)。模型被拒绝之前，模式可能已生效。请避免自动回滚 |
| 出现 `state_conflict`，且 `agy_get` 显示 `mode_confirmation_required: true` | 用 `agy_settings` 确认要使用的权限模式，或在下次调用 `agy_send` 时显式传入 `mode`，并将 `expected_turn_id` 设为当前轮次的 ID。仅恢复任务不会解除这项限制 |
| `unsafe_headless_continuation` | 提示词未发送。请将 `agy` 升级到 1.5.20 或更高的稳定版，再检查 `agy_status`。在本地恢复无头任务或列出会话，都无法证明后续发送是安全的 |
| `timeout_seconds` 触发 `invalid_arguments` | 对于[无头模式下的轮次](usage.zh-CN.md#headless-print-deadlines)，请使用不小于 1 的整数。使用 ACP 时请省略该字段，向当前轮次追加指令时也一样。桥接服务会在重新打开会话、更改设置或发送提示词之前拒绝为 ACP 指定此超时参数 |
| 无头任务因对话 ID 问题失败，返回 `invalid_response` | 本次运行缺少匹配的 ID，或报告的多个 ID 相互冲突。任务可能已经开始执行。请先检查 `agy_get`、`agy_events` 和工作区再继续 |
| 附件被拒绝 | `context_files` 和 `images` 指定的文件必须是项目内的普通文件，不能是链接。文本文件最多 20 个（每个最多 256 KiB，合计最多 1 MiB）。图片最多 10 张（原始数据合计约 6 MiB，以确保编码后的提示词不超过 8 MiB） |
| 任务一直处于 `waiting` 状态，或审核返回 `human_review_required` | 用 `agy_requests` 查看[待回答的问题和待审批的请求](#pending-questions-and-approvals) |
| 轮次已结束，任务仍显示 `activity: "background"` | Antigravity 智能体仍在自主执行任务（例如运行定时器或子智能体）。请继续轮询 `agy_events` |
| 出现 `possible_subagent_wait` 警告 | 用 `agy_get` 检查父任务。[`agy` 1.5.16 更改了转发机制](usage.zh-CN.md#background-work-and-native-subagents)。用 `agy_requests` 查看实际请求，需要人工决定时使用 `agy_review_request`。要停止执行，请中断当前轮次。要停止后台工作，请关闭任务 |
| 任务已结束，仍占用文件夹 | 原生子智能体可能仍在运行，服务器无法确定。`agy_get` 会在 `claims` 中显示 `kind: "subagents"`。确认可以关闭后，用 `agy_close` 关闭任务，子智能体也会停止 |
| 有后台活动时 `agy_interrupt` 拒绝执行 | 中断操作会取消正在执行的提示词。要停止智能体自行发起的工作，请用 `agy_close` 关闭任务 |
| `quota_exhausted` | 此模型组的 Antigravity 配额已用尽。可以通过 `agy_usage` 查看重置时间（如有）。请等待配额重置。服务器不会自动重试 |
| `rate_limited` | Antigravity 要求降低请求频率。请稍后再发送新指令 |
| `turn_truncated` | 此轮次已达到 token 数或步数上限。可以发送后续消息，例如 "Continue" |
| `turn_timeout` | `agy` 报告[无头模式输出超时](#headless-print-timeouts)。请先检查结果和工作区再继续 |
| `agent_refused` | 模型拒绝了请求。请换一种说法 |
| 无头模式的结果中包含 `denied_actions` | 无头模式无法请求批准，因此 Antigravity 拒绝了这些操作。请检查结果。需要交互式批准的任务请使用默认的 ACP 引擎 |

<a name="headless-print-timeouts"></a>

### 无头模式输出超时

当 `agy` 报告 `print_timeout` 时，`agy_get` 的最新任务快照可能显示 `error.code: "turn_timeout"`、`turn_status: "failed"` 和 `stop_reason: "print_timeout"`。智能体可能已经编辑了文件或运行了命令。请勿自动重发提示词。

1. 调用 `agy_get`，传入 `task_id`、`view: "result"` 和受影响的 `turn_id`。检查 `status: "failed"`、`finished_reason: "print_timeout"`、`evidence_complete`、文件和命令。即便轮次失败，执行证据也可能完整。
2. 要查看保留的原生结果，请调用 `agy_get`，传入相同的 `task_id`、`view: "artifact"` 和 `result_artifact` 中的 `artifact_id`（如有）。请按[产物分页说明](tools.zh-CN.md#artifact-pages)读取。
3. 检查工作区后，再决定是否发送新的后续消息。新操作请使用新的操作键。沿用原键却更改或省略已记录的超时时间，会收到 `operation_conflict`。

<a name="pending-questions-and-approvals"></a>

## 待回答的问题和待审批的请求

用 `agy_requests` 获取完整的待处理表单，可以按 `task_id` 筛选。在[全局事件结果](tools.zh-CN.md#events)中，`has_more: false` 只表示事件日志已读到末尾。

- 如果 `requests_has_more` 为真，请将 `requests_cursor` 作为 `cursor` 传给 `agy_requests` 以读取下一页。如果摘要被截短，请将 `limit` 设为较小的值，从头读取该任务的请求。
- 对于 `event_task_ids` 中出现但 `tasks` 中没有的 ID，请用 `agy_get` 查询。即使在结果视图中，这些 ID 也包括已归档任务。如果 `tasks_truncated` 为真，请用 `tasks_next_offset` 作为 `agy_list` 的偏移量来读取较早的快照。

主智能体可以通过 `agy_respond` 回答问题和拒绝权限请求。默认情况下，是否授权由你决定。请使用 `agy_review_request` 在客户端中审核请求。

| 审核结果 | 处理方法 |
|---|---|
| `human_review_required` | 请求仍待处理。客户端可能返回 `-32601` 拒绝 `elicitation/create`，也可能无法显示表单，例如 MCP `2025-06-18` 无法显示多选题。请按下文说明在终端中审核 |
| `answered: false` | 审核人拒绝填写或取消了表单，或 300 秒的等待时间已到。系统没有发送任何决定。再次发起审核前，请检查 `agy_requests` |
| `invalid_response` 或 `stale_request` | 格式错误的回答会被拒绝。迟到或重复的回答无法更改已作出的决定。请先刷新 `agy_requests` 并检查 `agy_events` 再操作 |

**在终端中审核时**，请核对 `error.next_steps` 中给出的带引号的命令。从源码运行时，该命令使用相应的解释器和 `server.py` 的绝对路径。通过软件包安装时，它会使用已安装的控制台命令或模块。如果选择了配置文件，命令也会包含该文件。请确认这些路径仍指向原代理进程。

`review` 后面的 ID 是 `error.ids.pending_request_id`，与 `agy_requests` 为该原生请求列出的 `request_id` 相同。操作键和表单的 JSON-RPC ID 都不能用来标识该请求。请在交互式终端中亲自运行命令（Windows 上使用 PowerShell）。输入决定前，请核对任务、工作区和请求执行的操作。

<a name="after-a-restart"></a>

## 重启后

| 问题 | 处理方法 |
|---|---|
| 任务处于 `needs_resume` 状态 | 等先前的进程树退出后，调用 `agy_resume`。发送新指令前，请检查 `reconciliation`（`native_identity_verified`、`unknown`、`next_steps`）、`agy_get` 和 `agy_history` |
| 设置 `replay_history: true` 后，`reconciliation.history.status` 为 `unattributed` | 查看 `reason`、`version_warning`（如有）和回放事件。证据不足以明确归属时，[历史记录回放](tools.zh-CN.md#native-identity-and-history-replay)会保留原有文本。即使恢复了回复，原本未知的结果仍然未知 |
| 出现 `transport_unavailable`，没有可用的代理进程响应 | 检查 `error.uncertain`、`error.ids` 和[请求送达情况的处理说明](tools.zh-CN.md#lost-broker-replies)。重试带操作键的调用前，请检查任务。重试时必须使用原键和完全相同的参数。如果无法确认回答是否送达，再次作答前请检查 `agy_requests` 和 `agy_events` |
| 先前的进程或进程树引发 `state_conflict` | 查看 `error.next_steps`。如果当前代理进程仍管理该会话，请检查任务，先调用 `agy_close`，再调用 `agy_resume`。否则，请等待先前的进程树退出。服务器绝不会向先前代理进程记录的 PID 发送信号。仅重启代理进程无法证明进程树已退出 |
| `agy_close` 返回 `transport_unavailable`，且 `error.shutdown.cleanup_confirmed: false` | 检查 `process.cleanup_pending`。此布尔值为 `true` 时，任务可能继续占用活跃会话名额，同时持有 `cleanup` 和 `recovery` 两种占用记录。请先检查主机进程和任务状态，再用新的 `request_id` 尝试清理。在 Windows 上，如果根进程退出后无法核实其作业对象的身份，即使检查并重试，仍可能无法确认清理结果 |
| 读取队列中尚不可用的产物时出现 `state_conflict` | 请重试读取产物，不要重发提示词。代理进程在发布前将私有内容写入持久化队列，重启后仍会重试。此时仍可读取[轮次结果](tools.zh-CN.md#terminal-evidence-and-pending-pages)，其中 `evidence_pending: true` 且 `evidence_complete: false`。重试成功也无法恢复已丢失的执行证据 |
| 出现 `state_invalid`，产物的 SHA-256 不匹配 | 丢弃已读取的部分结果。保留[私有状态数据](security.zh-CN.md#stored-data)以供检查，并查看文件是否发生变化。请勿应用未通过验证的补丁 |
| 启动时缺少任务准入字段或准入索引无效 | 只恢复部分数据可能导致版本 6 的数据库架构不完整。请保留完整状态目录，并检查数据库和附属文件是否来自同一次[停机备份](installation.zh-CN.md#updating)。避免手动修改数据库架构 |
| 数据库架构版本过新，代理进程拒绝启动 | 旧版代理进程会拒绝较新的数据库架构。当前架构版本为 6。请查看[升级和降级步骤](installation.zh-CN.md#updating)。只能在代理进程停止时恢复版本匹配的完整备份 |
| `uncertain` / `operation_uncertain` | 响应丢失或清理未获确认时，任务可能处于 `uncertain` 状态。用同一操作键重试结果不确定的操作会返回 `operation_uncertain`，不会重新发送。请先检查 `agy_get` 和 `agy_events`。如果进程由当前代理进程管理，请用 `agy_close` 取消待处理请求，无需作答。成功关闭后，调用 `agy_resume` 并检查任务，再发送新的工作指令 |
| 任务处于 `closed` 状态 | 会话可能由你主动关闭，也可能因空闲或需要腾出名额而关闭。用 `agy_send` 发送后续消息可以重新打开会话 |
| 执行 `server.py stop` 后任务变为 `interrupted` | 主动取消通常会记录 `turn_status: "cancelled"`。请先检查结果，再用 `agy_send` 发送后续消息。如果无法确认清理完成，任务可能处于 `uncertain` 状态 |

<a name="worktrees-and-diffs"></a>

## 工作树与差异

| 问题 | 处理方法 |
|---|---|
| `agy_diff` 显示空补丁 | 检查 `engine` 和 `coverage`。只有 `coverage.verified_empty: true` 才能确认当前工作区的 Git 比较结果为空。即使传入 `turn_id`，Git 结果仍覆盖整个工作区 |
| 无头任务显示 `source: "acp"` | 在 Git 以外的场景中，两种引擎都使用这个旧版标记。先检查 `coverage.scope` 指的是任务还是轮次，再查看 `coverage.hunks`、`warning`、`observed_paths` 和 `path_only_paths`。请直接检查文件。即使 `truncated: false`，如果只知道路径、只记录了部分差异块或缺少观测记录，补丁和统计信息仍可能遗漏修改 |
| `git_unavailable` | 安装 Git 2.36 或更高版本，或设置 `git_binary` |
| `worktree_refused` | 仓库使用的某些功能（如 Git LFS 等过滤器、`include`、别名、命令设置、部分克隆、备用对象库、稀疏检出）可能导致服务器调用的 Git 运行外部程序。另一种可能是清理会删除未保存的工作。请手动准备此类工作树，再用 `agy_projects` 选中它 |
| `agy_worktrees` 或 `agy_diff` 返回 `workspace_busy` | 仍有任务在该仓库或工作树中运行。只有在没有任务占用时，Git 才会运行 |
| 交接时出现 `result_too_large` | 补丁大于 1 MiB。请自行在工作树中提交，或拆分工作 |
| 交接补丁或 `agy_diff` 包含个人 Git 配置已忽略的文件 | 服务器调用的 Git 会忽略个人和系统级 Git 配置以及任何 `core.excludesFile` 设置。除仓库的 `.gitignore` 文件或 `info/exclude` 忽略的文件外，未跟踪文件都会按原始字节纳入结果。共享规则请写入 `.gitignore`。仅限本机的规则请写入仓库各工作树共用的排除文件（macOS/Linux 上使用 `echo "local-settings.env" >> "$(git rev-parse --git-path info/exclude)"`，PowerShell 中使用 `Add-Content -Path (git rev-parse --git-path info/exclude) -Value "local-settings.env"`，参见[安全说明](security.zh-CN.md#the-servers-own-git)） |
| 因本地文件导致 `cleanup` 返回 `worktree_refused`（"The worktree has changes, ignored files, index flags or submodule files."） | 只要存在未跟踪或被忽略的文件，`cleanup` 就会保留工作树，不删除任何内容。这也包括仅因个人 `core.excludesFile` 而被常规 Git 隐藏的文件，以及匹配 `info/exclude` 的文件。请用 `agy_worktrees`（`action: "inspect"`）检查。确认工作树中不再需要该本地文件后，将其移出或删除，再用新的操作键重新执行 `cleanup` |
| 因已有检出目录中的换行符不同，`agy_diff` 或 `handoff` 显示文件的每一行都发生了变化 | 服务器调用的 Git 会忽略个人和系统级的 `core.autocrlf=true` 设置，因此已有的 CRLF 检出文件与使用 LF 的 Git blob 对象比较时，会显示为已修改。请在仓库内配置换行符规范化。可以在仓库中运行 `git config core.autocrlf true`（保存到 `.git/config`），也可以提交 `.gitattributes` 规则，如 `* text=auto` 或 `*.py text eol=crlf`。服务器创建工作树时按自身策略检出文件，不会出现这种不一致 |

<a name="interrupted-worktree-cleanup"></a>

### 工作树清理中断

如果 `operation_uncertain` 提示 Git 已完成操作，但 SQLite 未能确认清理，请妥善保留私有回执。恢复对受保护状态目录的访问权限后，使用**同一个操作键**重试完全相同的 `agy_worktrees` 清理操作。代理进程也可以在重启后重试确认。它会核对原检出目录的身份，绝不会自动重复执行有破坏性的 Git 命令。

如果仍无法确定清理结果，请检查工作树、Git 注册记录和分支。如果**只剩下分支**，请使用原来的 `project_id`、**新的操作键**和 `keep_branch: true` 完成清理并保留分支。如果分支在基准提交之后还有新提交，也请使用 `keep_branch: true`。若检出目录已被替换或归属不明，请保持原状。切勿强制删除分支或移除替换后的检出目录。

<a name="files-and-logs"></a>

## 文件与日志

调用 `agy_close(action="forget")` 时，代理进程会在同一事务中移除任务、替换任务的操作回执并记录私有文件的清理事项。用完全相同的参数和操作键重试这些操作（包括先前的启动、更改设置或关闭）时，只会返回任务 ID 和 `forgotten: true`。使用相同的键但更改参数会返回 `operation_conflict`。用新键操作已不存在的任务会返回 `not_found`。

如果操作成功后仍有私有文件残留，请关闭所有已打开的文件句柄，并恢复仅限所有者访问的权限。代理进程会在维护时重试尚未完成的删除操作，重启后仍会重试。共享产物和替换后的文件会保留。无法确认归属的旧孤立文件也可能保留。遗忘任务会保留原生对话和托管工作树，也不保证数据无法通过取证手段恢复。

如果代理进程**未能提交**移除操作，请检查 `agy_get` 和 `error.next_steps`。修复私有状态数据的访问权限后，如果任务仍存在，请用新的操作键重试被拒绝的移除操作。

| 文件 | 位置 |
|---|---|
| 代理进程日志 | 状态目录（`~/.local/state/antigravity-mcp`、`%LOCALAPPDATA%\AntigravityMCP`）中的 `broker.log` |
| 每个任务的 `agy` 诊断日志 | 状态目录中的 `logs/TASK_ID.stderr.log` |
| Antigravity 自身的日志 | `~/.gemini/antigravity-cli/log/`（由 Antigravity 生成，可能包含电子邮件地址，分享前请仔细检查） |

以上文件均为你的账号私有。分享任何内容前，请先检查这些文件。切勿分享状态数据库。
