<a name="usage-guide"></a>

# 使用指南

[English](usage.md) · **简体中文**

[返回 README](../README.zh-CN.md) · [工具参考](tools.zh-CN.md)

通常，你只需用自然语言与主智能体交流，由它调用 `agy_` 系列工具。新任务的常用调用顺序为 **`agy_start` → `agy_events` → `agy_get`（指定 `view: "result"`）**。

<a name="the-basic-workflow"></a>

## 基本工作流程

1. **选择文件夹**。可将绝对路径 `workdir` 直接传给 `agy_start`。如果想先注册文件夹，请调用 `agy_projects`，传入 `action: "select"`（或 `"create"`）和绝对路径 `path`。保存返回的 `project_id`。桥接服务会拒绝你的主目录、文件系统根目录和 `~/.gemini` 等私有目录。
2. **启动任务**。调用 `agy_start` 时，传入一个工作区选择参数、`prompt` 和一个全新的[操作键](tools.zh-CN.md#two-kinds-of-request_id)。以下示例使用已注册的文件夹。

   ```json
   {"project_id": "PROJECT_ID", "request_id": "start-tests-1",
    "prompt": "Find out why the unit tests fail, fix the cause and run the tests again."}
   ```

   保存返回的 `task_id`。如果任务仍处于 `starting` 状态，请留意事件中的 `turn_id`。
3. **跟踪进度**。轮询 `agy_events` 时，从 `after: 0` 开始，`wait_seconds` 最大为 25。

   ```json
   {"task_id": "TASK_ID", "after": 0, "wait_seconds": 25, "view": "compact"}
   ```

   下次轮询时将返回的 `cursor` 作为 `after` 传入。只要 `has_more` 为真，就立即读取下一页。每页还会显示任务状态和 `pending_requests`。
4. **处理请求**。调用 `agy_requests` 并传入该 `task_id`，查看问题和权限请求的完整内容。对每个待处理请求，使用对应的 `request_id` 进行[回答或审核](#questions-and-approvals)。
5. **读取结果**。轮次结束后，调用 `agy_get` 并指定 `view: "result"`。即使返回了 `ok: true`，也要检查该轮次的 `status`、`stop_reason`、`denied_actions`、`tool_errors` 和 `evidence_complete`。核对最终消息、报告的修改、命令、退出码和用量。
6. **继续对话**。等当前轮次结束、所有请求都处理完毕后，调用 `agy_send`，传入同一个 `task_id` 和新的 `request_id` 发送后续消息。
7. **关闭任务**。后台代理进程（broker）确认本地清理完成后，`agy_close` 会释放文件夹和活跃会话名额。对活跃会话调用 `close` 或 `archive` 时，即使没有收到原生 CLI 的确认，也可能返回 [`shutdown` 回执](tools.zh-CN.md#session-controls)。遇到 `transport_unavailable` 时，请先[检查清理是否尚未确认](#recovery)，再决定是否重试。

启动时省略 `model`、`effort` 和 `mode` 即可使用 Antigravity 的默认设置。后续消息沿用任务设置。用 `agy_models` 查看账号的默认设置，用 `agy_capabilities` 查看 ACP 任务上次提供的选项。

<a name="choosing-a-tool"></a>

## 选择工具

| 需求 | 操作方法 |
|---|---|
| 检查安装情况或可用会话名额 | `agy_status` 会报告代理进程是否就绪，并提供待处理请求摘要。查询配额请用 `agy_usage` |
| 查看文件夹中配置的智能体或技能 | `agy_agents` 和 `agy_skills` 接受绝对路径 `workdir`，[无需注册文件夹](tools.zh-CN.md#discovering-a-folder) |
| 查找本地任务 | `agy_list` 按从新到旧的顺序返回任务 ID。设置 `include_archived: true` 可包含已归档的任务 |
| 查找在 Antigravity 中发起的对话 | 调用 `agy_sessions` 并指定 `action: "list"`，查看该文件夹的原生会话 ID。只有在对话尚未关联且在其他地方均已关闭时，才能[导入](#recovery) |
| 查看当前进展 | 用 `agy_get` 获取快照，或用 `agy_events` 等待下一次更新 |
| 查找之前的回答 | `agy_history` 会列出某个任务的各轮次预览。将选中的 `turn_id` 传给 `agy_get` 并指定 `view: "result"` |
| 查看哪些请求仍需决定 | `agy_requests` 会显示单个任务或所有任务当前的问题和权限请求。对每个待处理请求 ID 都要遵循[审核规则](#questions-and-approvals) |
| 重新打开已知任务 | `agy_resume` 会核对任务状态，不提交提示词。任务就绪后，用 `agy_send` 提交新工作 |
| 审查工作区改动 | `agy_diff` 可读取补丁或差异统计。对于托管工作树，[交接](#parallel-work-with-worktrees)操作会保存相对基准提交的补丁 |

<a name="task-states"></a>

## 任务状态

| `status` | 含义 |
|---|---|
| `starting` | 正在启动 `agy` 进程并创建会话 |
| `running` | 当前轮次正在执行 |
| `waiting` | 有问题或权限请求等待答复 |
| `interrupting` | 已发出取消请求，正在等待 Antigravity 确认 |
| `completed` | 最近一轮已结束（结束方式见 `turn_status`） |
| `failed` | 最近一轮或启动操作失败。请检查 `error`。如果关键结果无效，通常会看到 `turn_status: "unknown"`，结果中显示 `status: "unknown"` 和 `evidence_complete: false` |
| `interrupted` | 主动取消通常会记录为 `turn_status: "cancelled"`，包括用 `server.py stop` 取消正在执行的轮次 |
| `idle` | 当前没有正在执行的轮次。恢复后，上一轮的状态可能仍为 `unknown`，无头任务也没有打开的会话 |
| `closed` | `agy` 进程已关闭。如果支持继续对话，发送后续消息即可重新打开对话 |
| `needs_resume` | 任务执行期间与 `agy` 失去联系。请使用 `agy_resume` 核对状态（见[恢复](#recovery)） |
| `uncertain` | 原生 CLI 的确认丢失，或本地清理尚未确认。请查看 `agy_get` 和 `agy_history`，不要重发提示词。仅凭读取成功无法判断执行结果。详见[恢复](#recovery) |
| `archived` | 在 `agy_list` 中隐藏。调用 `agy_close` 并指定 `action: "unarchive"` 即可恢复显示 |

轮次执行期间，`activity` 为 `turn`。轮次结束后智能体自行工作时，该字段为 `background`。其他情况下为 `none`。

<a name="questions-and-approvals"></a>

## 问答与审批

<a name="questions"></a>

### 问题

Antigravity 智能体使用 `ask_question` 时，请查找标记为 `kind: "question"` 的请求，可通过 `agy_requests` 查看。请求的 `questions` 列表中可能有如下条目。

```json
{"field": "q1", "question": "Do you prefer tabs or spaces?",
 "options": [{"value": "1", "label": "(Recommended) Tabs"}, {"value": "2", "label": "Spaces"}],
 "multi_select": false, "other_field": "q1_other"}
```

主智能体可以用 `agy_respond` 提交选项的标签或值，也可以在 `other_field` 中输入自由文本。

```json
{"request_id": "PENDING_ID", "response": {"answers": {"q1": "Spaces"}}}
```

使用 `{"action": "decline"}` 作为 `response` 表示明确拒绝回答。字段或值无效时会返回 `invalid_response`，不会发出任何答复。

<a name="permission-prompts"></a>

### 权限请求

对于 `kind: "permission"`，请在 `agy_requests` 中核对涉及的工具、命令或路径、预览内容及可选项。主智能体可以调用 `agy_respond` 并传入 `{"request_id": "PENDING_ID", "response": {"decision": "deny"}}` 来拒绝操作。这次拒绝会记录在该轮次的 `denied_actions` 中。默认情况下，**只有你能批准**。只有你在[配置文件](configuration.zh-CN.md)中设置 `approval_relay = true` 后，主智能体才能代你给予单次授权。

对于权限请求和问题，主智能体都可以调用 `agy_review_request`。处理权限请求时，请审查拟执行的操作，选择 **Allow once**（允许一次）或 **Deny**（拒绝）。提交拒绝决定即已答复请求。关闭或拒绝填写表单，或等待超过 300 秒，都会返回 `answered: false`，请求仍待处理。

如果客户端无法显示表单，你会收到 `human_review_required`，请求仍待处理。这也包括声称支持表单但返回 `-32601` 的客户端。请核对 `error.next_steps` 中带引号的命令，再亲自在交互式终端（Windows 上使用 PowerShell）中执行。保留原有路径、引号、待处理请求 ID 和 `--config`（如有）。这条命令也可以从其他目录运行。以下示例适用于从源码安装且使用配置文件的情形。

```bash
/usr/bin/python3 '/path/to/bridge source/server.py' --config '/path/to/bridge settings/config.toml' review PENDING_ID
```

已安装的包会使用其控制台命令，或使用安装时的解释器并附加 `-m antigravity_local_mcp`。核对显示的任务、文件夹和请求。对于权限请求，输入 `allow` 或 `deny`。对于问题，按要求输入答案。如果没有交互式终端，只能使用 `--deny`，即拒绝权限请求或拒绝回答问题。

遇到 `invalid_response` 或 `stale_request` 时，请先刷新 `agy_requests`，并在 `agy_events` 中检查是否已有决定，再做其他操作。各 MCP 协议版本对表单的支持情况见[人工审核](tools.zh-CN.md#human-review)。

要减少询问次数，可以在 Antigravity 中添加允许规则（`/permissions`），启动任务时指定 `mode: "accept-edits"`（允许修改该文件夹中的文件），或在 Antigravity 提供 Auto 模式时使用该模式（`mode: "auto"`）。

<a name="steering-interrupting-and-settings"></a>

## 追加指令、中断与设置

- 要向正在运行的 ACP 轮次**追加指令**，请调用 `agy_send`，指定 `steer: true` 并将 `expected_turn_id` 设为当前 `turn_id`。Antigravity 会把新输入纳入当前轮次。事件日志中会出现对应第一条提示词的 `prompt_result` 事件（Antigravity 会立即响应，并返回 `ends_turn: false`），轮次结束时还会出现一个 `turn_completed` 事件。
- 要**中断**当前轮次，请调用 `agy_interrupt` 并传入 `expected_turn_id`。等到状态变为 `status: "interrupted"`。该轮次尚未处理的请求会被取消。
- 用 `agy_settings` **更改设置**（`mode`、`model`、`effort`）。活跃的 ACP 会话会立即应用更改。已关闭的任务和无头任务会保存更改，供下次运行时使用。更换模型可能会改变可选的思考深度。
- **检查部分生效的更改**。如果修改 ACP 设置失败，请先查看 [`error.settings_receipt`](tools.zh-CN.md#acp-settings)、`agy_get` 和 `agy_capabilities`，再进行修正。即使提示词没有发出，前面的某些字段也可能已经改变。如果 `mode_confirmation_required` 为真，请明确确认所需的 `mode`。可以使用 `agy_settings`，也可在新的 `agy_send` 调用中同时提供该模式和当前轮次对应的 `expected_turn_id`。
- **斜杠命令**。对于 `/compact` 等智能体命令，只要 `agy_capabilities` 列出了该命令，就可将它作为提示词发送。要执行对应的 CLI 查询，请使用 `agy_models` 和 `agy_usage`。

<a name="background-work-and-native-subagents"></a>

## 后台工作与原生子智能体

轮次结束后，Antigravity 智能体仍可继续工作，例如设置定时器、启动自己的子智能体或在后台运行命令。服务器会将这些更新记录为后台活动（事件中标记 `origin: "background"`，任务中标记 `activity: "background"`），并保持对任务文件夹的占用，直到任务不再有活动。

通过父任务的事件（`invoke_subagent`、`manage_subagents`）跟踪原生子智能体。桥接服务无法可靠地判断各子智能体何时完成工作，因此父任务在关闭前会一直占用其文件夹。

Google [在 `agy` 1.5.16 的发布说明中记录了对子智能体问题和权限请求转发的修复](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.16)。桥接服务接受与任务的 ACP 会话关联的请求，拒绝带有未经验证的子会话 ID 的请求。

默认情况下，连续 5 分钟没有活动后，可能会出现 `possible_subagent_wait` 警告。请查看父任务的 `agy_get` 和 `agy_requests`。需要人工决定时，使用 `agy_review_request`。如果没有看到请求，单凭警告无法确认子智能体正在做什么。用 `agy_interrupt` 取消正在执行的轮次，或用 `agy_close` 停止由代理进程管理的后台工作。

<a name="parallel-work-with-worktrees"></a>

## 使用工作树并行工作

两个任务不能同时在同一文件夹中工作。要在一个 Git 仓库中运行多个任务，请为每个任务分配独立的工作树。

```json
{"request_id": "start-a", "prompt": "Implement approach A and add tests.",
 "worktree": {"repo": "/home/me/project", "name": "approach-a"}}
```

使用默认工作树根目录时，该调用会在 `/home/me/project.worktrees/approach-a` 创建工作树，检出新分支 `agy/approach-a`（基于 `HEAD` 或 `base`），并在该目录中启动任务。交接前，请等待仓库中的任务[释放对文件夹的占用](tools.zh-CN.md#folder-reservations)。

1. 调用 `agy_worktrees` 并传入 `action: "handoff"` 和 `task_id`，会把自基准提交以来的所有改动保存为补丁。补丁包含分支上的提交，也会逐字节保留仓库的 `.gitignore` 文件或 `info/exclude` 未忽略的未跟踪文件。调用返回补丁的 `artifact_id` 和 `sha256`。
2. 调用 `agy_get`，传入同一个 `task_id`、`view: "artifact"` 和刚收到的 `artifact_id`，即可获取原始补丁。每次将返回的 `next_offset` 作为下一次的 `offset` 传入，直到它为 `null`。先按顺序拼接各页的 `content`，再进行 `base64` 解码或 `utf-8` 编码，然后针对所得字节核对 `sha256`。
3. 审查补丁后，请自行应用，例如在主检出目录中运行 `git apply`。服务器从不执行合并、推送或变基。
4. 调用 `agy_worktrees`，传入 `action: "inspect"` 和工作树的 `project_id`，检查工作树。清理前，检出目录必须干净且未锁定，即使是被忽略的文件也不能留在其中。审查并保存工作成果后，用 `action: "cleanup"`、工作树的 `project_id` 和新的 `request_id` 执行清理。默认情况下，服务器还会尝试删除分支。设置 `keep_branch: true` 可保留分支。如果分支上有领先于基准的提交，则必须保留该分支。

如果清理中断，请按[工作树清理恢复步骤](tools.zh-CN.md#worktree-cleanup)操作。若仍在等待数据库确认，请使用原操作键和原参数。若检查确认只剩下分支，请使用新操作键并指定 `keep_branch: true` 保留该分支。切勿强制删除分支或移除后来替换到同一路径的检出目录。

调用 `agy_worktrees` 并指定 `action: "plan"` 可预览工作树，不会实际创建。用 `inspect` 可查看工作树状态。与某些其他智能体不同，Antigravity 通常能自行在工作树内运行 `git`。

服务器调用的 Git 会忽略个人和系统级 Git 配置（包括任何 `core.excludesFile` 设置）。请把仅适用于本机的忽略规则写入仓库的共享排除文件（用 `git rev-parse --git-path info/exclude` 定位，详见[安全与隐私](security.zh-CN.md#the-servers-own-git)），以免本机专用文件出现在差异或交接补丁中。同样，继承来的 `core.autocrlf` 设置也不会生效。如果现有检出目录使用 CRLF 行尾，请在仓库中配置行尾规范化（在仓库内运行 `git config core.autocrlf true`，或提交 `.gitattributes` 文件）。服务器创建的工作树按服务器自己的策略检出。

<a name="headless-tasks-and-structured-output"></a>

## 无头任务与结构化输出

使用 `engine: "headless"` 时，每个轮次都由单独的 `agy -p` 进程执行，不维持长期运行的会话。这与脚本或 CI 作业的运行方式类似。

```json
{"workdir": "/home/me/project", "request_id": "hl-1", "engine": "headless",
 "prompt": "List the public functions in src/api.py.",
 "output_schema": {"type": "object", "properties": {"functions": {"type": "array", "items": {"type": "string"}}},
                   "required": ["functions"]},
 "timeout_seconds": 600}
```

请检查 `structured_output`、`warnings` 和 `denied_actions`。无头模式**无法请求授权**。Antigravity 会拒绝需要批准的操作，可能不返回结构化输出。无头任务接受文本和内联的上下文文件，运行期间无法追加指令。

在 Git 仓库之外，无头任务写入文件时可能只报告路径，不提供修改前后的文本。`agy_diff` 中可能显示 `engine: "headless"`、旧版字段 `source: "acp"`、`coverage.hunks: "paths_only"` 和空补丁。请检查 `observed_paths`、`path_only_paths` 和 `warning`。只有 [`coverage.verified_empty: true`](tools.zh-CN.md#diff-coverage) 才能确认 Git 比较结果为空。

**发送后续消息需要 `agy` 1.5.20 或更高的稳定版。** 请先检查 `agy_status`，再用 `agy_send` 通过 `--conversation` 继续对话。较早的受支持版本仍可新建无头任务和使用 ACP。仅在本地恢复无头任务不会检查对话是否存在。详见[原生会话身份与历史记录回放](tools.zh-CN.md#native-identity-and-history-replay)。

<a name="headless-print-deadlines"></a>

### 无头模式的输出时限

每个无头轮次单独设置 `timeout_seconds`。单位为秒，取值为不小于 1 的整数。超时由 CLI 处理。桥接服务不会额外设置看门狗，也不会保存超时设置。

用 `agy_start` 启动新任务。下面的调用会传入 `--print-timeout 13s`。

```json
{"project_id": "PROJECT_ID", "request_id": "api-list", "engine": "headless",
 "prompt": "List the public functions in src/api.py.", "timeout_seconds": 13}
```

每轮都要等到执行结束并检查结果后再继续。使用 [`agy` 1.5.20 或更高的稳定版](tools.zh-CN.md#native-identity-and-history-replay)时，两次后续调用都使用此前返回的 `task_id`，每次分别使用新的 `request_id`。下面的 `agy_send` 会传入 `--print-timeout 17s`。

```json
{"task_id": "TASK_ID", "request_id": "api-errors",
 "prompt": "Which of those functions can raise ValueError?", "timeout_seconds": 17}
```

下一次 `agy_send` 省略 `--print-timeout`。两次后续调用都向 `--conversation` 传入同一个原生对话 ID。

```json
{"task_id": "TASK_ID", "request_id": "api-example",
 "prompt": "Show one example of handling that error."}
```

如果发生超时，请[检查失败的轮次](troubleshooting.zh-CN.md#headless-print-timeouts)，再决定下一步操作。

<a name="watching-several-tasks"></a>

## 同时跟踪多个任务

调用 `agy_events` 时最多可选择 50 个任务。以下示例从已保存的游标继续读取。

```json
{"task_ids": ["TASK_A", "TASK_B"], "after": 1234, "wait_seconds": 25, "view": "outcome"}
```

`outcome` 会为每个选中的任务返回精简状态，并返回 `events: []`。它仍会逐条处理匹配的事件并推进游标。查看 `event_task_ids` 以确定受影响的任务。请保存返回的 `cursor`，下次调用时沿用相同的选择范围和筛选条件。

全局轮询时，两个任务选择参数都要省略。假设有 51 个任务，最早的任务在等待授权，较新的 50 个任务均已关闭。如果这条权限请求是唯一的新事件，即使 `has_more` 为假，`tasks` 中也可能没有这个正在等待授权的任务。请逐一检查[结果的三个部分](tools.zh-CN.md#events)。

1. **事件日志**。对于 `event_task_ids` 中列出但未出现在 `tasks` 中的每个 ID，都用 `agy_get` 查询，包括已归档的任务。
2. **当前任务**。如果 `tasks_truncated` 为真，请调用 `agy_list`，将 `tasks_next_offset` 作为 `offset` 传入。任务摘要较大时，每页可能不足 50 条。
3. **待处理请求**。在 `pending_requests` 中查找最早的那个任务。向 `agy_requests` 传入它的 `task_id`，读取完整的请求内容。如果 `requests_has_more` 为真，请继续用 `agy_requests` 读取全局队列，将 `requests_cursor` 作为 `cursor` 传入，不指定任务选择参数。

<a name="account-usage"></a>

## 账号用量

查看 `agy_status` 中的 `agy_version` 即可得知 CLI 版本。`installation_ready` 可能为真，而 `signed_in` 为 `null`。这表示登录状态未知。请检查 `sign_in_reason` 和 [doctor 的诊断结果](tools.zh-CN.md#reading-status-and-doctor)。

如果账号支持 `agy -p /usage`，`agy_usage` 会显示各配额组的剩余比例和重置时间。使用 `refresh: true` 可刷新有效期为 60 秒的缓存。即使能看到配额，也可能无法获取点数信息。请在 `credits_error` 中查看原因（当 `credits` 为 `null` 时）。

仅凭无法获取用量报告，不能认定配额已用尽或账号已退出登录。并行任务共用同一账号的限额。服务器不会重试失败的轮次，遇到 `quota_exhausted` 或 `rate_limited` 就会停止。

<a name="recovery"></a>

## 恢复

- **已遗忘的任务**。重复调用与[已遗忘任务](tools.zh-CN.md#forgetting-a-task)关联的任何已记录操作时，即使重复的是最初的启动调用，成功响应中也只会包含任务 ID 和 `forgotten: true` 这两项结果。用新操作键访问这个已不存在的任务会得到 `not_found`。重启后仍可继续清理私有文件。原生对话和工作树分别保留。
- **代理进程的回复丢失**。如果收到 `transport_unavailable` 且 `uncertain: true`，代理进程可能已执行操作。请查看 `error.ids` 和 `error.next_steps`，然后检查任务和事件。重复带操作键的调用时，必须使用原 `request_id` 和完全相同的参数。对于已记录的操作，服务器会返回回执或 `operation_uncertain`，不会重复执行工作。详见[代理进程的回复丢失](tools.zh-CN.md#lost-broker-replies)。
- **答复未获确认**。再次答复前，请在 `agy_requests` 中翻页查找待处理请求 ID，并在 `agy_events` 中查看该请求是否已解决。仍须遵守原来的审批要求。
- **代理进程仍持有的 `uncertain` 会话**。只要会话进程仍在运行且由当前代理进程管理，`agy_resume`、`agy_send`、`agy_settings` 和 `agy_interrupt` 就会返回 `state_conflict`。请用 `agy_get` 和 `agy_events` 检查任务。调用 `agy_close` 取消待处理请求，不作答复，并停止当前代理进程管理的进程树。成功关闭后，使用 `agy_resume` 重新打开对话，不重发提示词。
- **清理尚未确认**。如果代理进程返回 `transport_unavailable` 且 `error.shutdown.cleanup_confirmed: false`，它可能仍保留 `cleanup` 占用记录和一个活跃会话名额。请检查主机进程和任务状态。确认安全后，再调用 `agy_close` 尝试清理，并传入新的 `request_id`。在 Windows 上，如果根进程退出时没有可验证的作业标识，即使检查并重试也可能无法确认清理完成。
- **代理进程重启与历史记录回放**。意外失去联系后，任务可能需要用 `agy_resume` 恢复。代理进程绝不会向前一个代理进程记录的 PID 发送信号。如果无法确认原进程树已退出，`agy_resume` 和 `agy_close` 都会返回 `state_conflict`。
- **恢复的文本**。对于任一引擎，调用 `agy_resume` 并指定 `replay_history: true` 会加载原生历史记录，不发送提示词。请查看 `reconciliation.native_identity_verified` 和 [`reconciliation.history`](tools.zh-CN.md#native-identity-and-history-replay)。如果你发过两次 `continue`，而只能辨认出第一次的回复，就不会把回复归到第二轮。只有唯一匹配时，才会恢复相应轮次的 `final_message` 并更新 `summary`。如果被中断的轮次结果未知，仍会保留 `turn_status: "unknown"`、`stop_reason: null` 和 `evidence_complete: false`。发送新任务内容前，请先查看 `agy_get` 和 `agy_history`。
- **已有的 Antigravity 对话**。调用 `agy_sessions`，传入 `action: "list"`，并在 `workdir` 和 `project_id` 中任选其一。列出对话不会改变项目注册信息。要接管尚未关联的对话，请先确认它在其他地方均已关闭。使用同一个选择参数，另加 `action: "import"`、原生 `session_id`、新的 `request_id` 和 `confirm_not_open: true`。使用 `workdir` 导入时会注册该文件夹。
- **查看发生过的操作**。要从头读取事件日志，请调用 `agy_events`，传入 `task_id` 和 `after: 0`。只要 `has_more` 为真，就用返回的游标继续轮询。
