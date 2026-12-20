<a name="security-policy"></a>

# 安全政策

[English](SECURITY.md) · **简体中文**

Antigravity MCP 仅供**一名受信任的本地用户**在明确选定的项目文件夹中使用，不提供多用户或远程服务。完整的信任模型见[安全指南](docs/security.zh-CN.md)。

<a name="supported-versions"></a>

## 支持的版本

我们只为最新发布的版本提供安全修复。报告问题前，请确认该版本中仍然存在这个问题。

<a name="reporting-a-vulnerability"></a>

## 报告漏洞

请通过 GitHub 私下报告漏洞。

1. 打开[新建安全公告表单](https://github.com/houyhlouis/antigravity-mcp/security/advisories/new)。也可以在仓库页面选择 **Security → Report a vulnerability** 进入该表单。
2. 描述问题。只有维护者能阅读报告。

如果无法使用表单，请新建一个普通 issue，标题填 **"Security contact request"**，其余内容留空。维护者会回复并提供私下沟通的方式。切勿在公开的 issue、讨论或拉取请求中披露漏洞细节。

<a name="what-to-include"></a>

### 请提供的信息

- 复现问题所需的最少步骤。
- Antigravity MCP 版本（`python3 server.py --version`）、Antigravity CLI 版本（`agy --version`）、操作系统和 MCP 客户端。
- 哪道安全边界被突破，例如审批路由、文件夹占用、本地套接字或脱敏机制。
- 如果与问题有关，请附上 `python3 server.py doctor` 的输出。

<a name="what-to-leave-out"></a>

### 请勿提供的信息

- 密码、令牌、API 密钥以及 `~/.gemini` 中的任何内容。
- 状态文件夹或 `state.sqlite3`。其中包含你的提示词和 Antigravity 的输出。
- 完整日志或对话历史。只复制相关的行，发送前先通读一遍。

<a name="what-counts-as-a-vulnerability"></a>

## 漏洞的认定范围

以下情况属于本项目的漏洞。

- 在未启用 `approval_relay` 的情况下，权限请求未经人工审核就获得了批准。
- 通过工具参数可以让服务器读取或发送 Antigravity 的凭据，在调用 `agy` 时使用文档白名单以外的参数，或跳过 Antigravity 的权限检查。
- 同一台计算机上的其他用户账号能读取状态文件夹或连接到后台代理进程（broker）。
- 预览、事件或日志中出现了本应脱敏的机密信息。

以下情况不属于本项目的漏洞。

- 攻击者必须已经能以你的用户身份运行程序才能触发的问题。
- Antigravity 智能体或模型在你授予的权限内自行决定在文件夹中执行的操作。
- Antigravity CLI 本身的问题。请通过 [Antigravity 支持页面](https://antigravity.google/support)向 Google 报告。

<a name="if-something-goes-wrong-locally"></a>

## 本地出现安全问题时

1. 运行 `python3 server.py stop` 停止代理进程。
2. 只保留必要的证据，例如 `broker.log` 中的相关片段。分享前先检查内容。
3. 如果你的 Google 账号可能受到影响，请在 `agy` 中退出登录（`/logout`），然后重新登录并检查账号的安全设置。服务器从不处理凭据。
