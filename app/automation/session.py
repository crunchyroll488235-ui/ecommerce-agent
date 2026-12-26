"""The words that describe a listing session. Used by the agent, the database and the UI."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from app.schemas.field_values import Value


class SessionState(StrEnum):
    WORKING = "working"  # the agent acts
    PAUSED = "paused"  # the agent holds still, the page stays closed to the user
    MANUAL = "manual"  # the user took control
    ATTENTION = "attention"  # the agent has a problem and asks the user
    APPROVAL = "approval"  # the listing is filled in and waits for the user's OK
    WAITING = "waiting"  # the time before the next product, or the next try
    LOOKING = "looking"  # only checks whether the fields of a form can be found
    FINISHED = "finished"
    STOPPED = "stopped"

    @property
    def is_over(self) -> bool:
        return self in (SessionState.FINISHED, SessionState.STOPPED)

    @property
    def user_has_browser(self) -> bool:
        """In these states the agent is certain not to act, so the user may."""
        return self.is_over or self in (
            SessionState.MANUAL,
            SessionState.ATTENTION,
            SessionState.APPROVAL,
        )


class JobStatus(StrEnum):
    PENDING = "pending"
    WORKING = "working"
    SUBMITTING = "submitting"  # the save button is about to be clicked, or was
    LISTED = "listed"  # confirmed by the page, or by the user
    ATTENTION = "attention"  # set aside, the user has to look at it
    FAILED = "failed"  # a technical problem, certainly not listed
    SKIPPED = "skipped"
    UNCERTAIN = "uncertain"  # may be listed; must never be repeated automatically


class StepStatus(StrEnum):
    RUNNING = "running"
    PAUSED = "paused"
    ASKING = "asking"  # waits for the user's approval
    COMPLETED = "completed"  # only ever set after verification
    BY_USER = "by_user"  # the user took responsibility for this step
    ATTENTION = "attention"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass
class Step:
    number: int
    text: str
    status: StepStatus = StepStatus.RUNNING
    detail: str = ""
    time: datetime = field(default_factory=lambda: datetime.now(UTC))
    attempt: int = 1  # the same product can be started over
    picture: str = ""  # a file name, if there was a problem


@dataclass
class Job:
    """One product in a session."""

    id: str
    product_id: str | None
    row: int  # in the spreadsheet
    title: str
    values: dict[str, Value]
    folder: Path  # where the spreadsheet is, for relative file names
    identity: str = ""  # recognises the same product in another import or session
    status: JobStatus = JobStatus.PENDING
    detail: str = ""
    attempts: int = 0
    started: datetime | None = None
    ended: datetime | None = None
    steps: list[Step] = field(default_factory=list)


class WhenStuck(StrEnum):
    ASK = "ask"  # wait for the user
    SET_ASIDE = "set_aside"  # note it down and go on with the next product


@dataclass(frozen=True)
class SessionOptions:
    approve_each: bool = True
    when_stuck: WhenStuck = WhenStuck.ASK
    technical_retries: int = 1
    seconds_between_products: float = 5
    seconds_between_steps: float = 0
    pause_after: int = 0  # products; 0 means never


JOB_WORDS = {
    JobStatus.PENDING: "Waiting",
    JobStatus.WORKING: "Working",
    JobStatus.SUBMITTING: "Saving",
    JobStatus.LISTED: "Listed",
    JobStatus.ATTENTION: "Needs attention",
    JobStatus.FAILED: "Failed",
    JobStatus.SKIPPED: "Skipped",
    JobStatus.UNCERTAIN: "May be listed",
}
# A session in the history is over. Nothing in it is still waiting.
RESULT_WORDS = {**JOB_WORDS, JobStatus.PENDING: "Not listed"}
STEP_WORDS = {
    StepStatus.RUNNING: "Working",
    StepStatus.PAUSED: "Paused",
    StepStatus.ASKING: "Waiting for you",
    StepStatus.COMPLETED: "Verified",
    StepStatus.BY_USER: "Done",
    StepStatus.ATTENTION: "Needs attention",
    StepStatus.STOPPED: "Stopped",
    StepStatus.FAILED: "Failed",
}


class Question(StrEnum):
    """What the user is asked in the ATTENTION and APPROVAL states."""

    STEP = "step"  # a step could not be verified
    REFUSED = "refused"  # the page did not accept the form
    RESULT = "result"  # it is unclear whether the listing was saved
    APPROVE = "approve"
    TROUBLE = "trouble"  # a technical problem that would hit every product
    BY_USER = "by_user"  # did the user save the product?
    RETRY = "retry"  # nothing is asked: the next try comes by itself


# --- What the controller tells the UI ---------------------------------------


@dataclass(frozen=True)
class StateChanged:
    state: SessionState
    text: str
    question: Question | None = None
    until: datetime | None = None  # for WAITING


@dataclass(frozen=True)
class JobChanged:
    job_id: str
    status: JobStatus
    detail: str


@dataclass(frozen=True)
class StepChanged:
    job_id: str
    step: Step


SessionEvent = StateChanged | JobChanged | StepChanged
