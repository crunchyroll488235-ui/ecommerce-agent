"""The form that edits one field of a listing profile."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.database.profile_repository import RememberedMatch
from app.schemas.dropdown_mapper import MatchKey
from app.schemas.field_types import TYPES, FieldType
from app.schemas.listing_schema import TITLE_ID, DependentOptions, ListingField, Rules
from app.ui.profiles.condition_editor import ConditionEditor
from app.ui.widgets import ComboBox, ValueInput, clear_layout, label

OPTIONAL, ALWAYS, SOMETIMES = range(3)

_LIMITS = {
    "min_length": "Shortest length",
    "max_length": "Longest length",
    "minimum": "Lowest value",
    "maximum": "Highest value",
    "max_items": "Most values",
}


class FieldEditor(QWidget):
    changed = Signal()
    forget_requested = Signal(object)  # MatchKey

    def __init__(self) -> None:
        super().__init__()
        self._field: ListingField | None = None
        self._others: list[ListingField] = []
        self._options_by: dict[str, tuple[str, ...]] = {}
        self._loading = False
        self.problem = ""  # a number that cannot be read, for example

        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(20, 16, 20, 20)
        self._grid.setHorizontalSpacing(16)
        self._grid.setVerticalSpacing(14)
        self._grid.setColumnMinimumWidth(0, 130)
        self._grid.setColumnStretch(1, 1)
        self._rows: dict[str, tuple[QWidget, QWidget]] = {}

        self.name = QLineEdit()
        self.name.textEdited.connect(self._edited)
        self._add_row("name", "Name", self.name)

        self.type = ComboBox()
        for kind, info in TYPES.items():
            self.type.addItem(info.label, kind)
        self.type.activated.connect(self._type_chosen)
        self.type_help = label(role="muted", wrap=True)
        self._add_row("type", "Type", _stack(self.type, self.type_help))

        self.required = ComboBox()
        self.required.addItems(["Optional", "Always required", "Required only when…"])
        self.required.activated.connect(self._layout_changed)
        self.required_when = ConditionEditor("Required when")
        self.required_when.changed.connect(self._edited)
        self._add_row("required", "Required", _stack(self.required, self.required_when))

        self.shown = ComboBox()
        self.shown.addItems(["For every product", "Only when…"])
        self.shown.activated.connect(self._layout_changed)
        self.show_when = ConditionEditor("Used when")
        self.show_when.changed.connect(self._edited)
        self._add_row("shown", "Used", _stack(self.shown, self.show_when))

        self._add_row("options", "Options", self._options_editor())

        self.default = ValueInput("Default value")
        self.default.changed.connect(self._edited)
        default_help = label("Used when the spreadsheet has no value.", "muted", wrap=True)
        self._add_row("default", "Default value", _stack(self.default, default_help))

        self.limits: dict[str, QLineEdit] = {}
        for rule, text in _LIMITS.items():
            box = QLineEdit()
            box.setPlaceholderText("No limit")
            box.textEdited.connect(self._edited)
            self.limits[rule] = box
            self._add_row(rule, text, box)
        self.warn_if_zero = QCheckBox("Warn when the value is 0")
        self.warn_if_zero.toggled.connect(self._edited)
        self._add_row("warn_if_zero", "Warning", self.warn_if_zero)
        self.file_types = QLineEdit()
        self.file_types.setPlaceholderText("Every type, or .pdf, .docx")
        self.file_types.textEdited.connect(self._edited)
        self._add_row("file_types", "File types", self.file_types)

        self.names = QLineEdit()
        self.names.setPlaceholderText("Separate them with commas")
        self.names.textEdited.connect(self._edited)
        names_help = label(
            "Columns with the field's own name, or one of these, are matched automatically.",
            "muted",
            wrap=True,
        )
        self._add_row("names", "Column names", _stack(self.names, names_help))
        self._grid.setRowStretch(self._grid.rowCount(), 1)

    def _options_editor(self) -> QWidget:
        self.options_mode = ComboBox()
        self.options_mode.setAccessibleName("Options depend on")
        self.options_mode.activated.connect(self._layout_changed)
        self.parent_value = ComboBox()
        self.parent_value.setAccessibleName("Options for")
        self.parent_value.activated.connect(self._show_options)
        self.options = QPlainTextEdit()
        self.options.setAccessibleName("Options, one per line")
        self.options.setPlaceholderText("One option per line")
        self.options.setTabChangesFocus(True)
        self.options.setFixedHeight(150)
        self.options.textChanged.connect(self._options_edited)
        self.options_help = label(
            "Without a list, every value is accepted for now. The agent will compare it with the "
            "real form, from Phase 4.",
            "muted",
            wrap=True,
        )
        self.allow_custom = QCheckBox("Also accept values that are not in the list")
        self.allow_custom.toggled.connect(self._edited)
        self.remembered = QVBoxLayout()
        self.remembered.setSpacing(6)
        holder = _stack(
            self.options_mode,
            self.parent_value,
            self.options,
            self.options_help,
            self.allow_custom,
        )
        layout = holder.layout()
        if isinstance(layout, QVBoxLayout):
            layout.addLayout(self.remembered)
        return holder

    def _add_row(self, key: str, text: str, control: QWidget) -> None:
        name = label(text, "strong", wrap=True)
        name.setBuddy(control)
        if not control.accessibleName():
            control.setAccessibleName(text)
        row = self._grid.rowCount()
        self._grid.addWidget(name, row, 0, Qt.AlignmentFlag.AlignTop)
        self._grid.addWidget(control, row, 1)
        self._rows[key] = (name, control)

    # --- Loading ----------------------------------------------------------

    def load(
        self,
        field: ListingField,
        others: Sequence[ListingField],
        remembered: Sequence[RememberedMatch],
    ) -> None:
        self._loading = True
        self._field, self._others = field, list(others)
        self.problem = ""
        self.name.setText(field.label)
        self.type.setCurrentIndex(self.type.findData(field.type))
        need = SOMETIMES if field.required_when else ALWAYS if field.required else OPTIONAL
        self.required.setCurrentIndex(need)
        self.shown.setCurrentIndex(1 if field.show_when else 0)
        parents = [item for item in others if item.info.can_be_fixed]
        self.required_when.load(field.required_when, parents)
        self.show_when.load(field.show_when, parents)

        self.options_mode.clear()
        self.options_mode.addItem("The same for every product", None)
        for item in others:
            if item.all_options():
                self.options_mode.addItem(f"Depends on {item.label}", item.id)
        if field.options_by:
            position = self.options_mode.findData(field.options_by.field)
            self.options_mode.setCurrentIndex(max(position, 0))
        self._options_by = dict(field.options_by.options) if field.options_by else {}
        self._list_parent_values()
        self._show_options()
        self.allow_custom.setChecked(field.allow_custom)
        self.show_remembered(remembered)

        for rule, box in self.limits.items():
            value = getattr(field.rules, rule)
            box.setText("" if value is None else str(value))
        self.warn_if_zero.setChecked(field.rules.warn_if_zero)
        self.file_types.setText(", ".join(field.rules.file_types))
        self.names.setText(", ".join(field.names))
        self.names.setCursorPosition(0)  # show the beginning of a long list
        self._show_rows()
        self.default.set_text(field.default)
        self._loading = False

    def show_remembered(self, remembered: Sequence[RememberedMatch]) -> None:
        clear_layout(self.remembered)
        if remembered:
            self.remembered.addWidget(label("Values with the same meaning", "strong"))
        for match in remembered:
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label(f"“{match.shown_value}” means {match.option}", wrap=True), 1)
            button = QPushButton("Forget")
            button.setAccessibleName(f"Forget {match.shown_value}")
            button.clicked.connect(lambda _=False, key=match.key: self._forget(key))
            row.addWidget(button)
            self.remembered.addLayout(row)

    def _forget(self, key: MatchKey) -> None:
        self.forget_requested.emit(key)

    # --- Reacting to edits ------------------------------------------------

    def _kind(self) -> FieldType:
        return FieldType(self.type.currentData())

    def _type_chosen(self) -> None:
        self._show_rows()
        self._edited()

    def _layout_changed(self) -> None:
        self._list_parent_values()
        self._show_options()
        self._show_rows()
        self._edited()

    def _show_rows(self) -> None:
        """Show only the settings that make sense for this type."""
        info = TYPES[self._kind()]
        is_title = self._field is not None and self._field.id == TITLE_ID
        self.type.setEnabled(not is_title)
        self.shown.setEnabled(not is_title)
        self.type_help.setText(info.description + ".")
        self.required_when.setVisible(self.required.currentIndex() == SOMETIMES)
        self.show_when.setVisible(self.shown.currentIndex() == 1)
        depends = self.options_mode.currentData() is not None
        self.options_mode.setVisible(self.options_mode.count() > 1)
        self.parent_value.setVisible(depends)
        visible = {
            "options": info.has_options,
            "default": info.can_be_fixed,
            **{rule: rule in info.rules for rule in Rules.model_fields},
        }
        for key, shown in visible.items():
            for widget in self._rows[key]:
                widget.setVisible(shown)
        self._refresh_default()

    def _refresh_default(self) -> None:
        if field := self.value():
            self.default.set_options(field.all_options(), allow_custom=field.allow_custom)

    def _list_parent_values(self) -> None:
        """The options of the parent field, plus old ones that still have a list here."""
        parent_id = self.options_mode.currentData()
        parent = next((item for item in self._others if item.id == parent_id), None)
        current = self.parent_value.currentData()
        self.parent_value.clear()
        if parent is None:
            return
        options = parent.all_options()
        for option in options:
            self.parent_value.addItem(f"When {parent.label} is {option}", option)
        for old in self._options_by:
            if old not in options:
                self.parent_value.addItem(f"When {parent.label} is {old} (no longer exists)", old)
        self.parent_value.setCurrentIndex(max(self.parent_value.findData(current), 0))

    def _show_options(self) -> None:
        depends = self.options_mode.currentData() is not None
        current: tuple[str, ...] = self._field.options if self._field else ()
        if depends:
            current = self._options_by.get(self.parent_value.currentData(), ())
        self.options.blockSignals(True)
        self.options.setPlainText("\n".join(current))
        self.options.blockSignals(False)
        self.options_help.setVisible(not current)

    def _options_edited(self) -> None:
        lines = (" ".join(line.split()) for line in self.options.toPlainText().splitlines())
        options = tuple(line for line in lines if line)
        self.options_help.setVisible(not options)
        if self.options_mode.currentData() is not None:
            if options:
                self._options_by[self.parent_value.currentData()] = options
            else:
                self._options_by.pop(self.parent_value.currentData(), None)
        elif self._field:
            self._field = self._field.model_copy(update={"options": options})
        self._refresh_default()
        self._edited()

    def _edited(self) -> None:
        if not self._loading:
            self.changed.emit()

    # --- Reading the result -----------------------------------------------

    def value(self) -> ListingField | None:
        """The field as it is on screen. Sets `problem` if a limit is not a number."""
        if self._field is None:
            return None
        self.problem = ""
        info = TYPES[self._kind()]
        depends_on = self.options_mode.currentData() if info.has_options else None
        need = self.required.currentIndex()
        return self._field.model_copy(
            update={
                "label": " ".join(self.name.text().split()),
                "type": self._kind(),
                "required": need == ALWAYS,
                "required_when": self.required_when.condition() if need == SOMETIMES else None,
                "show_when": (
                    self.show_when.condition() if self.shown.currentIndex() == 1 else None
                ),
                "options_by": (
                    DependentOptions(field=depends_on, options=dict(self._options_by))
                    if depends_on
                    else None
                ),
                "allow_custom": self.allow_custom.isChecked(),
                "default": self.default.text() if info.can_be_fixed else "",
                "rules": self._rules(info.rules),
                "names": _split(self.names.text()),
            }
        )

    def _rules(self, wanted: tuple[str, ...]) -> Rules:
        values: dict[str, object] = {}
        for rule, box in self.limits.items():
            if rule in wanted and (text := box.text().strip()):
                try:
                    is_amount = rule in ("minimum", "maximum")
                    number = Decimal(text) if is_amount else int(text)
                    if not is_amount and number < 1:
                        raise ValueError
                    values[rule] = number
                except (ValueError, InvalidOperation):
                    self.problem = f"“{_LIMITS[rule]}” is not a number that can be used: “{text}”."
        if "warn_if_zero" in wanted:
            values["warn_if_zero"] = self.warn_if_zero.isChecked()
        if "file_types" in wanted:
            kinds = _split(self.file_types.text().lower())
            values["file_types"] = tuple(k if k.startswith(".") else f".{k}" for k in kinds)
        return Rules.model_validate(values)


def _split(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in text.split(",") if part.strip())


def _stack(*widgets: QWidget) -> QWidget:
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    for widget in widgets:
        layout.addWidget(widget)
    holder.setFocusProxy(widgets[0])
    return holder
