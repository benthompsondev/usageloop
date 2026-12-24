# UsageLoop

**Start the day’s first five-hour Codex window before work. Keep the next ones rolling automatically.**

Set a 6 AM start and sit down at 9 AM. Your first reset could be around **11 AM**
instead of **2 PM**. Step away before 11 and UsageLoop can start the next
eligible window for you, then do it again around 4 PM. Otherwise the clock
can sit idle until your next request.

**[Download for Windows][windows]** · **[Download for Linux x86_64][linux]** ·
[Install](#install) · [简体中文](README.zh-CN.md)

**[Try the Codex reset calculator](https://benthompsondev.github.io/usageloop/codex-reset-calculator.html#workday)**
Compare a 6 AM start with 9 AM, then change the hours. No install or sign-in.

[Try the interactive timeline](https://benthompsondev.github.io/usageloop/#timeline) ·
[Set up your weekly routine](docs/guide.md#set-your-weekly-routine)

UsageLoop is free and open source for Windows and Linux. Each scheduled start
sends one small real Codex request from your existing allowance. Leave the app
running on an awake computer. It checks the clock and weekly limit before
sending. It can’t add quota, bypass a limit or move an active reset.

![UsageLoop weekly routine with a 6 AM weekday start, 9 AM weekend start, 11 AM reset and overnight pause](docs/screenshots/1.8.3/weekly.png)

| At a glance (v1.8.3) | Details |
| --- | --- |
| Providers | ChatGPT & Codex (primary), optional Claude Code (monitor-only) & Google Antigravity (Gemini scheduling on Windows only) |
| Platforms | Windows x64 (unsigned per-user installer), Linux x86_64 (`tar.gz`, Ubuntu 24.04 glibc baseline) |
| Privacy | Local signed-in desktop apps/CLIs; no API keys, no telemetry, no chat log reading |
| Languages | English, Simplified Chinese, Japanese, Spanish, French, Brazilian Portuguese |
| License | MIT |

[Compare CodexBar alternatives for Windows & Linux](https://benthompsondev.github.io/usageloop/codexbar-alternative-windows.html) ·
[Where to check usage & decode limit errors](https://benthompsondev.github.io/usageloop/check-chatgpt-usage.html) ·
[Cron drift simulator & DIY commands](https://benthompsondev.github.io/usageloop/codex-cron-simulator.html)

## How scheduled starts work

A reset timer tells you when a window ends. On accounts we’ve tested, the
next countdown can wait for a qualifying request. UsageLoop can send it for you.

- **Weekly routine** sets the first start for weekdays, weekends or individual
  days. After each reset, UsageLoop waits at least a minute and checks again.
  New starts pause five hours before tomorrow’s first start.
- **Continuous** keeps checking after each reset without the overnight pause.
- **Once each day** schedules a single start at your chosen local time.

Scheduling starts off. You can pick a daily start time during setup, or open
**Settings → Codex schedule**, choose your routine and turn on **Keep my 5-hour
windows ready**. **Schedule status** on the Dashboard shows when the next start is
and whether anything is in its way. **Continuous** needs a window to follow first,
so use Codex or approve **Start a window now…**. After your first scheduled start,
check **Start history**.
[What do the results mean?](https://benthompsondev.github.io/usageloop/codex-five-hour-window.html#start-history)

**Only seeing a weekly limit?** You can track it, but there’s no five-hour
window to schedule. [Check which limits apply to your plan](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits).

![UsageLoop Dashboard with ChatGPT and Codex, Antigravity and Claude side by side, each with its remaining allowance, reset countdown and weekly limit](docs/screenshots/1.8.3/dashboard.png)

*UsageLoop on Windows with sample data. Antigravity and Claude are optional.*

## What you can do

- **Check what’s left.** See your five-hour and weekly allowance with a live reset
  countdown. Keep the mini view on your desktop or check from the tray.
- **See how fast it’s going.** See what you’ve used since an earlier check and chart
  it over time. With enough recent checks, UsageLoop estimates when your five-hour
  allowance could run out. It tells you when it doesn’t have enough to go on.
- **Find out what counts.** Measure your allowance before and after a chat or
  Codex task. UsageLoop shows account totals. It can’t tell you which app,
  model or message used them.
- **Catch banked resets before expiry.** See the deadlines Codex reports and
  set reminders.

On plans with [shared ChatGPT and Codex usage](https://benthompsondev.github.io/usageloop/chatgpt-codex-shared-usage.html),
a reasoning chat and a Codex task can use the same allowance.
[See the mini view, history, reset details and weekly schedule](docs/gallery.md).

## Install

[Español · Português (Brasil) · Français · 日本語](docs/MULTILINGUAL_GUIDE.md)

You’ll need the [ChatGPT desktop app](https://chatgpt.com/download), signed in on
the same computer. A signed-in Codex CLI works too. UsageLoop can’t read your
allowance from the ChatGPT website, phone app or older ChatGPT Classic app.

Open UsageLoop and follow the short setup. Click **Refresh usage** whenever you
want a new reading. Background checks, alerts, saved history and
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

UsageLoop asks the ChatGPT app or Codex on your computer for your allowance. It
uses no API key or telemetry and does not read your conversations or sign-in
files. Checking your usage never sends a message. Usage history stays on your
computer, and it’s only saved if you turn that on. Antigravity and Claude work the
same way: UsageLoop asks the command-line tool you’re already signed in to.

UsageLoop is an independent project. It isn’t affiliated with OpenAI, Google or Anthropic.

[How usage checks and scheduling work](docs/guide.md#how-it-works) ·
[Report a security issue][security]

## Also using Antigravity or Claude?

Open **Settings → More subscriptions** and turn on the ones you use. Both are off
until you do. If you only use ChatGPT and Codex, nothing on your Dashboard changes.

**Claude** shows the five-hour and weekly limits from your own plan. You’ll need
[Claude Code](https://code.claude.com/docs/en/setup) installed and signed in.
Checking sends no message and uses none of your allowance. UsageLoop doesn’t start
Claude windows.

**Antigravity** shows Gemini first. The Claude and GPT models Google includes have
their own limit, separate from your Claude plan. You’ll need the signed-in
Antigravity CLI. The optional ten-minute check just reads your quota.
It won’t send a prompt or start a window.

On Windows, Gemini gets its own schedule. Each start is one short request from
your included allowance. Google sometimes opens the next five-hour window on its
own, but it goes away again if nobody uses Gemini. A start that’s due keeps that
window. A schedule can’t move a reset Google already set.

Starts require Antigravity CLI 1.5.31 or later and a separate sign-in.
You can keep the CLI updated as usual.
UsageLoop turns off credit fallback for each start. Linux and partner
models support monitoring only.

[Antigravity setup](docs/guide.md#antigravity-monitoring) ·
[Claude setup](docs/guide.md#claude-subscription) ·
[See the schedule and quota card](docs/gallery.md#antigravity)

## Thanks to [dongyue-19](https://github.com/dongyue-19)

[Their original contribution](https://github.com/benthompsondev/usageloop/pull/14)
brought Antigravity to UsageLoop. I adapted their dashboard, quota checks
and window scheduling so you can use Gemini alongside Codex.

## Help and feedback

If allowance won’t load, try **Settings → Codex connection → Check connection**.
If you try the app, I’d like to know whether it connected and whether the numbers
matched what you see in ChatGPT under **Settings → Usage**.

If UsageLoop helped you plan your day, you can star this repo on GitHub.

[CONTRIBUTING.md](CONTRIBUTING.md) covers running it from source, tests
and translations.

[Report a problem][bug] · [Share how setup went][feedback] ·
[User and developer guide](docs/guide.md) · [Release notes][release] · [Website][site]

<!-- supporters:start -->
<!-- supporters:end -->

[windows]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe
[windows-sha]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe.sha256
[linux]: https://github.com/benthompsondev/usageloop/releases/download/v1.8.3/UsageLoop-1.8.3-linux-x86_64.tar.gz
[linux-sha]: https://github.com/benthompsondev/usageloop/releases/download/v1.8.3/UsageLoop-1.8.3-linux-x86_64.tar.gz.sha256
[release]: https://github.com/benthompsondev/usageloop/releases/latest
[site]: https://benthompsondev.github.io/usageloop/
[bug]: https://github.com/benthompsondev/usageloop/issues/new?template=bug_report.yml
[feedback]: https://github.com/benthompsondev/usageloop/issues/new?template=setup_feedback.yml
[security]: https://github.com/benthompsondev/usageloop/security
