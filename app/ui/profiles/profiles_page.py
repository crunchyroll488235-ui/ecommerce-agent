"""The Listing Profiles screen: create profiles and edit their fields.

Edits stay a draft until the user saves, because a half-finished change (such as
an option that another field still depends on) must never reach an import.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from app.schemas.dropdown_mapper import MatchKey
from app.schemas.field_values import profile_problems
from app.schemas.listing_schema import TITLE_ID, ListingField, ListingProfile, new_field_id
from app.services.profile_service import ProfileError, ProfileService, StoredProfile
from app.ui import icons
from app.ui.profiles.field_editor import FieldEditor
from app.ui.theme import Tokens
from app.ui.widgets import ComboBox, Page, label, make_table, set_style

Index = QModelIndex | QPersistentModelIndex

COLUMNS = ("Field", "Type", "Needed")


class FieldsModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.fields: list[ListingField] = []

    def set_fields(self, fields: list[ListingField]) -> None:
        self.beginResetModel()
        self.fields = fields
        self.endResetModel()

    def replace(self, row: int, field: ListingField) -> None:
        self.fields[row] = field
        self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1))

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.fields)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        field = self.fields[index.row()]
        depends = field.required_when or field.show_when
        need = "Sometimes" if depends else "Always" if field.required else ""
        return (field.label or "No name", field.info.label, need)[index.column()]


class ProfilesPage(Page):
    changed = Signal()  # a profile was saved or deleted

    def __init__(self, service: ProfileService) -> None:
        super().__init__("Listing Profiles", scrolls=False)
        self._service = service
        self._stored: StoredProfile = service.for_next_import()
        self._name = self._stored.profile.name

        self.profile = ComboBox()
        self.profile.setAccessibleName("Profile")
        self.profile.setMinimumWidth(220)
        self.profile.activated.connect(self._profile_chosen)
        self.copy_button = QPushButton("New from this")
        self.copy_button.setToolTip("Make a copy of this profile and edit the copy")
        self.copy_button.clicked.connect(self._copy)
        self.rename_button = QPushButton("Rename")
        self.rename_button.clicked.connect(self._rename)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self._delete)
        for widget in (self.profile, self.copy_button, self.rename_button, self.delete_button):
            self.header.addWidget(widget)

        self.body.addWidget(
            label(
                "A profile lists the fields of a listing form. The profiles that came with the app "
                "are examples to edit, not the rules of a marketplace.",
                "muted",
                wrap=True,
            )
        )
        columns = QHBoxLayout()
        columns.setSpacing(16)
        columns.addWidget(self._fields_side(), 2)
        columns.addWidget(self._editor_side(), 3)
        self.body.addLayout(columns, 1)
        self.body.addWidget(self._footer())
        self._show(self._stored)

    def _fields_side(self) -> QWidget:
        side = QWidget()
        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.model = FieldsModel()
        self.table = make_table(self.model, "Fields")
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 126)
        self.table.setColumnWidth(2, 104)
        self.table.selectionModel().selectionChanged.connect(self._field_selected)
        layout.addWidget(self.table, 1)
        self.add_button = QPushButton("Add field")
        self.add_button.clicked.connect(self._add_field)
        self.up_button, self.down_button = QPushButton(), QPushButton()
        for button, name, step in (
            (self.up_button, "Move up", -1),
            (self.down_button, "Move down", 1),
        ):
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.clicked.connect(lambda _=False, by=step: self._move(by))
        self.remove_button = QPushButton("Remove field")
        self.remove_button.clicked.connect(self._remove_field)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        for button in (self.add_button, self.up_button, self.down_button, self.remove_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        return side

    def _editor_side(self) -> QWidget:
        self.editor = FieldEditor()
        self.editor.changed.connect(self._field_edited)
        self.editor.forget_requested.connect(self._forget)
        card = QFrame()
        card.setObjectName("card")
        inside = QVBoxLayout(card)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.addWidget(self.editor)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.setWidget(card)
        return area

    def _footer(self) -> QWidget:
        footer = QWidget()
        row = QHBoxLayout(footer)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.message = label(role="muted", wrap=True)
        self.discard_button = QPushButton("Discard changes")
        self.discard_button.clicked.connect(lambda: self._show(self._stored))
        self.save_button = QPushButton("Save changes")
        self.save_button.setProperty("role", "primary")
        self.save_button.clicked.connect(self.save)
        row.addWidget(self.message, 1)
        row.addWidget(self.discard_button)
        row.addWidget(self.save_button)
        return footer

    # --- The draft --------------------------------------------------------

    def _show(self, stored: StoredProfile, message: str = "", row: int = 0) -> None:
        """Start a fresh draft of a profile."""
        self._stored = stored
        self._name = stored.profile.name
        self.profile.clear()
        for item in self._service.all():
            self.profile.addItem(item.profile.name, item.id)
        self.profile.setCurrentIndex(self.profile.findData(stored.id))
        self.model.set_fields(list(stored.profile.fields))
        self.table.selectRow(row)
        self._update(message)

    def reload(self) -> None:
        """Profiles were changed somewhere else, for example by loading a file."""
        current = self._service.get(self._stored.id)
        self._show(current or self._service.for_next_import())
        self.changed.emit()

    @property
    def is_dirty(self) -> bool:
        saved = self._stored.profile
        return self._name != saved.name or tuple(self.model.fields) != saved.fields

    def _problems(self) -> list[str]:
        found = profile_problems(self._name, self.model.fields)
        return [self.editor.problem, *found] if self.editor.problem else found

    def _update(self, message: str = "") -> None:
        problems, dirty = self._problems(), self.is_dirty
        self.save_button.setEnabled(dirty and not problems)
        self.discard_button.setEnabled(dirty or bool(self.editor.problem))
        text = problems[0] if problems else "There are unsaved changes." if dirty else message
        if len(problems) > 1:
            text += f" (+{len(problems) - 1} more)"
        self.message.setText(text)
        set_style(self.message, "role", "problem" if problems else "muted")
        row = self._row()
        self.up_button.setEnabled(row > 0)
        self.down_button.setEnabled(0 <= row < len(self.model.fields) - 1)
        self.remove_button.setEnabled(row >= 0 and self.model.fields[row].id != TITLE_ID)

    def save(self) -> bool:
        try:
            profile = ListingProfile(name=self._name, fields=tuple(self.model.fields))
            stored = StoredProfile(self._stored.id, profile)
            self._service.save(stored)
        except (ProfileError, ValueError) as error:
            QMessageBox.warning(self, "Profile not saved", str(error))
            return False
        self._show(stored, "Saved.", self._row())
        self.changed.emit()
        return True

    def may_leave(self) -> bool:
        """Ask what to do with unsaved changes. False means: stay here."""
        if not self.is_dirty:
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self,
            "Save the profile?",
            f"“{self._name}” has unsaved changes.",
            buttons.Save | buttons.Discard | buttons.Cancel,
            buttons.Save,
        )
        if answer == buttons.Save:
            return self.save()
        if answer == buttons.Discard:
            self._show(self._stored)
            return True
        return False

    # --- Profiles ---------------------------------------------------------

    def _profile_chosen(self) -> None:
        chosen = self.profile.currentData()
        if chosen == self._stored.id:
            return
        stored = self._service.get(chosen) if self.may_leave() else None
        self._show_or_stay(stored)

    def _show_or_stay(self, stored: StoredProfile | None) -> None:
        if stored:
            self._show(stored)
        else:
            self.profile.setCurrentIndex(self.profile.findData(self._stored.id))

    def _copy(self) -> None:
        if not self.may_leave():
            return
        name = self._ask_name("New profile", f"{self._name} copy")
        if not name:
            return
        try:
            stored = self._service.copy(self._stored, name)
        except ProfileError as error:
            QMessageBox.warning(self, "Profile not created", str(error))
            return
        self._show(stored, "Created. Edit its fields, then save.")
        self.changed.emit()

    def _rename(self) -> None:
        if name := self._ask_name("Rename profile", self._name):
            self._name = name
            self.profile.setItemText(self.profile.currentIndex(), name)
            self._update()

    def _delete(self) -> None:
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        answer = QMessageBox.question(
            self,
            "Delete profile",
            f"Delete “{self._stored.profile.name}”, with its remembered values and saved "
            "matches? Products you already imported are kept.",
            yes | cancel,
            cancel,
        )
        if answer != yes:
            return
        try:
            self._service.delete(self._stored.id)
        except ProfileError as error:
            QMessageBox.warning(self, "Profile not deleted", str(error))
            return
        self._show(self._service.for_next_import(), "The profile was deleted.")
        self.changed.emit()

    def _ask_name(self, title: str, suggestion: str) -> str:
        name, accepted = QInputDialog.getText(self, title, "Name", text=suggestion)
        return " ".join(name.split()) if accepted else ""

    # --- Fields -----------------------------------------------------------

    def _row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _field_selected(self) -> None:
        row = self._row()
        self.editor.setVisible(row >= 0)
        if row >= 0:
            field = self.model.fields[row]
            others = [item for item in self.model.fields if item.id != field.id]
            remembered = self._service.remembered(self._stored.id, field.id)
            self.editor.load(field, others, remembered)
        self._update()

    def _field_edited(self) -> None:
        row, field = self._row(), self.editor.value()
        if row >= 0 and field:
            self.model.replace(row, field)
        self._update()

    def _add_field(self) -> None:
        name = self._ask_name("Add field", "")
        if not name:
            return
        used = [field.id for field in self.model.fields]
        field = ListingField(id=new_field_id(name, used), label=name)
        self.model.set_fields([*self.model.fields, field])
        self.table.selectRow(len(self.model.fields) - 1)
        self.table.scrollToBottom()

    def _remove_field(self) -> None:
        row = self._row()
        field = self.model.fields[row]
        children = [item.label for item in self.model.fields if field.id in item.parents]
        if children:
            QMessageBox.information(
                self,
                "Field is in use",
                f"“{', '.join(children)}” depends on “{field.label}”. Change that first.",
            )
            return
        fields = [item for item in self.model.fields if item.id != field.id]
        self.model.set_fields(fields)
        self.table.selectRow(min(row, len(fields) - 1))

    def _move(self, by: int) -> None:
        row, fields = self._row(), list(self.model.fields)
        fields.insert(row + by, fields.pop(row))
        self.model.set_fields(fields)
        self.table.selectRow(row + by)

    def _forget(self, key: MatchKey) -> None:
        self._service.forget(self._stored.id, key)
        self.editor.show_remembered(self._service.remembered(self._stored.id, key.field_id))

    def showEvent(self, event: QShowEvent) -> None:
        """An import may have added remembered values since this screen was last shown."""
        super().showEvent(event)
        row = self._row()
        if row >= 0:
            field_id = self.model.fields[row].id
            self.editor.show_remembered(self._service.remembered(self._stored.id, field_id))

    def apply_tokens(self, tokens: Tokens) -> None:
        self.up_button.setIcon(icons.icon("arrow-up", tokens.text))
        self.down_button.setIcon(icons.icon("arrow-down", tokens.text))
