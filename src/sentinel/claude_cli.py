"""Talks to the person's own installed Claude Code. No Qt in here.

Reading limits is Claude Code's own `/usage` report: no turn, no tokens. Only
``start`` sends anything, and only the scheduler calls it. Claude Code keeps its
sign-in to itself. UsageLoop never opens its credential files.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Callable

from .agy import Bucket, trusted_files, version_text
from .agy_trigger import AgyBlocked as Blocked
from .windows_signature import signed_by


PUBLISHER = "Anthropic, PBC"
#: The first build documented to include the structured usage report. A floor, never a pin.
MINIMUM_VERSION = (2, 1, 273)
PROMPT = "Reply with OK."
MODEL = "haiku"
EFFORT = "low"
#: Limits for the one message. The fallback stays on the same small model, because
#: someone's own settings can name a bigger one. The budget is checked against Claude Code's
#: own estimate, not the bill, so it limits the run but is no promise about charges.
ONE_MESSAGE = ("--model", MODEL, "--fallback-model", MODEL, "--effort", EFFORT, "--system-prompt", PROMPT,
               "--max-turns", "1", "--max-budget-usd", "0.01")
#: Errors that mean the API turned the message away before doing any work.
REFUSED = {400, 401, 403, 404, 413, 429, 529}
#: One plain exchange: no tools, no servers, no hooks or project files, nothing saved.
SESSION = ("--output-format", "stream-json", "--verbose", "--safe-mode", "--no-session-persistence",
           "--tools", "", "--strict-mcp-config")
#: The notes /usage prints above its numbers when it couldn't fetch fresh ones and shows
#: saved ones, up to an hour old. Claude Code's screens are English only. A rate limit with no known
#: end reads "requests temporarily limited · try again in a moment", as all did before 2.1.304.
STALE = re.compile(r"last-known usage|couldn['\u2019]t refresh|rate limited until|temporarily limited",
                   re.IGNORECASE)
OUTPUT_LIMIT = 1_048_576


class NotStarted(OSError):
    """Windows never ran the program, so nothing left this computer."""


@dataclass(frozen=True)
class ClaudeReading:
    buckets: tuple[Bucket, ...]
    observed_at: float
    plan: str = ""
    account_tag: str = ""
    #: Paid usage credits: False is off or empty, None is not reported.
    extra_usage: bool | None = None

    def window(self, name: str) -> Bucket | None:
        return next((b for b in self.buckets if b.window == name and b.group == "Claude"), None)


@dataclass(frozen=True)
class StartResult:
    ok: bool
    submitted_at: float
    reset_at: float | None = None
    #: Claude said this message was billed as extra usage, not plan allowance.
    paid: bool = False
    #: Why the API turned the message away. Empty means it may have been accepted.
    refused: str = ""
    #: Something other than the small model answered.
    other_model: bool = False
    #: The reply said usage credits are switched on (True) or off (False). None when it didn't say,
    #: which is most of the time: Claude only reports it near a limit.
    credits_on: bool | None = None


def claude_executables():
    """Installed copies, starting with the folder Anthropic's installer uses."""
    name = "claude.exe" if os.name == "nt" else "claude"
    folders = [Path.home() / ".local" / "bin", *(Path(p.strip('"')) for p in os.get_exec_path() if p)]
    candidates = []
    for folder in folders:
        candidates.append(folder / name)
        if os.name == "nt":
            # An npm install puts a script on PATH and the real program here.
            candidates.append(folder / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / name)
    return trusted_files(candidates)


def find_claude_executable() -> Path | None:
    return next(claude_executables(), None)


def launch_environment() -> dict[str, str]:
    """Pass only what Claude Code needs to find its own sign-in.

    API keys, tokens and other provider settings are left out on purpose, so a
    check or a start can only use the person's Claude plan.
    """
    env = {key: os.environ[key] for key in (
        "PATH", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "USERNAME", "USER", "LOGNAME", "SYSTEMROOT",
        "WINDIR", "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "TEMP", "TMP",
        "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS", "LANG", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE",
        "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH") if key in os.environ}
    # These short background commands skip the updater. Claude Code keeps updating normally.
    env.update(DISABLE_AUTOUPDATER="1", NO_COLOR="1")
    return env


def parse_version(output: bytes) -> tuple[int, int, int] | None:
    match = re.match(rb"v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})(?![\d.])", output.strip())
    return tuple(map(int, match.groups())) if match else None


def _messages(output: bytes) -> list[dict]:
    messages = []
    for line in output.decode("utf-8", "replace").splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict):
            messages.append(message)
    return messages


def _check_billing(messages: list[dict]) -> None:
    for message in messages:
        source = message.get("apiKeySource") if message.get("type") == "system" else None
        if source not in (None, "none"):
            raise Blocked("api_account")


