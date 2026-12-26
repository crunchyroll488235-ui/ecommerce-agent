"""Colours, fonts and the stylesheet.

`Tokens` names each colour by its job, like CSS custom properties. Widgets never
contain colour codes of their own, so light and dark mode stay consistent.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

from app.config import ASSETS_DIR
from app.services.settings_service import Theme

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Tokens:
    name: str
    background: str
    surface: str
    surface_alt: str
    border: str
    border_strong: str
    text: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_soft: str
    on_accent: str
    ok: str
    ok_soft: str
    warning: str
    problem: str
    warning_soft: str
    sidebar: str
    sidebar_text: str
    sidebar_muted: str
    sidebar_active: str


LIGHT = Tokens(
    name="light",
    background="#F1F4F4",
    surface="#FFFFFF",
    surface_alt="#F7F9F9",
    border="#DAE1E2",
    border_strong="#B4C0C3",
    text="#142125",
    text_muted="#55666C",
    accent="#0F5E73",
    accent_hover="#0A4A5B",
    accent_soft="#DDECF0",
    on_accent="#FFFFFF",
    ok="#2A7440",
    ok_soft="#E4F1E7",
    warning="#8A5700",
    problem="#AE2E1C",
    warning_soft="#FBF0DA",
    sidebar="#10252D",
    sidebar_text="#D0DBDE",
    sidebar_muted="#9BB0B7",
    sidebar_active="#1F3F4B",
)

DARK = Tokens(
    name="dark",
    background="#0F1618",
    surface="#172124",
    surface_alt="#1C282C",
    border="#2A383D",
    border_strong="#4A5C62",
    text="#E3EAEB",
    text_muted="#9AABB0",
    accent="#5DB9D0",
    accent_hover="#7FCBDD",
    accent_soft="#1B3A43",
    on_accent="#06222A",
    ok="#6CC07F",
    ok_soft="#17301F",
    warning="#E0A63F",
    problem="#F08472",
    warning_soft="#33290F",
    sidebar="#0A1012",
    sidebar_text="#C5D1D4",
    sidebar_muted="#81969D",
    sidebar_active="#1A2D34",
)


class ThemeManager(QObject):
    """Applies the chosen theme and follows the operating system when asked to."""

    changed = Signal()

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._app = app
        self._choice = Theme.SYSTEM
        self.tokens = LIGHT
        self._applied: Tokens | None = None
        _load_fonts()
        app.setStyle("Fusion")
        app.styleHints().colorSchemeChanged.connect(self._refresh)

    def apply(self, choice: Theme) -> None:
        self._choice = choice
        # Tell Qt too, so that title bars and system dialogs match.
        scheme = {
            Theme.LIGHT: Qt.ColorScheme.Light,
            Theme.DARK: Qt.ColorScheme.Dark,
            Theme.SYSTEM: Qt.ColorScheme.Unknown,
        }[choice]
        self._app.styleHints().setColorScheme(scheme)
        self._refresh()

    def _refresh(self) -> None:
        dark = self._choice is Theme.DARK or (
            self._choice is Theme.SYSTEM
            and self._app.styleHints().colorScheme() is Qt.ColorScheme.Dark
        )
        tokens = DARK if dark else LIGHT
        if self._applied is tokens:
            return  # restyling every widget is slow, so never do it for nothing
        self._applied = self.tokens = tokens
        self._app.setPalette(_palette(self.tokens))
        self._app.setStyleSheet(_stylesheet(self.tokens))
        self.changed.emit()


def _load_fonts() -> None:
    for file in sorted((ASSETS_DIR / "fonts").glob("*.ttf")):
        if QFontDatabase.addApplicationFont(str(file)) == -1:
            log.warning("A font could not be loaded", extra={"context": {"file": file.name}})


def _palette(t: Tokens) -> QPalette:
    palette = QPalette()
    role = QPalette.ColorRole
    for target, colour in (
        (role.Window, t.background),
        (role.WindowText, t.text),
        (role.Base, t.surface),
        (role.AlternateBase, t.surface_alt),
        (role.Text, t.text),
        (role.Button, t.surface),
        (role.ButtonText, t.text),
        (role.ToolTipBase, t.surface),
        (role.ToolTipText, t.text),
        (role.PlaceholderText, t.text_muted),
        (role.Highlight, t.accent),
        (role.HighlightedText, t.on_accent),
        (role.Link, t.accent),
    ):
        palette.setColor(target, QColor(colour))
    return palette


def _stylesheet(t: Tokens) -> str:
    chevron = (ASSETS_DIR / "icons" / f"chevron-down-{t.name}.svg").as_posix()
    check = (ASSETS_DIR / "icons" / f"check-{t.name}.svg").as_posix()
    return f"""
    * {{ font-family: "IBM Plex Sans"; font-size: 14px; color: {t.text}; }}
    QMainWindow, #page, #pageBody {{ background: {t.background}; }}
    QScrollArea {{ background: transparent; border: none; }}
    QToolTip {{ background: {t.surface}; border: 1px solid {t.border_strong}; padding: 4px 6px; }}

    /* Text roles */
    QLabel {{ background: transparent; }}
    QLabel[role="pageTitle"] {{ font-size: 24px; font-weight: 600; }}
    QLabel[role="cardTitle"] {{ font-size: 15px; font-weight: 600; }}
    QLabel[role="strong"] {{ font-weight: 500; }}
    QLabel[role="muted"] {{ color: {t.text_muted}; }}
    QLabel[role="warning"] {{ color: {t.warning}; }}
    QLabel[role="problem"] {{ color: {t.problem}; }}
    QLabel[role="ok"] {{ color: {t.ok}; }}
    QLabel[role="number"] {{ font-size: 26px; font-weight: 600; }}
    QLabel[role="step"] {{
        color: {t.text_muted}; padding: 0 0 4px 0; border-bottom: 2px solid transparent;
    }}
    QLabel[role="step"][current="true"] {{
        color: {t.text}; font-weight: 600; border-bottom-color: {t.accent};
    }}
    QLabel[role="mono"] {{ font-family: "IBM Plex Mono"; font-size: 13px; color: {t.text_muted}; }}

    /* Cards */
    #card {{ background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px; }}
    #banner {{ background: {t.warning_soft}; border: 1px solid {t.warning}; border-radius: 8px; }}

    #dropArea {{
        background: {t.surface}; border: 2px dashed {t.border_strong}; border-radius: 12px;
    }}
    #dropArea[active="true"] {{ background: {t.accent_soft}; border-color: {t.accent}; }}
    #stepList {{ background: transparent; }}
    #browserStage {{
        background: {t.surface}; border: 3px solid {t.border}; border-radius: 4px;
    }}
    #browserStage[agent="true"] {{ border-color: {t.accent}; }}

    /* Sidebar */
    #appSidebar {{ background: {t.sidebar}; }}
    #appSidebar QLabel {{ color: {t.sidebar_text}; }}
    #appSidebar QLabel[role="appName"] {{ color: #FFFFFF; font-size: 16px; font-weight: 600; }}
    #appSidebar QLabel[role="tag"] {{ color: {t.sidebar_muted}; font-size: 12px; }}
    #appSidebar QPushButton {{
        background: transparent; color: {t.sidebar_text}; text-align: left;
        border: 2px solid transparent; border-radius: 6px; padding: 7px 8px; font-weight: 400;
    }}
    #appSidebar QPushButton:hover {{ background: {t.sidebar_active}; }}
    #appSidebar QPushButton:checked {{
        background: {t.sidebar_active}; color: #FFFFFF; font-weight: 500;
    }}
    #appSidebar QPushButton:focus {{ border-color: #7FCBDD; }}

    /* Buttons */
    QPushButton {{
        background: {t.surface}; border: 1px solid {t.border_strong}; border-radius: 6px;
        padding: 7px 14px; font-weight: 500; min-height: 18px;
    }}
    QPushButton:hover {{ background: {t.accent_soft}; border-color: {t.accent}; }}
    QPushButton:pressed {{ background: {t.border}; }}
    QPushButton:focus {{ border: 2px solid {t.accent}; padding: 6px 13px; }}
    QPushButton:disabled {{ color: {t.text_muted}; border-color: {t.border}; }}
    QPushButton[role="primary"] {{
        background: {t.accent}; border-color: {t.accent}; color: {t.on_accent};
    }}
    QPushButton[role="primary"]:hover {{ background: {t.accent_hover}; }}
    QPushButton[role="primary"]:focus {{ border-color: {t.text}; }}
    QPushButton[role="primary"]:disabled {{
        background: {t.surface_alt}; border-color: {t.border}; color: {t.text_muted};
    }}
    QPushButton::menu-indicator {{
        image: url("{chevron}"); width: 16px; height: 16px;
        subcontrol-origin: padding; subcontrol-position: right center; right: 8px;
    }}
    QPushButton[role="menu"] {{ text-align: left; font-weight: 400; padding: 6px 30px 6px 10px; }}
    QPushButton[role="segment"] {{ border-radius: 0; margin-left: -1px; }}
    QPushButton[role="segment"][place="first"] {{
        border-top-left-radius: 6px; border-bottom-left-radius: 6px; margin-left: 0;
    }}
    QPushButton[role="segment"][place="last"] {{
        border-top-right-radius: 6px; border-bottom-right-radius: 6px;
    }}
    QPushButton[role="segment"]:checked {{
        background: {t.accent}; border-color: {t.accent}; color: {t.on_accent};
    }}
    QPushButton[role="segment"]:checked:focus {{ border-color: {t.text}; }}

    /* Inputs */
    QLineEdit, QComboBox {{
        background: {t.surface}; border: 1px solid {t.border_strong}; border-radius: 6px;
        padding: 6px 10px; min-height: 20px;
        selection-background-color: {t.accent}; selection-color: {t.on_accent};
    }}
    QLineEdit:focus, QComboBox:focus {{ border: 2px solid {t.accent}; padding: 5px 9px; }}
    QComboBox::drop-down {{ border: none; width: 28px; }}
    /* A list below the field, or above it if there is no room. Not on top of it, cut off. */
    QComboBox {{ combobox-popup: 0; }}
    QCheckBox {{ spacing: 8px; }}
    QCheckBox::indicator {{
        width: 16px; height: 16px; border: 1px solid {t.border_strong}; border-radius: 4px;
        background: {t.surface};
    }}
    QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: {t.accent}; }}
    QCheckBox::indicator:checked {{
        background: {t.accent}; border-color: {t.accent}; image: url("{check}");
    }}
    QComboBox::down-arrow {{ image: url("{chevron}"); width: 16px; height: 16px; }}
    QComboBox QAbstractItemView {{
        background: {t.surface}; border: 1px solid {t.border_strong}; outline: none; padding: 4px;
        selection-background-color: {t.accent_soft}; selection-color: {t.text};
    }}
    QComboBox QAbstractItemView::item {{ min-height: 28px; padding: 0 6px; }}

    QMenu {{ background: {t.surface}; border: 1px solid {t.border_strong}; padding: 4px; }}
    QMenu::item {{ padding: 6px 24px 6px 8px; border-radius: 4px; }}
    QMenu::item:selected {{ background: {t.accent_soft}; }}

    /* Tables and text */
    QTableView {{
        background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px;
        gridline-color: transparent; outline: none;
        selection-background-color: {t.accent_soft}; selection-color: {t.text};
    }}
    QTableView:focus {{ border-color: {t.accent}; }}
    QTableView::item {{ padding: 0 8px; border: none; border-bottom: 1px solid {t.border}; }}
    QTableView::item:selected {{ background: {t.accent_soft}; color: {t.text}; }}
    QTableCornerButton::section {{
        background: {t.surface_alt}; border: none; border-bottom: 1px solid {t.border};
    }}
    QAbstractScrollArea::corner {{ background: transparent; border: none; }}
    QHeaderView {{ background: {t.surface_alt}; border: none; }}
    QHeaderView::section {{
        background: {t.surface_alt}; color: {t.text_muted}; font-weight: 500;
        border: none; border-bottom: 1px solid {t.border}; padding: 8px 11px;
    }}
    QHeaderView::section:vertical {{ font-weight: 400; padding: 0 11px; }}
    #guide, #chapters {{
        background: {t.surface}; color: {t.text};
        border: 1px solid {t.border}; border-radius: 8px;
    }}
    #chapters {{ padding: 6px; outline: 0; }}
    #chapters::item {{ padding: 8px 10px; border-radius: 6px; }}
    #chapters::item:hover {{ background: {t.surface_alt}; }}
    #chapters::item:selected {{ background: {t.accent_soft}; color: {t.text}; }}
    QPlainTextEdit {{
        background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px; padding: 8px;
        font-family: "IBM Plex Mono"; font-size: 13px;
        selection-background-color: {t.accent}; selection-color: {t.on_accent};
    }}
    QPlainTextEdit:focus {{ border-color: {t.accent}; }}

    QProgressBar {{ background: {t.border}; border: none; border-radius: 4px; }}
    QProgressBar::chunk {{ background: {t.ok}; border-radius: 4px; }}

    /* Scrollbars and splitter */
    QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
    QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; }}
    QScrollBar::handle {{ background: {t.border_strong}; border-radius: 4px; }}
    QScrollBar::handle:vertical {{ min-height: 32px; }}
    QScrollBar::handle:horizontal {{ min-width: 32px; }}
    QScrollBar::handle:hover {{ background: {t.text_muted}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    QSplitter::handle {{ background: transparent; }}
    """
