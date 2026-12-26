"""Marketplace Settings: what the agent needs before it may work on a real marketplace.

There are three steps, and the user does all of them. Nothing here signs in, and nothing
is stored except the address of the listing form and a sentence from the page.
"""

from __future__ import annotations

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QWidget

from app.services.session_service import form_address
from app.services.settings_service import AppSettings, SettingsService
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import Card, IconLabel, Page, label, limited, set_style

SELLER_CENTER = "https://seller-us.tiktok.com/"
RULES = (
    ("Seller terms", f"{SELLER_CENTER}university/essay?knowledge_id=1331308753078058&lang=en"),
    ("General terms", "https://www.tiktok.com/legal/page/us/terms-of-service/en"),
)


class MarketplacePage(Page):
    open_seller_center = Signal(str)
    address_wanted = Signal()  # the main window answers with `use_address`

    def __init__(self, settings: SettingsService) -> None:
        super().__init__("Marketplace Settings")
        self._settings = settings
        self._tokens = LIGHT
        column = QWidget()
        cards = QVBoxLayout(column)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(16)
        for card in (self._overview(), self._rules(), self._form(), self._message()):
            cards.addWidget(card)
        self.body.addLayout(limited(column, 760))
        self.body.addStretch(1)
        self._show(settings.current)
        settings.subscribe(self._show)

    # --- Building ---------------------------------------------------------

    def _overview(self) -> Card:
        card = Card("TikTok Shop, United States")
        card.body.addWidget(
            label(
                "The agent fills in the “Add new product” page and saves a draft, after your "
                "approval. You look at each draft and submit it for review yourself. Practise "
                "with the copy of that page in the workspace first. It needs no setup.",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(10)
        self.state_icon = IconLabel(18)
        self.state = label(role="strong", wrap=True)
        row.addWidget(self.state_icon)
        row.addWidget(self.state, 1)
        card.body.addLayout(row)
        return card

    def _rules(self) -> Card:
        card = Card("1. TikTok's rules")
        card.body.addWidget(
            label(
                "The US seller terms do not forbid a tool like this one, but they do not clearly "
                "allow it either, and TikTok can suspend a shop. Please read them, or ask seller "
                "support for a written answer, before you use the agent with your shop.",
                wrap=True,
            )
        )
        links = QHBoxLayout()
        links.setSpacing(8)
        for name, address in RULES:
            button = QPushButton(name)
            button.setToolTip(address)
            button.clicked.connect(lambda _=False, to=address: QDesktopServices.openUrl(QUrl(to)))
            links.addWidget(button)
        links.addStretch(1)
        card.body.addLayout(links)
        self.rules_box = QCheckBox("I have read the rules and want to use the agent with my shop")
        self.rules_box.clicked.connect(lambda on: self._settings.update(tiktok_rules_read=on))
        card.body.addWidget(self.rules_box)
        return card

    def _form(self) -> Card:
        card = Card("2. Your listing form")
        card.body.addWidget(
            label(
                "Sign in to Seller Center in the workspace. The app never sees your password. "
                "Go to Products, Add products, Add new product. Then come back here.",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        visit = QPushButton("Open Seller Center in the workspace")
        visit.clicked.connect(lambda: self.open_seller_center.emit(SELLER_CENTER))
        self.use_button = QPushButton("Use the page that is open there")
        self.use_button.clicked.connect(self.address_wanted)
        row.addWidget(visit)
        row.addWidget(self.use_button)
        row.addStretch(1)
        card.body.addLayout(row)
        self.address = label(role="muted", wrap=True)
        card.body.addWidget(self.address)
        return card

    def _message(self) -> Card:
        card = Card("3. After saving a draft")
        card.body.addWidget(
            label(
                "Copy the message that TikTok shows after a draft is saved. Then the agent can "
                "check it. While this is empty, the agent asks you after every product.",
                wrap=True,
            )
        )
        self.message = QLineEdit()
        self.message.setAccessibleName("Message after a draft is saved")
        self.message.setPlaceholderText("Not known yet")
        self.message.editingFinished.connect(
            lambda: self._settings.update(tiktok_saved_message=self.message.text().strip())
        )
        card.body.addWidget(self.message)
        return card

    # --- Showing and changing ---------------------------------------------

    def use_address(self, address: str) -> None:
        """The page that is open in the workspace, or nothing if there is none."""
        try:
            self._settings.update(tiktok_form_address=form_address(address))
        except ValueError as problem:
            self._say(str(problem), "problem")

    def _show(self, current: AppSettings) -> None:
        self.rules_box.setChecked(current.tiktok_rules_read)
        address = current.tiktok_form_address
        self._say(f"The form is at {address}" if address else "No page chosen yet.", "muted")
        if self.message.text() != current.tiktok_saved_message:
            self.message.setText(current.tiktok_saved_message)
        left = [
            text
            for done, text in (
                (current.tiktok_rules_read, "read the rules (step 1)"),
                (bool(address), "choose the listing form (step 2)"),
            )
            if not done
        ]
        self.state.setText(f"Still to do: {' and '.join(left)}." if left else "Ready to use.")
        self._ready = not left
        self._show_icon()

    def _say(self, text: str, role: str) -> None:
        self.address.setText(text)
        set_style(self.address, "role", role)

    def _show_icon(self) -> None:
        name, colour = (
            ("circle-check", self._tokens.ok) if self._ready else ("clock", self._tokens.text_muted)
        )
        self.state_icon.show_icon(name, colour)

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self._show_icon()
