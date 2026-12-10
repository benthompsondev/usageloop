# UsageLoop

## UsageLoop Dual 0.1.0 预览

Dual 在同一界面显示 Codex 和 Antigravity Gemini 的用量、5 小时窗口和共享计划。两路自动启动可以独立开关，合并进度条显示最早的已验证重置时间。

在 **运行记录 → Antigravity → 查看 Antigravity 使用活动** 中，可以查看最近 7 天或 14 天的用量。界面读取本机 Antigravity 客户端、IDE 和 CLI 留存的会话日志，按 UTC 日期统计新增输入和输出 Token。

![UsageLoop Dual 简体中文概览，使用样例数据](docs/screenshots/dual/overview-zh-CN.png)

在 Windows 源码目录运行以下命令。需要 Python 3.11 或更高版本。

```powershell
.\scripts\setup.ps1
.\.venv\Scripts\pythonw.exe -m sentinel.app
```

Dual 的配置和运行记录存放在 `%LOCALAPPDATA%\UsageLoopDual`。Dual 暂无公开发布的 Windows 安装包。

## 上游 UsageLoop 参考

下方的下载、文档和截图对应上游 UsageLoop v1.5.3。

适用于 Windows 和 Linux 的 Codex 窗口调度和用量工具。安排下一个五小时窗口的开始时间，并按每周计划在白天衔接窗口。也能查看剩余额度、重置倒计时和已存重置的到期时间。

**[下载 Windows 安装程序][windows]** · **[下载 Linux x86_64 压缩包][linux]** ·
[安装](#安装) · [English](README.md)

![UsageLoop 简体中文概览，显示五小时额度、重置倒计时和已存重置，使用模拟数据](docs/screenshots/1.5.3/dashboard-zh.png)

电脑保持唤醒、UsageLoop 正在运行且 Codex 已登录时，安全检查通过后可在你离开电脑期间启动下一个窗口。每次自动启动会从现有订阅额度中发送一次小请求。

## 可以做什么

- **按自己的时间开始下一个五小时窗口。** 如果账号提供五小时窗口，可设置工作日和周末的开始时间。在“最近启动”查看已确认的启动和其他结果。
- **看剩余额度和重置时间。** 概览显示 Codex 报告的五小时和每周额度。可从托盘查看，或打开可移动的迷你用量窗口。
- **留意已存重置的到期时间。** 可开启到期提醒。需要使用重置时，请在 Codex 的“设置 → 用量和账单 → 用量限制重置”中确认。

[查看迷你窗口、重置详情、活动和每周计划截图](docs/gallery.md)

“用量节奏”比较上次检查时的额度消耗和窗口进度。“Codex 活动”单独显示每日令牌数。“同步计划”只检查计划使用的重置时间。

如果开启自动启动，可选择连续启动、每天一次或每周计划。每周计划可为工作日和周末分别设置时间。电脑睡眠期间错过的启动不会逐次补发，请在“最近启动记录”查看结果。[了解五小时窗口](https://benthompsondev.github.io/usageloop/zh-CN/codex-five-hour-window.html)

## 安装

先安装并登录 Codex 桌面应用或 CLI。打开 UsageLoop，点击“刷新用量”。后台刷新、提醒和自动化均可按需开启。

- **Windows** 下载[安装程序][windows]及 [SHA-256 校验文件][windows-sha]。安装程序未签名，无需管理员权限。升级时从托盘退出，再覆盖安装。设置和历史记录单独保存。
- **Linux** 使用较新的 Linux 桌面环境，例如 Ubuntu 24.04。下载 [x86_64 压缩包][linux]及 [SHA-256 校验文件][linux-sha]。校验并解压后运行 `./install.sh`。也可直接运行 `./UsageLoop/UsageLoop`。托盘和通知支持取决于桌面环境。

在下载目录中校验 Windows 安装程序：

```powershell
$expected = (Get-Content .\UsageLoop-Setup.exe.sha256).Split()[0]
(Get-FileHash .\UsageLoop-Setup.exe -Algorithm SHA256).Hash -eq $expected
```

结果应为 `True`。[Linux 校验、升级和卸载说明（英文）](docs/guide.md#install)

## 隐私与帮助

UsageLoop 与本机 Codex 通信，无需 API 密钥，不发送遥测，也不读取对话和登录文件。用量和活动检查只读。每次计划启动会从现有额度中发送一次小请求。UsageLoop 不会增加额度、绕过限制或提前重置当前窗口。

在“设置 → 语言”中可选择简体中文。请从托盘完全退出后重新打开。若读取用量失败，请使用“设置 → Codex 连接 → 检查连接”。

[反馈问题][bug] · [更新说明（英文）][release] · [用户与开发指南（英文）](docs/guide.md) · [多语言指南](docs/MULTILINGUAL_GUIDE.md)

[windows]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe
[windows-sha]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe.sha256
[linux]: https://github.com/benthompsondev/usageloop/releases/download/v1.5.3/UsageLoop-1.5.3-linux-x86_64.tar.gz
[linux-sha]: https://github.com/benthompsondev/usageloop/releases/download/v1.5.3/UsageLoop-1.5.3-linux-x86_64.tar.gz.sha256
[release]: https://github.com/benthompsondev/usageloop/releases/latest
[bug]: https://github.com/benthompsondev/usageloop/issues/new?template=bug_report.yml
