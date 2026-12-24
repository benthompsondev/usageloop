# Claude integration: working record

Last updated December 19, 2026. Version 1.7.2 ships Claude tracking only. Scheduled Claude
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
- **The report can’t say whether credits are switched on.** See [Paid credits](#paid-credits).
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

None of them mention a message sent only to start a window.

Looked at again on December 17, 2026, with no plan to ask Anthropic:

- **What has been enforced is other programs using plan sign-ins.** Tools that took the sign-in
  token out of Claude Code and used it themselves. Anthropic started refusing those tokens outside
  Claude Code in January 2026 and spelled the rule out in February
  ([The Register](https://www.theregister.com/software/2026/02/20/anthropic-clarifies-ban-on-third-party-tool-access-to-claude/5014546)).
  UsageLoop never touches a token. It runs the person's own Claude Code.
- **Other tools already do this.** At least five open-source projects start windows by running the
  local `claude` on a timer: [CCAutoRenew](https://github.com/Utakata/CCAutoRenew),
  [cwarm](https://pypi.org/project/cwarm/), [quota-beat](https://github.com/yesongh/quota-beat),
  [unsnooze](https://github.com/saaranshM/unsnooze) and
  [claude-warmup](https://github.com/vdsmon/claude-warmup). None of their pages or issues mention a
  ban or a warning, and no Anthropic reply about them turned up. They're small, so that's weak
  evidence, and existing isn't permission.
- **Reported suspensions came from heavy automated use**, such as a script spawning `claude -p` over
  and over, not from one message per window. Those are single reports, not rulings.
- **Anthropic's stated worries** when it added weekly limits in July 2025 were Claude Code running
  around the clock and accounts being shared or resold
  ([TechCrunch](https://techcrunch.com/2025/07/28/anthropic-unveils-new-rate-limits-to-curb-claude-code-power-users/)).
  One message every five hours is neither, and the weekly limit still caps the total.
- **How `claude -p` counts can change.** Anthropic announced moving it off plan limits onto separate
  credit, then paused that. If it comes back, a start might not open a window at all, or might be
  billed differently. The project switch below is for that.
- **The developer line on the legal page matters most.** Products or services that interact with
  Claude should use API keys. The person turns starts on themselves and signs in through
  Anthropic, but UsageLoop is still the product sending the message. Opting in helps. It doesn't
  turn a rule for developers into a choice for users.

So:

- **Someone's own use:** scripting their own Claude Code is documented, and one message per window
  is ordinary use by any reading. The open part is the purpose. That's a reasonable personal call.
- **Offering it in UsageLoop:** not clearly allowed, and the developer line leans against it. If
  that reading is wrong, users' accounts pay for it, not UsageLoop. It stays off in public builds.
- **API keys** don't touch plan windows, so they can't do this job.

## Paid credits

Two fields, and they answer different questions. Both are in Anthropic’s
[Agent SDK reference](https://code.claude.com/docs/en/agent-sdk/typescript).

| Field | Where | Documented meaning |
| --- | --- | --- |
| `usage_report.rate_limits.extra_usage.is_enabled` | Free `/usage` read | false “while usage credits can’t pay for requests” |
| `rate_limit_info.overageEnabled` | Reply to a message, only on a warning near a limit | whether the account “has usage credits turned on” |

So `is_enabled: false` covers both switched off and switched on with nothing left. A real account
with credits on, a monthly cap and no balance gave `is_enabled: false` in the report and
`overageEnabled: true` with `out_of_credits` in a reply. Nothing free tells the two apart before a
message is sent.

[Usage credits](https://support.claude.com/en/articles/12429409-extra-usage-for-paid-claude-plans) can
also auto-reload: buy more when the balance drops below a threshold. So “empty” isn’t a stable
state, and `--max-budget-usd` doesn’t help: it’s checked against Claude Code’s own token estimate,
which the same reference says “is not what your plan bills”.

What UsageLoop does:

- No start unless the report says credits can’t pay, the five-hour meter is empty and at least 5%
  of the week is left. Anthropic’s article says credits only pay once an included limit is fully
  used, so under its published rule a start can’t be charged.
- If a reply says credits are switched on, the schedule pauses until the person resumes it.
- If a reply says a message was billed, the schedule turns off.
- A `credits_required` stop counts as nothing sent.

What it can’t promise: if Anthropic billed tool messages to credits while plan allowance is left,
and credits were switched on and funded, one message could be charged before the schedule stopped.
`tests/test_claude_scheduling.py` covers that case. Only switching credits off removes it.

## Claude’s own scheduling

Checked against Anthropic’s docs on December 17, 2026: [cloud tasks](https://code.claude.com/docs/en/routines),
[Desktop tasks](https://code.claude.com/docs/en/desktop-scheduled-tasks) and
[`/loop`](https://code.claude.com/docs/en/scheduled-tasks). Nothing here was tried live.

| | Cloud task | Desktop task | `/loop` |
| --- | --- | --- | --- |
| Runs on | Anthropic’s cloud, PC can be off | This PC, app open and awake | An open session |
| Schedule | Presets or cron, hourly at most | Presets or cron, hourly at most in the form | Down to a minute |
| Started from outside | Yes: an API trigger with a per-task token | No documented way | No |
| Plan usage | “The same way interactive sessions do” | Same | Same |
| Past a limit with credits on | Keeps running on metered overage | Same | Same |

Findings:

- **Every run is a full Claude Code session.** It does the task’s work with the task’s model. Nothing
  native can check for a running window first and skip the run without using Claude.
- **A fixed schedule can keep windows rolling.** Runs five hours apart, such as `7,12,17,22` local,
  land at or just after each reset, because windows start on a ten-minute mark and Desktop runs a
  task at the same small offset every time. It can’t react to a window someone opened early.
- **The API trigger is the only adaptive route Anthropic documents.** The person creates a cloud task
  at claude.ai/code/routines with work they actually want done, generates its token, and pastes
  it into UsageLoop. UsageLoop reads limits for free and fires the task only when no window is
  running. The docs name “internal tools” as a use. It’s a research preview behind an
  experimental beta header, limited to 30 fires an hour per task, and the token would need
  storing with Windows’ own encryption.
- **UsageLoop can’t manage Desktop tasks.** Schedules change in the app or by asking Claude. Only
  the prompt is a file on disk.
- **None of this settles the purpose question.** Native scheduling is supported for doing work. A
  task whose only job is starting a window has the same open question as UsageLoop’s own message.
- **The closest supported version is a Desktop task the person makes.** UsageLoop could suggest the
  times from their own resets, give them a short prompt to paste, and then show whether each window
  started when planned. Claude does the sending, on Claude's own scheduler. It can't react to a
  window someone opened early, and each run is a full session, but it gets most of the value with
  nothing sent by UsageLoop.

## Help for tracking alone

The stale-report fix is on `main` (PR 29), so the released Claude card gets it without starts. A
`/usage` report that says it couldn't refresh, is showing last-known usage or is rate limited now
counts as a missed check: the card keeps the last real reading with its own time. This branch
merged `main` after that, so there's one copy of the check here.

## Before starts can ship

Where it stands on December 17, 2026: parked. The maintainer decided not to ask Anthropic, so
nothing here waits on a reply. Public builds keep starts off. No more live starts, no cloud-task
version and no account changes for now.

Starts are switched off in two places:

- **`ClaudeControls.offered`**, in the build. While it’s `False` there is no Claude schedule row,
  Settings button or start history, and the scheduler won’t run even if a saved schedule exists.
- **`switches.json`** at the root of this repo, for every copy at once. Right before a start would
  go out, and only then, UsageLoop reads it from GitHub. Anything but `"claude_starts": true` sends
  nothing: `false`, a missing file or a broken one. If GitHub doesn't answer (it's down, offline,
  behind a proxy or rate limiting) it sends nothing, says so, and tries again in 15 minutes. A
  change on `main` reaches every copy within minutes, with no release. It says `false` today.

Turning starts on also asks once more: what Anthropic hasn't said, that the switch exists, and to
keep usage credits off. Saying no leaves the schedule off.

What would change the answer for public builds:

1. **Something from Anthropic that covers it.** A docs or terms change about tools running someone's
   own Claude Code on a schedule, a reply on
   [anthropics/claude-code#35744](https://github.com/anthropics/claude-code/issues/35744), which asks
   for a way to start windows early, or Claude adding a start time itself, which would make this
   unnecessary.
2. **One supervised live start by the packaged app.** Steps are below.
3. **Billing.** UsageLoop can't tell credits that are off from credits that are on but empty, so the
   prompt asks people to keep credits off. That's a request, not a guarantee. A supported way to
   read the setting, or Anthropic saying plan messages never touch credits while allowance is
   left, would close it.
4. **`switches.json` set to true, CI green, then the maintainer’s release approval.**

When turning it on, also update the About page, release notes, guide, website and screenshots,
which say only Codex and Gemini have schedules.

## The preview build

`scripts/build-preview.ps1` makes `UsageLoop Preview.exe`, with its own data folder, startup entry
and single-instance lock. It never starts a Codex or Gemini window, because an installed copy may
hold the same schedule. Claude schedules do work in it, and are off until someone saves one.

Anthropic limits use of its logos, so the Claude and ChatGPT cards use neutral icons.

### The simulation

`UsageLoop Preview.exe --simulate` opens the whole dashboard against pretend services, with time
60 times faster, so five hours pass in five minutes. Claude’s real scheduler, history and screens
run against a pretend Claude that follows the measured rules. Codex and Gemini show pretend
usage, and their starts stay held as in the normal preview. Nothing runs a program or goes online,
and it saves to a temporary folder that goes away on exit. A small panel can change the speed,
skip an hour, use Claude by hand, go offline, make the next start go unanswered or get turned
away, or turn the project switch off and on. `tests/test_simulation.py` runs a continuous schedule
through it, then turns the switch off and checks that no more starts go out.

### The live start test

One message at most. Only run it once someone has decided the terms question for their own account.
`switches.json` on `main` has to say true first. Public builds ignore it while `offered` is `False`.

1. Wait for a five-hour window to end. From that reset until the test is over, don’t use Claude
   anywhere: no Claude Code, desktop, web or phone, and no scheduled tasks.
2. Before the reset, open the preview, turn Claude on, and save a **Once each day** schedule for ten
   minutes after the reset. Read the prompt that asks before starts turn on, and answer Yes.
3. Leave it alone for three minutes after that time. The row should show tomorrow’s start, and
   History should show a confirmed start.
4. The card should show a reset five hours after the ten-minute mark the start fell in. Ten minutes
   after a 2:00 reset, that’s 7:10.
5. Turn the schedule off and close the preview.

It failed if the window opened before the start time, if History has more than one Claude start, or
if the row says it needs attention. Leaving a **Continuous** schedule on through the next reset
tests a rollover the same way, with one more message.
