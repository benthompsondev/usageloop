"""One read-only Antigravity snapshot shared by the dashboard, tray and mini view."""
import os
import time

from PySide6.QtCore import QProcess, QProcessEnvironment, QTemporaryDir, QTimer
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .activity import activity_time
from .agy import (Bucket, MINIMUM_VERSION, find_agy_executable, parse_usage_payload, parse_version,
                  version_text)
from .i18n import tr
from .ui_components import MeterBar, make_surface_card, set_button_icon
from .usage_snapshot import _time_left, window_label


GROUPS = ("Gemini", "Claude / GPT")
REFRESH_SECONDS = 600
STALE_SECONDS = 900


class AntigravityCard:
    def __init__(self, enabled: bool, background: bool = False):
        self.card, layout = make_surface_card("Antigravity", icon="layers")
        self.rows = {}
        self.panels = {}
        self.headings = {}
        self.columns = QHBoxLayout()
        self.columns.setSpacing(24)
        layout.addLayout(self.columns)
        for group in GROUPS:
            panel = self.panels[group] = QWidget()
            group_layout = QVBoxLayout(panel)
            group_layout.setContentsMargins(0, 0, 0, 0)
            group_layout.setSpacing(9)
            self.columns.addWidget(panel, 1)
            heading = self.headings[group] = QLabel()
            heading.setObjectName("secondaryMetric")
            group_layout.addWidget(heading)
            for window in ("5h", "weekly"):
                label = QLabel()
                label.setWordWrap(True)
                meter = MeterBar(8)
                group_layout.addWidget(label)
                group_layout.addWidget(meter)
                self.rows[group, window] = (label, meter)
        self.setup_status = QLabel()
        self.setup_status.setWordWrap(True)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setProperty("muted", True)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addWidget(self.status, 1)
        self.button = QPushButton(tr("Check Antigravity limits"))
        self.button.setObjectName("secondaryButton")
        set_button_icon(self.button, "refresh")
        self.button.clicked.connect(self.check)
        actions.addWidget(self.button)
        self.process = None
        self.timeout = QTimer(self.card)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self._fail)
        QApplication.instance().aboutToQuit.connect(self.cancel)
        self.set_enabled(enabled, background)

    def set_enabled(self, enabled: bool, background: bool = False):
        self.needs_cli = False
        self.enabled = enabled
        self.background = enabled and background
        self.next_read = 0.0
        self.cancel()
        self.card.setVisible(enabled)
        self._clear(tr("Check your limits with the signed-in Antigravity CLI."))

    def set_background(self, enabled: bool):
        self.background = self.enabled and enabled
        if self.background:
            self.next_read = 0.0
        elif self.process is not None and self.automatic_read:
            self.cancel()
            self._clear(tr("Check your limits with the signed-in Antigravity CLI."))

    def _clear(self, message):
        self.buckets = ()
        for group, panel in self.panels.items():
            self.headings[group].clear()
            panel.hide()
        for label, meter in self.rows.values():
            label.clear()
            label.setToolTip("")
            label.hide()
            meter.reset()
            meter.setAccessibleName("")
            meter.hide()
        self.status.setText(message)
        self.setup_status.setText(message)

    def cancel(self):
        self.timeout.stop()
        process, self.process = self.process, None
        if process is not None:
            process.kill()
            process.deleteLater()
        self.button.setEnabled(self.enabled)

    def _fail(self):
        self.cancel()
        self._clear(tr("Couldn’t read Antigravity limits. Check your CLI version and sign-in."))

    def check(self, *, automatic=False):
        if not self.enabled or self.process is not None:
            return
        self.automatic_read = automatic
        self.next_read = time.monotonic() + REFRESH_SECONDS
        self._clear(tr("Checking Antigravity…"))
        executable = find_agy_executable()
        self.needs_cli = not executable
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
            self.cancel()
            self.needs_cli = True
            self._clear(
                tr("Couldn’t read the Antigravity CLI version. Run “agy update”, then try again.") if version is None
                else tr("Antigravity CLI {0} is too old. Run “agy update” to get {1} or later, then try again.").format(
                    version_text(version), version_text(MINIMUM_VERSION)))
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
        self.setup_status.setText(tr("Monitoring ready") + " · " + self.status.text())
        self.checked = now
        self.buckets = buckets
        self.tick(now)

    def tick(self, now):
        if self.background and self.process is None and time.monotonic() >= self.next_read:
            self.check(automatic=True)
        if not self.buckets:
            return
        if not 0 <= now - self.checked < STALE_SECONDS:
            self._clear(tr("Check Antigravity again for current limits."))
            return
        current = tuple(b for b in self.buckets if b.reset_at is None or b.reset_at > now)
        if current != self.buckets:
            self._clear(tr("Check Antigravity again for current limits."))
            self.buckets = current
        for bucket in self.buckets:
            self.headings[bucket.group].setText(bucket.group)
            self.panels[bucket.group].show()
            label, meter = self.rows[bucket.group, bucket.window]
            title = window_label("five_hour" if bucket.window == "5h" else "weekly")
            parts = [title, tr("{0:g}% remaining").format(bucket.remaining)]
            left = bucket.countdown(now)
            if left:
                parts.append(tr("Reset in {0}").format(_time_left(left)))
            elif bucket.remaining == 100 and bucket.reset_at:
                parts.append(tr("No usage reported"))
            else:
                parts.append(tr("Start unconfirmed") if bucket.remaining == 100 else tr("Reset time unavailable"))
            label.setText(" · ".join(parts))
            label.setToolTip(activity_time(bucket.reset_at) if left else "")
            meter.setAccessibleName(bucket.group + " · " + title)
            meter.setValue(round(bucket.remaining))
            meter.setProperty("low", bucket.remaining <= 20)
            label.show()
            meter.show()

    def summaries(self, now: float) -> list[str]:
        if not self.enabled:
            return []
        lines = []
        for group in GROUPS:
            values = []
            for b in self.buckets:
                if (b.group != group or not 0 <= now - self.checked < STALE_SECONDS
                        or (b.reset_at is not None and b.reset_at <= now)):
                    continue
                period = tr("5-hour") if b.window == "5h" else tr("Weekly")
                text = f"{period} {b.remaining:g}%"
                # The full dashboard keeps both countdowns. Quick views stay compact.
                values.append(text)
            if values:
                lines.append(group + " · " + " · ".join(values))
        return lines or [self.status.text()]
