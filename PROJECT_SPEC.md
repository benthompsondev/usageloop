# UsageLoop for Codex: product contract

## Outcome

Give a normal Windows user one understandable control: **Keep my 5-hour
windows ready**. The app shows the current five-hour clock, reset time,
five-hour usage, weekly safety, schedule, and last action without terminal
setup.

## Schedule semantics

- **Continuous** makes the existing guarded rollover eligible after the last
  verified reset plus its safety buffer.
- **Daily start time** makes it eligible at the first selected local time after
  that same boundary. It never starts early. A missed time remains due after
  sleep or restart, while a selected time that occurred during an active window
  rolls to the next day.
- Daylight-saving gaps normalize forward to a real local time. Repeated local
  times use one stable first occurrence.
- Scheduling never bypasses observation, weekly protection, atomic reservation,
  ambiguous-outcome guards, or post-trigger reset verification.

## Runtime flow

Temporary pause is available for Weekly routine and Once each day. It captures
tomorrow's configured local first-start timestamp using the existing DST rules.
The saved timestamp survives restart and is not recalculated after schedule
edits. While active, it gates desktop automation before provider operations.
Expiry only removes that gate; the normal scheduler and all provider guards
still decide what can run. Resume clears the pause without enabling automation.
Turning automation off clears the pause and stays off. An in-flight operation
must finish before the UI can accept a new pause.

Dashboard and tray show the same saved resume timestamp. Last automatic start
comes from existing rollover reservation/outcome history, not observation time.
Manual Sync and explicit first-window bootstrap do not advance it.

```text
local app-server observation
  -> eligibility and weekly checks
  -> atomic attempt reservation
  -> dynamic model selection
  -> ephemeral thread/start + turn/start
  -> bounded outcome handling
  -> 10-second settling pause
  -> authoritative post-trigger observation
  -> persisted verified or guarded state
```

## Consumer states

- `CLOCK RUNNING`
- `STARTING NEXT WINDOW`
- `WAITING` for the saved start or overnight pause
- `RECONNECTING` through read-only compatibility checks
- `WEEKLY PROTECTED` when the weekly guard blocks a start
- `AUTOMATION OFF`
- `NEEDS ATTENTION`

## Safety contract

- Four observations spanning at least 30 seconds are required for a
  quota-consuming desktop decision.
- A rollover uses the previously verified absolute reset plus a 60-second
  buffer. Bootstrap is explicit and uses a one-full-window cooldown.
- The official approximately seven-day Codex window must be unique and below
  99% used.
- Reservation and duplicate checks are cross-process and restart safe.
- Definite pre-submit failures may recover. Possibly submitted or ambiguous
  outcomes are permanently guarded for that opportunity.
- Turn lifecycle events are diagnostic. Only a newly anchored fixed reset is
  success, in the same five-hour bucket after the send.
- Temporary transport and quota-read failures get spaced read-only compatibility
  retries within a one-hour episode. If recovery stops, a later due schedule
  slot can get one read-only recheck. Continuous mode uses five-hour slots
  counted from the last due boundary for these checks, Daily uses its selected
  time, and Weekly uses its saved routine and overnight pause. Missed slots are
  coalesced. These slots do not establish a reset or permission to send.
- Automation off and an active pause block these rechecks. Unknown send outcomes
  and terminal compatibility failures still require explicit attention.
- An explicit denial of ordinary usage or a reached spend control blocks starts.
  An unavailable field does not clear a previously recorded denial.
- Automation off performs no compatibility probe, quota read, or trigger.
- Manual Sync is explicitly user-started, collects four read-only rate-limit
  observations, and never discovers models or starts a thread or turn.

## App and packaging

PySide6 provides the desktop window and tray. Background workers keep provider
work off the UI thread. PyInstaller builds a windowed onedir app and Inno Setup
builds a per-user installer. GitHub Release update checks are manual and
checksum-gated. Version and package names come from `sentinel.product`.

## Read-only monitoring

Usage Snapshot uses a separate one-read monitor path for quota and an on-demand
read of Codex's aggregate token activity. The scheduler continues to make
its own multi-observation checks. Monitor reads do not add scheduler evidence,
confirm starts, or consume resets. Background refresh and alerts default off.

The monitor shows banked reset details only when reported, labels elapsed
reset estimates and older readings, and replaces account data on each success.
It does not persist quota snapshots, token history or raw reset IDs. For
desktop alerts, a bounded local file holds deduplication hashes with expiry
timestamps. If that file cannot be saved, the app skips the alert.

The manual connection check uses the same local App Server handshake and one
allowance read. It reports a fixed status and next action, separate from
scheduling compatibility, without recording quota, model or session data.
The test alert only sends through the existing desktop notification path.

## Out of scope

Other providers, UI scraping, private APIs, credential reads, keepalives,
redemption of banked resets, paid resets, telemetry, Windows services, Windows Task Scheduler jobs, silent
updates, admin requirements, and global PATH changes.

## Current proof boundary

The observer, app-server trigger transport, and live anchoring behavior have
each been proven on Windows. A packaged build has completed a genuine unattended rollover:
it observed an unanchored window, reserved once, sent the guarded app-server
turn, and verified a new fixed reset. The [1.3.4 acceptance record](docs/1.3.4-validation.md)
also documents one natural Linux rollover on September 5, 2026. That is historical
evidence for 1.3.4, not fresh acceptance of each later Linux build.

The implemented model policy prefers GPT-6 Luna, then GPT-5.6 Luna, intersected
with the runtime's supported catalog and reasoning settings. The old statement
that GPT-6 Luna could not yet be selected was stale. This community update does
not change that policy or establish new live model acceptance. Current candidate
checks and the remaining platform gates are recorded in
[the community release review](docs/community-release-review.md).
