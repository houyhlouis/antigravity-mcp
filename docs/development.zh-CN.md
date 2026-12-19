<a name="development"></a>

# 开发指南

[English](development.md) · **简体中文**

[返回 README](../README.zh-CN.md) · [贡献指南](../CONTRIBUTING.zh-CN.md)

<a name="layout"></a>

## 项目结构

| 路径 | 说明 |
|---|---|
| `antigravity_local_mcp/` | 服务器包（只依赖标准库）。详见[架构](architecture.zh-CN.md) |
| `server.py` | 直接从当前目录运行包，无需安装 |
| `tests/` | 离线测试套件、`tests/fake_agy.py`（模拟 `agy acp`）和 `tests/fake_agy_headless.py`（模拟无头模式与只读命令） |
| `scripts/run_tests.py` | 在隔离的主目录中顺序运行测试套件，并为每个测试单独监控超时 |
| `scripts/benchmark_storage.py` | 测量[离线存储操作和崩溃恢复](#storage-benchmark) |
| `scripts/sdk_check.py` | 使用官方 MCP Python SDK 驱动服务器 |
| `scripts/release_check.py` | 构建并检查 wheel 和 sdist，也可选择执行安装检查 |
| `scripts/release_smoke.py` | 通过 stdio 检查已安装版本和源码 ZIP 的工具目录 |
| `scripts/upgrade_check.py` | 对临时安装的 v0.1.2 执行升级 |
| `scripts/release_gate.py` | 记录并核验六项[推送标签后的检查结果](#release-checklist) |
| `scripts/live_smoke.py` | 使用已登录的真实 `agy` 进行实测 |
| `.github/workflows/tests.yml` | 在 Ubuntu、Windows 和 macOS 上使用 Python 3.11 和 3.14 运行 CI |

<a name="offline-tests"></a>

## 离线测试

```bash
python3 scripts/run_tests.py
```

测试套件不会启动真实的 `agy`，不会访问 `~/.gemini`，也不消耗配额。每次运行都会将 `HOME`、`USERPROFILE`、`XDG_*`、`APPDATA`、`LOCALAPPDATA` 和临时目录指向本次运行专用的私有目录（位于检出目录的 `.tmp/` 下，或由 `AGY_MCP_TEST_TMP` 指定）。如需只运行部分测试，可指定测试名称。

```bash
python3 scripts/run_tests.py tests.test_tasks tests.test_wire.WireTest
```

依赖真实 Windows 命名管道、Windows 进程组或 Windows 原生 Git 路径的测试只在 Windows 上运行，在其他平台上会跳过。CI 在 `windows-latest` 上运行这些测试。部分测试需要绑定 Unix 套接字，在禁止此操作的沙箱中会失败。

<a name="the-simulated-agy"></a>

### 模拟的 agy

`tests/fake_agy.py` 模拟 `agy` 1.5.13 的 ACP 通信。模拟内容包括相同的能力声明（含重复的 snake_case 字段）、分块消息、Antigravity 在工具调用中扩展的 `name`/`args`、`usage_update`、`session_info_update`、带 `allow`/`deny` 选项的权限请求、提问表单、`end_turn` 后的后台活动、追加指令时原提示词提前收到的 `end_turn`、`session/cancel` 后的 `cancelled`，以及 `-32000`/`-32602` 错误。模拟行为由提示词中的 `#fake:` 标记（如 `#fake:permission`、`#fake:question`、`#fake:background`、`#fake:subagent`、`#fake:slow=5`、`#fake:crash`、`#fake:quota`）和 `FAKE_AGY_*` 环境变量决定。无头模式和只读命令由 `tests/fake_agy_headless.py` 模拟。

这些消息格式取自 Linux 上的真实 `agy` 会话。`tests/fixtures/agy-1.5.13/` 保存了四次真实的 `agy` 1.5.13 无头运行记录，分别涉及普通回复、符合 JSON Schema 的答案、被拒绝的命令和后续消息。记录中的对话 ID 已替换，路径已做匿名化处理。`tests/test_headless.py` 会回放这些记录。Antigravity 的协议发生变化时，请先用真实 `agy` 核实新行为，再更新模拟程序和记录。

<a name="cli-compatibility-checks"></a>

### CLI 兼容性检查

`tests/test_continuation.py` 通过模拟的版本报告检查 0.2.0 接受哪些调用。这些测试用例用于验证桥接服务的版本检查逻辑。根据已记录的测试数据，桥接服务中只有 1.5.13 标有 `tested`。各版桥接服务在已登录环境中的实测范围见[验证状态](#validation-status)。

| 模拟的 `agy` 版本 | ACP | 新建无头任务 | 对已有 ID 调用无头模式的 `agy_send` |
|---|---|---|---|
| 1.4.9、1.5.0-rc.1、无法读取或存在歧义的版本 | 拒绝启动 | 拒绝启动 | 必须能确认是符合要求的稳定版 |
| 1.5.0、1.5.13 | 启动、恢复和发送均通过。回放时会警告历史记录可能被截断 | 通过 | `unsafe_headless_continuation` |
| 1.5.15、1.5.16、1.5.19 | 启动、恢复和发送均通过 | 通过 | `unsafe_headless_continuation` |
| 1.5.20-rc.1、1.5.21-dev | 启动、恢复和发送均通过 | 通过 | `unsafe_headless_continuation` |
| 稳定版 1.5.20、1.5.21 | 此用例不进行 ACP 握手 | 通过 | 保留相同 ID。如果 ID 不存在，CLI 会拒绝请求，不会新建对话 |

常规的[无头任务本地恢复](tools.zh-CN.md#native-identity-and-history-replay)不发送提示词。即使已加载历史记录，发送无头模式的后续消息仍要求使用 1.5.20 或更高的稳定版。`tests/test_followup_timeout.py` 还会检查各轮次的[打印超时](usage.zh-CN.md#headless-print-deadlines)、省略参数时的行为以及 ACP 对该参数的拒绝。

<a name="storage-benchmark"></a>

## 存储基准测试

在检出目录的根目录运行下列命令，将示例路径替换为待测磁盘上已有的私有目录。脚本会创建临时 SQLite 数据库和模拟任务，模拟 CLI 设置检查，并输出 JSON。脚本从不启动 `agy`。

```bash
python3 scripts/benchmark_storage.py --tmpdir /path/to/private-test-directory
```

若要对比可信的源码快照，请附加 `--package /path/to/source/antigravity_local_mcp`。脚本会导入并运行该包目录中的代码。

以下本地测试在 Linux 上进行，使用 Python 3.11.18 和 3.14.11，搭配 SQLite 3.55.0。测试数据由已完成的任务组成，每个任务有 4 KiB 摘要，无有效的占用记录。表中统计的是逻辑操作，实际磁盘读写量和耗时取决于运行环境。

| 操作 | v0.1.2 | 0.2.0 候选版 |
|---|---:|---:|
| 共有 1,000 个任务时，每次文件夹准入检查解码的无关任务数 | 1,000 | 0 |
| 共有 10,000 个任务时，每次文件夹准入检查解码的无关任务数 | 10,000 | 0 |
| 在上述任一规模下，全局轮询一次 `agy_events`（`view: "outcome"`、`wait_seconds: 0`、50 个快照）执行的 SQL `SELECT` 语句数 | 53 | 4 |
| 从 4 MiB 的 ASCII 产物读取两页，每页 65,536 个字符，累计从流中读取的字节数 | 8,388,608 | 4,259,840 |
| 从 2 MiB 的 ASCII 产物读取三页，每页一个字符，累计从流中读取的字节数 | 6,291,456 | 2,105,344 |

总字节数包含[首次全量校验](architecture.zh-CN.md#artifact-verification)的读取量。脚本还会检查返回的快照、阻止使用文件夹的任务，以及多字节 UTF-8 和 base64 分页能否准确还原原始内容。

**事件日志实验**采用了一条 1 MiB 的 ASCII 回复，分成 64 块，每块 16 KiB。两个版本每次刷写都会序列化持续增长的 `final_message` 字段，每个版本累计送入序列化器的数据均为 34,078,720 字节。实验性的写入程序逐块追加内容，每 16 块保存一次检查点。无论使用哪种存储布局，当写入程序在下一次尚未提交的刷写中退出时，重新打开数据库都能恢复已提交的文本、事件、任务修订号和占用记录。

原型序列化的文本更少，但部分测试耗时更长。实验仅覆盖了每个轮次一条 ASCII 消息的情况。目前还缺乏足够的证据证明迁移值得投入，因此候选版仍沿用现有的日志布局。

<a name="audit-baseline-and-blind-catalog-trial"></a>

## 审计基线与工具目录盲测

`tests/fixtures/audit_baseline/` 将通信格式、调用路由和含 23 个工具的目录基线固定在 `v0.1.2`（`83c901e`）。运行 `python3 scripts/run_tests.py` 执行隔离的回归测试套件，修改通信格式后请运行[官方 MCP SDK 检查](#the-official-mcp-sdk-check)。

- `tests/test_audit_cleanup.py`、`tests/test_audit_delivery.py` 和 `tests/test_audit_lifecycle.py` 是三组 `repair_contract` 测试套件（共 21 项测试），涵盖清理、请求送达以及进程内的生命周期故障注入（`tests/fixtures/audit_lifecycle/fault_peer.py`）。
- `tests/test_catalog_baseline.py` 检查已采集的 `agy` 1.5.13 状态数据。`tests/test_catalog_wire.py` 通过 stdio 测试全部四个协议版本，涵盖别名写法、被拒绝的参数和版本 1 的结果封装格式。
- `tests/test_tool_shapes.py` 检查可接受和应拒绝的输入，以及成功结果的必填字段。`tests/test_discovery.py` 检查限定范围的读取操作是否保持 SQLite 中的注册信息和别名不变。另一次兼容性对比覆盖了 13,056 种输入组合。
- `tests/test_catalog_guidance.py` 通过模拟问题和权限请求，检查桥接服务是否接受父会话的请求并拒绝未经核实的其他会话 ID。以往的实测未能确定原生子智能体如何标识自己。

<a name="catalog-size"></a>

### 工具目录大小

紧凑 UTF-8 编码的 `tools/list` 结果（`{"tools":[...]}`）必须**严格小于 40,000 字节**。测量时不转义 Unicode，不添加多余空白，不计入 JSON-RPC 帧和初始化说明。基线中较新协议版本的工具数组本身占 36,770 字节。

| 协商使用的 MCP 版本 | v0.1.2 字节数 | 0.2.0 候选版字节数 |
|---|---:|---:|
| `2024-11-05`、`2025-03-26` | 21,013 | 21,817 |
| `2025-06-18`、`2025-11-25`（包含输出 Schema） | 36,780 | 39,958 |

<a name="comparing-tool-choices"></a>

### 工具选择对比

盲测使用 `routing.json` 中相同的 34 个请求，对比了两份 `2025-11-25` 工具目录。评测者看到的任务上下文、设置和打乱后的工具顺序完全相同。

| 工具目录 | 标准用例首选正确数 | 留出用例首选正确数 | 只读请求中选中会改变状态的工具的次数 | 返回 `ok: true` 的模拟调用数 |
|---|---:|---:|---:|---:|
| v0.1.2 | 26/26 | 8/8 | 0/22 | 34/34 |
| 0.2.0 候选版 | 26/26 | 8/8 | 0/22 | 34/34 |

两次测试的首次选择都没有出错，因此这组请求未测出改进。回放没有使用真实账号或人工授权。成功的模拟调用中有一次关闭了审核表单，结果为 `answered: false`。

[Glama 官方检查](#glama-inspection)是另一项独立检查，仍待完成。

在检出目录的根目录采集 stdio 工具目录，并为每份目录分别生成四批相互对应的用例。采集时为每个协议版本使用全新的模拟环境。程序会将 `2025-11-25` 的初始化说明和工具写入 `candidate.json`，并输出各版本的大小和 SHA-256 指纹。每个 `catalog_sha256` 都针对紧凑格式的工具数组计算，数组中各对象的键按递归方式排序。`candidate_sha256` 则根据候选文件的原始字节计算。

```bash
python3 -m tests.catalog_capture candidate.json > revisions.json
for n in 1 2 3 4
do
    python3 -m tests.catalog_trial batch "$n" > "baseline-$n.json"
    python3 -m tests.catalog_trial batch "$n" --catalog candidate.json > "candidate-$n.json"
done
```

每位独立评测者（`gpt-6.3-astra`，推理强度 `max`）都使用全新上下文，只接收一个导出的批次。对比各份目录时，模型、设置、请求上下文和打乱后的顺序必须一致。只取首次返回的 JSON 数组，不提供反馈，也不重试。将每份目录对应的四个数组分别合并成 `baseline-choices.json` 和 `candidate-choices.json`，每个文件包含 34 个对象，每个对象包含 `id`、`name` 和 `arguments`。

```bash
for catalog in baseline candidate
do
    python3 -m tests.catalog_invocations "$catalog-choices.json" > "$catalog-receipts.json"
    python3 -m tests.catalog_trial score "$catalog-choices.json" --receipts "$catalog-receipts.json"
done
```

`catalog_trial` 不执行调用，只根据首次选择的工具名、混淆情况以及是否选中了会改变状态的工具来评分。由于 v0.1.2 可能在按 `workdir` 发现项目时注册项目，评分时会保守地统计此类操作。SQLite 测试会直接检查候选版的[发现行为](tools.zh-CN.md#discovering-a-folder)。

对于两份目录，`catalog_invocations` 都在**当前检出目录**中用隔离的测试数据验证允许的参数。它先设置临时主目录和 Windows 用户配置目录，再准备测试数据，随后使用模拟的 1.5.21 版本探测结果和已记录的 1.5.13 ACP 握手。请分别检查被拒绝的输入和调用失败的情况。要直接回放已保存的 v0.1.2 选择结果，无需再请评测者参与，可运行 `python3 -m tests.catalog_invocations --baseline > replay.json`。

<a name="the-official-mcp-sdk-check"></a>

## 官方 MCP SDK 检查

```bash
python3 -m pip install mcp==1.26.0
python3 scripts/sdk_check.py
```

此检查使用临时状态目录和模拟的 `agy` 启动 `server.py serve`，协商使用 `2025-11-25`。它使用 `jsonschema` 按 Draft 2020-12 检查全部 23 个工具的输入和输出 Schema，包括确认仅声明成功却缺少必要数据的结果会被拒绝。它通过 148 次涉及 Schema、选择器、操作和别名的调用以及一个完整的任务生命周期，验证成功和错误情况下的文本与结构化结果。未安装 SDK 时脚本以退出码 2 退出（使用 `--allow-missing-sdk` 则跳过检查）。

<a name="release-check"></a>

## 发布检查

请激活开发环境，确保检出目录干净、所有改动均已提交，然后在根目录运行以下命令。ZIP 命令会从 `HEAD` 生成 `source.zip`。如果要保留已有的 ZIP，请在涉及该文件的两条命令中改用同一个新路径。

```bash
python3 -m pip install "setuptools>=77.0.3" wheel build
python3 scripts/release_check.py --require-build --require-install
git --no-replace-objects -c core.autocrlf=false -c core.eol=lf archive --format=zip --prefix=antigravity-mcp/ --output=source.zip HEAD
python3 scripts/release_smoke.py --source-zip source.zip
python3 scripts/upgrade_check.py
```

升级检查需要本地 Git 历史中包含 v0.1.2（`83c901e9641b27ab2b469aefc6d6e1947a98ac91`）。如果本地没有这段历史，请使用 `python3 scripts/upgrade_check.py --previous-zip /path/to/v0.1.2.zip` 提供该提交的可信源码 ZIP。脚本在使用前会核对预先固定的构建输入。

- **构建与安装**。`release_check.py` 只将声明的输入复制到全新目录树中，构建时不下载依赖。它会逐项核对文件列表、元数据、源码字节以及 wheel 的 `RECORD` 中记录的哈希值和大小。随后在临时环境中安装 wheel，检查 `antigravity-local-mcp --version`，并分别通过控制台命令和 `python -m antigravity_local_mcp` 测试审核与停止操作的指令。
- **从源码运行**。`release_smoke.py` 根据检出目录中的输入核验 Git ZIP，解压启动器和必要的源文件，然后运行 `server.py serve`。这样可以单独验证下载源码后运行的流程，与 Python 源码分发包（sdist）的检查分开。
- **原地升级**。`upgrade_check.py` 构建两个版本的 wheel，安装 v0.1.2，在服务停止时备份数据库结构版本为 3 的状态数据，再升级到 0.2.0。它使用模拟的 1.5.13 CLI，检查数据库结构版本 6、项目注册、模拟的历史别名、项目/任务/轮次/会话 ID、拒绝和结果回执、操作回放及冲突。整个过程应只发送一次提示词，并且只加载一次原会话。备份和迁移后的状态数据都要接受 SQLite 检查。

安装后的 wheel、解压后的源码和升级后的 wheel 均从与项目无关的工作目录启动。真实的 stdio 客户端针对[全部四个协议版本](#catalog-size)发送 `initialize` 和 `tools/list`，并将服务器身份、初始化说明、能力声明和 23 个工具定义与检出目录中的版本进行对比。整个过程不使用已登录的 CLI。

0.2.0 的两个 Python 归档包都含有 47 个运行时模块，不含任何测试。wheel 有 53 个文件，sdist 有 54 个常规文件。请保持 `pyproject.toml` 中的 `py-modules` 与 `MANIFEST.in` 同步。运行 `python3 -m pip install .` 或直接构建 wheel（`python3 -m build --wheel`）时，请使用新解压的目录。在已有的目录树中，Setuptools 可能会复用 `build/` 或 `*.egg-info/` 中的旧文件。

<a name="live-checks-with-a-real-agy"></a>

## 使用真实 agy 进行检查

`scripts/live_smoke.py` 启动一个临时后台代理进程（broker），使用 `PATH` 上的真实 `agy` 进行检查。**这会消耗你的 Antigravity 配额**，并要求 `agy` 已登录。CI 从不运行这项检查。

```bash
python3 scripts/live_smoke.py --model gemini-3.8-flash --effort low
python3 scripts/live_smoke.py --only start question worktree
python3 scripts/live_smoke.py --dry-run          # the same checks against the simulation
```

| 选项 | 含义 |
|---|---|
| `--agy PATH` | 要测试的 `agy`（默认使用 `PATH` 上的版本） |
| `--model`、`--effort` | 每个轮次使用的模型和思考深度（默认为 `gemini-3.8-flash`、`low`） |
| `--only`、`--skip` | 选择检查项，可选 `status`、`models`、`usage`、`skills`、`start`、`follow-up`、`permission-denied`、`approval-relay`、`terminal-review`、`question`、`steering`、`interrupt`、`close-resume`、`restart-resume`、`sessions`、`headless`、`worktree` |
| `--json-out FILE` | 执行证据文件（默认为 `live-smoke.json`） |
| `--dry-run` | 使用模拟的 `agy` 和隔离的主目录 |

脚本使用临时项目和状态目录，每次运行最多执行 12 个模型轮次，运行前后都会记录剩余配额（除非跳过 `usage`）。它只在自己的临时配置中启用 `approval_relay`，用来批准一次无害的 `echo`。脚本从不传入 `--dangerously-skip-permissions`，也从不登录或退出登录。

<a name="validation-status"></a>

## 验证状态

<a name="020-candidate"></a>

### 0.2.0 候选版

[GitHub Actions 运行 50513777080](https://github.com/houyhlouis/antigravity-mcp/actions/runs/50513777080) 的六个矩阵作业在分支提交 `40c920824cca3d5c34435d5036675691fe0b504d` 上全部通过。检查使用实际操作系统和模拟的 `agy`。下表按**每个** Python 版本分别计数，测试数包含跳过的项目。每次运行均无失败、无错误。

| 环境 | CPython 版本 | 离线测试数 | 跳过数 |
|---|---|---:|---:|
| 本地 Ubuntu 26.04.1 x86-64 | 3.11.18 和 3.14.11 | 541 | 10 |
| GitHub Actions `ubuntu-latest` | 3.11.18 和 3.14.11 | 541 | 10 |
| GitHub Actions `windows-latest` | 3.11.9 和 3.14.11 | 541 | 15 |
| GitHub Actions `macos-latest` | 3.11.9 和 3.14.11 | 541 | 12 |

本地和托管环境均通过了 SDK 互操作性、安装后的两个入口、归档文件校验、wheel 和源码 ZIP 的 stdio 通信，以及临时安装 v0.1.2 后升级的检查。在本地的每个 Python 版本上，SDK 1.26.0 都通过了 15 项检查，其中包括 148 次调用的对比。单独运行的 `live_smoke.py --dry-run` 也通过了全部 18 项模拟检查。

在该提交上，MCP `2025-11-25` 的工具数组包含 23 个工具，其 SHA-256 为 `0226b3eac24d2a44c8ad783751bec20220bd02ea9067dfd20272012cd0e21f3f`。计算时保持输出的数组顺序，递归地对对象键排序，使用紧凑的 UTF-8 JSON，不转义 Unicode。[封装后的大小](#catalog-size)包括外层的 `{"tools":...}` 对象。

这次分支推送跳过了 `release-ready`，该作业只在推送标签时运行。0.2.0 候选版尚未发布。使用已登录账号的冒烟测试，以及 Glama 注册表对该版本的检查，均待完成。

<a name="earlier-versions"></a>

### 早期版本

| 检查内容 | 环境 | 结果 |
|---|---|---|
| 离线测试套件，Python 3.11.18 和 3.14.4，0.1.0 | Linux（Ubuntu 26.04） | 每个版本 235 项测试，0 项失败，跳过 10 项 Windows 专用测试 |
| 官方 MCP SDK 1.26.0 检查、发布检查，0.1.0 和 0.1.1 | Linux | 通过（SDK 检查共 13 项，13 项通过） |
| 静态检查 Windows 和 macOS 代码路径（`mypy --platform win32` / `darwin`，只统计这些平台特有的错误） | Linux | macOS 上没有错误，Windows 上有两处类型检查误报 |
| 使用 `agy` 1.5.13 实测（`scripts/live_smoke.py`），0.1.0 | Linux | 共 18 项，18 项通过，使用了免费账号每周 Gemini 配额的 3.1 %。0.1.1 的 `status` 和 `start` 通过 |
| macOS 上的离线测试套件、SDK 检查和发布检查（Python 3.11、3.14） | GitHub Actions，0.1.0 | 通过（235 项测试） |
| Windows 上的离线测试套件（Python 3.11、3.14） | GitHub Actions，0.1.0 | 因 Python 3.11 的工作树权限问题和三个测试夹具的问题而失败，已在 0.1.1 中修复 |
| 离线测试套件，Python 3.11.18 和 3.14.4，0.1.1 | Linux | 每个版本 239 项测试，0 项失败，跳过 10 项 Windows 专用测试 |
| Windows 上的离线测试套件，0.1.1 | GitHub Actions | 每次推送时运行 |
| 离线测试套件，Python 3.11.18 和 3.14.4，0.1.2 | Linux（Ubuntu 26.04） | 每个版本 263 项测试，0 项失败，跳过 10 项 Windows 专用测试 |
| 官方 MCP SDK 1.26.0 检查、发布检查（`0.1.2`）、`live_smoke.py --dry-run`，0.1.2 | Linux（Ubuntu 26.04） | SDK 检查共 13 项，13 项通过。wheel、sdist 和已安装的命令均通过。模拟运行共 18 项，18 项通过 |
| 静态检查 Windows 和 macOS 代码路径（`mypy --platform win32` / `darwin`），0.1.2 | Linux（Ubuntu 26.04） | macOS 上没有错误，Windows 上仍有相同的两处类型检查误报 |
| 使用 `agy` 1.5.16 实测（`scripts/live_smoke.py --only status usage start close-resume headless`、`gemini-3.8-flash`、`low`），0.1.2 | Linux（Ubuntu 26.04） | 共 6 项，6 项通过（`status`、`usage`、`start`、`close-resume`、`headless-schema`、`headless-denied`），约使用每周 Gemini 配额的 0.04 % |
| Windows 和 macOS 上的离线测试套件、SDK 检查和发布检查（Python 3.11、3.14），0.1.2 | GitHub Actions | 以推送后的六个 CI 作业为准 |
| 在 Windows 和 macOS 上使用真实 CLI | — | 尚未验证 |

<a name="release-checklist"></a>

## 发布清单

1. 确保 `pyproject.toml` 与 `antigravity_local_mcp/__init__.py` 中的版本一致。核对 README、`--version`、`bridge_version` 和[更新日志](../CHANGELOG.zh-CN.md)中的版本。
2. 在 Python 3.11 和 3.14 上运行[离线测试套件](#offline-tests)、[官方 SDK 检查](#the-official-mcp-sdk-check)、[发布检查](#release-check)和 `python3 scripts/live_smoke.py --dry-run`。
3. 征得账号持有人同意后，针对当前 CLI 运行[已登录环境下的冒烟测试](#live-checks-with-a-real-agy)。在更新日志中记录操作系统、桥接服务和 CLI 的版本、检查项目、结果和配额用量。
4. 等待全部六个分支作业通过。合并后检出准备发布的提交，用 `git rev-parse --verify HEAD` 记录完整 SHA，并[采集该提交的工具目录](#comparing-tool-choices)。为该提交推送严格采用 `vX.Y.Z` 格式且与包版本相符的标签。
5. **等待此次标签推送触发的六个作业全部通过，并确认 `release-ready` 作业成功**。检查作业摘要中是否有 `"ready": true`。分支推送、拉取请求或手动触发的工作流运行均无法提供这项证据。如需重试，请选择 **Re-run all jobs**。结果有缺失、失败、跳过、取消，或混用了不同运行尝试的结果，都无法证明已具备发布条件。
6. 核对摘要和六份回执，确认它们指向同一仓库、工作流、运行 ID 和运行尝试、标签、完整 SHA、`antigravity-local-mcp` 版本、MCP `2025-11-25` 和 `catalog_sha256`。工作流 SHA、检出的 `HEAD` 和标签指向的提交必须与推送 SHA 一致。将指纹与针对该提交采集的指纹进行比较。
7. 在即将发布时，用完整 SHA 再次核对 GitHub 上的标签指向。只有核对无误后，维护者才应在 GitHub 上发布版本并附上对应的更新日志段落。[只读工作流](../.github/workflows/tests.yml)不会自动发布，也不会阻止在 GitHub 界面中手动发布。本项目不在 PyPI 上发布。

<a name="glama-inspection"></a>

## Glama 检查

已记录的 [Glama 基线](https://glama.ai/mcp/servers/houyhlouis/antigravity-mcp/schema)为 **3.0/5.0**。只有目标发布版本成功完成检查且官方总分**严格高于 3.0/5.0**，才算达成 TDQS 目标。即使字母评级发生变化，分数保持在 3.0 仍不达标。本地工具选择盲测和 GitHub 检查都不能证明注册表的评估结果。

发布后，请附上检查链接，记录检查时间、发布版本、构建标识、提交和协商使用的 MCP 版本。将受检的工具定义与已采集的目录逐一核对。变更字段和各工具的哈希值应分别比较，与本地整个数组的指纹分开处理。如果受检构建已过时或无法核实其身份，结果应继续标为待定。

记录全部 23 个工具变更前后的得分、四项一致性评分（消歧性 Disambiguation、命名一致性 Naming Consistency、工具数量 Tool Count、完整性 Completeness）和官方总分。检查得分最低的工具，尤其是 `agy_history`、`agy_status` 和 `agy_requests`。如果结果没有变化，请先核对评估器版本、各工具和一致性指标的刷新时间及舍入方式，再修改定义。
