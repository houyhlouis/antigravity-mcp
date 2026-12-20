<a name="tool-reference"></a>

# 工具参考

[English](tools.md) · **简体中文**

[返回 README](../README.zh-CN.md) · [使用指南](usage.zh-CN.md)

服务器提供 23 个工具。参数采用 JSON 对象格式，未知字段会被拒绝。结果以 JSON 文本返回。使用 MCP 2025-06-18 及更新版本时，还会返回符合已发布输出模式（schema）的 `structuredContent`。按设计，服务器不提供用于执行任意 shell 命令、访问文件、更改全局设置、登录或直接调用底层 ACP 接口的工具。

要启动新任务，请先调用 `agy_start`，用返回的 `task_id` 轮询 `agy_events`，等轮次结束后再以 `view: "result"` 调用 `agy_get` 读取结果。遇到问题或权限请求时，用 `agy_requests` 查看完整请求。对于已有任务，请参阅[如何选择工具](usage.zh-CN.md#choosing-a-tool)。

- [结果与错误](#results-and-errors)
- [`request_id` 的两种含义](#two-kinds-of-request_id)
- [注解与输入模式](#annotations-and-input-schemas)
- [状态、项目与账号](#status-projects-and-the-account)
- [任务](#tasks)
- [进度、结果与历史记录](#progress-results-and-history)
- [问答与审批](#questions-and-approvals)
- [会话控制](#session-controls)
- [工作树与差异](#worktrees-and-diffs)
- [文件夹占用](#folder-reservations)
- [各项限制](#limits)
- [从命令行调用工具](#calling-tools-from-the-command-line)

<a name="results-and-errors"></a>

## 结果与错误

每个成功结果都包含 `"ok": true` 和 `"result_version": 1`。`ok` 表示本次调用是否成功。即使任务的轮次执行失败，读取该任务的调用也可以成功，此时结果中会有 `status: "failed"`。

全部 23 个输出模式都不接受仅含 `{"ok": true, "result_version": 1}` 的结果。调用成功时必须包含该工具某一种结果类型所要求的数据。例如，即使页面为空，`agy_history` 也会返回 `turns` 和 `has_more`。通常，`agy_start` 会返回 `task_id` 和 `status`。[遗忘任务](#forgetting-a-task)后，重复原来的启动调用会返回 `task_id` 和 `forgotten: true`。处理成功结果和错误时都应允许额外字段。

工具调用失败时会设置 `isError: true` 并返回结构化错误，如下所示。

```json
{"ok": false, "result_version": 1,
 "error": {"code": "workspace_busy", "message": "...", "retryable": false, "uncertain": false,
           "next_steps": ["Wait for the task, use agy_close, or select a separate worktree."],
           "ids": {"blocking_task_id": "TASK"}}}
```

| 字段 | 含义 |
|---|---|
| `code` | 稳定的错误标识。务必根据错误码判断，切勿依赖错误消息的措辞 |
| `message` | 供人阅读的消息，措辞可能变化 |
| `retryable` | 只有在重复完全相同的调用既安全又有可能成功时才为 `true` |
| `uncertain` | 无法确定操作是否已执行时为 `true`。采取任何后续行动前，请先检查实际状态 |
| `next_steps` | 简短的处理建议 |
| `ids` | 与错误有关的 ID |

部分错误还会包含其他字段，例如 `native_code`（Antigravity 的 JSON-RPC 错误码）、`claims` 或 `available_modes`。如果结果中的文本经过脱敏，结果会包含 `"redacted": true`。

<a name="stdio-batches"></a>

### stdio 批量消息

请单独发送 `initialize`。此后，只有协商使用 MCP `2025-03-26` 的客户端才能在一行内发送非空的 JSON-RPC 批量消息。使用工具前，请先发送 `notifications/initialized`。发送空数组，或在其他协议版本中发送批量消息，都会收到一条 `-32600` 错误，且 `id: null`。

适配器逐项检查，将响应汇总成数组。请按 JSON-RPC `id` 匹配响应。重复使用尚未处理完的请求 ID 会被拒绝。格式有误的每一项都会收到单独的错误响应，通知不会收到响应。仅含通知的批次不会产生输出。取消正在等待的轮询时，可能不会收到该轮询的响应。三月版协议的工具结果仍在 `content[0].text` 中提供 JSON。只有 `2025-06-18` 和 `2025-11-25` 还会返回 `structuredContent`。

<a name="error-codes"></a>

### 错误码

| 错误码 | 含义 | 处理方法 |
|---|---|---|
| `invalid_arguments` | 参数缺失、无法识别、超出范围或不适用于当前操作 | 更正调用参数 |
| `invalid_response` | 对待处理请求的回答无效、原生设置不一致或对话 ID 未经验证 | 检查请求的可选项、[设置回执](#acp-settings)或[对话身份](#native-identity-and-history-replay) |
| `not_found` | 找不到指定的任务、请求、项目、工作树或产物 | 用 `agy_list`、`agy_requests`、`agy_projects` 刷新 |
| `operation_conflict` | 该 `request_id` 已用于另一组参数 | 新操作请使用新键 |
| `result_too_large` | 页面或补丁过大，无法在一次调用中完整返回 | 减小每页的请求量 |
| `state_conflict` | 任务当前的状态不允许此操作 | 用 `agy_get` 查看任务 |
| `stale_turn` | `expected_turn_id` 与当前轮次不符 | 用 `agy_get` 刷新 |
| `stale_request` | 请求已回答、已取消或已过期 | 用 `agy_requests` 刷新 |
| `human_review_required` | 必须由人工批准，或客户端无法显示表单 | 使用 `agy_review_request`，或向用户展示 `error.next_steps` 中的[终端命令](#human-review) |
| `workspace_busy` | 另一个任务所占用的文件夹与此文件夹重叠 | 参见[文件夹占用](#folder-reservations) |
| `too_many_tasks` | 活跃会话数已达上限 | 关闭一个任务 |
| `operation_uncertain` | 操作仍在进行或结果未知 | 检查任务和事件。切勿换用新键重复该操作 |
| `native_timeout` | `agy` 未及时响应 | 检查任务 |
| `transport_unavailable` | 无法与后台代理进程（broker）或 `agy` 通信，或本地清理尚未确认 | 查看 `uncertain`、`ids` 和 `next_steps`。区分[代理进程的响应丢失](#lost-broker-replies)和[清理尚未确认](#session-controls)两种情况 |
| `internal_error` | 意外故障 | 重试前请先排查，参见 `broker.log` |
| `native_rejected` | Antigravity 拒绝了请求，例如请求的模式不可用 | 阅读错误消息 |
| `optional_capability_unavailable` | 已安装的 `agy` 缺少所需功能 | 更新 `agy` 或使用其他工具 |
| `not_signed_in` | 当前操作系统账号下的 `agy` 尚未登录 | 在终端中运行 `agy` 登录 |
| `quota_exhausted` | 账号在此模型组的配额已用尽 | 等待配额重置（`agy_usage`），切勿循环重试 |
| `rate_limited` | Antigravity 要求降低请求频率 | 等待一段时间 |
| `agent_refused` | 模型拒绝了此轮请求 | 换一种说法 |
| `turn_truncated` | 此轮次已达到 token 数或步数上限 | 发送后续消息 |
| `turn_timeout` | `agy` 报告无头模式输出超时 | 发送新指令前，先[检查失败的轮次及其结果产物](troubleshooting.zh-CN.md#headless-print-timeouts) |
| `agy_not_found`、`agy_unsupported` | 找不到 `agy`、版本无法识别或低于 1.5.0，或 ACP 不兼容 | 参见[故障排查](troubleshooting.zh-CN.md) |
| `unsafe_headless_continuation` | 桥接服务无法确认当前版本是否已修复 `--conversation` 在对话 ID 不存在时的处理问题。提示词未发送 | 将 `agy` 升级到 1.5.20 或更高的稳定版，并检查 `agy_status` |
| `broker_identity_mismatch` | 正在运行的代理进程使用了不同的版本或配置 | 检查端点并[用原配置停止旧代理进程](installation.zh-CN.md#updating) |
| `state_newer_schema`、`state_invalid` | 数据库要求更新版本的代理进程、已存储的状态不一致，或产物验证失败 | 保留状态目录并[检查错误](troubleshooting.zh-CN.md#after-a-restart) |
| `git_unavailable`、`worktree_refused` | 缺少 Git、Git 版本过旧、仓库不安全或有未保存的工作 | 参见[工作树](#worktrees-and-diffs) |
| `bridge_error` | 因其他原因被拒绝 | 阅读错误消息 |

<a name="two-kinds-of-request_id"></a>

## `request_id` 的两种含义

| 使用场景 | 含义 |
|---|---|
| 带操作键的调用（`agy_start`、`agy_send`、`agy_interrupt`、`agy_settings`、`agy_resume`、`agy_close`、`agy_sessions import`、`agy_worktrees create/cleanup`） | 由你选择的**操作键**（别名为 `operation_id`）。使用已记录的键重复完全相同的调用，会返回已保存的结果、错误或 `operation_uncertain`。[遗忘任务](#forgetting-a-task)会替换其回执。沿用该键但更改调用内容会返回 `operation_conflict` |
| `agy_respond`、`agy_review_request` | 问题或权限请求的**待处理请求 ID**，从 `agy_requests` 或 `agy_events` 获取（别名为 `pending_request_id`） |

可以只传其中一个名称，也可以同时传入两个名称，但值必须相同。这一规则也适用于 `agy_events` 的 `after` 及其别名 `cursor`。值不一致会返回 `invalid_arguments`。

<a name="lost-broker-replies"></a>

### 代理进程的响应丢失

无论使用 Unix 套接字还是 Windows 命名管道，如果在首次写入前连接就被拒绝，会返回 `transport_unavailable`，且 `uncertain: false`。一旦尝试写入，如果修改状态的调用未收到响应或响应无法读取，就会返回 `uncertain: true`。只要收到了代理进程的完整响应（包括错误响应），即使连接随后断开，也以该响应为准。

- 查看 `error.next_steps` 和 `error.ids`，获取已知的 ID，如 `operation_id`、`task_id`、`project_id`、`plan_id` 或 `session_id`。必要时用 `agy_list` 找到任务，再检查 `agy_get` 和 `agy_events`。如果变更涉及项目或工作树，请核对注册记录和检出目录。
- 重试带操作键的调用时，务必使用**原操作键和完全相同的参数**。如果上次请求没有送达代理进程，这次重试可能是该操作的首次执行。
- 如果提交的回答未获确认，请先在 `agy_requests` 中查找 `pending_request_id`（必要时分页查询），再检查 `agy_events` 中是否有 `request_resolved` 事件，然后再决定是否重新作答。重复作答可能返回 `stale_request`。
- 读取操作（包括 `agy_events` 长轮询）始终为 `uncertain: false`。重试轮询时请使用相同的游标和筛选条件。

<a name="annotations-and-input-schemas"></a>

## 注解与输入模式

`tools/list` 中的每个工具都声明了下列 MCP 提示注解。

| 工具 | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` |
|---|---|---|---|---|
| `agy_start`、`agy_send` | `false` | `true` | `true` | `true` |
| `agy_respond`、`agy_review_request` | `false` | `true` | `false` | `true` |
| `agy_close` | `false` | `true` | `true` | `false` |
| `agy_worktrees` | `false` | `true` | `false` | `false` |
| `agy_projects`、`agy_interrupt`、`agy_settings` | `false` | `false` | `true` | `false` |
| `agy_resume` | `false` | `false` | `true` | `true` |
| `agy_sessions` | `false` | `false` | `false` | `true` |
| `agy_models`、`agy_agents`、`agy_usage`、`agy_skills` | `true` | `false` | `true` | `true` |
| `agy_status`、`agy_capabilities`、`agy_events`、`agy_get`、`agy_list`、`agy_requests`、`agy_history`、`agy_diff` | `true` | `false` | `true` | `false` |

在 MCP 中，`destructiveHint: false` 表示变更只会增加内容。启动或继续编程任务（`agy_start`、`agy_send`）可能修改或删除文件，也可能运行命令。`agy_respond` 和 `agy_review_request` 可以转发对此类操作的批准。`agy_close` 会停止所管理的进程，或通过 `forget` 删除本地任务记录。`agy_worktrees` 的 `cleanup` 操作会移除工作树和分支。`agy_settings`（替换已保存的 `mode`、`model` 或 `effort`）和 `agy_resume`（核对状态并重新打开会话，不重发提示词）仍标记为非破坏性操作。注解仅供客户端参考。哪些操作可以执行，仍由 Antigravity 的权限规则和服务器的人工审核规则决定。

部分客户端会将输入模式扁平化，隐藏嵌套条件。工具目录将参数名称和类型集中在同一个 `properties` 对象中。每个输入模式顶层最多有一个 `oneOf` 或 `anyOf` 选择条件，各个分支中只有 `required` 字段。例如，`agy_start` 必须且只能指定一个工作区选择器。即使客户端只显示工作区选项，操作键仍为必填项。

工具目录与服务器使用相同的 `allOf` 规则。如果客户端隐藏了这些规则，请参照下方的参数表。

- 选择器和操作字段必须与调用相符。例如，`agy_projects` 仅在执行 `list` 时接受分页参数。创建工作树的 `create` 操作同时需要 `plan_id` 和操作键。列出会话的 `list` 操作不接受导入字段。
- 在 `agy_get` 中，只有 `result` 视图接受 `turn_id`。只有 `artifact` 视图接受分页参数，且该视图必须提供 `artifact_id`。
- 图片需要使用 ACP。如果在无头模式下携带图片启动任务，调用会在注册项目或创建工作树之前失败。向当前轮次追加指令时必须提供 `expected_turn_id`，`output_schema` 和 `timeout_seconds` 都不能传入。
- `agy_settings` 至少需要一项设置。`agy_start`、`agy_send` 和 `agy_settings` 将[权限模式和思考深度的可选值](#tasks)声明为枚举。模型 ID 由 CLI 提供，因此采用字符串类型。

服务器还会检查[别名的值是否一致](#two-kinds-of-request_id)、提示词的 UTF-8 字节长度、任务引擎、原生 CLI 提供的选项、会话身份，以及轮次或请求是否仍处于活动状态。工具的输入模式规则不会扩大桥接服务可回答的[表单](#human-review)范围。

以下是 MCP `initialize` 结果中 `instructions` 字段的原文。

> Delegate new work with agy_start. Watch its task_id with agy_events until the turn ends, then read agy_get(view=result). A successful read (ok=true) can reveal a failed or unknown turn. Check status, stop_reason, evidence_complete, denied_actions and errors. Choose a fresh request_id (alias operation_id) per keyed operation. Reuse it only for the identical call. If delivery is uncertain, inspect agy_get before sending more work. For agy_respond and agy_review_request, use the pending request_id (alias pending_request_id) from agy_requests or agy_events. Route human approvals to agy_review_request. Aliases must match when supplied together. Use absolute paths. Starting or importing by workdir registers it. Omitted mode, model and effort follow CLI defaults at launch. Headless follow-ups require stable agy 1.5.20 or later. sandbox=true requests native sandboxing. The bridge cannot verify containment. Attach only project files. context_files must be UTF-8. Images require ACP and share its 8 MiB encoded prompt limit with text and context. Artifacts, patches and structured output may contain unredacted data.

<a name="status-projects-and-the-account"></a>

## 状态、项目与账号

| 工具 | 必填参数 | 可选参数 | 返回内容 |
|---|---|---|---|
| `agy_status` | — | `requests_cursor`（0）、`requests_limit`（50） | `agy` 路径、版本、`compatibility`（`tested` / `untested` / `unsupported`）、ACP 的可用性和命令行选项、登录状态的判定依据、最近一次会话的账号等级、代理进程信息、活跃会话数及上限、`approval_relay`、`worktrees`、[待处理请求摘要和事件日志游标](#reading-status-and-doctor) |
| `agy_projects` | `select` / `create` 需要 `path` | `action`（`list`），仅 `list` 接受 `offset`（0）和 `limit`（100） | 按路径列出已注册的项目并返回 `has_more`，或返回选中或创建的文件夹及其 `project_id`。`create` 会创建缺失的文件夹，不会运行 `git init` |
| `agy_models` | — | `refresh` | `agy models` 列出的模型（`id`、`name`）以及当前默认模型和思考深度。列出的模型未必对你的账号可用 |
| `agy_agents` | — | `workdir` 或 `project_id`（最多选一个） | `agy agents` 列出的已配置智能体，供 `agy_start` 使用，包括工作区 `.agents/agents/` 中的智能体。未指定选择器时，CLI 在代理进程的临时目录中运行 |
| `agy_skills` | `workdir` 和 `project_id` 必须二选一 | — | 该文件夹中可用的技能（来自 `agy -p /skills`） |
| `agy_usage` | — | `refresh` | `agy -p /usage` 返回的配额组和配额桶（`remaining_fraction`、`reset_time`）。如果只有 `/credits` 查询失败，除 `credits: null` 外还要查看 `credits_error` |
| `agy_capabilities` | `task_id` | — | 任务最后一次记录的设置、`available_modes`、`available_models`、`config_options`、`available_commands`、提示词和会话支持的功能、账号等级 |

启动前请使用 `agy_models`。对于已有任务，请将 `agy_start` 或 `agy_list` 返回的 `task_id` 传给 `agy_capabilities`，查看上次记录的可用选项。要更改设置，请使用 [`agy_settings`](#acp-settings)。

代理进程会将用量和点数缓存 60 秒，将模型和默认设置缓存 10 分钟，将登录状态的判定依据缓存 5 分钟。调用 `agy_usage` 或 `agy_models` 时传入 `refresh: true` 可清除该项查询的缓存并重新查询。即使有余额，也不能保证轮次一定能运行。替换可执行文件会使已缓存的版本、ACP 命令行选项和账号数据失效。`tested` 标记指的是为 1.5.13 录制的测试样本。

<a name="discovering-a-folder"></a>

### 查询文件夹信息

调用 `agy_agents`、`agy_skills` 或执行 `agy_sessions` 的 `list` 操作时，可以用绝对路径指定 `workdir` 进行查询，无需注册该文件夹。它们也接受已有的 `project_id`，包括历史别名。这些读取操作仍会检查文件夹访问权限和检出目录的身份冲突。即使原生查询失败，项目注册记录和别名也会保持不变。

要获取可重复使用的 `project_id`，请调用 `agy_projects`。对于已有文件夹，传入 `action: "select"`。对于尚不存在的文件夹，使用 `"create"`。通过 `workdir` 启动任务或导入会话也会注册该文件夹。

<a name="reading-status-and-doctor"></a>

### 解读 status 和 doctor 的结果

用 `agy_status` 查看代理进程的会话容量和 CLI 是否就绪。代理进程会运行 `agy --version` 和 `agy acp --help` 进行探测，并用 `agy -p /model` 检查登录状态。如果找不到可执行文件，调用会失败并返回 `agy_not_found`。

只要 `requests_has_more` 为真，就将返回的 `requests_cursor` 传给 `agy_status`，获取该位置之后的摘要。另一个独立字段 `cursor` 表示事件日志的当前位置。作答前，请用 [`agy_requests`](#questions-and-approvals) 查看完整请求。

- `bridge_version` 表示服务器版本，`agy_version` 表示 Antigravity CLI 版本。探测完成后，旧版字段 `version` 与 `agy_version` 一致，即使版本无法识别（`null`）也一样。如果 `doctor` 在探测完成前失败，`version` 会保留桥接服务的版本。
- `installation_ready` 检查 CLI 版本和 ACP 可用性。请另行查看 `signed_in`。`agy -p /model` 检查成功时值为 `true`，确认未登录时为 `false`，无法判定时为 `null`。请查看 `sign_in_reason`。即使 `ok: true`，`agy_status` 也可能报告登录状态未知。
- 探测完成后，`doctor` 会在 `findings` 中列出登录异常。`false` 对应 `not_signed_in`，`null` 对应 `sign_in_unknown`。存在异常时，报告显示 `ok: false`，退出码为 1。更早出现的错误（如 `agy_not_found`）有各自的检查结果。

每个运行中的 stdio 适配器都会保留它加载的指纹和端点。编辑配置或更改 `state_dir` 前，请先按[更新步骤](installation.zh-CN.md#updating)操作。改用新目录不会迁移数据库。

<a name="tasks"></a>

## 任务

| 工具 | 必填参数 | 可选参数（默认值） | 作用 |
|---|---|---|---|
| `agy_start` | `prompt`、`request_id`，另须从 `workdir`、`project_id`、`worktree` 中三选一 | `name`、`engine`（`acp`）、`model`、`effort`、`mode`、`agent`、`add_dirs`（≤ 8）、`sandbox`（`false`）、`context_files`、`images`、`output_schema`（无头模式）、`timeout_seconds`（无头模式，≥ 1） | 创建任务并启动首个轮次。约 20 秒内返回 `task_id`、`status`、`session_id` 和 `turn_id`（如果 `agy` 仍在启动，则返回 `starting`） |
| `agy_send` | `task_id`、`prompt`、`request_id` | `steer`（`false`）、`expected_turn_id`（`steer: true` 时必填）、`model`、`effort`、`mode`、`context_files`、`images`、`output_schema`（无头模式）、`timeout_seconds`（无头模式，≥ 1） | 轮次结束且待处理请求全部解决后，发送后续消息并启动新轮次。仅 ACP 允许向运行中的轮次追加指令。可重新打开 `closed` 状态的任务。[在无头模式下继续对话](#native-identity-and-history-replay)需要 `agy` 1.5.20 或更高的稳定版 |
| `agy_interrupt` | `task_id`、`expected_turn_id`、`request_id` | — | 开始取消运行中的轮次，并取消尚未处理完的请求。已有的修改和已执行完的命令不会撤销。轮询 `agy_events` 以获取最终状态。要停止后台工作，请使用 `agy_close` |
| `agy_list` | — | `offset`（0）、`limit`（50）、`include_archived`（`false`） | 按从新到旧的顺序列出本地任务摘要。跳过 `offset` 个任务即可查找较早的 `task_id`。要查看原生对话，请使用 [`agy_sessions`](#session-controls) |

| 参数 | 含义 |
|---|---|
| `worktree` | 必须提供 `name`，并且 `repo`（`"/abs/path"`）和 `project_id` 必须二选一。可选的 `base` 默认为 `HEAD`。先创建 Git 工作树，再在其中启动任务（见[工作树](#worktrees-and-diffs)） |
| `engine` | `acp`（默认）使用长期运行的 `agy acp` 会话，支持批准操作、回答问题和向当前轮次追加指令。`headless` 每个轮次运行一次 `agy -p`，支持 `output_schema` 和 `timeout_seconds`，不支持交互式批准（Antigravity 会拒绝需要批准的操作）或向当前轮次追加指令 |
| `mode` | 可选值为 `default`、`accept-edits`、`plan` 或 `auto`，以任务实际提供的选项和[模式确认](#acp-settings)要求为准 |
| `model`、`effort` | 用 `agy_models` 查询模型 ID。从可用的思考深度中选择（`low`、`medium`、`high`、`xhigh` 或 `max`）。对于已有的 ACP 任务，请查看 `agy_capabilities` |
| `agent`、`add_dirs`、`sandbox` | 对应 Antigravity 文档中的 `--agent`、`--add-dir` 和 `--sandbox` 选项。`add_dirs` 指定的目录与主文件夹遵循相同的占用规则 |
| `context_files` | 项目内最多 20 个 UTF-8 文件（每个最多 256 KiB，合计最多 1 MiB）。在 ACP 中作为嵌入式资源发送，在无头模式下作为内联文本发送 |
| `images` | 项目内最多 10 个 PNG、JPEG、WebP 或 GIF 文件，原始数据合计约 6 MiB（编码后的提示词不得超过 8 MiB）。仅限 ACP 引擎 |
| `timeout_seconds` | 无头模式下调用 `agy_start` 和 `agy_send` 时可选，须为整数，至少 1 秒。桥接服务[仅为当前轮次](usage.zh-CN.md#headless-print-deadlines)向 `agy` 传入 `--print-timeout`。省略此参数则不传该选项，即使上一轮次设置过时限也一样 |

要使用无头模式，请在调用 `agy_start` 时选择 `engine: "headless"`。`agy_send` 沿用任务的引擎。在 ACP 下，桥接服务会在重新打开会话、应用设置或发送提示词之前拒绝 `timeout_seconds`，返回 `invalid_arguments`。

[操作键](#two-kinds-of-request_id)关联的参数包括超时时间。用相同的键和完全相同的参数重复一次已成功的调用，会返回已保存的回执，不会重发提示词。沿用该键却添加、更改或省略 `timeout_seconds`，会返回 `operation_conflict`。

<a name="progress-results-and-history"></a>

## 进度、结果与历史记录

| 工具 | 必填参数 | 可选参数（默认值） | 返回内容 |
|---|---|---|---|
| `agy_events` | — | `task_id` 或非空的 `task_ids`（≤ 50）、`after` / `cursor`（0）、`limit`（100）、`wait_seconds`（0，≤ 25）、`view`（`default`、`compact`、`outcome`）、`include_thoughts`（`false`） | 等待日志中出现匹配的事件。返回[各自独立分页的三类数据](#events)，分别为事件、当前任务状态和待处理请求摘要 |
| `agy_get` | `task_id` | `view`（`default`、`compact`、`result`、`artifact`）、`turn_id`（仅 `result`）、`artifact_id`（仅限 `artifact` 且必填）、`offset` 和 `limit`（仅 `artifact`） | 默认返回当前任务记录。`compact` 返回精简快照，`result` 返回一个轮次的执行证据，`artifact` 返回一页已存储的内容 |
| `agy_history` | `task_id` | `offset`（0）、`limit`（20） | 从新到旧排列的轮次摘要，包括 `turn_id`、提示词和回答预览、时间、停止原因、文件数、命令数、用量，以及当前页的 `has_more` |

要查看较早的轮次，请使用 `agy_start` 或 `agy_list` 返回的 `task_id`。调用 `agy_history` 时，`offset` 指定从最新轮次起跳过多少个轮次。只要 `has_more` 为真，就将偏移量增加本页实际返回的轮次数。选定 `turn_id` 后，将它与相同的 `task_id` 和 `view: "result"` 一起传给 `agy_get`。

<a name="events"></a>

### 事件

调用 `agy_events` 时不指定任务选择器，会读取所有任务的事件。`limit` 限制的是日志条数。**`has_more: false` 仅表示已读完符合当前选择和筛选条件的日志条目**。

| 全局结果 | 覆盖范围 | 如何继续读取 |
|---|---|---|
| `events`、`event_task_ids` | `seq` 大于 `after` 的匹配条目。`event_task_ids` 按任务 ID 在本页首次出现的顺序列出所有不重复的 ID，包括已归档任务的 ID | 将返回的 `cursor` 作为 `after`（别名为 `cursor`）传入，保持选择范围和筛选条件不变。只要 `has_more` 为真，就立即再次轮询 |
| `tasks` | 按从新到旧的顺序返回最多 50 个未归档任务，与事件列表相互独立。对于 `event_task_ids` 中出现但 `tasks` 中没有的每个 ID，请用 `agy_get` 查询 | 如果 `tasks_truncated` 为真，将 `tasks_next_offset` 作为 `offset` 传给 `agy_list`。保留默认的归档筛选条件。只要列表还有下一页，就按本页返回的任务数增加偏移量 |
| `pending_requests` | 最多 50 条待处理请求摘要，最早的排在前面，也包括快照之外的任务。用 `agy_requests` 获取完整问题和权限请求 | 如果 `requests_has_more` 为真，将 `requests_cursor` 作为 `cursor` 传给 `agy_requests` 以读取下一页。之后使用该工具自己的 `cursor` 和 `has_more`。如需一并读取第一页的详情，请从 0 开始 |

`view: "compact"` 为较大的事件正文提供预览。`view: "outcome"` 会读取匹配的条目并推进游标，返回 `events: []` 并保留 `event_task_ids`。即使返回空页，也要保存返回的日志游标，因为游标可能已经跳过被筛掉的条目。参见[同时跟踪 51 个任务的示例](usage.zh-CN.md#watching-several-tasks)。

指定 `task_id` 或 `task_ids` 时，`tasks` 按请求中的顺序返回，也可能包含已归档任务。待处理请求摘要仅涵盖选中的任务。如果 `pending_requests_truncated: true`，请对每个 `task_id` 分别调用 `agy_requests` 分页读取。限定任务范围的轮询不会返回全局队列字段 `requests_cursor` 和 `requests_has_more`。

结果较大时，返回的事件或全局任务状态数量可能少于设定的条数上限。请查看 `next_steps`。标有 `truncated: true` 的摘要会在 `truncated_fields` 中列出被截短或省略的字段。如果任务摘要被截短，请以 `view: "compact"` 调用 `agy_get` 查看。如果请求摘要被截短，请用对应的 `task_id` 和 `limit: 1` 调用 `agy_requests` 分页读取。

| 类型 | 含义 |
|---|---|
| `task_created`、`process_started`、`session_ready`、`process_exited` | 任务及其 `agy` 进程的生命周期 |
| `turn_started`、`steer`、`prompt_result`、`turn_completed` | 轮次开始、追加的指令、Antigravity 对每条提示词的响应（`stop_reason`、`ends_turn`）以及轮次结束 |
| `message`、`thought` | 智能体生成的文本（会合并连续片段）。只有启用 `include_thoughts` 才会包含思考内容 |
| `tool_call`、`tool_update`、`file_change`、`plan` | 工具调用及其状态和有长度限制的输出、文件修改、智能体的计划 |
| `request_opened`、`request_resolved` | 问题和权限请求，以及相应的回答或决定 |
| `background_started`、`background_settled` | 智能体在轮次结束后自主执行的工作 |
| `title`、`mode`、`config`、`commands_available` | 会话元数据的变化 |
| `warning`、`error`、`system`、`history`、`native_update` | 诊断信息、关闭事件、导入的历史记录、无法识别的 Antigravity 更新（有长度限制） |

每个事件都包含 `seq`（在日志中的位置）、`task_id`、`turn_id`、`ts`、`kind`、`origin`（`turn`、`background`、`history`、`system`）和 `data`。

<a name="the-task-record"></a>

### 任务记录

| 字段 | 含义 |
|---|---|
| `status`、`turn_id`、`turn_status`、`stop_reason`、`activity` | 任务的当前状态。`turn_status` 的取值为 `running`、`completed`、`failed`、`cancelled`、`truncated`、`refused` 或 `unknown` |
| `summary`、`title` | 智能体的最新消息和会话标题 |
| `mode`、`model`、`effort`、`available_modes`、`available_models`、`config_options` | 最近一次记录的设置和可用选项。未知的设置值可能为 `null` |
| `mode_confirmation_required` | 值为 `true` 时，继续前须显式设置要使用的权限模式。见 [ACP 设置](#acp-settings) |
| `files`、`commands`、`plan`、`subagents` | 文件修改、带退出码的命令（最近 100 条）、智能体的计划及其启动的原生子智能体 |
| `pending_requests`、`claims`、`background` | 待处理请求、文件夹占用记录、后台状态和提示 |
| `usage`、`context` | token 用量（上一轮次和累计用量）以及上下文窗口使用情况 |
| `process`、`session_open`、`session_id`、`engine`、`tier`、`error` | 进程状态、Antigravity 的对话 ID、引擎、账号等级、最近一次错误 |

<a name="turn-results"></a>

### 轮次结果

用 `view: "result"` 调用 `agy_get` 可读取最新轮次或 `turn_id` 指定的轮次。返回内容包括 `final_message`（智能体的回复）、`files` 和 `commands`（Antigravity 报告执行的操作）、`denied_actions`、`tool_errors`、`steers`、`background_segments`（智能体在轮次结束后自行生成的文本）、`structured_output`（指定了输出模式的无头任务）、`warnings`、`stop_reason`、`usage` 和 `evidence_complete`。例如，指定了 `output_schema` 的无头轮次结束时若没有输出，`warnings` 会包含 `structured_output_missing`（在无头模式下，Antigravity 拒绝某项操作时会直接结束运行，不产生输出）。如果 Antigravity 自身的中断机制无法停止无头轮次，必须通过终止整个进程树来停止运行，结果中就会有 `forced: true`。如果有事件丢失、通信中断或轮次尚未结束，`evidence_complete` 为 `false`。命令退出码为 0 并不能证明要求执行的测试已通过，请阅读输出和最终消息。

<a name="artifact-pages"></a>

#### 产物分页

较长的命令输出、超过 256 KiB 的最终消息和补丁都可能作为产物返回。要获取原始字节，请调用 `agy_get`，传入关联的 `task_id`、`view: "artifact"` 和返回的 `artifact_id`。

1. 从 `offset: 0` 开始。`limit` 默认为 65,536 个字符，允许的范围为 1 至 1,048,576。`encoding: "utf-8"` 时，位置按 Unicode 码点计算。`encoding: "base64"` 时，位置按 base64 字符计算。`total_chars` 使用相同的计量单位。
2. 按顺序拼接各页的 `content` 字符串。每次将 `next_offset` 作为下一页的 `offset`，直到它为 `null`。base64 页面可能在一组四个字符的中间结束。
3. 将拼接后的文本编码为 UTF-8，或将拼接后的 base64 字符串解码。使用结果前，计算这些字节的 SHA-256 并与 `sha256` 核对。

即使只读取一个字符，[首次读取时也会验证整个文件](architecture.zh-CN.md#artifact-verification)。如果任一页返回 `state_invalid`，请丢弃已读取的部分结果，并[检查已存储的产物](troubleshooting.zh-CN.md#after-a-restart)。

<a name="terminal-evidence-and-pending-pages"></a>

#### 轮次结束时的执行证据与待写入的页面

- 查看 `turn_status` 和 `stop_reason` 以确定结果。即使 ACP 选项为空值或可选的用量信息格式错误，仍会保留有效的停止原因。
- 如果关键结果无效，任务通常会变为 `failed`，同时 `turn_status: "unknown"`，轮次结果中则有 `status: "unknown"` 和 `evidence_complete: false`。无法识别的 ACP `stop_reason` 可能会保留，供诊断使用。如果确认消息丢失或清理尚未得到确认，任务可能处于 `uncertain` 状态。
- 代理进程会单独保存轮次结果，不依赖文件写入是否成功。发布产物前，它会先将私有内容写入持久化队列，即使重启也会继续重试。
- 写入尚未完成时，仍可用 `view: "result"` 调用 `agy_get` 读取结果，此时 `evidence_pending: true` 且 `evidence_complete: false`。只有在请求读取队列中尚不可用的产物时，才会返回可重试的 `state_conflict`。请重试读取产物。即使写入成功，也无法恢复已丢失的执行证据。
- `agy_get` 或 `agy_history` 调用成功仅说明读取成功。如果结果未知或执行证据不完整，请检查任务，不要重新提交提示词。

<a name="questions-and-approvals"></a>

## 问答与审批

| 工具 | 必填参数 | 作用 |
|---|---|---|
| `agy_requests` | —（`task_id`、`cursor` 和 `limit` 可选） | 在 `requests` 中按从早到晚的顺序返回完整的待回答问题和权限请求。从 `cursor: 0` 开始，用该工具自己的 `cursor` 和 `has_more` 分页读取（默认每页最多 50 条） |
| `agy_respond` | `request_id`、`response` | 回答请求（格式见下表） |
| `agy_review_request` | `request_id` | 邀请用户在 MCP 客户端中审核待处理的权限请求或问题。有关审核结果和改用终端审核的方法，请参阅[人工审核](#human-review) |

调用 `agy_requests` 时，省略 `task_id` 可查看整个队列，提供该参数则只查看指定任务中等待决定的请求。分页时请保持这一选择不变。队列游标 `cursor` 独立于事件日志，每次读取从游标所在位置之后开始。过去的 `request_opened` 事件所描述的请求现在可能已经关闭。

两种回答工具都使用待处理请求 ID。调用 `agy_respond` 一律视为由智能体回答。`response` 对象必须与请求相符。作答后，请求将从待处理队列中移除。重复作答可能返回 `stale_request`。

| 请求类型 | `response` | 效果 |
|---|---|---|
| 权限请求 | `{"decision": "deny"}` | 优先选择 `reject_once`。没有此选项时，如有 `reject_always` 则选择它 |
| 权限请求 | `{"decision": "allow"}` | 请求必须提供 `allow_once` 选项，且操作人员必须显式设置 `approval_relay = true` |
| 权限请求 | `{"option_id": "..."}` | 选择请求提供的拒绝选项，或在操作人员允许的情况下选择单次授权。智能体绝不能选择 `allow_always` |
| 问题 | `{"answers": {"q1": "Spaces", "q1_other": "free text"}}` | 接受选项标签或值，多选字段使用列表 |
| 问题 | 与表单匹配的 `{"content": {...}}`，或 `{"action": "decline"}` / `{"action": "cancel"}` | 将对应的回答或操作发送给 Antigravity |

<a name="human-review"></a>

### 人工审核

使用 MCP `2025-11-25` 时，服务器发送 `mode: "form"` 和完整的表单模式，包括带标题的 `oneOf` 单选项、多选数组和默认值。使用 MCP `2025-06-18` 时，服务器会将带标题的单选项（包括 **Allow once**（允许一次）和 **Deny**（拒绝））转换为 `enum` 和 `enumNames`，选项值保持不变。它会保留扁平的字符串字段（`minLength`、`maxLength`，以及 `format` 的 `date` / `date-time` / `email` / `uri` 格式）、数值和整数字段（整数形式的 `minimum` / `maximum`）、布尔字段（`default`）和字符串枚举字段，同时去掉非布尔类型的默认值，以及表单级的 `title` 和 `description`。

| `agy_review_request` 结果 | 含义 |
|---|---|
| `answered: true` | 桥接服务已发送通过验证的回答。明确选择 **Deny**（拒绝）也算作答 |
| `answered: false` | 审核人拒绝填写或取消了表单，或 300 秒的等待时间已到。请求仍待处理 |
| `human_review_required` | 客户端不支持表单、协商使用了 `2024-11-05` 或 `2025-03-26`，或在请求用户输入时报告了 `-32601` 等错误。六月版协议无法准确表示的问题也会触发此错误，例如带多选字段、`pattern` 或非整数边界值的问题。请求仍待处理 |
| `invalid_response` | 响应格式有误或回答未通过验证。桥接服务不会发送回答 |
| `stale_request` | 请求已解决或会话已结束。请检查 `agy_requests` 和 `agy_events`。迟到或重复的响应不能用于回答新表单 |

遇到 `human_review_required` 时，请向审核人展示 `error.next_steps` 中带引号的 `review` 命令。该命令使用当前安装的程序，并以 `error.ids.pending_request_id` 指定待审核的请求。如果使用了配置文件，命令还会包含 `--config`。审核人应先核对命令，再在自己的交互式终端中运行（Windows 上使用 PowerShell）。参见[审核流程](usage.zh-CN.md#permission-prompts)。任何备用处理方式都不会自动授权。

每次作答都会记录一条 `decision`，其中包括作答者 `by`（`human_client`、`human_terminal` 或 `agent`）、所选选项或操作以及作答时间。

<a name="session-controls"></a>

## 会话控制

| 工具 | 必填参数 | 可选参数 | 作用 |
|---|---|---|---|
| `agy_settings` | `task_id`、`request_id`，以及 `mode`、`model`、`effort` 中的至少一项 | — | 对于活跃的 ACP 会话，立即应用[设置](#acp-settings)。对于无头任务或已关闭的任务，保存设置供下次运行使用 |
| `agy_resume` | `task_id`、`request_id` | `replay_history`（`false`） | 确认先前的进程已清理后，核对处于 `needs_resume`、`uncertain`、`closed` 或 `interrupted` 状态的任务。返回的 `reconciliation` 包含 `before`、`previous_process`、`after`、`native_identity_verified`、`unknown` 和 `next_steps` |
| `agy_close` | `task_id`、`request_id` | `action`（`close`、`archive`、`unarchive`、`forget`） | `close` 取消待处理请求并尝试停止所管理的进程树，包括子智能体和后台命令。确认清理完成后解除文件夹占用。`archive` 还会隐藏任务。`unarchive` 将 `archived` 状态的任务恢复为 `closed`。`forget` 删除服务器中的记录并返回精简结果。对话仍保留在 Antigravity 中 |
| `agy_sessions` | `action` 必填，`workdir` 和 `project_id` 必须二选一。`import` 还需提供 `session_id`、`request_id`、`confirm_not_open: true` | — | `list` 列出该文件夹的原生对话。`import` 将其中一个对话导入为本地任务并加载其历史记录。对于已关联的任务，请用 `agy_list` 找到其 ID，再用 `agy_resume` 恢复 |

如果任务失联但其 `agy` 进程仍在运行且由当前代理进程管理，`agy_resume`、`agy_send`、`agy_settings` 和 `agy_interrupt` 都会返回 `state_conflict`。请先检查任务。用 `agy_close` 可以停止所管理的进程并取消待处理请求，无需作答。

主动关闭、因空闲或按最近最少使用（LRU）策略回收会话，以及执行 `server.py stop` 时，都会检查所管理的进程中是否仍有进程存活，即使无头模式已正常读到文件末尾（EOF）也一样。只有在对端声明支持时，ACP 才会尝试 `session/close`。对活跃会话执行 `close` 和 `archive` 时，可能返回 `shutdown` 回执，其中包含 `method`、`native_close`、`native_acknowledged`、`cleanup_confirmed` 和 `uncertain`。

- **本地清理已确认**。代理进程释放会话名额并解除文件夹占用。如果原生关闭功能不可用、请求遭拒、超时或响应丢失，回执中可能出现 `cleanup_confirmed: true`、`native_acknowledged: false` 和 `uncertain: true`。请另行查看轮次结果。
- **本地清理尚未确认**。代理进程可能返回 `transport_unavailable`，且 `error.shutdown.cleanup_confirmed: false`。任务可能仍处于 `uncertain` 状态，继续占用活跃会话名额并保留 [`cleanup` 占用记录](#folder-reservations)。请先检查主机进程和任务状态，再用新的 `request_id` 发起新的清理操作。如果丢失的是代理进程本身的响应，请参照[代理进程的响应丢失](#lost-broker-replies)处理。在 Windows 上，如果根进程退出后无法核实其作业对象的身份，即使检查并重试，仍可能无法确认清理结果。
- **先前的代理进程**。仅靠重启无法确认相关进程已经退出。当前代理进程会检查先前的 POSIX 进程组和具名的 Windows 作业对象（Job Object），不会向已记录的 PID 发送信号。在确认退出前，`agy_close` 和 `agy_resume` 都会返回 `state_conflict`。

主动取消通常会记录 `turn_status: "cancelled"`。执行 `server.py stop` 后，任务通常会变为 `interrupted`。如果在轮次结果确定前失去联系，该轮次可能显示 `turn_status: "unknown"` 和 `evidence_complete: false`。

<a name="forgetting-a-task"></a>

### 遗忘任务

以 `action: "forget"` 调用 `agy_close` 会删除本地任务、轮次、事件日志、请求和产物引用。在同一个 SQLite 事务中，代理进程还会记录文件清理事项，并将绑定到该任务的每一份操作回执替换为 `{"task_id": "TASK_ID", "forgotten": true}`。外层仍使用正常的成功响应格式。

- 使用相同操作键重复完全相同的调用（包括先前的启动、导入、更改设置、关闭或遗忘操作）时，会返回该精简回执，不会再次执行操作。与该任务关联的失败或结果不确定的操作也遵循这条规则。读取常规结果字段前，请先检查 `forgotten`。
- 沿用旧键却更改参数，仍会返回 `operation_conflict`。用新键操作已不存在的任务，会返回 `not_found`。待处理请求 ID 和操作键相互独立。已遗忘的问题或权限请求无法再作答。
- 遗忘任务会保留原生对话、工作文件、项目注册记录、托管检出目录及该目录的操作回执。请另行执行[工作树清理](#worktree-cleanup)。

代理进程会重试从磁盘删除任务独占的产物、日志和模式文件，重启后仍会重试。必要时，请关闭已打开的文件句柄，恢复私有文件的访问权限。代理进程会重新检查引用和文件身份，保留共享产物、替换后的文件和无法确认归属的旧文件。成功回执仅能确认逻辑删除，不能保证数据无法通过取证手段恢复。

如果代理进程明确报告无法核实文件归属或无法提交移除操作，请先恢复访问权限，再用 `agy_get` 确认任务仍存在，之后才能用新键再次尝试遗忘任务。如果是[代理进程的响应丢失](#lost-broker-replies)，请使用原键和完全相同的参数。

<a name="acp-settings"></a>

### ACP 设置

首次更改设置前，桥接服务会检查本地已知的所有约束。重新打开会话时，检查范围包括已保存的值和本次请求的值。如果已知请求的模型不可用，权限模式就会保持不变。检查通过后，ACP 按顺序应用各个字段（`mode`、`model`、`effort`）。更换模型可能会改变可选的思考深度，因此桥接服务会再次检查这些选项。发送提示词前，如果验证失败或设置发生冲突，桥接服务就不会发出提示词。

如果中途遭到拒绝或响应丢失，之前的变更可能已生效。即使明确被拒绝（`uncertain: false`），部分设置也可能已经改变。请查看原调用或返回 `operation_uncertain` 的重试结果中的 `error.settings_receipt`。如果成功恢复 ACP 会话时还恢复了设置，结果中可能包含 `reconciliation.settings_receipt`。

| 字段 | 含义 |
|---|---|
| `acknowledged` | 本次操作期间对端已确认的字段 |
| `observed` | 生成回执时观测到的 `mode`、`model` 和 `effort` 的最新值 |
| `unknown` | 没有确认值（`null`）的字段。更改模型的响应丢失时，思考深度也可能未知 |
| `failed_field` | 变更失败或发生冲突的字段，或 `null` |
| `conflicting_observation` | 已记录的矛盾更新，即使后续更新再次改变了该值也会保留 |

再次更改设置前，请查看 `agy_get` 和 `agy_capabilities`。系统不会自动回滚。如果确认消息丢失或出现相互冲突的更新后，结果显示 `mode_confirmation_required: true`，请用 `agy_settings` 确认要使用的 `mode`，或在 `agy_send` 中显式传入该字段。用 `expected_turn_id` 避免误操作已过期的轮次。仅恢复会话无法确认权限模式。

<a name="native-identity-and-history-replay"></a>

### 原生会话身份与历史记录回放

`agy_resume` 绝不会提交提示词。常规 ACP 恢复操作在对端支持时使用 `session/resume`。常规无头恢复操作只检查本地状态，返回 `reconciliation.native_identity_verified: false`。即使任务处于空闲状态，也可能没有对应的原生对话。成功恢复 ACP 会话或加载历史记录后，该检查项会显示 `true`。

在无头模式下继续已有对话时，**每次发送**都需要 `agy` 1.5.20 或更高的稳定版，即使之前已成功加载该对话也一样。[Google 在 1.5.20 中的修复](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.20)让 `--conversation` 能够拒绝不存在的对话 ID。如果版本过旧、属于预发布版或无法识别，就会在发送提示词之前返回 `unsafe_headless_continuation`。桥接服务绝不会改用新对话。较早的受支持版本仍可新建无头任务并执行其支持的 ACP 操作。

无头任务要判定为成功，必须在本次运行中观测到对话 ID，且该 ID 必须与任务及其他所有已报告的对话 ID 一致。不匹配可能导致运行中断、结果失效。此时任务可能已经开始执行，请先检查任务和工作区再采取后续行动。

无论使用哪种引擎，设置 `replay_history: true` 后，只要对端支持，桥接服务就会请求 ACP `session/load`。请在 `reconciliation.history` 中查看 `source: "session/load"`、本地 `turn_id`、`reason` 和 `status`。如果可以确定，`native_ordinal` 会给出该输入在回放中的位置，从 1 开始计数。在桥接服务之外发送的消息可能会改变这个位置。

| 状态 | 效果 |
|---|---|
| `restored` | 为当前结果未知的轮次找到了唯一匹配的助手回复文本，用于填充 `final_message` 及其 `summary` 预览 |
| `unattributed` | 执行证据不足或相互矛盾。现有文本保持不变，回放的事件仍保留在日志中 |
| `preserved` | 没有结果未知的轮次需要恢复。已确定的结果保持不变 |

桥接服务会检查对话，以及准备发送的完整输入（含附件）的私有指纹。已记录的原生消息 ID 或轮次 ID 必须一致。没有目标 ID 时，先前的输入和本次匹配到的输入必须按顺序一一对应。对于难以区分的重复输入、无法验证的旧记录、追加过指令的轮次，以及会缩短或替换已观测到的回答的文本，桥接服务都不会将其归到特定轮次。

报告包含 `agent_version`。如果无法确认当前版本是否包含[针对加载响应过早和历史记录截断问题的 1.5.15 修复](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.15)，报告还会包含 `version_warning`。即使已有这项修复，`completeness` 仍为 `"unverified"`。历史记录无法提供确切的时间信息或停止原因。原本未知的结果仍为 `unknown`，执行证据仍不完整。发送新指令前，请按 `reconciliation.next_steps` 操作并检查 `agy_get` 和 `agy_history`。

<a name="worktrees-and-diffs"></a>

## 工作树与差异

用 [`agy_diff`](#diff-coverage) 查看当前变更。对于托管工作树，以 `action: "handoff"` 调用 `agy_worktrees` 会将相对于基准提交的完整补丁保存为产物。要在创建检出目录的同时启动任务，请使用 [`agy_start` 的 `worktree` 参数](#tasks)。

| `agy_worktrees` 操作 | 参数 | 作用 |
|---|---|---|
| `plan` | `name` 必填，`repo` 和 `project_id` 必须二选一，`base` 可选（默认为 `HEAD`） | 保存含文件夹、分支 `agy/NAME`、基准提交和 `plan_id` 的计划。传入 `repo` 路径会注册项目。检出目录需另行创建 |
| `create` | `plan_id`、`request_id` | 如果制定计划后没有发生变化，则创建工作树并返回其 `project_id` |
| `inspect` | `project_id` 和 `path` 必须二选一 | 返回分支、当前提交、基准提交、未保存的变更和领先于基准的提交 |
| `handoff` | `task_id` 和 `project_id` 必须二选一 | 将基准提交以来的所有变更按原始字节保存为补丁产物（≤ 1 MiB）。包括已跟踪文件、已暂存和未暂存的变更、未被仓库的 `.gitignore` 文件或 `info/exclude` 忽略的未跟踪文件，以及分支上的提交。返回 `artifact_id`、`sha256`、`files` 和 `commits` |
| `cleanup` | `project_id`、`request_id`，`keep_branch` 可选（默认为 `false`） | 移除干净的托管工作树，通常也移除其分支。返回 `removed` 和 `branch_kept` |

名称须由 `A-Z a-z 0-9 . _ -` 范围内的 1–64 个字符组成，不能以 `.` 或 `-` 开头，不能包含 `..`，也不能以 `.` 或 `.lock` 结尾。工作树位于 `REPO.worktrees/NAME` 或 `worktree_root` 下。此功能需要 Git 2.36 或更高版本。在设置中指定 `worktrees = false` 可关闭此功能。

服务器运行 Git 时会忽略系统和个人 Git 配置及任何 `core.excludesFile` 设置，禁用钩子、文件系统监视器和外部辅助程序，并拒绝处理配置可能触发程序运行的仓库（见[安全说明](security.zh-CN.md#the-servers-own-git)）。如果已有检出目录中的文件依赖继承的 `core.autocrlf` 设置，且仓库本身没有配置换行符规范化，就可能看到整份文件的换行符差异（见[故障排查](troubleshooting.zh-CN.md#worktrees-and-diffs)）。只有在没有任务占用该仓库或工作树时，服务器才会运行 Git。它绝不会执行合并、推送、变基，也不会删除未保存的工作。

<a name="worktree-cleanup"></a>

### 工作树清理

请先检查工作树并审核交接内容。如果检出目录被锁定、已被替换或有未清理的变更，清理操作会被拒绝。存在未跟踪或被忽略的文件也在此列。设置 `keep_branch: true` 可以保留分支。如果分支在基准提交之后还有新提交，则必须采用这一设置，其他检查仍然有效。

移除前，代理进程会记录要移除的检出目录，并保留其私有身份凭据，直到 SQLite 确认清理完成。恢复时可以据此确认已经完成的操作，无需重复执行有破坏性的 Git 命令。

- **Git 已完成，正在等待确认**。遇到 `operation_uncertain` 时，请恢复对私有状态数据的访问权限，用原键重试完全相同的清理操作。重启代理进程也会重试确认。确认成功后，再用该键重试就会返回原来的结果。针对已移除的注册记录发起新调用可能会返回 `not_found`。
- **只剩下分支**。清理操作中断后，例如收到 `worktree_refused` 且 `uncertain: true`，请用 `inspect` 检查检出目录、Git 注册记录和分支。如果 `directory_exists: false`、`registered: false`，并且 `head` 指向保留分支的最新提交，就可以使用相同的 `project_id`、新键和 `keep_branch: true` 发起一次**新的**清理操作，以注销本地项目。预期结果为 `removed: false` 和 `branch_kept: true`。原操作的结果可能仍不确定。
- **身份不明**。如果路径已被复用、Git 注册记录仍指向不存在的目录，或无法验证回执，请停下来手动检查。切勿强制删除分支、丢弃私有凭据或移除替换后的检出目录。

<a name="diff-coverage"></a>

### 差异覆盖范围

`agy_diff` 需要 `task_id`，还可传入 `turn_id`、`format`（`patch` 或 `stat`）、`offset` 和 `limit`。请等到轮次结束、工作区占用解除后再调用。查看 `engine` 可知任务使用的引擎（`acp` 或 `headless`）。旧版字段 `source` 用来区分 Git 比较（`git`）和报告的文件修改（`acp`），即使是无头任务也一样。

| `coverage.hunks` | `coverage.scope` | 结果展示的内容 |
|---|---|---|
| `git` | `workspace` | 当前整个工作树相对于 `HEAD` 或托管工作树基准提交的差异。包括未跟踪文件，但仓库的 `.gitignore` 文件或 `info/exclude` 忽略的文件除外。传入 `turn_id` 只会检查该轮次是否存在 |
| `observed` | `task` 或 `turn` | 范围内所有已报告路径都记录了修改内容 |
| `partial` | `task` 或 `turn` | 仅记录了部分已报告路径的修改内容 |
| `paths_only` | `task` 或 `turn` | 仅知道路径名 |
| `none` | `task` 或 `turn` | 没有报告此范围内的修改 |

不使用 Git 时，传入 `turn_id` 会选定该轮次并设置 `coverage.turn_id`。否则，观测范围为整个任务。请查看 `warning` 和 `observed_paths`。在选定范围内，只要某条路径缺少任何一个差异块，就会被列入 `path_only_paths` 并从 `files`、`patch` 和 `stat` 中省略。只有 `coverage.verified_empty: true` 才能确认 Git 比较结果为空。仅凭空页、根据观测记录生成的空补丁或 `truncated: false`，都无法作出这一判断。

按字符分页读取，每次将 `next_offset` 作为下一页的 `offset`，直到它为 `null`。读取补丁时，先拼接所有页面，再解码 `base64` 或编码为 `utf-8`。请根据原始字节验证 `sha256`。如果各页的摘要值发生变化，请从头重读。超过 4 KiB 的补丁和所有交接操作还会返回 `artifact_id`。使用关联的 `task_id`，即可通过 [`agy_get` 的产物分页功能](#artifact-pages)读取存储的原始字节。

<a name="folder-reservations"></a>

## 文件夹占用

任务或 Git 操作只要持有下列任一占用记录，就会占用其所在文件夹和 `add_dirs` 指定的目录。

| `claims[].kind` | 持有条件 |
|---|---|
| `turn` | `agy` 进程仍在运行（或正在启动），且有轮次正在启动、运行或中断 |
| `request` | `agy` 进程仍在运行，且有问题或权限请求等待回答 |
| `background` | `agy` 进程仍在运行，且智能体在轮次结束后仍在自主工作，或有工具调用尚未结束（如定时器） |
| `subagents` | `agy` 进程仍在运行，且任务启动的原生子智能体可能仍在运行（占用持续到任务关闭） |
| `headless` | 无头模式下的进程仍在运行 |
| `recovery` | 任务处于 `needs_resume` 或 `uncertain` 状态。由于已记录启动意图，即使代理进程重启，仍会保留这项占用，直到成功关闭或恢复任务 |
| `cleanup` | 代理进程尚未确认所管理的进程树已退出。独立的布尔字段 `process.cleanup_pending` 为 `true`。一个任务可以同时持有 `cleanup` 和 `recovery` 两项占用记录 |
| `starting` | 服务器正在处理任务对该文件夹的准入请求（持续几秒） |
| `worktree` | 服务器正在该仓库中运行 Git，执行工作树操作或比较差异 |

存在占用记录时，在同一文件夹、其上级目录或子目录中启动其他任务会被拒绝，返回 `workspace_busy`。Windows 和 macOS 上的路径比较不区分大小写。

要用 `agy_send` 向同一任务发送普通后续消息，请等到当前轮次结束，所有待处理请求均已解决。只有 ACP 在轮次运行过程中接受输入。此时请使用 `steer: true`，并将 `expected_turn_id` 设为当前的 `turn_id`。如果清理或恢复尚未完成，发送后续消息会返回 `state_conflict`，直至任务关闭或状态核对完成。

<a name="limits"></a>

## 各项限制

| 限制项 | 限值 |
|---|---|
| 运行中的 `agy` 进程数 | `max_live_sessions`（4）。需要腾出名额时会关闭空闲进程 |
| 提示词 | 256 KiB 文本 |
| ACP 单行（两个方向相同） | 8 MiB |
| MCP stdio 单帧（含批量消息） | 32 MiB |
| 事件数据 | 每个事件的消息文本最多 16 KiB（超出部分在下一个事件中继续）。工具输出预览为 4 KiB（完整输出保存为产物）。无法识别的 Antigravity 更新限于 8 KiB，并标记为 `truncated` |
| 工具结果 | 8 MiB（产物可分页读取） |
| 交接补丁 | 1 MiB |
| `agy_events` 等待时间 | 25 秒 |

<a name="calling-tools-from-the-command-line"></a>

## 从命令行调用工具

以下示例使用源码检出目录和默认配置。从其他目录运行时，请将 `server.py` 替换为用引号括起来的绝对路径。如果是通过软件包安装的，请用 `antigravity-local-mcp` 替换 `python3 server.py`。如需指定配置文件，请在 `call` 前插入 `--config "/absolute/path/config.toml"`。

```bash
python3 server.py call agy_status
python3 server.py call agy_get --args '{"task_id": "TASK_ID", "view": "result"}'
echo '{"task_id": "TASK_ID"}' | python3 server.py call agy_history --args -
```

命令会在需要时启动代理进程，并打印与客户端收到的内容相同的 JSON。`agy_review_request` 需要 MCP 客户端。在终端中，请使用[生成的审核命令](#human-review)。
