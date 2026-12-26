"""Works through the products of a session, one at a time, under the user's control.

`run` works on the agent's thread. The commands (`pause`, `approve`, and so on) are
called from the UI thread. They only leave a message; the agent picks it up at its next
checkpoint, which comes before every single action.

Never listing a product twice is the most important rule here. The save button is only
clicked in `_press_save`. Right before the click, the job is stored as SUBMITTING. From
then on, the button is never clicked again for this product, unless the page or the user
says that nothing was saved.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from threading import Condition
from typing import Protocol

from app.automation.field_filler import UPLOADS, file_names
from app.automation.interaction_engine import (
    Blocked,
    InteractionEngine,
    NeedsUser,
    PageRefused,
)
from app.automation.ocr_engine import OcrError
from app.automation.session import (
    RESULT_WORDS,
    Job,
    JobChanged,
    JobStatus,
    Question,
    SessionEvent,
    SessionOptions,
    SessionState,
    StateChanged,
    Step,
    StepChanged,
    StepStatus,
    WhenStuck,
)
from app.automation.surface import BrowserSurface, SurfaceClosed
from app.data.file_manager import FileManager, FileProblem
from app.data.problem_pictures import ProblemPictures
from app.marketplace.base_adapter import MarketplaceAdapter
from app.schemas.field_types import FieldType
from app.schemas.listing_schema import ListingProfile
from app.utils.text import counted

log = logging.getLogger(__name__)

OLD_MESSAGE_SECONDS = 6.0
REDIRECTS = 2  # how often a page may send the browser on before the first entry
UNSURE_IN_A_ROW = 2  # each of these is work for the user, so do not make many
RETRY_WAITS = (5, 15, 45)  # seconds before the second, third and any later try


class SessionStore(Protocol):
    """Keeps the progress, so that a crash cannot make the app forget a listing."""

    def save_job(self, job: Job) -> None: ...

    def save_step(self, job: Job, step: Step) -> None: ...

    def finish(self, state: SessionState) -> None: ...


class _Stop(Exception):
    """The user ended the session."""


class _Skip(Exception):
    """The user wants to go on with the next product."""


class _SetAside(Exception):
    """There is a problem, and the options say not to wait for the user."""


class _PageChanged(Exception):
    """The user had control, so whatever the agent knew about the page is outdated."""


class _StartOver(Exception):
    """The user did something that emptied the form. This is no failed try."""


class _Technical(Exception):
    """Something broke that is not about this product, such as the browser."""


class _FormLost(_Technical):
    """The page was loaded again, so what was filled in is gone."""


class _Unreachable(_Technical):
    """The website cannot be opened. The next product would have the same problem."""


class SessionController:
    def __init__(
        self,
        jobs: Sequence[Job],
        profile: ListingProfile,
        adapter: MarketplaceAdapter,
        surface: BrowserSurface,
        make_engine: Callable[[Callable[[], None]], InteractionEngine],
        files: FileManager,
        store: SessionStore,
        options: SessionOptions,
        report: Callable[[SessionEvent], None],
        pictures: ProblemPictures | None = None,
    ) -> None:
        """`make_engine` receives the checkpoint that the engine calls before each action."""
        self.jobs = list(jobs)
        self.state = SessionState.WORKING
        self._profile = profile
        self._adapter = adapter
        self._surface = surface
        self._engine = make_engine(self.checkpoint)
        self._files = files
        self._store = store
        self._options = options
        self._report = report
        self._pictures = pictures
        self._failed_in_a_row = 0  # products that failed for a technical reason
        self._unsure_in_a_row = 0  # products that may be listed
        self._form = 0  # the number of page loads when the form was opened
        self._user_was_in = False  # had the user the browser since then?
        self._job_now: Job | None = None
        self._step_now: Step | None = None
        self._last_state = StateChanged(SessionState.WORKING, "")

        # Everything below is shared between the threads, and guarded by this lock.
        self._changed = Condition()
        self._stop = False
        self._skip: str | None = None  # the id of the product to skip
        self._hold: SessionState | None = None  # PAUSED or MANUAL, when the user asked for it
        self._hold_reason = ""
        self._answer = ""  # to a question: "again", "leave", "not saved" or "approve"
        self._cut_wait = False

    # --- Commands from the user -------------------------------------------

    def pause(self) -> None:
        self._request(hold=SessionState.PAUSED)

    def take_control(self) -> None:
        """The agent finishes nothing more. It starts its step over when control returns."""
        self._request(hold=SessionState.MANUAL)

    def resume(self) -> None:
        """Ends a pause, and also returns control to the agent."""
        with self._changed:
            self._hold = None
            self._changed.notify_all()

    def stop(self) -> None:
        with self._changed:
            self._stop = True
            self._changed.notify_all()

    def skip_product(self) -> None:
        with self._changed:
            if self._job_now:  # remember which one: it may end before the agent notices
                self._skip = self._job_now.id
                self._hold = None
                self._changed.notify_all()

    def try_again(self) -> None:
        self._reply("again", SessionState.ATTENTION)

    def leave_as_it_is(self) -> None:
        """The user takes responsibility for the step that the agent could not verify."""
        self._reply("leave", SessionState.ATTENTION)

    def was_not_saved(self) -> None:
        """The user has looked, and the listing is not there. It may be sent again."""
        self._reply("not saved", SessionState.ATTENTION)

    def approve(self) -> None:
        self._reply("approve", SessionState.APPROVAL)

    def continue_now(self) -> None:
        """Do not wait any longer for the next product."""
        with self._changed:
            self._cut_wait = self.state is SessionState.WAITING
            self._changed.notify_all()

    def _request(self, hold: SessionState) -> None:
        with self._changed:
            # While a question is open, the agent holds still anyway.
            if self.state not in (SessionState.ATTENTION, SessionState.APPROVAL):
                self._hold = hold
                self._changed.notify_all()

    def _reply(self, answer: str, only_in: SessionState) -> None:
        """An answer only counts for the question that is open now, not for the next one."""
        with self._changed:
            if self.state is only_in and not self._answer:
                self._answer = answer
                self._changed.notify_all()

    # --- Holding still, on the agent's thread -----------------------------

    def checkpoint(self) -> None:
        """Called before every action. Returns when the agent may go on."""
        with self._changed:
            self._end_if_asked()
            if self._hold is None:
                return
            before, had_control = self._last_state, False
            self._mark_step(StepStatus.PAUSED)
            while self._hold is not None:
                if self._hold is SessionState.MANUAL:
                    had_control = True
                    self._set_state(SessionState.MANUAL, "You are in control. The agent waits.")
                else:
                    self._set_state(SessionState.PAUSED, self._hold_reason or "Paused.")
                self._changed.wait()
                self._end_if_asked()
            self._hold_reason = ""
            self._tell(before)
            self._mark_step(StepStatus.RUNNING)
            if had_control:
                raise _PageChanged

    def _end_if_asked(self) -> None:
        if self._stop:
            raise _Stop
        if self._job_now and self._skip == self._job_now.id:
            self._skip = None
            raise _Skip

    def _ask(self, state: SessionState, text: str, question: Question) -> str:
        with self._changed:
            self._end_if_asked()
            self._hold, self._answer = None, ""
            self._set_state(state, text, question)
            while not self._answer:
                self._changed.wait()
                self._end_if_asked()
            answer, self._answer = self._answer, ""
            self._set_state(SessionState.WORKING, "The agent is working.")
            return answer

    def _wait(self, seconds: float, before: str = "", question: Question | None = None) -> None:
        """Wait, but react to commands at once. `before` says what comes after the wait."""
        end = datetime.now(UTC) + timedelta(seconds=seconds)
        if before:
            self._cut_wait = False
            self._set_state(SessionState.WAITING, before, question, until=end)
        while (left := (end - datetime.now(UTC)).total_seconds()) > 0 and not self._cut_wait:
            try:
                self.checkpoint()
            except _PageChanged:
                continue  # between two products, the page does not matter
            with self._changed:
                if self._hold is None and not self._stop and not self._cut_wait:
                    self._changed.wait(timeout=min(left, 0.5))

    def _set_state(
        self,
        state: SessionState,
        text: str,
        question: Question | None = None,
        until: datetime | None = None,
    ) -> None:
        self._tell(StateChanged(state, text, question, until))

    def _tell(self, change: StateChanged) -> None:
        with self._changed:
            self.state = change.state
            self._last_state = change
            self._user_was_in |= change.state.user_has_browser
            self._report(change)

    # --- The session ------------------------------------------------------

    def run(self) -> SessionState:
        """Returns FINISHED or STOPPED."""
        result = SessionState.FINISHED
        done = 0
        try:
            self._set_state(SessionState.WORKING, "The agent is working.")
            waiting = [job for job in self.jobs if job.status is JobStatus.PENDING]
            for number, job in enumerate(waiting, start=1):
                self._work_on(job)
                done += 1
                if number < len(waiting):
                    self._between_products(done)
        except _Stop:
            result = SessionState.STOPPED
        except Exception as error:
            self._break_off(str(error))
            raise
        self._store.finish(result)
        text = "Stopped by you." if result is SessionState.STOPPED else "All products are done."
        self._set_state(result, text)
        return result

    def _break_off(self, problem: str) -> None:
        """The session cannot go on. What is shown has to be true, stored or not.

        If it cannot be stored, the next start or the next session puts it right.
        """
        for job in self.jobs:
            status, detail = job.status, f"Not finished. {problem}"
            if status is JobStatus.SUBMITTING:
                status, detail = JobStatus.UNCERTAIN, f"May be listed. {problem}"
            elif status is JobStatus.WORKING:
                status = JobStatus.PENDING
            else:
                continue
            try:
                self._set_status(job, status, detail)
            except Exception:
                log.exception("The status of a product could not be stored")
                job.status, job.detail = status, detail
                self._report(JobChanged(job.id, status, detail))
        try:
            self._store.finish(SessionState.STOPPED)
        except Exception:
            log.exception("The end of the session could not be stored")

    def _between_products(self, done: int) -> None:
        try:
            every = self._options.pause_after
            if every and done % every == 0:
                self._hold_reason = f"Paused after {counted(done, 'product')}, as set."
                self.pause()
            elif self._unsure_in_a_row >= UNSURE_IN_A_ROW:
                self._unsure_in_a_row = 0
                self._hold_reason = (
                    f"Paused: the last {UNSURE_IN_A_ROW} products may be listed, but the page "
                    "did not confirm it. Please look in the shop before you continue."
                )
                self.pause()
            self._wait(self._options.seconds_between_products, "Next product")
            self.checkpoint()
        except _PageChanged:
            pass  # nothing is in progress that would have to be repeated
        self._set_state(SessionState.WORKING, "The agent is working.")

    def _work_on(self, job: Job) -> None:
        """Ends with a final status for this product, whatever happens."""
        job.started = datetime.now(UTC)
        with self._changed:
            self._job_now = job
        tries = 0
        try:
            while True:
                job.attempts += 1
                tries += 1
                self._set_status(job, JobStatus.WORKING)
                try:
                    self._list(job)
                    return
                except _Technical as problem:
                    if job.status is JobStatus.SUBMITTING:
                        self._end(job, JobStatus.UNCERTAIN, f"May be listed. {problem}")
                        return
                    if self._user_was_in:
                        if self._was_saved_by_user(job, str(problem)):
                            return
                        job.attempts -= 1
                        tries -= 1
                        continue
                    if tries <= self._options.technical_retries:
                        self._wait_before_retry(tries, str(problem))
                        # A pause during the wait allows taking control, and then anything.
                        if self._user_was_in and self._was_saved_by_user(job, str(problem)):
                            return
                        continue
                    if not self._would_hit_every_product(problem):
                        self._failed_in_a_row += 1
                        self._end(job, JobStatus.FAILED, str(problem))
                        return
                    self._hold_session(job, tries, str(problem))
                    tries = 0
                except _StartOver as reason:
                    job.attempts -= 1  # this was not the fault of the product or the browser
                    tries -= 1
                    self._note(job, "Start over", str(reason))
        except _SetAside as problem:
            status = JobStatus.ATTENTION
            if job.status is JobStatus.SUBMITTING:
                status = JobStatus.UNCERTAIN
            self._end(job, status, str(problem))
        except _Skip:
            if job.status is JobStatus.SUBMITTING:
                self._end(job, JobStatus.UNCERTAIN, "Skipped by you. It may be listed.")
            else:
                self._end(job, JobStatus.SKIPPED, "Skipped by you.")
        except _Stop:
            if job.status is JobStatus.SUBMITTING:
                self._end(job, JobStatus.UNCERTAIN, "Stopped by you. It may be listed.")
            else:
                self._end(job, JobStatus.PENDING, "Stopped before it was finished.")
            raise

    def _wait_before_retry(self, tries: int, problem: str) -> None:
        """Longer each time: a website that is busy does not need more visits."""
        seconds = RETRY_WAITS[min(tries, len(RETRY_WAITS)) - 1]
        self._wait(seconds, f"{problem} Next try", Question.RETRY)
        self._set_state(SessionState.WORKING, "The agent is working.")

    def _would_hit_every_product(self, problem: _Technical) -> bool:
        return isinstance(problem, _Unreachable) or self._failed_in_a_row >= 1

    def _was_saved_by_user(self, job: Job, problem: str) -> bool:
        """Starting over could create a second listing if the user has saved this one."""
        step = self._begin(job, "Ask you")
        text = f"{problem} You had the browser before that. Did you save this product yourself?"
        self._show(job, step, StepStatus.ATTENTION, text)
        answer = ""
        while answer not in ("leave", "not saved"):  # nothing else is clear enough
            answer = self._ask(SessionState.ATTENTION, text, Question.BY_USER)
        saved = answer == "leave"
        if saved:
            self._show(job, step, StepStatus.BY_USER, "saved by you")
            self._end(job, JobStatus.LISTED, "Saved by you.")
        else:
            self._show(job, step, StepStatus.BY_USER, "not saved, so the agent starts over")
        return saved

    def _hold_session(self, job: Job, tries: int, problem: str) -> None:
        """Without this, one short outage would use up all the products that are left."""
        step = self._begin(job, "Wait for you")
        text = f"{problem} The agent tried {counted(tries, 'time')}. "
        if self._failed_in_a_row:
            text += "The product before this one failed too."
        else:
            text += "No other product was touched."
        self._show(job, step, StepStatus.ATTENTION, text, picture=False)  # there is one already
        self._ask(SessionState.ATTENTION, text, Question.TROUBLE)
        self._show(job, step, StepStatus.BY_USER, "tried again by you")
        self._failed_in_a_row = 0

    def _list(self, job: Job) -> None:
        profile, files = self._profile, dict[str, list[Path]]()
        rules = self._adapter.photo_rules
        for target in profile.fill_order():
            if target.type in UPLOADS and (value := job.values.get(target.id)):
                pictures = target.type is FieldType.IMAGES

                def prepare(
                    again: bool,
                    key: str = target.id,
                    names: tuple[str, ...] = tuple(file_names(value)),
                    pictures: bool = pictures,
                ) -> str:
                    files[key] = self._files.prepare(
                        names,
                        job.folder,
                        pictures=pictures,
                        rules=rules,
                        checkpoint=self.checkpoint,
                    )
                    return f"{counted(len(files[key]), 'file')} ready"

                self._step(job, f"Prepare {target.label}", prepare)
        self._step(job, "Open the listing form", lambda again: self._open_form(job))
        for number, entry in enumerate(self._adapter.entries(profile, job.values)):
            fill = partial(entry.fill, self._engine, files)
            self._step(job, entry.text, partial(self._fill, fill, first=number == 0))
            if self._options.seconds_between_steps:
                self._wait(self._options.seconds_between_steps)
        self._step(job, "Check the whole form", self._check_entries)
        if self._options.approve_each:
            self._wait_for_approval(job)
        self._save(job)

    def _fill(self, fill: Callable[[bool], str], again: bool, *, first: bool) -> str:
        """Fill in one entry, and make sure that the entries before it are still there."""
        # Before the first entry nothing can be lost, and some websites send the browser on
        # once or twice. But if the user had the browser, the product may be saved already.
        allowed = REDIRECTS if first and not self._user_was_in else 0
        if allowed:
            self._form = self._surface.loads()
        self._check_form()
        while True:
            missing: NeedsUser | None = None
            try:
                result = fill(again)
            except Blocked:
                raise
            except NeedsUser as problem:
                missing = problem  # perhaps only because the page was loaded again
            if self._surface.loads() != self._form and allowed:
                allowed -= 1
                self._form = self._surface.loads()
                continue
            self._check_form()
            if missing:
                raise missing
            return result

    def _check_entries(self, again: bool) -> str:
        try:
            return self._engine.check_entries()
        except NeedsUser as problem:
            if again:  # the user has seen it, and did not correct it
                raise _StartOver("entries were missing") from problem
            raise

    def _check_form(self) -> None:
        if self._surface.loads() != self._form:
            raise _FormLost("The page was loaded again, so what was filled in is gone.")

    def _open_form(self, job: Job) -> str:
        self._user_was_in = False
        address = self._adapter.new_listing_address(self._profile, job.values)
        if problem := self._surface.open(address):
            raise _Unreachable(problem)
        self._form = self._surface.loads()
        self._engine.begin_form()
        if not self._surface.fit(self._adapter.page_width):
            raise NeedsUser(
                "The browser is too narrow for this page. Make the window wider, or give the "
                "browser more room by moving the line beside the spreadsheet. Then try again."
            )
        return "loaded"

    def _wait_for_approval(self, job: Job) -> None:
        step = self._begin(job, "Your approval")
        self._show(job, step, StepStatus.ASKING)
        self._ask(
            SessionState.APPROVAL,
            "The listing is filled in. Check it and change it if you like. If you approve it, "
            f"the agent presses “{self._adapter.save_buttons[0]}”.",
            Question.APPROVE,
        )
        self._show(job, step, StepStatus.BY_USER, "approved by you")

    # --- Saving, which must happen only once ------------------------------

    def _save(self, job: Job) -> None:
        refusal = ""
        while True:
            button = self._adapter.save_buttons[0]
            self._step(job, f"Press “{button}”", lambda _: self._press_save(job))
            # If the user pressed it instead of the agent, it counts just the same.
            if job.status is not JobStatus.SUBMITTING:
                self._set_status(job, JobStatus.SUBMITTING)
            refusal = self._check_result(job, refusal)
            if job.status is JobStatus.LISTED:
                return

    def _press_save(self, job: Job) -> str:
        def before_click() -> None:
            self._check_form()  # an empty form would be saved just as readily
            self._set_status(job, JobStatus.SUBMITTING)

        self._check_form()
        return self._engine.click_button(
            *self._adapter.save_buttons,
            before_click=before_click,
            at_top=self._adapter.save_is_at_top,
        )

    def _check_result(self, job: Job, old_refusal: str) -> str:
        """Ends the job as LISTED, or returns why the form may be sent again.

        `old_refusal` is a message from an earlier try. It can still be on the page while
        the new try is on its way, so it proves nothing.
        """
        step = self._begin(job, "Check that it was saved")
        patience = datetime.now(UTC) + timedelta(seconds=OLD_MESSAGE_SECONDS)
        while True:
            try:
                if not self._adapter.success:
                    news = self._engine.news_after_saving()
                    raise NeedsUser(
                        f"The agent does not know yet how this page confirms a save.{news}"
                    )
                how = self._engine.wait_for_text(self._adapter.success, self._adapter.refusals)
                self._show(job, step, StepStatus.COMPLETED, f"“{self._adapter.success}” {how}")
                self._end(job, JobStatus.LISTED, "")
                return ""
            except _PageChanged:
                self._show(job, step, StepStatus.RUNNING)
            except PageRefused as problem:
                refusal = str(problem)
                if refusal != old_refusal:
                    # The page says itself that nothing was saved. Some pages load again
                    # to say so, and keep what was filled in.
                    self._set_status(job, JobStatus.WORKING)
                    self._form = self._surface.loads()
                    self._show(job, step, StepStatus.ATTENTION, refusal)
                    self._ask_or_set_aside(refusal, Question.REFUSED)
                    return refusal
                if datetime.now(UTC) < patience:
                    self._wait(0.3)
                elif answer := self._ask_about_result(job, step, f"{refusal} It said so before."):
                    return answer if job.status is not JobStatus.LISTED else ""
            except NeedsUser as problem:
                if answer := self._ask_about_result(job, step, str(problem)):
                    return answer if job.status is not JobStatus.LISTED else ""
            except (SurfaceClosed, OcrError) as error:
                self._show(job, step, StepStatus.FAILED, str(error))
                raise _Technical(str(error) or "The browser was closed.") from error

    def _ask_about_result(self, job: Job, step: Step, problem: str) -> str:
        """Only the user can settle this. Empty means: look at the page again."""
        self._show(job, step, StepStatus.ATTENTION, problem)
        text = (
            f"{problem} Please look in the shop's own list of products, because this page "
            "alone cannot tell: was it saved?"
        )
        answer = self._ask_or_set_aside(text, Question.RESULT)
        if answer == "leave":
            self._show(job, step, StepStatus.BY_USER, "confirmed by you")
            self._end(job, JobStatus.LISTED, "Confirmed by you.")
        elif answer == "not saved":
            self._show(job, step, StepStatus.BY_USER, "not saved, says you")
            self._set_status(job, JobStatus.WORKING)
            if self._surface.loads() != self._form:
                raise _StartOver("the form is gone, and you say that nothing was saved")
        else:
            self._show(job, step, StepStatus.RUNNING)
            return ""
        return answer

    def _ask_or_set_aside(self, text: str, question: Question) -> str:
        if self._options.when_stuck is WhenStuck.SET_ASIDE:
            raise _SetAside(text)
        return self._ask(SessionState.ATTENTION, text, question)

    # --- Steps ------------------------------------------------------------

    def _step(self, job: Job, text: str, action: Callable[[bool], str]) -> None:
        """Do something until it is verified, or the user takes responsibility for it."""
        step, again = self._begin(job, text), False
        while True:
            try:
                self._show(job, step, StepStatus.COMPLETED, action(again))
                return
            except _PageChanged:
                again = True
                self._show(job, step, StepStatus.RUNNING)
            except Blocked as problem:
                # Never set aside: the next product would run into the same page.
                self._show(job, step, StepStatus.ATTENTION, str(problem), picture=False)
                self._ask(SessionState.ATTENTION, str(problem), Question.REFUSED)
                self._show(job, step, StepStatus.BY_USER, f"solved by you: {problem}")
                raise _StartOver("the page needed you first") from problem
            except (NeedsUser, FileProblem) as problem:
                self._show(job, step, StepStatus.ATTENTION, str(problem))
                if self._ask_or_set_aside(str(problem), Question.STEP) == "leave":
                    self._show(job, step, StepStatus.BY_USER, f"left to you: {problem}")
                    return
                again = True
                self._show(job, step, StepStatus.RUNNING)
            except (_Stop, _Skip):
                self._show(job, step, StepStatus.STOPPED, "ended by you")
                raise
            except _StartOver as reason:
                self._show(job, step, StepStatus.BY_USER, str(reason))
                raise
            except _Technical as problem:
                self._show(job, step, StepStatus.FAILED, str(problem))
                raise
            except Exception as error:
                if not isinstance(error, SurfaceClosed | OcrError):
                    log.exception("A step of the agent failed unexpectedly")
                message = str(error) or "The browser was closed."
                self._show(job, step, StepStatus.FAILED, message)
                raise _Technical(message) from error

    def _begin(self, job: Job, text: str) -> Step:
        step = Step(len(job.steps) + 1, text, attempt=job.attempts)
        job.steps.append(step)
        self._step_now = step
        self._keep(job, step)
        self._report(StepChanged(job.id, replace(step)))
        return step

    def _keep(self, job: Job, step: Step) -> None:
        """Store it at once, so that a crash cannot erase what happened."""
        try:
            self._store.save_step(job, step)
        except Exception:  # the status of the product is what counts, and it is stored apart
            log.exception("A step could not be stored")

    def _take_picture(self, job: Job, step: Step) -> str:
        """Of the page with the problem, but never of one that asks for a password."""
        if self._pictures is None:
            return ""
        try:
            if self._surface.asks_for_password():
                return ""
            return self._pictures.save(self._surface.capture(), f"{job.id[:12]}-{step.number}")
        except SurfaceClosed:
            return ""  # there is no page to show any more
        except Exception:  # a missing picture must never make a problem worse
            log.exception("No picture was taken of the page with the problem")
            return ""

    def _show(
        self, job: Job, step: Step, status: StepStatus, detail: str = "", *, picture: bool = True
    ) -> None:
        """Pages that are private, such as a sign-in, are never kept as a picture."""
        step.status, step.detail, step.time = status, detail, datetime.now(UTC)
        if status in (StepStatus.ATTENTION, StepStatus.FAILED) and picture:
            step.picture = self._take_picture(job, step)
        self._keep(job, step)
        self._report(StepChanged(job.id, replace(step)))
        if status not in (StepStatus.RUNNING, StepStatus.PAUSED):
            worry = status in (StepStatus.ATTENTION, StepStatus.FAILED)
            log.log(
                logging.WARNING if worry else logging.DEBUG,  # the history has every step
                "Agent: %s",
                step.text,
                extra={
                    "context": {
                        "row": job.row,
                        "product": job.product_id,
                        "status": status,
                        "detail": detail,
                        "attempt": job.attempts,
                    }
                },
            )

    def _note(self, job: Job, text: str, detail: str) -> None:
        self._show(job, self._begin(job, text), StepStatus.COMPLETED, detail)

    def _mark_step(self, status: StepStatus) -> None:
        job, step = self._job_now, self._step_now
        if job and step and step.status in (StepStatus.RUNNING, StepStatus.PAUSED):
            self._show(job, step, status)

    # --- Status of a product ----------------------------------------------

    def _set_status(self, job: Job, status: JobStatus, detail: str = "") -> None:
        """Store it first. If that fails, the caller must not go on as if it had worked."""
        before = (job.status, job.detail)
        job.status, job.detail = status, detail
        try:
            self._store.save_job(job)
        except Exception:
            job.status, job.detail = before
            raise
        self._report(JobChanged(job.id, status, detail))

    def _end(self, job: Job, status: JobStatus, detail: str) -> None:
        with self._changed:
            self._job_now = self._step_now = None
        job.ended = datetime.now(UTC)
        self._unsure_in_a_row = self._unsure_in_a_row + 1 if status is JobStatus.UNCERTAIN else 0
        if status is not JobStatus.FAILED:
            self._failed_in_a_row = 0  # the browser worked
        self._set_status(job, status, detail)
        log.info(
            "Row %s: %s",
            job.row,
            RESULT_WORDS[status],
            extra={
                "context": {
                    "row": job.row,
                    "product": job.product_id,
                    "status": status,
                    "detail": detail,
                    "attempts": job.attempts,
                    "seconds": round((job.ended - job.started).total_seconds())
                    if job.started
                    else None,
                }
            },
        )
