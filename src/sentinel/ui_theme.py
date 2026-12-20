"""Central design tokens and Qt styling for the desktop shell."""

from __future__ import annotations

from dataclasses import dataclass

from .i18n import current_language


@dataclass(frozen=True)
class ThemeTokens:
    background: str = "#0A121D"
    background_deep: str = "#070E17"
    background_glow: str = "#0D1F29"
    surface: str = "#0F1B29"
    surface_end: str = "#0C1723"
    surface_sunken: str = "#0A1520"
    surface_raised: str = "#132233"
    surface_hover: str = "#182A3D"
    border: str = "#1E2E41"
    border_strong: str = "#2A3D53"
    text: str = "#EDF3FA"
    text_soft: str = "#C2CEDC"
    text_muted: str = "#8B99AA"
    text_faint: str = "#6B7A8C"
    accent: str = "#22D3A1"
    accent_bright: str = "#34E5B3"
    accent_deep: str = "#10B981"
    accent_hover: str = "#3BE2B4"
    accent_ink: str = "#03140D"
    accent_tint: str = "#10292E"
    accent_line: str = "#1F5A54"
    hero_border: str = "#25675F"
    track: str = "#1A2A3B"
    info: str = "#74C4FF"
    warning: str = "#F1D38A"
    warning_deep: str = "#E0A93B"
    error: str = "#FFB4AE"
    radius_small: int = 8
    radius: int = 14
    radius_large: int = 16
    space_1: int = 4
    space_2: int = 8
    space_3: int = 12
    space_4: int = 16
    space_5: int = 24
    space_6: int = 32
    font_family: str = "Segoe UI Variable, Segoe UI"


TOKENS = ThemeTokens()


@dataclass(frozen=True)
class ProviderPalette:
    """One provider's colours. Every card, bar, strip and icon reads them from here."""

    accent: str
    bright: str
    deep: str
    border: str
    start: str
    end: str


PROVIDERS = {
    "codex": ProviderPalette("#2EE6AC", "#48F0BE", "#1FD09A", "#23A581", "#0F3F36", "#0A1A22"),
    "agy": ProviderPalette("#2AD4F0", "#57E4F8", "#16BFE0", "#2493B8", "#0C3653", "#0A1728"),
    "claude": ProviderPalette("#FF9D73", "#FFB491", "#F58A5C", "#B56A49", "#43291F", "#15171E"),
    "partner": ProviderPalette("#9AA8FF", "#B3BDFF", "#7F8FF5", "#5562BC", "#1F2757", "#101730"),
}


