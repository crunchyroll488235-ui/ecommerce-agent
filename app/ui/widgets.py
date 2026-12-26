"""Small building blocks shared by several pages."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence

from PySide6.QtCore import (
    QAbstractItemModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
    Signal,
)
from PySide6.QtGui import QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from app.ui import icons
from app.ui.theme import Tokens


def label(text: str = "", role: str = "", *, wrap: bool = False) -> QLabel:
    """A text label. `role` picks its style in theme.py, much like a CSS class."""
    widget = QLabel(text)
    # Log messages and file names are data. Never let Qt interpret them as HTML.
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    if role:
        widget.setProperty("role", role)
    return widget


class IconLabel(QLabel):
    def __init__(self, size: int = 18) -> None:
        super().__init__()
        self._size = size
        self.setFixedSize(size, size)

    def show_icon(self, name: str, colour: str) -> None:
        self.setPixmap(icons.pixmap(name, colour, self._size, self.devicePixelRatioF()))


def number_with_icon(number: int, icon: str, colour: str, words: str) -> QVBoxLayout:
    """A large number, and below it what it counts."""
    column = QVBoxLayout()
    column.setSpacing(0)
    column.addWidget(label(f"{number:,}", "number"))
    caption = QHBoxLayout()
    caption.setSpacing(6)
    mark = IconLabel(16)
    mark.show_icon(icon, colour)
    caption.addWidget(mark)
    caption.addWidget(label(words, "muted"))
    column.addLayout(caption)
    return column


def limited(widget: QWidget, width: int) -> QHBoxLayout:
    """Keep something from growing wider than this, like `max-width` in CSS.

    A maximum width alone is not enough: Qt would still work out the height of wrapped
    text for the full width of the page, and cut off the last line.
    """
    widget.setMaximumWidth(width)
    row = QHBoxLayout()
    row.addWidget(widget, 1000)
    row.addStretch(1)
    return row


class Card(QFrame):
    """A white panel with a title. Add content to `body`."""

    def __init__(self, title: str = "") -> None:
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 20)
        layout.setSpacing(12)
        self.header = QHBoxLayout()
        self.header.addWidget(label(title, "cardTitle"), 1)
        layout.addLayout(self.header)
        self.body = QVBoxLayout()
        self.body.setSpacing(12)
        layout.addLayout(self.body, 1)


class Page(QWidget):
    """A screen with a title, optional buttons beside it, and content in `body`."""

    def __init__(self, title: str, *, scrolls: bool = True) -> None:
        super().__init__()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        content.setObjectName("pageBody")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(32, 24, 32, 32)
        layout.setSpacing(20)
        self.header = QHBoxLayout()
        self.header.setSpacing(8)
        self.header.addWidget(label(title, "pageTitle"), 1)
        layout.addLayout(self.header)
        self.body = QVBoxLayout()
        self.body.setSpacing(16)
        layout.addLayout(self.body, 1)
        if scrolls:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            area.setWidget(content)
            outer.addWidget(area)
        else:
            outer.addWidget(content)

    def apply_tokens(self, tokens: Tokens) -> None:
        """Redraw anything the stylesheet cannot colour, such as icons."""


class ComboBox(QComboBox):
    """A dropdown that ignores the mouse wheel, so scrolling cannot change its value."""

    def __init__(self) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # the default also takes wheel focus

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class ChecksMenu(QMenu):
    """A menu of checkboxes that stays open, so several can be chosen."""

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        action = self.actionAt(event.position().toPoint())
        if action and action.isCheckable():
            action.trigger()
        else:
            super().mouseReleaseEvent(event)


class MultiChoice(QPushButton):
    """A button that opens a list of checkboxes."""

    changed = Signal()

    def __init__(self, name: str, nothing: str, noun: str) -> None:
        """`nothing` is shown when no box is checked, `noun` when there are several."""
        super().__init__()
        self.setProperty("role", "menu")
        self.setAccessibleName(name)
        self._nothing, self._noun = nothing, noun
        self._menu = ChecksMenu(self)
        self.setMenu(self._menu)
        self._describe()

    def set_choices(self, choices: Iterable[str], checked: Collection[str] = ()) -> None:
        self._menu.clear()
        for choice in choices:
            action = self._menu.addAction(choice.replace("&", "&&"))
            action.setData(choice)
            action.setCheckable(True)
            action.setChecked(choice in checked)
            action.toggled.connect(self._toggled)
        self._describe()

    def checked(self) -> tuple[str, ...]:
        return tuple(action.data() for action in self._menu.actions() if action.isChecked())

    def click_choice(self, choice: str) -> None:
        next(action for action in self._menu.actions() if action.data() == choice).trigger()

    def _toggled(self) -> None:
        self._describe()
        self.changed.emit()

    def _describe(self) -> None:
        chosen = self.checked()
        text = self._nothing
        if chosen:
            text = chosen[0] if len(chosen) == 1 else f"{len(chosen)} {self._noun}"
        # Qt ignores left padding on buttons that have a menu, hence the spaces.
        self.setText("  " + text.replace("&", "&&"))


class ValueInput(QWidget):
    """Asks for one value: a list if there are options, otherwise free text."""

    changed = Signal()

    def __init__(self, name: str, placeholder: str = "") -> None:
        super().__init__()
        self._name, self._placeholder = name, placeholder
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._input: QLineEdit | ComboBox = QLineEdit()
        self.set_options((), allow_custom=True)

    def set_options(self, options: Sequence[str], *, allow_custom: bool) -> None:
        """Rebuild the input, keeping its current text if that is still possible."""
        text = self.text()
        self._layout.removeWidget(self._input)
        self._input.hide()
        self._input.deleteLater()
        if options:
            choice = ComboBox()
            choice.addItem("")
            choice.addItems(list(options))
            choice.setEditable(allow_custom)
            choice.currentTextChanged.connect(self.changed)
            self._input = choice
        else:
            self._input = QLineEdit()
            self._input.setPlaceholderText(self._placeholder)
            self._input.textChanged.connect(self.changed)
        self._input.setAccessibleName(self._name)
        self._layout.addWidget(self._input)
        self.setFocusProxy(self._input)
        self.set_text(text)

    def text(self) -> str:
        if isinstance(self._input, ComboBox):
            return self._input.currentText().strip()
        return self._input.text().strip()

    def set_text(self, text: str) -> None:
        """Does not announce a change, because the user did not make it."""
        self.blockSignals(True)
        if isinstance(self._input, QLineEdit):
            self._input.setText(text)
        else:
            if text and self._input.findText(text) == -1:
                self._input.addItem(text)  # an old value stays visible until it is corrected
            self._input.setCurrentText(text)
        self.blockSignals(False)


def make_table(model: QAbstractItemModel, name: str) -> QTableView:
    """A read-only table that selects whole rows. `name` is for screen readers."""
    table = QTableView()
    table.setModel(model)
    table.setAccessibleName(name)
    table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.setTabKeyNavigation(False)  # Tab moves on to the next control instead
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(34)
    table.horizontalHeader().setHighlightSections(False)
    # Qt measures 1,000 rows by default to find a good width, which is slow for big files.
    table.horizontalHeader().setResizeContentsPrecision(40)
    table.verticalHeader().setResizeContentsPrecision(40)
    return table


class TintDelegate(QStyledItemDelegate):
    """Draws the background colour a model asks for. The stylesheet would paint over it."""

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        background = index.data(Qt.ItemDataRole.BackgroundRole)
        if background is not None:
            painter.fillRect(option.rect, background)
        super().paint(painter, option, index)


def set_style(widget: QWidget, name: str, value: str) -> None:
    """Change a property that the stylesheet looks at, and redraw."""
    if (widget.property(name) or "") != value:
        widget.setProperty(name, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def clear_layout(layout: QLayout) -> None:
    """Remove everything from a layout, including the layouts inside it."""
    while item := layout.takeAt(0):
        if widget := item.widget():
            widget.hide()
            widget.deleteLater()
        elif inner := item.layout():
            clear_layout(inner)
