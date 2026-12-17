"""Reads Antigravity limits through the signed-in Antigravity CLI. Sends nothing."""

from __future__ import annotations

import os
import time

from PySide6.QtCore import QProcess, QProcessEnvironment, QTemporaryDir, QTimer

from .agy import MINIMUM_VERSION, find_agy_executable, parse_usage_payload, parse_version, version_text
from .i18n import tr
from .provider_view import ProviderView, WindowView
from .usage_reader import Problem, UsageReader


INSTALL_URL = "https://antigravity.google/docs/install/"


class AntigravityReader(UsageReader):
    key = "agy"

    def __init__(self, enabled: bool, background: bool = False, **options):
        self.process = None
        self.timeout = QTimer()
        self.timeout.setSingleShot(True)
        super().__init__(enabled, background, **options)
        self.timeout.timeout.connect(self._fail)

    @property
    def needs_cli(self) -> bool:
        return self.problem is not None and self.problem.kind == "install"

    def _stop(self) -> None:
        self.timeout.stop()
        process, self.process = self.process, None
        if process is not None:
            process.kill()
            process.deleteLater()

    def _fail(self) -> None:
        self.fail(Problem(
            tr("Couldn’t read your limits"),
            tr("Open the Antigravity CLI once to make sure you’re signed in, then try again.")))

    def _begin(self) -> None:
        executable = find_agy_executable()
        if not executable:
            self.fail(Problem(
                tr("Install the Antigravity CLI"),
                tr("UsageLoop reads your limits through Google’s command-line tool. Install it and sign in, then check again."),
                tr("Get the Antigravity CLI"), "install"))
            return
        self.executable = str(executable)
        self.timeout.start(20000)
        self._start(["--version"])

    def _start(self, args):
        process = self.process = QProcess(self)
        env = QProcessEnvironment()
        for key in ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "APPDATA", "LOCALAPPDATA",
                    "TEMP", "TMP", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "LANG", "HTTPS_PROXY",
                    "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR"):
            if key in os.environ:
                env.insert(key, os.environ[key])
        env.insert("AGY_CLI_DISABLE_AUTO_UPDATE", "true")
        env.insert("NO_COLOR", "1")
        process.setProcessEnvironment(env)
        # Keep workspace discovery away from projects and the shared temp root.
        workspace = QTemporaryDir()
        if not workspace.isValid():
            self._fail()
            return
        process.setWorkingDirectory(workspace.path())
        process.destroyed.connect(lambda: workspace.remove())
        process.setStandardInputFile(QProcess.nullDevice())
        process.setStandardErrorFile(QProcess.nullDevice())
        process.errorOccurred.connect(lambda _: self._fail() if self.process is process else None)
        process.readyReadStandardOutput.connect(
            lambda: self._fail() if self.process is process and process.bytesAvailable() > 262144 else None)
        process.finished.connect(lambda code, status: self._finish(process, code, status, args))
        process.start(self.executable, args)

    def _finish(self, process, code, status, args):
        if self.process is not process:
            return
        if code or status != QProcess.ExitStatus.NormalExit or process.bytesAvailable() > 262144:
            self._fail()
            return
        output = bytes(process.readAllStandardOutput())
        self.process = None
        process.deleteLater()
        if args == ["--version"]:
            version = parse_version(output)
            if version is not None and version >= MINIMUM_VERSION:
                self._start(["usage", "--json"])
                return
            detail = (
                tr("Couldn’t read the Antigravity CLI version. Run “agy update”, then try again.") if version is None
                else tr("Antigravity CLI {0} is too old. Run “agy update” to get {1} or later, then try again.").format(
                    version_text(version), version_text(MINIMUM_VERSION)))
            self.fail(Problem(tr("Update the Antigravity CLI"), detail, kind="install", action=tr("Check again")))
            return
        now = time.time()
        try:
            buckets = parse_usage_payload(output, now)
        except (ValueError, OverflowError, OSError, RecursionError):
            self._fail()
            return
        self.present(buckets, now)

    def view(self, now: float, group: str = "Gemini") -> ProviderView:
        windows = []
        for bucket in self.buckets:
            if bucket.group != group:
                continue
            # A full, unused limit reports a deadline that moves with every
            # check. Showing it would look like a clock that is running.
            reset = None if bucket.remaining == 100 else bucket.reset_at
            windows.append(WindowView(
                "five_hour" if bucket.window == "5h" else "weekly", bucket.remaining, reset,
                idle_hint=tr("The countdown starts with first use")))
        return self._view(
            tuple(windows), now, checking=tr("Checking Antigravity…"),
            ready=(tr("Ready to check"),
                   tr("UsageLoop reads your limits through the Antigravity CLI. Checking uses none of your allowance.")))

    def partner_view(self, now: float) -> ProviderView:
        """Claude and GPT through Google. A separate allowance from a Claude plan."""
        return self.view(now, "Claude / GPT")

