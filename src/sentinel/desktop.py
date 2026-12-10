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
    QComboBox,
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .i18n import LANGUAGES, format_datetime, language_preference, product_tr, save_language, tr

from .app_controller import ApplicationController, detect_provider
from .activity import RecentStartsDialog, RecentStartsList, activity_time
from .app_state import (
    AppSettings,
    ProviderViewState,
    automation_decision,
    format_countdown,
)
from .chain import WEEKLY_PROTECTION_PERCENT
from .branding import make_app_icon, render_mark
from .host import platform_label
from .monitoring import MonitoringNoticeLog, MonitoringSettings, MonitoringSnapshot, monitor_notices
from .overview import AGY_CYAN, CODEX_GREEN, CombinedWindow, DualUsageCard
from .product import PRODUCT
from .presentation import operational_presentation
from .provider_runtime import ProviderOperationResult
from .providers import CompatibilityResult
from .schedule import DAILY, WEEKLY, schedule_summary
from .diagnostics import ConnectionStatus, describe_connection, technical_summary
from .history import HistoryStateError
from .ui_components import (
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
    screen_ratio,
    set_button_icon,
    daily_schedule_example,
    make_surface_card,
    present_provider_state,
    weekly_schedule_preview_details,
    pause_until_text,
    automatic_start_history_copy,
)
from .ui_icons import make_icon
from .ui_theme import TOKENS, desktop_stylesheet
from .update_ui import UpdatePanel
from .updates import GitHubReleaseUpdater
from .usage_snapshot import (
    MiniUsageWindow, MonitoringOptions, UsageSnapshotDialog,
    advice_text, tray_allowance, tray_resets, window_label,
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
    DASHBOARD_PAGE, SETTINGS_PAGE, ABOUT_PAGE, SCHEDULE_PAGE, HISTORY_PAGE = range(5)
    NAV_PAGES = (DASHBOARD_PAGE, SCHEDULE_PAGE, HISTORY_PAGE, SETTINGS_PAGE, ABOUT_PAGE)
    PAGE_NAMES = ("Dashboard", "Schedule", "Run history", "Settings", "About")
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
        self.confirm_bootstrap = confirm_bootstrap or self._confirm_bootstrap
        self.active_operations: dict[str, str] = {}
        self._probe_context: dict[str, tuple[ProviderViewState, ProviderViewState, bool, bool]] = {}
        self._detecting = False
        self._explicit_recheck = False
        self._evaluation_time: float | None = None
        self.thread_pool = QThreadPool.globalInstance()
        self.hide_on_close = False
        self.force_close = False
        self.current_tray_tooltip = PRODUCT.display_name
        self.usage_snapshot: UsageSnapshotDialog | None = None
        self.agy_activity_dialog: UsageSnapshotDialog | None = None
        self.connection_result: tuple[str | None, ConnectionStatus] | None = None
        self.monitor_snapshot: MonitoringSnapshot | None = None
        self.mini_usage_window: MiniUsageWindow | None = None
        self.monitor_read_failed = False
        self.agy_reading: tuple[str, MonitoringSnapshot] | None = None
        self.agy_failed_identity: str | None = None
        self.monitor_identity: str | None = None
        self.monitor_next_read = 0.0
        self.monitor_notifications_available = False
        self.monitor_notices = MonitoringNoticeLog(controller.store.path.with_name("monitor-notices.json"))
        self._last_history_signature = None

        self.setWindowTitle(PRODUCT.display_name)
        self.setWindowIcon(make_app_icon())
        self.setMinimumSize(720, 560)
        self.resize(1200, 820)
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
        self.pages.addWidget(self._build_schedule_page())
        self.pages.addWidget(self._build_history_page())
        shell.addWidget(self.pages, 1)
        shell.addWidget(self._build_footer())
        self.setCentralWidget(app_root)
        QWidget.setTabOrder(self.nav_buttons[-1], self.update_panel.action_button)
        QWidget.setTabOrder(self.update_panel.action_button, self.update_panel.dismiss_button)
        self._fit_header()
        self._fit_page_columns()

        self.automation_toggle.toggled.connect(self._automation_toggled)
        self.dashboard_automation_toggle.toggled.connect(
            self._automation_toggled
        )
        self.overview_cards["codex"].automation_toggle.toggled.connect(self._automation_toggled)
        for toggle in (self.agy_automation_toggle, self.dashboard_agy_automation_toggle,
                       self.overview_cards["agy"].automation_toggle):
            toggle.toggled.connect(self._agy_automation_toggled)
        self.schedule_card.pause_button.clicked.connect(self.toggle_temporary_pause)
        self.startup_toggle.toggled.connect(self._startup_toggled)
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
        self.clock_timer.timeout.connect(self.refresh_clock)
        self.clock_timer.start(1_000)
        self.automation_timer = QTimer(self)
        self.automation_timer.timeout.connect(self.evaluate_automation)
        self.automation_timer.start(15_000)
        self.refresh_clock()

    #: Windows gives a maximized window an invisible resize border that hangs
    #: past each screen edge. Content flush against the layout edge lands under
    #: it and is clipped, so the header keeps a margin wider than that border.
    HEADER_SIDE_MARGIN = 26
    QUALIFIER_GAP = 8
    CHIP_GAP = 10

    def _build_header(self) -> QWidget:
        """Brand on the left, navigation and trust chip pinned right.

        The brand block is the only elastic item and it is allowed to shrink to
        nothing, so the navigation and chip can never be pushed off the edge no
        matter how narrow or wide the window gets.
        """
        header = QFrame()
        header.setObjectName("appHeader")
        layout = QHBoxLayout(header)
        layout.setContentsMargins(self.HEADER_SIDE_MARGIN, 14, self.HEADER_SIDE_MARGIN, 14)
        layout.setSpacing(16)

        brand = QWidget()
        brand.setObjectName("brandBlock")
        brand.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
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
        second = QLabel('Loop Dual')
        second.setObjectName("wordmarkAccent")
        self.wordmark_labels = (first, second)
        # The qualifier is shown whole or not at all (see _fit_header), so it
        # never sets the brand's floor. Its catalogue text carries leading
        # spaces as a spacer; the layout spacing does that job instead.
        self.wordmark_qualifier = ElidingLabel(tr("for Codex & Antigravity"))
        self.wordmark_qualifier.setObjectName("wordmarkQualifier")
        wordmark.addWidget(first, 0, Qt.AlignmentFlag.AlignBaseline)
        wordmark.addWidget(second, 0, Qt.AlignmentFlag.AlignBaseline)
        wordmark.addSpacing(self.QUALIFIER_GAP)
        wordmark.addWidget(self.wordmark_qualifier, 0, Qt.AlignmentFlag.AlignBaseline)
        wordmark.addStretch()
        self.tagline_label = ElidingLabel(tr(PRODUCT.tagline))
        self.tagline_label.setObjectName("appPurpose")
        identity.addLayout(wordmark)
        identity.addWidget(self.tagline_label)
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
            button = QPushButton(tr(page_name))
            button.setObjectName("navButton")
            button.setProperty("active", index == 0)
            button.setIconSize(QSize(22, 18))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.clicked.connect(
                lambda checked=False, page_index=self.NAV_PAGES[index]: self.show_page(page_index)
            )
            self.nav_buttons.append(button)
            controls_layout.addWidget(button)

        self.trust_chip = QLabel(tr("Local-first"))
        self.trust_chip.setObjectName("trustChip")
        self.trust_chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.trust_chip.setToolTip(
            tr("Every check runs on this PC. Codex keeps its own sign-in.")
        )
        controls_layout.addSpacing(self.CHIP_GAP)
        controls_layout.addWidget(self.trust_chip)
        layout.addWidget(controls, 0)
        self._paint_nav_icons(0)

        self.header_widget = header
        self.header_controls = controls
        self.brand_block = brand
        header.installEventFilter(self)
        return header

    NAV_ICONS = ("home", "calendar", "history", "gear", "info")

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
        self._fit_overview_columns()
        for name in ("settings_columns",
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
        """Drop decorative header parts before anything can be cut off.

        The eliding tagline handles ordinary squeeze. This is the last resort for
        genuinely tiny windows: the tagline, then the trust chip, are hidden
        rather than allowed to clip. Navigation is never hidden.

        Drop order as space runs out: the tagline, then the "for Codex"
        qualifier, then the trust chip, then the navigation icons. Each is
        shown whole or not at all, and navigation text is never cut.
        """
        header = getattr(self, "header_widget", None)
        if header is None:
            return
        available = self.width() - self.HEADER_SIDE_MARGIN * 2
        compact = self.width() < 900
        if getattr(self, "_compact_navigation", None) != compact:
            self._compact_navigation = compact
            for button in self.nav_buttons:
                button.setProperty("compact", compact)
                button.style().unpolish(button)
                button.style().polish(button)
                button.updateGeometry()

        # Measure rather than assume. A larger Windows UI font, or text scaling
        # for accessibility, makes the navigation far wider than it looks at the
        # default size, and a guessed floor silently stopped protecting the chip.
        brand_floor = 44 + self.brand_block.layout().spacing() + self.QUALIFIER_GAP
        brand_floor += sum(label.sizeHint().width() for label in self.wordmark_labels)
        spacing = 6
        icons_hidden = getattr(self, "_nav_icons_hidden", False)
        nav_cost = sum(button.sizeHint().width() for button in self.nav_buttons)
        nav_cost += spacing * max(0, len(self.nav_buttons) - 1)
        # Gaps that stay when the chip hides: brand to controls, and the
        # spacer (with its layout spacing) that sits before the chip.
        nav_cost += header.layout().spacing() + spacing + self.CHIP_GAP
        if icons_hidden:
            nav_cost += self.NAV_ICON_COST * len(self.nav_buttons)
        # Costs are measured with icons, so the decision cannot flip-flop.
        chip_cost = self.trust_chip.sizeHint().width() + spacing
        stacked = available < brand_floor + nav_cost + chip_cost
        inset = 9 if stacked else 14
        header.layout().setContentsMargins(self.HEADER_SIDE_MARGIN, inset, self.HEADER_SIDE_MARGIN, inset)
        header.layout().setDirection(QBoxLayout.Direction.TopToBottom if stacked
                                     else QBoxLayout.Direction.LeftToRight)
        header.layout().setAlignment(self.header_controls, Qt.AlignmentFlag.AlignRight if stacked
                                     else Qt.AlignmentFlag.AlignVCenter)
        hide_icons = available < nav_cost + chip_cost
        if hide_icons != icons_hidden:
            self._nav_icons_hidden = hide_icons
            self._paint_nav_icons(getattr(self, "_active_nav", 0))
        if hide_icons:
            nav_cost -= self.NAV_ICON_COST * len(self.nav_buttons)
        fits_with_chip = available >= (0 if stacked else brand_floor) + nav_cost + chip_cost
        self.trust_chip.setVisible(fits_with_chip)
        used = brand_floor if stacked else brand_floor + nav_cost + (chip_cost if fits_with_chip else 0)
        qualifier_cost = self.wordmark_qualifier.sizeHint().width()
        fits_qualifier = available - used >= qualifier_cost
        self.wordmark_qualifier.setVisible(fits_qualifier)
        if fits_qualifier:
            used += qualifier_cost
        # The tagline is the first thing to go; it is decoration, not navigation.
        self.tagline_label.setVisible(available - brand_floor >= 160 if stacked else
                                      available - brand_floor - nav_cost - (chip_cost if fits_with_chip else 0) >= 125)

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
        layout.addWidget(self.footer_promise, 1)
        version = QLabel(f'{PRODUCT.display_name} v{PRODUCT.version}')
        version.setObjectName("footerVersion")
        version.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout.addWidget(version, 0)
        self.footer_widget = footer
        return footer

    def _page(
        self, title: str, intro: str, *, max_width: int = 1260
    ) -> tuple[QScrollArea, QVBoxLayout, QLabel]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setMaximumWidth(max_width)
        content.setMinimumWidth(560)
        root = QVBoxLayout(content)
        root.setContentsMargins(36, 22, 36, 24)
        root.setSpacing(14)
        title_label = QLabel(tr(title))
        title_label.setObjectName("pageTitle")
        intro_label = QLabel(tr(intro))
        intro_label.setObjectName("pageIntro")
        intro_label.setWordWrap(True)
        root.addWidget(title_label)
        root.addWidget(intro_label)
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
        page, root, _ = self._page("5-hour quota overview", "", max_width=1700)
        root.setContentsMargins(36, 22, 36, 18)
        root.setSpacing(12)
        title = root.takeAt(0).widget()
        title.setObjectName("overviewTitle")
        hero = QHBoxLayout()
        hero.setSpacing(16)
        copy = QVBoxLayout()
        copy.setSpacing(6)
        copy.addWidget(title)
        status = QHBoxLayout()
        status.setSpacing(6)
        self.overall_icon = StatusGlyph('✓')
        self.overall_icon.setObjectName("overallIcon")
        self.overall_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overall_icon.setFixedSize(19, 19)
        status.addWidget(self.overall_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.overall_title = QLabel()
        self.overall_title.setProperty("muted", True)
        self.overall_title.setWordWrap(True)
        status.addWidget(self.overall_title, 0)
        self.overall_detail = QLabel()
        self.overall_detail.setProperty("muted", True)
        self.overall_detail.setWordWrap(True)
        status.addSpacing(7)
        status.addWidget(self.overall_detail, 1)
        copy.addLayout(status)
        self.dashboard_usage_summary = QLabel()
        self.dashboard_usage_summary.setProperty("muted", True)
        self.dashboard_usage_summary.setWordWrap(True)
        copy.addWidget(self.dashboard_usage_summary)
        hero.addLayout(copy, 1)
        self.refresh_usage_button = QPushButton(tr("Refresh all usage"))
        self.refresh_usage_button.setObjectName("primaryButton")
        self.refresh_usage_button.setProperty("overviewRefresh", True)
        set_button_icon(self.refresh_usage_button, "refresh", color=TOKENS.accent_ink)
        self.refresh_usage_button.setToolTip(tr("Reads allowance and banked resets. Sends no model request."))
        self.refresh_usage_button.clicked.connect(self._refresh_all_usage)
        hero.addWidget(self.refresh_usage_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(hero)
        self.overview_recovery = QWidget()
        recovery = QHBoxLayout(self.overview_recovery)
        recovery.setContentsMargins(0, 0, 0, 0)
        self.connection_dashboard_button = QPushButton(tr("Check connection"))
        self.connection_dashboard_button.setObjectName("secondaryButton")
        set_button_icon(self.connection_dashboard_button, "plug")
        self.connection_dashboard_button.clicked.connect(self._open_connection_check)
        recovery.addWidget(self.connection_dashboard_button)
        self.recheck_dashboard_button = QPushButton(tr("Recheck Codex compatibility"))
        self.recheck_dashboard_button.setObjectName("secondaryButton")
        set_button_icon(self.recheck_dashboard_button, "refresh")
        self.recheck_dashboard_button.clicked.connect(self.recheck_compatibility)
        recovery.addWidget(self.recheck_dashboard_button)
        recovery.addStretch()
        root.addWidget(self.overview_recovery)

        self.combined_window = CombinedWindow()
        root.addWidget(self.combined_window)

        self.overview_grid = QGridLayout()
        self.overview_grid.setHorizontalSpacing(16)
        self.overview_grid.setVerticalSpacing(14)
        self.overview_cards = {key: DualUsageCard(key) for key in ("codex", "agy")}
        for provider_id, card in self.overview_cards.items():
            card.detect_button.clicked.connect(
                lambda checked=False, key=provider_id: self._start_monitor_read("snapshot", provider_id=key)
            )
        self.usage_cards = self.overview_cards["codex"].usage
        self.usage_cards.reset_details_button.clicked.connect(
            lambda: self.show_usage_snapshot(tab=UsageSnapshotDialog.RESETS_TAB, refresh=False)
        )
        self.schedule_card = ScheduleCard(codex_accent=CODEX_GREEN, agy_accent=AGY_CYAN)
        self.dashboard_automation_toggle = self.schedule_card.automation_toggle
        self.dashboard_agy_automation_toggle = self.schedule_card.agy_automation_toggle
        self.schedule_card.manage_button.clicked.connect(lambda: self.show_page(self.SCHEDULE_PAGE))
        self.schedule_card.history_button.clicked.connect(self.show_recent_starts)
        self.schedule_card.sync_button.clicked.connect(self._sync_overview_schedules)
        self.last_action_label = self.schedule_card.last_action_label
        self.overview_columns = []
        for heading, card in (
            ("Codex usage and windows", self.overview_cards["codex"]),
            ("Antigravity (AGY) usage and windows", self.overview_cards["agy"]),
            ("Combined schedule and automation", self.schedule_card),
        ):
            column = QWidget()
            body = QVBoxLayout(column)
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(8)
            label = QLabel(tr(heading))
            label.setObjectName("overviewColumnTitle")
            label.setWordWrap(True)
            body.addWidget(label)
            body.addWidget(card, 1)
            self.overview_columns.append(column)
        root.addLayout(self.overview_grid)
        root.addStretch(1)

        self.dashboard_clarifier = QLabel(
            tr("UsageLoop does not add quota or bypass limits. It uses one minimal request to start "
               "your normal next window.")
        )
        self.dashboard_clarifier.setProperty("muted", True)
        self.dashboard_clarifier.setWordWrap(True)
        self.schedule_details = QWidget()
        clock_details = QVBoxLayout(self.schedule_details)
        clock_details.setContentsMargins(0, 4, 0, 0)
        clock_details.setSpacing(10)
        for provider_id, state in self.controller.states.items():
            card = ProviderCard(state)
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
            overview = self.overview_cards.get(provider_id)
            if overview is not None:
                overview.layout().insertWidget(overview.layout().count() - 2, card.action_button)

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

        self.activity_dashboard_button = QPushButton(tr("View Codex activity"))
        self.activity_dashboard_button.setObjectName("secondaryButton")
        set_button_icon(self.activity_dashboard_button, "trend_up")
        self.activity_dashboard_button.clicked.connect(
            lambda: self.show_usage_snapshot(tab=UsageSnapshotDialog.ACTIVITY_TAB, refresh=False)
        )
        return page

    def _fit_overview_columns(self) -> None:
        if not hasattr(self, "overview_grid"):
            return
        width = self.width()
        count = 3 if width >= 1100 else 2 if width >= 840 else 1
        if getattr(self, "_overview_column_count", None) == count:
            return
        self._overview_column_count = count
        for column in self.overview_columns:
            self.overview_grid.removeWidget(column)
        for index in range(3):
            self.overview_grid.setColumnStretch(index, int(index < count))
        for index, column in enumerate(self.overview_columns):
            row, slot = divmod(index, count)
            span = 2 if count == 2 and index == 2 else 1
            self.overview_grid.addWidget(column, row, slot, 1, span)

    def _build_schedule_page(self) -> QWidget:
        page, root, _ = self._page("Schedule", "Manage the shared schedule for Codex and Antigravity.")
        root.addWidget(self.schedule_settings_card)
        root.addStretch(1)
        return page

    def _build_history_page(self) -> QWidget:
        page, root, _ = self._page("Run history", "Latest recorded start attempts for each provider.")
        self.history_tabs = QTabWidget()
        self.history_lists = {}
        for provider_id, title in (("codex", "Codex"), ("agy", "Antigravity")):
            history = getattr(self.providers.get(provider_id), "history", None)
            records = RecentStartsList(history, title)
            self.history_lists[provider_id] = records
            self.history_tabs.addTab(records, title)
        self.history_tabs.setMinimumHeight(340)
        root.addWidget(self.history_tabs, 1)
        actions = QHBoxLayout()
        refresh = QPushButton(tr("Refresh history"))
        refresh.setObjectName("secondaryButton")
        set_button_icon(refresh, "refresh")
        refresh.clicked.connect(self._refresh_history_page)
        actions.addWidget(refresh)
        actions.addWidget(self.activity_dashboard_button)
        self.agy_activity_button = QPushButton(tr("View Antigravity activity"))
        self.agy_activity_button.setObjectName("secondaryButton")
        set_button_icon(self.agy_activity_button, "trend_up")
        self.agy_activity_button.clicked.connect(self.show_agy_activity)
        actions.addWidget(self.agy_activity_button)
        self.history_tabs.currentChanged.connect(self._show_history_activity_button)
        self._show_history_activity_button(self.history_tabs.currentIndex())
        actions.addStretch()
        root.addLayout(actions)
        return page

    def _show_history_activity_button(self, index: int) -> None:
        selected = self.history_tabs.widget(index)
        self.activity_dashboard_button.setVisible(selected is self.history_lists["codex"])
        self.agy_activity_button.setVisible(
            "agy" in self.providers and selected is self.history_lists["agy"]
        )

    def _refresh_history_page(self) -> None:
        for records in self.history_lists.values():
            records.refresh()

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
        self.language_choice = QComboBox()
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
        monitoring_layout.addWidget(self.monitoring_options)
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
            tr("Automation"),
            tr("UsageLoop sends no window-start request while this is off."),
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

        agy_automation_row = QFrame()
        agy_automation_row.setObjectName("settingRow")
        agy_row_layout = QHBoxLayout(agy_automation_row)
        agy_row_layout.setContentsMargins(14, 12, 14, 12)
        agy_copy = QVBoxLayout()
        agy_title = QLabel(tr("Wake Antigravity Gemini windows"))
        agy_title.setObjectName("secondaryMetric")
        agy_hint = QLabel(tr("Uses gemini-4-hydrogen-medium only. Other Antigravity models are disabled."))
        agy_hint.setProperty("muted", True)
        agy_hint.setWordWrap(True)
        agy_copy.addWidget(agy_title)
        agy_copy.addWidget(agy_hint)
        agy_row_layout.addLayout(agy_copy, 1)
        self.agy_automation_toggle = ToggleSwitch()
        self.agy_automation_toggle.setAccessibleName(tr("Antigravity automatic starts"))
        self.agy_automation_toggle.setChecked(self.controller.settings.agy_automation_enabled)
        agy_row_layout.addWidget(self.agy_automation_toggle)
        automation_layout.addWidget(agy_automation_row)

        schedule_card, schedule_layout = make_surface_card(
            tr("Schedule"),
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
        self.schedule_mode = QComboBox()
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
        self.schedule_settings_card = schedule_card
        manage_schedule = QPushButton(tr("Manage schedule"))
        manage_schedule.setObjectName("secondaryButton")
        set_button_icon(manage_schedule, "calendar")
        manage_schedule.clicked.connect(lambda: self.show_page(self.SCHEDULE_PAGE))
        root.addWidget(manage_schedule, 0, Qt.AlignmentFlag.AlignLeft)

        root.addWidget(technical_card)
        root.addWidget(language_card)
        root.addWidget(monitoring_card)
        root.addStretch()
        return page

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
            tr("If Codex reports a 5-hour window, a new one begins when you use Codex. "
            "If the previous window ends while you’re away, the next reset clock normally waits until "
            "you come back and use Codex again. With this PC awake, UsageLoop can start that next window with one minimal "
            "request, so its reset clock can already be counting down before you return. UsageLoop does "
            "not increase your quota or bypass limits.")
        )
        self.about_description.setProperty("muted", True)
        self.about_description.setWordWrap(True)
        self.about_description.setMinimumWidth(320)
        self.about_description.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        story.addWidget(self.about_description)

        self.about_steps: list[QFrame] = []
        for number, title, detail in (
            ("1", tr("Codex reports a 5-hour window"), tr("The clock begins when Codex is used.")),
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
            if not url:
                continue
            button = RowButton(label, trailing="external")
            button.clicked.connect(
                lambda checked=False, target=url: QDesktopServices.openUrl(QUrl(target))
            )
            self.about_link_buttons[label] = button
            actions.addWidget(button)

        if PRODUCT.github_url:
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
                lambda checked=False, target=PRODUCT.github_url: QDesktopServices.openUrl(QUrl(target))
            )
            actions.addWidget(self.star_button)
        else:
            local_status = QLabel(tr("This local build has no release channel."))
            local_status.setWordWrap(True)
            local_status.setProperty("muted", True)
            actions.addWidget(local_status)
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
            "or sponsored by OpenAI. Codex behavior can evolve, so compatibility is checked by capability "
            "instead of trusting a version string.")
        )
        support_status.setProperty("muted", True)
        support_status.setWordWrap(True)
        support_layout.addWidget(support_status)
        privacy, privacy_layout = make_surface_card(
            tr("Privacy and safety"),
            tr("Codex keeps its own sign-in. UsageLoop never reads tokens, credentials, conversations, "
            "or account identifiers."),
            icon="shield",
        )
        boundaries = QLabel(
            tr("\u2022 Codex automation is off until you switch it on\n"
            "\u2022 Update checks run only when you press the button, and never touch your plan\n"
            "\u2022 Countdowns are calculated locally and cause no Codex traffic\n"
            "\u2022 A request whose outcome is unclear is never retried automatically\n"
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
        active = self.NAV_PAGES.index(index)
        for button_index, button in enumerate(self.nav_buttons):
            button.setProperty("active", button_index == active)
            button.style().unpolish(button)
            button.style().polish(button)
        self._paint_nav_icons(active)
        if index == self.SETTINGS_PAGE:
            self._update_diagnostics(now=time.time())
        elif index == self.HISTORY_PAGE:
            self._refresh_history_page()
        elif index == self.ABOUT_PAGE:
            # A return visit must reveal the update action even after reading
            # the longer project and safety information further down About.
            self.pages.widget(self.ABOUT_PAGE).verticalScrollBar().setValue(0)

    def _check_updates_for_model_support(self) -> None:
        self.show_page(2)
        self.update_panel.start_model_support_check()

    def refresh_clock(self, *, now: float | None = None) -> None:
        current = time.time() if now is None else now
        enabled = self.controller.settings.automation_enabled
        agy_enabled = self.controller.settings.agy_automation_enabled
        any_enabled = self.controller.settings.any_automation_enabled()
        paused = self.controller.settings.pause_active(current)
        self._sync_automation_toggles(enabled, agy_enabled)
        pause_button = self.schedule_card.pause_button
        pause_button.setVisible(
            paused or (any_enabled
                       and self.controller.settings.schedule_mode in {DAILY, WEEKLY})
        )
        pause_button.setText(tr("Resume automation" if paused else "Pause until tomorrow"))
        if pause_button.property("iconState") != paused:
            pause_button.setProperty("iconState", paused)
            set_button_icon(pause_button, "play" if paused else "pause")
        pause_button.setEnabled(any_enabled and not self.active_operations)
        target = self.controller.settings.tomorrow_first_start(current)
        pause_button.setToolTip(
            tr("Wait for the current operation to finish." if self.active_operations else
            ("Return to your saved schedule." if paused else
             (tr("Pause until tomorrow's first start: {0}").format(pause_until_text(target))) if target is not None else ""))
        )
        overview_busy = self._detecting or bool(self.active_operations)
        interval = self.controller.settings.monitoring.interval_minutes
        operatives = {}
        for provider_id, state in self.controller.states.items():
            operational = operational_presentation(
                self.controller.settings, state, now=current,
                checking=self.active_operations.get(provider_id) == "probe",
                persistence_error=self.controller.persistence_error,
            )
            operatives[provider_id] = operational
            card = self.provider_cards.get(provider_id)
            if card is not None:
                card.update_state(
                    state, now=current,
                    automation_enabled=self.controller.provider_enabled(provider_id),
                    operational=operational,
                )
                card.action_button.setVisible(self._can_start_loop(provider_id, now=current))
                card.action_button.setEnabled(not self._detecting)
                card.sync_button.setEnabled(
                    not self._detecting and provider_id not in self.active_operations
                )
        self.combined_window.present(self.controller.states, now=current)
        for provider_id, card in self.overview_cards.items():
            state = self.controller.states.get(provider_id)
            if state is None:
                state = ProviderViewState.waiting(
                    provider_id, "Antigravity" if provider_id == "agy" else "Codex", installed=False,
                )
            operational = operatives.get(provider_id) or operational_presentation(
                self.controller.settings, state, now=current,
            )
            if provider_id == "codex":
                snapshot = self.monitor_snapshot if self.monitor_identity == state.runtime_identity else None
                failed = self.monitor_read_failed
            else:
                if self.agy_reading and self.agy_reading[0] != state.runtime_identity:
                    self.agy_reading = None
                if self.agy_failed_identity != state.runtime_identity:
                    self.agy_failed_identity = None
                snapshot = self.agy_reading[1] if self.agy_reading else None
                failed = self.agy_failed_identity is not None
            card.present(state, operational, snapshot, now=current, interval=interval,
                         busy=overview_busy, failed=failed)
        self.schedule_card.sync_button.setEnabled(
            not overview_busy and any(state.installed for state in self.controller.states.values())
        )
        sync_feedback = [
            f"{self.controller.states[key].display_name} · {card.sync_status.text()}"
            for key, card in self.provider_cards.items() if card.sync_status.text()
        ]
        self.schedule_card.sync_status.setVisible(bool(sync_feedback))
        self.schedule_card.sync_status.setText("\n".join(sync_feedback))
        codex = self.controller.states.get("codex")
        focus_id = self._schedule_focus_provider_id()
        focus_state = self.controller.states.get(focus_id) if focus_id is not None else codex
        focus_operational = (
            operational_presentation(
                self.controller.settings, focus_state, now=current,
                checking=self.active_operations.get(focus_id) == "probe",
                persistence_error=self.controller.persistence_error,
            )
            if focus_state is not None else None
        )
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
                "Codex is not detected. Install and open Codex, then reopen UsageLoop."
                if not codex.installed else
                codex.detail if needs_check else
                "Compatibility confirmed. Your saved schedule and safety checks still apply.")
            )
            schedule_state = focus_state if focus_state is not None else codex
            schedule_operational = focus_operational if focus_operational is not None else operational
            self.schedule_card.update_schedule(
                self.controller.settings, schedule_state, now=current,
                next_action=schedule_operational.next_action,
            )
            if enabled and agy_enabled and {"codex", "agy"} <= operatives.keys():
                actions = [operatives[key].next_action for key in ("codex", "agy")]
                if actions[0] != actions[1]:
                    self.schedule_card.next_label.setText(
                        f"Codex · {actions[0]}\nAntigravity · {actions[1]}"
                    )
            self._set_overall_icon(
                "✓" if schedule_operational.tone == "success" else
                "!" if schedule_operational.tone == "warning" else "○",
                schedule_operational.tone,
            )
            self.overall_title.setText(schedule_operational.banner_title)
            self.overall_detail.setText(schedule_operational.banner_detail)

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
        self.overview_recovery.setVisible(
            not self.connection_dashboard_button.isHidden() or not self.recheck_dashboard_button.isHidden()
        )
        self.connection_dashboard_button.setEnabled(not busy)
        self.refresh_usage_button.setEnabled(
            not busy and any(card.detect_button.isEnabled() for card in self.overview_cards.values())
        )
        self.refresh_usage_button.setText(tr(
            "Refreshing usage…" if "snapshot" in self.active_operations.values() else "Refresh all usage"
        ))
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
        tooltip_state = focus_state if focus_state is not None else codex
        tooltip_presentation = (
            focus_operational if focus_operational is not None else
            operational_presentation(
                self.controller.settings, tooltip_state, now=current,
                checking=(self.active_operations.get(tooltip_state.provider_id) == "probe"
                          if tooltip_state is not None else False),
                persistence_error=self.controller.persistence_error,
            )
        )
        tooltip = tooltip_presentation.tray_text
        self._present_dashboard_usage(tooltip_presentation.kind, now=current)
        allowance = self.monitor_tray_text(now=current)
        reset_line = self.monitor_tray_resets(now=current)
        tooltip = "\n".join(line for line in (allowance, reset_line, tooltip) if line)
        if tooltip != self.current_tray_tooltip:
            self.current_tray_tooltip = tooltip
            self.tray_tooltip_changed.emit(tooltip)
        self.presentation_changed.emit()

    def _present_dashboard_usage(self, schedule_status: str | None, *, now: float) -> None:
        snapshot = self.monitor_snapshot
        interval = self.controller.settings.monitoring.interval_minutes
        readings = []
        for name, reading in (("Codex", snapshot),
                              ("Antigravity", self.agy_reading[1] if self.agy_reading else None)):
            if reading is not None:
                checked = tr("Last checked: {0}").format(activity_time(reading.quota.observed_at))
                if not reading.is_fresh(now, interval):
                    checked += " · " + tr("Older reading")
                readings.append(f"{name} · {checked}")
        checked = "  |  ".join(readings)
        self.dashboard_usage_summary.setText(checked)
        self.dashboard_usage_summary.setVisible(bool(checked))
        if self.monitor_read_failed and self.overall_icon.property("tone") != "warning":
            self.overall_title.setText(tr("Couldn’t refresh usage."))
            self.overall_detail.setText(tr("Try again or check your Codex connection."))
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
            self.mini_usage_window.refresh_requested.connect(lambda: self._start_monitor_read("snapshot"))
        self.mini_usage_window.show()
        self.refresh_clock()
        self.mini_usage_window.raise_()

    def show_usage_snapshot(self, *, tab: int = 0, refresh: bool = True) -> None:
        if self.usage_snapshot is None:
            self.usage_snapshot = UsageSnapshotDialog(self)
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

    def show_agy_activity(self) -> None:
        if self.agy_activity_dialog is None:
            self.agy_activity_dialog = UsageSnapshotDialog(self, agy_activity_only=True)
            self.agy_activity_dialog.activity_requested.connect(
                lambda: self._start_monitor_read("activity", provider_id="agy", parallel=True)
            )
        was_visible = self.agy_activity_dialog.isVisible()
        self.agy_activity_dialog.show()
        self.agy_activity_dialog.raise_()
        self.agy_activity_dialog.activateWindow()
        if not was_visible:
            if self.active_operations.get("agy") == "activity":
                self.agy_activity_dialog.set_reading(True)
            else:
                self._start_monitor_read("activity", provider_id="agy", parallel=True)

    def _refresh_all_usage(self) -> None:
        if self._detecting or self.active_operations:
            return
        for provider_id in self.overview_cards:
            self._start_monitor_read("snapshot", provider_id=provider_id, parallel=True)

    def _sync_overview_schedules(self) -> None:
        if self._detecting or self.active_operations:
            return
        for provider_id, state in self.controller.states.items():
            if state.installed:
                self.start_usage_sync(provider_id)

    def _start_monitor_read(self, action: str, *, background: bool = False,
                            provider_id: str = "codex", parallel: bool = False) -> None:
        agy_activity = provider_id == "agy" and action == "activity"
        dialog = self.usage_snapshot if provider_id == "codex" else None
        if agy_activity:
            dialog = self.agy_activity_dialog
        visible = dialog is not None and dialog.isVisible()
        if ((self._detecting and not agy_activity)
                or provider_id in self.active_operations or (self.active_operations and not parallel)):
            if not background and visible and provider_id not in self.active_operations:
                dialog.set_status(tr("Wait for the current operation to finish."))
            return
        state = self.controller.states.get(provider_id)
        provider = self.providers.get(provider_id)
        identity = state.runtime_identity if state is not None and state.installed else None
        if provider is None or (identity is None and not agy_activity):
            if visible:
                if agy_activity:
                    dialog.set_status(tr("Couldn’t load Antigravity activity."))
                else:
                    dialog.set_status(tr("Codex not available"), troubleshoot=True)
            return

        if provider_id == "codex" and self.monitor_identity is not None and self.monitor_identity != identity:
            self._clear_monitor_readings()
        self.active_operations[provider_id] = action
        if action == "activity":
            if provider_id == "codex":
                self.monitor_identity = identity
            operation = provider.read_token_activity
            if visible:
                dialog.start_activity_read()
        else:
            if provider_id == "codex":
                interval = self.controller.settings.monitoring.interval_minutes
                self.monitor_next_read = time.monotonic() + interval * 60
            operation = provider.read_usage_snapshot
        if visible:
            dialog.set_reading(True)
        worker = OperationWorker(provider_id, lambda: (identity, operation(identity)))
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
        if provider_id == "agy":
            if action == "activity":
                if self.agy_activity_dialog is not None:
                    self.agy_activity_dialog.finish_activity_read(data)
            elif state is not None and state.installed and state.runtime_identity == identity:
                self.agy_reading = (identity, data)
                self.agy_failed_identity = None
            return
        dialog = self.usage_snapshot
        if state is None or not state.installed or state.runtime_identity != identity:
            show_status = dialog is not None and (
                action == "snapshot" or dialog.finish_activity_read(None)
            )
            self._clear_monitor_readings()
            if show_status:
                dialog.set_status(tr("Codex changed. Refresh usage to check again."))
            return
        self.monitor_identity = identity
        if action == "activity":
            if dialog is not None:
                dialog.finish_activity_read(data)
            return
        self.monitor_snapshot = data
        self.monitor_read_failed = False
        if dialog is not None:
            dialog.set_snapshot(data)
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
                    tr("Codex allowance is low"),
                    tr("{0}: {1:g}% remaining").format(window_label(notice.window), notice.remaining),
                )

    def _monitoring_changed(self, settings: MonitoringSettings) -> None:
        interval_changed = settings.interval_minutes != self.controller.settings.monitoring.interval_minutes
        if not self.controller.set_monitoring(settings):
            self.monitoring_options.set_preferences(self.controller.settings.monitoring)
            self._show_persistence_warning()
        elif interval_changed:
            self.monitor_next_read = 0.0
        self.refresh_clock()

    def _send_test_alert(self) -> None:
        if self.monitor_notifications_available:
            self.notification_requested.emit(
                product_tr("UsageLoop test alert"),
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
        provider_id = self._schedule_focus_provider_id() or "codex"
        history = getattr(self.providers.get(provider_id), "history", None)
        if not hasattr(self, "recent_starts_dialog"):
            self.recent_starts_dialog = RecentStartsDialog(history, self)
        self.recent_starts_dialog.scroll.history = history
        self.recent_starts_dialog.scroll.provider_name = "Antigravity" if provider_id == "agy" else "Codex"
        self.recent_starts_dialog.refresh()
        self.recent_starts_dialog.show()
        self.recent_starts_dialog.raise_()
        self.recent_starts_dialog.activateWindow()

    def _refresh_last_automatic_start(self, *, now: float) -> None:
        focus_id = self._schedule_focus_provider_id() or "codex"
        history = getattr(self.providers.get(focus_id), "history", None)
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
        signature = (history.path, stat.st_mtime_ns, stat.st_size, datetime.fromtimestamp(now).date())
        if signature != self._last_history_signature:
            self.last_action_label.setText(tr(automatic_start_history_copy(history, now=now)))
            self._last_history_signature = signature

    def toggle_temporary_pause(self, *, now: float | None = None) -> None:
        current = time.time() if now is None else now
        # A running worker may already be sending. Never promise a pause mid-flight.
        if self.active_operations or not self.controller.settings.any_automation_enabled():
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
                self._notify_compatibility(provider_id,
                    tr("Scheduled start blocked"),
                    tr("Codex needs a compatibility check. No start was sent."), kind="blocked")
        for provider_id, decision in self.controller.decisions(now=now).items():
            if provider_id in self.active_operations:
                continue
            if decision.action == "PROBE":
                self._start_operation(provider_id, "probe", automatic=True)
            elif decision.action == "ROLLOVER":
                self._start_operation(provider_id, "rollover")
            elif decision.action == "BOOTSTRAP" and provider_id == "agy":
                self._start_operation(provider_id, "bootstrap", automatic=True)
            elif decision.action == "NONE" and self.controller.claim_recovery_opportunity(provider_id, now=now):
                self._start_operation(provider_id, "probe", automatic=True, opportunity=True)

    def _schedule_focus_provider_id(self) -> str | None:
        settings = self.controller.settings
        if settings.agy_automation_enabled and not settings.automation_enabled:
            return "agy" if "agy" in self.controller.states else None
        if "codex" in self.controller.states:
            return "codex"
        return next(iter(self.controller.states), None)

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
            self.controller.provider_enabled(provider_id)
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
                    not self.controller.provider_enabled(provider_id) or settings.pause_active(time.time())
                    or self.controller.states.get(provider_id) != pending
                ):
                    return None
                return _check_compatibility(provider, state.runtime_identity)

            worker = OperationWorker(provider_id, check_if_current)
        else:
            worker = OperationWorker(provider_id, lambda: provider.run_action(action, current_state=state))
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
            detected = result.detected
            if detected.runtime_identity != pending.runtime_identity:
                if self.controller.states[provider_id] == pending:
                    self.controller.apply_local_states({provider_id: detected})
                self.refresh_clock()
                return
            result = result.result
            current = self.controller.states[provider_id]
            if (current != pending or result.runtime_identity != pending.runtime_identity or
                    (automatic and (not self.controller.provider_enabled(provider_id)
                                    or self.controller.settings.pause_active(time.time())))):
                if current == pending:
                    self.controller.update_provider_state(prior)
                self.refresh_clock()
                return
            notified = prior.compatibility_notified
            saved = self.controller.apply_compatibility(
                provider_id, result, explicit=not automatic, opportunity=opportunity,
            )
            if saved and result.compatible:
                # A compatibility probe also carries fresh quota evidence. Apply
                # it so a sliding placeholder cannot remain cached as active.
                self.controller.apply_local_states({provider_id: detected})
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
            if action == "sync":
                self.provider_cards[provider_id].set_sync_state(
                    "updated"
                    if saved and result.outcome == "SYNC_UPDATED"
                    else "inconclusive"
                )
        elif action == "probe":
            self._restore_pending_probe(provider_id)
        self.refresh_clock()

    def _restore_pending_probe(self, provider_id: str) -> None:
        context = self._probe_context.pop(provider_id, None)
        if context is not None:
            prior, pending, _automatic, _opportunity = context
            if self.controller.states[provider_id] == pending:
                self.controller.update_provider_state(prior)

    def _operation_failed(self, provider_id: str, category: str) -> None:
        action = self.active_operations.pop(provider_id, None)
        if provider_id == "agy" and action == "snapshot":
            self.agy_reading = None
            self.agy_failed_identity = self.controller.states[provider_id].runtime_identity
            self.refresh_clock()
            return
        if provider_id == "agy" and action == "activity":
            dialog = self.agy_activity_dialog
            if dialog is not None and dialog.finish_activity_read(None):
                dialog.set_status(tr("Couldn’t load Antigravity activity."))
            self.refresh_clock()
            return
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

    def _agy_automation_toggled(self, enabled: bool) -> None:
        if enabled and not self.confirm_enable():
            self._sync_automation_toggles(self.controller.settings.automation_enabled, False)
            return
        if not self.controller.set_agy_automation_enabled(enabled):
            self._sync_automation_toggles(
                self.controller.settings.automation_enabled,
                self.controller.settings.agy_automation_enabled,
            )
            self._show_persistence_warning()
            self.refresh_clock()
            return
        self.refresh_clock()
        if enabled:
            self.evaluate_automation()

    def _sync_automation_toggles(self, enabled: bool, agy_enabled: bool | None = None) -> None:
        if agy_enabled is None:
            agy_enabled = self.controller.settings.agy_automation_enabled
        for toggle in (self.automation_toggle, self.dashboard_automation_toggle,
                       self.overview_cards["codex"].automation_toggle):
            toggle.blockSignals(True)
            toggle.setChecked(enabled)
            toggle.blockSignals(False)
        for toggle in (self.agy_automation_toggle, self.dashboard_agy_automation_toggle,
                       self.overview_cards["agy"].automation_toggle):
            toggle.blockSignals(True)
            toggle.setChecked(agy_enabled)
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
            self.refresh_clock()

    def _schedule_mode_changed(self) -> None:
        mode = self.schedule_mode.currentData()
        if not self.controller.set_schedule_mode(str(mode)):
            self.schedule_mode.blockSignals(True)
            index = self.schedule_mode.findData(
                self.controller.settings.schedule_mode
            )
            if index >= 0:
                self.schedule_mode.setCurrentIndex(index)
            self.schedule_mode.blockSignals(False)
            self._show_persistence_warning()
        self._sync_weekly_editor()
        self.refresh_clock()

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
            tr('{0} will use your signed-in Codex client only after its safety checks pass. It checks weekly allowance, sends one minimal request, then verifies the reset.\n\nStarting a window uses a small amount of your plan. An action whose outcome is unclear is never retried.').format(PRODUCT.display_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_bootstrap(self) -> bool:
        answer = QMessageBox.question(
            self,
            tr("Start my first window now?"),
            tr("UsageLoop first checks quota without spending it. Only if no window is running and "
            "the safety checks pass will it send one small request and verify the reset clock. "
            "Your chosen routine then takes over. An unclear start is not retried."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        return answer == QMessageBox.StandardButton.Yes

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.hide_on_close and not self.force_close:
            self.hide()
            event.ignore()
            return
        if self.mini_usage_window is not None:
            self.mini_usage_window.close()
        event.accept()


class DesktopShell:
    def __init__(self, window: MainWindow):
        self.window = window
        self.tray = QSystemTrayIcon(make_app_icon(), window)
        self.tray.setToolTip(tr(window.current_tray_tooltip))
        self.window.tray_tooltip_changed.connect(self.tray.setToolTip)
        self.window.notification_requested.connect(self.tray.showMessage)
        menu = QMenu()
        self.status_action = menu.addAction(window.current_tray_tooltip)
        self.status_action.setEnabled(False)
        self.usage_status_action = menu.addAction("")
        self.usage_status_action.setEnabled(False)
        self.reset_status_action = menu.addAction("")
        self.reset_status_action.setEnabled(False)
        self.pause_action = menu.addAction(tr("Pause until tomorrow's first start"))
        self.pause_action.triggered.connect(window.toggle_temporary_pause)
        menu.addSeparator()
        open_action = menu.addAction(tr('Open {0}').format(PRODUCT.display_name))
        open_action.triggered.connect(self.restore_window)
        self.usage_snapshot_action = menu.addAction(tr("Usage snapshot"))
        self.usage_snapshot_action.triggered.connect(window.show_usage_snapshot)
        self.mini_usage_action = menu.addAction(tr("Mini usage view"))
        self.mini_usage_action.triggered.connect(window.show_mini_usage)
        self.history_action = menu.addAction(tr("Recent starts"))
        self.history_action.triggered.connect(window.show_recent_starts)
        menu.addSeparator()
        quit_action = menu.addAction(tr('Quit {0}').format(PRODUCT.display_name))
        quit_action.triggered.connect(self.quit)
        self.tray.setContextMenu(menu)
        menu.aboutToShow.connect(self.refresh_menu)
        self.window.presentation_changed.connect(self.refresh_menu)
        self.refresh_menu()
        self.tray.activated.connect(self._tray_activated)
        # A GNOME session without a status-notifier extension has no tray at
        # all. Showing an icon nothing can render would leave Pause, Recent
        # starts, and Quit unreachable, so the window becomes the only surface
        # and closing it exits instead of hiding into nothing.
        self.tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.window.monitor_notifications_available = self.tray_available and QSystemTrayIcon.supportsMessages()
        self.window.hide_on_close = self.tray_available
        application = QApplication.instance()
        if application is not None:
            application.aboutToQuit.connect(self.tray.hide)
        if self.tray_available:
            self.tray.show()

    def refresh_menu(self, *, now: float | None = None) -> None:
        current = time.time() if now is None else now
        settings = self.window.controller.settings
        paused = settings.pause_active(current)
        self.status_action.setText(tr(tray_tooltip_text(
            settings, self.window.controller.states.get("codex"), now=current,
            persistence_error=self.window.controller.persistence_error,
        )))
        allowance = self.window.monitor_tray_text(now=current)
        self.usage_status_action.setText(allowance)
        self.usage_status_action.setVisible(bool(allowance))
        resets = self.window.monitor_tray_resets(now=current)
        self.reset_status_action.setText(resets)
        self.reset_status_action.setVisible(bool(resets))
        target = settings.tomorrow_first_start(current)
        self.pause_action.setVisible(paused or target is not None)
        self.pause_action.setText(
            tr("Resume automation" if paused else
            (tr('Pause until {0}').format(pause_until_text(target))) if target is not None else
            "Pause until tomorrow's first start")
        )
        self.pause_action.setEnabled(settings.any_automation_enabled() and not self.window.active_operations)

    def hide_window(self) -> None:
        self.window.hide()

    def restore_window(self) -> None:
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def quit(self) -> None:
        self.window.force_close = True
        self.tray.hide()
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