def _provider_styles() -> str:
    rules = []
    for name, p in PROVIDERS.items():
        rules.append(f"""
    QFrame#usageCard[provider="{name}"] {{
        background: qlineargradient(x1:0, y1:0, x2:0.75, y2:1, stop:0 {p.start}, stop:1 {p.end});
        border: 1px solid {p.border}; border-radius: 14px;
    }}
    QFrame#usageStrip[provider="{name}"] {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {p.start}, stop:1 {p.end});
        border: 1px solid {p.border}; border-radius: 12px;
    }}
    QFrame#usageStrip[provider="{name}"]:hover, QFrame#usageStrip[provider="{name}"]:focus {{
        border-color: {p.accent};
    }}
    QPushButton#providerLink[provider="{name}"] {{
        color: {p.accent}; background: transparent; border: 1px solid transparent; border-radius: 7px;
        font-size: 15px; font-weight: 700; padding: 4px 0;
    }}
    QPushButton#providerLink[provider="{name}"]:hover {{ color: {p.bright}; }}
    QPushButton#providerLink[provider="{name}"]:focus {{ border-color: {p.accent}; }}
    QPushButton#providerAction[provider="{name}"] {{
        color: #06131B; background: {p.accent}; border: 1px solid {p.bright}; border-radius: 9px;
        font-size: 14px; font-weight: 700; padding: 9px 18px;
    }}
    QPushButton#providerAction[provider="{name}"]:hover {{ background: {p.bright}; }}
    QPushButton#providerAction[provider="{name}"]:focus {{ border: 2px solid {TOKENS.text}; padding: 8px 17px; }}
    QPushButton#providerAction[provider="{name}"]:disabled {{
        color: {TOKENS.text_muted}; background: {TOKENS.surface_raised}; border-color: {TOKENS.border_strong};
    }}""")
    return "".join(rules) + f"""
    QLabel#usageCardTitle {{ font-size: 24px; font-weight: 700; }}
    QLabel#usageCardTitle[compact="true"] {{ font-size: 20px; }}
    QLabel#usageCardSubtitle {{ font-size: 15px; color: #B4C2D2; }}
    QLabel#usageLabel {{ font-size: 15px; color: #CBD6E2; }}
    QLabel#usageCountdown {{ font-size: 23px; font-weight: 700; }}
    QLabel#usageCountdown[compact="true"] {{ font-size: 19px; }}
    QLabel#usageDate {{ font-size: 14px; color: #A9B8C9; }}
    QLabel#usageSecondaryTitle {{ font-size: 17px; font-weight: 700; }}
    QLabel#usageSecondaryReset {{ font-size: 15px; color: #CBD6E2; }}
    QLabel#usageEmptyTitle {{ font-size: 19px; font-weight: 700; }}
    QLabel#usageEmptyDetail {{ font-size: 14px; color: #B4C2D2; }}
    QFrame#usageRule {{ background: rgba(170, 195, 220, 46); border: 0; }}
    QLabel#stripTitle {{ font-size: 17px; font-weight: 700; }}
    QLabel#stripDetail {{ font-size: 15px; color: #B4C2D2; }}
    QLabel#stripValue {{ font-size: 17px; font-weight: 700; }}
    QFrame#schedulePanel {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #0F2031, stop:1 #0B1825);
        border: 1px solid {TOKENS.border_strong}; border-radius: 14px;
    }}
    QLabel#schedulePanelTitle {{ font-size: 20px; font-weight: 700; }}
    QFrame#scheduleRow {{
        background: rgba(10, 21, 32, 150); border: 1px solid {TOKENS.border}; border-radius: 10px;
    }}
    QLabel#scheduleRowName {{ font-size: 16px; font-weight: 700; }}
    QLabel#scheduleRowText {{ font-size: 15px; color: {TOKENS.text}; }}
    QLabel#scheduleRowDetail {{ font-size: 14px; color: #B4C2D2; }}
    QPushButton#rowAction {{
        background: rgba(19, 34, 51, 170); border: 1px solid #34495F; border-radius: 9px;
        color: {TOKENS.text}; font-size: 14px; font-weight: 600; padding: 6px 14px;
    }}
    QPushButton#rowAction:hover {{ background: {TOKENS.surface_hover}; border-color: #4C6580; }}
    QPushButton#rowAction:focus {{ border-color: {TOKENS.accent}; }}
    QPushButton#rowAction:disabled {{ color: {TOKENS.text_faint}; border-color: {TOKENS.border}; }}
    QPushButton#rowAction::menu-indicator {{ image: none; width: 0; }}
    QPushButton#filterButton {{
        background: transparent; border: 1px solid {TOKENS.border_strong}; border-radius: 8px;
        color: {TOKENS.text_soft}; font-size: 13px; font-weight: 600; padding: 5px 12px;
    }}
    QPushButton#filterButton:hover {{ background: {TOKENS.surface_hover}; color: {TOKENS.text}; }}
    QPushButton#filterButton:checked {{ background: {TOKENS.surface_hover}; color: {TOKENS.text}; border-color: #5B7590; }}
    QPushButton#filterButton:focus {{ border-color: {TOKENS.accent}; }}
    QPushButton#rowAction[square="true"] {{ padding: 6px 7px; }}
    QMenu::item {{ padding: 8px 18px 8px 14px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {TOKENS.surface_hover}; }}
    QMenu::item:disabled {{ color: {TOKENS.text_muted}; }}
    QMenu::separator {{ height: 1px; background: {TOKENS.border}; margin: 5px 8px; }}
    """


