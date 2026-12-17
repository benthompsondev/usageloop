# Claude integration: working record

Last updated December 16, 2026. Version 1.7.1 ships Claude tracking only. Scheduled Claude
starts are in the code but switched off, and nothing in the app offers them.

## Where it stands

| Part | State |
| --- | --- |
| Five-hour and weekly limits, plan name, reset countdowns | Built and read live from a Pro plan on Claude Code 2.1.348 |
| Dashboard, details, mini view, tray, Refresh all, ten-minute checks, low alerts | Built and tested |
| Finding Claude Code, sign-in help, API-account and account-change handling | Built and tested |
| Manual start, daily, weekly and continuous schedules, pause, history | Switched off. Tested against a simulated Claude Code. No scheduled start has been confirmed live |

## What was observed

- `claude -p "/usage" --output-format stream-json --verbose --safe-mode
  --no-session-persistence --tools "" --strict-mcp-config` returns the plan limits with
  no turns and no cost, in about two seconds. Look for `usage_report`, then
  `rate_limits.limits[]` with `kind`, `percent` and `resets_at`.
- Signed out, the same command exits 0 with no limits. `claude auth status --json`
  exits 1 with `loggedIn: false`.
- A real message reports `unifiedWindows.five_hour.resetsAt` and `isUsingOverage`, so a
  start can be confirmed and paid usage can be spotted.
- **Claude doesn’t renew a window by itself.** Twenty seconds after a reset, the
  report showed 0% used and no reset time. A window opened two minutes later, from
  ordinary use.
- **A window ends five hours after it starts, counted from the ten-minute mark before.**
  One opened at 6:42 PM and was set to reset at 11:40 PM.
- From Git Bash, set `MSYS_NO_PATHCONV=1`. Otherwise `/usage` becomes a file path and is
  sent as a message.

## Still open

1. **A scheduled message opening a window.** Ordinary use opened the window above. Nobody
   has yet watched a scripted message do it with no other Claude use nearby.
   `tools/claude-window-experiment/window_test.py run 2` does that. It waits for a reset and
   sends one short Haiku message only if no window opens within about five minutes.
   Run one copy at a time.
2. **Anthropic’s terms.** See below. This is Ben’s decision.

Both need an answer before starts ship. `ClaudeControls.offered` is the switch. While it’s
`False` there is no Claude schedule row, Settings button or start history, and the scheduler won’t
run even if a saved schedule exists. `test_claude_is_read_only` covers that. The last version
with the controls showing is on the `claude/claude-window-starts` branch.

When turning it on, also update the About page, release notes, guide and screenshots, which
now say only Codex and Gemini have schedules.

## How a start works

- Free read first. Stop if a window is running or the week is used up.
- Write down the attempt, then send one Haiku message with no tools. Confirm the new reset
  from the reply and another free read.
- Never send again within five hours of a message that might have gone through.
- Tie the schedule to a one-way hash of the signed-in account. Pause if that changes.
- Remove `ANTHROPIC_*` and provider variables before launching. Accept only plan sign-ins.
- Turn the schedule off if Claude ever reports paid extra usage.
- Check for features, not exact versions. Never read Claude’s sign-in files. Claude Code
  handles its own sign-in.

Starts are Windows only because that is where the publisher signature can be checked.

## The terms question

Anthropic’s [legal page](https://code.claude.com/docs/en/legal-and-compliance) says
third-party developers may not route requests through Free, Pro, Max or Ultra
credentials on behalf of their users. It also says this doesn’t stop someone signing in to
the unmodified Claude Code with their own plan. UsageLoop starting a person’s own Claude
Code falls between the two. Reading usage raises much less of a question than sending
scheduled messages.

The same page limits use of Anthropic’s logos, so the Claude and ChatGPT cards use neutral icons.

## The preview build

`scripts/build-preview.ps1` makes `UsageLoop Preview.exe`, with its own data folder, startup
entry and single-instance lock. It never starts a Codex or Gemini window, because
an installed copy may hold the same schedule. `tests/test_preview_build.py` covers this.

Earlier work is on the `claude-provider` branch: `docs/CLAUDE_PROVIDER_FEASIBILITY.md`
and `docs/CLAUDE_ANCHORING_EXPERIMENT.md`.
