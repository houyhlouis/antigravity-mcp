<a name="changelog"></a>

# 更新日志

[English](CHANGELOG.md) · **简体中文**

本页记录项目的所有重要变更。项目遵循[语义化版本规范](https://semver.org/)。

<a name="020-unreleased"></a>

## 0.2.0（尚未发布）

桥接服务保留了 23 个工具的名称、选择器默认值、全部四个 MCP 协议版本、请求和操作的别名、版本 1 的结果封装格式以及现有的默认安全设置。

<a name="upgrading-from-012"></a>

### 从 0.1.2 升级

**[升级](docs/installation.zh-CN.md#updating)前，请退出客户端，使用原配置停止后台代理进程（broker），并备份整个私有状态目录**。代理进程首次启动时，会在一个事务中完成 SQLite 数据库从结构版本 3 到 6 的迁移。旧版代理进程会拒绝使用新结构。要降级，请在代理进程停止期间还原相互匹配的备份、配置和桥接服务版本。

迁移会保留注册信息、历史 ID 和项目别名。数据库结构版本 4 可防止旧版代理进程将队列中的私有产物内容当作 stderr。版本 5 将回执与任务关联，并跟踪待执行的清理操作。版本 6 为[工作区占用记录、恢复状态和 ACP 提供的模型选项建立索引](docs/architecture.zh-CN.md#indexed-task-lookups)，不改变任务修订号。

<a name="continuing-a-task"></a>

### 继续执行任务

- 两个引擎都要求 `agy` 版本至少为 1.5.0。可执行文件被替换后，会刷新缓存的探测结果。**无头模式下发送后续消息现在要求使用 1.5.20 或更高的稳定版**。如果 CLI 版本过旧、属于预发布版或无法识别，`agy_send` 会在发送提示词前返回 `unsafe_headless_continuation`。在本地按常规方式恢复无头任务时，会报告 `native_identity_verified: false`。
- 无头模式的 `agy_send` 新增可选参数 [`timeout_seconds`](docs/usage.zh-CN.md#headless-print-deadlines)。与 `agy_start` 一样，传入不小于 1 的整数即可为原生 CLI 设置仅在当前轮次生效的 `--print-timeout`。省略时不会传递该参数。ACP 会在分派前拒绝该选项。
- 修复了两个引擎在后续轮次中[回放历史记录](docs/tools.zh-CN.md#native-identity-and-history-replay)的问题。`reconciliation.history` 会报告回复是否匹配。存在歧义或无法核实的历史记录仍保留在日志中。即使恢复了文本，原本未知的结果仍然未知。
- 在 Unix 套接字和 Windows 管道上，现在能区分发送前失败和操作可能已改变状态后[丢失代理进程回复](docs/tools.zh-CN.md#lost-broker-replies)这两种情况。请检查 `error.uncertain`、`error.ids` 和 `error.next_steps`。重复带操作键的调用时，只能使用原键和完全相同的参数。
- 新增 [ACP 设置检查和逐字段回执](docs/tools.zh-CN.md#acp-settings)。即使后续设置被拒绝，先前的变更也可能已经生效。请检查 `error.settings_receipt`，并在 `agy_get` 显示 `mode_confirmation_required` 时明确确认要使用的模式。
- 更改了[遗忘任务后再次使用原操作键的行为](docs/tools.zh-CN.md#forgetting-a-task)。再次使用先前绑定到该任务的操作键（包括启动、设置和关闭操作的键）时，成功结果中现在只返回 `task_id` 和 `forgotten: true`。私有文件清理在重启后仍会重试，并保留共享产物。在 Windows 上，代理进程现在会在删除文件前统一使用创建时间核对文件身份。

<a name="cleanup-and-evidence"></a>

### 清理与执行证据

- 为 `agy_close`、空闲会话回收、按最近最少使用（LRU）原则回收会话以及 `server.py stop` 增加了进程树清理检查。无法确认清理完成时，任务可能继续占用活跃会话名额，并同时保留 `cleanup` 和 `recovery` 占用记录。独立的布尔字段 `process.cleanup_pending` 表示是否仍有清理工作待完成。恢复时绝不向上一个代理进程管理的 PID 发送信号。
- 在 Windows 上，即使作业对象报告活跃进程数为零，代理进程仍会检查保留的进程句柄是否发出退出信号。如果无法充分证明进程归属于该作业对象，清理可能仍处于待完成状态。在 macOS 上，代理进程检查进程组是否退出时，遇到临时权限错误会在原有时限内重试。
- 对活跃会话调用 `close` 和 `archive` 时，新增可选的 [`shutdown` 回执](docs/tools.zh-CN.md#session-controls)，分别报告本地清理情况和原生 CLI 的确认情况。`forget` 返回最简结果。
- 即使 ACP 选项为 null 或可选的用量信息格式有误，也会保留有效的停止原因。必要结果无效时，任务通常会变为 `failed`，轮次结果为 `unknown`，执行证据不完整。
- 将私有产物的写入操作加入持久化队列，以便重启后重试。对于与最终回复一起缓冲的 ACP 更新，代理进程会在提交轮次后尝试写入。即使标有 `evidence_pending: true`，轮次结果仍可读取。在产物写入期间，只有读取队列中尚不可用的产物才会返回可重试的 `state_conflict`。
- [工作树清理](docs/tools.zh-CN.md#worktree-cleanup)回执会保留到 SQLite 确认原检出目录已移除。恢复时绝不自动重复执行有破坏性的 Git 命令。
- 为 `agy_diff` 增加了 `engine` 和[差异覆盖范围](docs/tools.zh-CN.md#diff-coverage)，同时保留原有的 `source` 取值。在 Git 仓库之外，结果会指出哪些路径缺少编辑差异块。只有 `coverage.verified_empty: true` 才能确认 Git 比较结果为空。

<a name="client-and-tool-behavior"></a>

### 客户端与工具行为

- stdio 新增对[传入的 JSON-RPC 批量请求](docs/tools.zh-CN.md#stdio-batches)的支持，仅在协商使用 MCP `2025-03-26` 时生效。通知仍不会收到回复，三月版协议的工具结果仍使用文本封装。
- 修复了客户端声明支持表单却无法显示时的[人工审核](docs/tools.zh-CN.md#human-review)问题。`human_review_required` 包含已加好引号的终端命令，适用于当前安装方式和配置。拒绝填写、取消表单或超时会返回 `answered: false`。上述两种返回情况都会让请求保持待处理状态。
- `agy_events` 现对[事件日志、任务和待处理请求分别分页](docs/tools.zh-CN.md#events)。较早进入等待状态的任务即使不在前 50 个快照中，也能出现在队列里。即使在 `outcome` 视图中，`event_task_ids` 也会标明受影响的任务。
- 分开报告[桥接服务与 CLI 的版本、安装就绪情况和登录状态的判断依据](docs/tools.zh-CN.md#reading-status-and-doctor)。无法确定登录状态时，`doctor` 现在会报告 `sign_in_unknown` 并以状态码 1 退出。
- [对外提供的输入 Schema](docs/tools.zh-CN.md#annotations-and-input-schemas) 现与运行时对选择器、操作、键、视图和分页的检查一致。与引擎不兼容的参数组合（例如启动无头任务时附带图片）现在会在注册项目或创建检出目录前失败。别名与对应参数取值一致时仍可同时使用。
- 强化了全部 23 个输出 Schema，要求成功结果包含对应类型所需的数据，包括遗忘任务后的最简回执。版本 1 的文本和结构化结果、错误字段和工具注解仍保持兼容。
- 修复了[文件夹发现](docs/tools.zh-CN.md#discovering-a-folder)行为。`agy_agents`、`agy_skills` 和 `agy_sessions` 的 `list` 操作不会更改项目注册信息和别名。选择或创建项目、启动任务或按路径导入会话时仍会注册文件夹。
- 在工具目录和 MCP 初始化说明中明确了[工具选择](docs/usage.zh-CN.md#choosing-a-tool)规则。针对 `agy` 1.5.16 的转发行为变更，[子智能体警告](docs/usage.zh-CN.md#background-work-and-native-subagents)现在会提示调用方检查父会话的待处理请求。
- 全局事件轮询不再逐个重读任务。文件夹和 Git 检查现在使用已建立索引的占用记录和当前实际占用情况，也涵盖轮次结束后仍在继续的后台工作。
- 完成一次全量 SHA-256 校验后，[重复读取产物时会按块校验](docs/architecture.zh-CN.md#artifact-verification)。[UTF-8 和 base64 的字符偏移量](docs/tools.zh-CN.md#artifact-pages)保持不变。[离线存储基准测试](docs/development.zh-CN.md#storage-benchmark)以 v0.1.2 为基准，对比查询次数、从流中读取的字节数和日志恢复情况。

<a name="packaging-and-validation"></a>

### 打包与验证

- 新增与默认英文页面并列的简体中文文档，并为 GitHub Wiki 单独提供双语 ZIP 导出包。
- wheel 和源码分发包都只包含明确列出的文件，均不包含测试。[发布检查](docs/development.zh-CN.md#release-check)现在通过 stdio 在全部四个 MCP 协议版本上测试已安装的命令、源码 ZIP 和从临时安装的 v0.1.2 升级的流程。
- 在 `tests/fixtures/audit_baseline/` 中固定了 `v0.1.2`（`83c901e`）的通信格式、调用路由和含 23 个工具的目录基线。
- 新增三组 `repair_contract` 测试套件（清理、请求送达、进程内的生命周期故障注入）、stdio 工具目录检查和工具目录盲测辅助程序（`tests/catalog_trial.py`、`tests/catalog_invocations.py`）。
- 新增对四个 MCP 协议版本的工具目录采集。在使用 MCP `2025-11-25` 的[本地对比](docs/development.zh-CN.md#comparing-tool-choices)中，两份目录在全部 34 个用例中的首次选择均符合预期，对只读请求均未选择会改变状态的工具。每份目录的 34 次模拟调用都返回了 `ok: true`。
- 使用模拟的 `agy` 通过了全部六项[分支检查](docs/development.zh-CN.md#validation-status)。[推送标签后的发布就绪检查](docs/development.zh-CN.md#release-checklist)、已登录 CLI 的实测和与该版本相符的 Glama 检查都尚未完成。

<a name="012--audit-fixes"></a>

## 0.1.2 — 审计问题修复

<a name="fixed"></a>

### 修复

- **任务处于 `uncertain` 状态且代理进程仍持有其 `agy` 进程时，也能关闭任务**。以往，当 `agy` 的回复丢失（例如 `agy_settings` 超时并返回 `native_timeout`）时，任务会变为 `uncertain`，而代理进程仍持有正在运行的 `agy` 进程。此后，所有 `agy_close` 操作和会话控制都会被拒绝，返回 `state_conflict`（"The previous Antigravity PID … is live"）。文件夹和活跃会话名额会一直被占用，直到代理进程停止。现在，`agy_close`（`close`、`archive` 或 `forget`）会停止当前代理进程启动的 `agy` 进程树（macOS 和 Linux 上为进程组，Windows 上为作业对象 Job Object，适用于 ACP 和无头模式），将待处理的问题和权限请求标记为 `cancelled`，不答复也不批准，并解除文件夹占用、释放活跃会话名额。只要该进程仍在运行，`agy_resume`、`agy_send`、`agy_settings` 和 `agy_interrupt` 就会返回 `state_conflict`，提示调用方先用 `agy_close` 关闭当前代理进程持有的会话，再调用 `agy_resume`。丢失回复的操作仍为 `uncertain`（重试时返回 `operation_uncertain`），绝不会自动重复执行。服务器也仍然不会停止先前代理进程遗留的 `agy` 进程。
- **历史记录回放后，未知的轮次结果仍为 `unknown`**。以往，调用 `agy_resume` 并设置 `replay_history: true` 时，只要 Antigravity 的历史记录中有助手文本，就会将中断的轮次标为 `completed`。但历史记录不含停止原因，这段文本可能只是轮次中的部分输出。现在，无论 ACP 还是无头任务，找回的助手文本仍会恢复到 `final_message` 和 `summary`，但轮次结果保持 `unknown`（`turn_status: "unknown"`、`stop_reason: null`、`evidence_complete: false`）。`reconciliation` 会列出结果未知的情况，并建议发送后续消息前先检查 `agy_get` 和 `agy_history`。已经结束且记录了停止原因的轮次会保留原结果。
- **无头模式的中断和关闭不再排在慢速读取或 Git 操作之后**。以往，无头模式的停止调用与原生 `agy` 读取、产物分页读取和 Git 操作共用代理进程的工作线程池。线程池里只有四个线程，四个慢速调用就可能导致请求 `agy_interrupt` 或 `agy_close` 后 `agy -p` 进程仍在运行。现在，两个独立的进程控制线程专门处理无头模式的 `agy_interrupt`、`agy_close` 中的所有无头停止操作（正常中断、15 秒宽限期后的强制终止，以及终止已失联但进程仍归当前代理进程所有的任务），以及因对话 ID 冲突而停止无头运行的操作（在提交事件格式错误的警告后分派）。常规线程池仍保留四个线程。代理进程关闭时会等待两边已提交的工作完成，不阻塞事件循环。ACP 任务不受影响（`session/cancel` 仍由代理进程的事件循环直接发出）。

<a name="changed"></a>

### 变更

- **人工审核表单适配客户端的 MCP 协议版本**。MCP `2025-11-25` 客户端仍会收到 `mode: "form"` 的 Schema，其中有带标题的 `oneOf` 选项、多选数组和字段默认值。对于 MCP `2025-06-18` 客户端，`agy_review_request` 现在会按该版本支持的格式转换表单。带标题的单选项（包括 **Allow once** 和 **Deny**）会转换为 `enum` 和 `enumNames`，选项值保持不变。非布尔默认值和表单级的 `title`、`description` 会被移除。如果在 `2025-06-18` 中表示某个问题会改变有效答案的范围（例如多选题），则不显示表单。`agy_review_request` 会返回 `human_review_required` 并附上 `server.py review REQUEST_ID`，让请求保持待处理状态，不作答复或拒绝。
- **在工具描述和文档中说明 Git 忽略规则和行尾策略**。`agy_diff` 和 `agy_worktrees` 的工具描述以及指南现在明确指出，服务器运行 Git 时会忽略个人和系统 Git 配置以及任何 `core.excludesFile` 或 `core.attributesFile` 设置，遵循仓库的 `.gitignore` 文件和 `.git/info/exclude`，并逐字节保留这些仓库规则未忽略的未跟踪文件。文档还说明了如何将仅适用于本机的忽略规则写入 `info/exclude`（`git rev-parse --git-path info/exclude`），以及如何为已有的 CRLF 检出目录配置行尾规范化（在仓库内运行 `git config core.autocrlf true` 或提交 `.gitattributes`）。
- **更正配置文档中关于 `~` 的规则**。`docs/configuration.md` 和 `config.example.toml` 的注释现已写明实际路径规则。`state_dir` 和 `worktree_root` 必须是绝对路径，`agy_binary` 和 `git_binary` 必须是绝对路径或能在 `PATH` 中找到的纯命令名。以 `~` 开头的值会在启动时触发 `invalid_arguments`，环境变量也不会展开。命令行的 `--config` 和工具的文件夹参数则会展开开头的 `~`。
- **为启动轮次或转发请求答复的工具添加破坏性操作提示**。`agy_start`、`agy_send`、`agy_respond` 和 `agy_review_request` 现在与 `agy_close`、`agy_worktrees` 一样，都会声明 `destructiveHint: true`。MCP 的 `destructiveHint: false` 意味着只能新增内容，而开始或继续编程任务可能会修改或删除文件、运行命令，`agy_respond` 或 `agy_review_request` 则能转发对这类操作的批准。`agy_settings` 和 `agy_resume` 仍标为非破坏性。这些提示供客户端参考，具体允许执行哪些操作仍由 Antigravity 的权限规则和服务器的人工审核规则决定。
- **公开输入 Schema 中的字段关系和 `mode` / `effort` 枚举，兼容会将 Schema 扁平化的客户端**。`agy_start`、`agy_send` 和 `agy_settings` 现在将 `mode`（`default`、`accept-edits`、`plan`、`auto`）和 `effort`（`low`、`medium`、`high`、`xhigh`、`max`）的固定选项声明为枚举，`model` 仍可输入自由文本。除 `agy_start` 和 `worktree` 外，`agy_skills` 和 `agy_sessions` 的输入 Schema 也声明了工作区选择器的 `oneOf` 规则。此外，输入 Schema 还声明了操作键要求和条件约束。`agy_start` 仅在 `engine: "headless"` 时允许 `output_schema` 和 `timeout_seconds`，`agy_send` 在 `steer: true` 时要求提供 `expected_turn_id`，`agy_settings` 要求至少一项设置，`agy_sessions` 区分 `list` 和 `import` 各自使用的字段。部分 MCP 客户端（如 Claude Code）会把顶层的 `anyOf`/`oneOf`/`allOf` 简化成一条必填字段说明，并丢弃嵌套条件。因此，每个工具顶层最多只有一个简单的选择条件。`agy_get`、`agy_projects`、`agy_worktrees`、`agy_events`、`agy_agents` 和 `agy_diff` 将各项操作和视图的规则保留在描述中，不为其设置 Schema 备选分支。运行时参数校验、接受的别名（`operation_id`、`pending_request_id`、`cursor`）、错误码和错误消息均未改变。
- **明确工具描述、字段说明和 MCP 初始化说明**。全部 23 个工具的描述、关键字段说明和 `initialize` 的 `instructions` 文本现在都直接写明操作规则，包括 `request_id` 的两种用途，中断和关闭的影响，`agy_resume` 和 `replay_history` 的语义，`agy_review_request` 的 300 秒等待时间和 `answered: false` 结果，`agy_get` 的视图和按字符分页的 UTF-8/base64 产物，`agy_events` 的游标复用，`agy_diff` 在有无 Git 时的行为，以及 `agy_worktrees` 各操作所需的输入和拒绝清理的条件。`docs/tools.md` 已同步更新，其中也说明了 `agy_skills` 要求提供 `workdir` 或 `project_id`。

<a name="upgrading"></a>

### 升级

替换文件前，请停止代理进程（运行 `python3 server.py stop`，在 Windows 上则运行 `py -3 server.py stop`），更新检出目录，然后重启 MCP 客户端，以加载更新后的工具目录和初始化说明（见[升级指南](docs/installation.zh-CN.md#updating)）。代理进程停止时仍在运行的轮次会标为 `interrupted`，可以用 `agy_send` 继续。SQLite 状态数据库的布局未变（结构版本 3），无需迁移。

<a name="validation"></a>

### 验证

以下检查使用 0.1.2 最终代码，在 Linux（Ubuntu 26.04）上完成。

- 离线测试套件（`scripts/run_tests.py`）在 Python 3.14.4 和 3.11.18 上各运行 263 项测试，0 项失败，跳过 10 项 Windows 专用测试。针对行为和工具目录修复新增的回归测试，在各自的修复前失败，在 0.1.2 上通过。用于固定 Git 忽略规则、行尾和配置路径约定的测试在修复前后均通过，符合预期。
- 官方 MCP Python SDK 1.26.0 检查（`scripts/sdk_check.py`）共 13 项，13 项通过。发布检查（`scripts/release_check.py --require-build --require-install`）中，wheel、sdist 和安装后的 `antigravity-local-mcp` 命令 `0.1.2` 均通过。使用模拟的 `agy` 运行 `scripts/live_smoke.py --dry-run`，共 18 项，18 项通过。
- 静态检查 Windows 和 macOS 代码路径（`mypy --platform win32` / `darwin`），未发现 macOS 特有的错误，Windows 上仍有相同的两处已知类型检查误报。
- 使用真实的 Antigravity CLI 1.5.16 实测（`scripts/live_smoke.py --only status usage start close-resume headless`，模型 `gemini-3.8-flash`，思考深度 `low`），共 6 项，6 项通过（`status`、`usage`、`start`、`close-resume`、`headless-schema`、`headless-denied`），约使用每周 Gemini 配额的 0.04 %。
- Windows 和 macOS 以推送 0.1.2 后的六个 CI 作业为准。在 Windows 和 macOS 上使用真实 CLI 的情况尚未验证。

<a name="011--windows-fixes"></a>

## 0.1.1 — Windows 问题修复

<a name="fixed-1"></a>

### 修复

- **修复 Windows 上使用 Python 3.11 和 3.12 时的工作树问题**。工作树辅助程序此前会先检查新建私有临时文件夹的权限，再限制权限。在 Python 3.13 之前，Windows 会忽略创建文件夹时指定的权限模式，新文件夹因此继承父目录的权限，导致所有工作树操作（`agy_worktrees`、`agy_start` 的 `worktree` 参数、使用 Git 的 `agy_diff`）均报错 "Windows could not verify object ownership or permissions"。现在，辅助程序会先确认文件夹归你所有，再将访问权限限定为你的账号和 SYSTEM，最后才验证权限。对于非该程序创建的文件夹，如果权限过宽，仍会拒绝使用。
- **POSIX 系统的路径规则不再依赖当前机器上 Python 的 `os.path` 行为**。面向操作人员的指令（`server.py review …`）、在 `PATH` 中查找 `agy` 的逻辑和代理进程的设置指纹均明确使用 POSIX 规则。Linux 和 macOS 上的行为不变。这项改动影响的是 CI 在 Windows 上运行的平台模拟测试。
- **调整 Windows 上的测试套件**。模拟的 `agy` 使用 `none` 表示未声明任何提示词能力（"no prompt capabilities"）（在 Windows 上，空的环境变量值无法传给子进程）。管道继承测试会在移除临时文件夹前停止辅助进程。
- 回归测试通过注入 Windows 路径规则并模拟 Win32 权限层，在 Linux 上逐一复现了这些问题。

<a name="validation-1"></a>

### 验证

- 在 GitHub 上运行的 0.1.0 CI 中，Ubuntu 和 **macOS** 使用 Python 3.11 和 3.14 均通过了全部 235 项测试、官方 MCP SDK 检查和发布检查。这是首次在原生 macOS 环境中运行。Windows 因上述问题未通过。
- 在 Linux（Ubuntu 26.04）上检查 0.1.1 时，Python 3.14.4 和 3.11.18 各运行 239 项测试，0 项失败，跳过 10 项 Windows 专用测试。官方 MCP SDK 检查共 13 项，13 项通过。发布检查通过。新增的回归测试在 0.1.0 代码上失败，在 0.1.1 上通过。使用 Antigravity CLI 1.5.13 进行的简短实测通过（`doctor`、启动和获取结果）。
- Windows 以推送 0.1.1 后的六个 CI 作业为准。

<a name="010--first-release"></a>

## 0.1.0 — 首次发布

Antigravity MCP 让 Claude Code 等 MCP 客户端通过 Google 文档公开的 Agent Client Protocol 服务器（`agy acp`）和无头模式，将编程工作委托给同一台计算机上的 Antigravity CLI（`agy`）智能体。

<a name="features"></a>

### 功能

- **持久任务**。每个任务使用一个 `agy acp` 会话，支持启动任务、发送后续消息、向当前轮次追加指令、中断、关闭后自动重开、重启后恢复且不重发提示词，以及导入已有的 Antigravity 对话。
- **体验与直接使用 `agy` 一致**。你的模型、思考深度、模式（`default`、`accept-edits`、`plan`，以及在 Antigravity 提供时可用的 Auto）、自定义智能体、`--add-dir`、`--sandbox`、斜杠命令、规则、技能和权限规则均照常生效。
- **提问与审批**。主智能体可以回答 Antigravity 智能体的问题（按 Antigravity 的表单校验），也随时可以拒绝权限请求。除非设置了 `approval_relay = true`，否则必须由人通过 MCP 客户端的表单（`agy_review_request`）或在交互式终端中运行 `server.py review` 批准。每次答复都留下回执。
- **进度与执行证据**。支持带游标和长轮询的持久化事件日志、轮次结束后的后台活动、每条提示词的结果和原始产物。轮次结果会区分智能体说了什么，以及 Antigravity 报告的实际操作（编辑、带退出码的命令和被拒绝的操作）。
- **无头引擎**。`engine: "headless"` 使用 `agy -p` 运行每个轮次，支持 `output_schema`（`--json-schema`）和 `timeout_seconds`。
- **工作树**。`agy_worktrees` 和 `agy_start` 的 `worktree` 参数为各个并行任务分配独立的 Git 工作树，返回的补丁能逐字节还原改动。受限的 Git 运行环境会忽略个人配置并拒绝不安全的仓库。
- **账号与配额管理**。`agy_usage` 可查看剩余配额，查询本身不消耗配额。服务器不会自动重试，并提供 `quota_exhausted` 和 `rate_limited` 错误。默认最多允许四个活跃会话，支持关闭空闲会话和最近最少使用的会话。
- **文件夹占用**机制确保只要轮次、请求、后台工作或原生子智能体仍可能修改文件，独立任务就不能进入彼此的文件夹。
- **诊断**。提供 `server.py doctor`（含不消耗配额的登录检查）、`status`、`call`，以及带稳定错误码的结构化错误。
- 提供 23 个工具，通过 stdio 支持 MCP 2024-11-05、2025-03-26、2025-06-18 和 2025-11-25。仅依赖 Python 3.11+ 标准库，支持 Linux、macOS 和 Windows。

<a name="compatibility"></a>

### 兼容性

- Antigravity CLI 1.5.0 或更高版本（ACP），使用 1.5.13 测试过。
- Python 3.11 至 3.14。

<a name="not-supported"></a>

### 不支持的功能

详见[功能限制](docs/limitations.zh-CN.md)。不支持跳过权限请求、未启用 `approval_relay` 时由主智能体批准请求、通过服务器登录、Remote Agents 和 Remote Control、URL 登录表单、通过 ACP 派生或删除对话，以及将原生子智能体作为独立任务（`agy` 1.5.13 不会通过 ACP 转发子智能体发出的交互式请求，如提问或权限请求）。

<a name="validation-2"></a>

### 验证

以下检查均在 Linux（Ubuntu 26.04）上使用 Python 3.14.4 和 3.11.18 完成。

- 离线测试套件在每个 Python 版本上各运行 235 项测试，0 项失败，跳过 10 项 Windows 专用测试。
- 官方 MCP Python SDK 1.26.0 客户端（`scripts/sdk_check.py`）共检查 13 项，13 项通过。
- 发布检查中，wheel、sdist 和安装后的 `antigravity-local-mcp` 命令均通过。
- 静态检查 Windows 和 macOS 代码路径（`mypy --platform win32` / `darwin`，只统计这些平台特有的错误），macOS 上没有错误，Windows 上有两处类型检查误报。
- **使用真实的 Antigravity CLI 1.5.13 和已登录的免费账号实测**。`scripts/live_smoke.py` 通过全部 18 项检查（启动、后续消息、拒绝授权、转发批准决定、终端审核、提问、追加指令、中断、关闭后重开、代理进程重启后的恢复、会话导入、无头模式下使用 Schema 和操作被拒绝的情况、工作树交接与清理），消耗了每周 Gemini 配额的 3.1 %。使用官方 SDK 进行的独立检查共 9 项，9 项通过，其中一项用 `git apply` 应用交接补丁，逐字节还原了原始内容。

当时尚未验证的项目包括原生 Windows 和 macOS 环境（每次推送时 CI 都会在这两个平台上运行离线测试套件）、Antigravity 的 Auto 模式（测试机无法使用其终端沙箱）、Gemini Enterprise 和 API 密钥登录，以及官方 SDK 和测试框架以外的 MCP 客户端。
