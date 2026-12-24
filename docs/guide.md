# UsageLoop guide

[Overview and downloads](../README.md) · [Install and upgrade](#install) · [Troubleshooting](#get-help-and-share-feedback)

Choose when the first five-hour Codex window starts and let UsageLoop start
the next eligible one after each reset, even while you’re away.
[Compare a day with and without scheduling](https://benthompsondev.github.io/usageloop/#timeline).

## Why use this instead of a scheduled command?

A small Codex command in cron or Windows Task Scheduler may be all you need.
If that already works for you, there is no need to install another app.

UsageLoop adds checks before sending a start request and blocks automatic starts
when weekly allowance is nearly exhausted. If it isn’t clear whether a start
arrived, it waits until that window would be over before it sends another. You can
set weekday and weekend routines, pause them, and check **Start history** to see
whether a start was confirmed.

## Set your weekly routine

Open **Settings → Codex schedule** and choose **Weekly routine**. Choose your
first start times, then turn on **Keep my 5-hour windows ready**. Leave the
computer awake with UsageLoop running. Each successful start uses a small real
Codex request. **Schedule status** on the Dashboard shows
[what happens next](#check-that-a-schedule-is-ready).

![Weekly routine settings with weekday and weekend start times](screenshots/1.8.2/weekly.png)

- **Weekdays** and **Weekends** each hold one first-start time. Set the time,
  press **Apply Mon–Fri** or **Apply Sat–Sun**, and the button confirms with
  **Applied**.
- **Customize individual days** opens a row per day when you want Wednesday to
  differ from the rest of the week.
- **Next routine** tells you what is actually going to happen: the **first
  start**, the **next reset** five hours later, and when the **overnight pause**
  begins.

For a 6 AM start, the first reset could be around 11 AM. UsageLoop waits
at least 60 seconds after a reset and checks whether another start is safe.
If the next window starts at 11:01 AM, its reset would be around 4:01 PM.
New starts pause five hours before tomorrow’s first start. For another 6 AM
start that means a 1 AM pause. An active window keeps its reset time.

**Continuous** skips the overnight pause. **Once each day** schedules a
single daily start without those automatic daytime rollovers.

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

### Check that a schedule is ready

The line beside **Schedules** on the Dashboard sums it up in a few words. Choose it to
open **Schedule status**. For each schedule you’ve turned on it shows:

- when the next start is, when that window should reset and when it starts again;
- how the last start went;
- anything that’s in the way, with a button that fixes it when there is one.

**This PC** covers the two things UsageLoop can’t do by itself. It has to open again
after a restart, and the PC has to be awake. If your PC goes to sleep by itself,
**Power settings** opens the Windows page where you can change that.
If UsageLoop is turned off in Windows’ own startup settings, **Startup settings** opens
that page. UsageLoop never changes either one for you.

The times are the plan, not a promise. UsageLoop still checks the clock and your weekly
allowance right before it sends anything.

### Check what happened while you were away

Open **Start history** in the Dashboard’s Codex menu to see the last ten window-start
attempts. Each entry shows when it happened, whether it was automatic or a manual
first start, and whether Codex confirmed the new reset clock.

![UsageLoop 1.4.0 Recent starts showing a confirmed start and an earlier unconfirmed attempt](screenshots/1.4.0/public/en-recent-starts.png)

**Not confirmed** means the request may have arrived, but UsageLoop couldn’t tell.
It won’t send another until any window from that request would be over, about five
hours. Then it checks again and your schedule carries on.
**Seen** means Codex showed a running window right after the request, but the
readings couldn’t show which request started it. That can happen when this PC’s
clock runs a few seconds ahead of OpenAI’s, or when another app started a window
at about the same time. UsageLoop shows when that window resets, sends nothing
else while it runs, and your schedule carries on from it.
**Not sent** means no start request reached Codex.
**Refresh history** only rereads local records; it does not sync usage or send a
request. Your existing history is available after upgrading.

This is a record of start attempts, not a list of missed appointments. It does
not invent entries for pauses, Sync, or time when the app was closed or the PC
was asleep. A confirmed start does not guarantee that quota is still available.

## Reading quota

The green bars show **remaining allowance** from the last usage check. The
countdown runs locally. Quota readings
update when you choose **Refresh usage** or when a background check runs.
After a reset passes, refresh usage for a current reading. An unavailable
reading is marked as unchecked.

Choose **Refresh usage** on the Dashboard to check your five-hour and weekly
allowance. A monthly allowance appears when Codex reports one. The Dashboard
shows a live countdown and tells you whether the reset time came from your
usage reading or a schedule check. You can leave scheduling off.

**Usage pace** tells you whether you’re going through allowance faster or
slower than time is passing. Hover over it for the numbers behind the label,
based on your last check. Once there are two checks at least five minutes
apart, the card also says how much you’ve used since the earlier one. The
weekly card shows how much you could use each day and still have some left at
the reset.

### What counts toward your allowance

OpenAI now counts ChatGPT and Codex together on
[Plus, Pro and Business](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits).
Higher reasoning levels, advanced models, Voice, images and everything in Codex
use it. Text chats on Instant don’t. The change was still reaching some Plus
accounts in December 2026, so yours may still count them separately.

Choose **What uses this allowance?** on the Dashboard for the short version.
**Measure it yourself** takes one reading, waits while you do something in
ChatGPT or Codex, then shows the difference. It covers everything on your
account during that time, and percentages are whole numbers, so small requests
may not show up. Neither check sends a message.

### Usage history and estimates

Open **View history** to see your allowance over time. The bold line joins
checks less than 45 minutes apart. A faint line covers longer gaps, where
UsageLoop didn’t see what happened. Lines never cross a reset. Use the arrow keys to
read individual checks.

When your recent checks show steady use, the Dashboard may say when your
five-hour allowance could run out. It’s based only on those checks and can’t
know what you’ll do next. With too few checks, UsageLoop doesn’t guess. There’s
no weekly estimate.

History disappears when you quit unless you choose to keep it. On an empty
**History** tab, choose **Keep my usage history**. You can also turn on **Keep
usage history on this PC** there or in Settings. Saved checks are deleted after
90 days. Use **Settings → Usage monitoring → Clear history** to delete them
sooner. Only your own refreshes are saved unless you also choose **Check every
15 minutes**. Those checks don’t use your allowance and give you a fuller chart.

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
Your subscription allowance has its own card. **Last successful check** shows
when UsageLoop heard back from Codex. Totals can arrive late or change after a check.

Go to **Settings → Usage monitoring** if you want background refresh,
low-allowance alerts, or reminders within seven days or one day of expiry.
Use **Send a test alert** to see if your desktop displays UsageLoop alerts.
**Refresh usage** reads allowance and banked resets. **Check for a running window** checks
the reset clock that drives scheduled starts. Both are read-only.

If usage won't load, try **Settings → Codex connection → Check connection**.
You can also open it directly from a failed usage read.
It checks whether UsageLoop can open the local Codex runtime and read
allowance. It also tells you when to check sign-in, update Codex, or try again.

[See the reset details](screenshots/1.5.1/banked-resets.png) ·
[See Codex activity](screenshots/1.6.1/activity.png) ·
[Read the v1.7.0 notes](1.7.0-release-notes.md)

Work in ChatGPT can move the allowance bar without adding anything to the
Codex activity chart. UsageLoop can’t tell how much each app used. If your plan
only has a weekly limit, you can monitor it but there’s no five-hour
window to schedule. A separate model limit isn’t a substitute.

## Antigravity monitoring

All Antigravity options start off. Turning them off leaves your Codex settings alone.

1. Install the [official Antigravity CLI](https://antigravity.google/docs/install/)
   (1.5.22 or later). The desktop app alone may not install it. Sign in and
   check that `agy usage` works in your terminal.
2. Open **Settings → More subscriptions** and turn on **Google Antigravity**.
   UsageLoop checks your limits once. Use **Refresh all** on the Dashboard, the tray
   or the mini view after that.
3. For background checks, turn on **Check limits every 10 minutes**.
   This reads your quota without sending a prompt. Scheduling works independently.

![Antigravity and Claude in Settings, with background checks off](screenshots/1.7.1/subscriptions.png)

These views share one reading from your usual CLI profile.
Each check contacts Google. If a check fails or a reading gets old, the last
numbers stay on screen with a label and the time they were read. The CLI reports [separate model groups](https://antigravity.google/docs/cli/commands/usage/).
The label “Claude / GPT” doesn’t mean your account has every model in the group.
An absent bar means the CLI didn’t report a usable reading for that limit.

A full allowance can have a moving reset time. UsageLoop doesn’t count that
down as an active window. The schedule checks the clock separately.

### Schedule Gemini on Windows

You’ll need Antigravity CLI 1.5.31 or later from Google. Keep it updated as
usual. UsageLoop checks each build for itself, so a normal Google update
shouldn’t need a new UsageLoop release. Linux and partner models support quota
checks only. There’s no partner wake request.

1. In **Schedules** on the Dashboard, find Gemini and choose **Sign in**. Use the same
   Google account. Google handles this separate sign-in. It keeps your usual plugins,
   startup hooks and tools out of scheduled requests.
2. Open the **…** menu and choose **Check for a running window**. Allow about a minute.
   This sends nothing. To start an unused window yourself, choose **Start a window now**
   and confirm.
3. For automatic starts, choose **Set up schedule**, turn on **Start Gemini windows for me**,
   pick a routine and save. Leave UsageLoop running and the PC awake.

![Gemini weekly routine with weekday and weekend start times](screenshots/1.7.1/gemini-schedule.png)

**Once each day** checks at your chosen time. **Weekly routine** uses a
different first time for each day and continues after resets until the
overnight pause. **Continuous** follows an established clock. Start the
first window manually if there isn’t one yet. A scheduled time is a chance
to start a window. It can’t move one that Google already set.

Google sometimes opens the next window by itself when one ends. On the account I
tested, that window went away again within about 45 minutes because nobody used
Gemini. So if a start is due in the first hour of a window like that, UsageLoop
sends its one short request to keep it. The reset time stays the one Google set.
A window you’re already using is left alone.

After sleep it checks the current window without replaying missed starts. A
weekly-only account can still show usage, but there’s no five-hour window to
start. Low weekly quota suspends starts.

The Gemini card tells a running window from an idle one by how the reset time behaves:

- **A countdown** means the window is running, even at 100%. If nobody has used it yet,
  the card says that Google opened it and that it goes away within the hour.
- **No window running** means the reset time keeps moving, always about five
  hours away. The countdown starts with first use.
- **Reset time not confirmed yet** means one reading wasn’t enough to tell. This can
  happen right after a reset or the first time you check. The next check usually settles it.

**Once each day** gives you one five-hour window. A 4 AM start ends around 9 AM, so
**No window running** that evening is normal. The Gemini row shows your last start, how
long its window was confirmed for, and the next start. If a chosen time passed
without a request, it says why: a window was already running, the PC was
asleep, UsageLoop was closed, or a check failed. If you’re already using a window at
your chosen time, that day’s start is skipped. UsageLoop doesn’t send one later.

A start can still happen up to ten minutes after the time you chose. If a check
fails before anything is sent, UsageLoop tries again inside those ten minutes.
**Continuous** looks again about once an hour while it waits for a window or
after it has been offline. Those checks only read your limits.

**Pause** stops automatic starts until the next daily or
weekly start. Google’s own clock can keep running. Turn off automatic starts
to stop continuous scheduling. Turning off **Google Antigravity** in Settings also turns
off its schedule and background checks. A request already sent can’t be recalled.

**Start history** distinguishes UsageLoop starts from Google renewals.
A change in usage alone can’t tell us who sent a request.

Sometimes a request goes out but the result never comes back clearly, for example
when the connection drops. UsageLoop doesn’t send another one to find out. It
waits until any window from that request would be over, about five hours, then
checks your limits again. If Google’s clock shows it’s safe, your schedule carries on. If the
check doesn’t work, or you’ve switched Google accounts, starts stay on hold and the
Gemini row says why. The unclear start stays in your history as **Not confirmed**.
If you’re already using Gemini, **Check for a running window** can clear it sooner.

Starts use the official CLI and included quota, with [credit fallback](https://antigravity.google/docs/cli/credits/)
off for the run. The scheduler checks the CLI and Google sign-in, rejects
hooks, plugins and MCP servers, and runs in an empty folder with tool access
denied. A changed sign-in requires you to review and save your schedule again.

Before each start, UsageLoop checks that:

- Windows trusts the CLI’s signature and it belongs to Google LLC.
- The version is 1.5.31 or later.
- The CLI still recognizes the settings that block credits, tools and file access.
  These checks don’t send a prompt.

If one fails, nothing is sent. The message shows what UsageLoop found and what
to do next. Scheduling checks again by itself after the CLI is updated or
reinstalled. These are the fixes you’re most likely to need:

| Message | What to do |
| --- | --- |
| This PC’s clock doesn’t match Google’s | Turn on **Set time automatically** in Windows settings. UsageLoop compares the two clocks to confirm a start. |
| CLI not found | Install it with Google’s [install guide](https://antigravity.google/docs/install/). The desktop app alone may not include it. |
| CLI is too old | Run `agy update` in a terminal. |
| Google’s signature couldn’t be confirmed | Reinstall the CLI from Google. |
| CLI no longer confirms a setting | Check for a UsageLoop update. You can still check your limits. |

Local records include reset times, rounded usage, start outcomes and a
fingerprint of the scheduling account. UsageLoop doesn’t read conversation
transcripts, copy credentials or store model replies.

## Claude subscription

UsageLoop can show the five-hour and weekly limits from your own Claude plan. This is
separate from the Claude models Google includes with Antigravity, which use
Google’s allowance.

1. Install [Claude Code](https://code.claude.com/docs/en/setup) 2.1.273 or later and sign
   in with your Claude plan. The Claude desktop app keeps its own sign-in, so you may
   need to sign in to Claude Code once as well.
2. Open **Settings → More subscriptions** and turn on **Claude subscription**.
3. For background checks, turn on **Check limits every 10 minutes**.

UsageLoop only reads your Claude limits. It can’t start Claude windows.

It runs Claude Code’s own usage report. It sends no message and uses none of
your allowance. Claude Code contacts Anthropic with the sign-in it already has.
UsageLoop never reads Claude’s sign-in files or your conversations. An API key or a
Console account has no plan limits to show.

| Message | What to do |
| --- | --- |
| Install Claude Code | Install it, then check again. The Claude desktop app alone may not include it. |
| Update Claude Code | Run `claude update` in a terminal. |
| Sign in to Claude Code | Choose **Sign in to Claude**, finish in the window that opens, then refresh. |

![Claude details with the five-hour and weekly limits](screenshots/1.7.1/claude.png)

## Interface language

UsageLoop offers **English, 简体中文, Español, Português (Brasil),
Français and 日本語** in **Settings → Language**, plus the system default.
Fully exit UsageLoop (including the tray app) and reopen it to apply a change.
Language settings do not enable automation or alter your schedule.

The four new translations are generated and have not had native-language review.
See the [multilingual quick guide](MULTILINGUAL_GUIDE.md) and
[six-language previews and validation](1.4.0-multilingual-validation.md).

See [localization development notes](LOCALIZATION.md) to contribute translations.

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

- a recent x86_64 Linux desktop with a graphical session (X11 or Wayland),
  such as Ubuntu 24.04;
- the ChatGPT desktop app in Codex mode or Codex CLI installed and already signed in.

UsageLoop finds either one on its own. It checks `$CODEX_HOME` (default
`~/.codex`) for the binary the Codex CLI manages, then follows the ChatGPT desktop
app's launcher to wherever it is installed, then falls back to `codex` on
`PATH`. The desktop app puts no `codex` on `PATH` at all, so searching `PATH`
alone would report Codex as missing on a machine that clearly has it.

Download the archive and matching checksum:

- [UsageLoop-1.8.2-linux-x86_64.tar.gz](https://github.com/benthompsondev/usageloop/releases/download/v1.8.2/UsageLoop-1.8.2-linux-x86_64.tar.gz)
- [UsageLoop-1.8.2-linux-x86_64.tar.gz.sha256](https://github.com/benthompsondev/usageloop/releases/download/v1.8.2/UsageLoop-1.8.2-linux-x86_64.tar.gz.sha256)

From the folder containing both downloads:

```bash
sha256sum -c UsageLoop-1.8.2-linux-x86_64.tar.gz.sha256
tar -xzf UsageLoop-1.8.2-linux-x86_64.tar.gz
cd UsageLoop-1.8.2-linux-x86_64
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

![UsageLoop 1.4.0 Settings on Linux showing language selection and automation controls, captured under X11/Xvfb](screenshots/1.4.0/public/settings-linux.png)

The Linux capture shows the same language and automation controls as Windows.
Further down Settings, the startup card names your desktop session. Updates use
the Linux archive instead of the Windows installer.

The 1.5.1 package was checked under X11 and headless Weston/Wayland. The per-user
upgrade from 1.4.1 kept existing settings, language and history. Tray and
desktop-alert support depends on your desktop session.

ARM64 is not built yet. Nothing in the app blocks it, it just has not been built
or tested, so there is no artifact to download.

On Debian 12, the archive fails to start because the bundled Python needs a
newer glibc. The 1.4.1 archive has the same requirement.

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

![UsageLoop dashboard with usage and schedules](screenshots/1.8.2/dashboard.png)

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

**Check for a running window** takes four read-only
Codex observations over about 30 seconds to check the reset clock and weekly
protection. It never selects a model or starts a Codex turn.

## First run

You don’t need to use Codex or a command line. UsageLoop reads your allowance
through the ChatGPT desktop app, or through Codex if you already have it. The
ChatGPT website and phone app can’t share it with UsageLoop.

1. Install the [ChatGPT desktop app](https://chatgpt.com/download) and sign in.
   Skip this if Codex is already signed in on this computer.
2. Open UsageLoop. New installs show a short setup window that checks the
   connection. You can also turn on background checks, a low-allowance alert or
   usage history there. They all start off.
3. If you’d like your five hours to start before you do, turn on **Start my first
   window each day at** and pick a time. It’s optional and off until you turn it on.
   It sets up a weekly routine with that time for every day.
4. Choose **See my usage**. If you only want to keep an eye on your allowance,
   you’re done.

### Set up scheduling

1. In Settings, choose **Continuous**, **Once each day**, or **Weekly routine**,
   then turn on **Keep my 5-hour windows ready**. Weekly routine gives each day
   its own first-start time: set the
   weekday and weekend times, then check the **Next routine** card before you
   leave.
2. A daily or weekly schedule makes its first start at the time you chose.
   **Continuous** follows a window, so it needs one to begin with. Use Codex, or
   confirm **Start a window now…** in the Codex **…** menu to send a real request
   right away.
3. Open [**Schedule status**](#check-that-a-schedule-is-ready) to see when the next
   start is and whether this PC is ready for it.
4. Leave UsageLoop in the tray. Automation and start at sign-in stay off until
   you enable them. The first time a scheduled start works, UsageLoop tells you.

Windows startup runs UsageLoop in your signed-in desktop session. If the PC
sleeps, powers off, or you sign out, no start runs during that time. When
UsageLoop runs again, it checks the current schedule and safety gates. It does
not install a Windows service or store your Windows password.

Windows has its own switch for each startup app, in Settings under **Apps > Startup** and
in Task Manager under **Startup apps**. If UsageLoop is turned off there, it won’t open
when you sign in, even with **Start UsageLoop with Windows** turned on. UsageLoop tells
you when that’s the case, and restarts, updates and repairs leave your choice alone. Only
you can turn it back on, in Windows. If UsageLoop can’t read that switch, it says so instead
of guessing.

Update checks contact GitHub only after a button click and never affect quota.

### Try it on your next workday

After you [set up scheduling](#set-up-scheduling), let your chosen routine reach its next
scheduled start with UsageLoop running and your computer awake and signed in.
Then open **Start history** to check what happened. An active window or a safety
check can prevent a new start; an empty history does not prove a start failed.

[Tell me how it went](https://github.com/benthompsondev/usageloop/issues/new?template=setup_feedback.yml):
did setup make sense, and did the reset timing fit your day? Successful setups
are useful feedback too. There is no need to send an extra request just to test
it. Feedback is public, so leave out account details and private conversations.

## Privacy and trust

Codex handles its own sign-in and quota requests. UsageLoop launches the
installed `codex app-server` locally, but it does not:

- open your sign-in files or store credentials or your email;
- call private ChatGPT endpoints such as WHAM;
- scrape the Codex or ChatGPT UI;
- record prompts, model responses, conversations, or thread contents;
- send telemetry;
- require an API key or administrator rights.

Safe local history contains only timestamps, window duration, usage, reset
times, classifier evidence, attempt states, and sanitized error categories.
Automation and start at sign-in are both off on a new install. While automation
is off, UsageLoop sends no window-start request.

The usage monitor keeps readings in memory unless you turn on **Keep usage
history on this PC**. Then it saves the time, percentage and reset time of each
check for 90 days. To keep accounts apart, each check also gets a one-way code
made from your account ID and a random key stored on your PC. The account ID
itself isn’t saved. If you turn on alerts, UsageLoop saves only local
deduplication hashes and expiry timestamps in the app's state directory.
It does not save raw reset IDs or token activity.

The source is public, releases include SHA-256 checksums, and the Windows and
Linux test and packaging workflow is visible in [GitHub Actions](https://github.com/benthompsondev/usageloop/actions/workflows/verify.yml).
The installer is still unsigned, so the checksum and public build process are
useful verification signals, not a substitute for a trusted code-signing
identity.

Suspected vulnerabilities can be reported privately through the
[security policy](../SECURITY.md).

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
same local app-server. UsageLoop prefers **GPT-6 Luna**, then **GPT-5.6 Luna**.
Once Codex retires both, it uses the newest Luna after them. It uses the lowest reasoning effort that the
installed Codex catalog supports, with standard service instead of Fast mode.
The request asks for only “OK” and no tool use.

Luna is OpenAI’s fast and affordable line. The model must be visible, support
text, and have no retirement/upgrade hint. If no Luna is usable, UsageLoop sends
nothing. It never falls back to Astra, Terra or Sol, even when Codex recommends one
as the default. A request that may have been sent is never retried with another
model.

**Start history** shows the saved model and reasoning for each attempt.
`sentinel doctor` previews the live selection without sending a model request.
Codex controls usage accounting; a short prompt or lightweight model is not a
promise of a particular percentage. Success still requires fresh rate-limit
observations showing a new fixed reset in the same five-hour bucket after a
short settling pause.

If a request may have been sent, UsageLoop sends nothing more until any window it
opened must be over. Then fresh readings decide whether the next start is safe.

## Get help and share feedback

Start with **Schedule status** on the Dashboard. It names what’s stopping a
schedule and puts the fix next to it.

After an outage or a sign-out, UsageLoop keeps making a read-only check, at most once
an hour while a start is due. Once you’re back online or signed in, the schedule
carries on by itself. To check sooner, use **Check for a running window**.
**Recheck Codex compatibility** is under **Settings → Codex connection → Technical
details**. It reads usage and supported models without sending a model request or
changing your routine.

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
python -m venv .venv
.venv/bin/python -m pip install --require-hashes -r packaging/requirements.txt
.venv/bin/python -m pip install --editable . --no-deps --no-build-isolation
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

See [PROJECT_SPEC.md](../PROJECT_SPEC.md) for the behavioral contract,
[docs/RELEASING.md](RELEASING.md) for the release checklist,
[docs/MAINTENANCE.md](MAINTENANCE.md) for what can break and how to fix it, and
[docs/LINUX_HANDOFF.md](LINUX_HANDOFF.md) for where the Linux build stands
and what is still unverified.

</details>
