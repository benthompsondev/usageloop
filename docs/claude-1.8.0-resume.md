# Claude window scheduling: resume notes

Paused December 16, 2026. Nothing is built yet. Work continues on
`claude/usageloop-1.8.0`, branched from the v1.7.0 release commit. Do not
release 1.8.0 until Ben has reviewed a working preview.

## Verified on Claude Code 2.1.348, Pro plan

- `claude -p "/usage" --output-format stream-json --verbose --safe-mode
  --no-session-persistence --tools "" --strict-mcp-config` returns the plan's
  limits for free: 0 turns, $0, about 1.6 seconds. Look for `usage_report`, then
  `rate_limits.limits[]` with `kind` (`session`, `weekly_all`, `weekly_scoped`),
  `percent` and `resets_at`. It is documented as `SDKUsageReport` (Agent SDK
  0.3.273 or later). `resets_at` can be null, and `rate_limits` is null when the
  plan can't be read.
- Signed out, the same command exits 0 with no plan limits. `claude auth status
  --json` exits 1 and reports `loggedIn: false`.
- The desktop app and the command line reported the same five-hour window: 77%
  used and the same reset.
- A real request emits `rate_limit_event`. It carries
  `unifiedWindows.five_hour.resetsAt` and `isUsingOverage`, so a start can be
  confirmed and checked for paid usage.
- Reset times moved by under a second between reads. The one window observed
  ended on a ten-minute mark, not on the hour.
- From Git Bash, set `MSYS_NO_PATHCONV=1`. Otherwise `/usage` becomes a file path
  and is sent as a prompt.

## Not proven yet

- Whether a small request after a reset opens a new five-hour window, and what
  the `session` row looks like when no window is running.
- Whether Claude renews a window without activity.
- Whether someone with only the desktop app can do this. The app keeps its own
  sign-in, so they probably need Claude Code installed and signed in once.

`tools/claude-window-experiment/window_test.py run 2` answers the first two. It
makes free reads around the next reset, then sends one short Haiku message only
if no window opened within about five minutes. Any other Claude use at the reset
spoils that cycle.

## Design

- Off by default. Track usage, then schedule as a separate choice.
- Reuse `AgySchedule` for the daily, weekly and continuous decisions, and
  `SafeHistory` for attempts. Pass titles into `ScheduleDialog` so both providers
  can share it.
- One reader serves the dashboard, mini view, tray and scheduler. No sampling is
  needed, because the report gives a real reset time instead of a moving one.
- A start: free read, stop if a window is running or weekly is used up, reserve
  the attempt, send one Haiku request with no tools, then confirm the new reset
  from the stream and another free read. Never resend within five hours of a
  possible send.
- With a schedule on and no known window, a free read every 15 minutes picks up
  windows the person opened themselves.
- Bind the schedule to a one-way hash from `claude auth status`. Pause it if the
  account changes.
- Remove `ANTHROPIC_*` and provider variables before launching, keep
  `CLAUDE_CONFIG_DIR`, and require `apiKeySource` to be `none`. Pause if
  `isUsingOverage` is ever true.
- Check for features, not exact versions. Never read Claude's sign-in files, and
  send people to Claude Code itself to sign in.

## Decision for Ben before any release

Anthropic's [legal page](https://code.claude.com/docs/en/legal-and-compliance)
says third-party developers may not route requests through Free, Pro, Max or Ultra
credentials on behalf of their users. It also says this doesn't stop someone
signing in to the unmodified Claude Code with their own plan. UsageLoop starting a
person's own Claude Code falls between the two. Reading usage carries less of this
question than sending scheduled requests.

Claude's desktop scheduled tasks can already send a message at a set time while
the app is open and the computer is awake. They don't follow a moving reset.

Earlier work is on the `claude-provider` branch: `docs/CLAUDE_PROVIDER_FEASIBILITY.md`
and `docs/CLAUDE_ANCHORING_EXPERIMENT.md`.
