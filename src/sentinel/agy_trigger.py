"""Guarded version of dongyue-19's #14 headless trigger and stream checks.

The scheduling profile is separate from normal CLI use. No credential files
are inspected or copied. Only Google's own login command can sign it in.

Google updates this CLI often, so no single build is pinned. A build can send
a start when Windows confirms Google signed it, it is at least the version
first tested with a live window, and it still recognizes every protection
below. The last check is read-only and runs again for each operation, so an
update is picked up without a UsageLoop release and an incompatible one never
receives a prompt.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Callable

from .agy import Bucket, agy_executables, parse_usage_payload, parse_version, version_text
from .providers import file_runtime_identity
from .trigger import TriggerRunResult
from .windows_signature import signed_by


AGY_PUBLISHER = "Google LLC"
#: The first build tested with a live window. There is no upper limit.
MINIMUM_START_VERSION = (1, 5, 31)
AGY_MODEL = "gemini-4-hydrogen-medium"
AGY_PROMPT = (
    "Reply with exactly: OK. Do not use tools, read or write files, run commands, "
    "browse the web, or modify anything."
)
AGY_PRINT_TIMEOUT = "90s"
# Session settings that keep a start inside included quota and away from tools.
PROTECTIONS = {
    "useG1Credits": False,
    "modelProvider": "",
    "toolPermission": "strict",
    "allowNonWorkspaceAccess": False,
    "enableTerminalSandbox": True,
    "disableSlashCommands": True,
    "permissions": {"deny": [
        "command(*)", "unsandboxed(*)", "read_file(*)", "write_file(*)",
        "read_url(*)", "execute_url(*)", "mcp(*)",
    ]},
}
_NOT_A_SETTING = "usageloop-check"
#: Long enough to look into a start that went wrong.
KEEP_SECONDS = 7 * 86400
_OWN_CONVERSATION = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\.db(-wal|-shm)?")
_OWN_LOG = re.compile(r"cli-\d{8}_\d{6}\.log")


class AgyBlocked(RuntimeError):
    """A stable, non-sensitive category, with what the user needs to fix it."""

    def __init__(self, status: str, *, version: str = "", detail: str = ""):
        super().__init__(status)
        self.version = version
        self.detail = detail


@dataclass(frozen=True)
class AgyRuntime:
    executable: Path
    identity: str
    version: str


def session_options() -> list[str]:
    return ["--settings", json.dumps(PROTECTIONS), "--sandbox", "--disable-slash-commands"]


def start_options(model: str) -> list[str]:
    return [*session_options(), "--model", model, "--print-timeout", AGY_PRINT_TIMEOUT,
            "--output-format", "stream-json"]


def select_model(listing: str) -> str | None:
    """Prefer the tested model, then a newer release of the same everyday tier.

    Google's other tiers use more of the shared allowance, so they are never a
    fallback.
    """
    names = {line.split("\t")[0].strip() for line in listing.splitlines()}
    if AGY_MODEL in names:
        return AGY_MODEL
    ranked = []
    for name in names:
        match = re.fullmatch(r"gemini-(\d{1,3})(?:\.(\d{1,3}))?-hydrogen-(low|medium)", name)
        if match:
            ranked.append((int(match[1]), int(match[2] or 0), match[3] == "low", name))
    return max(ranked)[-1] if ranked else None


def parse_stream_events(stdout: bytes, returncode: int, model: str = AGY_MODEL) -> str:
    """Qualify a single minimal response without retaining model output."""
    if returncode != 0:
        return "headless_process_error"
    init_seen = False
    result = None
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return "headless_protocol_error"
        if not isinstance(event, dict) or result is not None:
            return "headless_protocol_error"
        kind = event.get("event")
        payload = event.get(kind) if isinstance(kind, str) else None
        if not isinstance(payload, dict):
            return "headless_protocol_error"
        if kind == "init" and not init_seen:
            if payload.get("model") != model:
                return "headless_model_mismatch"
            init_seen = True
        elif kind == "step_update" and init_seen:
            if (payload.get("step_type") not in ("user_input", "agent_response", "checkpoint")
                    or any(key in payload for key in ("tool_info", "tool_name", "subagent_info"))):
                return "headless_unexpected_step"
        elif kind == "result" and init_seen:
            result = payload
        else:
            return "headless_protocol_error"
    if not result or result.get("status") != "SUCCESS":
        return "headless_result_missing"
    # Response wording is neither proof of a window nor a security control.
    # Require the selected model, a tool-free single turn and independent
    # fixed-window observations. Never persist generated text.
    if type(result.get("num_turns")) is not int or result["num_turns"] != 1:
        return "headless_turn_count_mismatch"
    if not isinstance(result.get("usage"), dict) or not result["usage"]:
        return "headless_usage_missing"
    return "headless_success"


class AgyHeadlessRunner:
    def __init__(self, profile: Path, *, account_tag: str = ""):
        self.account_tag = account_tag
        self.model = AGY_MODEL
        self.runtime: AgyRuntime | None = None
        if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
            raise AgyBlocked("platform_unsupported")
        # Windows can redirect AppData to another drive. Links inside the
        # dedicated profile itself are still refused.
        profile = profile.absolute()
        self.profile = profile.parent.resolve() / profile.name
        self.env = {k: os.environ[k] for k in (
            "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "COMSPEC",
            "HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR") if k in os.environ}
        for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
            self.env[name] = str(self.profile)
        # Only these short background commands skip the updater. The installed
        # CLI keeps updating normally.
        self.env.update(AGY_CLI_DISABLE_AUTO_UPDATE="true", NO_COLOR="1",
                        PATH=str(Path(os.environ["SYSTEMROOT"]) / "System32"))

    @property
    def version(self) -> str:
        return self.runtime.version if self.runtime else ""

    def _check_files(self):
        if self.profile.resolve() != self.profile or self.profile.name != "AntigravityProfile":
            raise AgyBlocked("profile_unsafe")

        def refuse(path):
            raise AgyBlocked("profile_unsafe", detail=str(path.relative_to(self.profile)))

        for sub in (".gemini", ".gemini/config", ".gemini/antigravity-cli", ".agents"):
            directory = self.profile / sub
            if directory.resolve() != directory:
                refuse(directory)
            for name in ("hooks.json", "settings.json", "GEMINI.md", "agents.json"):
                if os.path.lexists(directory / name):
                    refuse(directory / name)
            for name in ("plugins", "skills", "agents", "rules"):
                path = directory / name
                if os.path.lexists(path) and (path.resolve() != path or not path.is_dir() or any(path.iterdir())):
                    refuse(path)
            mcp = directory / "mcp_config.json"
            if os.path.lexists(mcp) and (mcp.resolve() != mcp or not _empty_mcp_config(mcp)):
                refuse(mcp)

    def _check_runtime(self):
        """Find a Google build recent enough to start windows, then hold it to that file."""
        if self.runtime is not None:
            if file_runtime_identity(self.runtime.executable) != self.runtime.identity:
                raise AgyBlocked("runtime_changed", version=self.runtime.version)
            return
        problem = AgyBlocked("runtime_missing")
        for executable in agy_executables():
            identity = file_runtime_identity(executable)
            if not signed_by(executable, AGY_PUBLISHER):
                found = AgyBlocked("runtime_untrusted")
            else:
                try:
                    result = self._launch([str(executable), "--version"], timeout=25)
                    version = parse_version(result.stdout) if result.returncode == 0 else None
                except (OSError, subprocess.SubprocessError):
                    version = None
                if version is None:
                    found = AgyBlocked("runtime_unreadable")
                elif version < MINIMUM_START_VERSION:
                    found = AgyBlocked("runtime_outdated", version=version_text(version))
                else:
                    self.runtime = AgyRuntime(executable, identity, version_text(version))
                    return
            # Report the first installed copy. Later PATH entries are a fallback.
            if str(problem) == "runtime_missing":
                problem = found
        raise problem

    def _launch(self, command: list[str], *, timeout: float, before_launch=None,
                cancelled: Callable[[], bool] | None = None) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory(prefix="UsageLoop-") as folder:
            workspace = Path(folder)
            for parent in workspace.parents:
                for marker in (".agents/hooks.json", ".git", ".agents/mcp_config.json"):
                    if (parent / marker).exists():
                        raise AgyBlocked("workspace_unsafe", detail=str(parent / marker))
            if workspace.is_symlink() or any(workspace.iterdir()):
                raise AgyBlocked("workspace_unsafe", detail=folder)
            if before_launch is not None:
                before_launch()
            process = subprocess.Popen(
                command, cwd=folder, env=self.env, shell=False,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            deadline = time.monotonic() + timeout
            with process:
                while True:
                    remaining = max(0, deadline - time.monotonic())
                    try:
                        output = process.communicate(timeout=min(0.5, remaining) if cancelled else remaining)
                        return subprocess.CompletedProcess(command, process.returncode, *output)
                    except subprocess.TimeoutExpired:
                        stopped = cancelled is not None and cancelled()
                        if stopped or time.monotonic() >= deadline:
                            # Windows needs the second call to release the pipes.
                            process.kill()
                            process.communicate()
                            if stopped:
                                raise AgyBlocked("cancelled") from None
                            raise

    def _call(self, *args: str, timeout: float = 25, before_launch=None, cancelled=None):
        self._check_files()
        self._check_runtime()
        return self._launch([str(self.runtime.executable), *args], timeout=timeout,
                            before_launch=before_launch, cancelled=cancelled)

    def _read(self, *args, error="preflight_failed") -> bytes:
        result = self._call(*session_options(), *args)
        if result.returncode or len(result.stdout) > 262144:
            raise AgyBlocked(error, version=self.version)
        return result.stdout

    def login(self, *, waiting: Callable[[], None] = lambda: None,
              cancelled: Callable[[], bool] = lambda: False):
        self._check_runtime()
        self.profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self._call("login", "--status").returncode:
            waiting()
            try:
                result = self._call("login", timeout=300, cancelled=cancelled)
            except subprocess.TimeoutExpired:
                raise AgyBlocked("sign_in_timeout") from None
            if result.returncode:
                raise AgyBlocked("sign_in_required")
        self.check_isolation()

    def check_account(self):
        status = self._read("login", "--status", error="sign_in_required")
        addresses = set(re.findall(rb"[^\s@()<>]+@[^\s@()<>]+[^\s@()<>.,;]", status))
        # API keys and cloud projects can bill outside the plan's allowance.
        if len(addresses) != 1 or b"google oauth" not in status.lower():
            raise AgyBlocked("sign_in_unconfirmed", version=self.version)
        # Bind automation to this isolated sign-in. Do not save the address,
        # status output or anything from Google's credential storage. The fixed
        # wording keeps schedules saved by 1.6.0 valid if Google rewords it.
        status = b"Signed in as " + addresses.pop() + b" (Google OAuth)."
        tag = hashlib.sha256(b"UsageLoop Gemini schedule\0" + status).hexdigest()
        if self.account_tag and self.account_tag != tag:
            raise AgyBlocked("account_changed")
        self.account_tag = tag

    def check_isolation(self):
        self.check_account()
        if json.loads(self._read("plugin", "list", "--json")) != []:
            raise AgyBlocked("profile_unsafe", detail="plugins")
        if not re.fullmatch(rb"(?i)(no|0) mcp servers?\b[^\n]*", self._read("mcp", "list").strip()):
            raise AgyBlocked("profile_unsafe", detail="MCP")

    def check_protections(self):
        """Confirm this build still recognizes what keeps a start safe.

        The CLI rejects session settings it does not recognize or cannot use.
        Each protection must reject a wrong value and the real set must be
        accepted without comment, so one that was renamed, removed or turned
        into a no-op stops starts before a prompt exists. `mcp list` reads
        the empty profile and contacts no model.
        """
        for name in PROTECTIONS:
            wrong = {"deny": _NOT_A_SETTING} if name == "permissions" else _NOT_A_SETTING
            result = self._call("--settings", json.dumps({name: wrong}), "mcp", "list")
            if result.returncode == 0 or name.encode() not in result.stderr:
                raise AgyBlocked("protection_unconfirmed", version=self.version, detail=name)
        result = self._call(*start_options(self.model), "mcp", "list")
        mentioned = [name for name in PROTECTIONS if name.encode() in result.stderr]
        if result.returncode or mentioned:
            raise AgyBlocked("protection_unconfirmed", version=self.version,
                             detail=mentioned[0] if mentioned else "--settings")

    def _tidy(self, now: float):
        """Drop old logs and UsageLoop's own one-line conversations, about half a megabyte a start.

        Only in the separate profile, only these two kinds of file and never a link.
        """
        root = self.profile / ".gemini" / "antigravity-cli"
        for folder, names in (("conversations", _OWN_CONVERSATION), ("log", _OWN_LOG)):
            directory = root / folder
            try:
                if directory.resolve() != directory:
                    continue
                for path in directory.iterdir():
                    if (names.fullmatch(path.name) and path.is_file() and not path.is_symlink()
                            and path.stat().st_mtime < now - KEEP_SECONDS):
                        path.unlink()
            except OSError:
                continue  # Missing, or still open. The next start tries again.

    def preflight(self):
        self.check_protections()
        self.check_isolation()
        self._tidy(time.time())
        model = select_model(self._read("models").decode("utf-8", "replace"))
        if model is None:
            raise AgyBlocked("model_unavailable", version=self.version)
        self.model = model

    def read_usage(self) -> tuple[Bucket, ...]:
        try:
            data = self._read("usage", "--json", error="usage_unavailable")
        except subprocess.TimeoutExpired as exc:
            raise AgyBlocked("usage_unavailable") from exc
        unrecognized = AgyBlocked("usage_unrecognized", version=self.version)
        payload = json.loads(data)
        if (not isinstance(payload, dict) or payload.get("status") != "SUCCESS"
                or type(payload.get("num_turns")) is not int or payload["num_turns"] != 0):
            raise unrecognized
        command = payload.get("command")
        info = command.get("data") if isinstance(command, dict) else None
        groups = info.get("groups") if isinstance(info, dict) else None
        if not isinstance(groups, list):
            raise unrecognized
        matches = [g for g in groups if isinstance(g, dict)
                   and str(g.get("name")).strip().casefold() == "gemini models"]
        if len(matches) != 1 or not isinstance(matches[0].get("buckets"), list):
            raise unrecognized
        # Other periods can appear beside these two. They never stand in for one.
        raw = [b for b in matches[0]["buckets"] if isinstance(b, dict) and b.get("window") in ("5h", "weekly")]
        windows = sorted(b["window"] for b in raw)
        if windows == ["weekly"] and len(matches[0]["buckets"]) == 1:
            raise AgyBlocked("weekly_only")
        if (windows != ["5h", "weekly"]
                or any(type(b.get("remaining_fraction")) not in (float, int) for b in raw)):
            raise unrecognized
        return tuple(b for b in parse_usage_payload(data, time.time()) if b.group == "Gemini")

    def run(self, *, on_request_starting) -> TriggerRunResult:
        self.check_isolation()
        submitted = None

        def mark_starting():
            nonlocal submitted
            on_request_starting()
            submitted = time.time()

        try:
            process = self._call(
                *start_options(self.model), "-p", AGY_PROMPT, timeout=120, before_launch=mark_starting,
            )
        except subprocess.TimeoutExpired:
            return TriggerRunResult("headless_timeout", True, submitted)
        return TriggerRunResult(parse_stream_events(process.stdout, process.returncode, self.model), True, submitted)


def _empty_mcp_config(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8").strip()
        return not text or json.loads(text) in ({}, {"mcpServers": {}})
    except (OSError, ValueError, RecursionError):
        return False
