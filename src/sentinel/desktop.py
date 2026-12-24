"""PySide6 desktop shell, navigation, background work, and tray lifecycle."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import time
from typing import Callable

from PySide6.QtCore import (
    QEvent,
    QObject,
    QRunnable,
    QSignalBlocker,
    QSize,
    QTime,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QCloseEvent, QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QBoxLayout,
    QStyle,
    QStyleOptionComboBox,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .i18n import LANGUAGES, format_datetime, language_preference, save_language, tr

from .agy_controls import AgyControls
from .agy_usage import AntigravityReader, INSTALL_URL as AGY_INSTALL_URL
from .app_controller import ApplicationController, detect_provider
from .activity import RecentStartsDialog, activity_time
from .allowance_guide import AllowanceGuide
from .allowance_history import AllowanceHistory, forecast, recent_use
from .app_state import (
    AppSettings,
    ProviderViewState,
    automation_decision,
    format_countdown,
)
from .chain import WEEKLY_PROTECTION_PERCENT
from .claude_controls import ClaudeControls
from .claude_usage import ClaudeReader, INSTALL_URL as CLAUDE_INSTALL_URL
from .branding import make_app_icon, render_mark
from .host import platform_label
from .monitoring import (
    MonitoringNoticeLog, MonitoringSettings, MonitoringSnapshot, bucket_notices, monitor_notices,
)
from .overview import CodexRow, Overview, ProviderDetails, codex_schedule, codex_view, headline
from .product import PRODUCT
from .presentation import operational_presentation
from .provider_runtime import ProviderOperationResult
from .provider_view import (
    UsageCard, UsageStrip, WindowView, checked_time, named_label, percent_text, repolish, short_label, summary_line,
)
from .providers import CompatibilityResult
from .schedule import CONTINUOUS, DAILY, WEEKLY
from .diagnostics import ConnectionStatus, describe_connection, describe_failure, technical_summary
from .history import HistoryStateError
from .history_page import StartHistory, codex_rows, provider_rows
from .ui_components import (
    Choice,
    Disclosure,
    ElidingLabel,
    MeterBar,
    ProviderCard,
    RowButton,
    ScheduleCard,
    StatusGlyph,
    StatusPill,
    TimeEntry,
    ToggleSwitch,
    page_scroll,
    screen_ratio,
    icon_label,
    set_button_icon,
    vertical_rule,
    daily_schedule_example,
    make_surface_card,
    present_provider_state,
    weekly_schedule_preview_details,
    pause_until_text,
    automatic_start_history_copy,
    _schedule_time,
)
from .ui_icons import make_icon
from .ui_theme import PROVIDERS, TOKENS, desktop_stylesheet
from .schedule_check import (
    PcSettings, ScheduleCheckDialog, StartupNote, codex_item, headline as check_headline, open_power_settings,
    open_startup_settings, pc_items, provider_item,
)
from .startup import StartupState
from .welcome import WelcomeDialog
from .update_ui import UpdatePanel
from .updates import GitHubReleaseUpdater
from .usage_snapshot import (
    MiniUsageWindow, MonitoringOptions, UsageCards, UsageSnapshotDialog,
    advice_text, plan_label, tray_allowance, tray_resets, window_label,
)


class WorkerSignals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class OperationWorker(QRunnable):
    def __init__(self, provider_id: str, operation: Callable[[], object]):
        super().__init__()
        self.provider_id = provider_id
        self.operation = operation
        self.signals = WorkerSignals()

    def run(self) -> None:
        try:
            result = self.operation()
        except Exception as exc:
            category = getattr(exc, "category", "unexpected_error")
            self.signals.failed.emit(self.provider_id, str(category))
            return
        self.signals.completed.emit(self.provider_id, result)


@dataclass(frozen=True)
class _CheckedCompatibility:
    result: CompatibilityResult
    detected: ProviderViewState


def _check_compatibility(provider, identity: str | None) -> _CheckedCompatibility:
    try:
        result = provider.probe()
        if not isinstance(result, CompatibilityResult):
            raise TypeError("Unexpected compatibility result")
    except Exception as exc:
        result = CompatibilityResult(
            False, "Needs attention",
            "The Codex compatibility check stopped safely. No request was sent.",
            identity or "unavailable",
            failure_category=str(getattr(exc, "category", "unexpected_error")),
        )
    # Installation changes invalidate both successful and failed probes.
    return _CheckedCompatibility(result, detect_provider(provider))


def tray_tooltip_text(
    settings: AppSettings,
    state: ProviderViewState | None,
    *,
    now: float,
    persistence_error: str | None = None,
) -> str:
    """Summarize cached dashboard state without exposing implementation labels."""
    return operational_presentation(settings, state, now=now,
                                    persistence_error=persistence_error).tray_text


class MainWindow(QMainWindow):
    #: Page indices are stable. NAV_ORDER is only how the header lists them.
    PAGE_NAMES = ("Dashboard", "Settings", "About", "History")
    NAV_ORDER = (0, 3, 1, 2)
    HISTORY_PAGE = 3
    tray_tooltip_changed = Signal(str)
    presentation_changed = Signal()
    notification_requested = Signal(str, str)

    def __init__(
        self,
        controller: ApplicationController,
        providers: dict[str, object],
        startup_manager: object,
        *,
        updater: GitHubReleaseUpdater | None = None,
        confirm_enable: Callable[[], bool] | None = None,
        confirm_bootstrap: Callable[[], bool] | None = None,
        confirm_install: Callable[[str], bool] | None = None,
        platform_name: str | None = None,
    ):
        super().__init__()
        self.controller = controller
        self.providers = providers
        self.startup_manager = startup_manager
        self.platform_name = platform_name or platform_label()
        self.is_windows = self.platform_name == "Windows"
        self.confirm_enable = confirm_enable or self._confirm_enable
        self.confirm_clear_history: Callable[[], bool] = self._confirm_clear_history
        self.confirm_bootstrap = confirm_bootstrap or self._confirm_bootstrap
        self.active_operations: dict[str, str] = {}
        self._probe_context: dict[str, tuple[ProviderViewState, ProviderViewState, bool, bool]] = {}
        self._detecting = False
        self._explicit_recheck = False
        self._evaluation_time: float | None = None
        self.thread_pool = QThreadPool.globalInstance()
        self.hide_on_close = False
        #: Someone closed the window and it went to the tray.
        self.closed_to_tray = False
        self.force_close = False
        self.current_tray_tooltip = PRODUCT.display_name
        self.usage_snapshot: UsageSnapshotDialog | None = None
        self.connection_result: tuple[str | None, ConnectionStatus] | None = None
        self.monitor_snapshot: MonitoringSnapshot | None = None
        self.mini_usage_window: MiniUsageWindow | None = None
        self.allowance_guide: AllowanceGuide | None = None
        self.welcome: WelcomeDialog | None = None
        self.schedule_check: ScheduleCheckDialog | None = None
        self.pc_settings = PcSettings(startup_manager)
        self.monitor_read_failed = False
        self.monitor_identity: str | None = None
        self.monitor_next_read = 0.0
        self.monitor_notifications_available = False
        self.monitor_notices = MonitoringNoticeLog(controller.store.path.with_name("monitor-notices.json"))
        self.allowance_history = AllowanceHistory(controller.store.path.with_name("allowance-history.jsonl"))
        if self.allowance_history.saved:
            self.allowance_history.prune(time.time())
        self._last_history_signature = None
        self._refresh_pending = False

        self.setWindowTitle(PRODUCT.display_name)
        self.setWindowIcon(make_app_icon())
        self.setMinimumSize(720, 560)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1180, max(720, screen.width() - 80)), min(820, max(560, screen.height() - 80)))
        self.setStyleSheet(desktop_stylesheet())

        app_root = QWidget()
        app_root.setObjectName("appRoot")
        shell = QVBoxLayout(app_root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        shell.addWidget(self._build_header())

        self.pages = QStackedWidget()
        self.provider_cards: dict[str, ProviderCard] = {}
        self.pages.addWidget(self._build_dashboard())
        self.pages.addWidget(self._build_settings())
        self.pages.addWidget(
            self._build_about(updater or GitHubReleaseUpdater(), confirm_install)
        )
        self.pages.addWidget(self._build_history())
        shell.addWidget(self.pages, 1)
        shell.addWidget(self._build_footer())
        self.setCentralWidget(app_root)
        QWidget.setTabOrder(self.nav_buttons[2], self.update_panel.action_button)
        QWidget.setTabOrder(self.update_panel.action_button, self.update_panel.dismiss_button)
        self._fit_page_columns()

        self.automation_toggle.toggled.connect(self._automation_toggled)
        self.dashboard_automation_toggle.toggled.connect(
            self._automation_toggled
        )
        self.schedule_card.pause_button.clicked.connect(self.toggle_temporary_pause)
        self.startup_toggle.toggled.connect(self._startup_toggled)
        QApplication.instance().applicationStateChanged.connect(self._app_state_changed)
        self.schedule_mode.currentIndexChanged.connect(self._schedule_mode_changed)
        self.daily_time.timeChanged.connect(self._daily_time_changed)
        for day_index, editor in enumerate(self.weekly_day_times):
            editor.timeChanged.connect(
                lambda selected, index=day_index: self._weekly_day_time_changed(
                    index, selected
                )
            )
        self.apply_weekdays.clicked.connect(
            lambda: self._apply_weekly_group(
                range(5),
                self.weekday_quick_time.time(),
                self.apply_weekdays,
                tr("Apply Mon–Fri"),
            )
        )
        self.apply_weekend.clicked.connect(
            lambda: self._apply_weekly_group(
                range(5, 7),
                self.weekend_quick_time.time(),
                self.apply_weekend,
                tr("Apply Sat–Sun"),
            )
        )
        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self._tick)
        self.clock_timer.start(1_000)
        self.automation_timer = QTimer(self)
        self.automation_timer.timeout.connect(self.evaluate_automation)
        self.automation_timer.timeout.connect(self.agy_controls.evaluate)
        self.automation_timer.timeout.connect(self.claude_controls.evaluate)
        self.automation_timer.start(15_000)
        for source in (self.antigravity.updated, self.claude.updated,
                       self.agy_controls.presented, self.claude_controls.presented):
            source.connect(self._refresh_soon)
        self.show_dashboard_view("codex" if self._single_provider() else "overview")
        self.refresh_clock()

    def _refresh_soon(self) -> None:
        """Redraw once after a provider changes, however many signals it sent."""
        if not self._refresh_pending:
            self._refresh_pending = True
            QTimer.singleShot(0, self._refresh_now)

    def _refresh_now(self) -> None:
        self._refresh_pending = False
        self.refresh_clock()

    #: Windows gives a maximized window an invisible resize border that hangs
    #: past each screen edge. Content flush against the layout edge lands under
    #: it and is clipped, so the header keeps a margin wider than that border.
    HEADER_SIDE_MARGIN = 36

    def _build_header(self) -> QWidget:
        """Brand on the left, navigation pinned right.

        The brand block is the only elastic item and it is allowed to shrink to
        nothing, so the navigation can never be pushed off the edge no matter how
        narrow or wide the window gets.
        """
        header = QFrame()
        header.setObjectName("appHeader")
        layout = QHBoxLayout(header)
        layout.setContentsMargins(self.HEADER_SIDE_MARGIN, 14, self.HEADER_SIDE_MARGIN, 14)
        layout.setSpacing(16)

        brand = QWidget()
        brand.setObjectName("brandBlock")
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(0, 0, 0, 0)
        brand_layout.setSpacing(14)
        mark = QLabel()
        # The mark supports the wordmark rather than competing with it. It is
        # drawn for the screen's pixel ratio so it stays crisp when scaled.
        ratio = screen_ratio()
        pixmap = render_mark(round(44 * ratio))
        pixmap.setDevicePixelRatio(ratio)
        mark.setPixmap(pixmap)
        mark.setFixedSize(44, 44)
        brand_layout.addWidget(mark)

        identity = QVBoxLayout()
        identity.setSpacing(1)
        wordmark = QHBoxLayout()
        wordmark.setSpacing(0)
        first = QLabel('Usage')
        first.setObjectName("wordmarkPrimary")
        second = QLabel('Loop')
        second.setObjectName("wordmarkAccent")
        self.wordmark = (first, second)
        wordmark.addWidget(first, 0, Qt.AlignmentFlag.AlignBaseline)
        wordmark.addWidget(second, 0, Qt.AlignmentFlag.AlignBaseline)
        wordmark.addStretch()
        identity.addLayout(wordmark)
        brand_layout.addLayout(identity, 1)
        # Stretch factor 1 gives the brand every spare pixel, and its own
        # minimum is near zero, so it absorbs the slack and yields it back.
        layout.addWidget(brand, 1)

        controls = QWidget()
        controls.setObjectName("headerControls")
        controls.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        controls_layout = QHBoxLayout(controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(6)
        self.nav_buttons: list[QPushButton] = []
        for index, page_name in enumerate(self.PAGE_NAMES):
            button = QPushButton(tr(page_name), controls)
            button.setObjectName("navButton")
            button.setProperty("active", index == 0)
            button.setIconSize(QSize(22, 18))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.clicked.connect(
                lambda checked=False, page_index=index: self.show_page(page_index)
            )
            self.nav_buttons.append(button)
        for index in self.NAV_ORDER:
            controls_layout.addWidget(self.nav_buttons[index])
        for before, after in zip(self.NAV_ORDER, self.NAV_ORDER[1:]):
            QWidget.setTabOrder(self.nav_buttons[before], self.nav_buttons[after])

        layout.addWidget(controls, 0)
        self._paint_nav_icons(0)

        self.header_widget = header
        self.header_controls = controls
        self.brand_block = brand
        header.installEventFilter(self)
        return header

    NAV_ICONS = ("home", "gear", "info", "history")

    #: What one navigation icon adds to its button: the 22 px icon box and Qt's 4 px gap.
    NAV_ICON_COST = 26

    def _paint_nav_icons(self, active: int) -> None:
        self._active_nav = active
        hidden = getattr(self, "_nav_icons_hidden", False)
        for index, button in enumerate(self.nav_buttons):
            color = TOKENS.accent if index == active else TOKENS.text_soft
            button.setIcon(QIcon() if hidden else make_icon(self.NAV_ICONS[index], color, 18, gap=4))

    def eventFilter(self, watched, event):
        if watched is getattr(self, "header_widget", None) and event.type() == QEvent.Type.Resize:
            self._fit_header()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_page_columns()

    def _fit_page_columns(self) -> None:
        picker = getattr(self, "schedule_mode", None)
        if picker is not None:
            # The stylesheet's explicit minimum overrides the natural hint.
            # Reserve the real text width plus the style's padding/dropdown.
            picker.ensurePolished()
            option = QStyleOptionComboBox()
            picker.initStyleOption(option)
            contents = picker.style().subControlRect(QStyle.ComplexControl.CC_ComboBox,
                option, QStyle.SubControl.SC_ComboBoxEditField, picker)
            text_width = max(picker.fontMetrics().horizontalAdvance(picker.itemText(i))
                             for i in range(picker.count()))
            picker.setMinimumWidth(max(picker.minimumWidth(), text_width + picker.width() - contents.width() + 2))
        direction = (QBoxLayout.Direction.TopToBottom if self.width() < 1000
                     else QBoxLayout.Direction.LeftToRight)
        for name in ("dashboard_columns", "history_columns", "dashboard_status_header", "settings_columns",
                     "weekly_group_columns", "about_columns", "about_support_columns"):
            layout = getattr(self, name, None)
            if layout is not None:
                layout.setDirection(direction)
        grid = getattr(self, "weekly_day_grid", None)
        columns = 1 if self.width() < 1000 else 2
        if grid is not None and getattr(self, "_weekly_grid_columns", 2) != columns:
            self._weekly_grid_columns = columns
            for row in self.weekly_day_rows:
                grid.removeWidget(row)
            for index, row in enumerate(self.weekly_day_rows):
                grid.addWidget(row, index // columns, index % columns)

    def _fit_header(self) -> None:
        """Drop the navigation icons, then the wordmark, before any page name is cut off."""
        header = getattr(self, "header_widget", None)
        if header is None:
            return
        available = header.width() - self.HEADER_SIDE_MARGIN * 2
        for button in self.nav_buttons:
            repolish(button, "roomy", available >= 1240)

        # Measure rather than assume. A larger Windows UI font, or text scaling
        # for accessibility, makes the navigation far wider than it looks at the
        # default size.
        icons_hidden = getattr(self, "_nav_icons_hidden", False)
        nav_cost = sum(button.sizeHint().width() for button in self.nav_buttons)
        nav_cost += 6 * max(0, len(self.nav_buttons) - 1) + header.layout().spacing()
        if icons_hidden:
            nav_cost += self.NAV_ICON_COST * len(self.nav_buttons)
        # Costs are measured with icons, so the decision cannot flip-flop.
        brand = 44 + 14 + sum(part.sizeHint().width() for part in self.wordmark)
        hide_icons = available < brand + nav_cost
        if hide_icons != icons_hidden:
            self._nav_icons_hidden = hide_icons
            self._paint_nav_icons(getattr(self, "_active_nav", 0))
        crowded = available < brand + nav_cost - self.NAV_ICON_COST * len(self.nav_buttons)
        for part in self.wordmark:
            part.setVisible(not crowded)

    def _build_footer(self) -> QWidget:
        """A quiet status strip so a tall window ends deliberately.

        It repeats the promises that matter and carries the version, which is
        what people quote in a bug report. Nothing decorative.
        """
        footer = QFrame()
        footer.setObjectName("appFooter")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(self.HEADER_SIDE_MARGIN, 9, self.HEADER_SIDE_MARGIN, 9)
        layout.setSpacing(12)
        self.footer_promise = ElidingLabel(
            tr("Private by design  \u00b7  Local-first  \u00b7  No telemetry  \u00b7  No cloud upload")
        )
        self.footer_promise.setObjectName("footerPromise")
        self.footer_promise.setToolTip(tr("Every check runs on this PC. Codex keeps its own sign-in."))
        layout.addWidget(self.footer_promise, 1)
        self.footer_checked = QLabel()
        self.footer_checked.setObjectName("footerVersion")
        self.footer_checked.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.footer_checked, 0)
        version = QLabel(f'{PRODUCT.display_name} v{PRODUCT.version}')
        version.setObjectName("footerVersion")
        version.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout.addWidget(version, 0)
        self.footer_widget = footer
        return footer

    def _page(
        self, title: str, intro: str
    ) -> tuple[QScrollArea, QVBoxLayout, QLabel]:
        scroll = page_scroll()
        content = QWidget()
        content.setMaximumWidth(1260)
        content.setMinimumWidth(560)
        root = QVBoxLayout(content)
        root.setContentsMargins(36, 18, 36, 14)
        root.setSpacing(14)
        title_label = QLabel(tr(title))
        title_label.setObjectName("pageTitle")
        title_label.setWordWrap(True)
        intro_label = QLabel(tr(intro))
        intro_label.setObjectName("pageIntro")
        intro_label.setWordWrap(True)
        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        title_row.addWidget(title_label, 1)
        root.addLayout(title_row)
        root.addWidget(intro_label)
        scroll.title_label, scroll.title_row, scroll.content = title_label, title_row, content
        intro_label.setVisible(bool(intro))
        wrapper = QWidget()
        wrapper_layout = QHBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(0, 0, 0, 0)
        wrapper_layout.addStretch()
        wrapper_layout.addWidget(content, 1)
        wrapper_layout.addStretch()
        scroll.setWidget(wrapper)
        return scroll, root, intro_label

    def _build_dashboard(self) -> QWidget:
        page, outer, _ = self._page(tr("ChatGPT & Codex usage"), "")
        self.dashboard_page = page
        self.back_button = QPushButton()
        self.back_button.setObjectName("rowAction")
        self.back_button.setProperty("square", True)
        self.back_button.setAccessibleName(tr("Back to the overview"))
        self.back_button.setToolTip(tr("Back to the overview"))
        set_button_icon(self.back_button, "chevron_left", size=18)
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.clicked.connect(lambda: self.show_dashboard_view("overview"))
        page.title_row.insertWidget(0, self.back_button)
        self.refresh_all_button = QPushButton(tr("Refresh all"))
        self.refresh_all_button.setObjectName("rowAction")
        set_button_icon(self.refresh_all_button, "refresh", size=16)
        self.refresh_all_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_all_button.setToolTip(tr("Reads every subscription you track. Sends no messages."))
        self.refresh_all_button.clicked.connect(self.refresh_view)
        page.title_row.addWidget(self.refresh_all_button)
        self.codex_panel = QWidget()
        root = QVBoxLayout(self.codex_panel)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)
        self.dashboard_clarifier = QLabel(
            tr("UsageLoop does not add quota or bypass limits. It uses one minimal request to start "
            "your normal next window.")
        )
        self.dashboard_clarifier.setProperty("muted", True)
        self.dashboard_clarifier.setWordWrap(True)
        self.refresh_usage_button = QPushButton(tr("Refresh usage"))
        self.refresh_usage_button.setObjectName("primaryButton")
        set_button_icon(self.refresh_usage_button, "refresh")
        self.refresh_usage_button.setToolTip(tr("Reads allowance and banked resets. Sends no model request."))
        self.refresh_usage_button.clicked.connect(lambda: self._start_monitor_read("snapshot"))
        overall = QFrame()
        overall.setObjectName("overallStatusCard")
        overall_layout = QHBoxLayout(overall)
        overall_layout.setContentsMargins(24, 12, 16, 12)
        overall_layout.setSpacing(16)
        self.overall_icon = StatusGlyph('✓')
        self.overall_icon.setObjectName("overallIcon")
        self.overall_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overall_icon.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.overall_icon.setFixedSize(30, 30)
        overall_layout.addWidget(self.overall_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        overall_copy = QVBoxLayout()
        overall_copy.setSpacing(3)
        self.dashboard_status_header = QHBoxLayout()
        self.dashboard_status_header.setSpacing(18)
        self.overall_title = QLabel()
        self.overall_title.setObjectName("overallTitle")
        self.overall_title.setWordWrap(True)
        self.overall_detail = QLabel()
        self.overall_detail.setProperty("muted", True)
        self.overall_detail.setWordWrap(True)
        self.dashboard_status_header.addWidget(self.overall_title, 0, Qt.AlignmentFlag.AlignVCenter)
        self.dashboard_status_rule = vertical_rule(26)
        self.dashboard_status_header.addWidget(self.dashboard_status_rule, 0, Qt.AlignmentFlag.AlignVCenter)
        self.dashboard_usage_summary = QLabel()
        self.dashboard_usage_summary.setObjectName("overallSummary")
        self.dashboard_usage_summary.setWordWrap(True)
        self.dashboard_usage_summary.hide()
        self.dashboard_status_header.addWidget(self.dashboard_usage_summary, 1, Qt.AlignmentFlag.AlignVCenter)
        overall_copy.addLayout(self.dashboard_status_header)
        overall_copy.addWidget(self.overall_detail)
        self.connection_dashboard_button = QPushButton(tr("Check connection"))
        self.connection_dashboard_button.setObjectName("secondaryButton")
        set_button_icon(self.connection_dashboard_button, "plug")
        self.connection_dashboard_button.clicked.connect(self._fix_connection)
        self.connection_dashboard_button.hide()
        overall_copy.addWidget(self.connection_dashboard_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.recheck_dashboard_button = QPushButton(tr("Recheck Codex compatibility"))
        self.recheck_dashboard_button.setObjectName("secondaryButton")
        set_button_icon(self.recheck_dashboard_button, "refresh")
        self.recheck_dashboard_button.clicked.connect(self.recheck_compatibility)
        overall_copy.addWidget(self.recheck_dashboard_button, 0, Qt.AlignmentFlag.AlignLeft)
        overall_layout.addLayout(overall_copy, 1)
        overall_layout.addWidget(self.refresh_usage_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(overall)

        columns = QHBoxLayout()
        self.dashboard_columns = columns
        columns.setSpacing(18)
        self.usage_cards = UsageCards()
        self.usage_cards.reset_details_button.clicked.connect(
            lambda: self.show_usage_snapshot(tab=UsageSnapshotDialog.RESETS_TAB, refresh=False))
        allowance_column = QVBoxLayout()
        allowance_column.setSpacing(14)
        allowance_column.addWidget(self.usage_cards.allowance)
        self.guide_button = RowButton(tr("What uses this allowance?"), "info")
        self.guide_button.clicked.connect(self.show_allowance_guide)
        allowance_column.addWidget(self.guide_button)
        # The last card in each column absorbs spare height, so the two
        # columns finish on one line instead of leaving a ragged gap.
        allowance_column.addWidget(self.usage_cards.banked, 1)
        columns.addLayout(allowance_column, 11)

        scheduling_column = QVBoxLayout()
        scheduling_column.setSpacing(14)
        self.schedule_card = ScheduleCard()
        self.dashboard_automation_toggle = self.schedule_card.automation_toggle
        self.schedule_card.manage_button.clicked.connect(lambda: self.show_page(1))
        self.last_action_label = self.schedule_card.last_action_label
        self.schedule_card.history_button.clicked.connect(self.show_recent_starts)
        self.schedule_card.check_line.clicked.connect(self.show_schedule_check)
        scheduling_column.addWidget(self.schedule_card)
        self.schedule_details = QWidget()
        clock_details = QVBoxLayout(self.schedule_details)
        clock_details.setContentsMargins(0, 4, 0, 0)
        clock_details.setSpacing(10)
        for provider_id, state in self.controller.states.items():
            card = ProviderCard(state, schedule=self.schedule_card)
            card.action_button.clicked.connect(
                lambda checked=False, key=provider_id: self.start_bootstrap(key)
            )
            card.sync_button.clicked.connect(
                lambda checked=False, key=provider_id: self.start_usage_sync(key)
            )
            card.update_button.clicked.connect(
                lambda checked=False: self._check_updates_for_model_support()
            )
            self.provider_cards[provider_id] = card
            clock_details.addWidget(card)

        weekly = QFrame()
        weekly.setObjectName("weeklySafetyCard")
        weekly_layout = QVBoxLayout(weekly)
        weekly_layout.setContentsMargins(20, 14, 20, 14)
        weekly_layout.setSpacing(8)
        weekly_header = QHBoxLayout()
        weekly_title = QLabel(tr("Weekly allowance at schedule sync"))
        weekly_title.setObjectName("providerName")
        weekly_header.addWidget(weekly_title)
        weekly_header.addStretch()
        self.weekly_status = StatusPill()
        weekly_header.addWidget(self.weekly_status)
        weekly_layout.addLayout(weekly_header)
        weekly_metrics = QHBoxLayout()
        weekly_metrics.setSpacing(14)
        self.weekly_value = QLabel()
        self.weekly_value.setObjectName("weeklyValue")
        weekly_metrics.addWidget(self.weekly_value)
        self.weekly_detail = QLabel()
        self.weekly_detail.setProperty("muted", True)
        self.weekly_detail.setWordWrap(True)
        weekly_metrics.addWidget(self.weekly_detail, 1, Qt.AlignmentFlag.AlignVCenter)
        weekly_layout.addLayout(weekly_metrics)
        self.weekly_bar = MeterBar(8)
        self.weekly_bar.setObjectName("weeklyBar")
        weekly_layout.addWidget(self.weekly_bar)
        clock_details.addWidget(weekly)
        clock_details.addWidget(self.dashboard_clarifier)

        activity, activity_layout = make_surface_card(
            tr("Usage history"), tr("See how your allowance has changed, and which days you used Codex most."),
            icon="trend_up",
        )
        activity_layout.setContentsMargins(24, 20, 24, 20)
        self.history_dashboard_button = QPushButton(tr("View history"))
        self.history_dashboard_button.setObjectName("secondaryButton")
        set_button_icon(self.history_dashboard_button, "trend_up")
        self.history_dashboard_button.clicked.connect(
            lambda: self.show_usage_snapshot(tab=UsageSnapshotDialog.HISTORY_TAB, refresh=False))
        self.activity_dashboard_button = QPushButton(tr("Codex activity"))
        self.activity_dashboard_button.setObjectName("secondaryButton")
        set_button_icon(self.activity_dashboard_button, "bar_chart")
        self.activity_dashboard_button.clicked.connect(
            lambda: self.show_usage_snapshot(tab=UsageSnapshotDialog.ACTIVITY_TAB, refresh=False))
        views = QHBoxLayout()
        views.setSpacing(10)
        views.addWidget(self.history_dashboard_button)
        views.addWidget(self.activity_dashboard_button)
        views.addStretch()
        activity_layout.addLayout(views)
        settings = self.controller.settings
        readings = self.controller.store.path.with_name("last-readings.json")
        self.antigravity = AntigravityReader(
            settings.antigravity_enabled, settings.antigravity_background, cache=readings)
        self.claude = ClaudeReader(settings.claude_enabled, settings.claude_background, cache=readings)
        for reader in (self.antigravity, self.claude):
            reader.read.connect(lambda reader=reader: self._notify_provider_read(reader))
        self.agy_controls = AgyControls(self)
        self.claude_controls = ClaudeControls(self, self.claude)
        self.codex_row = CodexRow(self)
        self._label_codex_controls()
        scheduling_column.addWidget(activity)
        self.add_provider_button = RowButton(tr("Add Antigravity or Claude"), "plus")
        self.add_provider_button.clicked.connect(self.show_provider_settings)
        scheduling_column.addWidget(self.add_provider_button)
        scheduling_column.addStretch(1)
        columns.addLayout(scheduling_column, 9)
        root.addLayout(columns)
        outer.addWidget(self.codex_panel)

        self.overview = Overview(self.codex_row.row, self.agy_controls.make_row(),
                                 self.claude_controls.make_row() if self.claude_controls.offered else None)
        self.overview.schedules.check_line.clicked.connect(self.show_schedule_check)
        outer.addWidget(self.overview)
        self.partner_card = UsageCard("partner", tr("Partner models"), tr("Claude & GPT via Google"), "partner", details=False)
        self.agy_details = ProviderDetails(
            "agy", [UsageCard("agy", "Gemini", tr("Google Antigravity"), "gemini", details=False), self.partner_card],
            self.agy_controls.make_row(),
            UsageStrip("claude", tr("Claude subscription"), tr("Your own Claude plan. Separate from the models Google includes."), "claude"))
        self.claude_details = ProviderDetails(
            "claude", [UsageCard("claude", "Claude", tr("Direct subscription"), "claude", details=False)],
            self.claude_controls.make_row() if self.claude_controls.offered else None,
            UsageStrip("partner", tr("Antigravity partner models"), tr("Claude through Google. Separate from this plan."), "partner"))
        self.claude_details.about.setText(tr(
            "Claude counts claude.ai, Claude Code and the desktop app together, so this is everything you used on this plan."))
        self.agy_details.about.setText(tr(
            "Google gives Gemini and the partner models separate allowances. UsageLoop can schedule Gemini windows. Partner models are read only."))
        for view in (self.overview, self.agy_details, self.claude_details):
            view.details_requested.connect(self.show_dashboard_view)
            view.action_requested.connect(self._provider_action)
        self.agy_details.neighbour.clicked.connect(
            lambda: self.show_dashboard_view("claude") if self.claude.enabled else self.show_provider_settings())
        self.claude_details.neighbour.clicked.connect(
            lambda: self.show_dashboard_view("agy") if self.antigravity.enabled else self.show_provider_settings())
        self.overview.resets_requested.connect(
            lambda: self.show_usage_snapshot(tab=UsageSnapshotDialog.RESETS_TAB, refresh=False))
        outer.addWidget(self.agy_details)
        outer.addWidget(self.claude_details)
        outer.addStretch(1)
        self.dashboard_views = {"overview": self.overview, "codex": self.codex_panel,
                                "agy": self.agy_details, "claude": self.claude_details}
        return page

    def _enabled_providers(self) -> set[str]:
        return {"codex"} | ({"agy"} if self.antigravity.enabled else set()) | ({"claude"} if self.claude.enabled else set())

    def _single_provider(self) -> bool:
        return self._enabled_providers() == {"codex"}

    def show_dashboard_view(self, name: str) -> None:
        """Overview, or one provider in full. With Codex alone, its page is the dashboard."""
        single = self._single_provider()
        if single or name not in self._enabled_providers() | {"overview"}:
            name = "codex" if single else "overview"
        self.dashboard_view = name
        for key, widget in self.dashboard_views.items():
            widget.setVisible(key == name)
        self.back_button.setVisible(name != "overview" and not single)
        self.dashboard_page.title_label.setText({
            "overview": tr("Usage overview"), "codex": tr("ChatGPT & Codex usage"),
            "agy": tr("Google Antigravity"), "claude": tr("Claude subscription")}[name])
        self.dashboard_page.content.setMaximumWidth(1480 if name == "codex" else 1720)
        self.add_provider_button.setVisible(single)
        # The Codex page has its own refresh beside its status.
        self.refresh_all_button.setVisible(name != "codex")
        self.refresh_all_button.setText(tr("Refresh all") if name == "overview" else tr("Refresh"))
        self.dashboard_page.verticalScrollBar().setValue(0)
        if self.pages.currentIndex() != 0:
            self.show_page(0)
        self.refresh_clock()

    def refresh_all(self) -> None:
        """Read every tracked subscription on its own. One that fails can't hold up another."""
        self._start_monitor_read("snapshot")
        self.antigravity.check()
        self.claude.check()

    def refresh_view(self) -> None:
        {"agy": self.antigravity.check, "claude": self.claude.check}.get(self.dashboard_view, self.refresh_all)()

    def _provider_action(self, key: str) -> None:
        """A card's one button: check, or fix what stopped the last check."""
        if key == "codex":
            if self.monitor_read_failed or not self.controller.states["codex"].installed:
                self._fix_connection()
            else:
                self._start_monitor_read("snapshot")
            return
        reader = {"agy": self.antigravity, "claude": self.claude}[key]
        kind = reader.problem.kind if reader.problem is not None else ""
        if kind == "install" and (key != "agy" or reader.problem.action == tr("Get the Antigravity CLI")):
            QDesktopServices.openUrl(QUrl(AGY_INSTALL_URL if key == "agy" else CLAUDE_INSTALL_URL))
            # The next press checks again instead of reopening the page.
            reader.ready_again()
        elif kind == "sign_in" and self.claude_controls.can_sign_in:
            self.claude_controls.sign_in()
            reader.ready_again()
        else:
            reader.check()

    def edit_codex_schedule(self) -> None:
        self.show_page(1)
        self.pages.widget(1).ensureWidgetVisible(
            self.settings_schedule_card if self.controller.settings.automation_enabled else self.settings_top_row, 0, 40)

    def show_provider_settings(self) -> None:
        self.show_page(1)
        self.pages.widget(1).ensureWidgetVisible(self.providers_card, 0, 40)

    def _build_history(self) -> QWidget:
        page, root, _ = self._page(tr("History"), tr("What you used, and what UsageLoop started for you."))
        views = QHBoxLayout()
        views.setSpacing(14)
        self.history_columns = views
        for text, icon, tab in ((tr("Codex allowance over time"), "trend_up", UsageSnapshotDialog.HISTORY_TAB),
                                (tr("Codex activity by day"), "bar_chart", UsageSnapshotDialog.ACTIVITY_TAB)):
            button = RowButton(text, icon)
            button.clicked.connect(lambda _checked=False, tab=tab: self.show_usage_snapshot(tab=tab, refresh=False))
            views.addWidget(button, 1)
        root.addLayout(views)
        sources = {
            "codex": lambda: codex_rows(getattr(self.providers.get("codex"), "history", None)),
            "agy": lambda: provider_rows("agy", self.agy_controls.history.recent_events(limit=40)),
        }
        if self.claude_controls.offered:
            sources["claude"] = lambda: provider_rows("claude", self.claude_controls.history.recent_events(limit=40))
        self.start_history = StartHistory(sources, (OSError, HistoryStateError, ValueError))
        root.addWidget(self.start_history)
        root.addStretch(1)
        return page

    def show_start_history(self, provider: str = "all") -> None:
        self.show_page(self.HISTORY_PAGE)
        self.start_history.select(provider)

    def _language_changed(self, _index: int) -> None:
        try:
            save_language(self.language_choice.currentData())
        except OSError:
            self.language_choice.blockSignals(True)
            self.language_choice.setCurrentIndex(
                self.language_choice.findData(language_preference())
            )
            self.language_choice.blockSignals(False)
            QMessageBox.warning(self, tr("Setting not saved"),
                                tr("Could not save language preference."))

    def _build_settings(self) -> QWidget:
        page, root, _intro = self._page(
            tr("Settings"),
            "",
        )

        language_card, language_layout = make_surface_card(
            tr("Language"), tr("Language changes take effect after restarting UsageLoop."),
            icon="globe",
        )
        self.language_choice = Choice()
        self.language_choice.setAccessibleName(tr("Language"))
        for code, label in LANGUAGES:
            self.language_choice.addItem(tr(label) if code == "system" else label, code)
        self.language_choice.setCurrentIndex(
            self.language_choice.findData(language_preference())
        )
        self.language_choice.currentIndexChanged.connect(self._language_changed)
        language_layout.addWidget(self.language_choice)

        monitoring_card, monitoring_layout = make_surface_card(
            tr("Usage monitoring"),
            tr("UsageLoop checks alerts when usage refreshes. Turn on background refresh for alerts between manual checks."),
            icon="bell",
        )
        self.monitoring_options = MonitoringOptions(self.controller.settings.monitoring)
        self.monitoring_options.changed.connect(self._monitoring_changed)
        self.monitoring_options.history_cleared.connect(self._clear_history)
        monitoring_layout.addWidget(self.monitoring_options)
        self.history_feedback = QLabel()
        self.history_feedback.setProperty("muted", True)
        self.history_feedback.setWordWrap(True)
        self.history_feedback.hide()
        monitoring_layout.addWidget(self.history_feedback)
        self.test_alert_button = QPushButton(tr("Send a test alert"))
        self.test_alert_button.setObjectName("secondaryButton")
        self.test_alert_button.clicked.connect(self._send_test_alert)
        monitoring_layout.addWidget(self.test_alert_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.test_alert_feedback = QLabel()
        self.test_alert_feedback.setProperty("muted", True)
        self.test_alert_feedback.setWordWrap(True)
        self.test_alert_feedback.hide()
        monitoring_layout.addWidget(self.test_alert_feedback)
        mini_view_button = QPushButton(tr("Mini usage view"))
        mini_view_button.setObjectName("secondaryButton")
        mini_view_button.clicked.connect(self.show_mini_usage)
        monitoring_layout.addWidget(mini_view_button, alignment=Qt.AlignmentFlag.AlignLeft)

        automation_card, automation_layout = make_surface_card(
            tr("Codex automation"),
            icon="bolt",
        )
        automation_row = QFrame()
        automation_row.setObjectName("settingRow")
        automation_row_layout = QHBoxLayout(automation_row)
        automation_row_layout.setContentsMargins(14, 12, 14, 12)
        automation_copy = QVBoxLayout()
        self.automation_title_label = QLabel(tr("Keep my 5-hour windows ready"))
        self.automation_title_label.setObjectName("secondaryMetric")
        automation_hint = QLabel(
            tr("Sends one tiny request to Codex, only when a new window needs to start.")
        )
        automation_hint.setProperty("muted", True)
        automation_hint.setWordWrap(True)
        automation_copy.addWidget(self.automation_title_label)
        automation_copy.addWidget(automation_hint)
        automation_row_layout.addLayout(automation_copy, 1)
        self.automation_toggle = ToggleSwitch()
        self.automation_toggle.setAccessibleName(tr("Keep my 5-hour windows ready"))
        self.automation_toggle.setChecked(self.controller.settings.automation_enabled)
        automation_row_layout.addWidget(self.automation_toggle)
        automation_layout.addWidget(automation_row)
        automation_layout.addStretch(1)

        schedule_card, schedule_layout = make_surface_card(
            tr("Codex schedule"),
            tr("Choose continuous rollover, one daily start time, or a weekly routine."),
            icon="calendar",
        )
        schedule_row = QFrame()
        schedule_row.setObjectName("settingRow")
        schedule_row_layout = QHBoxLayout(schedule_row)
        schedule_row_layout.setContentsMargins(14, 12, 14, 12)
        mode_copy = QVBoxLayout()
        self.schedule_mode_title = QLabel(tr("When should the next 5-hour window start?"))
        self.schedule_mode_title.setObjectName("secondaryMetric")
        self.schedule_mode_title.setWordWrap(True)
        self.schedule_explanation = QLabel()
        self.schedule_explanation.setProperty("muted", True)
        self.schedule_explanation.setWordWrap(True)
        mode_copy.addWidget(self.schedule_mode_title)
        mode_copy.addWidget(self.schedule_explanation)
        schedule_row_layout.addLayout(mode_copy, 1)
        self.schedule_mode = Choice()
        self.schedule_mode.setObjectName("scheduleModePicker")
        self.schedule_mode.setAccessibleName(tr("When should the next 5-hour window start?"))
        self.schedule_mode.addItem(tr("Continuous"), "continuous")
        self.schedule_mode.addItem(tr("Once each day"), "daily")
        self.schedule_mode.addItem(tr("Weekly routine"), "weekly")
        index = self.schedule_mode.findData(self.controller.settings.schedule_mode)
        self.schedule_mode.setCurrentIndex(max(0, index))
        schedule_row_layout.addWidget(self.schedule_mode)
        schedule_layout.addWidget(schedule_row)

        self.daily_time_row = QFrame()
        self.daily_time_row.setObjectName("settingRow")
        time_layout = QHBoxLayout(self.daily_time_row)
        time_layout.setContentsMargins(14, 12, 14, 12)
        time_copy = QVBoxLayout()
        self.daily_time_title = QLabel(tr("Start time"))
        self.daily_time_title.setObjectName("secondaryMetric")
        time_hint = QLabel(tr("Local time on this PC. Keep it awake; after restart UsageLoop checks the current schedule."))
        time_hint.setProperty("muted", True)
        time_hint.setWordWrap(True)
        time_copy.addWidget(self.daily_time_title)
        time_copy.addWidget(time_hint)
        self.daily_schedule_example = QLabel()
        self.daily_schedule_example.setProperty("muted", True)
        self.daily_schedule_example.setWordWrap(True)
        time_copy.addWidget(self.daily_schedule_example)
        time_layout.addLayout(time_copy, 1)
        self.daily_time = self._weekly_time_editor(
            "dailyStartTime",
            QTime(
                self.controller.settings.daily_start_hour,
                self.controller.settings.daily_start_minute,
            ),
        )
        self.daily_time.setAccessibleName(tr("Once each day start time"))
        time_layout.addWidget(self.daily_time)
        schedule_layout.addWidget(self.daily_time_row)

        self.weekly_schedule_panel = QFrame()
        self.weekly_schedule_panel.setObjectName("weeklySchedulePanel")
        weekly_layout = QVBoxLayout(self.weekly_schedule_panel)
        weekly_layout.setContentsMargins(18, 16, 18, 16)
        weekly_layout.setSpacing(14)
        weekly_intro = QLabel(
            tr("Choose when you want your first window to start each day. UsageLoop keeps windows rolling during the day, then pauses overnight so tomorrow's start stays on schedule.")
        )
        weekly_intro.setProperty("muted", True)
        weekly_intro.setWordWrap(True)
        weekly_layout.addWidget(weekly_intro)

        self.weekday_quick_time = self._weekly_time_editor("weekdayQuickTime")
        self.weekend_quick_time = self._weekly_time_editor("weekendQuickTime")
        self.weekday_quick_time.setAccessibleName(tr("Weekdays start time"))
        self.weekend_quick_time.setAccessibleName(tr("Weekends start time"))
        self.apply_weekdays = QPushButton(tr("Apply Mon–Fri"))
        self.apply_weekdays.setObjectName("secondaryButton")
        self.apply_weekdays.setToolTip(tr("Apply this time to Monday through Friday."))
        self.apply_weekend = QPushButton(tr("Apply Sat–Sun"))
        self.apply_weekend.setObjectName("secondaryButton")
        self.apply_weekend.setToolTip(tr("Apply this time to Saturday and Sunday."))
        quick_row = QHBoxLayout()
        self.weekly_group_columns = quick_row
        quick_row.setContentsMargins(0, 0, 0, 0)
        quick_row.setSpacing(12)
        self.weekly_group_cards: list[QFrame] = []
        for title, days, editor, button in (
            (tr("Weekdays"), tr("Monday through Friday"), self.weekday_quick_time, self.apply_weekdays),
            (tr("Weekends"), tr("Saturday and Sunday"), self.weekend_quick_time, self.apply_weekend),
        ):
            group = QFrame()
            group.setObjectName("weeklyGroupCard")
            group_layout = QVBoxLayout(group)
            group_layout.setContentsMargins(16, 13, 16, 14)
            group_layout.setSpacing(8)
            title_label = QLabel(tr(title))
            title_label.setObjectName("weeklyGroupTitle")
            subtitle = QLabel(tr(days))
            subtitle.setProperty("muted", True)
            controls = QHBoxLayout()
            controls.setSpacing(8)
            controls.addWidget(editor, 1)
            controls.addWidget(button)
            group_layout.addWidget(title_label)
            group_layout.addWidget(subtitle)
            group_layout.addLayout(controls)
            self.weekly_group_cards.append(group)
            quick_row.addWidget(group, 1)
        weekly_layout.addLayout(quick_row)

        self.weekly_custom_days = Disclosure(tr("Customize individual days"))
        day_grid = QGridLayout()
        self.weekly_day_grid = day_grid
        day_grid.setContentsMargins(0, 2, 0, 0)
        day_grid.setHorizontalSpacing(12)
        day_grid.setVerticalSpacing(8)
        self.weekly_day_times: list[TimeEntry] = []
        self.weekly_day_rows: list[QFrame] = []
        for index, day_name in enumerate(
            ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
        ):
            editor = self._weekly_time_editor(f"weekly{day_name}Time")
            editor.setAccessibleName(tr('{0} start time').format(tr(day_name)))
            self.weekly_day_times.append(editor)
            row = QFrame()
            row.setObjectName("weeklyDayRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(12, 8, 12, 8)
            row_layout.setSpacing(10)
            day_label = QLabel(tr(day_name))
            day_label.setObjectName("weeklyDayLabel")
            row_layout.addWidget(day_label, 1)
            row_layout.addWidget(editor)
            self.weekly_day_rows.append(row)
            day_grid.addWidget(row, index // 2, index % 2)
        self.weekly_custom_days.body_layout.addLayout(day_grid)
        weekly_layout.addWidget(self.weekly_custom_days)

        self.weekly_preview_card = QFrame()
        self.weekly_preview_card.setObjectName("weeklyPreviewCard")
        preview_layout = QVBoxLayout(self.weekly_preview_card)
        preview_layout.setContentsMargins(16, 13, 16, 14)
        preview_layout.setSpacing(10)
        preview_header = QHBoxLayout()
        preview_title = QLabel(tr("Next routine"))
        preview_title.setObjectName("weeklyGroupTitle")
        self.weekly_preview_day = QLabel()
        self.weekly_preview_day.setObjectName("previewTag")
        preview_header.addWidget(preview_title)
        preview_header.addStretch()
        preview_header.addWidget(self.weekly_preview_day)
        preview_layout.addLayout(preview_header)
        preview_metrics = QHBoxLayout()
        preview_metrics.setSpacing(12)
        (
            self.weekly_preview_first_title,
            self.weekly_preview_first_value,
        ) = self._weekly_preview_metric(preview_metrics, tr("First start"))
        (
            self.weekly_preview_reset_title,
            self.weekly_preview_reset_value,
        ) = self._weekly_preview_metric(preview_metrics, tr("Next reset"))
        (
            self.weekly_preview_pause_title,
            self.weekly_preview_pause_value,
        ) = self._weekly_preview_metric(preview_metrics, tr("Overnight pause"))
        preview_layout.addLayout(preview_metrics)
        preview_note = QLabel(tr("Times are approximate and shown in your local time."))
        preview_note.setProperty("muted", True)
        preview_layout.addWidget(preview_note)
        weekly_layout.addWidget(self.weekly_preview_card)
        schedule_layout.addWidget(self.weekly_schedule_panel)
        self._sync_weekly_editor()

        startup_card, startup_layout = make_surface_card(
            tr('{0} startup').format(self.platform_name),
            (
                tr("Start in the tray when you sign in to Windows. Applies to your account only, needs no "
                "administrator rights, and is off until you turn it on.")
                if self.is_windows
                else tr("Start when you sign in to your desktop session. This writes one per-user "
                "autostart entry, needs no root, and is off until you turn it on.")
            ),
            icon="power",
        )
        startup_row = QFrame()
        startup_row.setObjectName("settingRow")
        row_layout = QHBoxLayout(startup_row)
        row_layout.setContentsMargins(14, 12, 14, 12)
        row_copy = QVBoxLayout()
        row_copy.setSpacing(2)
        startup_label = tr('Start {0} with {1}').format(PRODUCT.display_name, self.platform_name)
        row_title = QLabel(tr(startup_label))
        row_title.setObjectName("secondaryMetric")
        row_hint = QLabel(
            tr("Opens quietly in the tray, not on screen"
            if self.is_windows
            else "Uses the tray if your desktop has one")
        )
        row_hint.setProperty("muted", True)
        row_copy.addWidget(row_title)
        row_copy.addWidget(row_hint)
        row_layout.addLayout(row_copy)
        row_layout.addStretch()
        self.startup_toggle = ToggleSwitch()
        self.startup_toggle.setAccessibleName(tr(startup_label))
        self.startup_toggle.setChecked(bool(self.startup_manager.is_enabled()))
        row_layout.addWidget(self.startup_toggle)
        startup_layout.addWidget(startup_row)
        self.startup_note = StartupNote()
        startup_layout.addWidget(self.startup_note)

        technical_card, technical_layout = make_surface_card(
            tr("Codex connection"),
            tr("Check if UsageLoop can reach Codex and read your allowance."),
            icon="plug",
        )
        connection_result = QWidget()
        result_layout = QVBoxLayout(connection_result)
        result_layout.setContentsMargins(0, 0, 0, 0)
        result_layout.setSpacing(6)
        self.connection_status = StatusPill()
        result_layout.addWidget(self.connection_status, alignment=Qt.AlignmentFlag.AlignLeft)
        self.connection_detail = QLabel()
        self.connection_detail.setWordWrap(True)
        result_layout.addWidget(self.connection_detail)
        technical_layout.addWidget(connection_result)
        self.connection_button = QPushButton(tr("Check connection"))
        self.connection_button.setObjectName("secondaryButton")
        self.connection_button.clicked.connect(self.check_codex_connection)
        technical_layout.addWidget(self.connection_button, alignment=Qt.AlignmentFlag.AlignLeft)

        technical = Disclosure(tr("Technical details"))
        self.compatibility_status = QLabel()
        self.compatibility_status.setWordWrap(True)
        technical.add_widget(self.compatibility_status)
        self.recheck_button = QPushButton(tr("Recheck Codex compatibility"))
        self.recheck_button.setObjectName("secondaryButton")
        self.recheck_button.clicked.connect(self.recheck_compatibility)
        technical.add_widget(self.recheck_button)
        self.diagnostic_text = QLabel()
        self.diagnostic_text.setObjectName("diagnosticValue")
        self.diagnostic_text.setWordWrap(True)
        self.diagnostic_text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        technical.add_widget(self.diagnostic_text)
        privacy_note = QLabel(
            tr("Safe to paste into a bug report. No prompts, responses, credentials, or "
            "account identity are ever recorded.")
        )
        privacy_note.setProperty("muted", True)
        privacy_note.setWordWrap(True)
        technical.add_widget(privacy_note)
        doctor_note = QLabel(tr("For a deeper check, run codex doctor in your terminal if your Codex CLI supports it."))
        doctor_note.setWordWrap(True)
        doctor_note.setProperty("muted", True)
        technical.add_widget(doctor_note)
        self.copy_summary_button = QPushButton(tr("Copy this summary"))
        self.copy_summary_button.clicked.connect(self._copy_diagnostics)
        technical.add_widget(self.copy_summary_button)
        technical.add_widget(self.schedule_details)
        technical_layout.addWidget(technical)

        technical_card.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self.settings_connection_card = technical_card

        self.settings_top_row = QWidget()
        top_layout = QHBoxLayout(self.settings_top_row)
        self.settings_columns = top_layout
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(14)
        top_layout.addWidget(automation_card, 1)
        top_layout.addWidget(startup_card, 1)
        root.addWidget(self.settings_top_row)
        self.settings_schedule_card = schedule_card
        root.addWidget(schedule_card)
        self.providers_card = self._build_provider_settings()
        root.addWidget(self.providers_card)
        root.addWidget(technical_card)
        root.addWidget(language_card)
        root.addWidget(monitoring_card)
        root.addStretch()
        return page

    def _build_provider_settings(self) -> QWidget:
        """Both optional subscriptions, in one card, with the same controls."""
        card, options = make_surface_card(
            tr("More subscriptions"),
            tr("Track these beside ChatGPT & Codex. Both are optional, and checking them uses none of your allowance."),
            icon="layers")
        self.provider_settings = {}
        for key, icon, title, detail, reader, controls, changed, background in (
            ("agy", "layers", tr("Google Antigravity"), tr("Gemini and the partner models Google includes."),
             self.antigravity, self.agy_controls, self._antigravity_changed, self._agy_background_changed),
            ("claude", "claude", tr("Claude subscription"), tr("Your own Claude plan, read through Claude Code."),
             self.claude, self.claude_controls, self._claude_changed, self._claude_background_changed),
        ):
            row = QFrame()
            row.setObjectName("settingRow")
            body = QVBoxLayout(row)
            body.setContentsMargins(16, 14, 16, 14)
            body.setSpacing(12)
            top = QHBoxLayout()
            top.setSpacing(14)
            top.addWidget(icon_label(icon, PROVIDERS[key].accent, 28), 0, Qt.AlignmentFlag.AlignVCenter)
            names = QVBoxLayout()
            names.setSpacing(1)
            names.addWidget(named_label("scheduleRowName", title))
            names.addWidget(named_label("usageDate", detail, wrap=True))
            top.addLayout(names, 1)
            toggle = ToggleSwitch()
            toggle.setAccessibleName(title)
            toggle.setAccessibleDescription(detail)
            toggle.setChecked(reader.enabled)
            toggle.toggled.connect(changed)
            top.addWidget(toggle, 0, Qt.AlignmentFlag.AlignVCenter)
            body.addLayout(top)
            more = QWidget()
            extra = QVBoxLayout(more)
            extra.setContentsMargins(42, 0, 0, 0)
            extra.setSpacing(10)
            status = named_label("scheduleRowText", wrap=True)
            extra.addWidget(status)
            regular = ToggleSwitch(tr("Check limits every 10 minutes"))
            regular.setAccessibleName(title + " · " + regular.text())
            regular.setChecked(reader.background)
            regular.toggled.connect(background)
            buttons = QHBoxLayout()
            buttons.setSpacing(8)
            check = QPushButton(tr("Check now"))
            check.setObjectName("rowAction")
            check.clicked.connect(lambda _checked=False, key=key: self._provider_action(key))
            schedule = QPushButton(tr("Edit schedule"))
            schedule.setObjectName("rowAction")
            schedule.setVisible(controls.supported)
            schedule.clicked.connect(controls.configure)
            buttons.addWidget(check)
            buttons.addWidget(schedule)
            buttons.addStretch(1)
            extra.addWidget(regular)
            extra.addLayout(buttons)
            more.setVisible(reader.enabled)
            body.addWidget(more)
            options.addWidget(row)
            self.provider_settings[key] = {"toggle": toggle, "more": more, "status": status, "background": regular,
                                           "check": check, "schedule": schedule}
        return card

    def _refresh_provider_settings(self, views: dict, now: float) -> None:
        for key, reader, controls in (("agy", self.antigravity, self.agy_controls),
                                      ("claude", self.claude, self.claude_controls)):
            parts = self.provider_settings[key]
            view = views.get(key)
            if view is None:
                continue
            parts["status"].setText(" · ".join(text for text in (
                view.empty_title or tr("Connected"),
                view.empty_detail or view.note or (
                    tr("Checked {0}").format(checked_time(view.checked_at, now)) if view.checked_at else "")) if text))
            parts["check"].setText(view.action or tr("Check now"))
            parts["check"].setEnabled(not view.busy)
            parts["schedule"].setText(tr("Edit schedule") if controls.plan().enabled else tr("Set up schedule"))
            parts["schedule"].setEnabled(controls.active is None)

    def _build_about(
        self,
        updater: GitHubReleaseUpdater,
        confirm_install: Callable[[str], bool] | None,
    ) -> QWidget:
        page, root, _intro = self._page(
            (tr('About {0}').format(PRODUCT.display_name)),
            tr("Check your installed version and updates, or learn how UsageLoop works."),
        )
        # Create the single updater here before refresh_clock can use its signals.
        # Opening About itself never starts a check or any provider work.
        self.update_panel = UpdatePanel(
            updater,
            confirm_install=confirm_install,
            platform_name=self.platform_name,
        )
        self.update_panel.installer_launched.connect(self._exit_for_update)
        self.update_panel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        root.addWidget(self.update_panel)
        about = QFrame()
        about.setObjectName("aboutHero")
        about_layout = QHBoxLayout(about)
        self.about_columns = about_layout
        about_layout.setContentsMargins(24, 22, 24, 22)
        about_layout.setSpacing(26)
        story = QVBoxLayout()
        story.setSpacing(12)
        product_title = QLabel(PRODUCT.display_name)
        product_title.setObjectName("aboutProductTitle")
        story.addWidget(product_title)
        version = QLabel(
            tr('Version {0} · {1} · MIT licensed').format(PRODUCT.version, self.platform_name)
        )
        version.setObjectName("secondaryMetric")
        story.addWidget(version)
        self.about_description = QLabel(
            tr("Codex and Gemini each start a five-hour window when you use them. If one ends while "
            "you’re away, the next normally waits until you come back. With this PC awake, UsageLoop can start "
            "it with one short request from your included allowance, so its reset clock is already counting "
            "down when you return. UsageLoop does not increase your quota or bypass limits.")
        )
        self.about_description.setProperty("muted", True)
        self.about_description.setWordWrap(True)
        self.about_description.setMinimumWidth(320)
        self.about_description.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        story.addWidget(self.about_description)
        credit = QLabel(tr("Thanks to dongyue-19 for the original Antigravity integration and dashboard design."))
        credit.setWordWrap(True)
        story.addWidget(credit)

        self.about_steps: list[QFrame] = []
        for number, title, detail in (
            ("1", tr("You turn on a schedule"), tr("Codex and Gemini each have their own. They both start off.")),
            ("2", tr("UsageLoop starts the next one"), tr("One minimal request can begin it while this PC is awake.")),
            ("3", tr("No shortcuts or extra quota"), tr("Your existing limits and weekly protection still apply.")),
        ):
            step = QFrame()
            step.setObjectName("aboutStep")
            step_layout = QHBoxLayout(step)
            step_layout.setContentsMargins(12, 9, 12, 9)
            step_layout.setSpacing(12)
            badge = QLabel(tr(number))
            badge.setObjectName("aboutStepNumber")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFixedSize(28, 28)
            step_copy = QVBoxLayout()
            step_copy.setSpacing(2)
            step_title = QLabel(tr(title))
            step_title.setObjectName("aboutStepTitle")
            step_detail = QLabel(tr(detail))
            step_detail.setProperty("muted", True)
            step_detail.setWordWrap(True)
            step_copy.addWidget(step_title)
            step_copy.addWidget(step_detail)
            step_layout.addWidget(badge)
            step_layout.addLayout(step_copy, 1)
            story.addWidget(step)
            self.about_steps.append(step)
        about_layout.addLayout(story, 3)

        action_panel = QFrame()
        action_panel.setObjectName("aboutActions")
        actions = QVBoxLayout(action_panel)
        actions.setContentsMargins(16, 15, 16, 15)
        actions.setSpacing(8)
        self.about_action_title = QLabel(tr("Project links"))
        self.about_action_title.setObjectName("weeklyGroupTitle")
        actions.addWidget(self.about_action_title)
        self.about_link_buttons: dict[str, QPushButton] = {}
        for label, url in (
            (tr("View source"), PRODUCT.github_url),
            (tr("Releases"), PRODUCT.releases_url),
            (tr("Report a problem"), PRODUCT.bug_report_url),
            (tr("Request a feature"), PRODUCT.feature_request_url),
        ):
            button = RowButton(tr(label), trailing="external")
            button.clicked.connect(
                lambda checked=False, target=url: QDesktopServices.openUrl(QUrl(target))
            )
            self.about_link_buttons[label] = button
            actions.addWidget(button)

        star_title = QLabel(tr("Finding UsageLoop useful?"))
        star_title.setObjectName("secondaryMetric")
        actions.addSpacing(6)
        actions.addWidget(star_title)
        self.star_description = QLabel(
            tr("A GitHub star helps other Codex users discover the project and lets us know it’s worth "
            "continuing to improve.")
        )
        self.star_description.setProperty("muted", True)
        self.star_description.setWordWrap(True)
        actions.addWidget(self.star_description)
        self.star_button = QPushButton(tr("★ Open GitHub to star UsageLoop"))
        self.star_button.setObjectName("primaryButton")
        self.star_button.clicked.connect(
            lambda checked=False: QDesktopServices.openUrl(QUrl(PRODUCT.github_url))
        )
        actions.addWidget(self.star_button)
        actions.addStretch()
        about_layout.addWidget(action_panel, 2)
        root.addWidget(about)

        support, support_layout = make_surface_card(
            tr("Codex support"),
            tr("UsageLoop checks that the installed Codex client still supports every action it needs before automation runs."),
            icon="check_circle",
        )
        support_status = QLabel(
            tr("UsageLoop is an independent open-source project. It is not affiliated with, endorsed by, "
            "or sponsored by OpenAI, Google or Anthropic. Codex behavior can evolve, so compatibility is checked by capability "
            "instead of trusting a version string.")
        )
        support_status.setProperty("muted", True)
        support_status.setWordWrap(True)
        support_layout.addWidget(support_status)
        privacy, privacy_layout = make_surface_card(
            tr("Privacy and safety"),
            tr("Codex, Antigravity and Claude Code keep their own sign-ins. UsageLoop never reads tokens, "
            "credentials or conversations. A Gemini or Claude schedule remembers its account as a one-way code, "
            "not an address."),
            icon="shield",
        )
        boundaries = QLabel(
            tr("\u2022 Every schedule is off until you switch it on\n"
            "\u2022 Update checks run only when you press the button, and never touch your plan\n"
            "\u2022 Countdowns are calculated locally and cause no traffic\n"
            "\u2022 If it’s unclear whether a request arrived, nothing more is sent until its window would be over\n"
            "\u2022 Weekly limits are respected before any action is considered")
        )
        boundaries.setObjectName("secondaryMetric")
        boundaries.setWordWrap(True)
        privacy_layout.addWidget(boundaries)
        support_privacy = QHBoxLayout()
        self.about_support_columns = support_privacy
        support_privacy.setSpacing(14)
        support_privacy.addWidget(support, 1)
        support_privacy.addWidget(privacy, 1)
        root.addLayout(support_privacy)
        root.addStretch()
        return page

    def show_page(self, index: int) -> None:
        if not 0 <= index < self.pages.count():
            return
        self.pages.setCurrentIndex(index)
        for button_index, button in enumerate(self.nav_buttons):
            button.setProperty("active", button_index == index)
            button.style().unpolish(button)
            button.style().polish(button)
        self._paint_nav_icons(index)
        if index == 1:
            self._update_diagnostics(now=time.time())
        elif index == self.HISTORY_PAGE:
            self.start_history.set_enabled(self._enabled_providers())
            self.start_history.refresh()
        elif index == 2:
            # A return visit must reveal the update action even after reading
            # the longer project and safety information further down About.
            self.pages.widget(2).verticalScrollBar().setValue(0)

    def _check_updates_for_model_support(self) -> None:
        self.show_page(2)
        self.update_panel.start_model_support_check()

    def _tick(self) -> None:
        """Count down each second while someone can see it.

        In the tray the 15 second check already keeps the tooltip and the menu
        current, so months in the background don't cost a redraw every second.
        """
        shown = self.isVisible() and not self.isMinimized()
        if shown or any(window is not None and window.isVisible()
                        for window in (self.mini_usage_window, self.usage_snapshot, self.welcome, self.schedule_check)):
            self.refresh_clock()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_clock()

    def refresh_clock(self, *, now: float | None = None) -> None:
        current = time.time() if now is None else now
        self.antigravity.tick(current)
        self.claude.tick(current)
        enabled = self.controller.settings.automation_enabled
        paused = self.controller.settings.pause_active(current)
        self._sync_automation_toggles(enabled)
        pause_button = self.schedule_card.pause_button
        pause_button.setVisible(
            paused or (self.controller.settings.automation_enabled
                       and self.controller.settings.schedule_mode in {DAILY, WEEKLY})
        )
        pause_button.setText(tr("Resume automation" if paused else "Pause until tomorrow"))
        if pause_button.property("iconState") != paused:
            pause_button.setProperty("iconState", paused)
            set_button_icon(pause_button, "play" if paused else "pause")
        pause_button.setEnabled(enabled and not self.active_operations)
        target = self.controller.settings.tomorrow_first_start(current)
        pause_button.setToolTip(
            tr("Wait for the current operation to finish." if self.active_operations else
            ("Return to your saved schedule." if paused else
             (tr("Pause until tomorrow's first start: {0}").format(pause_until_text(target))) if target is not None else ""))
        )
        for provider_id, state in self.controller.states.items():
            operational = operational_presentation(
                self.controller.settings, state, now=current,
                checking=self.active_operations.get(provider_id) == "probe",
                persistence_error=self.controller.persistence_error,
            )
            card = self.provider_cards.get(provider_id)
            if card is not None:
                card.update_state(
                    state, now=current, automation_enabled=enabled,
                    operational=operational,
                )
                card.action_button.setVisible(self._can_start_loop(provider_id, now=current))
                card.action_button.setEnabled(not self._detecting)
                card.sync_button.setEnabled(
                    not self._detecting and provider_id not in self.active_operations
                )
        codex = self.controller.states.get("codex")
        if codex is not None:
            operational = operational_presentation(
                self.controller.settings, codex, now=current,
                checking=self.active_operations.get("codex") == "probe",
                persistence_error=self.controller.persistence_error,
            )
            checking = self.active_operations.get("codex") == "probe"
            needs_check = (
                not codex.automation_supported
                or self.controller.settings.compatible_runtime_identities.get("codex") != codex.runtime_identity
            )
            self.recheck_dashboard_button.setVisible(
                codex.installed and needs_check
                and "codex" in self.controller.settings.checked_runtime_identities
            )
            for button in (self.recheck_button, self.recheck_dashboard_button):
                button.setEnabled(codex.installed and not self.active_operations and self.controller.persistence_error is None)
                button.setText(tr("Checking Codex…" if checking else "Recheck Codex compatibility"))
            self.compatibility_status.setText(
                tr("Checking usage and models. Allow about 30 seconds. No model request is sent."
                if checking else
                "ChatGPT or Codex was not found. Install one, sign in, then reopen UsageLoop."
                if not codex.installed else
                codex.detail if needs_check else
                "Compatibility confirmed. Your saved schedule and safety checks still apply.")
            )
            self.schedule_card.update_schedule(
                self.controller.settings, codex, now=current,
                next_action=operational.next_action,
                weekly_only=self.monitor_snapshot is not None and self.monitor_snapshot.weekly_only,
            )
            self._set_overall_icon(
                "✓" if operational.tone == "success" else
                "!" if operational.tone == "warning" else "○",
                operational.tone,
            )
            self.overall_title.setText(operational.banner_title)
            self.overall_detail.setText(operational.banner_detail)

            if codex.weekly_used_percent is None:
                self.weekly_value.setText('—')
                self.weekly_detail.setText(tr("Not available in the last read-only sync"))
                self.weekly_bar.setValue(0)
                self.weekly_status.set_status(tr("NOT CHECKED"), "neutral")
            else:
                try:
                    weekly_reset = (
                        format_datetime(datetime.fromtimestamp(codex.weekly_reset_at), "%a %I:%M %p")
                        if codex.weekly_reset_at is not None
                        else tr("reset time unavailable")
                    )
                except (OSError, OverflowError, ValueError):
                    weekly_reset = tr("reset time unavailable")
                self.weekly_detail.setText(
                    tr('{0:g}% used · resets {1}').format(codex.weekly_used_percent, weekly_reset)
                )
                remaining = 100 - codex.weekly_used_percent
                self.weekly_value.setText(tr('{0:g}% remaining').format(remaining))
                self.weekly_bar.setValue(int(remaining))
                weekly_safe = codex.weekly_used_percent < WEEKLY_PROTECTION_PERCENT
                reset_passed = codex.weekly_reset_at is not None and codex.weekly_reset_at <= current
                if reset_passed:
                    self.weekly_detail.setText(self.weekly_detail.text() + tr(" · Reset passed; sync to update"))
                self.weekly_status.set_status(
                    tr("PROTECTED") if not weekly_safe else tr("SYNC NEEDED") if reset_passed else tr("SAFE"),
                    "warning" if not weekly_safe else "neutral" if reset_passed else "success",
                )
            self.weekly_bar.setEnabled(codex.weekly_used_percent is not None)
            self.weekly_bar.setAccessibleName(tr('Weekly allowance  {0}').format(self.weekly_value.text()))
            self._refresh_last_automatic_start(now=current)
            self.schedule_card.fit_wrapped_text()
        identity = codex.runtime_identity if codex is not None and codex.installed else None
        installed = codex is not None and codex.installed
        busy = self._detecting or bool(self.active_operations)
        self.connection_dashboard_button.setVisible(not installed or self.monitor_read_failed)
        self._offer_setup(not installed)
        if self.welcome is not None and self.welcome.isVisible():
            self._present_welcome(installed=installed, busy=busy)
        self.connection_dashboard_button.setEnabled(not busy)
        self.refresh_usage_button.setEnabled(installed and not busy)
        self.refresh_usage_button.setText(tr("Refreshing usage…" if self.active_operations.get("codex") == "snapshot" else "Refresh usage"))
        self._present_connection_check(identity)
        self._update_diagnostics(now=current)
        if self.monitor_identity is not None and self.monitor_identity != identity:
            self._clear_monitor_readings()
        if self.usage_snapshot is not None and self.usage_snapshot.isVisible():
            self.usage_snapshot.interval_minutes = self.controller.settings.monitoring.interval_minutes
            self.usage_snapshot.present(now=current)
        if self.mini_usage_window is not None and self.mini_usage_window.isVisible():
            settings = self.controller.settings
            self.mini_usage_window.present(self.monitor_snapshot, now=current,
                interval=settings.monitoring.interval_minutes, automation=settings.automation_enabled,
                can_refresh=installed and not busy)
        tooltip = operational_presentation(
            self.controller.settings, codex, now=current,
            checking=self.active_operations.get("codex") == "probe",
            persistence_error=self.controller.persistence_error,
        ).tray_text
        verified_reset_at = codex.reset_at if codex is not None and codex.last_verified_at is not None else None
        self._present_dashboard_usage(operational.kind if codex is not None else None, now=current,
                                      verified_reset_at=verified_reset_at)
        self._present_providers(codex, operational if codex is not None else None, now=current)
        self._present_startup()
        self._present_schedule_check(codex, operational if codex is not None else None, now=current)
        allowance = self.monitor_tray_text(now=current)
        reset_line = self.monitor_tray_resets(now=current)
        tooltip = "\n".join(line for line in (allowance, reset_line, tooltip) if line)
        if tooltip != self.current_tray_tooltip:
            self.current_tray_tooltip = tooltip
            self.tray_tooltip_changed.emit(tooltip)
        self.presentation_changed.emit()

    def provider_views(self, now: float) -> dict:
        """Every tracked subscription, in card order."""
        codex = self.controller.states.get("codex")
        views = {"codex": codex_view(
            self.monitor_snapshot, now=now, interval=self.controller.settings.monitoring.interval_minutes,
            installed=codex is not None and codex.installed, failed=self.monitor_read_failed,
            reading=self.active_operations.get("codex") == "snapshot")}
        if self.antigravity.enabled:
            views["agy"] = self.agy_controls.explain(self.antigravity.view(now), now)
        if self.claude.enabled:
            views["claude"] = self.claude.view(now)
        return views

    def _present_providers(self, codex, operational, *, now: float) -> None:
        views = self.provider_views(now)
        busy = self._detecting or bool(self.active_operations)
        if codex is not None:
            settings = self.controller.settings
            self.codex_row.present(
                codex_schedule(settings, codex, operational, now=now,
                               busy=self.active_operations.get("codex") in {"probe", "sync", "bootstrap", "rollover"},
                               weekly_only=self.monitor_snapshot is not None and self.monitor_snapshot.weekly_only),
                can_start=self._can_start_loop("codex", now=now) and not busy,
                can_check=codex.installed and not busy,
                recheck=not self.recheck_dashboard_button.isHidden(), enabled=settings.automation_enabled)
        partner = self.antigravity.partner_view(now) if self.antigravity.enabled else None
        plans = {"codex": plan_label(self.monitor_snapshot.plan) if self.monitor_snapshot else "",
                 "claude": self.claude.plan_name}
        if self.dashboard_view == "overview":
            self.overview.present(views, now=now, partner=partner, snapshot=self.monitor_snapshot, plans=plans)
        elif self.dashboard_view == "agy":
            self.agy_details.present([views["agy"], partner], views["codex"], now=now)
            self.agy_details.neighbour.present(*(headline(views["claude"], now) if "claude" in views else (tr("Add Claude"), "")))
        elif self.dashboard_view == "claude":
            self.claude_details.present([views["claude"]], views["codex"], now=now)
            self.claude_details.cards[0].subtitle.setText(" · ".join(
                part for part in (tr("Direct subscription"), plans["claude"]) if part))
            self.claude_details.neighbour.setVisible(partner is not None)
            if partner is not None:
                self.claude_details.neighbour.present(*headline(partner, now))
        reading = [view for view in views.values() if view.busy]
        if self.dashboard_view in views:
            reading = [views[self.dashboard_view]] if views[self.dashboard_view].busy else []
        self.refresh_all_button.setEnabled(not reading)
        self._refresh_provider_settings(views, now)
        checked = max((view.checked_at for view in views.values() if view.checked_at), default=None)
        self.footer_checked.setText(tr("Last checked {0}").format(checked_time(checked, now)) if checked else "")
        if self.mini_usage_window is not None and self.mini_usage_window.isVisible():
            self.mini_usage_window.show_providers(
                {key: view for key, view in views.items() if key != "codex"}, now=now, busy=bool(reading))

    def _app_state_changed(self, state: Qt.ApplicationState) -> None:
        if state == Qt.ApplicationState.ApplicationActive:
            # Someone may be coming back from Windows' own settings.
            self.pc_settings.forget()
            self._present_startup()

    def _present_startup(self) -> None:
        """Show the switch as it's registered, and say so when Windows disagrees."""
        startup, _sleep = self.pc_settings.read()
        if startup is not StartupState.UNKNOWN:
            with QSignalBlocker(self.startup_toggle):
                self.startup_toggle.setChecked(startup is not StartupState.OFF)
        self.startup_note.present(startup)
        if self.welcome is not None:
            self.welcome.set_startup(self.startup_toggle.isChecked(), startup)

    def _present_schedule_check(self, codex, operational, *, now: float) -> None:
        lines = self.schedule_card.check_line, self.overview.schedules.check_line
        found = []
        if codex is not None:
            fix = ("setup", tr("Set up")) if not codex.installed else (
                ("recheck", tr("Recheck Codex compatibility")) if not self.recheck_dashboard_button.isHidden()
                else ("sync", tr("Sync schedule")))
            found.append(codex_item(
                self.controller.settings, codex, operational, now=now, last=self.last_action_label.text(),
                can_start=self._can_start_loop("codex", now=now), fix=fix))
        found += [provider_item(controls, now) for controls in (self.agy_controls, self.claude_controls)]
        schedules = tuple(item for item in found if item is not None)
        for line in lines:
            line.setVisible(bool(schedules))
        if not schedules:
            if self.schedule_check is not None:
                self.schedule_check.close()
            return
        starts_with_pc, sleep = self.pc_settings.read()
        pc = pc_items(starts_with_pc, sleep, self.platform_name)
        tone, text = check_headline(schedules, pc, sleep, now)
        for line in lines:
            line.present(tone, text)
        if self.schedule_check is not None:
            self.schedule_check.present(schedules, pc)

    def show_schedule_check(self) -> None:
        if self.schedule_check is None:
            self.schedule_check = ScheduleCheckDialog(self)
            self.schedule_check.fix_requested.connect(self._fix_schedule)
        self.pc_settings.forget()
        self.refresh_clock()
        self.schedule_check.show()
        self.schedule_check.raise_()
        self.schedule_check.activateWindow()

    def _fix_schedule(self, fix: str) -> None:
        {
            "sync": lambda: self.start_usage_sync("codex"),
            "recheck": self.recheck_compatibility,
            "start": lambda: self.start_bootstrap("codex"),
            "setup": self._fix_connection,
            "startup": lambda: self.startup_toggle.setChecked(True),
            "startup_settings": open_startup_settings,
            "power": open_power_settings,
            "agy": self.agy_controls.sign_in,
            "claude": self.claude_controls.sign_in,
        }[fix]()
        self.pc_settings.forget()
        self.refresh_clock()

    def _present_dashboard_usage(self, schedule_status: str | None, *, now: float,
                                 verified_reset_at: int | None) -> None:
        snapshot = self.monitor_snapshot
        interval = self.controller.settings.monitoring.interval_minutes
        estimate = forecast(self.allowance_history.period("five_hour"), now) if snapshot is not None else None
        self.usage_cards.present(snapshot, now=now, interval=interval, verified_reset_at=verified_reset_at,
                                 estimate=estimate,
                                 recent={name: recent_use(self.allowance_history.period(name), now)
                                         for name in ("five_hour", "weekly")} if snapshot is not None else None)
        checked = tr("Last checked: {0}").format(activity_time(snapshot.quota.observed_at)) if snapshot else ""
        if checked and not snapshot.is_fresh(now, interval):
            checked += " · " + tr("Older reading")
        plan = plan_label(snapshot.plan) if snapshot else ""
        if plan:
            checked += " · " + plan
        self.dashboard_usage_summary.setText(checked)
        self.dashboard_usage_summary.setVisible(bool(checked))
        self.dashboard_status_rule.setVisible(
            bool(checked) and self.dashboard_status_header.direction() == QBoxLayout.Direction.LeftToRight)
        if self.monitor_read_failed and self.overall_icon.property("tone") != "warning":
            self.overall_title.setText(tr("Couldn’t refresh usage."))
            self.overall_detail.setText(tr("Try again, or check that ChatGPT or Codex is signed in."))
            self._set_overall_icon("!", "warning")
        elif snapshot is not None and schedule_status in {"first_run", "automation_off", "active_window"}:
            fresh = snapshot.is_fresh(now, interval)
            self.overall_title.setText(tr("Usage checked" if fresh else "Usage reading is old"))
            self.overall_detail.hide()
            self._set_overall_icon("✓" if fresh else "○", "success" if fresh else "info")
            return
        self.overall_detail.show()

    def monitor_tray_text(self, *, now: float) -> str:
        return tray_allowance(self.monitor_snapshot, now=now,
                              interval=self.controller.settings.monitoring.interval_minutes)

    def monitor_tray_resets(self, *, now: float) -> str:
        return tray_resets(self.monitor_snapshot, now=now,
                           interval=self.controller.settings.monitoring.interval_minutes)

    def show_mini_usage(self) -> None:
        if self.mini_usage_window is None:
            self.mini_usage_window = MiniUsageWindow()
            self.mini_usage_window.setStyleSheet(self.styleSheet())
            self.mini_usage_window.refresh_requested.connect(self.refresh_all)
        self.mini_usage_window.show()
        self.refresh_clock()
        self.mini_usage_window.raise_()

    def show_usage_snapshot(self, *, tab: int = 0, refresh: bool = True) -> None:
        if self.usage_snapshot is None:
            self.usage_snapshot = UsageSnapshotDialog(self, history=self.allowance_history)
            self.usage_snapshot.set_keep_history(self.controller.settings.monitoring.keep_history)
            self.usage_snapshot.keep_history_changed.connect(self.monitoring_options.keep.setChecked)
            self.usage_snapshot.regular_checks_requested.connect(self.monitoring_options.check_regularly)
            self.usage_snapshot.read_requested.connect(lambda: self._start_monitor_read("snapshot"))
            self.usage_snapshot.activity_requested.connect(lambda: self._start_monitor_read("activity"))
            self.usage_snapshot.connection_requested.connect(self._open_connection_check)
        was_visible = self.usage_snapshot.isVisible()
        self.usage_snapshot.tabs.setCurrentIndex(tab)
        self.usage_snapshot.show()
        self.usage_snapshot.raise_()
        self.usage_snapshot.activateWindow()
        if was_visible:
            return
        self.refresh_clock()
        self.usage_snapshot.set_snapshot(self.monitor_snapshot)
        if self.active_operations.get("codex") == "activity":
            self.usage_snapshot.set_reading(True)
        interval = self.controller.settings.monitoring.interval_minutes
        if refresh and (self.monitor_snapshot is None or not self.monitor_snapshot.is_fresh(time.time(), interval)):
            self._start_monitor_read("snapshot")

    def show_allowance_guide(self) -> None:
        if self.allowance_guide is None:
            self.allowance_guide = AllowanceGuide(self)
            self.allowance_guide.check_requested.connect(self._measure_usage)
        self.allowance_guide.show()
        self.allowance_guide.raise_()
        self.allowance_guide.activateWindow()

    def _measure_usage(self) -> None:
        self._start_monitor_read("snapshot")
        # A check already under way answers this too. Anything else means none can start.
        if self.active_operations.get("codex") != "snapshot":
            self.allowance_guide.check_failed()

    def offer_welcome(self) -> None:
        """Show setup once, and only to someone who is new here."""
        if not self.controller.settings.welcome_seen and self.controller.set_welcome_seen():
            self.show_welcome()

    def show_welcome(self) -> None:
        if self.welcome is None:
            self.welcome = WelcomeDialog(self.controller.settings.monitoring, self)
            self.welcome.look_again.connect(self._start_detection)
            self.welcome.check_requested.connect(self.check_codex_connection)
            self.welcome.usage_requested.connect(lambda: self._start_monitor_read("snapshot"))
            self.welcome.preferences_changed.connect(self._welcome_preferences)
            self.welcome.schedule_changed.connect(self._welcome_schedule)
            self.welcome.startup.toggled.connect(self.startup_toggle.setChecked)
            self._show_welcome_schedule()
            self._present_startup()
        settings = self.controller.settings
        # One time for every day would replace a routine someone already chose.
        self.welcome.offer_schedule(
            len(set(settings.weekly_start_times or ())) == 1 if settings.schedule_mode == WEEKLY
            else settings.schedule_set_at is None and not settings.automation_enabled)
        self.welcome.show()
        self.welcome.raise_()
        self.welcome.activateWindow()
        self.refresh_clock()

    def _welcome_preferences(self, settings: MonitoringSettings) -> None:
        self._monitoring_changed(settings)
        self.monitoring_options.set_preferences(self.controller.settings.monitoring)

    def _welcome_schedule(self, enabled: bool, selected: QTime) -> None:
        """One time for every day. Settings has the rest, such as a later weekend."""
        settings = self.controller.settings
        if enabled:
            week = ((selected.hour(), selected.minute()),) * 7
            if settings.schedule_mode != WEEKLY or settings.weekly_start_times != week:
                if not self.controller.set_weekly_routine(week):
                    self._show_persistence_warning()
                self._sync_schedule_mode()
        if enabled != self.controller.settings.automation_enabled:
            self._automation_toggled(enabled)
            self._sync_automation_toggles(self.controller.settings.automation_enabled)
        self._show_welcome_schedule()
        self.refresh_clock()

    def _show_welcome_schedule(self) -> None:
        settings = self.controller.settings
        times = settings.weekly_start_times or ((settings.daily_start_hour, settings.daily_start_minute),)
        self.welcome.set_schedule(settings.automation_enabled, QTime(*times[0]))

    def _present_welcome(self, *, installed: bool, busy: bool) -> None:
        connection = self.connection_result[1] if self.connection_result is not None else None
        if installed and connection is None and not busy:
            # The check only reads, so there's no reason to make someone press it.
            self.check_codex_connection()
            return
        self.welcome.present(installed=installed, looking=self._detecting, busy=busy, connection=connection,
                             checking=self.active_operations.get("codex") == "connection")

    def _offer_setup(self, needed: bool) -> None:
        """Setting up is the one useful action until there's something to read."""
        self.refresh_usage_button.setHidden(needed)
        button = self.connection_dashboard_button
        name = "primaryButton" if needed else "secondaryButton"
        if button.objectName() != name:
            button.setObjectName(name)
            button.setText(tr("Set up" if needed else "Check connection"))
            set_button_icon(button, "plug")
            button.style().unpolish(button)
            button.style().polish(button)

    def _fix_connection(self) -> None:
        codex = self.controller.states.get("codex")
        if codex is None or not codex.installed:
            self.show_welcome()
        else:
            self._open_connection_check()

    def _start_monitor_read(self, action: str, *, background: bool = False) -> None:
        dialog = self.usage_snapshot
        visible = dialog is not None and dialog.isVisible()
        if self._detecting or self.active_operations:
            if not background and visible and "codex" not in self.active_operations:
                dialog.set_status(tr("Wait for the current operation to finish."))
            return
        state = self.controller.states.get("codex")
        provider = self.providers.get("codex")
        if state is None or not state.installed or state.runtime_identity is None or provider is None:
            if visible:
                dialog.set_status(tr("ChatGPT or Codex not found"), troubleshoot=True)
            return

        identity = state.runtime_identity
        if self.monitor_identity is not None and self.monitor_identity != identity:
            self._clear_monitor_readings()
        self.active_operations["codex"] = action
        if action == "activity":
            self.monitor_identity = identity
            operation = provider.read_token_activity
            if visible:
                dialog.start_activity_read()
        else:
            interval = self.controller.settings.monitoring.interval_minutes
            self.monitor_next_read = time.monotonic() + interval * 60
            operation = provider.read_usage_snapshot
        if visible:
            dialog.set_reading(True)
        worker = OperationWorker("codex", lambda: (identity, operation(identity)))
        worker.signals.completed.connect(self._operation_completed)
        worker.signals.failed.connect(self._operation_failed)
        self.thread_pool.start(worker)
        self.refresh_clock()

    def _maybe_refresh_usage(self) -> None:
        if self.controller.settings.monitoring.interval_minutes and time.monotonic() >= self.monitor_next_read:
            self._start_monitor_read("snapshot", background=True)

    def _clear_monitor_readings(self) -> None:
        self.monitor_snapshot = None
        self.monitor_read_failed = False
        self.monitor_identity = None
        self.monitor_next_read = 0.0
        if self.usage_snapshot is not None:
            self.usage_snapshot.set_snapshot(None)
            self.usage_snapshot.discard_activity()
            if self.active_operations.get("codex") == "activity":
                self.usage_snapshot.set_reading(True)

    def _finish_monitor_read(self, provider_id: str, action: str, result: tuple) -> None:
        identity, data = result
        state = self.controller.states.get(provider_id)
        dialog = self.usage_snapshot
        if state is None or not state.installed or state.runtime_identity != identity:
            show_status = dialog is not None and (
                action == "snapshot" or dialog.finish_activity_read(None)
            )
            self._clear_monitor_readings()
            if show_status:
                dialog.set_status(tr("Codex changed. Refresh usage to check again."))
            if self.allowance_guide is not None:
                self.allowance_guide.check_failed()
            return
        self.monitor_identity = identity
        if action == "activity":
            if dialog is not None:
                dialog.finish_activity_read(data)
            return
        self.monitor_snapshot = data
        self.monitor_read_failed = False
        self.allowance_history.add(data, keep=self.controller.settings.monitoring.keep_history)
        if dialog is not None:
            dialog.set_snapshot(data)
        if self.allowance_guide is not None:
            self.allowance_guide.take(data)
        self._notify_monitor_read(data, now=time.time())

    def _notify_monitor_read(self, snapshot: MonitoringSnapshot, *, now: float) -> None:
        if not self.monitor_notifications_available:
            return
        settings = self.controller.settings.monitoring
        pending = monitor_notices(snapshot, settings, now=now)
        for notice in self.monitor_notices.claim(pending, now=now):
            if notice.reset is not None:
                self.notification_requested.emit(
                    tr("Banked reset expiring"),
                    tr("Expires: {0}").format(activity_time(notice.reset.expires_at)) + "\n" +
                    advice_text(snapshot, notice.reset, now=now, interval=settings.interval_minutes),
                )
            else:
                self.notification_requested.emit(
                    tr("ChatGPT & Codex allowance is low"),
                    tr("{0}: {1:g}% remaining").format(window_label(notice.window), notice.remaining),
                )

    def _notify_provider_read(self, reader) -> None:
        if not self.monitor_notifications_available:
            return
        now = time.time()
        pending = bucket_notices(reader.key, reader.buckets, self.controller.settings.monitoring, now=now)
        for notice in self.monitor_notices.claim(pending, now=now):
            name = {"Gemini": "Gemini", "Claude": "Claude", "Claude / GPT": tr("Antigravity partner models")}.get(
                notice.group, "Claude · " + notice.group)
            window = short_label(WindowView(notice.window, notice.remaining, None))
            self.notification_requested.emit(
                tr("{0} allowance is low").format(name), window + " · " + percent_text(notice.remaining))

    def _label_codex_controls(self):
        alone = self._single_provider()
        self.schedule_card.automation_heading.setText(tr("Automation") if alone else tr("Codex automation"))

    def _provider_toggled(self, key: str, enabled: bool, *, saved: bool) -> None:
        """Turning a subscription on is a request to see it, so check it once right away."""
        parts = self.provider_settings[key]
        reader, controls = ((self.antigravity, self.agy_controls) if key == "agy"
                            else (self.claude, self.claude_controls))
        if not saved:
            parts["toggle"].blockSignals(True)
            parts["toggle"].setChecked(reader.enabled)
            parts["toggle"].blockSignals(False)
            self._show_persistence_warning()
            return
        parts["background"].blockSignals(True)
        parts["background"].setChecked(False)
        parts["background"].blockSignals(False)
        parts["more"].setVisible(enabled)
        reader.set_enabled(enabled)
        controls.changed()
        self._label_codex_controls()
        page = self.pages.currentIndex()
        self.show_dashboard_view("overview")
        self.show_page(page)
        if enabled:
            reader.check()

    def _background_toggled(self, key: str, reader, checked: bool, *, saved: bool) -> None:
        if saved:
            reader.set_background(checked)
            self.refresh_clock()
            return
        switch = self.provider_settings[key]["background"]
        switch.blockSignals(True)
        switch.setChecked(reader.background)
        switch.blockSignals(False)
        self._show_persistence_warning()

    def _antigravity_changed(self, enabled: bool) -> None:
        self._provider_toggled("agy", enabled, saved=self.controller.set_antigravity(enabled))

    def _claude_changed(self, enabled: bool) -> None:
        self._provider_toggled("claude", enabled, saved=self.controller.set_claude(enabled))

    def _agy_background_changed(self, checked: bool) -> None:
        if self.antigravity.enabled:
            self._background_toggled("agy", self.antigravity, checked,
                                     saved=self.controller.set_antigravity(True, background=checked))

    def _claude_background_changed(self, checked: bool) -> None:
        if self.claude.enabled:
            self._background_toggled("claude", self.claude, checked,
                                     saved=self.controller.set_claude(True, background=checked))

    def _monitoring_changed(self, settings: MonitoringSettings) -> None:
        before = self.controller.settings.monitoring
        interval_changed = settings.interval_minutes != before.interval_minutes
        if not self.controller.set_monitoring(settings):
            self.monitoring_options.set_preferences(self.controller.settings.monitoring)
            self._show_persistence_warning()
        else:
            if interval_changed:
                self.monitor_next_read = 0.0
            if settings.keep_history and not before.keep_history:
                self.allowance_history.save_latest()
        if self.usage_snapshot is not None:
            self.usage_snapshot.set_keep_history(self.controller.settings.monitoring.keep_history)
            self.usage_snapshot.redraw_history()
        if self.welcome is not None:
            self.welcome.set_preferences(self.controller.settings.monitoring)
        self.refresh_clock()

    def _clear_history(self) -> None:
        if not self.confirm_clear_history():
            return
        cleared = self.allowance_history.clear()
        if self.usage_snapshot is not None:
            self.usage_snapshot.redraw_history()
        self.history_feedback.setText(tr("Usage history deleted." if cleared else "Couldn’t delete the usage history."))
        self.history_feedback.show()
        self.refresh_clock()

    def _send_test_alert(self) -> None:
        if self.monitor_notifications_available:
            self.notification_requested.emit(
                tr("UsageLoop test alert"),
                tr("Desktop alerts are working if you can see this."),
            )
            self.test_alert_feedback.setText(
                tr("Test requested. If it doesn’t appear, check your desktop notification settings.")
            )
        else:
            self.test_alert_feedback.setText(tr("Desktop alerts need a system tray that supports notifications."))
        self.test_alert_feedback.show()

    def check_codex_connection(self) -> None:
        provider = self.providers.get("codex")
        if provider is None or self._detecting or self.active_operations:
            return
        state = self.controller.states.get("codex")
        identity = state.runtime_identity if state is not None and state.installed else None
        self.connection_result = None
        self.active_operations["codex"] = "connection"
        worker = OperationWorker("codex", lambda: (identity, provider.check_connection(identity)))
        worker.signals.completed.connect(self._operation_completed)
        worker.signals.failed.connect(self._operation_failed)
        self.thread_pool.start(worker)
        self.refresh_clock()

    def _open_connection_check(self) -> None:
        if self.usage_snapshot is not None:
            self.usage_snapshot.close()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.show_page(1)
        self.pages.widget(1).ensureWidgetVisible(self.settings_connection_card, 12, 12)
        self.connection_button.setFocus(Qt.FocusReason.OtherFocusReason)
        self.check_codex_connection()

    def _present_connection_check(self, identity: str | None) -> None:
        self.connection_button.setEnabled(not self._detecting and not self.active_operations)
        if self.active_operations.get("codex") == "connection":
            self.connection_status.set_status("Checking Codex…", "info")
            self.connection_detail.hide()
            return
        if self.connection_result is None:
            self.connection_status.set_status("Not checked", "neutral")
            self.connection_detail.hide()
            return
        checked_identity, status = self.connection_result
        if checked_identity != identity:
            status = ConnectionStatus.RUNTIME_CHANGED
            self.connection_result = (identity, status)
        title, detail = describe_connection(status)
        self.connection_status.set_status(title, "success" if status == ConnectionStatus.CONNECTED else "warning")
        self.connection_detail.setText(tr(detail))
        self.connection_detail.show()

    def show_recent_starts(self) -> None:
        if not self._single_provider():
            self.show_start_history()
            self.show()
            self.raise_()
            return
        if not hasattr(self, "recent_starts_dialog"):
            history = getattr(self.providers.get("codex"), "history", None)
            self.recent_starts_dialog = RecentStartsDialog(history, self)
        self.recent_starts_dialog.refresh()
        self.recent_starts_dialog.show()
        self.recent_starts_dialog.raise_()
        self.recent_starts_dialog.activateWindow()

    def _refresh_last_automatic_start(self, *, now: float) -> None:
        history = getattr(self.providers.get("codex"), "history", None)
        if history is None:
            self.last_action_label.setText(tr("Last automatic start: None yet"))
            return
        try:
            stat = history.path.stat()
        except FileNotFoundError:
            self._last_history_signature = None
            self.last_action_label.setText(tr("Last automatic start: None yet"))
            return
        except OSError:
            self._last_history_signature = None
            self.last_action_label.setText(tr("Last automatic start: History unavailable"))
            return
        # Clock ticks need no JSONL reread unless history or the displayed day changed.
        signature = (stat.st_mtime_ns, stat.st_size, datetime.fromtimestamp(now).date())
        if signature != self._last_history_signature:
            self.last_action_label.setText(tr(automatic_start_history_copy(history, now=now)))
            self._last_history_signature = signature

    def toggle_temporary_pause(self, *, now: float | None = None) -> None:
        current = time.time() if now is None else now
        # A running worker may already be sending. Never promise a pause mid-flight.
        if self.active_operations or not self.controller.settings.automation_enabled:
            return
        if self.controller.settings.pause_active(current):
            saved = self.controller.resume_automation()
        elif self.controller.settings.tomorrow_first_start(current) is not None:
            saved = self.controller.pause_until_tomorrow(now=current)
        else:
            return
        if not saved:
            self._show_persistence_warning()
        # Resume/expiry only removes the gate. The normal timer evaluates safety.
        self.refresh_clock(now=current)

    def evaluate_automation(self, *, now: float | None = None) -> None:
        self._start_detection(now=now)

    def _start_detection(self, *, now: float | None = None) -> None:
        if self._detecting or self.active_operations:
            return
        self._detecting = True
        self._evaluation_time = now
        worker = OperationWorker("codex", self.controller.detect_local_states)
        worker.signals.completed.connect(self._detection_completed)
        worker.signals.failed.connect(self._detection_failed)
        self.thread_pool.start(worker)
        self.refresh_clock(now=now)

    def _detection_completed(self, _provider_id: str, detections: dict[str, ProviderViewState]) -> None:
        self._detecting = False
        explicit = self._explicit_recheck
        self._explicit_recheck = False
        self.controller.apply_local_states(detections)
        current = time.time() if self._evaluation_time is None else self._evaluation_time
        if explicit:
            state = self.controller.states.get("codex")
            if state is not None and state.installed and self.controller.persistence_error is None:
                self._start_operation("codex", "probe")
        else:
            self._evaluate_verified_automation(now=current)
            self._maybe_refresh_usage()
        self.refresh_clock(now=current)

    def _detection_failed(self, _provider_id: str, _category: str) -> None:
        self._detecting = False
        self._explicit_recheck = False
        self.refresh_clock()

    def _evaluate_verified_automation(self, *, now: float) -> None:
        for provider_id in self.controller.expire_compatibility(now=now):
            self._notify_compatibility(provider_id,
                tr("Codex connection needs attention"),
                tr("Read-only retries ended. Automatic starts remain paused."), kind="terminal")
        for provider_id, state in self.controller.states.items():
            if state.compatibility_incident_id and self.controller.record_blocked_opportunity(
                provider_id, now=now
            ):
                known = describe_failure(state.compatibility_failure_category)
                self._notify_compatibility(provider_id,
                    tr("Scheduled start blocked"),
                    tr(known[0]) + ". " + tr(known[1]) if known else
                    tr("Codex needs a compatibility check. No start was sent."), kind="blocked")
        for provider_id, decision in self.controller.decisions(now=now).items():
            if provider_id in self.active_operations:
                continue
            if decision.action == "PROBE":
                self._start_operation(provider_id, "probe", automatic=True)
            elif decision.action == "ROLLOVER":
                self._start_operation(provider_id, "rollover")
            elif decision.action == "NONE" and self.controller.claim_recovery_opportunity(provider_id, now=now):
                self._start_operation(provider_id, "probe", automatic=True, opportunity=True)

    def _can_start_loop(self, provider_id: str, *, now: float) -> bool:
        state = self.controller.states.get(provider_id)
        settings = self.controller.settings
        if state is None:
            return False
        if not operational_presentation(settings, state, now=now,
                                        checking=self.active_operations.get(provider_id) == "probe",
                                        persistence_error=self.controller.persistence_error).manual_start_visible:
            return False
        # A reported reset remains useful for quota timing. It only hides this
        # manual action when the current reading actually proves an anchor.
        current_anchor = (
            state.reset_at is not None and state.reset_at > now
            and (state.quota_state == "ANCHORED" or (
                state.quota_state is None and state.last_verified_at is not None
            ))
        )
        return (
            provider_id == "codex" and settings.automation_enabled
            and not settings.pause_active(now)
            and state.installed and state.automation_supported
            and state.runtime_identity is not None
            and settings.compatible_runtime_identities.get(provider_id) == state.runtime_identity
            and self.controller.persistence_error is None
            and provider_id not in self.active_operations
            and state.status not in {"Starting", "Checking", "Needs attention"}
            and not current_anchor
        )

    def start_bootstrap(self, provider_id: str) -> None:
        if (self._detecting or not self._can_start_loop(provider_id, now=time.time())
                or not self.confirm_bootstrap()):
            return
        if self._detecting or not self._can_start_loop(provider_id, now=time.time()):
            return
        self._start_operation(provider_id, "bootstrap")

    def start_usage_sync(self, provider_id: str) -> None:
        if provider_id in self.active_operations or self._detecting:
            return
        provider = self.providers.get(provider_id)
        state = self.controller.states.get(provider_id)
        card = self.provider_cards.get(provider_id)
        if provider is None or state is None or not state.installed:
            if card is not None:
                card.set_sync_state("unavailable")
            return
        self.active_operations[provider_id] = "sync"
        if card is not None:
            card.set_sync_state("syncing")
        worker = OperationWorker(
            provider_id,
            lambda: provider.sync_usage(current_state=state),
        )
        worker.signals.completed.connect(self._operation_completed)
        worker.signals.failed.connect(self._operation_failed)
        self.thread_pool.start(worker)
        self.refresh_clock()

    def recheck_compatibility(self) -> None:
        """One explicit read-only probe; never enable automation or run a turn."""
        if self.active_operations or self.controller.persistence_error is not None:
            return
        self._explicit_recheck = True
        self._start_detection()

    def _start_operation(
        self, provider_id: str, action: str, *, automatic: bool = False, opportunity: bool = False,
    ) -> None:
        provider = self.providers.get(provider_id)
        if provider is None:
            return
        state = self.controller.states[provider_id]
        pending = replace(state, status="Checking" if action == "probe" else "Starting",
                          detail="Checking Codex safely.")
        saved = self.controller.update_provider_state(
            pending
        )
        if not saved:
            self.refresh_clock()
            return
        self.active_operations[provider_id] = action
        if action == "probe":
            self._probe_context[provider_id] = (state, pending, automatic, opportunity)
            def check_if_current() -> _CheckedCompatibility | None:
                settings = self.controller.settings
                if automatic and (
                    not settings.automation_enabled or settings.pause_active(time.time())
                    or self.controller.states.get(provider_id) != pending
                ):
                    return None
                return _check_compatibility(provider, state.runtime_identity)

            worker = OperationWorker(provider_id, check_if_current)
        else:
            settings = self.controller.settings
            options = ({"first_start_after": settings.schedule_set_at}
                       if action == "rollover" and settings.schedule_mode != CONTINUOUS else {})
            worker = OperationWorker(
                provider_id, lambda: provider.run_action(action, current_state=state, **options))
        worker.signals.completed.connect(self._operation_completed)
        worker.signals.failed.connect(self._operation_failed)
        self.thread_pool.start(worker)
        self.refresh_clock()

    def _operation_completed(self, provider_id: str, result: object) -> None:
        action = self.active_operations.pop(provider_id, None)
        if action in {"snapshot", "activity"}:
            self._finish_monitor_read(provider_id, action, result)
        elif action == "connection":
            self.connection_result = result
            checked_identity, status = result
            if checked_identity is not None and self.monitor_identity == checked_identity and status in {
                ConnectionStatus.SIGN_IN_REQUIRED, ConnectionStatus.RUNTIME_CHANGED,
            }:
                self._clear_monitor_readings()
                if status == ConnectionStatus.SIGN_IN_REQUIRED:
                    self.monitor_next_read = time.monotonic() + self.controller.settings.monitoring.interval_minutes * 60
        elif isinstance(result, _CheckedCompatibility):
            context = self._probe_context.pop(provider_id, None)
            if action != "probe" or context is None:
                self.refresh_clock()
                return
            prior, pending, automatic, opportunity = context
            if result.detected.runtime_identity != pending.runtime_identity:
                if self.controller.states[provider_id] == pending:
                    self.controller.apply_local_states({provider_id: result.detected})
                self.refresh_clock()
                return
            result = result.result
            current = self.controller.states[provider_id]
            if (current != pending or result.runtime_identity != pending.runtime_identity or
                    (automatic and (not self.controller.settings.automation_enabled
                                    or self.controller.settings.pause_active(time.time())))):
                if current == pending:
                    self.controller.update_provider_state(prior)
                self.refresh_clock()
                return
            notified = prior.compatibility_notified
            saved = self.controller.apply_compatibility(
                provider_id, result, explicit=not automatic, opportunity=opportunity,
            )
            if saved and result.compatible and notified:
                self.notification_requested.emit(tr("Codex connection restored"),
                    tr("UsageLoop can follow the saved schedule again. Safety checks still apply."))
            elif saved and not result.compatible and self.controller.states[provider_id].compatibility_next_retry_at is None:
                self._notify_compatibility(provider_id, tr("Codex connection needs attention"),
                    tr("Automatic starts are paused. Recheck Codex when ready."), kind="terminal")
        elif isinstance(result, ProviderOperationResult):
            if result.state.runtime_identity != self.controller.states[provider_id].runtime_identity:
                self.refresh_clock()
                return
            if action in {"bootstrap", "rollover"} and result.preflight_failure is not None:
                self.controller.apply_compatibility(
                    provider_id, result.preflight_failure, failure_origin="pre_send",
                )
            elif action == "sync":
                saved = self.controller.apply_sync_result(result.state)
            else:
                self.controller.apply_operation_result(
                    result.outcome, result.state, now=time.time()
                )
                if action == "rollover" and result.outcome == "ANCHOR_VERIFIED":
                    self._announce_first_start(result.state)
            if action == "sync":
                self.provider_cards[provider_id].set_sync_state(
                    "updated"
                    if saved and result.outcome == "SYNC_UPDATED"
                    else "inconclusive"
                )
        elif action == "probe":
            self._restore_pending_probe(provider_id)
        self.refresh_clock()

    def _announce_first_start(self, state: ProviderViewState) -> None:
        """Say once, ever, that the schedule works. After that, History has the details."""
        try:
            starts = [attempt for attempt in self.providers["codex"].history.trigger_attempts()
                      if attempt.mode == "rollover" and attempt.state == "verified"]
        except (AttributeError, HistoryStateError, OSError):
            return
        if len(starts) == 1 and state.reset_at is not None:
            self.notification_requested.emit(
                tr("Your schedule works"),
                tr("UsageLoop started a five-hour window. It should reset: {0}").format(
                    _schedule_time(state.reset_at, now=time.time())))

    def _restore_pending_probe(self, provider_id: str) -> None:
        context = self._probe_context.pop(provider_id, None)
        if context is not None:
            prior, pending, _automatic, _opportunity = context
            if self.controller.states[provider_id] == pending:
                self.controller.update_provider_state(prior)

    def _operation_failed(self, provider_id: str, category: str) -> None:
        action = self.active_operations.pop(provider_id, None)
        if action == "connection":
            state = self.controller.states.get(provider_id)
            identity = state.runtime_identity if state is not None and state.installed else None
            self.connection_result = (identity, ConnectionStatus.SERVER_UNAVAILABLE)
            self.refresh_clock()
            return
        if action in {"snapshot", "activity"}:
            dialog = self.usage_snapshot
            activity_failed_in_view = action == "activity" and dialog is not None and dialog.finish_activity_read(None)
            if category in {"auth_unavailable", "authentication_unavailable", "codex_runtime_changed"}:
                self._clear_monitor_readings()
                # Sign-in failures will be checked again on the normal cadence.
                self.monitor_next_read = time.monotonic() + self.controller.settings.monitoring.interval_minutes * 60
            if action == "snapshot":
                self.monitor_read_failed = True
                if self.allowance_guide is not None:
                    self.allowance_guide.check_failed()
            if dialog is not None:
                if activity_failed_in_view:
                    dialog.set_status(tr("Couldn’t load Codex activity."))
                elif action == "snapshot":
                    dialog.set_status(tr("Couldn’t refresh usage."), troubleshoot=True)
            self.refresh_clock()
            return
        if action == "probe":
            self._restore_pending_probe(provider_id)
            self.refresh_clock()
            return
        if action == "sync":
            card = self.provider_cards.get(provider_id)
            if card is not None:
                card.set_sync_state("inconclusive")
            self.refresh_clock()
            return
        if action in {"bootstrap", "rollover"}:
            state = self.controller.states[provider_id]
            runtime_changed = category == "codex_runtime_changed"
            self.controller.apply_compatibility(
                provider_id,
                CompatibilityResult(
                    False, "Needs attention",
                    "The start check stopped before a request was sent." if runtime_changed else
                    "A request may have been sent. UsageLoop will not retry that attempt.",
                    state.runtime_identity or "unavailable", failure_category=category,
                    failure_stage="connect" if runtime_changed else None,
                ),
                failure_origin="pre_send" if runtime_changed else "unknown_start",
            )
        self.refresh_clock()

    def _notify_compatibility(self, provider_id: str, title: str, message: str, *, kind: str) -> None:
        if self.controller.mark_compatibility_notified(provider_id, kind=kind):
            self.notification_requested.emit(title, message)

    def _automation_toggled(self, enabled: bool) -> None:
        if enabled and not self.confirm_enable():
            self._sync_automation_toggles(False)
            return
        if not self.controller.set_automation_enabled(enabled):
            self._sync_automation_toggles(
                self.controller.settings.automation_enabled
            )
            self._show_persistence_warning()
            self.refresh_clock()
            return
        self.refresh_clock()
        if enabled:
            self.evaluate_automation()

    def _sync_automation_toggles(self, enabled: bool) -> None:
        for toggle in (
            self.automation_toggle,
            self.dashboard_automation_toggle,
        ):
            toggle.blockSignals(True)
            toggle.setChecked(enabled)
            toggle.blockSignals(False)

    def _set_overall_icon(self, glyph: str, tone: str) -> None:
        self.overall_icon.setText(tr(glyph))
        self.overall_icon.setProperty("tone", tone)
        self.overall_icon.style().unpolish(self.overall_icon)
        self.overall_icon.style().polish(self.overall_icon)

    def _startup_toggled(self, enabled: bool) -> None:
        previous = self.controller.settings.start_with_windows
        try:
            self.startup_manager.set_enabled(enabled)
        except OSError:
            self.startup_toggle.blockSignals(True)
            self.startup_toggle.setChecked(not enabled)
            self.startup_toggle.blockSignals(False)
            self._present_startup()  # Setup has the same switch.
            QMessageBox.warning(
                self,
                tr("Startup setting not changed"),
                tr('{0} did not allow the per-user startup setting to be changed.').format(self.platform_name),
            )
            return
        if not self.controller.set_start_with_windows(enabled):
            try:
                self.startup_manager.set_enabled(previous)
            except OSError:
                pass
            self.startup_toggle.blockSignals(True)
            self.startup_toggle.setChecked(previous)
            self.startup_toggle.blockSignals(False)
            self._show_persistence_warning()
        self.pc_settings.forget()
        self.refresh_clock()

    def _schedule_mode_changed(self) -> None:
        mode = self.schedule_mode.currentData()
        if not self.controller.set_schedule_mode(str(mode)):
            self._show_persistence_warning()
        self._sync_schedule_mode()
        self.refresh_clock()

    def _sync_schedule_mode(self) -> None:
        self.schedule_mode.blockSignals(True)
        index = self.schedule_mode.findData(self.controller.settings.schedule_mode)
        if index >= 0:
            self.schedule_mode.setCurrentIndex(index)
        self.schedule_mode.blockSignals(False)
        self._sync_weekly_editor()

    def _daily_time_changed(self, selected: QTime) -> None:
        if not self.controller.set_daily_start_time(
            selected.hour(), selected.minute()
        ):
            self.daily_time.blockSignals(True)
            self.daily_time.setTime(
                QTime(
                    self.controller.settings.daily_start_hour,
                    self.controller.settings.daily_start_minute,
                )
            )
            self.daily_time.blockSignals(False)
            self._show_persistence_warning()
        self.refresh_clock()

    @staticmethod
    def _weekly_time_editor(
        object_name: str, initial_time: QTime | None = None
    ) -> TimeEntry:
        editor = TimeEntry(initial_time)
        editor.setObjectName(object_name)
        return editor

    @staticmethod
    def _weekly_preview_metric(
        layout: QHBoxLayout, title: str
    ) -> tuple[QLabel, QLabel]:
        metric = QFrame()
        metric.setObjectName("weeklyPreviewMetric")
        metric.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        metric_layout = QVBoxLayout(metric)
        metric_layout.setContentsMargins(12, 9, 12, 10)
        metric_layout.setSpacing(3)
        title_label = QLabel(tr(title))
        title_label.setObjectName("weeklyPreviewLabel")
        title_label.setWordWrap(True)
        value_label = QLabel()
        value_label.setObjectName("weeklyPreviewValue")
        metric_layout.addWidget(title_label)
        metric_layout.addWidget(value_label)
        layout.addWidget(metric, 1)
        return title_label, value_label

    def _weekly_values(self) -> tuple[tuple[int, int], ...]:
        return tuple(
            (editor.time().hour(), editor.time().minute())
            for editor in self.weekly_day_times
        )

    def _sync_weekly_editor(self) -> None:
        values = self.controller.settings.weekly_start_times or (
            (
                self.controller.settings.daily_start_hour,
                self.controller.settings.daily_start_minute,
            ),
        ) * 7
        for editor, (hour, minute) in zip(self.weekly_day_times, values):
            editor.blockSignals(True)
            editor.setTime(QTime(hour, minute))
            editor.blockSignals(False)
        self.weekday_quick_time.setTime(QTime(*values[0]))
        self.weekend_quick_time.setTime(QTime(*values[5]))

    def _weekly_day_time_changed(self, index: int, selected: QTime) -> None:
        values = list(self._weekly_values())
        values[index] = (selected.hour(), selected.minute())
        if not self.controller.set_weekly_start_times(values):
            self._sync_weekly_editor()
            self._show_persistence_warning()
        else:
            self._sync_weekly_editor()
        self.refresh_clock()

    def _apply_weekly_group(
        self,
        indices: range,
        selected: QTime,
        button: QPushButton,
        normal_text: str,
    ) -> None:
        values = list(self._weekly_values())
        for index in indices:
            values[index] = (selected.hour(), selected.minute())
        if not self.controller.set_weekly_start_times(values):
            self._sync_weekly_editor()
            self._show_persistence_warning()
        else:
            self._sync_weekly_editor()
            button.setText(tr("Applied"))
            QTimer.singleShot(
                1_500,
                lambda: button.setText(tr(normal_text)),
            )
        self.refresh_clock()

    def _show_persistence_warning(self) -> None:
        QMessageBox.warning(
            self,
            tr("Setting not saved"),
            tr("UsageLoop could not save that setting, so it was changed back. Automatic starts are paused until local state can be written again."),
        )

    def _update_diagnostics(self, *, now: float) -> None:
        daily = self.controller.settings.schedule_mode == "daily"
        weekly = self.controller.settings.schedule_mode == WEEKLY
        self.daily_time_row.setVisible(daily)
        self.weekly_schedule_panel.setVisible(weekly)
        self.schedule_explanation.setText(
            tr("Wait for the selected local time after the current window ends."
            if daily
            else (
                "Use a first-start time for each day, then keep windows rolling until it is time to pause for tomorrow."
                if weekly
                else "Start the next window after the current reset and safety check."
            ))
        )
        codex = self.controller.states.get("codex")
        self.daily_schedule_example.setText(
            tr(daily_schedule_example(
                codex.reset_at if codex is not None else None,
                hour=self.controller.settings.daily_start_hour,
                minute=self.controller.settings.daily_start_minute,
                now=now,
            ))
        )
        if self.controller.settings.weekly_start_times is not None:
            preview = weekly_schedule_preview_details(
                self.controller.settings.weekly_start_times,
                now=now,
            )
            self.weekly_preview_day.setText(tr(preview.day).upper())
            self.weekly_preview_first_value.setText(tr(preview.first_start))
            self.weekly_preview_reset_value.setText(tr(preview.next_reset))
            self.weekly_preview_pause_value.setText(tr(preview.pause_start))
        events = ()
        history = self.controller.error_history
        if self.pages.currentIndex() == 1 and history is not None:
            reader = getattr(history, "recent_compatibility_events", None)
            if callable(reader):
                try:
                    events = reader(limit=10)
                except (HistoryStateError, OSError):
                    events = ()
        summary = tr(technical_summary(
            self.controller.states,
            self.controller.settings,
            persistence_error=self.controller.persistence_error is not None,
            compatibility_events=events,
            now=now,
        ))
        if self.connection_result is not None:
            summary += "\n" + tr("Connection check: {0}").format(self.connection_result[1].value)
        self.diagnostic_text.setText(summary)

    def _copy_diagnostics(self, _checked: bool = False) -> None:
        try:
            clipboard = QApplication.clipboard()
            if clipboard is None:
                raise RuntimeError(tr("The desktop clipboard is unavailable"))
            clipboard.setText(self.diagnostic_text.text())
        except Exception:
            self.copy_summary_button.setText(tr("Copy failed"))
            QMessageBox.warning(
                self,
                tr("Summary not copied"),
                tr('{0} did not allow UsageLoop to copy the diagnostic summary. Try again after closing other clipboard tools.').format(self.platform_name),
            )
            return
        self.copy_summary_button.setText(tr("Copied"))
        QTimer.singleShot(
            2_000,
            lambda: self.copy_summary_button.setText(tr("Copy this summary")),
        )

    def _exit_for_update(self) -> None:
        application = QApplication.instance()
        if application is None:
            self.update_panel._operation_failed(
                "install",
                tr("The installer started, but UsageLoop could not close automatically. Close it before continuing setup."),
            )
            return
        try:
            QTimer.singleShot(200, application.quit)
        except Exception:
            self.update_panel._operation_failed(
                "install",
                tr("The installer started, but UsageLoop could not close automatically. Close it before continuing setup."),
            )
            return
        self.force_close = True

    def _confirm_enable(self) -> bool:
        answer = QMessageBox.question(
            self,
            tr("Keep your Codex reset clock running?"),
            tr('{0} will use your signed-in Codex client only after its safety checks pass. It checks weekly allowance, sends one minimal request, then verifies the reset.\n\nStarting a window uses a small amount of your plan. If it’s unclear whether a start arrived, UsageLoop waits until that window would be over before it starts another.').format(PRODUCT.display_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_clear_history(self) -> bool:
        answer = QMessageBox.question(
            self,
            tr("Delete usage history?"),
            tr("This deletes the saved checks on this PC. It doesn’t change your allowance or schedule."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_bootstrap(self) -> bool:
        answer = QMessageBox.question(
            self,
            tr("Start my first window now?"),
            tr("UsageLoop first checks quota without spending it. Only if no window is running and "
            "the safety checks pass will it send one small request and verify the reset clock. "
            "Your chosen routine then takes over. "
            "If it’s unclear whether a start arrived, UsageLoop waits until that window would be over before it starts another."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        return answer == QMessageBox.StandardButton.Yes

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.hide_on_close and not self.force_close:
            self.closed_to_tray = True
            self.hide()
            event.ignore()
            return
        if self.mini_usage_window is not None:
            self.mini_usage_window.close()
        for worker in (self.agy_controls, self.claude_controls, self.antigravity, self.claude):
            worker.cancel()
        event.accept()


class DesktopShell:
    #: How long to wait for a tray before treating this desktop as one without.
    TRAY_WAIT_MS = 15_000

    def __init__(self, window: MainWindow):
        self.window = window
        self.menu = menu = QMenu()
        self.status_action = menu.addAction(window.current_tray_tooltip)
        self.status_action.setEnabled(False)
        self.usage_status_action = menu.addAction("")
        self.usage_status_action.setEnabled(False)
        self.reset_status_action = menu.addAction("")
        self.reset_status_action.setEnabled(False)
        #: One line per extra subscription, then Gemini's partner models.
        self.provider_lines = {key: menu.addAction("") for key in ("agy", "partner", "claude")}
        for line in self.provider_lines.values():
            line.setEnabled(False)
        self.refresh_action = menu.addAction(tr("Refresh all"))
        self.refresh_action.triggered.connect(window.refresh_all)
        self.pause_action = menu.addAction(tr("Pause until tomorrow's first start"))
        self.pause_action.triggered.connect(window.toggle_temporary_pause)
        menu.addSeparator()
        open_action = menu.addAction(tr('Open {0}').format(PRODUCT.display_name))
        open_action.triggered.connect(self.restore_window)
        self.usage_snapshot_action = menu.addAction(tr("Usage snapshot"))
        self.usage_snapshot_action.triggered.connect(window.show_usage_snapshot)
        self.mini_usage_action = menu.addAction(tr("Mini usage view"))
        self.mini_usage_action.triggered.connect(window.show_mini_usage)
        self.history_action = menu.addAction(tr("Start history"))
        self.history_action.triggered.connect(window.show_recent_starts)
        menu.addSeparator()
        quit_action = menu.addAction(tr('Quit {0}').format(PRODUCT.display_name))
        quit_action.triggered.connect(self.quit)
        menu.aboutToShow.connect(self.refresh_menu)
        self.window.presentation_changed.connect(self.refresh_menu)
        self.refresh_menu()
        self.tray = self._make_tray()
        # At sign-in on Linux, UsageLoop can start before the desktop's tray does,
        # so closing the window doesn't quit until the wait below is over. Qt
        # always reports a tray on Windows and adds the icon itself once the
        # taskbar is there, so none of the waiting applies to it.
        self.tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.window.monitor_notifications_available = self.tray_available and QSystemTrayIcon.supportsMessages()
        self.window.hide_on_close = True
        QApplication.setQuitOnLastWindowClosed(False)
        self.tray_watch = QTimer(window)
        self.tray_watch.timeout.connect(self.look_for_tray)
        application = QApplication.instance()
        if application is not None:
            application.aboutToQuit.connect(self._hide_tray)
        if self.tray_available:
            self.tray.show()
        else:
            self.tray_watch.start(1_000)
            QTimer.singleShot(self.TRAY_WAIT_MS, window, self._stop_waiting)

    def _make_tray(self) -> QSystemTrayIcon:
        tray = QSystemTrayIcon(make_app_icon(), self.window)
        tray.setToolTip(tr(self.window.current_tray_tooltip))
        tray.setContextMenu(self.menu)
        tray.activated.connect(self._tray_activated)
        self.window.tray_tooltip_changed.connect(tray.setToolTip)
        self.window.notification_requested.connect(tray.showMessage)
        return tray

    def _hide_tray(self) -> None:
        self.tray.hide()

    def look_for_tray(self) -> None:
        """Move into a tray that appeared after UsageLoop started."""
        if self.tray_available or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray_watch.stop()
        # Qt picks the kind of tray when the icon is made, so the first one can't be reused.
        self.tray.deleteLater()
        self.tray = self._make_tray()
        self.tray_available = True
        self.window.monitor_notifications_available = QSystemTrayIcon.supportsMessages()
        self.window.hide_on_close = True
        QApplication.setQuitOnLastWindowClosed(False)
        self.tray.show()

    def _stop_waiting(self) -> None:
        """Never leave UsageLoop running with no way to reach it.

        A GNOME session without a status-notifier extension has no tray at all.
        The window is then the only way in, and closing it quits.
        """
        self.look_for_tray()  # One may have appeared since the last look.
        if self.tray_available:
            return
        self.tray_watch.setInterval(30_000)  # Someone can still turn a tray on.
        self.window.hide_on_close = False
        QApplication.setQuitOnLastWindowClosed(True)
        if self.window.isVisible():
            return
        if self.window.closed_to_tray:
            self.quit()
            return
        self.window.show()
        self.window.offer_welcome()

    def refresh_menu(self, *, now: float | None = None) -> None:
        current = time.time() if now is None else now
        settings = self.window.controller.settings
        paused = settings.pause_active(current)
        status = tr(tray_tooltip_text(
            settings, self.window.controller.states.get("codex"), now=current,
            persistence_error=self.window.controller.persistence_error,
        ))
        allowance = self.window.monitor_tray_text(now=current)
        if not self.window._single_provider():
            # With several subscriptions listed, every line names its own.
            status = status.replace(PRODUCT.display_name, tr("Codex schedule"), 1)
            allowance = summary_line("Codex", self.window.provider_views(current)["codex"], current)
        self.status_action.setText(status)
        self.usage_status_action.setText(allowance)
        self.usage_status_action.setVisible(bool(allowance))
        resets = self.window.monitor_tray_resets(now=current)
        self.reset_status_action.setText(resets)
        self.reset_status_action.setVisible(bool(resets))
        agy, claude = self.window.antigravity, self.window.claude
        for key, name, view in (
            ("agy", "Gemini", agy.view(current) if agy.enabled else None),
            ("partner", tr("Claude & GPT via Google"), agy.partner_view(current) if agy.enabled and agy.buckets else None),
            ("claude", "Claude", claude.view(current) if claude.enabled else None),
        ):
            # Menus read a lone ampersand as a keyboard shortcut.
            self.provider_lines[key].setText(summary_line(name, view, current).replace("&", "&&") if view is not None else "")
            self.provider_lines[key].setVisible(view is not None and (key != "partner" or bool(view.windows)))
        self.refresh_action.setVisible(agy.enabled or claude.enabled)
        target = settings.tomorrow_first_start(current)
        self.pause_action.setVisible(paused or target is not None)
        self.pause_action.setText(
            tr("Resume automation" if paused else
            (tr('Pause until {0}').format(pause_until_text(target))) if target is not None else
            "Pause until tomorrow's first start")
        )
        self.pause_action.setEnabled(settings.automation_enabled and not self.window.active_operations)

    def hide_window(self) -> None:
        self.window.hide()

    def restore_window(self) -> None:
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def quit(self) -> None:
        self.window.force_close = True
        self._hide_tray()
        self.window.close()
        application = QApplication.instance()
        if application is not None:
            application.quit()

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.restore_window()