def parse_usage(output: bytes, now: float) -> tuple[tuple[Bucket, ...], bool | None]:
    """Plan limits from the structured usage report, and whether paid credits can be used."""
    messages = _messages(output)
    _check_billing(messages)
    result = next((m for m in messages if m.get("type") == "result"), {})
    # A build that treated "/usage" as a question would have used the plan.
    if result.get("num_turns") not in (0, None) or result.get("total_cost_usd"):
        raise Blocked("usage_unrecognized", detail="turn")
    carrier = next((m for m in messages if isinstance(m.get("usage_report"), dict)), None)
    if carrier is None:
        raise Blocked("usage_unrecognized")
    if STALE.search(_header(carrier)):
        raise Blocked("usage_unavailable", detail="stale")
    report = carrier["usage_report"]
    limits = report.get("rate_limits")
    rows = limits.get("limits") if isinstance(limits, dict) else None
    if not isinstance(rows, list):
        raise Blocked("usage_unavailable")
    buckets, seen = [], set()
    for row in rows:
        bucket = _bucket(row) if isinstance(row, dict) else None
        if bucket is not None and (bucket.window, bucket.group) not in seen:
            seen.add((bucket.window, bucket.group))
            buckets.append(bucket)
    if not any(b.group == "Claude" for b in buckets):
        raise Blocked("usage_unavailable")
    buckets.sort(key=lambda b: (b.window != "5h", b.group != "Claude"))
    # Documented as false "while usage credits can't pay for requests". That covers
    # switched off and switched on with nothing left, which this report can't tell apart.
    extra = limits.get("extra_usage")
    enabled = extra.get("is_enabled") if isinstance(extra, dict) else None
    return tuple(buckets), enabled if type(enabled) is bool else None


def _header(carrier: dict) -> str:
    """The text /usage printed above its breakdown. Skill and server names come later, so they can't
    look like a note."""
    message = carrier.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = "\n".join(part["text"] for part in content
                            if isinstance(part, dict) and isinstance(part.get("text"), str))
    if not isinstance(content, str):
        return ""
    return re.split(r"what['\u2019]s contributing", content, maxsplit=1, flags=re.IGNORECASE)[0]


def _bucket(row: dict) -> Bucket | None:
    """One meter. Rows this version does not know are skipped, not guessed."""
    group = "Claude"
    window = {"session": "5h", "weekly_all": "weekly", "weekly_scoped": "weekly"}.get(row.get("kind"))
    used = row.get("percent")
    if window is None or type(used) not in (int, float) or not 0 <= used <= 100:
        return None
    if row["kind"] == "weekly_scoped":
        scope = row.get("scope") if isinstance(row.get("scope"), dict) else {}
        names = [part.get("display_name") for part in (scope.get("model"), scope.get("surface"))
                 if isinstance(part, dict)]
        group = next((name.strip()[:40] for name in names if isinstance(name, str) and name.strip()), "")
        if not group or group == "Claude":
            return None
    reset = row.get("resets_at")
    if reset is not None:
        try:
            stamp = datetime.fromisoformat(reset.replace("Z", "+00:00"))
        except (AttributeError, ValueError):
            return None
        if stamp.tzinfo is None:
            return None
        reset = float(round(stamp.timestamp()))
    return Bucket(window, 100.0 - used, reset, group)


def parse_start(output: bytes, returncode: int, submitted: float) -> StartResult:
    messages = _messages(output)
    result = next((m for m in messages if m.get("type") == "result"), {})
    reset, paid, credits, needs_credits = None, False, None, False
    for message in messages:
        info = message.get("rate_limit_info") if message.get("type") == "rate_limit_event" else None
        if not isinstance(info, dict):
            continue
        paid = paid or info.get("isUsingOverage") is True
        if type(info.get("overageEnabled")) is bool:
            credits = credits or info["overageEnabled"]
        needs_credits = needs_credits or (info.get("status") == "rejected" and info.get("errorCode") == "credits_required")
        windows = info.get("unifiedWindows")
        five = windows.get("five_hour") if isinstance(windows, dict) else None
        stamp = five.get("resetsAt") if isinstance(five, dict) else None
        if type(stamp) in (int, float):
            reset = float(stamp)
    ok = (returncode == 0 and result.get("subtype") == "success" and result.get("is_error") is False
          and result.get("num_turns") == 1)
    models = result.get("modelUsage")
    other = isinstance(models, dict) and any(MODEL not in str(name).lower() for name in models)
    refused = "" if ok else _refusal(messages, result, needs_credits)
    return StartResult(ok, submitted, reset, paid, refused, other, credits)


def _refusal(messages: list[dict], result: dict, needs_credits: bool = False) -> str:
    """A refusal has to be explicit. Anything else may have been accepted."""
    answered = any(m.get("type") == "assistant" and not m.get("error") and not m.get("isApiErrorMessage")
                   for m in messages)
    if needs_credits and not answered and result.get("is_error") is True:
        # The plan's included usage is gone and the session stopped before any work.
        return "start_refused"
    status = result.get("api_error_status")
    if answered or result.get("is_error") is not True or type(status) is not int or status not in REFUSED:
        return ""
    return "sign_in_required" if status in {401, 403} else "start_refused"


