"""The list of screens. The sidebar and the main window are both built from it."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Screen:
    id: str
    title: str
    icon: str
    keys: str


SCREENS: tuple[Screen, ...] = (
    Screen("dashboard", "Dashboard", "layout-dashboard", "Ctrl+1"),
    Screen("new_session", "New Listing Session", "list-plus", "Ctrl+2"),
    Screen("workspace", "Live Agent Workspace", "monitor-play", "Ctrl+3"),
    Screen("products", "Product Library", "package", "Ctrl+4"),
    Screen("profiles", "Listing Profiles", "clipboard-list", "Ctrl+5"),
    Screen("marketplaces", "Marketplace Settings", "store", "Ctrl+6"),
    Screen("history", "Automation History", "history", "Ctrl+7"),
    Screen("logs", "Logs and Diagnostics", "scroll-text", "Ctrl+8"),
    Screen("settings", "Settings", "settings", "Ctrl+9"),
    Screen("help", "Help", "circle-question-mark", "F1"),
)