def desktop_stylesheet(tokens: ThemeTokens = TOKENS) -> str:
    """Return the one app-wide style sheet built from semantic tokens."""

    font_family = (
        '"Microsoft YaHei UI", "Noto Sans CJK SC", "Noto Sans SC", "Segoe UI"'
        if current_language() == "zh_CN" else
        '"Yu Gothic UI", "Noto Sans CJK JP", "Noto Sans JP", "Meiryo", "Segoe UI"'
        if current_language() == "ja" else '"Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"'
    )
    card = f"""
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {tokens.surface}, stop:1 {tokens.surface_end});
        border: 1px solid {tokens.border};
        border-radius: {tokens.radius}px;
    """
    return f"""
    QWidget {{
        color: {tokens.text};
        font-family: {font_family};
        font-size: 14px;
    }}
    QMainWindow, QDialog#appRoot {{ background: {tokens.background}; }}
    QWidget#appRoot {{
        background: qlineargradient(x1:0, y1:0, x2:0.35, y2:1,
            stop:0 {tokens.background_glow}, stop:0.38 {tokens.background},
            stop:1 {tokens.background_deep});
    }}
    QDialog#appRoot {{
        background: qlineargradient(x1:1, y1:0, x2:0.55, y2:0.6,
            stop:0 #0E2229, stop:0.5 {tokens.background}, stop:1 {tokens.background});
    }}
    QScrollArea, QScrollArea > QWidget > QWidget, QWidget#pageSurface,
    QStackedWidget, QTabWidget > QStackedWidget, QTabWidget > QStackedWidget > QWidget {{
        background: transparent;
    }}
    QScrollArea {{ border: 0; }}
    QScrollBar:vertical {{
        background: transparent; width: 10px; margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {tokens.border_strong}; border-radius: 5px; min-height: 32px;
    }}
    QScrollBar::handle:vertical:hover {{ background: #3A5068; }}
    QScrollBar::handle:vertical:disabled {{ background: transparent; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

    QFrame#appHeader {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0.4,
            stop:0 {tokens.background_deep}, stop:0.48 #09141E, stop:0.6 #0E2028,
            stop:0.7 #0A1720, stop:1 {tokens.background_deep});
        border-bottom: 1px solid {tokens.border};
    }}
    QLabel#appName {{ font-size: 19px; font-weight: 700; color: {tokens.text}; }}
    QLabel#appPurpose, QLabel#muted, QLabel[muted="true"] {{ color: {tokens.text_muted}; }}
    QLabel#appPurpose {{ font-size: 14px; }}
    QPushButton#navButton {{
        background: transparent; border: 1px solid transparent;
        border-radius: 10px; color: {tokens.text_soft};
        padding: 8px 13px; font-size: 14px; font-weight: 600;
    }}
    QPushButton#navButton[roomy="true"] {{ padding: 9px 18px; font-size: 16px; }}
    QPushButton#navButton:hover {{ background: {tokens.surface_raised}; color: {tokens.text}; }}
    QPushButton#navButton:focus {{ border: 1px solid #8FA6BD; }}
    QPushButton#navButton[active="true"] {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #12312F, stop:1 #0E2427);
        color: {tokens.accent}; border: 1px solid #2A8F78;
    }}
    QPushButton#navButton[active="true"]:focus {{ border: 1px solid {tokens.accent_hover}; }}
    QLabel#pageTitle {{ font-size: 29px; font-weight: 700; color: {tokens.text}; }}
    QLabel#pageIntro {{ font-size: 14px; color: {tokens.text_muted}; }}
    QLabel#dialogTitle {{ font-size: 27px; font-weight: 700; color: {tokens.text}; }}

    QFrame#surfaceCard, QFrame#providerCard, QFrame#scheduleCard,
    QFrame#weeklySafetyCard, QFrame#allowanceCard, QFrame#metricPanel,
    QFrame#chartPanel {{ {card} }}
    QFrame#overallStatusCard {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
            stop:0 #0F2128, stop:0.5 {tokens.surface}, stop:1 {tokens.surface_end});
        border: 1px solid {tokens.border_strong}; border-radius: {tokens.radius}px;
    }}
    QFrame#windowHero {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 #10343A, stop:0.42 #0F2632, stop:1 {tokens.surface_end});
        border: 1px solid {tokens.hero_border}; border-radius: {tokens.radius}px;
    }}
    QFrame#verticalRule {{ background: #2A4152; border: 0; }}
    QFrame#cardRule {{ background: {tokens.border}; border: 0; max-height: 1px; }}
    QFrame#footerRule {{ background: {tokens.border}; border: 0; }}

    QLabel#overallTitle {{ font-size: 18px; font-weight: 700; color: {tokens.text}; }}
    QLabel#overallSummary {{ font-size: 14px; color: {tokens.text_muted}; }}
    QLabel#eyebrow {{
        color: {tokens.accent}; font-size: 12px; font-weight: 700;
    }}
    QLabel#sectionTitle {{ font-size: 16px; font-weight: 650; color: {tokens.text}; }}
    QLabel#cardTitle {{ font-size: 17px; font-weight: 650; color: {tokens.text}; }}
    QLabel#providerName {{ font-size: 17px; font-weight: 650; color: {tokens.text}; }}
    QLabel#countdown {{ font-size: 28px; font-weight: 700; color: {tokens.text}; }}
    QLabel#windowRemaining {{ font-size: 54px; font-weight: 700; color: {tokens.text_faint}; }}
    QLabel#miniRemaining {{ font-size: 20px; font-weight: 650; color: {tokens.text_soft}; }}
    QLabel#windowCountdown {{ font-size: 27px; font-weight: 700; color: {tokens.text}; }}
    QLabel#windowCountdown[compact="true"] {{ font-size: 22px; }}
    QLabel#heroMeta {{ font-size: 14px; color: {tokens.text_muted}; }}
    QFrame#infoChip {{
        background: #0E1F2A; border: 1px solid #22394B; border-radius: 9px;
    }}
    QFrame#infoChip[tone="success"], QFrame#infoChip[tone="accent"] {{
        background: #0F2A2D; border: 1px solid #22524B;
    }}
    QFrame#infoChip[tone="warning"] {{
        background: #2A2416; border: 1px solid #5A4A26;
    }}
    QLabel#chipText {{ color: {tokens.text_soft}; font-size: 13px; }}
    QLabel#windowPace {{ color: {tokens.text_soft}; font-size: 13px; }}
    QLabel#windowResetSource {{ color: {tokens.text_soft}; font-size: 13px; }}
    QLabel#resetGuidance {{ color: {tokens.text_soft}; font-size: 13px; }}
    QLabel#snapshotAmount {{ font-size: 23px; font-weight: 700; color: {tokens.text}; }}
    QLabel#metricValue {{ font-size: 24px; font-weight: 700; color: {tokens.text}; }}
    QLabel#metricCaption {{ font-size: 13px; color: {tokens.text_muted}; }}
    QLabel#weeklyValue {{ font-size: 24px; font-weight: 700; color: {tokens.text}; }}
    QLabel#stepBadge {{
        background: {tokens.accent_tint}; color: {tokens.accent}; border: 1px solid {tokens.accent_line};
        border-radius: 15px; font-size: 14px; font-weight: 700;
    }}
    QLabel#bankedCount {{ font-size: 28px; font-weight: 700; color: {tokens.text}; }}
    QLabel#bankedCount[empty="true"] {{ font-size: 20px; font-weight: 650; color: {tokens.text_soft}; }}
    QFrame#usageMetric {{
        background: {tokens.surface_raised}; border: 1px solid {tokens.border};
        border-radius: 12px;
    }}
    QFrame#resetCard {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {tokens.surface}, stop:1 {tokens.surface_end});
        border: 1px solid {tokens.border}; border-radius: 12px;
    }}
    QFrame#resetCard[tone="warning"] {{ border: 1px solid #5A4A26; }}
    QFrame#resetCard[tone="info"] {{ border: 1px solid #22524B; }}
    QLabel#resetExpiry {{ font-size: 16px; font-weight: 650; color: {tokens.text}; }}
    QLabel#scheduleMode {{ font-size: 26px; font-weight: 700; color: {tokens.text}; }}
    QLabel#scheduleNext {{ font-size: 17px; font-weight: 650; color: {tokens.accent}; }}
    QLabel#checkValue {{ font-size: 15px; color: {tokens.text}; }}
    QLabel#lastAction {{ color: {tokens.text_muted}; font-size: 12px; }}
    QLabel#secondaryMetric {{ color: {tokens.text_soft}; font-size: 13px; }}
    QLabel#detail {{ color: {tokens.text_muted}; font-size: 14px; }}
    QLabel#statusPill {{
        border-radius: 10px; padding: 4px 10px; font-size: 12px; font-weight: 650;
    }}
    QLabel#statusPill[tone="success"] {{
        color: {tokens.accent}; background: #10292E; border: 1px solid #22524B;
    }}
    QLabel#statusPill[tone="warning"] {{
        color: {tokens.warning}; background: #2A2416; border: 1px solid #5A4A26;
    }}
    QLabel#statusPill[tone="error"] {{
        color: {tokens.error}; background: #2C1A1E; border: 1px solid #6A3438;
    }}
    QLabel#statusPill[tone="info"] {{
        color: {tokens.accent}; background: #10292E; border: 1px solid #22524B;
    }}
    QLabel#statusPill[tone="neutral"] {{
        color: {tokens.text_soft}; background: {tokens.surface_raised};
        border: 1px solid {tokens.border_strong};
    }}
    QCheckBox#automationToggle {{
        spacing: 13px; font-size: 17px; font-weight: 650; color: {tokens.text};
    }}
    QCheckBox {{ spacing: 10px; }}
    QCheckBox::indicator {{
        width: 18px; height: 18px; border-radius: 5px;
        background: {tokens.surface_sunken}; border: 1px solid {tokens.border_strong};
    }}
    QCheckBox::indicator:hover {{ border: 1px solid {tokens.text_muted}; }}
    QCheckBox::indicator:checked {{
        background: {tokens.accent}; border: 1px solid {tokens.accent};
    }}
    QCheckBox:focus {{ color: {tokens.accent}; }}
    QComboBox, QTimeEdit {{
        min-width: 132px; background: {tokens.surface_raised}; color: {tokens.text};
        border: 1px solid {tokens.border_strong}; border-radius: {tokens.radius_small}px;
        padding: 8px 12px;
    }}
    QComboBox:hover, QTimeEdit:hover {{ border-color: {tokens.accent}; }}
    QComboBox:focus, QTimeEdit:focus {{ border: 1px solid {tokens.accent}; }}
    QTimeEdit {{
        min-width: 152px; padding: 8px 38px 8px 12px; font-weight: 650;
        selection-background-color: {tokens.accent_deep};
        selection-color: #F4FFFB;
    }}
    QTimeEdit::up-button, QTimeEdit::down-button {{
        subcontrol-origin: border; width: 28px;
        background: {tokens.surface_sunken};
        border-left: 1px solid {tokens.border_strong};
    }}
    QTimeEdit::up-button {{
        subcontrol-position: top right;
        border-bottom: 1px solid {tokens.border};
        border-top-right-radius: {tokens.radius_small}px;
    }}
    QTimeEdit::down-button {{
        subcontrol-position: bottom right;
        border-bottom-right-radius: {tokens.radius_small}px;
    }}
    QTimeEdit::up-button:hover, QTimeEdit::down-button:hover {{
        background: {tokens.surface_hover};
    }}
    QTimeEdit:focus::up-button, QTimeEdit:focus::down-button {{
        background: {tokens.surface_hover};
        border-left-color: {tokens.accent_deep};
    }}
    QTimeEdit:focus::up-button {{ border-bottom-color: {tokens.accent_deep}; }}
    QTimeEdit::up-button:pressed, QTimeEdit::down-button:pressed {{
        background: {tokens.accent_deep};
    }}
    QComboBox::drop-down {{ border: 0; width: 30px; }}
    QComboBox QAbstractItemView {{
        background: {tokens.surface_raised}; color: {tokens.text};
        border: 1px solid {tokens.border_strong}; selection-background-color: {tokens.accent_deep};
    }}
    QPushButton {{
        background: {tokens.surface_raised}; color: {tokens.text_soft};
        border: 1px solid {tokens.border_strong}; border-radius: 10px;
        padding: 9px 15px; font-weight: 600;
    }}
    QPushButton:hover {{ background: {tokens.surface_hover}; color: {tokens.text}; }}
    QPushButton:focus {{ border: 1px solid {tokens.accent}; }}
    QPushButton:disabled {{ color: {tokens.text_faint}; background: {tokens.surface_sunken}; }}
    QPushButton#primaryButton {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {tokens.accent_bright}, stop:1 #17C292);
        color: {tokens.accent_ink}; border: 1px solid #4AEBC0;
        padding: 9px 18px; font-weight: 650;
    }}
    QPushButton#primaryButton:hover {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 #52EDC1, stop:1 {tokens.accent});
    }}
    QPushButton#primaryButton:pressed {{ background: {tokens.accent_deep}; }}
    QPushButton#primaryButton:focus {{ border: 1px solid #E8FFF6; }}
    QPushButton#primaryButton:disabled {{
        background: #15322E; color: #5F8C80; border: 1px solid #1F4A42;
    }}
    QPushButton#secondaryButton {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 #142436, stop:1 #101D2C);
        border: 1px solid {tokens.border_strong};
        border-radius: 10px; color: {tokens.text}; padding: 9px 14px; min-height: 1em;
    }}
    QPushButton#secondaryButton:hover {{
        border-color: {tokens.accent}; color: {tokens.accent_hover};
        background: {tokens.surface_hover};
    }}
    QPushButton#secondaryButton:pressed {{ background: #0F2A2D; }}
    QPushButton#secondaryButton:focus {{ border: 1px solid {tokens.accent}; }}
    QPushButton#secondaryButton:disabled {{ color: {tokens.text_faint}; border-color: {tokens.border}; }}
    QPushButton#ghostButton {{
        background: transparent; border: 1px solid transparent; border-radius: 8px;
        color: {tokens.accent}; padding: 5px 8px; font-weight: 600; font-size: 13px;
    }}
    QPushButton#ghostButton:hover {{ background: {tokens.accent_tint}; border-color: {tokens.accent_line}; }}
    QPushButton#ghostButton:focus {{ border: 1px solid {tokens.accent}; }}
    QPushButton#rowButton {{
        background: {tokens.surface_raised}; border: 1px solid {tokens.border_strong};
        border-radius: 12px; color: {tokens.text}; padding: 12px 40px 12px 14px;
        text-align: left; font-weight: 600; min-height: 1em;
    }}
    QPushButton#rowButton:hover {{ border-color: {tokens.accent}; background: {tokens.surface_hover}; }}
    QPushButton#rowButton:focus {{ border: 1px solid {tokens.accent}; }}
    QPushButton#checkLine {{
        background: transparent; color: {tokens.text_soft}; border: 1px solid transparent;
        border-radius: 8px; padding: 3px 6px 3px 2px; min-height: 1em; text-align: left; font-weight: 500;
    }}
    QPushButton#checkLine:hover {{ color: {tokens.accent}; }}
    QPushButton#checkLine:focus {{ border-color: {tokens.accent}; }}

    QTabWidget::pane {{ border: 0; }}
    QTabBar::tab {{
        background: {tokens.surface}; color: {tokens.text_soft}; border: 1px solid {tokens.border};
        border-radius: 8px; padding: 8px 14px; margin-right: 4px;
    }}
    QTabBar::tab:selected {{
        background: #153538; border-color: #278C80; color: {tokens.accent}; font-weight: 700;
    }}
    QTabBar::tab:hover:!selected {{ background: {tokens.surface_raised}; }}
    QTabBar::tab:focus {{ border: 1px solid {tokens.accent}; }}
    QTabBar#segmentedTabs {{ background: transparent; font-size: 15px; font-weight: 600; }}

    QFrame#settingRow {{
        background: {tokens.surface_sunken}; border: 1px solid {tokens.border};
        border-radius: 10px;
    }}
    QFrame#weeklySchedulePanel {{
        background: transparent; border: 0;
    }}
    QFrame#weeklyGroupCard, QFrame#weeklyPreviewCard, QFrame#aboutActions {{
        background: {tokens.surface_raised}; border: 1px solid {tokens.border_strong};
        border-radius: 10px;
    }}
    QLabel#weeklyGroupTitle {{
        color: {tokens.text}; font-size: 14px; font-weight: 650;
    }}
    QFrame#weeklyDayRow, QFrame#weeklyPreviewMetric, QFrame#aboutStep {{
        background: {tokens.surface_sunken}; border: 1px solid {tokens.border};
        border-radius: 10px;
    }}
    QLabel#weeklyDayLabel {{ color: {tokens.text_soft}; font-weight: 600; }}
    QFrame#weeklyPreviewCard {{ border-left: 3px solid {tokens.accent}; }}
    QLabel#weeklyPreviewLabel {{ color: {tokens.text_muted}; font-size: 12px; }}
    QLabel#weeklyPreviewValue {{ color: {tokens.accent}; font-size: 19px; font-weight: 700; }}
    QFrame#aboutHero {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 #10343A, stop:0.45 #0F2632, stop:1 {tokens.surface_end});
        border: 1px solid {tokens.hero_border}; border-radius: {tokens.radius_large}px;
    }}
    QLabel#aboutProductTitle {{ font-size: 24px; font-weight: 700; color: {tokens.text}; }}
    QLabel#aboutStepNumber {{
        color: {tokens.accent}; background: {tokens.accent_tint}; border: 1px solid {tokens.accent_line};
        border-radius: 14px; font-weight: 700;
    }}
    QLabel#aboutStepTitle {{ color: {tokens.text}; font-weight: 650; }}
    QLabel#diagnosticValue {{
        color: {tokens.text_muted}; font-family: "Cascadia Mono", Consolas;
        font-size: 12px; background: {tokens.surface_sunken};
        border: 1px solid {tokens.border}; border-radius: {tokens.radius_small}px;
        padding: 12px;
    }}
    QLabel#updateState[status="success"] {{ color: {tokens.accent}; }}
    QLabel#updateState[status="error"] {{ color: {tokens.error}; }}
    QLabel#updateState[status="warning"] {{ color: {tokens.warning}; }}
    QFrame#providerCard[tone="success"] {{ border-left: 3px solid {tokens.accent}; }}
    QFrame#providerCard[tone="warning"] {{ border-left: 3px solid {tokens.warning}; }}
    QFrame#providerCard[tone="error"] {{ border-left: 3px solid {tokens.error}; }}
    QFrame#providerCard[tone="info"] {{ border-left: 3px solid {tokens.info}; }}
    QFrame#appHeader QWidget#brandBlock, QFrame#appHeader QWidget#headerControls {{
        background: transparent;
    }}
    QFrame#healthRow {{
        background: {tokens.surface_sunken}; border: 1px solid {tokens.border};
        border-radius: {tokens.radius_small}px;
    }}
    QFrame#healthSummary {{
        background: {tokens.surface_raised}; border: 1px solid {tokens.border_strong};
        border-radius: {tokens.radius_small}px;
    }}
    QLabel#healthLabel {{ font-size: 14px; font-weight: 650; color: {tokens.text}; }}
    QLabel#healthDetail {{ font-size: 12px; color: {tokens.text_muted}; }}
    QPushButton#disclosureToggle {{
        background: transparent; border: 0; color: {tokens.text_muted};
        padding: 4px 2px; font-weight: 600; text-align: left;
    }}
    QPushButton#disclosureToggle:hover {{ color: {tokens.text}; }}
    QPushButton#disclosureToggle:checked {{ color: {tokens.accent}; }}
    QFrame#appFooter {{
        background: {tokens.background_deep};
        border-top: 1px solid {tokens.border};
    }}
    QLabel#footerPromise {{ color: {tokens.text_muted}; font-size: 13px; }}
    QLabel#footerVersion {{ color: {tokens.text_muted}; font-size: 13px; }}
    QLabel#wordmarkPrimary {{ font-size: 26px; font-weight: 700; color: {tokens.text}; }}
    QLabel#wordmarkAccent {{ font-size: 26px; font-weight: 700; color: {tokens.accent}; }}
    QLabel#wordmarkQualifier {{ font-size: 16px; font-weight: 500; color: {tokens.text_soft}; }}
    QLabel#metricLabel {{ color: {tokens.text_soft}; font-size: 12px; font-weight: 600; }}
    QLabel#trustChip {{
        color: {tokens.accent}; background: transparent;
        border: 1px solid #2A8F78; border-radius: {tokens.radius_small}px;
        padding: 6px 12px; font-size: 12px; font-weight: 650;
    }}
    QLabel#previewTag {{
        color: {tokens.accent}; background: {tokens.accent_tint}; border: 1px solid {tokens.accent_line};
        border-radius: 9px; padding: 3px 8px; font-size: 11px; font-weight: 700;
    }}
    QToolTip {{
        background: {tokens.surface_raised}; color: {tokens.text};
        border: 1px solid {tokens.border_strong}; padding: 6px;
    }}
    QMessageBox {{ background: {tokens.background}; }}
    """ + _provider_styles()