@dataclass
class ClaudeCli:
    """One short-lived conversation with the installed Claude Code."""

    #: Empty accepts whoever is signed in. A saved schedule passes its own tag.
    account_tag: str = ""
    cancelled: Callable[[], bool] = lambda: False
    version: str = ""
    plan: str = ""
    executable: Path | None = field(default=None, repr=False)
    last_reading: ClaudeReading | None = field(default=None, repr=False)

    def _launch(self, *args: str, timeout: float, before_launch: Callable[[], None] | None = None,
                **settings: str):
        with tempfile.TemporaryDirectory(prefix="UsageLoop-", ignore_cleanup_errors=True) as folder:
            if before_launch is not None:
                before_launch()
            try:
                process = subprocess.Popen(
                    [str(self.executable), *args], cwd=folder, env={**launch_environment(), **settings}, shell=False,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                raise NotStarted(str(exc)) from None
            deadline = time.monotonic() + timeout
            with process:
                while True:
                    try:
                        output, _ = process.communicate(timeout=max(0.01, min(0.5, deadline - time.monotonic())))
                        return process.returncode, output[:OUTPUT_LIMIT]
                    except subprocess.TimeoutExpired:
                        stopped = self.cancelled()
                        if stopped or time.monotonic() >= deadline:
                            process.kill()
                            process.communicate()
                            raise Blocked("cancelled" if stopped else "timed_out") from None

    def prepare(self) -> None:
        """Find a build recent enough to report limits. Later copies are a fallback."""
        if self.executable is not None:
            return
        problem = Blocked("runtime_missing")
        for candidate in claude_executables():
            self.executable = candidate
            try:
                code, output = self._launch("--version", timeout=20)
                version = parse_version(output) if code == 0 else None
            except OSError:
                version = None
            if version is not None and version >= MINIMUM_VERSION:
                self.version = version_text(version)
                return
            self.executable = None
            if str(problem) == "runtime_missing":
                problem = (Blocked("runtime_unreadable") if version is None
                           else Blocked("runtime_outdated", version=version_text(version)))
        raise problem

    def check_publisher(self) -> None:
        """Only a start needs this. Reading limits sends no message."""
        self.prepare()
        if not signed_by(self.executable, PUBLISHER):
            raise Blocked("runtime_untrusted", version=self.version)

    def check_account(self) -> None:
        self.prepare()
        _code, output = self._launch("auth", "status", "--json", timeout=20)
        try:
            status = json.loads(output)
        except ValueError:
            status = None
        if not isinstance(status, dict) or type(status.get("loggedIn")) is not bool:
            raise Blocked("sign_in_unconfirmed", version=self.version)
        if not status["loggedIn"]:
            raise Blocked("sign_in_required", version=self.version)
        # An API key or a cloud provider bills outside the plan.
        if status.get("authMethod") != "claude.ai" or status.get("apiProvider") != "firstParty":
            raise Blocked("api_account", version=self.version)
        identity = [str(status.get(key) or "") for key in ("orgId", "email")]
        if not any(identity):
            raise Blocked("sign_in_unconfirmed", version=self.version)
        # Keep a one-way tag so a schedule stays with one account. The address is not saved.
        tag = hashlib.sha256(("UsageLoop Claude schedule\0" + "\0".join(identity)).encode()).hexdigest()
        if self.account_tag and self.account_tag != tag:
            raise Blocked("account_changed", version=self.version)
        self.account_tag = tag
        plan = status.get("subscriptionType")
        self.plan = plan.strip()[:20] if isinstance(plan, str) else ""

    def read(self) -> ClaudeReading:
        """Who is signed in, then their limits. Uses no allowance."""
        self.check_account()
        code, output = self._launch("-p", "/usage", *SESSION, timeout=45)
        if code:
            raise Blocked("usage_unavailable", version=self.version)
        now = time.time()
        buckets, extra = parse_usage(output, now)
        self.last_reading = ClaudeReading(buckets, now, self.plan, self.account_tag, extra)
        return self.last_reading

    def start(self, on_request_starting: Callable[[], None]) -> StartResult:
        """Send the one short message that opens a window."""
        self.check_publisher()
        submitted = 0.0

        def starting() -> None:
            nonlocal submitted
            on_request_starting()
            submitted = time.time()

        # Claude Code normally repeats a failed request by itself. One start is one request.
        code, output = self._launch("-p", PROMPT, *SESSION, *ONE_MESSAGE, timeout=120, before_launch=starting,
                                    CLAUDE_CODE_MAX_RETRIES="0")
        return parse_start(output, code, submitted)
