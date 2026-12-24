"""Entry point for a side-by-side review build.

The preview has its own name, data folder, startup entry, language setting and
single-instance lock, so it can run next to an installed copy. It never starts a
Codex or Gemini window: the installed copy may hold the same schedule, and two
copies could each send a request at the same moment.

It is also the only build that offers Claude schedules. Released apps don't, so
there is no second copy to clash with. Nothing starts until someone saves one.
"""

from dataclasses import replace
import sys

SIMULATE = "--simulate" in sys.argv
if SIMULATE:
    import simulation

    sys.argv.remove("--simulate")
    simulation.install()  # Before anything else reads the clock.

from sentinel import product

product.PRODUCT = replace(
    product.PRODUCT, display_name="UsageLoop Preview", executable_name="UsageLoop Preview.exe",
    app_data_folder="UsageLoop Preview", legacy_app_data_folder="UsageLoop Preview",
    legacy_install_folder="UsageLoop Preview", app_id="{{5B0B7C1E-6E0D-4F0B-9C3B-1B7A6C7B1710}",
)

# Everything below reads the identity above while it is imported.
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from sentinel import i18n  # noqa: E402
from sentinel.agy_controls import AgyControls  # noqa: E402
from sentinel.app import main  # noqa: E402
from sentinel.claude_controls import ClaudeControls  # noqa: E402
from sentinel.desktop import MainWindow  # noqa: E402

SENDS = {"bootstrap", "rollover"}
HELD = ("This preview doesn’t start {0} windows, so it can never send a second request beside your installed "
        "UsageLoop. Everything else here is real.")


class PreviewSettings(QSettings):
    def __init__(self, organization: str, _name: str):
        super().__init__(organization, "UsageLoop Preview")


def hold_starts() -> None:
    start_operation, run = MainWindow._start_operation, AgyControls.run

    def held_operation(self, provider_id, action, **options):
        if action not in SENDS:
            start_operation(self, provider_id, action, **options)

    def held_question(self) -> bool:
        QMessageBox.information(self, product.PRODUCT.display_name, HELD.format("Codex"))
        return False

    def held_run(self, mode, opportunity=None, pending=None):
        if mode in SENDS:
            self.notice = HELD.format("Gemini")
            self.render()
        else:
            run(self, mode, opportunity, pending)

    MainWindow._start_operation = held_operation
    MainWindow._confirm_enable = MainWindow._confirm_bootstrap = held_question
    AgyControls.run = held_run


i18n.QSettings = PreviewSettings
ClaudeControls.offered = True
hold_starts()

if __name__ == "__main__":
    raise SystemExit(simulation.run() if SIMULATE else main())
