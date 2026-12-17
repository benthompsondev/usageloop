# Claude integration: working record

Last updated December 17, 2026. Version 1.7.1 ships Claude tracking only. Scheduled Claude
starts are in the code but switched off, and nothing in a released app offers them.

## Where it stands

| Part | State |
| --- | --- |
| Five-hour and weekly limits, plan name, reset countdowns | Released in 1.7.1 |
| Manual start, daily, weekly and continuous schedules, pause, history | Built, hardened and tested against a simulated service. Switched off in released builds |
| A scripted message opening a window | Seen live once |
| The packaged app reading a real window at its start time | Seen live. It found the window, sent nothing and moved on to the next day |
| The packaged app opening a window by itself | Not run live |
| Permission to offer starts to other people | Not established. See the terms section |

## What was observed

Claude Code 2.1.348 on a Pro plan. The timings are in `tests/data/claude-window-observed.json`, with
dates and hours shifted.

- **Reading limits is free.** `claude -p "/usage"` with the flags in `claude_cli.SESSION` returns
  the plan limits with no turns and no cost. Look for `usage_report.rate_limits.limits[]`.
- **Claude doesn’t renew a window by itself.** Five minutes after a reset the report still showed
  0% used and no reset time.
- **One scripted Haiku message opened a window.** It went out 5 minutes and 5 seconds after the old
  reset. The reply gave a new reset 4 hours and 55 minutes later. No other local Claude Code
  session was active, and the reply said no paid usage was used.
- **The free report lags.** It still showed no window five seconds after the message and had
  caught up by 66 seconds. The reply is right straight away.
- **Windows are counted from a ten-minute mark, not from the last reset.** First messages at about
  :42, at :45:05 and at :03:22 past the hour gave resets five hours after :40, :40 and :00. The
  third came more than two hours after the last reset, so a window counted from that reset would
  have ended over two hours sooner. A 20-minute mark also fits all three, so the code never works
  out a reset. It only uses the ones Claude reports.
- **The report’s `extra_usage.is_enabled: false` isn’t proof that credits are switched off.** A start
  reply can say credits are on but empty while the report says `false`.
- From Git Bash, set `MSYS_NO_PATHCONV=1`. Otherwise `/usage` becomes a file path and is sent
  as a message.

