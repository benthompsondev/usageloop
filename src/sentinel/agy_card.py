"""Manual Antigravity checks, separate from Codex's worker and timer policy."""
import os
import tempfile
import time

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from .activity import activity_time
from .agy import Bucket, compatible_version, find_agy_executable, parse_usage_payload
from .i18n import tr
from .ui_components import MeterBar, make_surface_card, set_button_icon
from .usage_snapshot import _time_left, window_label


class AntigravityCard:
    def __init__(self, enabled: bool):
        self.card, layout = make_surface_card(tr("Antigravity · Gemini"), icon="layers")
        self.rows = {}
        for window, key in (("5h", "five_hour"), ("weekly", "weekly")):
            label = QLabel()
            label.setWordWrap(True)
            meter = MeterBar(8)
            meter.setAccessibleName(window_label(key))
            layout.addWidget(label)
            layout.addWidget(meter)
            self.rows[window] = (label, meter)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setProperty("muted", True)
        layout.addWidget(self.status)
        self.button = QPushButton(tr("Check Antigravity"))
        self.button.setObjectName("secondaryButton")
        set_button_icon(self.button, "refresh")
        self.button.clicked.connect(self.check)
        layout.addWidget(self.button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.process = None
        self.timeout = QTimer(self.card)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self._fail)
        QApplication.instance().aboutToQuit.connect(self.cancel)
        self.set_enabled(enabled)

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.cancel()
        self.card.setVisible(enabled)
        self._clear(tr("Manual checks only. Scheduling applies to Codex."))

    def _clear(self, message):
        self.buckets = ()
        for label, meter in self.rows.values():
            label.hide()
            meter.hide()
        self.status.setText(message)

    def cancel(self):
        self.timeout.stop()
        process, self.process = self.process, None
        if process is not None:
            process.kill()
            process.deleteLater()
        self.button.setEnabled(self.enabled)

    def _fail(self):
        self.cancel()
        self._clear(tr("Couldn’t read Gemini limits. Check your CLI version and sign-in."))

    def check(self):
        if not self.enabled or self.process is not None:
            return
        self._clear(tr("Checking Antigravity…"))
        executable = find_agy_executable()
        if not executable:
            self._clear(tr("Install Antigravity CLI 1.5.22 or later and sign in."))
            return
        self.button.setEnabled(False)
        self.executable = str(executable)
        self.timeout.start(20000)
        self._start(["--version"])

    def _start(self, args):
        process = self.process = QProcess(self.card)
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
        process.setWorkingDirectory(tempfile.gettempdir())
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
            if compatible_version(output):
                self._start(["usage", "--json"])
            else:
                self.cancel()
                self._clear(tr("Install Antigravity CLI 1.5.22 or later and sign in."))
            return
        now = time.time()
        try:
            buckets = parse_usage_payload(output, now)
        except (ValueError, OverflowError, OSError, RecursionError):
            self._fail()
            return
        self.cancel()
        self.present(buckets, now)

    def present(self, buckets: tuple[Bucket, ...], now: float):
        if not self.enabled:
            return
        self._clear(tr("Last checked: {0}").format(activity_time(now)))
        self.checked = now
        self.buckets = buckets
        self.tick(now)

    def tick(self, now):
        if not self.buckets:
            return
        if (not 0 <= now - self.checked < 900
                or any(b.reset_at is not None and b.reset_at <= now for b in self.buckets)):
            self._clear(tr("Check Antigravity again for current limits."))
            return
        for bucket in self.buckets:
            label, meter = self.rows[bucket.window]
            title = window_label("five_hour" if bucket.window == "5h" else "weekly")
            value = tr("{0:g}% remaining").format(bucket.remaining)
            parts = [title, value]
            if bucket.reset_at is not None:
                parts.append(tr("Reset in {0}").format(_time_left(bucket.reset_at - now)))
            label.setText(" · ".join(parts))
            meter.setValue(round(bucket.remaining))
            meter.setProperty("low", bucket.remaining <= 20)
            label.show()
            meter.show()
