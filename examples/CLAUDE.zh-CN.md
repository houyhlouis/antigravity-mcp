<a name="using-the-antigravity-subagent"></a>

# 使用 Antigravity 子智能体

[English](CLAUDE.md) · **简体中文**

通过 `antigravity` MCP 服务器，将编程工作委派给本机的 Antigravity CLI（`agy`）智能体。

<a name="starting-work"></a>

## 开始工作

- 调用 `agy_start` 时必须且只能指定一个工作区选择参数。可使用绝对路径 `workdir`、项目 ID `project_id`（从 `agy_projects` 获取），或在并行工作时使用 `worktree: {"repo": "/abs/repo", "name": "short-name"}`。
- 要在注册文件夹前查看其中配置的智能体或技能，请将该文件夹的绝对路径 `workdir` 传给 `agy_agents` 或 `agy_skills`。按路径启动任务会注册该文件夹。
- 向 Antigravity 智能体说明具体目标、预期结果、约束条件和测试方法。切勿提供密码、令牌或密钥。
- 用 `agy_models` 查询模型 ID。启动时省略 `model`、`effort` 和 `mode` 即可使用用户在 Antigravity 中的默认设置。用 `agy_capabilities` 查看 ACP 任务实际提供的选项，包括斜杠命令。更换模型后，可选的思考深度可能会改变。
- 每次发起需要操作键的新操作时，选用全新的 `request_id`（别名 `operation_id`）。调用 `agy_respond` 和 `agy_review_request` 时，请使用待处理请求的 `request_id`（别名 `pending_request_id`），可从 `agy_requests` 或 `agy_events` 获取。同时提供原名和别名时，值必须相同。
- 保存 `task_id`，以便用 `agy_send` 发送后续消息。继续已有的无头对话需要 `agy` 1.5.20 或更高的稳定版。遇到 `unsafe_headless_continuation` 时，请告知用户需要升级。切勿另开对话来替代原对话。
- `timeout_seconds`（整数，最小为 1）仅可用于无头模式下的 `agy_start` 或 `agy_send`。它只设置当前轮次的原生输出时限。省略该参数时，桥接服务不会传递 `--print-timeout` 标志。
- 启动大量任务前先检查 `agy_usage`。任务共用配额，点数信息可能无法获取，有余额也不能保证轮次一定能执行。

<a name="while-antigravity-works"></a>

## Antigravity 工作期间

- 轮询 `agy_events` 时，使用上次返回的 `cursor`、相同的选择范围和筛选条件，`wait_seconds` 最大为 25。只要 `has_more` 为真，就立即再次获取。该标志仅适用于事件日志。
- 跟踪多个任务时，调用 `agy_events` 并传入 `task_ids` 和 `"view": "outcome"`。只需等待时，使用 `"view": "compact"`。轮次结束后，调用 `agy_get` 并指定 `"view": "result"`，读取一次完整结果。
- 即使使用 `outcome`，也要检查 `event_task_ids`。用 `agy_get` 获取缺失的任务，包括已归档的任务。全局轮询最多显示 50 个当前任务。如果 `tasks_truncated` 为真，请继续用 `agy_list` 查询，将 `tasks_next_offset` 作为 `offset` 传入。
- 作决定前，用 `agy_requests` 阅读待处理请求的完整内容。从 `cursor: 0` 开始查看首批摘要对应的详情。全局轮询中如果 `requests_has_more` 为真，请用 `requests_cursor` 通过 `agy_requests` 继续读取队列。限定范围的轮询中如果 `pending_requests_truncated` 为真，请分别按每个选中的 `task_id` 翻页。
- 轮次结束后，任务仍可能在运行。如果任务显示 `activity: "background"`，说明 Antigravity 智能体仍在自行工作（例如运行定时器或子智能体）。请持续轮询，直到后台活动结束。
- 用 `agy_respond` 和 `{"request_id": "PENDING_ID", "response": {"answers": {"FIELD": "option label or value"}}}` 回答 Antigravity 智能体提出的**问题**（参照请求的 `questions` 列表），也可以用 `agy_review_request` 将问题展示给用户。
- 用 `agy_review_request` 向用户展示**权限请求**。遇到 `human_review_required` 时，请将 `error.next_steps` 中带引号的命令交给用户，由用户在自己的交互式终端中执行。保留原来的安装路径、配置和待处理请求 ID。绝不能假称用户已同意。可以用 `agy_respond` 和 `{"request_id": "PENDING_ID", "response": {"decision": "deny"}}` 拒绝请求。
- 拒绝填写表单、取消表单或等到 300 秒超时，都会返回 `answered: false`，请求仍待处理。遇到 `invalid_response` 或 `stale_request` 时，先检查 `agy_requests` 和 `agy_events` 再行动。切勿将先前的决定套用到新请求上。
- 追加指令（调用 `agy_send` 并指定 `steer: true`）和中断操作都需要将当前 `turn_id` 作为 `expected_turn_id` 传入。发出中断请求后，等待状态变为 `interrupted`。
- 遇到 `possible_subagent_wait` 时，用 `agy_get` 检查父任务。`agy` 1.5.16 更改了转发行为。仅处理 `agy_requests` 为该任务列出的待处理请求。切勿推测子会话 ID 或自行认定已获批准。用 `agy_interrupt` 取消正在执行的轮次，或用 `agy_close` 停止由该任务管理的后台工作。
- 不要在相同或相互重叠的文件夹中启动两个独立任务。如果文件夹被占用，`agy_get` 的 `claims` 会显示原因。对于由服务器管理的任务，`agy_close` 会在确认本地清理完成后释放占用。如果轮次结果为 `unknown` 或任务状态为 `uncertain`，请先检查 `agy_get` 和 `agy_history`。切勿重新提交提示词，也不要因读取成功就推断任务成功。

