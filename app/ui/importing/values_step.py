"""Step 3: say which option an unknown dropdown value stands for."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget

from app.services.import_service import OpenValue
from app.ui.widgets import Card, ComboBox, clear_layout, label
from app.utils.text import counted


class ValuesStep(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.choices: dict[OpenValue, ComboBox] = {}
        self.suggestions: dict[OpenValue, QPushButton] = {}
        card = Card("Values that are not in the list")
        card.body.addWidget(
            label(
                "Your spreadsheet uses words that the profile does not know. Choose what each one "
                "means. The app remembers your choice for this profile. It never picks one itself.",
                "muted",
                wrap=True,
            )
        )
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(16)
        self._grid.setVerticalSpacing(14)
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnMinimumWidth(1, 240)
        self._grid.setColumnMinimumWidth(2, 150)
        card.body.addLayout(self._grid)

        content = QWidget()
        content.setObjectName("pageBody")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.addWidget(card)
        layout.addStretch(1)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)

    def show_values(self, values: list[OpenValue]) -> None:
        clear_layout(self._grid)
        self.choices.clear()
        self.suggestions.clear()
        for number, item in enumerate(values):
            where = f"{item.field.label}, {counted(item.products, 'product')}"
            if item.parent_value:
                where = f"{item.field.label} for {item.parent_value}, " + where.partition(", ")[2]
            text = QVBoxLayout()
            text.setSpacing(2)
            text.addWidget(label(f"“{item.value}”", "strong", wrap=True))
            text.addWidget(label(where, "muted", wrap=True))
            choice = ComboBox()
            choice.setAccessibleName(f"Option for {item.value}")
            choice.addItem("Leave open", None)
            for option in item.options:
                choice.addItem(option, option)
            self.choices[item] = choice
            self._grid.addLayout(text, number, 0)
            self._grid.addWidget(choice, number, 1)
            if item.suggestion:
                button = QPushButton(f"Use “{item.suggestion}”".replace("&", "&&"))
                button.setToolTip("The most similar option")
                button.clicked.connect(
                    lambda _=False, box=choice, option=item.suggestion: box.setCurrentIndex(
                        box.findData(option)
                    )
                )
                self.suggestions[item] = button
                self._grid.addWidget(button, number, 2)

    def chosen(self) -> dict[OpenValue, str]:
        return {
            item: option
            for item, choice in self.choices.items()
            if (option := choice.currentData()) is not None
        }
