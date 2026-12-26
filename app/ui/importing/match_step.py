"""Step 2: choose a listing profile, and match spreadsheet columns to its fields."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.data.column_mapper import FieldSource, Mapping, Suggestion
from app.data.table import Table
from app.database.models import SavedMapping
from app.schemas.listing_schema import ListingField, ListingProfile
from app.services.profile_service import StoredProfile
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import (
    Card,
    ComboBox,
    IconLabel,
    MultiChoice,
    ValueInput,
    clear_layout,
    label,
    set_style,
)
from app.utils.text import any_of

_SAME_VALUE = object()


class SourcePicker(QWidget):
    """Chooses where one listing field gets its value."""

    changed = Signal()

    def __init__(self, field: ListingField, columns: tuple[str, ...]) -> None:
        super().__init__()
        self.field = field
        self._columns = columns
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        if field.info.takes_many_columns:
            self.several = MultiChoice(f"Columns for {field.label}", "Not matched", "columns")
            self.several.set_choices(columns)
            self.several.changed.connect(self.changed)
            layout.addWidget(self.several)
            return
        self.choice = ComboBox()
        self.choice.setAccessibleName(f"Column for {field.label}")
        self.choice.addItem("Not matched", None)
        for name in columns:
            self.choice.addItem(name, name)
        self.choice.insertSeparator(self.choice.count())
        self.choice.addItem("Same value for every product…", _SAME_VALUE)
        self.choice.activated.connect(self._chosen)
        name = f"{field.label} for every product"
        self.value = ValueInput(name, name)
        self.value.set_options(field.all_options(), allow_custom=field.allow_custom)
        self.value.changed.connect(self.changed)
        self.value.hide()
        layout.addWidget(self.choice)
        layout.addWidget(self.value)

    def _chosen(self) -> None:
        same = self.choice.currentData() is _SAME_VALUE
        self.value.setVisible(same)
        if same:
            self.value.setFocus()
        self.changed.emit()

    def source(self) -> FieldSource:
        if self.field.info.takes_many_columns:
            return FieldSource(columns=self.several.checked())
        data = self.choice.currentData()
        if data is _SAME_VALUE:
            return FieldSource(fixed=self.value.text())
        return FieldSource(columns=(data,)) if data is not None else FieldSource()

    def set_source(self, source: FieldSource) -> None:
        """Show a source without announcing it as a change by the user."""
        if self.field.info.takes_many_columns:
            self.several.set_choices(self._columns, source.columns)
            return
        same = source.fixed is not None and not source.columns
        self.value.set_text(source.fixed or "")
        self.value.setVisible(same)
        position = 0
        if same:
            position = self.choice.count() - 1
        elif source.columns and source.columns[0] in self._columns:
            position = self._columns.index(source.columns[0]) + 1
        self.choice.setCurrentIndex(position)


def _example_label() -> QLabel:
    """Wraps long text, and never makes the page wider than the window."""
    example = label(role="muted", wrap=True)
    policy = example.sizePolicy()
    policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
    example.setSizePolicy(policy)
    return example


class MatchStep(QWidget):
    changed = Signal()
    profile_chosen = Signal(str)  # profile id
    saved_chosen = Signal(object)  # SavedMapping
    save_requested = Signal(str)
    delete_requested = Signal(object)  # SavedMapping

    def __init__(self) -> None:
        super().__init__()
        self._table: Table | None = None
        self._fields: tuple[ListingField, ...] = ()
        self._tokens = LIGHT
        self._saved: list[SavedMapping] = []
        self.touched: set[str] = set()  # fields the user changed by hand
        self.pickers: dict[str, SourcePicker] = {}
        self.notes: dict[str, QLabel] = {}
        self._examples: dict[str, QLabel] = {}
        self._note_icons: dict[str, IconLabel] = {}

        content = QWidget()
        content.setObjectName("pageBody")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(16)
        layout.addWidget(self._setup_card())
        layout.addWidget(self._fields_card())
        layout.addStretch(1)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)

    def _setup_card(self) -> Card:
        card = Card("Listing profile")
        self.profile = ComboBox()
        self.profile.setAccessibleName("Listing profile")
        self.profile.setMinimumWidth(240)
        self.profile.activated.connect(lambda: self.profile_chosen.emit(self.profile.currentData()))
        card.header.addWidget(self.profile)
        card.body.addWidget(
            label(
                "The profile decides which fields a listing has. Edit it under Listing Profiles.",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.saved = ComboBox()
        self.saved.setAccessibleName("Saved matches")
        self.saved.setMinimumWidth(240)
        self.saved.activated.connect(self._saved_activated)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self._confirm_delete)
        self.save_button = QPushButton("Save this match")
        self.save_button.clicked.connect(self._ask_name)
        row.addWidget(label("Saved matches", "strong"), 1)
        for widget in (self.saved, self.delete_button, self.save_button):
            row.addWidget(widget)
        card.body.addLayout(row)
        self.saved_note = label(role="muted", wrap=True)
        card.body.addWidget(self.saved_note)
        return card

    def _fields_card(self) -> Card:
        card = Card("Listing fields")
        card.body.addWidget(
            label(
                "Choose the column that holds each value. Check the example next to it.",
                "muted",
                wrap=True,
            )
        )
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(16)
        self._grid.setVerticalSpacing(12)
        self._grid.setColumnMinimumWidth(0, 130)
        self._grid.setColumnMinimumWidth(1, 260)
        self._grid.setColumnStretch(2, 1)
        card.body.addLayout(self._grid)
        self.unused = label(role="muted", wrap=True)
        card.body.addWidget(self.unused)
        return card

    # --- Showing a file ---------------------------------------------------

    def show_table(
        self, table: Table, profile: ListingProfile, suggestions: dict[str, Suggestion]
    ) -> None:
        self._table = table
        self._fields = profile.fields
        clear_layout(self._grid)
        top = Qt.AlignmentFlag.AlignTop
        labels = {field.id: field.label for field in self._fields}
        for store in (self.pickers, self.notes, self._examples, self._note_icons):
            store.clear()
        for number, field in enumerate(self._fields):
            name = QVBoxLayout()
            name.setSpacing(0)
            texts = [label(field.label, "strong", wrap=True)]
            if need := _describe_need(field, labels):
                texts.append(label(need, "muted", wrap=True))
            for text in texts:
                text.setFixedWidth(150)
                name.addWidget(text)
            picker = SourcePicker(field, table.columns)
            picker.changed.connect(lambda chosen=field: self._user_changed(chosen))
            self.pickers[field.id] = picker
            self._examples[field.id] = _example_label()
            self._note_icons[field.id] = IconLabel(16)
            self.notes[field.id] = label(role="muted", wrap=True)
            note = QHBoxLayout()
            note.setSpacing(6)
            note.addWidget(self._note_icons[field.id], 0, top)
            note.addWidget(self.notes[field.id], 1)
            details = QVBoxLayout()
            details.setSpacing(2)
            details.addWidget(self._examples[field.id])
            details.addLayout(note)
            self._grid.addLayout(name, number, 0, top)
            self._grid.addWidget(picker, number, 1, top)
            self._grid.addLayout(details, number, 2, top)
        self.show_suggestions(suggestions)

    def show_suggestions(self, suggestions: dict[str, Suggestion]) -> None:
        self.touched.clear()
        for field in self._fields:
            suggestion = suggestions.get(field.id)
            self.pickers[field.id].set_source(suggestion.source if suggestion else FieldSource())
            if suggestion is None:
                self._set_note(field.id, "")
            elif suggestion.certain:
                self._set_note(field.id, suggestion.reason)
            else:
                self._set_note(field.id, f"Please check. {suggestion.reason}.", warn=True)
            self._show_example(field)
        self._show_unused()

    def show_profiles(self, profiles: list[StoredProfile], current: str) -> None:
        self.profile.clear()
        for stored in profiles:
            self.profile.addItem(stored.profile.name, stored.id)
        self.profile.setCurrentIndex(self.profile.findData(current))

    def mapping(self) -> Mapping:
        return {
            field_id: source
            for field_id, picker in self.pickers.items()
            if not (source := picker.source()).is_empty
        }

    def missing_fields(self) -> list[str]:
        mapping = self.mapping()
        return [
            field.label
            for field in self._fields
            if field.required and not field.default and not field.show_when
            if field.id not in mapping
        ]

    def _user_changed(self, field: ListingField) -> None:
        self.touched.add(field.id)
        self._set_note(field.id, "")
        self._show_example(field)
        self._show_unused()
        self.changed.emit()

    def _show_example(self, field: ListingField) -> None:
        source = self.pickers[field.id].source()
        parts = []
        if self._table and source.columns:
            position = self._table.columns.index(source.columns[0])
            values = (row.values[position] for row in self._table.rows)
            first = next((value for value in values if value.strip()), "")
            if short := " ".join(first[:200].split()):
                parts.append(f"Example: {short[:70]}{'…' if len(short) > 70 else ''}")
            if empty := self._table.empty_cells[position]:
                filled = f", filled with “{field.default}”" if field.default else ""
                parts.append(f"{empty:,} empty{filled}")
        elif source.is_empty:
            parts.append(f"Uses the default: {field.default}" if field.default else field.hint)
        text = "  ·  ".join(filter(None, parts))
        self._examples[field.id].setText(text)
        self._examples[field.id].setVisible(bool(text))

    def _set_note(self, field_id: str, text: str, *, warn: bool = False) -> None:
        note, icon = self.notes[field_id], self._note_icons[field_id]
        note.setText(text)
        note.setVisible(bool(text))
        set_style(note, "role", "warning" if warn else "muted")
        icon.setVisible(bool(text))
        icon.setProperty("warn", warn)
        self._draw_note_icon(icon)

    def _draw_note_icon(self, icon: IconLabel) -> None:
        if icon.property("warn"):
            icon.show_icon("triangle-alert", self._tokens.warning)
        else:
            icon.show_icon("circle-check", self._tokens.ok)

    def _show_unused(self) -> None:
        if self._table is None:
            return
        used = {name for source in self.mapping().values() for name in source.columns}
        unused = [name for name in self._table.columns if name not in used]
        self.unused.setText(
            f"Not used here: {', '.join(unused)}. These values are still kept with each product. "
            "To list them, choose another profile or add fields to this one."
            if unused
            else "Every column is used."
        )

    # --- Saved matches ----------------------------------------------------

    def show_saved(
        self, saved: list[SavedMapping], current: SavedMapping | None, note: str
    ) -> None:
        self._saved = saved
        self.saved.clear()
        self.saved.addItem("Choose a saved match" if saved else "None saved yet")
        for item in saved:
            self.saved.addItem(item.name)
        position = next((n for n, i in enumerate(saved, 1) if current and i.id == current.id), 0)
        self.saved.setCurrentIndex(position)
        self.saved.setEnabled(bool(saved))
        self.delete_button.setEnabled(position > 0)
        self.saved_note.setText(note or "Save a match to reuse it for files with the same columns.")

    def _selected(self) -> SavedMapping | None:
        position = self.saved.currentIndex()
        return self._saved[position - 1] if position > 0 else None

    def _saved_activated(self) -> None:
        chosen = self._selected()
        self.delete_button.setEnabled(chosen is not None)
        if chosen:
            self.saved_chosen.emit(chosen)

    def _ask_name(self) -> None:
        selected = self._selected()
        name, accepted = QInputDialog.getText(
            self, "Save this match", "Name", text=selected.name if selected else ""
        )
        name = name.strip()
        if not accepted or not name:
            return
        if any(item.name.casefold() == name.casefold() for item in self._saved):
            yes = QMessageBox.StandardButton.Yes
            answer = QMessageBox.question(
                self, "Replace saved match", f"Replace the saved match “{name}” with this one?"
            )
            if answer != yes:
                return
        self.save_requested.emit(name)

    def _confirm_delete(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        answer = QMessageBox.question(
            self, "Delete saved match", f"Delete the saved match “{selected.name}”?"
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_requested.emit(selected)

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        for icon in self._note_icons.values():
            self._draw_note_icon(icon)


def _describe_need(field: ListingField, labels: dict[str, str]) -> str:
    condition = field.show_when or field.required_when
    if field.required and field.show_when is None:
        return "Required"
    if condition is None:
        return ""
    word = "Only" if field.show_when else "Required"
    values = any_of(condition.values) if condition.values else "filled in"
    return f"{word} if {labels[condition.field]} is {values}"
