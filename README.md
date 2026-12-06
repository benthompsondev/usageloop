# UsageLoop: Codex usage monitor and window scheduler

I built UsageLoop to make it easier to see how much Codex I have left. It shows
your allowance, reset times and any banked resets Codex reports. You can also
give your next five-hour window a start time. It's free for Windows and Linux.

**[Download for Windows](https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe)** ·
**[Download for Linux x86_64](https://github.com/benthompsondev/usageloop/releases/download/v1.5.0/UsageLoop-1.5.0-linux-x86_64.tar.gz)** ·
[Install guide and checksums](#install) ·
[Release notes](https://github.com/benthompsondev/usageloop/releases/latest) ·
[简体中文](README.zh-CN.md)

You'll need Codex installed and signed in. Usage checks are read-only.
Scheduling needs a five-hour window and uses a small request from your
existing allowance. UsageLoop can't add quota or bypass a limit. The Windows
installer is unsigned.

![UsageLoop 1.5.0 Dashboard showing remaining allowance, a banked reset deadline and the next scheduled action](docs/screenshots/dashboard-1.5.0-preview.png)

*UsageLoop on Windows with sample data.*

- **Just checking usage?** Choose **Refresh usage** on the Dashboard. Background
  refresh and reminders are optional in **Settings → Usage monitoring**.
- **Want to plan your next window?** Set a routine and turn on **Automation**.
  The app needs to be running on an awake, signed-in computer.

[Banked resets and activity](#reading-quota) ·
[See how the schedule works](#set-your-weekly-routine) ·
[Privacy and trust](#privacy-and-trust) ·
[Website](https://benthompsondev.github.io/usageloop/)

## Why use this instead of a scheduled command?

A small Codex command in cron or Windows Task Scheduler may be all you need.
If that already works for you, there is no need to install another app.

UsageLoop adds checks before sending a start request, blocks automatic starts
when weekly allowance is nearly exhausted, and avoids automatic retries after
an uncertain send. You can set weekday and weekend routines, pause them, and
check **Recent starts** to see whether a start was confirmed.

## Set your weekly routine

Most people do not want the same start time seven days a week. UsageLoop lets
you set a first-start time for weekdays and another for weekends, then override
any individual day if you want to.

![Weekly routine settings with weekday and weekend start times](docs/screenshots/1.4.0/public/en-settings-weekly-expanded.png)

- **Weekdays** and **Weekends** each hold one first-start time. Set the time,
  press **Apply Mon–Fri** or **Apply Sat–Sun**, and the button confirms with
  **Applied**.
- **Customize individual days** opens a row per day when you want Wednesday to
  differ from the rest of the week.
- **Next routine** tells you what is actually going to happen: the **first
  start**, the **next reset** five hours later, and when the **overnight pause**
  begins.

After the first start of the day, UsageLoop keeps windows rolling as each one
resets. It stops starting new windows in the evening so the next morning begins
on the time you chose rather than drifting later each day.

If you want something simpler, the other two choices are still there:
**Continuous** starts a new window as soon as the current one resets, and
**Once each day** uses a single daily start time.

### Take a day off without losing your routine

Choose **Pause until tomorrow** on the Dashboard, or right-click
the tray icon and choose **Pause until** the displayed date and time. This works
with **Weekly routine** and **Once each day**, not **Continuous**. The pause ends
at tomorrow's configured first-start time.

Automation stays enabled, but automatic starts wait until that exact time.
Your routine stays unchanged, and the pause survives restarting the app or PC.
Changing your schedule does not move an existing pause. **Resume automation**
ends it early; turning Automation off cancels it and leaves automation off.
Pause is unavailable while an operation is already running.

At the resume time, the normal scheduler and safety checks take over. It is not
a promise that a request will be sent at that moment.

### Check what happened while you were away

Open **Recent starts** from the Dashboard or tray to see the last ten window-start
attempts. Each entry shows when it happened, whether it was automatic or a manual
first start, and whether Codex confirmed the new reset clock.

![UsageLoop 1.4.0 Recent starts showing a confirmed start and an earlier unconfirmed attempt](docs/screenshots/1.4.0/public/en-recent-starts.png)

An uncertain outcome stays **Not confirmed**, with an explanation of why
UsageLoop will not retry it. **Not sent** means no start request reached Codex.
**Refresh history** only rereads local records; it does not sync usage or send a
request. Your existing history is available after upgrading.

This is a record of start attempts, not a list of missed appointments. It does
not invent entries for pauses, Sync, or time when the app was closed or the PC
was asleep. A confirmed start does not guarantee that quota is still available.

## Reading quota

The green bars show **remaining allowance** from the last usage check. Used
percentages stay visible beside them. The countdown runs locally; quota readings
update when you choose **Refresh usage** or when a background check runs.
After a reset passes, refresh usage for a current reading. An unavailable
reading is marked as unchecked.

Choose **Refresh usage** on the Dashboard to check your five-hour and weekly
allowance. A monthly allowance appears when Codex reports one. The Dashboard
shows a live countdown to the reported five-hour reset. The verified scheduler
clock is available under **Verified window clock**. You can leave scheduling off.

The **Even-use guide** compares the share you've used with the share of the
window that had elapsed at the last check. A reading of 60% used with 40% elapsed
means you're using allowance faster than an even spread. The guide uses Codex's
reported allowance and reset time, and does not predict what you'll use next.

The **Banked resets** card shows the total available, next reported expiry
and time left. **See reset details** opens individual deadlines. If a covered
allowance is low, UsageLoop compares the expiry with the next refresh. Use
**Codex Settings → Usage & billing → Usage limit resets** to confirm the
terms and redeem it yourself.

Open **Mini usage view** from the tray or from **Settings → Usage monitoring**
for a small movable window. It uses the latest Dashboard reading. Turn on
**Always on top** if you want to keep it visible over other windows.

Open **Codex activity** for recent daily token totals, the last seven days of
reported usage, and the busiest reported day. Days missing data stay visible.
Your subscription allowance has its own card.

Go to **Settings → Usage monitoring** if you want background refresh,
low-allowance alerts, or reminders within seven days or one day of expiry.
Use **Send a test alert** to see if your desktop displays UsageLoop alerts.
**Refresh usage** reads allowance and banked resets. **Sync schedule** checks
the reset clock that drives scheduled starts. Both are read-only.

If usage won't load, try **Settings → Codex connection → Check connection**.
You can also open it directly from a failed usage read.
It checks whether UsageLoop can open the local Codex runtime and read
allowance. It also tells you when to check sign-in, update Codex, or try again.

[See the reset details](docs/screenshots/banked-resets-1.5.0-preview.png) ·
[See Codex activity](docs/screenshots/token-activity-preview.png) ·
[Read the v1.5.0 notes](docs/1.5.0-release-notes.md)

## Interface language

UsageLoop offers **English, 简体中文, Español, Português (Brasil),
Français and 日本語** in **Settings → Language**, plus the system default.
Fully exit UsageLoop (including the tray app) and reopen it to apply a change.
Language settings do not enable automation or alter your schedule.

The four new translations are generated and have not had native-language review.
See the [multilingual quick guide](docs/MULTILINGUAL_GUIDE.md) and
[six-language previews and validation](docs/1.4.0-multilingual-validation.md).

See [localization development notes](docs/LOCALIZATION.md) to contribute translations.

## Install

### Windows

You need:

- an x64-compatible Windows PC;
- the ChatGPT desktop app in Codex mode or Codex CLI installed and already signed in.

Download the latest stable per-user installer and its matching checksum:

- [UsageLoop-Setup.exe](https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe)
- [UsageLoop-Setup.exe.sha256](https://github.com/benthompsondev/usageloop/releases/latest/download/UsageLoop-Setup.exe.sha256)

The installer does not need administrator rights or change the global PATH.
Already installed? In 1.4.0 and newer, open **About** to find **Updates** at the top.
In 1.3.9 and earlier versions, open **Settings** and scroll to
**Updates**. Choose **Check for updates**. Checks and installation are manual; UsageLoop does not
update itself in the background.

> [!IMPORTANT]
> The current installer is not code-signed. Windows Defender SmartScreen may
> show **Windows protected your PC** or **Unknown publisher**. Download it only
> from this repository's Releases page and verify the SHA-256 checksum before
> continuing. If your organization blocks unsigned apps, do not bypass that
> policy.

To verify the two downloaded files in PowerShell:

```powershell
$expected = (Get-Content .\UsageLoop-Setup.exe.sha256).Split()[0]
$actual = (Get-FileHash .\UsageLoop-Setup.exe -Algorithm SHA256).Hash.ToLower()
$actual -eq $expected
```

The result must be `True`. After checking the source and checksum, Windows
normally exposes **More info → Run anyway** on systems that permit unsigned
apps.

### Linux

You need:

- an x86_64 Linux desktop with a graphical session (X11 or Wayland);
- the ChatGPT desktop app in Codex mode or Codex CLI installed and already signed in.

UsageLoop finds either one on its own. It checks `$CODEX_HOME` (default
`~/.codex`) for the binary the Codex CLI manages, then follows the ChatGPT desktop
app's launcher to wherever it is installed, then falls back to `codex` on
`PATH`. The desktop app puts no `codex` on `PATH` at all, so searching `PATH`
alone would report Codex as missing on a machine that clearly has it.

Download the archive and matching checksum:

- [UsageLoop-1.5.0-linux-x86_64.tar.gz](https://github.com/benthompsondev/usageloop/releases/download/v1.5.0/UsageLoop-1.5.0-linux-x86_64.tar.gz)
- [UsageLoop-1.5.0-linux-x86_64.tar.gz.sha256](https://github.com/benthompsondev/usageloop/releases/download/v1.5.0/UsageLoop-1.5.0-linux-x86_64.tar.gz.sha256)

From the folder containing both downloads:

```bash
sha256sum -c UsageLoop-1.5.0-linux-x86_64.tar.gz.sha256
tar -xzf UsageLoop-1.5.0-linux-x86_64.tar.gz
cd UsageLoop-1.5.0-linux-x86_64
./UsageLoop/UsageLoop
```

The checksum must report `OK` before you extract or run the app.

To add it to your application menu, run the bundled per-user installer. It needs
no root, touches no system files, and changes no `PATH`:

```bash
./install.sh
```

`./install.sh --uninstall` removes the app, its launcher, and any autostart
entry. It leaves your settings and start history alone.

![UsageLoop 1.4.0 Settings on Linux showing language selection and automation controls, captured under X11/Xvfb](docs/screenshots/1.4.0/public/settings-linux.png)

The Linux capture shows the same language and automation controls as Windows.
Further down Settings, the startup card names your desktop session. Updates use
the Linux archive instead of the Windows installer.

The 1.5.0 package was checked under X11 and headless Weston/Wayland. The per-user
upgrade from 1.4.1 kept existing settings, language and history. Tray and
desktop-alert support depends on your desktop session.

ARM64 is not built yet. Nothing in the app blocks it, it just has not been built
or tested, so there is no artifact to download.

**Tray.** UsageLoop uses the system tray when your desktop provides one. GNOME
does not ship one by default; without an AppIndicator extension UsageLoop runs
as a normal window, and closing the window exits the app. Pause, Recent starts,
and Sync are all on the Dashboard, so nothing is tray-only.

**Updates.** In 1.4.0 and newer, open **About** and press **Check for updates** at the top.
In 1.3.9 and earlier, Updates is at the bottom of Settings. UsageLoop asks
GitHub only when you press it, shows what changed, downloads the Linux archive,
and checks its SHA-256 against the published checksum before doing anything with
it. If you installed with `install.sh`, **Install and restart** finishes the job:
UsageLoop closes, the new version is unpacked into place, and it reopens. If you
are running from an extracted folder instead, it hands you the exact command to
run yourself. Your settings and history are kept either way.

**If Codex lives somewhere unusual**, such as a Nix, Flatpak, or hand-built
layout, you can point UsageLoop straight at it. You should not need this for a
normal install:

```bash
USAGELOOP_CODEX_EXECUTABLE=/path/to/codex ./UsageLoop/UsageLoop
```

On Windows, quit UsageLoop from the tray before launching it from the same
PowerShell session that sets the override:

```powershell
$env:USAGELOOP_CODEX_EXECUTABLE = 'C:\Tools\My Codex\codex.exe'
& "$env:LOCALAPPDATA\Programs\UsageLoop\UsageLoop.exe"
```

Windows discovery prefers the registered Codex desktop package or a repair
runtime matching its package version. It then checks other desktop runtimes
and PATH. On both platforms the explicit override takes precedence. An invalid
override stops discovery and shows a reason in Technical details. To return to
automatic discovery, clear the variable and restart UsageLoop.

## What UsageLoop does

On accounts that expose a five-hour window, its clock normally starts when you
use Codex. If the current window ends while you're away, the next reset clock
normally waits until you come back and use Codex again.

UsageLoop can start that next window for you with one minimal request. Your
current window ends at 1:00 AM. UsageLoop starts the next one at 4:00 AM. When
you sit down at 7:00 AM, that reset clock has already been running for three
hours, so your next full reset arrives around 9:00 AM instead of noon.

You can still work at 7:00 AM in either case if you have allowance left. The
benefit is an earlier next reset if you use up that window, not extra quota or
five hours of continuous model work. The weekly limit still applies. OpenAI
controls these limits, and account behavior can change; check the limits your
Codex app actually shows.

![UsageLoop 1.4.0 dashboard showing an active five-hour window and the next scheduled action](docs/screenshots/1.4.0/public/en-dashboard.png)

The dashboard shows:

- whether the five-hour reset clock is running;
- the local countdown and absolute reset time;
- the last-known five-hour usage percentage;
- the last-known weekly usage and safety state;
- the next scheduled action and the last automatic action UsageLoop took.

Automation has three local schedule choices:

- **Continuous** starts the next window after the reset and safety buffer, so
  windows roll continuously.
- **Once each day** waits until your chosen local time after a window ends.
- **Weekly routine** uses a first-start time per day, with quick weekday and
  weekend groups and optional per-day overrides. Windows keep rolling after the
  first start and pause overnight so the next day begins on schedule. See
  [Set your weekly routine](#set-your-weekly-routine).

All three run on your PC's local clock. UsageLoop needs your PC awake, signed in,
and running at the selected time. After wake or restart it checks the current
schedule and safety conditions; it does not replay every missed start. If a
Codex window is still active, it waits for the next scheduled time rather than starting early.
Daylight-saving changes use the Windows local clock.

The countdown moves locally. It does not poll Codex to make the UI look live.
Usage percentages are snapshots from the last real observation.

**Sync schedule** is called **Sync usage** in v1.4.1. It takes four read-only
Codex observations over about 30 seconds to check the reset clock and weekly
protection. It never selects a model or starts a Codex turn.

## First run

1. Open UsageLoop and confirm Codex is detected.
2. Review the cached five-hour and weekly state.
3. In Settings, choose **Continuous**, **Once each day**, or **Weekly routine**,
   then turn on **Keep my 5-hour windows ready**. Weekly routine gives each day
   its own first-start time: set the
   weekday and weekend times, then check the **Next routine** card before you
   leave.
4. If no window is running yet, choose **Start my first window now**. This explicit
   action uses the same evidence and weekly checks as an automatic start.
5. Leave UsageLoop in the tray. Automation and start at sign-in stay off until
   you enable them.

Windows startup runs UsageLoop in your signed-in desktop session. If the PC
sleeps, powers off, or you sign out, no start runs during that time. When
UsageLoop runs again, it checks the current schedule and safety gates. It does
not install a Windows service or store your Windows password.

Settings contains the language, schedule, start at sign-in, and collapsed
technical diagnostics. In 1.4.0, About starts with the installed version and
manual update controls, followed by project and safety information.
Update checks contact GitHub only after a button click
and never affect quota.

### Try it on your next workday

After [first-run setup](#first-run), let your chosen routine reach its next
scheduled start with UsageLoop running and your computer awake and signed in.
Then open **Recent starts** to check what happened. An active window or a safety
check can prevent a new start; an empty history does not prove a start failed.

[Tell me how it went](https://github.com/benthompsondev/usageloop/issues/new?template=setup_feedback.yml):
did setup make sense, and did the reset timing fit your day? Successful setups
are useful feedback too. There is no need to send an extra request just to test
it. Feedback is public, so leave out account details and private conversations.

## Privacy and trust

Codex owns authentication and network communication. UsageLoop launches the
installed `codex app-server` locally, but it does not:

- read `auth.json`, tokens, credentials, email, or account identifiers;
- call private ChatGPT endpoints such as WHAM;
- scrape the Codex or ChatGPT UI;
- record prompts, model responses, conversations, or thread contents;
- send telemetry;
- require an API key or administrator rights.

Safe local history contains only timestamps, window duration, usage, reset
times, classifier evidence, attempt states, and sanitized error categories.
Automation and start at sign-in are both off on a new install. While automation
is off, UsageLoop sends no window-start request. The 1.5.0 monitor keeps
readings in memory. If you turn on alerts, UsageLoop saves only local
deduplication hashes and expiry timestamps in the app's state directory.
It does not save raw reset IDs or token activity.

The source is public, releases include SHA-256 checksums, and the Windows and
Linux test and packaging workflow is visible in [GitHub Actions](https://github.com/benthompsondev/usageloop/actions/workflows/verify.yml).
The installer is still unsigned, so the checksum and public build process are
useful verification signals, not a substitute for a trusted code-signing
identity.

Suspected vulnerabilities can be reported privately through the
[security policy](SECURITY.md).

UsageLoop is an independent open-source project. It is not affiliated with,
endorsed by, or sponsored by OpenAI.

## How it works

UsageLoop completes the normal local app-server initialization handshake. It
reads subscription windows through `account/rateLimits/read`, identifies
windows by their actual duration, and classifies several observations instead
of trusting one timestamp. Codex still marks the app-server integration as
experimental, so a Codex update may require a UsageLoop compatibility update.

When automation is enabled, a rollover start is allowed only after:

- four strong observations show the five-hour window is unanchored;
- the known reset boundary and 60-second safety buffer have passed;
- the official weekly Codex window is present and below 99% used;
- no attempt has already been reserved for that opportunity;
- the current Codex capabilities pass a lightweight compatibility probe.

The start uses one ephemeral `thread/start` plus one `turn/start` through the
same local app-server. UsageLoop prefers **GPT-6 Luna**, then **GPT-5.6 Luna**
if the first is unavailable. It uses the lowest reasoning effort that the
installed Codex catalog supports, with standard service instead of Fast mode.
The request asks for only “OK” and no tool use.

The model must be visible, support text, and have no retirement/upgrade hint.
GPT-5.4 mini is not a fallback. If neither allowed Luna model is usable,
UsageLoop sends nothing. It never falls back to Astra or Sol just because Codex
recommends them as the general default, and it does not assume that an unknown
successor is cheap. A request that may have been sent is never retried with the
other model.

**Recent starts** shows the saved model and reasoning for each attempt.
`sentinel doctor` previews the live selection without sending a model request.
Codex controls usage accounting; a short prompt or lightweight model is not a
promise of a particular percentage. Success still requires fresh rate-limit
observations showing a new fixed reset in the same five-hour bucket after a
short settling pause.

If a request may have been sent, UsageLoop never retries it automatically.

## Get help and share feedback

If a temporary Codex connection failure interrupts a compatibility check,
UsageLoop retries the read-only check at increasing intervals for up to an
hour. No turn is sent during recovery. A blocked scheduled start is recorded
once; it is not replayed. Authentication, malformed usage evidence, missing
models, and other capability problems still need your attention. Use
**Recheck Codex compatibility** after fixing one of those problems. A shortcut
also appears on the Dashboard. The full recheck is under
**Settings → Codex connection → Technical details**. It reads usage and
supported models without sending a model request or changing your routine.

- [Report a problem](https://github.com/benthompsondev/usageloop/issues/new?template=bug_report.yml)
- [Request a feature](https://github.com/benthompsondev/usageloop/issues/new?template=feature_request.yml)
- [Share how installation went](https://github.com/benthompsondev/usageloop/issues/new?template=setup_feedback.yml), including a successful Windows or Linux setup.

Bug reports can include the privacy-safe summary from **Settings → Codex connection → Technical details →
Copy this summary**. Do not paste credentials, Codex prompts or responses,
conversations, account information, auth files, or unrelated logs.

UsageLoop helping you? Consider starring the repository. It helps other Codex
users find the project.

<!-- supporters:start -->
<!-- Add the Supporters section here only after an eligible public sponsor opts in. See docs/SUPPORTERS.md. -->
<!-- supporters:end -->

## Advanced use and development

<details>
<summary><strong>CLI and classifier reference</strong></summary>

The observer and guarded engine are also available from PowerShell:

```powershell
.\sentinel.ps1 doctor
.\sentinel.ps1 status --json
.\sentinel.ps1 sample
.\sentinel.ps1 watch
.\sentinel.ps1 chain --dry-run
.\sentinel.ps1 bootstrap --dry-run
```

`doctor`, `status`, and `sample` are read-only. A real bootstrap requires
`bootstrap --confirm`. The desktop app uses the same core.

Classifier states:

- `ANCHORED`: reset timestamp stays fixed while remaining time decreases.
- `UNANCHORED`: reset timestamp advances with wall time and stays about five
  hours away.
- `ABSENT`: no approximately five-hour window is exposed.
- `EXHAUSTED`: the relevant window explicitly reports a blocked state.
- `UNKNOWN`: evidence is insufficient, malformed, contradictory, or ambiguous.

False `UNKNOWN` is preferred over false certainty. Rate-limit semantics are
evolving implementation behavior and must be measured, not assumed.

</details>

## Local data and removal

On Windows, state is stored under `%LOCALAPPDATA%\UsageLoop`. The installer
removes its per-user startup entry and installed files. To remove all remaining
local data after uninstalling:

```powershell
Remove-Item -LiteralPath "$env:LOCALAPPDATA\UsageLoop" -Recurse -Force
```

On Linux, state is stored under `${XDG_STATE_HOME:-~/.local/state}/usageloop`,
and the optional autostart entry is a single file at
`${XDG_CONFIG_HOME:-~/.config}/autostart/usageloop.desktop`. `install.sh
--uninstall` removes the app and both entries. To remove the remaining data:

```bash
rm -rf "${XDG_STATE_HOME:-$HOME/.local/state}/usageloop"
```

Only run those commands if you want to discard saved reset evidence and trigger
reservations.

<details>
<summary><strong>Build from source</strong></summary>

On Windows:

```powershell
pwsh -NoProfile -File .\scripts\setup.ps1
pwsh -NoProfile -File .\scripts\verify.ps1
pwsh -NoProfile -File .\scripts\build-windows.ps1
```

The build creates:

```text
dist\UsageLoop\UsageLoop.exe
dist\UsageLoop-Setup.exe
dist\UsageLoop-Setup.exe.sha256
```

On Linux:

```bash
python -m venv .venv && .venv/bin/python -m pip install --editable ".[build,test]"
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -q
PYTHON=.venv/bin/python ./scripts/build-linux.sh
```

The build creates:

```text
dist/linux/UsageLoop-<version>-linux-x86_64/
dist/UsageLoop-<version>-linux-x86_64.tar.gz
dist/UsageLoop-<version>-linux-x86_64.tar.gz.sha256
```

The full test suite runs on both hosts and both hosts' behavior is covered from
either one, so a Linux run still catches a Windows regression.

For focused development checks:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -m compileall -q src tests
```

See [PROJECT_SPEC.md](PROJECT_SPEC.md) for the behavioral contract,
[docs/RELEASING.md](docs/RELEASING.md) for the release checklist, and
[docs/LINUX_HANDOFF.md](docs/LINUX_HANDOFF.md) for where the Linux build stands
and what is still unverified.

</details>

## More of my work

The other local-first apps are [CloakScan](https://github.com/benthompsondev/cloakscan),
which strips secrets out of code and logs before you share them, and
[SignalSpace Finance](https://github.com/benthompsondev/ledger-local-finance),
private personal finance for Windows. My PowerShell automation portfolio is
[Enterprise PowerShell Systems](https://github.com/benthompsondev/enterprise-powershell-systems).

The rest is on [benthompsondev.github.io](https://benthompsondev.github.io/).

If UsageLoop saved you time, you can
[support continued development on GitHub Sponsors](https://github.com/sponsors/benthompsondev).
