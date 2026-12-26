"""Looks at a listing form and reports which fields the agent can find.

It scrolls, but never clicks and never types. So it is safe on a real page, and the first
thing to do there: it shows what works before anything is entered.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from app.automation.interaction_engine import Blocked, InteractionEngine, NeedsUser
from app.automation.session import SessionState, StateChanged, Step, StepChanged, StepStatus
from app.marketplace.base_adapter import MarketplaceAdapter
from app.schemas.listing_schema import ListingProfile

CHECK = "form-check"  # stands in for the id of a product


class _Stopped(Exception):
    pass


@dataclass(frozen=True)
class FormReport:
    found: int
    missing: tuple[str, ...]
    ended_early: str = ""  # why, if not everything was looked at

    @property
    def summary(self) -> str:
        if self.ended_early:
            return self.ended_early
        total = self.found + len(self.missing)
        if not self.missing:
            return f"All {total} parts of the form were found. Nothing was clicked or typed."
        return (
            f"{self.found} of {total} parts of the form were found. Not found: "
            f"{', '.join(self.missing)}. Nothing was clicked or typed."
        )


class FormCheck:
    def __init__(
        self,
        profile: ListingProfile,
        adapter: MarketplaceAdapter,
        make_engine: Callable[[Callable[[], None]], InteractionEngine],
        report: Callable[[StateChanged | StepChanged], None],
    ) -> None:
        # Every field counts, so every field gets a value. It is never typed.
        self._entries = adapter.entries(profile, {field.id: "x" for field in profile.fields})
        self._adapter = adapter
        self._engine = make_engine(self._checkpoint)
        self._report = report
        self._stopped = False

    def stop(self) -> None:
        self._stopped = True  # one simple flag, so no lock is needed

    def _checkpoint(self) -> None:
        if self._stopped:
            raise _Stopped

    def run(self) -> FormReport:
        self._report(
            StateChanged(
                SessionState.LOOKING, "The agent only looks at the form. It clicks nothing."
            )
        )
        missing: list[str] = []
        looks = [(entry.text, entry.look) for entry in self._entries]
        save = self._adapter.save_buttons
        looks.append((f"Button “{save[0]}”", lambda engine: engine.see_button(*save)))
        try:
            for number, (text, look) in enumerate(looks, start=1):
                step = Step(number, text)
                self._report(StepChanged(CHECK, replace(step)))
                try:
                    step.detail, step.status = look(self._engine), StepStatus.COMPLETED
                except Blocked:
                    raise
                except NeedsUser as problem:
                    step.detail, step.status = str(problem), StepStatus.ATTENTION
                    missing.append(text)
                step.time = datetime.now(UTC)
                self._report(StepChanged(CHECK, step))
        except _Stopped:
            return FormReport(0, (), "You stopped the check. Nothing was clicked or typed.")
        except Blocked as problem:
            return FormReport(0, (), str(problem))
        return FormReport(len(looks) - len(missing), tuple(missing))
