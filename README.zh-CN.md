# UsageLoop：Codex 用量监控和窗口启动计划

[English](README.md) | 简体中文

**查看 Codex 剩余额度、重置时间和已存重置。也可以按计划启动下一个五小时窗口。**

只想查看用量时，可以保持自动化关闭。

对于提供五小时用量窗口的 Codex 账号，上一个窗口结束后，下次重置计时通常从你的下一次请求开始。例如早上 7 点首次使用，下次重置约在中午；如果凌晨 4 点开始，下次重置约在上午 9 点。

UsageLoop 可以按计划发送一次极小的 Codex 请求，启动正常的下一个窗口。该请求会消耗少量订阅额度。你可以设置每天相同的时间、分别设置工作日和周末，或为一周七天各自设置时间。每周计划会在白天衔接窗口、夜间暂停，以配合次日的首次启动。

UsageLoop **不会增加额度、绕过限制、购买积分、提前重置正在运行的窗口或重置每周额度**。没有五小时窗口的账号不适用此计划功能。

**[下载 Windows 安装程序](https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe)** ·
**[Linux x86_64 下载与安装](README.md#linux)** ·
[安装与校验](#安装与运行条件)

## 简体中文界面

在“设置 → 语言”中选择语言，退出应用后重新打开即可生效。关闭主窗口可能只会最小化到托盘；需要通过托盘菜单退出。1.4.0 支持 English、简体中文、Español、Português (Brasil)、Français 和日本語，以及跟随系统。无法匹配的系统语言回退到英文。

四种新增语言的译文由生成工具辅助完成，尚未经过母语审校。语言设置不会开启自动启动或更改计划。请参阅[多语言简明指南](docs/MULTILINGUAL_GUIDE.md)及[六种语言的预览和验证记录](docs/1.4.0-multilingual-validation.md)。

语言更改不会开启自动启动、改变已有计划或发送 Codex 请求。中文时间输入使用 24 小时制，日期按本地时间显示。

绿色进度条表示上次检查时的**剩余额度**，旁边仍显示已用百分比。倒计时在本机运行，额度读数只在检查用量时更新。保存的重置时间已过时，请点击“刷新用量”获取当前读数。未知额度显示为“尚未检查”，不会显示为满额。

从 1.3.9 起，发布的 Windows 与 Linux 版本均包含简体中文界面。

![1.4.0 中文概览，使用模拟用量数据](docs/screenshots/1.4.0/public/zh_CN-dashboard.png)

## 安装与运行条件

- Windows x64 或带图形桌面的 Linux x86_64。
- 已安装并登录 Codex，可通过 ChatGPT 桌面应用的 Codex 模式或 Codex CLI 使用。
- 按计划启动时，电脑必须保持唤醒、用户已登录，且 UsageLoop 正在运行。
- 无需 API Key。自动启动和登录时启动默认关闭。

从项目的 [Releases 页面](https://github.com/benthompsondev/usageloop/releases/latest) 下载适合系统的安装包，以及对应的 `.sha256` 校验文件。

Windows 安装程序目前未签名，请先核对下载来源和 SHA-256。组织策略禁止运行未签名应用时，不要绕过策略。安装不需要管理员权限，不修改全局 PATH。

在包含两个下载文件的 PowerShell 目录中校验：

```powershell
$expected = (Get-Content .\UsageLoop-Setup.exe.sha256).Split()[0]
$actual = (Get-FileHash .\UsageLoop-Setup.exe -Algorithm SHA256).Hash.ToLower()
$actual -eq $expected
```

结果应为 `True`。Linux 请下载压缩包和匹配的校验文件，按 [英文安装说明](README.md#linux) 校验、解压并运行 `install.sh`，无需 root 权限。

1.4.0 将“更新”移到了“关于”页面顶部，当前版本、更新状态和操作按钮集中显示。1.3.9 及更早版本仍在“设置”页面底部检查更新。更新仅在手动点击“检查更新”后检查 GitHub；下载通过校验后才会进入安装流程，不会在后台自行安装更新。

[1.4.1 更新说明（英文）](docs/1.4.1-release-notes.md)介绍了 Windows 上的 Codex 检测、额度读取失败后的恢复，以及“技术详情”的改进。Linux 的图形验证使用 X11/Xvfb。

## 查看用量和已存重置

在概览选择“刷新用量”，可查看五小时、每周或 Codex 报告的每月剩余额度，以及最早报告的已存重置到期时间。选择“查看重置详情”可查看每次重置。需要使用重置时，请在 Codex 的“设置 → 用量和账单 → 用量限制重置”中确认。

概览会显示五小时窗口的重置倒计时和时间来源。“用量节奏”根据上次检查，说明额度消耗快于、慢于还是接近时间进度。托盘或“设置 → 用量监控”可以打开迷你用量窗口，并选择是否置顶。

在“设置 → 用量监控”中可开启后台刷新、额度不足提醒和到期提醒。“Codex 活动”显示每日令牌数、最近七天的汇总和有数据的最活跃日期。“同步计划”单独检查用于计划的重置计时。这些检查不会发送模型请求。

可在“用量监控”中发送测试通知。如果无法读取用量，请打开“设置 → Codex 连接 → 检查连接”，查看是否需要登录、更新 Codex 或重试。

详情见 [1.5.0 更新说明（英文）](docs/1.5.0-release-notes.md)。

## 设置计划

| 模式 | 行为 |
| --- | --- |
| 连续启动 | 当前窗口重置并经过安全缓冲期后，检查并启动下一个窗口。 |
| 每天一次 | 当前窗口结束后，等待所选的本地时间。 |
| 每周计划 | 按天设置首次启动时间，白天衔接窗口，夜间暂停，为次日计划留出时间。 |

先选择计划，再开启“自动启动”。首次窗口可使用“立即启动首个窗口”，此操作需要确认且会消耗少量额度。电脑唤醒或应用重启后只检查当前计划，不会逐次补发错过的启动。

“最近启动记录”展示最多 10 次尝试及其结果，包括已确认、未发送或结果不明确。请求可能已发送而结果不明确时，UsageLoop 不会自动重试。启动成功也不代表一定还有可用额度。

![1.4.0 中文每周计划，使用模拟数据](docs/screenshots/1.4.0/public/zh_CN-settings-weekly-expanded.png)

## 工作方式与隐私

UsageLoop 通过本机 Codex app-server 读取用量和客户端能力。自动启动前会检查多次观察结果、已确认的重置时间、安全缓冲期、每周额度、重复尝试记录及兼容性。启动仅使用一次临时会话和一次极小请求，不使用工具。

模型选择及完整安全规则请参阅 [工作原理](README.md#how-it-works)。模型目录由已安装的 Codex 客户端提供；没有支持的轻量模型时不发送请求，不改用成本更高的模型。Codex app-server 接口仍可能变化，更新 Codex 后可能需要兼容性修复。

按照项目的设计，应用不读取 Codex 凭据、令牌、对话、提示词、回答或账号标识，无遥测、无需云账号。窗口状态、计划和启动记录在本机保存。语言偏好通过 Qt 的用户设置保存，独立于调度状态。

本项目为独立开源项目，与 OpenAI 无隶属关系，亦未获其背书或赞助。

## 问题反馈

更新或重新登录 Codex 后，可使用“设置 → Codex 连接 → 重新检查 Codex 兼容性”。此检查仅读取用量和支持的模型，不发送模型请求，不重试结果不明确的启动。

- [报告问题](https://github.com/benthompsondev/usageloop/issues/new?template=bug_report.yml)
- [建议新功能](https://github.com/benthompsondev/usageloop/issues/new?template=feature_request.yml)

问题报告可附上“技术详情 → 复制此摘要”的内容。诊断标识和复制用的技术摘要保留英文，便于维护者排查。发布说明保留作者原文。不要粘贴凭据、账号信息、Codex 对话或无关日志。

## 从源码运行与贡献翻译

需要 Python 3.11 或更新版本。Windows：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install --editable ".[test]"
.\.venv\Scripts\usageloop
```

运行验证：

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
pwsh -NoProfile -File .\scripts\verify.ps1
```

Linux 构建命令见 [英文开发说明](README.md#advanced-use-and-development)。新增或修改翻译的方法见 [本地化开发说明](docs/LOCALIZATION.md)。

代码采用 [MIT 许可证](LICENSE)。修改和分发时请保留版权声明与许可证；第三方依赖仍适用各自许可证。
