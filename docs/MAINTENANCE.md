# Maintaining UsageLoop

I wrote this for the day I come back after a few months, or for someone helping out
who has never opened the repo. It covers what can break while nobody is watching, how
to tell, and how to get a small fix out safely.

- [Coming back after a break](#coming-back-after-a-break)
- [What can break by itself](#what-can-break-by-itself)
- [When the weekly check fails](#when-the-weekly-check-fails)
- [Work out a bug report](#work-out-a-bug-report)
- [Publish a small fix](#publish-a-small-fix)
- [Update Python and packages](#update-python-and-packages)
- [Rules that should outlive any rewrite](#rules-that-should-outlive-any-rewrite)
- [Left out on purpose](#left-out-on-purpose)

## Coming back after a break

This takes about ten minutes and changes nothing.

1. Open [Actions](https://github.com/benthompsondev/usageloop/actions) and look at the last
   **Check provider updates** run. GitHub pauses scheduled workflows after 60 days
   without activity in the repo. If it's paused, turn it back on and choose **Run workflow**.
2. Read the open issues, newest first. Several similar reports in one week usually mean a
   provider changed something.
3. Open UsageLoop on your own PC. **Schedule status** on the Dashboard should say what
   starts next. **Start history** shows how the recent ones went.
4. Set up the repo and run the tests before you change anything:

   ```powershell
   git pull
   pwsh -NoProfile -File .\scripts\setup.ps1
   pwsh -NoProfile -File .\scripts\verify.ps1
   ```

   If they fail on an untouched checkout, it's the machine or a date in a test. Sort
   that out first.

## What can break by itself

UsageLoop has no server and no account of its own. It depends on programs other people
update. When something looks wrong it's built to stop and say so, and to carry on by itself
once things are back to normal.

| What changes | What people see | What UsageLoop does meanwhile | Where to fix it |
| --- | --- | --- | --- |
| Codex changes how its app-server answers | **Check connection** fails, starts pause | Sends nothing. Checks again when Codex updates, or once an hour while a start is due | `protocol.py`, `quota.py` |
| Codex retires the small model used for starts | Starts pause, usage still works | Uses GPT-6 Luna, then GPT-5.6 Luna, then the newest later Luna. Stops if there's no Luna left | `TRIGGER_MODEL_PREFERENCE` in `models.py` |
| OpenAI drops the five-hour limit, as it did from July to August 2026 | **No five-hour start to schedule** | Looks once an hour and picks the routine back up when it returns | Nothing to fix |
| OpenAI changes how a window starts | **Not confirmed** in **Start history** | Never sends a second request into a window that might be open | `classifier.py`, `provider_runtime.py` |
| ChatGPT or Codex moves to another folder | **ChatGPT or Codex not found** | Looks again at every check | `windows_codex.py`, `transport.py` |
| Google changes the Antigravity CLI | A message on the Gemini row that names the problem | Sends nothing. Tries again when the CLI is updated | `agy_trigger.py` |
| Google retires the Gemini model used for starts | Gemini starts on hold | Uses a newer release of the same everyday model if there is one | `AGY_MODEL` in `agy_trigger.py` |
| Google stops renewing windows, or changes how it does | The wrong words on the Gemini card for a while | Still checks the clock before every start | `agy_clock.py` |
| Claude Code changes its usage report | No Claude numbers | Shows the last ones as old. UsageLoop never starts Claude windows | `claude_cli.py` |
| Windows or a virus scanner distrusts the unsigned installer | SmartScreen or antivirus warnings | Nothing it can do | Compare the checksum, then report a false positive to the vendor |
| A Linux distribution updates its font libraries | UsageLoop doesn't open there. Running it from a terminal shows an `ImportError`. Happened on Arch in December 2026 with 1.8.2 and 1.8.3 | Nothing it can do | `HOST_ONLY` in `check_linux_bundle.py` |
| GitHub renames or removes a release file | The updater says there’s no download | Keeps the installed version | Keep the [file names](RELEASING.md) exactly as they are |

[linux.yml](../.github/workflows/linux.yml) opens the newest published Linux download on
current Arch, Fedora and openSUSE every Monday. If it fails and main passes, the fix is
already in main and needs a release. If both fail, start with the error in the job log and
[what the Linux build checks](RELEASING.md#what-the-linux-build-checks).

Not every change shows up in the weekly checks. They run signed out, so they can't see a change
in real usage numbers, and they can't show that a start still opens a window.

## When the weekly check fails

[providers.yml](../.github/workflows/providers.yml) gets the newest Codex and Antigravity CLI
every Monday and runs UsageLoop's own code against them from an empty profile. It has no
account and sends no prompt. GitHub emails whoever last edited its schedule.

Run the same check yourself. The first line gets the newest Codex without changing yours:

```powershell
npm install --prefix "$env:TEMP\codex-check" '@openai/codex@latest'
.\.venv\Scripts\python.exe .\scripts\check_providers.py --codex "$env:TEMP\codex-check\node_modules\.bin\codex.cmd"
.\.venv\Scripts\python.exe .\scripts\check_providers.py --agy "$env:LOCALAPPDATA\agy\bin\agy.exe"
```

| Line that fails | What it means |
| --- | --- |
| starts and answers UsageLoop's first message | The app-server changed, or the npm package is broken. Try the version before it: `@openai/codex@<version>`. |
| asks for a sign-in before showing usage | Signing out now looks like another error, so people would get the wrong advice. |
| offers a model UsageLoop would use for a start | No Luna is left. Pick the cheapest current model and add it to `models.py`. |
| still takes what a start sends, still has the fields UsageLoop reads | Codex renamed something. Compare the old and new schema before you change the code. |
| is signed by Google, still recognizes every protection a start needs | Gemini starts are already on hold for people with that version. Read Google's [CLI changelog](https://github.com/google-antigravity/antigravity-cli/blob/main/CHANGELOG.md) first. |
| the download itself | Google or OpenAI moved the file. Fix the workflow. The app isn't affected. |

Don't loosen a check just to get a pass. Find out what changed, and whether someone's
allowance or credits could be spent because of it.

## Work out a bug report

Ask for three things: the version in **About**, the summary from **Settings → Codex
connection → Technical details → Copy this summary**, and what **Schedule status** says.
None of them contain account details. Nobody needs to send their files.

| They say | Likely cause |
| --- | --- |
| It didn't start at my time | Asleep, signed out or closed. **Start history** and **Schedule status** say which. Next, a window was already running. |
| Not confirmed | The reply got lost. The next start waits until that window would be over, about five hours. |
| Seen instead of Confirmed | A window was running after the start, but the timing couldn't tie it to UsageLoop. Often the PC clock is a few seconds ahead of OpenAI's. Nothing to fix. The schedule carries on from that window. |
| Started once, then stopped | Their version is older than 1.8.0. One lost request used to end the schedule. |
| Percentages differ from ChatGPT | An old reading, or two accounts. Ask them to refresh both. |
| No window running, but I'm using Gemini | One reading can't always tell. A second one settles it. |
| It won't open | Another copy is in the tray. Then a damaged install: run the installer again. Settings are kept. |

These files live in `%LOCALAPPDATA%\UsageLoop`, or `~/.local/state/usageloop` on Linux:

| File | What it holds |
| --- | --- |
| `app-state.json`, `app-state.json.bak` | Settings, and the last good copy of them |
| `sentinel.jsonl` | Codex checks and starts. Deciding whether a start is safe depends on it, so don't delete it to fix something. |
| `agy-gemini.jsonl` | The same for Gemini |
| `*.damaged.jsonl` | What a repair set aside after a crash or power cut |
| `AntigravityProfile` | The separate Google sign-in for Gemini starts. Old logs leave it after a week. |

To reproduce a scheduling problem, start with the two simulators. They run the real
app code against a pretend Codex and a pretend Google, so a month takes seconds and no
request is sent. Write the failing day as a test first.

```powershell
$env:PYTHONPATH = "src;tests"
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m unittest test_codex_weeks test_agy_reliability

# Many more random weeks than CI runs
$env:USAGELOOP_SOAK = "200"
.\.venv\Scripts\python.exe -m unittest test_codex_weeks -k random
```

## Publish a small fix

[RELEASING.md](RELEASING.md) has every step. The short version:

1. Branch from `main`. Add a test that fails without the fix.
2. Raise the version in `product.py`, `pyproject.toml` and `packaging/UsageLoop.iss`. Add `docs/<version>-release-notes.md`.
3. Add the version people have now to the upgrade lists in
   [verify.yml](../.github/workflows/verify.yml) and `scripts/verify-clean-install.ps1`,
   so CI upgrades from it. Point `rollback` at it too.
4. Open a pull request. **verify** builds both packages, installs them on clean machines and
   upgrades from older versions. Use the files from that run, not a local build.
   If an installed copy closes early, `launch-failure-*.json` in that job's artifact says why.
5. Tag the merged commit, upload the four files without renaming them and publish.
6. **Check published installers** downloads them again and installs them. Wait for it.
7. Update the Linux links in both READMEs, the guide and the website.

If a release turns out bad, mark the previous one as **latest** on GitHub. The updater reads
that, so nobody new gets the bad one. It won't move people back who already have it. They can
run the older installer over it. CI checks that this keeps their settings and history.

## Update Python and packages

Every build uses the Python in [.python-version](../.python-version) and the exact packages in
[packaging/requirements.txt](../packaging/requirements.txt). Nothing updates by itself, so
a release months from now starts from the same parts.

You don't need to do this on a schedule. Do it when one of them has a security fix that matters
here, or when its support ends. Python 3.14 gets fixes until October 2030. UsageLoop's own
network use is small: the updater talks to GitHub, and only when someone clicks the button.

1. Pick a Python version that has a Windows installer on [python.org](https://www.python.org/downloads/windows/).
   Later security releases of older versions only come as source code.
2. Put it in `.python-version`. Copy `Doc/license.rst` from that version of
   [CPython](https://github.com/python/cpython) to `packaging/licenses/Python-components.txt`.
3. Make the package list again with [uv](https://docs.astral.sh/uv/). `build.in` is a
   temporary file:

   ```powershell
   @'
   PySide6-Essentials>=6.8,<7
   PyInstaller>=6.14,<7
   PyYAML>=6.0,<7
   tzdata>=2025.2
   setuptools>=68
   '@ | Set-Content build.in
   uv pip compile build.in --universal --python-version 3.11 --generate-hashes -o new.txt
   ```

   Copy the result under the comment at the top of `packaging/requirements.txt`.
4. Open a pull request and look at the screenshots CI attaches. Qt updates move text around
   more often than they break anything. If Qt brings a newer ICU or `opengl32sw.dll`, update
   `ICU.txt`, `Mesa.txt` and `LLVM.txt` in `packaging/licenses` too.
5. Upgrade an existing install once by hand. The installer removes the Python runtime it
   replaces, and that step depends on the version number.

GitHub's own actions are pinned to a major version. When GitHub retires one, the log
warns for months first.

## Rules that should outlive any rewrite

Each of these is here because breaking it would cost someone allowance or trust. Tests cover
all of them. If one fails, the change is probably wrong, not the test.

- Checking usage never sends a message.
- Nothing starts by itself until someone turns it on.
- One window gets one request. If it isn't clear whether a request arrived, wait until any window
  it opened must be over, then check again.
- Never fall back to a bigger model because it's the default.
- A Gemini start never uses paid credits, tools, hooks or plugins.
- Never read, copy or store someone's sign-in, prompts or replies.
- An older version must still open the files a newer one wrote. People do go back.

## Left out on purpose

These come up often. They were looked at and turned down, so don't start over without
something new.

- **Claude starts.** The work is in [draft PR 28](https://github.com/benthompsondev/usageloop/pull/28).
  Anthropic's terms don't clearly allow it, so it stays out until they do. See
  [claude-integration.md](claude-integration.md).
- **Waking the PC or changing sleep settings.** **Schedule status** points people to
  Windows' own settings.
- **Updating by itself.** It's an unsigned app that can spend someone's allowance. People should
  decide when it changes.
- **Telemetry.** The weekly check and bug reports have to be enough.
- **Pinning one provider version.** Version 1.6 did that with Antigravity, and Google's next
  update stopped every Gemini schedule the same day.