Anthropic’s help page says the five-hour period
[starts with your first message](https://support.claude.com/en/articles/11647753-how-do-usage-and-length-limits-work).
It doesn’t mention the rounding.

## How a start works

1. Free read. Only an empty five-hour meter allows a start. A window, a reset that has just
   passed, less than 5% of the week left, or a clock that disagrees with Claude’s all mean wait.
2. Stop if paid usage credits are on, or if the report doesn’t say.
3. Check Anthropic’s signature on `claude.exe` (Windows only, which is why starts are).
4. Write down the attempt, then send one Haiku message: no tools, hooks, plugins, MCP servers or
   project files, an empty folder, one turn, a one-cent ceiling, no retries, and Haiku as its own
   fallback so a person’s settings can’t swap in a bigger model.
5. Take the window from the reply. Keep the shared lock for up to three minutes until the free
   report agrees, so a second copy of UsageLoop can’t act on an old report.

What can go wrong, and what happens:

| Case | Result |
| --- | --- |
| Windows never ran the program, or Claude refused with 401, 403, 404, 413, 429 or 529 | Nothing was sent or used. Can try later, three refusals at most in five hours |
| Timeout, crash, power cut, server error or an odd reply | May have been accepted. Held until the window it could have opened is over |
| Empty report within ten minutes of a confirmed window | Ignored |
| Claude bills the message as paid usage, or another model answers | Schedule turned off |
| Offline, signed out or another account | Held. Carries on after a good read from the same account |

A message someone sends by hand in the same minute can’t be seen yet. The start then lands in
the window they just opened. That wastes one small message and never opens a second window.

Tests: `tests/test_claude_scheduling.py` drives the real scheduler against `tests/claude_world.py`,
a pretend service built from the timings above that keeps its own ledger. It covers 30 days of
rolling windows, both clock changes, travel, sleep, restarts, outages, account changes, the
weekly limit and two copies at once.

## The terms question

Read on December 17, 2026.

- [Consumer terms](https://www.anthropic.com/legal/consumer-terms), section 3: no access “through
  automated or non-human means” except with an API key or where Anthropic explicitly permits it.
- Explicitly documented: [`claude -p`](https://code.claude.com/docs/en/headless) for scripts, which
  [still draws from plan limits](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan),
  and Claude’s own [scheduled tasks](https://code.claude.com/docs/en/routines), which draw on the
  plan “the same way interactive sessions do”.
- [Claude Code legal page](https://code.claude.com/docs/en/legal-and-compliance): plan sign-ins are for
  “ordinary use” of Claude Code. Third-party developers may not route requests through plan
  credentials on behalf of their users. It doesn’t stop someone signing in to the unmodified
  program. Running Claude Code inside a product needs the Commercial Terms.
- [Login article](https://support.claude.com/en/articles/13189465-log-in-to-your-claude-account): anyone
  building a tool for others should use API keys or linked billing, and tools that “route
  third-party traffic against subscription limits” are prohibited.

None of them mention a message sent only to start a window. So:

- **Someone’s own use:** scripting their own Claude Code is documented. Doing it only to start a
  window isn’t addressed either way.
- **Offering it in UsageLoop:** not permitted as far as these pages show, and the login article
  leans against it. It stays off until Anthropic says yes.
- **API keys** don’t touch plan windows, so they can’t do this job.

Several [open-source warm-up tools](https://github.com/vdsmon/claude-warmup) do the same thing. That
isn’t permission, and no official reply about them turned up.

## The strongest supported alternative

Claude’s own scheduler. Claude Desktop and the cloud both run scheduled tasks on the plan. One
daily task with useful work in it, such as a morning summary, opens the first window. A cron
schedule five hours apart, such as `0 7,12,17,22 * * *`, keeps them rolling, because each task
always runs at the same small offset. UsageLoop would plan the times and track the windows, and
Claude would send its own messages. It follows the clock and can’t react to a window that opened
early. Cloud tasks run with the PC off. This hasn’t been tried live.

## Before starts can ship

1. A yes from Anthropic for this exact design.
2. One live start by the packaged app. Steps are below.
3. The maintainer’s release approval.

`ClaudeControls.offered` is the switch. While it’s `False` there is no Claude schedule row,
Settings button or start history, and the scheduler won’t run even if a saved schedule exists.
When turning it on, also update the About page, release notes, guide, website and screenshots,
which say only Codex and Gemini have schedules.

## The preview build

`scripts/build-preview.ps1` makes `UsageLoop Preview.exe`, with its own data folder, startup entry
and single-instance lock. It never starts a Codex or Gemini window, because an installed copy may
hold the same schedule. Claude schedules do work in it, and are off until someone saves one.

Anthropic limits use of its logos, so the Claude and ChatGPT cards use neutral icons.

### The live start test

One message at most. Only run it once someone has decided the terms question for their own account.

1. Wait for a five-hour window to end. From that reset until the test is over, don’t use Claude
   anywhere: no Claude Code, desktop, web or phone, and no scheduled tasks.
2. Before the reset, open the preview, turn Claude on, and save a **Once each day** schedule for ten
   minutes after the reset.
3. Leave it alone for three minutes after that time. The row should show tomorrow’s start, and
   History should show a confirmed start.
4. The card should show a reset five hours after the ten-minute mark the start fell in. Ten minutes
   after a 2:00 reset, that’s 7:10.
5. Turn the schedule off and close the preview.

It failed if the window opened before the start time, if History has more than one Claude start, or
if the row says it needs attention. Leaving a **Continuous** schedule on through the next reset
tests a rollover the same way, with one more message.
