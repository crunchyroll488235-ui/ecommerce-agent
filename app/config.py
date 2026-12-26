"""Names and file locations used across the app."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

APP_NAME = "Listing Agent"

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"


@dataclass(frozen=True)
class AppPaths:
    """Every place the app writes to. All of them sit under one root folder."""

    root: Path

    @property
    def database(self) -> Path:
        return self.root / "listing-agent.db"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def lock_file(self) -> Path:
        return self.root / "app.lock"

    def create(self) -> None:
        """Make the folders. Raises OSError if the location cannot be written to."""
        for folder in (self.root, self.backups, self.logs):
            folder.mkdir(parents=True, exist_ok=True)
