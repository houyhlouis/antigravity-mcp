<a name="contributing"></a>

# 贡献指南

[English](CONTRIBUTING.md) · **简体中文**

感谢你帮助改进 Antigravity MCP。服务器支持在 Windows、macOS 和 Linux 上使用 Python 3.11+，只依赖标准库。

<a name="before-you-open-a-pull-request"></a>

## 提交拉取请求前

```bash
python3 scripts/run_tests.py
python3 -m compileall -q antigravity_local_mcp tests scripts server.py
```

以上两项检查都必须通过。CI 在三个平台上分别使用 Python 3.11 和 3.14 运行这两项检查，同时执行[官方 MCP SDK 检查](docs/development.zh-CN.md#the-official-mcp-sdk-check)和[归档文件、已安装的 wheel、源码 ZIP 及升级检查](docs/development.zh-CN.md#release-check)。[使用真实 CLI 的检查](docs/development.zh-CN.md#live-checks-with-a-real-agy)会消耗 Antigravity 配额，CI 从不运行这些检查。

增删运行时模块时，请同步更新 `pyproject.toml` 中的 `py-modules` 和 `MANIFEST.in` 中的文件列表。wheel 和源码分发包都不得包含测试。发布前，维护者应按[发布清单](docs/development.zh-CN.md#release-checklist)完成由推送标签单独触发的检查。

<a name="where-to-make-a-change"></a>

## 在哪里修改

| 要修改的内容 | 相关文件 | 需要阅读和补充的测试 |
|---|---|---|
| 工具参数、结果字段或错误码 | `tools.py`、`errors.py` | `test_contract.py`、`test_wire.py` |
| 任务的启动、发送消息、恢复、关闭和状态 | `service.py`、`lifecycle.py` | `test_tasks.py`、`test_lifecycle.py` |
| 审批、提问以及谁有权答复 | `authority.py`、`engine_acp.py` | `test_tasks.py`、`test_review.py` |
| ACP 连接及消息 | `acp.py`、`engine_acp.py`、`events.py`、`tests/fake_agy.py` | `test_tasks.py`、`test_lifecycle.py` |
| 无头模式下的运行逻辑 | `headless.py`、`tests/fake_agy_headless.py` | `test_headless.py` |
| 定位 `agy`、检查版本、查询账号 | `agy_cli.py`、`contract.py` | `test_agy_cli.py` |
| 工作树和差异 | `worktrees.py` | `test_worktrees.py` |
| 后台代理进程（broker）、本地通信、Windows 管道 | `broker.py`、`ipc.py`、`platforms.py`、`windows.py` | `test_broker.py`、`test_pipe_control.py`、`test_windows_pipes.py` |
| MCP 端 | `mcp.py` | `test_wire.py`、`scripts/sdk_check.py` |
| 打包、升级或发布检查 | `pyproject.toml`、`MANIFEST.in`、`scripts/release_*.py`、`scripts/upgrade_check.py`、`.github/workflows/tests.yml` | `test_scripts.py`、`test_operator.py`、`test_release_smoke.py`、`test_release_gate.py` |
| 文档 | `README.md`、`docs/`、`examples/` | 手动检查链接和示例 |

为确保测试可靠，请遵循以下两条规则。

- **模拟的 agy 必须忠实于真实行为**。`tests/fake_agy.py` 和 `tests/fake_agy_headless.py` 复现了从真实 `agy` 会话中记录的消息格式。如果要为模拟程序添加新行为，请先确认真实的 `agy` 也有相同行为，并说明你的验证方法。
- **不要用休眠等待**。请等待明确的事件，切勿依赖固定的等待时间。

<a name="ground-rules"></a>

## 基本原则

- **仅使用 Antigravity 文档公开的接口**，包括 `agy acp`、无头模式以及文档列出的子命令和参数。不得使用内部参数、直接调用 Google 的服务或使用 Antigravity 的登录令牌。
- **严格限定工具的功能范围**。不得提供原始 ACP 调用、Shell、文件访问、修改设置或登录工具。
- **绝不代替他人批准**。任何时候都可以拒绝。批准须由人来决定，除非明确启用了 `approval_relay`。绝不添加 `--dangerously-skip-permissions`。
- **遵守账号限制**。绝不自动重试轮次，也不得绕过配额和速率限制。
- **测试有风险的代码路径**，最好能提供一个在应用本次修改前会失败的测试。
- **同步更新文档**，并在[更新日志](CHANGELOG.zh-CN.md)中记录用户可见的变更。
- **如实说明测试情况**。写明实际运行了哪些测试、在哪个平台运行，以及使用的是真实 `agy` 还是模拟程序。
