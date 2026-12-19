<a name="limitations"></a>

# 功能限制

[English](limitations.md) · **简体中文**

[返回 README](../README.zh-CN.md)

Antigravity MCP 通过 [`agy acp`](https://antigravity.google/docs/cli/acp/)、[无头模式](https://antigravity.google/docs/cli/headless)和文档列出的子命令使用官方 CLI。运行时支持的使用方式见[使用条款](../README.zh-CN.md#terms-of-use)。

在 Linux 上录制的测试样本覆盖 `agy` 1.5.13。其他版本和功能组合使用模拟测试配置验证。请检查本机安装的 CLI 和你的任务实际提供的选项。

<a name="not-supported-on-purpose"></a>

## 设计上不支持的功能

桥接服务将身份验证、账号限制和权限检查交由官方 CLI 处理。

| 功能 | 不支持的原因 | 可用做法 |
|---|---|---|
| 跳过权限请求（`--dangerously-skip-permissions`、Turbo 预设） | 这会对所有工具关闭 Antigravity 的权限引擎。Google 建议仅在沙箱或用后即弃的环境中使用 | 为信任的命令添加[允许规则](https://antigravity.google/docs/permissions)，使用 `mode: "accept-edits"`，或在 Antigravity 提供 Auto 模式时使用该模式 |
| 由调用方智能体声称用户已批准 | 服务器根据审核渠道判断答复者身份 | 通过 `agy_review_request` 或提供的终端命令批准。只有你能在[配置文件](configuration.zh-CN.md)中设置 `approval_relay = true`，允许智能体代为给予单次授权 |
| 通过服务器登录或退出登录、在工具参数中传入 API 密钥、读取或复用 Antigravity 的登录令牌 | 官方 CLI 负责身份验证。`installation_ready` 可能为真，但 `signed_in` 仍为假或未知 | 在同一台计算机上用同一操作系统账号运行 `agy` 并登录。通过 SSH 连接时使用 `agy acp --login`。如果探测没有得出明确结论，请查看 `sign_in_reason` |
| 使用 Antigravity 凭据或权益直接访问模型，或代理对底层模型的直接访问 | [第 6 节](https://antigravity.google/terms/)对在官方运行时之外使用凭据或权益作了限制 | 通过未经修改的 CLI 所支持的接口委派工作 |
| 将服务器伪装成其他编辑器 | ACP 客户端会将自身标识为 `antigravity-mcp` | 用 `agy_models` 查看账号的默认设置，用 `agy_capabilities` 查看具体任务上次提供的选项 |
| 超出配额或触发速率限制后继续重试，或切换账号或模型来继续运行 | 账号限制由 Google 设定。服务器不会自行重试失败的轮次 | 用 `agy_usage` 查看剩余比例和重置时间，选用成本更低的模型，参阅 [Antigravity 套餐](https://antigravity.google/docs/plans) |
| Remote Agents（`--remote-agent`）和 Remote Control（`--remote-control`） | 这些功能会将工作转移到 Google 的云端，或向其他设备开放会话。本服务器只用于在本机工作 | 直接使用 `agy` 访问这些功能 |
| 插件或 MCP 服务器请求打开登录页面（URL elicitation），通过客户端在终端中登录 | 涉及敏感信息的登录操作必须在你控制的浏览器或终端中完成，不能经由其他智能体 | 使用 `/plugin` 命令在 `agy` 中登录插件。服务器未声明支持 URL elicitation，因此 Antigravity 会采用自己的安全备用方式 |
| Antigravity 的 ACP 系统提示词扩展（`_meta.antigravity.systemPrompt`） | 其格式没有公开文档 | 将指令写在提示词中，或写入 `GEMINI.md`、`AGENTS.md` 等 Antigravity [规则文件](https://antigravity.google/docs/rules) |
| `agy` 的内部标志（备用端点、身份验证后端、工作进程） | 未在面向用户的文档中说明 | 无 |
| 通过服务器执行任意 shell 命令、访问文件或更改设置 | 这些操作会绕过 Antigravity 的权限引擎和沙箱 | 请 Antigravity 智能体完成工作，在 `agy` 中更改设置（`/config`、`/permissions`） |

<a name="cli-and-session-limits"></a>

## CLI 和会话限制

| 功能 | 实际行为 | 可用做法 |
|---|---|---|
| 将原生子智能体作为独立任务 | 桥接服务在父任务下跟踪原生子智能体的活动。它无法确认每个子智能体是否完成工作，也无法为它们提供独立的任务 ID | 跟踪父任务的事件。父任务在关闭前会一直占用其文件夹 |
| 转发问题和权限请求 | 录制的 `agy` 1.5.13 测试样本中没有转发行为。Google 在 [1.5.16](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.16) 中记录了相关修复。如果请求的会话 ID 无法与该任务匹配，桥接服务会拒绝该请求 | 用 `agy_requests` 查看当前会话中需要决定的事项。需要人工决定的交给 `agy_review_request`。仅凭 [`possible_subagent_wait` 警告](usage.zh-CN.md#background-work-and-native-subagents)无法确认是否有待审批的请求 |
| 轮次结束后继续工作 | 定时器触发或子智能体完成工作时，智能体可以自行唤醒并继续工作，无需新的提示词 | 服务器会将其记录为后台活动（`activity: "background"`）。活动期间请持续轮询 |
| 从现有对话创建分支 | 仅 Antigravity 的终端界面提供 `/fork`，ACP 不支持创建对话分支 | 用对话摘要启动新任务，或在 `agy` 中创建对话分支，再用 `agy_sessions` 导入 |
| 从 Antigravity 的历史记录中删除对话 | 桥接服务没有删除原生对话的操作。调用 `agy_close` 并指定 `action: "forget"` 只影响桥接服务的本地状态 | 查看已安装的 Antigravity 提供哪些历史记录管理功能。详见[桥接服务保留的数据](security.zh-CN.md#stored-data) |
| 回退轮次（`/rewind`）和用 `/btw` 临时提问 | 仅终端界面支持 | 直接使用 `agy` |
| 在任务中使用由 CLI 自行响应的斜杠命令（`/model`、`/usage`、`/config`、`/permissions` 等） | 这些命令由 CLI 直接处理 | 使用 `agy_models`、`agy_usage` 或 `agy_settings`。用 `agy_capabilities` 查看可作为提示词发送的智能体命令 |
| 无头任务（`engine: "headless"`）中的审批 | 无头模式无法请求授权。Antigravity 会自行拒绝此类操作，并将其列在 `denied_actions` 中 | 使用默认的 ACP 引擎，或添加允许规则 |
| 向无头任务追加指令、在无头提示词中使用图片 | 无头模式每次运行只接受一条文本提示词 | 使用 ACP 引擎 |
| 保证在指定时刻停止 | 只有在无头模式下调用 `agy_start` 和 `agy_send` 才能传入 `timeout_seconds`。桥接服务只为当前轮次转发原生 `--print-timeout` 参数，没有额外的看门狗在时限到达时终止进程 | 为每个需要限时的轮次分别设置[输出时限](usage.zh-CN.md#headless-print-deadlines)。持续轮询 `agy_events` 直到轮次结束，再检查结果 |
| 无头任务中的操作被拒绝后返回结构化输出 | Antigravity 会直接结束此次运行，不产生输出。结果包含 `structured_output: null` 和 `structured_output_missing` 警告 | 为该操作添加允许规则，或仅在不需要审批的轮次中请求结构化输出 |
| 在 Windows 上正常中断无头轮次 | 后台代理进程（broker）运行时没有控制台，因此 Antigravity 的控制台中断信号（`CTRL_BREAK`）不一定能送达 `agy`。此时服务器会尝试停止进程树，并将该轮次标记为 `forced: true`。Antigravity 的对话中可能没有此次中断的记录 | 在 Windows 上运行耗时较长的轮次时，优先使用 ACP 引擎。此时 `agy_interrupt` 使用 `session/cancel` |
| 脱离所管理的进程组或 Windows 作业对象的辅助进程 | 清理和只读状态核对仅适用于代理进程管理的 POSIX 进程组或 Windows 作业对象（Job Object）。自行新建进程组或脱离作业的辅助进程不在其管理范围内 | 让子命令在受管理的进程组或作业内运行。如果工具启动了独立的守护进程，请手动停止已脱离管理的辅助进程 |
| Windows 上清理尚未确认 | 代理进程尽可能使用已验证的命名作业对象，否则会使用未命名的作业，或对仍在运行且由它管理的根进程执行 `taskkill`。停止作业后，代理进程还会等待所保留的成员进程句柄发出退出信号。如果缺少进程归属证据，仅凭作业成员计数为零无法确认清理完成。没有可验证的作业时，根进程退出后，代理进程可能无法再跟踪其后代进程 | 检查主机进程及 `process.cleanup_pending`（由 `agy_get` 返回）。确认安全后重试 `agy_close`，并使用新的 `request_id`。只要无法确认进程已退出，占用记录就可能保留 |
| macOS 上清理尚未确认 | 等待进程组退出时，如果检查返回 `EPERM`，代理进程会重试检查，直至达到清理时限。若错误持续存在，清理将保持未确认状态 | 查看[文件夹占用](tools.zh-CN.md#folder-reservations)并检查进程组，然后再重试 `agy_close` |
| 上次运行代理进程时遗留的进程 | 单凭重启无法证明进程已退出。代理进程会检查之前的 POSIX 进程组和 Windows 命名作业，不会向已保存的 PID 发送信号。如果无法确认进程已退出，`agy_resume` 和 `agy_close` 都会返回 `state_conflict` | 检查先前的进程树，等它退出后再重试 |
| 用旧版代理进程打开新版状态数据库 | 旧版代理进程会拒绝新版数据库架构。当前架构版本为 6 | 升级前，用原配置停止代理进程，并完整备份私有状态目录。降级时，在代理进程停止期间还原匹配的备份 |
| ACP 任务中的结构化输出（`output_schema`） | 只有无头模式支持 `--json-schema` | 用 `engine: "headless"` 启动任务 |
| 在所有环境中使用 Auto 模式 | Antigravity 仅为个人账号提供 Auto 模式，并要求终端沙箱可用（Windows 11 24H2 需安装 2026 年八月更新或更高版本，Linux 和 macOS 需有可用的沙箱） | 使用 `accept-edits` 或允许规则 |
| 将智能体集群（`/swarm`）、团队（`/teamwork`）和工作流（`/run-workflow`）作为独立任务 | 它们像子智能体一样在任务内部运行，无法通过 ACP 查看其成员。它们会消耗大量配额 | 可按需将它们作为斜杠命令使用，并跟踪父任务 |

<a name="other-limitations"></a>

## 其他限制

| 限制 | 原因 | 可用做法 |
|---|---|---|
| 调用方智能体必须轮询进度 | 各 MCP 客户端处理通知的方式不同。`has_more: false` 在 `agy_events` 中仅表示事件日志已读到末尾 | 轮询时将 `wait_seconds` 设为不超过 25 的值。分别跟踪[任务和请求的分页结果](tools.zh-CN.md#events)，用 `agy_requests` 查看待决定的事项 |
| 部分客户端的参数提示不完整 | 客户端可能将输入架构扁平化，隐藏某个操作或视图需要的参数。即使参数有效，也可能引用已过期的请求或不可用的模型 | 遵循[工具参考](tools.zh-CN.md#annotations-and-input-schemas)，用 `agy_requests` 查看待决定的事项，用 `agy_capabilities` 查看任务上次提供的选项 |
| JSON-RPC 批处理 | stdio 适配器仅在协商使用 MCP `2025-03-26` 后才接受传入的批量请求。它不会主动发起批处理 | 单独发送 `initialize`。其他受支持的协议版本均使用单条消息 |
| 服务器和 `agy` 必须在同一台计算机上以同一操作系统账号运行，且 `agy` 须已在该账号下登录 | `agy acp` 使用该账号缓存的登录信息 | 在运行 MCP 客户端的计算机上安装并登录 `agy` |
| 回复丢失后无法保证操作恰好执行一次 | 代理进程或 `agy` 可能在失去联系前已接受请求 | 先检查状态。如果[代理进程的回复丢失](tools.zh-CN.md#lost-broker-replies)，请保留原操作键和原参数。对于代理进程仍持有的 `uncertain` 会话，请按[恢复步骤](usage.zh-CN.md#recovery)操作 |
| ACP 设置只更改了一部分 | 前面的字段生效后，后续字段仍可能更改失败 | 检查[设置回执](tools.zh-CN.md#acp-settings)，并在需要时明确确认所需的权限模式 |
| 在低于 `agy` 1.5.20 稳定版或无法识别的版本上向无头任务发送后续消息 | 较早的 CLI 在遇到不存在的 ID 时可能启动新对话。常规无头恢复只检查本地状态 | 请先升级再继续。如果在报告 ID 不匹配前工作已经开始，[原生会话身份检查](tools.zh-CN.md#native-identity-and-history-replay)也无法撤销这些工作 |
| 实时事件缺失或回放不完整 | 历史记录不包含轮次最终停止的原因。旧记录可能缺少识别回复所需的输入指纹 | 调用 `agy_resume` 并指定 `replay_history: true`，只能恢复能够唯一确定归属的文本。用 `agy_events` 查看无法确定归属的历史记录。结果未知的轮次仍保持 `unknown` |
| 客户端审核表单不可用 | 部分客户端不支持表单或会返回 `-32601`。MCP `2025-06-18` 仅支持扁平表单中的基本类型字段和单选字符串字段，不支持多选题 | 遇到 `human_review_required` 时，请求仍待处理。请使用[带引号的终端命令](security.zh-CN.md#what-needs-a-person)，或在支持表单的 MCP `2025-11-25` 客户端中审核 |
| 即使只读取一小页产物，也可能需要读取整个文件 | 首次访问时，[校验过程](architecture.zh-CN.md#artifact-verification)会扫描整个文件。对于超过 256 MiB 或缺少可靠文件标识的文件，每读取一页都要扫描整个文件 | 读取整个产物时，请[增大每页的字符数](tools.zh-CN.md#artifact-pages)。如果结果过大，请减小 `limit`（错误码 `result_too_large`） |
| 使用 `forget` 后立即或安全地擦除数据 | 系统仍会保留最简操作回执。共享文件和归属不明的旧数据可能会保留。在 Windows 上，文件被打开时可能延迟删除 | 关闭读取文件的程序，让代理进程重试尚未完成的删除操作。重启后也会重试。请保护好[状态目录和备份](security.zh-CN.md#stored-data) |
| 托管工作树的清理中断 | Git 可能已完成移除，但 SQLite 还未确认。恢复时不会自动重复 Git 移除操作 | 恢复对私有状态数据的访问，用原操作键重试完全相同的清理调用。如果[检查](troubleshooting.zh-CN.md#worktrees-and-diffs)表明只剩下分支，请使用新操作键和 `keep_branch: true`。切勿强制移除，也不要删除后来替换到同一路径的检出目录 |
| 在 Git 仓库之外，`agy_diff` 返回空结果 | 旧版字段 `source: "acp"` 涵盖两种引擎。`engine: "headless"` 的任务可能只报告路径。即使 `truncated: false`，空补丁也不足以证明工作区干净 | 检查 [`coverage.scope` 和 `coverage.hunks`](tools.zh-CN.md#diff-coverage)、`observed_paths`、`path_only_paths` 和 `warning`。只有 Git 比较才能返回 `coverage.verified_empty: true` |
| 在 `agy_worktrees` 和 `agy_diff` 中使用个人或系统级 Git 配置（如 `core.excludesFile` 或继承来的 `core.autocrlf`） | 出于设计考虑，服务器调用的 Git 会忽略个人和系统级 Git 配置以及任何 `core.excludesFile` 设置（详见[安全与隐私](security.zh-CN.md#the-servers-own-git)） | 将共享忽略规则写入 `.gitignore`，本机专用规则写入 `git rev-parse --git-path info/exclude` 指向的文件，行尾规则写入仓库的 `.git/config`（`git config core.autocrlf true`）或 `.gitattributes` |
| 不支持远程访问和 HTTP 传输 | 设计上仅限本地使用 | 在运行 MCP 客户端的同一台计算机上运行服务器 |
| MCP 2026-07-28 Tasks 扩展 | 尚未实现 | 使用常规工具 |
