"""Guarded version of dongyue-19's #14 headless trigger and stream checks.

The scheduling profile is separate from normal CLI use. No credential files
are inspected or copied. Only Google's own login command can sign it in.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time

from .agy import Bucket, parse_usage_payload
from .trigger import TriggerRunResult


AGY_MODEL = "gemini-4-hydrogen-medium"
AGY_PROMPT = (
    "Reply with exactly: OK. Do not use tools, read or write files, run commands, "
    "browse the web, or modify anything."
)
AGY_PRINT_TIMEOUT = "90s"
# Reviewed Windows x64 build from Google's signed 1.5.31 distribution.
WINDOWS_SHA512 = (
    "3908c615d207cade5a119d94c91dfd00de7e23013fffa5fc7892911991de0fe9"
    "a24bd4b0a68a191fdf0cc510d44eb03dfd1ddd801973ee62bc5218986782a65f"
)


class AgyBlocked(RuntimeError):
    """Only stable, non-sensitive categories leave the adapter."""


def session_options() -> list[str]:
    settings = {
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
    return ["--settings", json.dumps(settings), "--sandbox", "--disable-slash-commands"]


def parse_stream_events(stdout: bytes, returncode: int) -> str:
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
            if payload.get("model") != AGY_MODEL:
                return "headless_model_mismatch"
            init_seen = True
        elif kind == "step_update" and init_seen:
            if (payload.get("step_type") not in ("user_input", "agent_response", "checkpoint")
                    or "tool_info" in payload or "tool_name" in payload):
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
        self.profile = profile.absolute()
        if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
            raise AgyBlocked("runtime_unverified")
        self.executable = Path(os.environ["LOCALAPPDATA"]) / "agy/bin/agy.exe"
        self.env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "COMSPEC")
                    if k in os.environ}
        for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
            self.env[name] = str(self.profile)
        self.env.update(AGY_CLI_DISABLE_AUTO_UPDATE="true", NO_COLOR="1",
                        PATH=str(Path(os.environ["SYSTEMROOT"]) / "System32"))

    def _check_files(self):
        if (not self.profile.is_absolute() or self.profile.resolve() != self.profile
                or self.profile.name != "AntigravityProfile"):
            raise AgyBlocked("profile_unsafe")
        for sub in (".gemini", ".gemini/config", ".gemini/antigravity-cli", ".agents"):
            directory = self.profile / sub
            if directory.resolve() != directory:
                raise AgyBlocked("profile_unsafe")
            for name in ("hooks.json", "settings.json", "GEMINI.md", "agents.json"):
                if os.path.lexists(directory / name):
                    raise AgyBlocked("profile_unsafe")
            for name in ("plugins", "skills", "agents", "rules"):
                path = directory / name
                if os.path.lexists(path) and (path.resolve() != path or not path.is_dir() or any(path.iterdir())):
                    raise AgyBlocked("profile_unsafe")
            mcp = directory / "mcp_config.json"
            if os.path.lexists(mcp) and (mcp.resolve() != mcp or mcp.stat().st_size):
                raise AgyBlocked("profile_unsafe")

    def _check_binary(self):
        if not self.executable.is_file():
            raise AgyBlocked("runtime_missing")
        with self.executable.open("rb") as stream:
            if hashlib.file_digest(stream, "sha512").hexdigest() != WINDOWS_SHA512:
                raise AgyBlocked("runtime_unverified")

    def _call(self, *args: str, timeout: int = 25, before_launch=None):
        self._check_files()
        self._check_binary()
        with tempfile.TemporaryDirectory(prefix="UsageLoop-") as folder:
            workspace = Path(folder)
            if workspace.is_symlink() or any(workspace.iterdir()) or any(
                (p / ".agents/hooks.json").exists() or (p / ".git").exists()
                or (p / ".agents/mcp_config.json").exists() for p in workspace.parents
            ):
                raise AgyBlocked("workspace_unsafe")
            if before_launch is not None:
                before_launch()
            return subprocess.run(
                [str(self.executable), *args], cwd=folder, env=self.env, shell=False,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def _read(self, *args, error="preflight_failed") -> bytes:
        result = self._call(*session_options(), *args)
        if result.returncode or len(result.stdout) > 262144:
            raise AgyBlocked(error)
        return result.stdout

    def login(self):
        self._check_binary()
        self.profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self._call("login", "--status").returncode:
            if self._call("login", timeout=300).returncode:
                raise AgyBlocked("sign_in_required")
        self.check_isolation()

    def check_account(self):
        status = self._read("login", "--status", error="sign_in_required").strip()
        if not re.fullmatch(rb"Signed in as [^\s@]+@[^\s@]+ \(Google OAuth\)\.", status):
            raise AgyBlocked("sign_in_required")
        # Bind automation to this isolated sign-in. Do not save the address,
        # status output or anything from Google's credential storage.
        tag = hashlib.sha256(b"UsageLoop Gemini schedule\0" + status).hexdigest()
        if self.account_tag and self.account_tag != tag:
            raise AgyBlocked("account_changed")
        self.account_tag = tag

    def check_isolation(self):
        self.check_account()
        if json.loads(self._read("plugin", "list", "--json")) != []:
            raise AgyBlocked("profile_unsafe")
        if self._read("mcp", "list").strip() != b"No MCP servers configured.":
            raise AgyBlocked("profile_unsafe")

    def preflight(self):
        self.check_isolation()
        models = self._read("models").decode("utf-8").splitlines()
        if sum(line.startswith(AGY_MODEL + "\t") for line in models) != 1:
            raise AgyBlocked("model_unavailable")

    def read_usage(self) -> tuple[Bucket, ...]:
        try:
            data = self._read("usage", "--json", error="usage_unavailable")
        except subprocess.TimeoutExpired as exc:
            raise AgyBlocked("usage_unavailable") from exc
        payload = json.loads(data)
        if (not isinstance(payload, dict) or type(payload.get("num_turns")) is not int
                or payload["num_turns"] != 0):
            raise AgyBlocked("unexpected_usage")
        command = payload.get("command")
        info = command.get("data") if isinstance(command, dict) else None
        groups = info.get("groups") if isinstance(info, dict) else None
        if not isinstance(groups, list):
            raise AgyBlocked("invalid_group")
        matches = [g for g in groups if isinstance(g, dict) and g.get("name") == "Gemini Models"]
        if len(matches) != 1 or not isinstance(matches[0].get("buckets"), list):
            raise AgyBlocked("invalid_group")
        raw = matches[0]["buckets"]
        if (len(raw) == 1 and isinstance(raw[0], dict) and raw[0].get("id") == "gemini-weekly"
                and raw[0].get("window") == "weekly" and payload.get("status") == "SUCCESS"):
            raise AgyBlocked("weekly_only")
        if (len(raw) != 2 or not all(isinstance(b, dict) for b in raw)
                or {(b.get("id"), b.get("window")) for b in raw}
                != {("gemini-5h", "5h"), ("gemini-weekly", "weekly")}
                or any(type(b.get("remaining_fraction")) not in (float, int) for b in raw)):
            raise AgyBlocked("invalid_group")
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
                *session_options(), "--model", AGY_MODEL, "--print-timeout", AGY_PRINT_TIMEOUT,
                "--output-format", "stream-json", "-p", AGY_PROMPT,
                timeout=120, before_launch=mark_starting,
            )
        except subprocess.TimeoutExpired:
            return TriggerRunResult("headless_timeout", True, submitted)
        return TriggerRunResult(parse_stream_events(process.stdout, process.returncode), True, submitted)
