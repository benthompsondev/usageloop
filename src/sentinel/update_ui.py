"""Qt view for the user-initiated, checksum-gated update flow."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .i18n import tr

from .host import platform_label
from .install_ownership import Installation, detect_installation
from .linux_update import (
    LinuxUpdateError,
    StagedUpdate,
    apply_update,
    default_install_prefix,
    install_command,
    is_managed_install,
    stage_update,
)
from .product import PRODUCT
from .updates import (
    GitHubReleaseUpdater,
    ReleaseInfo,
    UpdateCheckResult,
    UpdateError,
    VerifiedInstaller,
)


def package_update_text(manager: str | None) -> str:
    """How to update a copy a package manager owns. The app never runs these."""
    if manager == "aur":
        return tr("This copy came from the AUR package usageloop-bin. Update it with your AUR "
                  "helper, or rebuild the package. UsageLoop won’t install updates here, so you "
                  "don’t end up with a second copy.")
    if manager == "scoop":
        return tr("Scoop installed this copy. Quit UsageLoop, then run “scoop update usageloop”. "
                  "UsageLoop won’t install updates here, so you don’t end up with a second copy.")
    return tr("A package manager installed this copy. Update it the same way you installed it. "
              "UsageLoop won’t install updates here, so you don’t end up with a second copy.")


class UpdateSignals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class UpdateWorker(QRunnable):
    def __init__(self, action: str, operation: Callable[[], object]):
        super().__init__()
        self.action = action
        self.operation = operation
        self.signals = UpdateSignals()

    def run(self) -> None:
        try:
            result = self.operation()
        except (UpdateError, LinuxUpdateError) as exc:
            self.signals.failed.emit(self.action, str(exc))
        except Exception:
            self.signals.failed.emit(
                self.action, tr("The update step stopped unexpectedly. Your current app was not changed.")
            )
        else:
            self.signals.completed.emit(self.action, result)


class UpdatePanel(QFrame):
    installer_launched = Signal()

    def __init__(
        self,
        updater: GitHubReleaseUpdater | None = None,
        *,
        confirm_install: Callable[[str], bool] | None = None,
        parent: QWidget | None = None,
        platform_name: str | None = None,
        managed_install: bool | None = None,
        installation: Installation | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("surfaceCard")
        self.updater = updater or GitHubReleaseUpdater()
        self.confirm_install = confirm_install or self._confirm_install
        self.thread_pool = QThreadPool.globalInstance()
        self.release: ReleaseInfo | None = None
        self.installer: VerifiedInstaller | None = None
        self.staged: StagedUpdate | None = None
        self.state = "idle"
        self._checking_model_support = False
        self.platform_name = platform_name or platform_label()
        self.is_windows = self.platform_name == "Windows"
        # A copy running from an extracted tarball is not the one install.sh
        # manages, so it is offered the command instead of a button that would
        # quietly create a second installation somewhere else.
        self.managed_install = (
            is_managed_install() if managed_install is None else managed_install
        )
        # A package manager's copy, or a Windows copy that setup didn't
        # install, is never handed an installer: that adds a second copy.
        self.installation = installation or detect_installation()
        self.artifact_noun = "installer" if self.is_windows else "update"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(10)
        title = QLabel(tr("Updates"))
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        copy = QLabel(
            tr("GitHub is checked only when you press the button. Update traffic is separate "
            "from Codex and cannot use subscription quota.")
        )
        copy.setObjectName("updateIntro")
        copy.setProperty("muted", True)
        copy.setWordWrap(True)
        layout.addWidget(copy)

        installed = QLabel(tr('Installed version  {0}').format(PRODUCT.version))
        installed.setObjectName("secondaryMetric")
        layout.addWidget(installed)
        self.state_label = QLabel(tr("No update check has run."))
        self.state_label.setObjectName("updateState")
        self.state_label.setWordWrap(True)
        # Update instructions can include a command to copy.
        self.state_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.state_label)
        self.notes_label = QLabel()
        self.notes_label.setTextFormat(Qt.TextFormat.PlainText)
        self.notes_label.setProperty("muted", True)
        self.notes_label.setWordWrap(True)
        self.notes_label.setVisible(False)

        actions = QHBoxLayout()
        self.action_button = QPushButton(tr("Check for updates"))
        self.action_button.setObjectName("primaryButton")
        self.action_button.clicked.connect(self._primary_action)
        self.dismiss_button = QPushButton(tr("Not now"))
        self.dismiss_button.clicked.connect(self.reset)
        self.dismiss_button.setVisible(False)
        actions.addWidget(self.action_button)
        actions.addWidget(self.dismiss_button)
        actions.addStretch()
        layout.addLayout(actions)
        # Release notes can be long. Keep the next action above them, including
        # at the minimum window height and with translated copy.
        layout.addWidget(self.notes_label)

    def _primary_action(self) -> None:
        if self.state in {"idle", "latest", "error", "no_release", "package"}:
            self.start_check()
        elif self.state == "portable":
            if self.release is not None:
                QDesktopServices.openUrl(QUrl(self.release.page_url))
        elif self.state == "available":
            self.start_download()
        elif self.state == "downloaded":
            self.start_install()
        elif self.state == "manual":
            self._copy_install_command()

    def _download_operation(self) -> object:
        """Fetch and verify, and on Linux unpack under our own validation."""
        release = self.release
        if release is None:
            raise UpdateError(tr("There is no checked release to download."))
        verified = self.updater.download(release)
        if self.is_windows:
            return verified
        return stage_update(
            verified.path,
            version=release.version,
            staging_root=verified.path.parent,
        )

    def _copy_install_command(self) -> None:
        if self.staged is None:
            return
        clipboard = QApplication.clipboard()
        if clipboard is None:
            self.action_button.setText(tr("Copy failed"))
            return
        clipboard.setText(" ".join(install_command(self.staged)))
        self.action_button.setText(tr("Copied"))

    def start_check(self) -> None:
        if self.state not in {"idle", "latest", "error", "no_release", "package", "portable"}:
            return
        self._set_busy("checking", tr("Checking GitHub…"))
        worker = UpdateWorker("check", self.updater.check)
        worker.signals.completed.connect(self._operation_completed)
        worker.signals.failed.connect(self._operation_failed)
        self.thread_pool.start(worker)

    def start_model_support_check(self) -> None:
        if self.state not in {"idle", "latest", "error", "no_release"}:
            return
        self._checking_model_support = True
        self.start_check()

    def start_download(self) -> None:
        if self.release is None:
            return
        self._set_busy(
            "downloading",
            tr("Downloading and verifying the Windows installer…")
            if self.is_windows
            else tr("Downloading and verifying the Linux archive…"),
        )
        worker = UpdateWorker("download", self._download_operation)
        worker.signals.completed.connect(self._operation_completed)
        worker.signals.failed.connect(self._operation_failed)
        self.thread_pool.start(worker)

    def start_install(self) -> None:
        if self.release is None:
            return
        if not self.is_windows:
            self._start_linux_install()
            return
        if self.installer is None:
            return
        try:
            confirmed = self.confirm_install(self.release.version)
        except Exception:
            self._operation_failed(
                "install",
                tr("The install confirmation could not be opened. Try again."),
            )
            return
        if not confirmed:
            return
        try:
            self.updater.launch_installer(self.installer)
        except UpdateError as exc:
            self._operation_failed("install", str(exc))
            return
        except Exception:
            self._operation_failed(
                "install",
                tr("The verified installer could not be started. Your current app is still running."),
            )
            return
        self._set_state(
            "launching",
            tr("Installer started. This app will close so Windows can finish the update."),
            status="success",
        )
        self.action_button.setEnabled(False)
        self.installer_launched.emit()

    def _operation_completed(self, action: str, result: object) -> None:
        if action == "check":
            if not isinstance(result, UpdateCheckResult):
                self._operation_failed(action, tr("GitHub returned an unsupported release result."))
                return
            if result.status == "no_release":
                self.release = None
                self._set_state(
                    "no_release",
                    tr("No public release is available yet. Your installed app was not changed."),
                )
                self.action_button.setText(tr("Check again"))
                return
            if result.status == "no_artifact":
                self.release = None
                unavailable = result.unavailable
                version = getattr(unavailable, "version", tr("A newer version"))
                self._set_state(
                    "no_release",
                    (tr('Version {0} is published, but it does not include a {1} download yet. Your installed app was not changed.').format(version, self.platform_name)),
                )
                self.action_button.setText(tr("Check again"))
                return
            if result.status == "latest":
                self.release = None
                message = tr('You are on the latest version ({0}).').format(PRODUCT.version)
                if self._checking_model_support:
                    message += (
                        tr(" Support for the changed Codex model lineup may require "
                        "a future UsageLoop update.")
                    )
                self._set_state(
                    "latest",
                    message,
                    status="success",
                )
                self.action_button.setText(tr("Check again"))
                return
            if result.status != "update_available" or not isinstance(result.release, ReleaseInfo):
                self._operation_failed(action, tr("GitHub returned an unsupported release result."))
                return
            release = result.release
            self.release = release
            available = tr('Version {0} is available.').format(release.version)
            if self.installation.kind == "package":
                self._set_state("package", available + "\n\n" + package_update_text(self.installation.manager),
                                status="success")
                self.action_button.setText(tr("Check again"))
                self.dismiss_button.setVisible(True)
                return
            if self.is_windows and self.installation.kind == "portable":
                self._set_state("portable", available + "\n\n" + tr(
                    "Setup didn’t install this copy, so UsageLoop can’t update it in place. The "
                    "installer on the release page adds a separate copy. If you use it, quit "
                    "UsageLoop first and delete this copy afterwards. Your settings and history "
                    "are kept."), status="success")
                self.action_button.setText(tr("Open release page"))
                self.dismiss_button.setVisible(True)
                return
            self._set_state("available", available, status="success")
            if release.notes:
                self.notes_label.setText(
                    tr("What changed\n") + "\n".join(f'• {note}' for note in release.notes)
                )
                self.notes_label.setVisible(True)
            self.action_button.setText(
                tr("Download installer" if self.is_windows else "Download update")
            )
            self.dismiss_button.setVisible(True)
            return
        if action == "download" and isinstance(result, VerifiedInstaller):
            self.installer = result
            if self.is_windows:
                self._set_state(
                    "downloaded",
                    tr("Installer downloaded and its SHA-256 checksum matched the release."),
                    status="success",
                )
                self.action_button.setText(tr("Install update"))
                self.dismiss_button.setVisible(True)
                return
            self._operation_failed(action, tr("The update result was not understood."))
            return
        if action == "download" and isinstance(result, StagedUpdate):
            self.staged = result
            if self.managed_install:
                self._set_state(
                    "downloaded",
                    tr("Update downloaded, its SHA-256 checksum matched the release, and it "
                    "unpacked cleanly. Installing will close UsageLoop and reopen it."),
                    status="success",
                )
                self.action_button.setText(tr("Install and restart"))
            else:
                # Not our installation to replace. Say exactly what to run,
                # and that it installs a separate copy rather than this one.
                self._set_state(
                    "manual",
                    tr("Update downloaded and its SHA-256 checksum matched the release. This "
                    "copy isn’t the one install.sh manages, so this command installs a "
                    "separate copy in {0}:").format(default_install_prefix())
                    + "\n\n" + " ".join(install_command(result)) + "\n\n"
                    + tr("Quit UsageLoop first. Then remove this copy, and turn on launch at "
                         "sign-in in the new one if you use it. Your settings and history are kept."),
                    status="success",
                )
                self.action_button.setText(tr("Copy command"))
            self.dismiss_button.setVisible(True)
            return
        self._operation_failed(action, tr("The update result was not understood."))

    def _start_linux_install(self) -> None:
        staged = self.staged
        release = self.release
        if staged is None or release is None:
            return
        try:
            confirmed = self.confirm_install(release.version)
        except Exception:
            self._operation_failed(
                "install", tr("The install confirmation could not be opened. Try again.")
            )
            return
        if not confirmed:
            return
        try:
            apply_update(staged)
        except LinuxUpdateError as exc:
            self._operation_failed("install", str(exc))
            return
        except Exception:
            self._operation_failed(
                "install",
                tr("The update could not be started. Your current app is still running."),
            )
            return
        self._set_state(
            "launching",
            tr("Installing. UsageLoop will close and reopen on the new version."),
            status="success",
        )
        self.action_button.setEnabled(False)
        self.installer_launched.emit()

    def _operation_failed(self, _action: str, message: str) -> None:
        self._set_state("error", message, status="error")
        self.action_button.setText(tr("Try again"))
        self.dismiss_button.setVisible(False)

    def _set_busy(self, state: str, message: str) -> None:
        self._set_state(state, message)
        self.action_button.setText(tr("Working…"))
        self.action_button.setEnabled(False)
        self.dismiss_button.setVisible(False)

    def _set_state(self, state: str, message: str, *, status: str = "") -> None:
        self.state = state
        self.state_label.setText(tr(message))
        self.state_label.setProperty("status", status)
        self.state_label.style().unpolish(self.state_label)
        self.state_label.style().polish(self.state_label)
        self.action_button.setEnabled(True)

    def reset(self) -> None:
        self._checking_model_support = False
        self.release = None
        self.installer = None
        self.staged = None
        self.notes_label.clear()
        self.notes_label.setVisible(False)
        self.dismiss_button.setVisible(False)
        self._set_state("idle", tr("No update check has run."))
        self.action_button.setEnabled(True)
        self.action_button.setText(tr("Check for updates"))

    def _confirm_install(self, version: str) -> bool:
        answer = QMessageBox.question(
            self,
            tr('Install {0} update?').format(PRODUCT.display_name),
            tr('The verified installer for version {0} is ready. {1} will close and the normal per-user setup window will open.').format(version, PRODUCT.display_name)
            if self.is_windows else
            tr("Version {0} is available.").format(version) + "\n\n" +
            tr("Update downloaded, its SHA-256 checksum matched the release, and it "
               "unpacked cleanly. Installing will close UsageLoop and reopen it."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        return answer == QMessageBox.StandardButton.Yes
