"""Central design tokens and Qt styling for the desktop shell."""

from __future__ import annotations

from dataclasses import dataclass

from .i18n import current_language


@dataclass(frozen=True)
class ThemeTokens:
    background: str = "#0A111C"
    background_deep: str = "#070D16"
    surface: str = "#101B29"
    surface_sunken: str = "#0C1522"
    surface_raised: str = "#16222F"
    surface_hover: str = "#1B283A"
    border: str = "#253449"
    border_strong: str = "#33465E"
    text: str = "#EDF3FA"
    text_soft: str = "#C2CEDC"
    text_muted: str = "#8B99AA"
    text_faint: str = "#6B7A8C"
    accent: str = "#22D3A1"
    accent_deep: str = "#10B981"
    accent_hover: str = "#22D3A1"
    accent_ink: str = "#04150E"
    info: str = "#74C4FF"
    warning: str = "#F1D38A"
    error: str = "#FFB4AE"
    radius_small: int = 8
    radius: int = 12
    radius_large: int = 16
    space_1: int = 4
    space_2: int = 8
    space_3: int = 12
    space_4: int = 16
    space_5: int = 24
    space_6: int = 32
    font_family: str = "Segoe UI Variable, Segoe UI"


TOKENS = ThemeTokens()


def desktop_stylesheet(tokens: ThemeTokens = TOKENS) -> str:
    """Return the one app-wide style sheet built from semantic tokens."""

    font_family = (
        '"Microsoft YaHei UI", "Noto Sans CJK SC", "Noto Sans SC", "Segoe UI"'
        if current_language() == "zh_CN" else
        '"Yu Gothic UI", "Noto Sans CJK JP", "Noto Sans JP", "Meiryo", "Segoe UI"'
        if current_language() == "ja" else '"Segoe UI Variable", "Segoe UI"'
    )
    return f"""
    QWidget {{
        color: {tokens.text};
        font-family: {font_family};
        font-size: 14px;
    }}
    QMainWindow, QWidget#appRoot, QScrollArea, QScrollArea > QWidget > QWidget {{
        background: {tokens.background};
    }}
    QScrollArea {{ border: 0; }}
    QScrollBar:vertical {{
        background: transparent; width: 10px; margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {tokens.border_strong}; border-radius: 5px; min-height: 32px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QFrame#appHeader {{
        background: {tokens.background_deep};
        border-bottom: 1px solid {tokens.border};
    }}
    QLabel#brandMark {{
        background: {tokens.accent}; color: {tokens.accent_ink};
        border-radius: 11px; font-size: 15px; font-weight: 800;
    }}
    QLabel#appName {{ font-size: 19px; font-weight: 750; color: {tokens.text}; }}
    QLabel#appPurpose, QLabel#muted, QLabel[muted="true"] {{ color: {tokens.text_muted}; }}
    QPushButton#navButton {{
        background: transparent; border: 1px solid transparent;
        border-radius: {tokens.radius_small}px; color: {tokens.text_muted};
        padding: 8px 13px; font-weight: 650;
    }}
    QPushButton#navButton:hover {{ background: {tokens.surface}; color: {tokens.text}; }}
    QPushButton#navButton:focus {{ border: 1px solid {tokens.accent}; }}
    QPushButton#navButton[active="true"] {{
        background: {tokens.surface_raised}; color: {tokens.accent};
        border: 1px solid {tokens.border_strong};
    }}
    QLabel#pageTitle {{ font-size: 29px; font-weight: 780; color: {tokens.text}; }}
    QLabel#pageIntro {{ font-size: 14px; color: {tokens.text_muted}; }}
    QFrame#surfaceCard, QFrame#providerCard, QFrame#scheduleCard,
    QFrame#overallStatusCard, QFrame#weeklySafetyCard {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {tokens.surface}, stop:1 #0E1926);
        border: 1px solid {tokens.border};
        border-radius: {tokens.radius}px;
    }}
    QFrame#overallStatusCard {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
            stop:0 #132734, stop:1 {tokens.surface_raised});
        border: 1px solid {tokens.border_strong};
    }}
    QLabel#overallIcon {{
        background: transparent; border: 0;
        font-size: 20px; font-weight: 800;
    }}
    QLabel#overallIcon[tone="success"] {{ color: {tokens.accent}; }}
    QLabel#overallIcon[tone="info"] {{ color: {tokens.accent}; }}
    QLabel#overallIcon[tone="warning"] {{ color: {tokens.warning}; }}
    QLabel#overallIcon[tone="error"] {{ color: {tokens.error}; }}
    QLabel#overallTitle {{ font-size: 18px; font-weight: 760; color: {tokens.text}; }}
    QLabel#eyebrow {{
        color: {tokens.accent}; font-size: 11px; font-weight: 800;
    }}
    QLabel#sectionTitle {{ font-size: 17px; font-weight: 720; color: {tokens.text}; }}
    QLabel#providerName {{ font-size: 18px; font-weight: 740; color: {tokens.text}; }}
    QLabel#countdown {{ font-size: 29px; font-weight: 780; color: {tokens.text}; }}
    QFrame#windowHero {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #103139, stop:0.62 #10242F, stop:1 {tokens.surface});
        border: 1px solid #27766F; border-radius: {tokens.radius}px;
    }}
    QFrame#allowanceCard {{
        background: {tokens.surface}; border: 1px solid {tokens.border}; border-radius: {tokens.radius}px;
    }}
    QFrame#snapshotHeader {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #103139, stop:1 {tokens.surface});
        border: 1px solid {tokens.border_strong}; border-radius: {tokens.radius}px;
    }}
    QLabel#windowRemaining {{ font-size: 32px; font-weight: 800; color: {tokens.text}; }}
    QLabel#windowCountdown {{ font-size: 23px; font-weight: 750; color: {tokens.text}; }}
    QLabel#windowResetSource[confirmed="true"] {{ color: {tokens.accent}; }}
    QLabel#windowPace, QLabel#resetGuidance {{
        color: {tokens.text_soft}; background: #142F35; border: 1px solid #245552;
        border-radius: 7px; padding: 7px 9px;
    }}
    QLabel#snapshotAmount {{ font-size: 19px; font-weight: 770; color: {tokens.text}; }}
    QLabel#weeklyValue {{ font-size: 23px; font-weight: 780; color: {tokens.text}; }}
    QFrame#usageMetric {{ background: {tokens.surface_raised}; border: 1px solid {tokens.border}; border-radius: 9px; }}
    QLabel#scheduleMode {{ font-size: 26px; font-weight: 770; color: {tokens.text}; }}
    QLabel#scheduleNext {{ font-size: 17px; font-weight: 700; color: {tokens.accent}; }}
    QLabel#lastAction {{ color: {tokens.text_muted}; font-size: 12px; padding: 0 4px; }}
    QLabel#secondaryMetric {{ color: {tokens.text_soft}; font-size: 13px; }}
    QLabel#detail {{ color: {tokens.text_muted}; line-height: 1.4; }}
    QLabel#statusPill {{
        border-radius: 10px; padding: 4px 9px; font-size: 10px; font-weight: 800;
    }}
    QLabel#statusPill[tone="success"] {{
        color: {tokens.accent}; background: #22D3A11C; border: 1px solid #22D3A155;
    }}
    QLabel#statusPill[tone="warning"] {{
        color: {tokens.warning}; background: #E3B34118; border: 1px solid #E3B34155;
    }}
    QLabel#statusPill[tone="error"] {{
        color: {tokens.error}; background: #F8514918; border: 1px solid #F8514955;
    }}
    QLabel#statusPill[tone="info"] {{
        color: {tokens.info}; background: #1E9FFF18; border: 1px solid #1E9FFF55;
    }}
    QLabel#statusPill[tone="neutral"] {{
        color: {tokens.text_muted}; background: {tokens.surface_sunken};
        border: 1px solid {tokens.border};
    }}
    QCheckBox#automationToggle {{
        spacing: 13px; font-size: 17px; font-weight: 720; color: {tokens.text};
    }}
    QCheckBox::indicator {{
        width: 38px; height: 22px; border-radius: 11px;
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
        min-width: 152px; padding: 8px 38px 8px 12px; font-weight: 680;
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
    QComboBox::drop-down {{ border: 0; width: 24px; }}
    QComboBox QAbstractItemView {{
        background: {tokens.surface_raised}; color: {tokens.text};
        border: 1px solid {tokens.border_strong}; selection-background-color: {tokens.accent_deep};
    }}
    QPushButton {{
        background: {tokens.surface_raised}; color: {tokens.text_soft};
        border: 1px solid {tokens.border_strong}; border-radius: {tokens.radius_small}px;
        padding: 9px 14px; font-weight: 650;
    }}
    QTabWidget::pane {{ border: 0; }}
    QTabBar::tab {{
        background: {tokens.surface}; color: {tokens.text_soft}; border: 1px solid {tokens.border};
        border-radius: 8px; padding: 8px 14px; margin-right: 4px;
    }}
    QTabBar::tab:selected {{
        background: #153538; border-color: #278C80; color: {tokens.accent}; font-weight: 700;
    }}
    QTabBar::tab:hover:!selected {{ background: {tokens.surface_raised}; }}
    QProgressBar#activityBar {{ border: 0; border-radius: 4px; background: {tokens.surface_raised}; }}
    QProgressBar#activityBar::chunk {{ background: {tokens.accent}; border-radius: 4px; }}
    QTabBar::tab:focus {{ border: 1px solid {tokens.accent}; }}
    QPushButton:hover {{ background: {tokens.surface_hover}; color: {tokens.text}; }}
    QPushButton:focus {{ border: 1px solid {tokens.accent}; }}
    QPushButton:disabled {{ color: {tokens.text_faint}; background: {tokens.surface_sunken}; }}
    QPushButton#primaryButton {{
        background: {tokens.accent_deep}; color: #E8FFF0; border: 1px solid {tokens.accent};
    }}
    QPushButton#primaryButton:hover {{ background: {tokens.accent_hover}; }}
    QPushButton#secondaryButton {{
        background: {tokens.surface_raised}; border: 1px solid {tokens.border_strong};
        border-radius: 8px; color: {tokens.text}; padding: 8px 14px;
    }}
    QPushButton#secondaryButton:hover {{ border-color: {tokens.accent}; color: {tokens.accent}; }}
    QPushButton#secondaryButton:disabled {{ color: {tokens.text_muted}; border-color: {tokens.border}; }}
    QPushButton#linkButton {{
        background: {tokens.surface_sunken}; color: {tokens.text_soft};
        border: 1px solid {tokens.border}; text-align: left;
    }}
    QPushButton#linkButton:hover {{ color: {tokens.accent}; border-color: {tokens.accent_deep}; }}
    QFrame#settingRow {{
        background: {tokens.surface_sunken}; border: 1px solid {tokens.border};
        border-radius: {tokens.radius_small}px;
    }}
    QFrame#weeklySchedulePanel {{
        background: transparent; border: 0;
    }}
    QFrame#weeklyGroupCard, QFrame#weeklyPreviewCard, QFrame#aboutActions {{
        background: {tokens.surface_raised}; border: 1px solid {tokens.border_strong};
        border-radius: {tokens.radius_small}px;
    }}
    QLabel#weeklyGroupTitle {{
        color: {tokens.text}; font-size: 14px; font-weight: 750;
    }}
    QFrame#weeklyDayRow, QFrame#weeklyPreviewMetric, QFrame#aboutStep {{
        background: {tokens.surface_sunken}; border: 1px solid {tokens.border};
        border-radius: {tokens.radius_small}px;
    }}
    QLabel#weeklyDayLabel {{ color: {tokens.text_soft}; font-weight: 680; }}
    QFrame#weeklyPreviewCard {{ border-left: 3px solid {tokens.accent}; }}
    QLabel#weeklyPreviewLabel {{ color: {tokens.text_muted}; font-size: 12px; }}
    QLabel#weeklyPreviewValue {{ color: {tokens.accent}; font-size: 19px; font-weight: 760; }}
    QFrame#aboutHero {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {tokens.surface}, stop:1 #0D1B29);
        border: 1px solid {tokens.border_strong}; border-radius: {tokens.radius_large}px;
    }}
    QLabel#aboutProductTitle {{ font-size: 24px; font-weight: 780; color: {tokens.text}; }}
    QLabel#aboutStepNumber {{
        color: {tokens.accent}; background: #22D3A112; border: 1px solid #22D3A155;
        border-radius: 14px; font-weight: 800;
    }}
    QLabel#aboutStepTitle {{ color: {tokens.text}; font-weight: 720; }}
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
    QFrame#cardRule {{
        background: {tokens.border}; border: 0; max-height: 1px;
    }}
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
    QLabel#healthLabel {{ font-size: 14px; font-weight: 700; color: {tokens.text}; }}
    QLabel#healthDetail {{ font-size: 12px; color: {tokens.text_muted}; }}
    QPushButton#disclosureToggle {{
        background: transparent; border: 0; color: {tokens.text_muted};
        padding: 4px 2px; font-weight: 650; text-align: left;
    }}
    QPushButton#disclosureToggle:hover {{ color: {tokens.text}; }}
    QPushButton#disclosureToggle:checked {{ color: {tokens.accent}; }}
    QFrame#appFooter {{
        background: {tokens.background_deep};
        border-top: 1px solid {tokens.border};
    }}
    QLabel#footerPromise {{ color: {tokens.text_faint}; font-size: 12px; }}
    QLabel#footerVersion {{ color: {tokens.text_faint}; font-size: 12px; }}
    QLabel#wordmarkPrimary {{ font-size: 21px; font-weight: 800; color: {tokens.text}; }}
    QLabel#wordmarkAccent {{ font-size: 21px; font-weight: 800; color: {tokens.accent}; }}
    QLabel#wordmarkQualifier {{ font-size: 12px; font-weight: 650; color: {tokens.text_muted}; }}
    QLabel#metricLabel {{ color: {tokens.text_soft}; font-size: 12px; font-weight: 650; }}
    QProgressBar#usageBar, QProgressBar#weeklyBar {{
        background: {tokens.surface_sunken}; border: 0; border-radius: 3px;
    }}
    QProgressBar#usageBar::chunk {{ background: {tokens.accent}; border-radius: 3px; }}
    QProgressBar#weeklyBar::chunk {{ background: {tokens.accent}; border-radius: 3px; }}
    QProgressBar#weeklyBar[low="true"]::chunk {{ background: {tokens.warning}; }}
    QLabel#trustChip {{
        color: {tokens.accent}; background: {tokens.surface_sunken};
        border: 1px solid {tokens.accent_deep}; border-radius: {tokens.radius_small}px;
        padding: 6px 11px; font-size: 11px; font-weight: 700;
    }}
    QLabel#previewTag {{
        color: {tokens.accent}; background: #22D3A114; border: 1px solid #22D3A140;
        border-radius: 9px; padding: 3px 8px; font-size: 10px; font-weight: 800;
    }}
    QToolTip {{
        background: {tokens.surface_raised}; color: {tokens.text};
        border: 1px solid {tokens.border_strong}; padding: 5px;
    }}
    QMessageBox {{ background: {tokens.background}; }}
    """
