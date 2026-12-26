"""Edits "only when Category is Shoes"."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QWidget

from app.schemas.listing_schema import Condition, ListingField
from app.ui.widgets import ComboBox, MultiChoice, label


class ConditionEditor(QWidget):
    changed = Signal()

    def __init__(self, name: str) -> None:
        super().__init__()
        self._fields: dict[str, ListingField] = {}
        self.parent_field = ComboBox()
        self.parent_field.setAccessibleName(f"{name}: field")
        self.parent_field.activated.connect(self._parent_chosen)
        self.options = MultiChoice(f"{name}: values", "any value", "values")
        self.options.changed.connect(self.changed)
        self.text = QLineEdit()
        self.text.setAccessibleName(f"{name}: values")
        self.text.setPlaceholderText("any value, or a, b, c")
        self.text.textEdited.connect(self.changed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.parent_field, 1)
        layout.addWidget(label("is"))
        layout.addWidget(self.options, 1)
        layout.addWidget(self.text, 1)

    def load(self, condition: Condition | None, others: Sequence[ListingField]) -> None:
        """`others` are the fields that this one may depend on."""
        self._fields = {field.id: field for field in others}
        self.parent_field.clear()
        for field in others:
            self.parent_field.addItem(field.label, field.id)
        if condition:
            self.parent_field.setCurrentIndex(self.parent_field.findData(condition.field))
        self._show_values(condition.values if condition else ())

    def _parent_chosen(self) -> None:
        self._show_values(())
        self.changed.emit()

    def _show_values(self, values: tuple[str, ...]) -> None:
        parent = self._fields.get(self.parent_field.currentData())
        options = parent.all_options() if parent else ()
        # Values that are no longer an option stay visible, so that they can be removed.
        gone = [value for value in values if value not in options]
        self.options.set_choices([*options, *gone] if options else [], values)
        self.text.setText(", ".join(values))
        self.options.setVisible(bool(options))
        self.text.setVisible(not options)

    def condition(self) -> Condition | None:
        field_id = self.parent_field.currentData()
        if field_id is None:
            return None
        parent = self._fields[field_id]
        if parent.all_options():
            return Condition(field=field_id, values=self.options.checked())
        values = (part.strip() for part in self.text.text().split(","))
        return Condition(field=field_id, values=tuple(value for value in values if value))
