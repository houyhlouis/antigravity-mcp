<a name="architecture"></a>

# 架构

[English](architecture.md) · **简体中文**

[返回 README](../README.zh-CN.md)

<a name="components"></a>

## 组件

```text
MCP client (e.g. Claude Code)
    │  MCP JSON-RPC over stdin/stdout
    ▼
server.py serve            ── mcp.py, tools.py: handshake, tool schemas, validation, human review forms
    │  one JSON request per connection over a private Unix socket / Windows named pipe
    ▼
background broker          ── broker.py, ipc.py: lifecycle, identity, local transport
    │                         service.py, lifecycle.py, events.py, authority.py: tasks, turns, approvals
    │                         store.py: SQLite tasks, turns, requests, operation keys, event journal
    │  ACP (JSON-RPC 2.0) over the child's stdin/stdout, one process per task
    ▼
agy acp                    ── Antigravity CLI: your sign-in, models, permission engine, sandbox, tools
    │
    ▼
your project / Google's model service
```

无头任务（`engine: "headless"`）在每个轮次启动一个打印模式的 `agy` 进程（`--input-format stream-json --output-format stream-json`），无需让 `agy acp` 进程常驻。

| 模块 | 职责 |
|---|---|
| `cli.py` | 提供命令行接口，包括 `serve`、`start`、`stop`、`status`、`doctor`、`review`、`call`、`worktree`、`--version` |
| `mcp.py`、`mcp_frames.py` | 处理 MCP stdio 协商、请求 ID、批量回复和长轮询取消 |
| `tools.py`、`catalog_guidance.py` | 组装工具目录，提供初始化说明和工具描述，检查参数并编码结果 |
| `tool_inputs.py`、`tool_outputs.py` | 提供工具发现与调用分派共用的输入规则，以及版本 1 的成功和错误结果 Schema |
| `review_forms.py`、`invocation.py` | 适配客户端表单、校验答复，并为当前安装方式对应的操作命令加好引号 |
| `broker.py`、`ipc.py`、`dispatch.py` | 管理后台代理进程（broker）的生命周期和身份，负责本地私有通信，处理无法确定请求是否送达的情况 |
| `service.py` | 管理任务准入、文件夹占用、活跃会话上限、空闲关闭、任务控制、恢复和事件轮询 |
| `lifecycle.py` | 管理任务和轮次的状态及其转换、停止原因映射和占用情况 |
| `engine_acp.py`、`acp.py` | 每个任务使用一个 ACP 会话，处理 `initialize`、`session/new`/`resume`/`load`/`close`、提示词、追加指令、取消和设置，保证 JSON-RPC 消息有序且帧大小受限 |
| `acp_settings.py` | 校验设置、按字段保存回执，并在分派前检查权限模式 |
| `headless.py`、`engine_headless.py` | 处理无头模式参数、流式解析、对话身份、结果映射和中断 |
| `history.py` | 根据预先准备的输入、对话、原生 ID 和轮次顺序匹配回放的文本 |
| `events.py` | 将 ACP 更新和无头模式下的执行步骤转换为日志事件，合并文本并提取编辑、命令、计划、子智能体和后台活动信息 |
| `event_views.py` | 对事件日志、任务快照和待处理请求摘要分别分页 |
| `authority.py`、`schema.py` | 判断谁有权答复请求，校验权限选项和问题答案，处理审核表单 |
| `agy_cli.py`、`native_queries.py` | 检查可执行文件和引擎版本，缓存只读查询结果（`agy models`、`agy agents`、`/usage`、`/credits`、`/model`、`/effort`、`/skills`） |
| `workspace_ops.py`、`worktrees.py`、`observed_diff.py` | 保护仓库操作，生成交接补丁，区分 Git 比较结果和已记录的编辑 |
| `checkout_cleanup.py` | 将检出目录的私有回执与 SQLite 中待移除的工作树逐一匹配 |
| `store.py` | 通过 SQLite 持久化数据（WAL、当前数据库结构版本 6、事务性迁移），按内容寻址存储产物 |
| `artifact_pages.py` | [校验产物分页](#artifact-verification)，将字符偏移量映射到文件块 |
| `deferred_files.py`、`retention.py` | 重试私有文件操作，遗忘任务时将已保存的结果精简到最低限度 |
| `config.py`、`contract.py` | 处理设置文件、代理进程指纹和支持的 MCP/ACP/agy 版本 |
| `security.py`、`platforms.py`、`windows.py` | 处理路径、私有文件、脱敏，以及各操作系统的锁、进程、对端检查和命名管道 |
| `diagnostics.py` | 执行 `doctor` 的各项检查 |

<a name="tool-discovery-and-validation"></a>

## 工具发现与校验

适配器声明提供 23 个工具，设置了 `listChanged: false`。[输入 Schema](tools.zh-CN.md#annotations-and-input-schemas) 的属性保持扁平，以兼容会简化备选分支的客户端。适配器和代理进程使用与 `tools/list` 相同的选择器和操作规则。运行时还会检查别名取值是否一致、UTF-8 字节数是否超限、原生 CLI 提供的选项以及会话身份。

从 MCP `2025-06-18` 起，每个输出 Schema 都要求结果包含相应成功类型所需的字段或结构化错误。Schema 允许附加字段，包括诊断信息。所有协议版本都沿用相同的 JSON 文本封装格式。

对于 `agy_agents`、`agy_skills` 和 `agy_sessions` 的 `list` 操作，`workspace_ops.py` 会校验文件夹或解析已有的项目 ID，不会注册路径或合并别名。此时仍可能执行原生查询并更新缓存。[明确选择项目、创建项目、启动任务和导入会话](tools.zh-CN.md#discovering-a-folder)时可以注册文件夹。

<a name="lifecycle"></a>

## 生命周期

- MCP 客户端通过 `serve` 启动 stdio 适配器。完成握手和调用 `tools/list` 都无需启动其他组件。
- 只有协商使用 MCP `2025-03-26` 后，适配器才会接受传入的 JSON-RPC 批量请求。它会逐项检查，将各条回复连同对应的请求 ID 一并返回。若整批只有通知，则不发送回复。空数组和其他协议版本上的批量请求都会得到 `-32600`。适配器自身的请求始终逐条发送。四个版本的工具结果都使用 JSON 文本，从 `2025-06-18` 起还会附带 `structuredContent`。
- 首次调用工具时，适配器会启动代理进程或连接到已运行的代理进程。启动锁可防止两个代理进程使用同一端点。代理进程独立运行，客户端退出后仍可继续运行。
- `agy_start` 在任务文件夹中为任务启动一个 `agy acp` 进程，仅使用文档列出的参数（`--add-dir`、`--agent`、`--sandbox`、`--disable-telemetry`）。进程在轮次之间保持运行，因为一个轮次结束后，Antigravity 智能体可能还会通过计时器、子智能体等继续工作。
- 在 macOS 和 Linux 上，每个 `agy` 进程都在独立的 POSIX 进程组中运行。在 Windows 上，代理进程优先使用经过验证的命名作业对象（Job Object），其次是未命名作业对象，或对仍存活且归其所有的根进程使用 `taskkill`。只要能获取进程创建时的身份信息，代理进程就会记录下来，以防 PID 被复用。
- 显式调用 `agy_close`、空闲达到 `idle_close_minutes` 后回收会话、按最近最少使用（LRU）原则回收会话，以及运行 `server.py stop` 时，都会尝试在本地清理。只有对端声明支持 `session/close` 时，ACP 才会尝试调用它。即使未收到原生 CLI 的确认，本地清理也可能成功。两个引擎都会检查自己启动的进程是否仍有存活，即使无头模式的输出流正常结束（EOF）也会检查。
- 如果无法确认清理完成，任务可能处于 `uncertain` 状态，并继续占用活跃会话名额。此时布尔字段 `process.cleanup_pending` 为 `true`。[文件夹占用记录](tools.zh-CN.md#folder-reservations)可能同时包含 `cleanup` 和 `recovery`。在 Windows 上，如果根进程退出且无法核实作业对象的身份，即使检查并重试后，也可能仍无法确认清理完成。
- `server.py stop` 会等待代理进程退出。主动取消正在运行的轮次后，任务通常变为 `interrupted`，并记录 `turn_status: "cancelled"`。如果在轮次结果确定前失去联系，可能会留下 `turn_status: "unknown"`。
- 代理进程会拒绝版本或设置指纹不一致的工具调用（`broker_identity_mismatch`）。运行中的适配器会一直使用原来的指纹和端点，直到重启。更改 `state_dir` 会选用另一个端点，旧数据库仍保留在原处。
- `agy_status` 和 `doctor` 都会分开报告 `bridge_version` 与 `agy_version`。代理进程发现可执行文件被替换时，会刷新安装信息。探测完成后，旧字段 `version` 保存原生 CLI 版本。如果 `doctor` 在获得探测结果前失败，该字段保存桥接服务版本。
- `installation_ready` 反映 CLI 兼容性和 ACP 可用性。要了解身份验证情况，请检查 `signed_in` 和 `sign_in_reason`。如果无法确定登录状态，[`doctor`](troubleshooting.zh-CN.md#run-the-doctor-first) 会报告 `sign_in_unknown`。确认未登录时会报告 `not_signed_in`。两种情况的退出码都是 1。

<a name="a-turn-step-by-step"></a>

## 一个轮次的执行过程

```mermaid
sequenceDiagram
    participant Main as Main agent
    participant Broker as Broker
    participant Agy as agy acp
    Main->>Broker: agy_start(prompt)
    Broker->>Agy: initialize, session/new, session/prompt
    Broker-->>Main: task_id, turn_id
    Agy->>Broker: session/update (messages, tool calls)
    Agy->>Broker: session/request_permission
    Note over Broker: store the pending request, status waiting
    Main->>Broker: agy_events(cursor)
    Broker-->>Main: events + pending request summary
    Main->>Broker: agy_review_request → your client shows a form
    Broker-->>Agy: selected option (allow or deny)
    Agy->>Broker: more updates, then the prompt result (stopReason)
    Main->>Broker: agy_get(view: result)
    Broker-->>Main: final message, edits, commands, usage
```

- **问题和权限请求**只有与任务的 ACP 会话 ID 匹配时才会成为待处理请求。仅收到[子智能体警告](usage.zh-CN.md#background-work-and-native-subagents)不会创建请求。主智能体可以回答受支持的 `elicitation/create` 问题。
- **人工审核**通过 stdio 适配器进行。如果客户端无法显示表单，适配器会让请求保持待处理状态，并提供[终端审核命令](security.zh-CN.md#what-needs-a-person)。
- **向当前轮次追加指令**时，服务器会在首个 `session/prompt` 仍在执行时发送第二个请求。Antigravity 立即以 `end_turn` 回复第一个请求，并在第二个请求下完成工作。只要还有提示词尚未收到回复，服务器就会保持同一个轮次。
- **中断**时，服务器发送 `session/cancel`，以 `cancelled` 答复待处理请求，然后等待提示词返回 `cancelled` 结果。
- 对于**后台活动**，服务器会将轮次结束后收到的更新记入事件日志，并标为 `origin: "background"`。任务会显示 `activity: "background"`，直到后台活动停止。

服务器从不调用主智能体的模型。主智能体通过 [`agy_events`](tools.zh-CN.md#events) 轮询，`wait_seconds` 最大为 25。全局轮询对事件日志、任务快照和待处理请求摘要分别分页。代理进程直接根据当前页的任务构建快照，无需逐个任务再次查询。`cursor` 和 `has_more` 仅用于事件日志条目。即使在 `outcome` 视图中，`event_task_ids` 也会列出本页已处理事件所属的任务 ID，去重后仍包含已归档任务。缺少快照时请使用 `agy_get`，查看完整的待处理表单请使用 `agy_requests`。

<a name="ids-and-delivery-guarantees"></a>

## 标识符与送达保证

| 标识符 | 含义 |
|---|---|
| `task_id` | 服务器用于标识一段 Antigravity 对话的句柄 |
| `session_id` | Antigravity 自己的对话 ID（与 `agy --conversation ID` 使用的 ID 相同） |
| `turn_id` | 一个工作轮次（`turn-1`、`turn-2`……） |
| 操作的 `request_id` | 防止重复执行会改变状态的调用 |
| 待处理请求的 `request_id` | 一个尚未答复的问题或权限请求 |
| 事件 `cursor` | 在代理进程事件日志中的位置 |

- 任务状态和引起状态变化的事件在同一个事务中一起提交到 SQLite。
- 适配器在 Unix 套接字和 Windows 命名管道上都会跟踪首次尝试写入的时点。如果操作可能已经改变状态，随后又[丢失了代理进程的回复](tools.zh-CN.md#lost-broker-replies)，就无法确定请求是否送达。使用已记录的操作键重复完全相同的调用，会返回已保存的回执或 `operation_uncertain`，不会再次分派操作。
- 如果丢失了原生 CLI 的确认，任务本身可能变为 `uncertain`。只要当前代理进程仍持有存活的进程，其他会话控制操作就会返回 `state_conflict`。请用 `agy_close` 取消待处理请求且不作答复，同时停止当前代理进程拥有的进程树。确认清理完成后再调用 `agy_resume`。
- ACP 逐个字段应用设置。代理进程为每项[设置变更](tools.zh-CN.md#acp-settings)保存检查点，因此即使中途发生中断，先前收到的确认也能保留。模式未经确认可能导致后续消息无法发送，重启后仍然如此。
- 客户端重新连接后，使用 `agy_events` 从保存的游标位置开始读取已记入日志的事件。
- 代理进程在启动子进程前会先记录启动意图。意外重启后，当时正在启动或运行的任务通常会变为 `needs_resume`。文件夹仍被占用，待处理请求则会过期。
- 仅凭重启无法证明原来的进程树已经退出。代理进程会检查先前的 POSIX 进程组和 Windows 命名作业对象，不向之前的 PID 发送信号。确认进程退出前，`agy_close` 和 `agy_resume` 都会返回 `state_conflict`。
- `agy_resume` 在 ACP 的 `session/resume` 可用时使用它，普通无头任务则在本地恢复并标注 `native_identity_verified: false`。恢复操作绝不重发提示词。无论使用哪个引擎，[历史记录回放](tools.zh-CN.md#native-identity-and-history-replay)都通过 ACP 的 `session/load` 仅恢复能唯一确定归属的文本。未知结果仍为 `unknown`，并标有 `evidence_complete: false`。已有确定结果的轮次会保留原记录。
- ACP 选项为 null 或可选的用量信息格式有误时，有效的停止原因仍会保留。必要结果无效时，任务通常会变为 `failed`，并记录 `turn_status: "unknown"`、结果中的 `status: "unknown"` 和 `evidence_complete: false`。无法识别的 ACP `stop_reason` 可能会保留以便诊断。
- 代理进程单独提交终态，无需等待产物可供读取。它在写入文件前将私有内容加入持久化队列，重启后仍可重试。[轮次结果](tools.zh-CN.md#terminal-evidence-and-pending-pages)仍可读取，此时标有 `evidence_pending: true` 和 `evidence_complete: false`。在产物写入期间，只有读取队列中尚不可用的产物才会返回可重试的 `state_conflict`。重试无法恢复已丢失的执行证据。
- ACP 通信、请求答复和 ACP 中断（`session/cancel`）在代理进程的事件循环中运行。会阻塞的原生 `agy` 读取、产物分页读取、服务器的 Git 操作以及无头轮次的启动共用一个上限为四个线程的工作线程池。无头模式的停止操作（`agy_interrupt`、`agy_close` 中的正常停止和强制停止，以及对话 ID 冲突后的停止）由两个独立的进程控制线程处理，避免受到慢速读取或 Git 操作的拖延。如果已有两个停止调用并发执行，新的无头停止调用仍可能需要排队。实际停止时长取决于操作系统终止进程树所需的时间。
- `agy` 的每行输出上限为 8 MiB。超长行会被丢弃，服务器会发出警告，并将任务的执行证据标记为不完整。
- 每个工具的返回结果都小于 8 MiB。长列表会分页，大块内容会保存为可分页读取的产物。

<a name="indexed-task-lookups"></a>

## 通过索引查找任务

代理进程在写入任务记录的同时更新索引。

- **文件夹和 Git 检查**会结合未归档任务中已建立索引的[占用记录](tools.zh-CN.md#folder-reservations)和当前实际占用情况，后者包括刚启动、尚待首次保存的任务。任务即使已经完成，只要后台工作仍在继续，就可能继续占用文件夹。
- **会话容量检查**会查找 `needs_resume` 和 `uncertain` 任务中仍存活的进程和未完成的清理操作。启动时的恢复流程仍会检查每个已保存的任务。
- **启动前检查模型和思考深度**时，代理进程会使用私有查询键查找符合条件且创建时间最近的 ACP 会话，该会话可能已归档。在使用先前提供的模型选项前，代理进程会核实工作目录、智能体、`agy` 可执行文件的身份、引擎和已存储的会话 ID。两项设置都省略时会跳过此查询。

<a name="artifact-verification"></a>

## 产物校验

每次读取[产物的某一页](tools.zh-CN.md#artifact-pages)时，代理进程都会检查任务的访问权限并打开私有文件。首次读取会以流式方式扫描整个文件，校验 SHA-256 并确定编码和字符数。每个存储实例最多缓存 16 个文件版本的元数据，每条记录最多保存 4,096 个块哈希值。对于 UTF-8 文本，还会保存偏移量。缓存不保存产物内容或打开的文件句柄。

只有摘要、文件身份、大小和变更时间都相同，代理进程才会复用缓存记录。它会校验当前页所需的数据块，并在读取后再次检查已打开文件的元数据。摘要不匹配会使缓存记录失效，并返回 `state_invalid`。如果元数据在读取期间发生变化，代理进程会通过同一个已打开的句柄重新校验整个文件。

缓存记录被淘汰或代理进程重启后，下次读取需要重新全量扫描。文件超过 256 MiB 或无法可靠识别文件身份时，每读取一页都要以流式方式校验整个文件。详见[对私有文件的假设](security.zh-CN.md#stored-data)和[离线测量结果](development.zh-CN.md#storage-benchmark)。

<a name="retention-and-upgrades"></a>

## 数据保留与升级

数据库结构通过事务迁移到版本 6，并保留历史 ID 和项目别名。从版本 3 到 4 的迁移使 `pending_io` 可以保存私有产物内容。使用数据库结构版本 3 的代理进程会拒绝打开更新的数据库，从而避免把队列中的产物当作 stderr。迁移到版本 5 时，会将能确认归属的操作回执关联到任务，并记录待删除的文件和待清理的工作树。

迁移到版本 6 时，会在事务内每次读取最多 64 个任务，填充 `has_claims` 和 `offer_key` 并建立[任务索引](#indexed-task-lookups)。此步骤不改变任务 JSON、修订号、操作回执和待执行的维护操作。打开结构版本为 6 的数据库时，代理进程要求这两列都存在，并会核对索引定义。

以 `action: "forget"` 调用 `agy_close` 时，服务器会在同一个事务中移除本地任务，将已保存的操作结果替换为[最简回执](security.zh-CN.md#stored-data)，并将私有文件加入删除队列。文件在事务提交后删除。托管工作树有单独的清理操作。代理进程在运行 Git 前记录操作意图，并保留原检出目录的回执，直到 SQLite 确认移除。恢复流程可以核实已经完成的工作，无需重复执行有破坏性的 Git 命令。

[升级](installation.zh-CN.md#updating)前，请完成手头的工作或核对其状态，退出所有客户端，用原配置停止代理进程，并在停止期间备份整个私有状态目录。更新代码或设置后，请重启所有客户端和 stdio 适配器，用 `doctor` 检查端点、数据库结构以及桥接服务和 CLI 的版本。要降级，请在代理进程停止期间还原匹配的备份，另行检查 Git 状态。

<a name="why-acp"></a>

## 为什么选择 ACP

`agy acp` 是 Google 文档中供编辑器和“其他客户端”操控 Antigravity CLI 的接口。在文档列出的接口中，只有它同时支持双向权限请求、提问、追加指令、取消、持久会话及其历史记录。项目也考虑过以下方案。

| 备选方案 | 未用作主引擎的原因 |
|---|---|
| 无头模式（`agy -p`） | 文档公开支持，已用于 `engine: "headless"`、只读查询和结构化输出，但无法询问权限（Antigravity 会拒绝此类操作），也无法向当前轮次追加指令 |
| Antigravity Python SDK | 文档公开支持，但会引入依赖项及其自带的运行时二进制文件，租用智能体的方式也与用户登录的 CLI 不同 |
| 操控终端界面 | 抓取屏幕内容会丢失请求与决定的类型信息 |
| 直接调用 Google 的模型服务 | 文档未公开这种接口，而且这会在官方程序之外使用登录身份 |

离线测试套件使用按脚本运行的模拟程序（`tests/fake_agy.py`），回放从真实 `agy` 1.5.13 会话中记录的消息格式。其他版本的特征、可选 ID 和设置可选项的变化都属于模拟测试用例。请使用 `agy_capabilities` 查看你的任务实际可用的选项。
