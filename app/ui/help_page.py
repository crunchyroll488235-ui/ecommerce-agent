"""The user guide, inside the app. Its text is docs/USER_GUIDE.md."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QTextBlockFormat,
    QTextCursor,
    QTextFormat,
    QTextFrameFormat,
    QTextLength,
    QTextTable,
)
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QListWidget, QTextBrowser, QVBoxLayout

from app.config import ASSETS_DIR
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import Page

HEADING_PIXELS = 24
GUIDE = ASSETS_DIR.parent / "docs" / "USER_GUIDE.md"

# The chapter that explains a screen best.
CHAPTER_OF = {
    "dashboard": "Your first session",
    "new_session": "Your spreadsheet",
    "workspace": "The live workspace",
    "products": "Your spreadsheet",
    "profiles": "Listing profiles",
    "marketplaces": "TikTok Shop, United States",
    "history": "After a session",
    "logs": "Getting help",
    "settings": "Settings",
}


@dataclass(frozen=True)
class Chapter:
    title: str
    text: str  # Markdown


def read_guide(file: Path = GUIDE) -> list[Chapter]:
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as error:
        return [Chapter("Not found", f"The guide could not be read: {error}")]
    parts = re.split(r"^## (.+)$", text, flags=re.MULTILINE)[1:]
    return [Chapter(*pair) for pair in zip(parts[::2], parts[1::2], strict=True)]


class HelpPage(Page):
    def __init__(self) -> None:
        super().__init__("Help", scrolls=False)
        self.chapters = read_guide()
        self._tokens = LIGHT
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search the guide")
        self.search.setAccessibleName("Search the guide")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.list = QListWidget()
        self.list.setObjectName("chapters")
        self.list.setAccessibleName("Chapters")
        self.list.addItems([chapter.title for chapter in self.chapters])
        self.list.currentRowChanged.connect(self._show)
        self.text = QTextBrowser()
        self.text.setObjectName("guide")
        self.text.setAccessibleName("Text of the chapter")
        self.text.setOpenLinks(False)
        self.text.anchorClicked.connect(self._open_link)

        left = QVBoxLayout()
        left.setSpacing(8)
        left.addWidget(self.search)
        left.addWidget(self.list, 1)
        columns = QHBoxLayout()
        columns.setSpacing(16)
        columns.addLayout(left, 1)
        columns.addWidget(self.text, 3)
        self.body.addLayout(columns, 1)
        self.list.setCurrentRow(0)

    def show_chapter(self, title: str) -> None:
        self.search.clear()
        for row, chapter in enumerate(self.chapters):
            if chapter.title == title:
                self.list.setCurrentRow(row)

    def _filter(self) -> None:
        """Only chapters with every word that was typed."""
        words = self.search.text().casefold().split()
        found = []
        for row, chapter in enumerate(self.chapters):
            text = f"{chapter.title} {chapter.text}".casefold()
            matches = all(word in text for word in words)
            self.list.item(row).setHidden(not matches)
            if matches:
                found.append(row)
        if found and self.list.currentRow() not in found:
            self.list.setCurrentRow(found[0])
        else:
            self._show(self.list.currentRow())

    def _show(self, row: int) -> None:
        if row < 0:
            return
        chapter = self.chapters[row]
        self.text.document().setMarkdown(f"# {chapter.title}\n{chapter.text}")
        self._style()
        self.text.moveCursor(QTextCursor.MoveOperation.Start)
        if word := self.search.text().strip():
            self.text.find(word)

    def _style(self) -> None:
        """Markdown has no styles of its own, so spacing and tables are set here."""
        document = self.text.document()
        document.setDocumentMargin(24)
        block = document.begin()
        while block.isValid():
            cursor = QTextCursor(block)
            spacing = QTextBlockFormat()
            in_table = cursor.currentTable() is not None
            level = block.blockFormat().headingLevel()
            spacing.setLineHeight(135, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            spacing.setTopMargin(0)
            spacing.setBottomMargin(0 if in_table else 14 if level else 9)
            cursor.mergeBlockFormat(spacing)
            if level:
                cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
                look = cursor.charFormat()
                look.setProperty(QTextFormat.Property.FontPixelSize, HEADING_PIXELS)
                look.setFontWeight(QFont.Weight.DemiBold)
                cursor.mergeCharFormat(look)
            block = block.next()
        for frame in document.rootFrame().childFrames():
            if isinstance(frame, QTextTable):
                self._style_table(frame)

    def _style_table(self, table: QTextTable) -> None:
        look = table.format()
        look.setBorder(1)
        look.setBorderBrush(QBrush(QColor(self._tokens.border)))
        look.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        look.setBorderCollapse(True)
        look.setCellPadding(8)
        look.setCellSpacing(0)
        look.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
        look.setColumnWidthConstraints(
            [
                QTextLength(QTextLength.Type.PercentageLength, 36),
                QTextLength(QTextLength.Type.PercentageLength, 64),
            ]
        )
        look.setTopMargin(6)
        look.setBottomMargin(16)
        table.setFormat(look)
        for column in range(table.columns()):
            cell = table.cellAt(0, column)
            shade = cell.format()
            shade.setBackground(QColor(self._tokens.surface_alt))
            cell.setFormat(shade)

    def _open_link(self, address: QUrl) -> None:
        if address.scheme() == "https":
            QDesktopServices.openUrl(address)

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self._show(self.list.currentRow())
