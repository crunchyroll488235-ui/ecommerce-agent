"""Asks where to save a file, and offers to open it afterwards."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from PySide6.QtCore import QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget


def documents() -> str:
    return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)


def ask_where_to_save(
    parent: QWidget, title: str, name: str, kinds: Mapping[str, str]
) -> Path | None:
    """`kinds` maps a description to an ending. The first one is suggested."""
    filters = {f"{text} (*{ending})": ending for text, ending in kinds.items()}
    first = next(iter(kinds.values()))
    chosen, used = QFileDialog.getSaveFileName(
        parent, title, str(Path(documents()) / f"{name}{first}"), ";;".join(filters)
    )
    if not chosen:
        return None
    path = Path(chosen)
    if path.suffix.lower() in kinds.values():
        return path
    # Someone typed a name without an ending, or changed the kind but not the name.
    return path.with_name(path.name + filters.get(used, first))


def offer_to_open(parent: QWidget, title: str, path: Path, text: str = "") -> None:
    box = QMessageBox(QMessageBox.Icon.Information, title, str(path), parent=parent)
    box.setInformativeText(text)
    show = box.addButton("Open", QMessageBox.ButtonRole.AcceptRole)
    box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    if box.clickedButton() is show:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def why_not_saved(error: Exception) -> str:
    if isinstance(error, PermissionError):
        return "The file cannot be replaced. Is it open in another program, such as Excel?"
    return f"The file could not be written.\n\n{error}"
