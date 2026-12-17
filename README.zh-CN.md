# UsageLoop

**随时知道 AI 额度还剩多少。**

UsageLoop 显示 ChatGPT 和 Codex 的剩余额度、重置时间和消耗速度，还可以按计划启动下一个 Codex 五小时窗口。免费桌面应用，适用于 Windows 和 Linux，可选支持 Google Antigravity 和 Claude。

**[下载 Windows 安装程序][windows]** · **[下载 Linux x86_64 压缩包][linux]** ·
[安装](#安装) · [English](README.md)

![UsageLoop 简体中文概览，并排显示 ChatGPT 与 Codex、Antigravity 和 Claude 的剩余额度、重置倒计时和每周额度，使用模拟数据](docs/screenshots/1.7.1/dashboard-zh.png)

在 Plus、Pro 和 Business 套餐中，[ChatGPT 与 Codex 现在共用一份额度](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits)。长时间的推理对话和 Codex 任务会消耗同一份额度，所以即使从未用过 Codex，也可以用 UsageLoop 查看用量。

## 可以做什么

- **查看剩余额度。** 概览显示五小时和每周额度以及重置倒计时，也可从托盘或迷你窗口查看。
- **了解用量走势。** 查看自上次检查以来用了多少，并用图表查看额度变化。近期记录足够时，会估算五小时额度可能何时用完；记录不足时会直接说明。
- **弄清哪些操作会消耗额度。** 在聊天或 Codex 任务前后各查询一次，查看差值。UsageLoop 只能看到账号总量，无法区分应用、模型或消息。
- **按计划启动 Codex 窗口。** 可分别设置工作日和周末的时间，白天衔接窗口，夜间暂停。默认关闭。
- **留意已存重置的到期时间。** 可开启到期提醒。

[查看迷你窗口、历史、重置详情和每周计划截图](docs/gallery.md)

每次自动启动会从现有额度中发送一条简短的 Codex 请求，只有通过安全检查才会发送。电脑需要保持唤醒，并运行 UsageLoop。UsageLoop 不会增加额度、绕过限制或提前重置当前窗口。[了解五小时窗口](https://benthompsondev.github.io/usageloop/zh-CN/codex-five-hour-window.html)

**只看到每周额度？** Pro 和 Business Premium 套餐本来就只有每周额度。仍然可以查看剩余额度，但没有可安排的五小时窗口。

## 安装

需要在同一台电脑上安装并登录 [ChatGPT 桌面应用](https://chatgpt.com/download)，也可以使用已登录的 Codex CLI。UsageLoop 无法从 ChatGPT 网页版、手机应用或旧版 ChatGPT Classic 读取额度。打开 UsageLoop 后按提示设置即可。后台刷新、提醒、保存历史和自动启动均可按需开启。

- **Windows** 下载[安装程序][windows]及 [SHA-256 校验文件][windows-sha]。安装程序未签名，无需管理员权限。升级时从托盘退出，再覆盖安装。设置和历史记录单独保存。
- **Linux** 使用较新的 Linux 桌面环境，例如 Ubuntu 24.04。下载 [x86_64 压缩包][linux]及 [SHA-256 校验文件][linux-sha]。校验并解压后运行 `./install.sh`。也可直接运行 `./UsageLoop/UsageLoop`。托盘和通知支持取决于桌面环境。

在下载目录中校验 Windows 安装程序：

```powershell
$expected = (Get-Content .\UsageLoop-Setup.exe.sha256).Split()[0]
(Get-FileHash .\UsageLoop-Setup.exe -Algorithm SHA256).Hash -eq $expected
```

结果应为 `True`。[Linux 校验、升级和卸载说明（英文）](docs/guide.md#install)

## 同时使用 Antigravity 或 Claude？

在“设置 → 更多订阅”中开启要跟踪的服务，两项默认都关闭。Claude 显示你自己套餐的五小时和每周额度，需要安装并登录 [Claude Code](https://code.claude.com/docs/en/setup)。查询不会发送消息，也不消耗额度。UsageLoop 不会启动 Claude 窗口。

### Antigravity

开启 Google Antigravity 后，可通过已登录的官方 CLI 在概览、托盘或迷你窗口中查看 Gemini 和其他模型组的额度。每 10 分钟查询一次额度不会发送提示或启动窗口。自动启动需单独开启。所有 Antigravity 选项默认关闭。

Windows 版提供独立的 Gemini 启动计划。Google 可能会自动更新五小时窗口。这时 UsageLoop 只跟踪新的重置时间，不会发送提示。确认需要启动时，才会发送一次简短的请求，消耗套餐内额度。计划无法更改 Google 已设定的重置时间。

启动功能需要 Antigravity CLI 1.5.31 或更高版本，并使用独立配置登录同一个 Google 账号。可照常更新 CLI。每次启动时，UsageLoop 都会关闭额外点数扣费。Linux 和合作方模型组仅支持查看额度。若只有每周额度，则无法启动五小时窗口。

[设置与 CLI 要求（英文）](docs/guide.md#antigravity-monitoring) · [设置截图](docs/screenshots/1.7.1/subscriptions-zh.png) · [查看额度卡片](docs/screenshots/1.7.1/antigravity-zh.png) · [查看启动计划](docs/screenshots/1.7.1/gemini-schedule-zh.png)

## 感谢 [dongyue-19](https://github.com/dongyue-19)

UsageLoop 的 Antigravity 集成源自 [dongyue-19 的贡献](https://github.com/benthompsondev/usageloop/pull/14)。我在此基础上调整了概览、额度查询和窗口启动计划，让 Gemini 和 Codex 可以一起使用。

## 隐私与帮助

UsageLoop 通过本机的 ChatGPT 应用或 Codex 查询额度，无需 API 密钥，不发送遥测，也不读取对话和登录文件。查询用量不会发送消息。用量历史只保存在这台电脑上，且仅在你开启后才会保存。UsageLoop 是独立项目，与 OpenAI、Google 和 Anthropic 无关联。

在“设置 → 语言”中可选择简体中文。请从托盘完全退出后重新打开。若读取用量失败，请使用“设置 → Codex 连接 → 检查连接”。

[反馈问题][bug] · [更新说明（英文）][release] · [用户与开发指南（英文）](docs/guide.md) · [多语言指南](docs/MULTILINGUAL_GUIDE.md)

[windows]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe
[windows-sha]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe.sha256
[linux]: https://github.com/benthompsondev/usageloop/releases/download/v1.7.1/UsageLoop-1.7.1-linux-x86_64.tar.gz
[linux-sha]: https://github.com/benthompsondev/usageloop/releases/download/v1.7.1/UsageLoop-1.7.1-linux-x86_64.tar.gz.sha256
[release]: https://github.com/benthompsondev/usageloop/releases/latest
[bug]: https://github.com/benthompsondev/usageloop/issues/new?template=bug_report.yml