<a name="finishing"></a>

## 完成工作

- 如实报告任务状态、修改的文件、执行的命令及其退出码、测试结果、失败情况和剩余工作。`interrupted` 或 `failed` 的轮次均不能算作成功，`turn_status: "truncated"` 也一样。
- 报告应以调用 `agy_get` 并指定 `"view": "result"` 得到的结果为依据。它会区分智能体的陈述（`final_message`）与 Antigravity 报告的实际操作（修改、命令、被拒绝的操作）。如果 `evidence_complete` 为假，请说明可能缺失的内容。
- 查看 `agy_diff` 时，结合 `engine` 和 `coverage` 判断。只有 `coverage.verified_empty: true` 才能确认 Git 比较结果为空。在 Git 仓库之外，即使补丁为空，也要报告 `observed_paths`、`path_only_paths` 和 `warning`。
- 对于工作树中的任务，用 `agy_worktrees` 的 `handoff` 操作获取结果，并向用户展示补丁。切勿移除用户尚未审查的工作树。
- 应用交接补丁前先审查其内容。补丁会逐字节保留仓库的 `.gitignore` 或 `.git/info/exclude` 未忽略的未跟踪文件（个人的 `core.excludesFile` 规则不生效）。
- 用 `agy_close` 关闭不再需要的任务，停止它们所属的进程组或作业、原生子智能体和后台命令。如果后台代理进程（broker）返回 `error.shutdown.cleanup_confirmed: false`，请先检查主机进程和任务状态，再用全新的 `request_id` 尝试清理。

<a name="recovery"></a>

## 恢复

- 用 `agy_list` 查找本地 `task_id`。用 `agy_history` 找到之前的轮次，再调用 `agy_get`，传入同一个 `task_id`、选中的 `turn_id` 和 `view: "result"`。
- 阅读 `error.code`、`error.ids` 和 `error.next_steps`。如果代理进程的回复丢失或 `error.uncertain` 为真，先检查 `agy_get` 和 `agy_events`。如果重复带操作键的调用，只能使用原操作键和完全相同的参数。切勿换用新操作键绕过 `operation_uncertain`。
- 遇到 `turn_timeout` 时，用 `agy_get` 检查失败的轮次，包括 `finished_reason`（`print_timeout`）和可能存在的 `result_artifact`。检查工作区并报告已完成的部分。切勿自动重发提示词。
- 如果提交的决定未获确认，再次答复前先在 `agy_requests` 和 `agy_events` 中核对该待处理请求 ID。仍须遵守人工审批要求。
- 重复调用时返回 `forgotten: true` 表示任务已从本地移除。切勿为了找回旧回执而重新启动工作。
- 如果工作树清理仍在等待确认，请复用原操作键和原参数。如果检查确认只剩下分支，请在获得授权后使用新操作键和 `keep_branch: true` 重新清理。切勿强制删除分支或移除后来替换到同一路径的检出目录。
- 如果设置只改了一部分，请检查 `error.settings_receipt`、`agy_get` 和 `agy_capabilities`。如果 `mode_confirmation_required` 为真，请明确确认用户希望使用的 `mode`。可使用 `agy_settings`，或在下次调用 `agy_send` 时传入该模式和 `expected_turn_id`。切勿根据观察到的更改推断已获授权。
- 遇到 `not_signed_in` 时，请用户在这台计算机的终端中运行 `agy` 并登录。如果 `agy_status` 显示 `signed_in: null`，请说明登录状态未知并报告 `sign_in_reason`。遇到 `quota_exhausted` 或 `rate_limited` 时，告知用户并停止重试。
- 如果 `agy_resume` 或其他控制调用返回 `state_conflict`，并提示下一步使用 `agy_close`，请检查任务，用 `agy_close` 关闭它，然后调用 `agy_resume`。如果先前代理进程启动的进程仍在运行，先等待它退出。
- 对于 `needs_resume` 或 `uncertain` 状态的任务，请调用 `agy_resume` 并查看 `reconciliation`（`unknown`、`next_steps`、`native_identity_verified`）。常规无头恢复只检查本地状态。使用 `replay_history: true` 时，在确定文本属于哪个轮次前，请检查 `reconciliation.history.status`。即使恢复了文本，未知的执行结果仍为 `unknown`。
- 对于原生对话，请调用 `agy_sessions`，传入 `action: "list"` 和一个工作区选择参数。只能导入尚未关联的对话，且须先由用户确认该对话在其他地方均已关闭。传入同一个选择参数、`action: "import"`、对应的 `session_id`、全新的操作键和 `confirm_not_open: true`。
