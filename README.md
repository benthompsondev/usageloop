# UsageLoop

A Codex window scheduler and usage companion for Windows and Linux.
Pick a start time for your first five-hour window and keep windows rolling
through the day. Just want to see what’s left? Leave scheduling off and
check the reset countdown from the tray.

**[Download for Windows][windows]** · **[Download for Linux x86_64][linux]** ·
[Install](#install) · [简体中文](README.zh-CN.md)

![UsageLoop Dashboard showing remaining Codex allowance, the live five-hour reset countdown, two banked resets and an upcoming automatic start](docs/screenshots/1.6.1/dashboard.png)

*UsageLoop on Windows with sample data.*

If your current window ends while you’re away, UsageLoop can start the
next one so the reset countdown is already running when you come back.
Your computer needs to be awake, with UsageLoop running and Codex signed
in. Each automatic start uses a small request from your existing allowance.
It can only start when the scheduler’s safety checks pass.

## What you can do

- **Set a weekly routine.** Pick weekday and weekend start times. UsageLoop
  can start each next window during the day, then pause overnight so the
  following morning stays on schedule. Check Recent starts for confirmed results.
- **See your allowance as you work.** Check five-hour and weekly limits, reset
  countdowns in the Dashboard, mini view or tray. Open Codex activity for daily token totals.
- **Catch banked resets before expiry.** See the deadlines Codex reports and
  set reminders. Redeem a reset in Codex when you decide to use it.

[See the mini view, reset details, activity and weekly schedule](docs/gallery.md).

**Only seeing a weekly limit?** You can still track it. Scheduling needs a
five-hour window from Codex. On [shared plans](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits),
ChatGPT can use the same allowance. The activity chart only shows Codex tokens.

## Install

Use an already signed-in Codex desktop app or CLI. After installing, open
UsageLoop and click **Refresh usage**. Background refresh, alerts, and
scheduling are optional.

### Windows

[Download the per-user installer][windows] and [its SHA-256 checksum][windows-sha].
The Windows installer is unsigned and needs no administrator rights. For an upgrade,
quit UsageLoop from the tray and run the installer over your existing copy.
Your settings and history live separately from the installer.

### Linux

[Download the x86_64 archive][linux] and [its SHA-256 checksum][linux-sha].
Use a recent Linux desktop such as Ubuntu 24.04.
Verify the archive, extract it, then run `./install.sh` to add it to your
application menu. You can also run `./UsageLoop/UsageLoop` from the extracted
folder. Tray and alert support depend on your desktop session.

[Steps for checking a checksum, upgrading, or uninstalling](docs/guide.md#install).

## Privacy and trust

UsageLoop talks to your installed Codex runtime. It uses no API key or telemetry
and does not read your conversations or sign-in files. Usage and activity
checks are read-only. Each Codex start uses one small request from your
existing allowance. UsageLoop cannot add quota, bypass a limit, or reset an
active window.

[How usage checks and scheduling work](docs/guide.md#how-it-works) ·
[Report a security issue][security]

## Also using Antigravity?

Open **Settings → Track Antigravity usage** and choose **Check Antigravity limits**.
You'll need the signed-in Antigravity CLI. You can check from the Dashboard,
tray or mini view. The optional ten-minute check just reads your quota.
It won't send a prompt or start a window.

On Windows, Gemini gets its own schedule. Google can renew a five-hour
window on its own. When that happens, UsageLoop follows the new reset
without sending a prompt. If a window needs starting, one short request
uses your included allowance. A schedule can’t move a reset Google already set.

Starts require Antigravity CLI 1.5.31 or later and a separate sign-in.
You can keep the CLI updated as usual.
UsageLoop turns off credit fallback for each start. Linux and partner
models support monitoring only.

[Setup and CLI requirements](docs/guide.md#antigravity-monitoring) ·
[See the schedule and quota card](docs/gallery.md#antigravity)

## Thanks to [dongyue-19](https://github.com/dongyue-19)

[Their original contribution](https://github.com/benthompsondev/usageloop/pull/14)
brought Antigravity to UsageLoop. I adapted their dashboard, quota checks
and window scheduling so you can use Gemini alongside Codex.

## Help and feedback

If allowance won’t load, try **Settings → Codex connection → Check connection**.
If you try the app, I’d like to know whether it found Codex and whether its reset
times matched what you saw in Codex.

[Report a problem][bug] · [Share how setup went][feedback] ·
[User and developer guide](docs/guide.md) · [Release notes][release] · [Website][site]

<!-- supporters:start -->
<!-- supporters:end -->

[windows]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe
[windows-sha]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe.sha256
[linux]: https://github.com/benthompsondev/usageloop/releases/download/v1.6.2/UsageLoop-1.6.2-linux-x86_64.tar.gz
[linux-sha]: https://github.com/benthompsondev/usageloop/releases/download/v1.6.2/UsageLoop-1.6.2-linux-x86_64.tar.gz.sha256
[release]: https://github.com/benthompsondev/usageloop/releases/latest
[site]: https://benthompsondev.github.io/usageloop/
[bug]: https://github.com/benthompsondev/usageloop/issues/new?template=bug_report.yml
[feedback]: https://github.com/benthompsondev/usageloop/issues/new?template=setup_feedback.yml
[security]: https://github.com/benthompsondev/usageloop/security
