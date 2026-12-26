"""Shows a picture that was taken when the agent had a problem."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QMessageBox, QVBoxLayout, QWidget

from app.ui.widgets import label

LARGEST = QSize(1000, 680)


class PictureDialog(QDialog):
    def __init__(self, picture: QPixmap, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("The page when the problem occurred")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        view = QLabel()
        ratio = parent.devicePixelRatioF()
        if picture.width() > LARGEST.width() * ratio or picture.height() > LARGEST.height() * ratio:
            picture = picture.scaled(
                LARGEST * ratio,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        picture.setDevicePixelRatio(ratio)
        view.setPixmap(picture)
        layout.addWidget(view)
        layout.addWidget(
            label("This picture is only on your computer. It is deleted with old logs.", "muted")
        )


def show_picture(file: Path, parent: QWidget) -> None:
    picture = QPixmap(str(file))
    if picture.isNull():
        QMessageBox.information(parent, "No picture", "The picture does not exist any more.")
        return
    PictureDialog(picture, parent).exec()
