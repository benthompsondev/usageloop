"""UsageLoop desktop entry point."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from PySide6.QtCore import QThreadPool, QTimer, Qt
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget

from .app_controller import ApplicationController
from .app_state import AppStateStore, ProviderViewState, app_data_root
from .desktop import DesktopShell, MainWindow, OperationWorker
from .history import SafeHistory
from .host import is_windows
from .i18n import configure_language
from .product import PRODUCT
from .providers import CodexProvider
from .agy_runtime import AgyProvider
from .single_instance import ActivationChannel, InstanceCoordinator, SingleInstanceGuard
from .startup import create_startup_manager, reconcile_startup_preference


ORIGINAL_USAGELOOP_CODEX_MUTEX = r"Local\UsageLoop-907EA79E-18FD-4A38-BBD0-35FF22D0BD82"


def _startup_manager():
    executable = Path(sys.executable).absolute()
    if getattr(sys, "frozen", False):
        return create_startup_manager(str(executable))
    if is_windows():
        windowless = executable.with_name("pythonw.exe")
        if windowless.is_file():
            executable = windowless
    return create_startup_manager(str(executable), arguments=("-m", "sentinel.app"))


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=Path(PRODUCT.executable_name).stem)
    parser.add_argument(
        "--background",
        action="store_true",
        help="Start in the system tray without opening the main window.",
    )
    parser.add_argument("--activation-smoke", help=argparse.SUPPRESS)
    parser.add_argument("--ui-acceptance", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--activation-smoke-auto-hide", action="store_true", help=argparse.SUPPRESS
    )
    return parser


def _run_activation_smoke(
    application: QApplication, name: str, *, background: bool, auto_hide: bool
) -> int:
    """Packaged Windows acceptance path. It never constructs a provider."""
    guard = SingleInstanceGuard(f"Local\\UsageLoop-activation-smoke-{name}")
    channel = ActivationChannel(f"UsageLoop-activation-smoke-{name}")
    if not InstanceCoordinator(guard, channel).claim(background=background):
        return 0
    window = QWidget()
    window.setWindowTitle("UsageLoop activation smoke")
    window.resize(420, 180)

    def restore() -> None:
        window.showNormal()
        window.raise_()
        window.activateWindow()

    channel.activation_requested.connect(restore)
    application._sentinel_window = window  # type: ignore[attr-defined]
    application._sentinel_instance_guard = guard  # type: ignore[attr-defined]
    application._sentinel_activation_channel = channel  # type: ignore[attr-defined]
    if not background:
        window.show()
        if auto_hide:
            QTimer.singleShot(500, window.hide)
    return application.exec()


def main(argv: list[str] | None = None) -> int:
    args = create_parser().parse_args(argv)
    application = QApplication.instance() or QApplication(sys.argv[:1])
    if args.ui_acceptance:
        # The installed bundle exercises its real pages with synthetic data.
        # This path returns before production IPC, settings or providers exist.
        from .packaged_acceptance import run_ui_acceptance
        return run_ui_acceptance(application, args.ui_acceptance)
    if args.activation_smoke:
        return _run_activation_smoke(
            application,
            args.activation_smoke,
            background=args.background,
            auto_hide=args.activation_smoke_auto_hide,
        )
    instance_guard = SingleInstanceGuard(PRODUCT.single_instance_name)
    activation_channel = ActivationChannel(PRODUCT.single_instance_name)
    coordinator = InstanceCoordinator(instance_guard, activation_channel)
    if not coordinator.claim(background=args.background):
        return 0
    configure_language()
    application.setApplicationName(PRODUCT.display_name)
    application.setApplicationVersion(PRODUCT.version)
    application.setOrganizationName(PRODUCT.publisher)
    application.setStyle("Fusion")

    data_root = app_data_root()
    original_codex_guard = SingleInstanceGuard(ORIGINAL_USAGELOOP_CODEX_MUTEX)
    original_codex_available = original_codex_guard.acquire()
    codex_history = SafeHistory(data_root / "codex.jsonl")
    agy_history = SafeHistory(data_root / "agy-gemini.jsonl")
    diagnostics_history = SafeHistory(data_root / "diagnostics.jsonl")
    providers = [
        CodexProvider(history=codex_history, automation_gate=lambda: original_codex_available),
        AgyProvider(history=agy_history),
    ]
    controller = ApplicationController(
        providers, AppStateStore(), error_history=diagnostics_history
    )
    application._sentinel_instance_guard = instance_guard  # type: ignore[attr-defined]
    application._sentinel_original_codex_guard = original_codex_guard  # type: ignore[attr-defined]
    application._sentinel_activation_channel = activation_channel  # type: ignore[attr-defined]
    foreground_requested = not args.background
    shell: DesktopShell | None = None
    startup_error: Exception | None = None

    def activate() -> None:
        nonlocal foreground_requested
        foreground_requested = True
        if shell is not None:
            shell.restore_window()

    def finish_startup(detections: dict[str, ProviderViewState]) -> None:
        nonlocal shell
        controller.start(detections)
        startup = _startup_manager()
        try:
            normalized_startup = reconcile_startup_preference(
                controller.settings.start_with_windows, startup
            )
            if normalized_startup != controller.settings.start_with_windows:
                durable_startup = controller.settings.start_with_windows
                if not controller.set_start_with_windows(normalized_startup):
                    startup.set_enabled(durable_startup)
        except OSError:
            # Startup registration is optional and can be retried in Settings.
            pass
        window = MainWindow(
            controller,
            {provider.provider_id: provider for provider in providers},
            startup,
        )
        shell = DesktopShell(window)
        tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        application.setQuitOnLastWindowClosed(not tray_available)
        application._sentinel_window = window  # type: ignore[attr-defined]
        application._sentinel_shell = shell  # type: ignore[attr-defined]
        if foreground_requested or not tray_available:
            window.show()

    def on_detected(_provider_id: str, detections: dict[str, ProviderViewState]) -> None:
        nonlocal startup_error
        try:
            finish_startup(detections)
        except Exception as exc:
            startup_error = exc
            application.exit(1)

    activation_channel.activation_requested.connect(activate)
    worker = OperationWorker("codex", controller.detect_local_states)
    worker.signals.completed.connect(on_detected, Qt.ConnectionType.QueuedConnection)
    worker.signals.failed.connect(lambda *_: application.exit(1), Qt.ConnectionType.QueuedConnection)
    QThreadPool.globalInstance().start(worker)
    exit_code = application.exec()
    if startup_error is not None:
        raise startup_error
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
