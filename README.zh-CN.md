# UsageLoop

**自己定好每天第一个 Codex 五小时窗口的启动时间，后续窗口由 UsageLoop 自动接上。**

例如，设为早上 6 点启动，9 点坐到电脑前时，倒计时已经走了 3 小时。第一次重置就在上午 11 点左右，而不是下午 2 点。即使你外出了，只要符合条件，UsageLoop 也能在重置后自动启动下一个窗口，下午 4 点左右再接着启动。否则，倒计时可能要等你下次发出请求才会开始。

**[下载 Windows 安装程序][windows]** · **[下载 Linux x86_64 压缩包][linux]** ·
[安装](#安装) · [English](README.md)

**[试用 Codex 五小时重置时间计算器](https://benthompsondev.github.io/usageloop/zh-CN/codex-reset-calculator.html#workday)**
先比较早上 6 点和 9 点启动的区别，再换成自己的作息。无需安装或登录。

[试试互动时间轴（英文）](https://benthompsondev.github.io/usageloop/#timeline) · [了解五小时窗口](https://benthompsondev.github.io/usageloop/zh-CN/codex-five-hour-window.html) · [Cron 漂移模拟器（英文）](https://benthompsondev.github.io/usageloop/codex-cron-simulator.html) · [CodexBar 对比（英文）](https://benthompsondev.github.io/usageloop/codexbar-alternative-windows.html)

UsageLoop 是适用于 Windows 和 Linux 的免费开源桌面应用。电脑需要保持唤醒，UsageLoop 也要保持运行。每次启动前都会检查窗口状态和每周额度，通过后才会发送一条简短的真实请求，消耗现有额度。它不能增加额度、绕过限制或改变当前窗口的重置时间。

![Codex 每周计划，工作日早上 6 点启动，周末早上 9 点启动，并显示下次重置和夜间暂停时间](docs/screenshots/1.8.2/weekly-zh.png)

## 设置启动计划

在 **设置 → Codex 计划** 中选择模式，再开启默认关闭的 **自动衔接五小时窗口**。首次设置时也可以直接选择每天的启动时间。概览中的 **计划状态** 会显示下次启动时间，以及是否有问题需要处理。**连续启动** 需要先有一个窗口：可以正常使用 Codex，也可以在 Codex 的 **…** 菜单中选择 **立即启动窗口…** 并确认，马上发出一次请求。可在 **启动记录** 中查看结果。

- **每周计划** 可分别设置工作日和周末的首次启动时间，也可按天自定义。重置后至少等一分钟再检查，符合条件就接着启动。距离次日首次启动还有五小时时，暂停自动启动。
- **连续启动** 在每次重置后继续检查，夜间不暂停。
- **每天一次** 每天只按选定的本地时间安排一次启动。

**只看到每周额度？** 仍可跟踪用量，但没有可安排的五小时窗口。[查看套餐限制（英文）](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits)

![UsageLoop 简体中文概览，并排显示 ChatGPT 与 Codex、Antigravity 和 Claude 的剩余额度、重置倒计时和每周额度，使用模拟数据](docs/screenshots/1.8.2/dashboard-zh.png)

在[共用额度的套餐](https://benthompsondev.github.io/usageloop/zh-CN/chatgpt-codex-shared-usage.html)中，推理对话和 Codex 任务会消耗同一份额度。Google Antigravity 和 Claude 可按需开启。

## 可以做什么

- **查看剩余额度。** 概览显示五小时和每周额度以及重置倒计时，也可从托盘或迷你窗口查看。
- **了解用量走势。** 查看自上次检查以来用了多少，并用图表查看额度变化。近期记录足够时，会估算五小时额度可能何时用完；记录不足时会直接说明。
- **弄清哪些操作会消耗额度。** 在聊天或 Codex 任务前后各查询一次，查看差值。UsageLoop 只能看到账号总量，无法区分应用、模型或消息。
- **留意已存重置的到期时间。** 可开启到期提醒。

[查看迷你窗口、历史、重置详情和每周计划截图](docs/gallery.md)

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

Windows 版提供独立的 Gemini 启动计划。每次启动会发送一次简短的请求，消耗套餐内额度。Google 有时会自动开启下一个五小时窗口，但如果一直没有使用 Gemini，这个窗口很快就会消失。到了计划的启动时间，UsageLoop 会发送请求来保留它。计划无法更改 Google 已设定的重置时间。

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
[linux]: https://github.com/benthompsondev/usageloop/releases/download/v1.8.2/UsageLoop-1.8.2-linux-x86_64.tar.gz
[linux-sha]: https://github.com/benthompsondev/usageloop/releases/download/v1.8.2/UsageLoop-1.8.2-linux-x86_64.tar.gz.sha256
[release]: https://github.com/benthompsondev/usageloop/releases/latest
[bug]: https://github.com/benthompsondev/usageloop/issues/new?template=bug_report.yml
