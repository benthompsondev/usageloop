# UsageLoop

**Know how much AI usage you have left.**

UsageLoop shows what’s left of ChatGPT and Codex, when it resets and how fast
you’re using it. Turn on Google Antigravity or Claude and you can see them all
side by side. It can also start your next five-hour Codex window on a schedule.
It’s a free desktop app for Windows and Linux.

**[Download for Windows][windows]** · **[Download for Linux x86_64][linux]** ·
[Install](#install) · [简体中文](README.zh-CN.md)

![UsageLoop Dashboard with ChatGPT and Codex, Antigravity and Claude side by side, each with its remaining allowance, reset countdown and weekly limit](docs/screenshots/1.7.1/dashboard.png)

*UsageLoop on Windows with sample data.*

[OpenAI now counts ChatGPT and Codex together](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits)
on Plus, Pro and Business. Some Plus accounts were still waiting for the change
in December 2026. Once you have it, a long reasoning chat and a Codex task use
the same allowance. I built UsageLoop for Codex, but it’s now useful even if
you’ve never opened Codex.

## What you can do

- **Check what’s left.** See your five-hour and weekly allowance with a live reset
  countdown. Keep the mini view on your desktop or check from the tray.
- **See how fast it’s going.** See what you’ve used since an earlier check and chart
  it over time. With enough recent checks, UsageLoop estimates when your five-hour
  allowance could run out. It tells you when it doesn’t have enough to go on.
- **Find out what counts.** Measure your allowance before and after a chat or
  Codex task. UsageLoop shows account totals. It can’t tell you which app,
  model or message used them.
- **Start Codex windows on a schedule.** Pick weekday and weekend times. UsageLoop can
  keep windows rolling during the day, then pause overnight. This is off until you
  turn it on.
- **Catch banked resets before expiry.** See the deadlines Codex reports and
  set reminders.

[See the mini view, history, reset details and weekly schedule](docs/gallery.md).

### How scheduled starts work

If your current window ends while you’re away, UsageLoop can start the next one
so the countdown is already running when you come back. Each start sends one
small Codex request from your existing allowance. It can only start when the
safety checks pass, and your computer needs to be awake with UsageLoop running.
UsageLoop can’t add quota, bypass a limit, or reset an active window.

**Only seeing a weekly limit?** That’s normal on Pro and Business Premium. You
can still track it, but there’s no five-hour window to schedule.

## Install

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

On Windows, Gemini gets its own schedule. Google can renew a five-hour
window on its own. When that happens, UsageLoop follows the new reset
without sending a prompt. If a window needs starting, one short request
uses your included allowance. A schedule can’t move a reset Google already set.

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

Want to help? [CONTRIBUTING.md](CONTRIBUTING.md) covers running it from source, tests
and translations.

[Report a problem][bug] · [Share how setup went][feedback] ·
[User and developer guide](docs/guide.md) · [Release notes][release] · [Website][site]

<!-- supporters:start -->
<!-- supporters:end -->

[windows]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe
[windows-sha]: https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe.sha256
[linux]: https://github.com/benthompsondev/usageloop/releases/download/v1.7.1/UsageLoop-1.7.1-linux-x86_64.tar.gz
[linux-sha]: https://github.com/benthompsondev/usageloop/releases/download/v1.7.1/UsageLoop-1.7.1-linux-x86_64.tar.gz.sha256
[release]: https://github.com/benthompsondev/usageloop/releases/latest
[site]: https://benthompsondev.github.io/usageloop/
[bug]: https://github.com/benthompsondev/usageloop/issues/new?template=bug_report.yml
[feedback]: https://github.com/benthompsondev/usageloop/issues/new?template=setup_feedback.yml
[security]: https://github.com/benthompsondev/usageloop/security
