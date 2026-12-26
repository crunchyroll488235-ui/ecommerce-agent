"""The control logic, with a scripted stand-in for the browser and the agent's hands."""

import threading
import time
from itertools import pairwise

import pytest

from app.automation import controller as controller_module
from app.automation.controller import SessionController
from app.automation.interaction_engine import Blocked, NeedsUser, PageRefused
from app.automation.session import (
    Job,
    JobChanged,
    JobStatus,
    Question,
    SessionOptions,
    SessionState,
    StateChanged,
    StepChanged,
    StepStatus,
    WhenStuck,
)
from app.automation.surface import SurfaceClosed
from app.data.file_manager import FileManager
from app.marketplace.base_adapter import MarketplaceAdapter
from app.schemas.listing_schema import ListingField, ListingProfile

State, Status = SessionState, JobStatus
PROFILE = ListingProfile(
    name="P", fields=(ListingField(id="title", label="Title"), ListingField(id="b", label="Brand"))
)


class Shop(MarketplaceAdapter):
    name, save_buttons, success, refusals = "Test shop", ("Save",), "Saved", ("Please",)

    def new_listing_address(self, profile, values):
        return "shop://new"


class World:
    """Plays the browser, the agent's hands and the database, and writes everything down."""

    def __init__(self, tmp_path):
        self.did = []  # every action, in order
        self.stored = []  # every status that reached the database
        self.trouble = {}  # action -> list of exceptions to raise, one per try
        self.hooks = {}  # action -> function to call in the middle of it
        self.events = []
        self.finished = None
        self.error = None
        self.widest = 1000
        self.unreachable = []  # why the page does not load, one per try
        self.pages = 0  # how many were loaded
        self.filled = set()  # the fields on the page that is there now
        self.kept = {}  # the steps that reached the database
        self.pictures = None
        self.password = False  # does the page ask for one?
        self.folder = tmp_path
        self.controller = None
        self.thread = None

    def start(self, jobs=1, **options):
        options = {"approve_each": False, "seconds_between_products": 0, **options}
        jobs = [
            Job(f"job{n}", f"p{n}", n, f"Product {n}", {"title": f"T{n}", "b": "x"}, self.folder)
            for n in range(1, jobs + 1)
        ]
        self.controller = SessionController(
            jobs,
            PROFILE,
            Shop(),
            self,
            self.make_engine,
            FileManager(self.folder),
            self,
            SessionOptions(**options),
            self.events.append,
            self.pictures,
        )
        self.thread = threading.Thread(target=self.run)
        self.thread.start()
        return self

    def run(self):
        try:
            self.controller.run()
        except Exception as error:
            self.error = error

    def make_engine(self, checkpoint):
        self.checkpoint = checkpoint
        return self

    def act(self, name, *, checkpoints=True):
        if checkpoints:
            self.checkpoint()
        self.did.append(name)
        if hook := self.hooks.pop(name, None):
            hook()
        if checkpoints:
            self.checkpoint()
        if self.trouble.get(name):
            problem = self.trouble[name].pop(0)
            if problem:
                raise problem
        return "ok"

    # the surface
    def open(self, address):
        self.act("open")
        self.reload()
        return self.unreachable.pop(0) if self.unreachable else ""

    def fit(self, width):
        return width <= self.widest

    def loads(self):
        return self.pages

    def reload(self):
        self.pages += 1
        self.filled = set()

    def asks_for_password(self):
        return self.password

    def capture(self):
        return "the page"

    def controller_takes_control(self):
        self.controller.take_control()

    # the engine
    def begin_form(self):
        pass

    def check_entries(self):
        if self.trouble.get("entries"):
            raise self.trouble["entries"].pop(0)
        return "all there"

    def fill_text(self, label, text, lines=False):
        page = self.pages
        result = self.act(f"{label}={text}")
        if page == self.pages:
            self.filled.add(label)
        return result

    def click_button(self, *names, before_click, at_top):
        self.checkpoint()
        if self.trouble.get("find button"):
            raise self.trouble["find button"].pop(0)
        before_click()
        self.did.append("CLICK")
        if hook := self.hooks.pop("CLICK", None):
            hook()
        if self.trouble.get("CLICK"):
            raise self.trouble["CLICK"].pop(0)
        return "clicked"

    def news_after_saving(self):
        return " New on the page: “Draft kept”."

    def wait_for_text(self, wanted, unwanted):
        return self.act("look")

    # the store
    def save_job(self, job):
        if job.status in self.trouble.get("store", ()):
            raise OSError("disk is full")
        self.stored.append((job.id, job.status))

    def save_step(self, job, step):
        if self.trouble.get("steps"):
            raise self.trouble["steps"].pop(0)
        self.kept[job.id, step.number] = (step.text, step.status, step.attempt)

    def finish(self, state):
        self.finished = state

    # for the tests
    def wait_for(self, condition, what="condition"):
        end = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < end, f"{what} did not happen. Did: {self.did}"
            time.sleep(0.002)

    def until(self, state):
        self.wait_for(lambda: self.controller.state is state, state)

    def end(self):
        self.thread.join(5)
        assert not self.thread.is_alive(), f"still running, did {self.did}"
        return [job.status for job in self.controller.jobs]

    @property
    def clicks(self):
        return self.did.count("CLICK")

    def question(self):
        return next(e.question for e in reversed(self.events) if isinstance(e, StateChanged))

    def steps(self):
        last = {}
        for event in self.events:
            if isinstance(event, StepChanged):
                last[event.job_id, event.step.number] = (event.step.text, event.step.status)
        return list(last.values())


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(controller_module, "RETRY_WAITS", (0.01, 0.02, 0.03))
    result = World(tmp_path)
    yield result
    if result.controller:
        result.controller.stop()
        result.thread.join(5)


def nothing_happens(world, seconds=0.06):
    before = list(world.did)
    time.sleep(seconds)
    assert world.did == before


ONE = ["open", "Title=T1", "Brand=x", "CLICK", "look"]

# --- The normal way -------------------------------------------------------


def test_products_are_listed_in_order_and_stored_before_the_click(world):
    seen_at_click = []
    world.hooks["CLICK"] = lambda: seen_at_click.append(world.stored[-1])
    assert world.start(2).end() == [Status.LISTED, Status.LISTED]
    assert world.did == [*ONE, "open", "Title=T2", "Brand=x", "CLICK", "look"]
    assert seen_at_click == [("job1", Status.SUBMITTING)]
    assert world.finished is State.FINISHED
    assert {status for _, status in world.steps()} == {StepStatus.COMPLETED}


def test_nothing_is_saved_before_the_user_approves(world):
    world.start(2, approve_each=True)
    world.until(State.APPROVAL)
    nothing_happens(world)
    assert world.clicks == 0 and world.question() is Question.APPROVE
    world.controller.approve()
    world.controller.approve()  # a double click must not approve the next product as well
    world.wait_for(lambda: "Brand=x" in world.did[5:])
    world.until(State.APPROVAL)
    nothing_happens(world)
    assert world.clicks == 1
    world.controller.approve()
    assert world.end() == [Status.LISTED, Status.LISTED]


def test_a_late_second_click_does_not_approve_the_next_product(world):
    """The first click was already used up when the second one arrives."""
    world.start(2, approve_each=True)
    world.until(State.APPROVAL)
    world.hooks["look"] = world.controller.approve  # while the agent checks the first product
    world.controller.approve()
    world.wait_for(lambda: "Title=T2" in world.did)
    world.until(State.APPROVAL)
    nothing_happens(world)
    assert world.clicks == 1
    world.controller.stop()
    assert world.end() == [Status.LISTED, Status.PENDING]


# --- Pages that need a person ---------------------------------------------


@pytest.mark.parametrize("when_stuck", list(WhenStuck))
def test_a_sign_in_or_security_check_always_waits_for_the_user(world, when_stuck):
    """Even with "set the product aside": the next product would meet the same page."""
    world.trouble["Title=T1"] = [Blocked("Please sign in.")]
    world.start(2, when_stuck=when_stuck)
    world.until(State.ATTENTION)
    question = [event for event in world.events if isinstance(event, StateChanged)][-1]
    assert (question.question, question.text) == (Question.REFUSED, "Please sign in.")
    nothing_happens(world)
    world.controller.try_again()
    assert world.end() == [Status.LISTED, Status.LISTED]
    # The form was empty again after signing in, so the product began from the start.
    assert world.did[:5] == ["open", "Title=T1", "open", "Title=T1", "Brand=x"]
    assert world.clicks == 2


def test_a_check_by_the_page_does_not_use_up_the_technical_retries(world):
    world.trouble["Title=T1"] = [Blocked("Sign in"), Blocked("Verify"), SurfaceClosed("gone")]
    world.start(1, technical_retries=1)
    for number in (1, 2):
        world.wait_for(lambda count=number: world.did.count("Title=T1") == count)
        world.until(State.ATTENTION)
        world.controller.try_again()
    assert world.end() == [Status.LISTED]


def test_a_page_that_does_not_fit_asks_for_more_room(world, monkeypatch):
    monkeypatch.setattr(Shop, "page_width", 1200)
    world.start()
    world.until(State.ATTENTION)
    assert "too narrow" in world.events[-1].text
    world.widest = 1300  # the user has made the window wider
    world.controller.try_again()
    assert world.end() == [Status.LISTED]


def test_without_a_known_message_the_user_says_whether_it_was_saved(world, monkeypatch):
    monkeypatch.setattr(Shop, "success", "")
    world.start()
    world.until(State.ATTENTION)
    assert world.events[-1].question is Question.RESULT
    assert "look" not in world.did  # there is nothing to look for
    world.controller.leave_as_it_is()
    assert world.end() == [Status.LISTED] and world.clicks == 1


# --- Pause, manual control, stop, skip ------------------------------------


def test_a_pause_holds_the_agent_and_nothing_is_done_twice(world):
    world.hooks["Title=T1"] = lambda: world.controller.pause()
    world.start()
    world.until(State.PAUSED)
    nothing_happens(world)
    assert ("Enter Title", StepStatus.PAUSED) in world.steps()
    world.controller.resume()
    assert world.end() == [Status.LISTED]
    assert world.did == ONE


def test_after_manual_control_the_interrupted_step_starts_over(world):
    world.hooks["Brand=x"] = lambda: world.controller.take_control()
    world.start()
    world.until(State.MANUAL)
    assert world.controller.state.user_has_browser
    nothing_happens(world)
    world.controller.approve()  # commands that do not fit the moment do nothing
    world.controller.try_again()
    nothing_happens(world)
    world.controller.resume()
    assert world.end() == [Status.LISTED]
    assert world.did == ["open", "Title=T1", "Brand=x", "Brand=x", "CLICK", "look"]


def test_from_pause_to_manual_control_and_back(world):
    world.hooks["Title=T1"] = lambda: world.controller.pause()
    world.start()
    world.until(State.PAUSED)
    assert not world.controller.state.user_has_browser
    world.controller.take_control()
    world.until(State.MANUAL)
    world.controller.resume()
    world.end()
    assert world.did.count("Title=T1") == 2


@pytest.mark.parametrize("moment", ["open", "Title=T1", "Brand=x"])
def test_stopping_before_the_click_leaves_the_product_waiting(world, moment):
    world.hooks[moment] = lambda: world.controller.stop()
    assert world.start(2).end() == [Status.PENDING, Status.PENDING]
    assert world.clicks == 0 and world.finished is State.STOPPED


def test_stopping_after_the_click_admits_that_it_may_be_listed(world):
    world.hooks["look"] = lambda: world.controller.stop()
    assert world.start(2).end() == [Status.UNCERTAIN, Status.PENDING]


@pytest.mark.parametrize("state", [State.PAUSED, State.MANUAL, State.APPROVAL, State.ATTENTION])
def test_stop_works_in_every_state(world, state):
    if state is State.PAUSED:
        world.hooks["Title=T1"] = lambda: world.controller.pause()
    elif state is State.MANUAL:
        world.hooks["Title=T1"] = lambda: world.controller.take_control()
    elif state is State.ATTENTION:
        world.trouble["Title=T1"] = [NeedsUser("no")]
    world.start(approve_each=True)
    world.until(state)
    world.controller.stop()
    assert world.end() == [Status.PENDING]
    assert world.clicks == 0


def test_skipping_goes_on_with_the_next_product(world):
    world.hooks["Title=T1"] = lambda: world.controller.skip_product()
    assert world.start(2).end() == [Status.SKIPPED, Status.LISTED]
    assert world.clicks == 1


def test_a_skip_that_comes_too_late_does_not_hit_the_next_product(world):
    """The user presses Skip at the very moment the product is finished."""

    def finish_then_skip():
        original = world.save_job

        def save_job(job):
            original(job)
            if job.status is Status.LISTED and job.id == "job1":
                world.controller._skip = "job1"

        world.save_job = save_job

    finish_then_skip()
    assert world.start(2).end() == [Status.LISTED, Status.LISTED]


# --- Problems -------------------------------------------------------------


def test_a_step_that_cannot_be_verified_waits_for_the_user(world):
    world.trouble["Brand=x"] = [NeedsUser("“Brand” has no option “x”."), None]
    world.start()
    world.until(State.ATTENTION)
    assert world.question() is Question.STEP
    nothing_happens(world)
    world.controller.try_again()
    assert world.end() == [Status.LISTED]
    assert world.did.count("Brand=x") == 2 and world.did.count("Title=T1") == 1


def test_the_user_can_take_responsibility_for_a_step(world):
    world.trouble["Brand=x"] = [NeedsUser("no")]
    world.start()
    world.until(State.ATTENTION)
    world.controller.leave_as_it_is()
    assert world.end() == [Status.LISTED]
    assert ("Enter Brand", StepStatus.BY_USER) in world.steps()


def test_problems_can_be_set_aside_without_waiting(world):
    world.trouble["Brand=x"] = [NeedsUser("no")]
    world.start(2, when_stuck=WhenStuck.SET_ASIDE)
    assert world.end() == [Status.ATTENTION, Status.LISTED]
    assert world.controller.jobs[0].detail == "no"


def test_a_technical_problem_starts_the_product_over_a_limited_number_of_times(world):
    world.trouble["Brand=x"] = [SurfaceClosed("gone")]
    assert world.start(technical_retries=1).end() == [Status.LISTED]
    assert world.did == ["open", "Title=T1", "Brand=x", *ONE]

    world.did.clear()
    world.trouble["Brand=x"] = [SurfaceClosed("gone")] * 3
    assert world.start(technical_retries=2).end() == [Status.FAILED]
    assert world.did.count("open") == 3 and world.clicks == 0


def opened(world):
    """The first report of each step that opens the form."""
    steps = [e.step for e in world.events if isinstance(e, StepChanged)]
    return [s for s in steps if s.text == "Open the listing form" and s.status.value == "running"]


def test_every_retry_waits_and_the_wait_grows(world):
    world.trouble["Brand=x"] = [SurfaceClosed("gone")] * 4
    assert world.start(technical_retries=4).end() == [Status.LISTED]
    waits = [e for e in world.events if getattr(e, "question", None) is Question.RETRY]
    assert [event.text for event in waits] == ["gone Next try"] * 4
    assert controller_module.RETRY_WAITS == (0.01, 0.02, 0.03)
    begun = [e.time for e in opened(world)]
    gaps = [(later - before).total_seconds() for before, later in pairwise(begun)]
    assert all(gap >= wait for gap, wait in zip(gaps, (0.01, 0.02, 0.03, 0.03), strict=True))
    # The steps say which try they belong to.
    assert [attempt for *_, attempt in world.kept.values()][-1] == 5


@pytest.mark.parametrize(
    ("command", "result"),
    [("skip_product", [Status.SKIPPED, Status.LISTED]), ("stop", [Status.PENDING, Status.PENDING])],
)
def test_the_wait_before_a_retry_can_be_ended(world, monkeypatch, command, result):
    monkeypatch.setattr(controller_module, "RETRY_WAITS", (60,))
    world.trouble["Title=T1"] = [SurfaceClosed("gone")]
    world.start(2)
    world.until(State.WAITING)
    getattr(world.controller, command)()
    assert world.end() == result


def test_the_user_can_pause_during_the_wait_and_cut_it_short(world, monkeypatch):
    monkeypatch.setattr(controller_module, "RETRY_WAITS", (60,))
    world.trouble["Title=T1"] = [SurfaceClosed("gone")]
    world.start()
    world.until(State.WAITING)
    world.controller.pause()
    world.until(State.PAUSED)
    nothing_happens(world)
    world.controller.resume()
    world.until(State.WAITING)
    world.controller.continue_now()
    assert world.end() == [Status.LISTED]
    # The step that failed before the pause still says so.
    assert ("Enter Title", StepStatus.FAILED, 1) in world.kept.values()


# --- One problem must not use up all products -----------------------------


def test_an_unreachable_website_holds_the_session(world):
    world.unreachable = ["No connection."] * 4
    world.start(3, technical_retries=1)
    for _ in range(2):  # it may still be down when the user tries again
        world.until(State.ATTENTION)
        assert world.controller.state is State.ATTENTION
        nothing_happens(world)
        assert {status for _, status in world.stored} == {Status.WORKING}
        world.controller.try_again()
        world.wait_for(lambda: world.controller.state is not State.ATTENTION)
    assert world.end() == [Status.LISTED] * 3
    questions = [e for e in world.events if getattr(e, "question", None) is Question.TROUBLE]
    assert len(questions) == 2 and "No other product was touched." in questions[0].text


def test_even_when_products_are_set_aside_an_outage_waits_for_the_user(world):
    world.unreachable = ["No connection."] * 2
    world.start(2, technical_retries=1, when_stuck=WhenStuck.SET_ASIDE)
    world.until(State.ATTENTION)
    world.controller.try_again()
    assert world.end() == [Status.LISTED] * 2


def test_the_second_product_with_the_same_technical_problem_holds_the_session(world):
    world.trouble["Brand=x"] = [SurfaceClosed("gone")] * 4
    world.start(3, technical_retries=1)
    world.until(State.ATTENTION)
    (question,) = [e for e in world.events if getattr(e, "question", None) is Question.TROUBLE]
    assert "The product before this one failed too." in question.text
    world.controller.try_again()
    assert world.end() == [Status.FAILED, Status.LISTED, Status.LISTED]


def test_two_unconfirmed_products_in_a_row_pause_the_session(world):
    """Each of them has to be looked up by hand. Fifty of them would be a disaster."""
    world.trouble["look"] = [NeedsUser("nothing appeared")] * 3
    world.start(4, when_stuck=WhenStuck.SET_ASIDE)
    world.until(State.PAUSED)
    assert world.clicks == 2
    world.controller.resume()
    assert world.end() == [Status.UNCERTAIN] * 3 + [Status.LISTED]
    assert world.clicks == 4


# --- The form is gone -----------------------------------------------------


def test_a_reloaded_page_starts_over_instead_of_saving_half_a_product(world):
    world.hooks["Brand=x"] = world.reload
    assert world.start(technical_retries=1).end() == [Status.LISTED]
    assert world.did == ["open", "Title=T1", "Brand=x", *ONE]
    assert world.clicks == 1


def test_a_field_that_vanished_with_the_page_is_no_question(world):
    """The page is loaded again while the agent looks for a field. It is not missing."""
    world.hooks["Brand=x"] = world.reload
    world.trouble["Brand=x"] = [NeedsUser("“Brand” could not be found")]
    assert world.start(technical_retries=1).end() == [Status.LISTED]
    assert world.did == ["open", "Title=T1", "Brand=x", *ONE]


def test_the_same_for_the_first_field(world):
    world.hooks["Title=T1"] = world.reload
    world.trouble["Title=T1"] = [NeedsUser("“Title” could not be found")]
    assert world.start(technical_retries=0).end() == [Status.LISTED]
    assert world.did == ["open", "Title=T1", "Title=T1", "Brand=x", "CLICK", "look"]


def test_the_first_field_after_the_user_had_the_browser(world):
    """The user may have saved the product by hand, also this early."""
    world.hooks["Title=T1"] = world.controller_takes_control
    world.start(technical_retries=0)
    world.until(State.MANUAL)
    world.reload()
    world.controller.resume()
    world.until(State.ATTENTION)
    assert world.events[-1].question is Question.BY_USER
    world.controller.leave_as_it_is()
    assert world.end() == [Status.LISTED] and world.clicks == 0


def test_a_page_that_always_reloads_is_given_up_without_saving(world):
    world.trouble["Brand=x"] = [None] * 9
    original = world.fill_text

    def fill_text(label, text, lines=False):
        result = original(label, text)
        if label == "Brand":
            world.reload()
        return result

    world.fill_text = fill_text
    assert world.start(technical_retries=2).end() == [Status.FAILED]
    assert world.did.count("open") == 3 and world.clicks == 0


def test_a_website_may_send_the_browser_on_before_the_first_entry(world):
    world.hooks["Title=T1"] = world.reload
    assert world.start(technical_retries=0).end() == [Status.LISTED]
    assert world.did == ["open", "Title=T1", "Title=T1", "Brand=x", "CLICK", "look"]


def test_a_page_that_reloads_right_before_the_click_is_not_saved(world):
    original = world.click_button

    def click_button(*names, before_click, at_top):
        world.click_button = original
        world.reload()
        return original(*names, before_click=before_click, at_top=at_top)

    world.click_button = click_button
    assert world.start(technical_retries=1).end() == [Status.LISTED]
    assert world.clicks == 1 and world.did == ["open", "Title=T1", "Brand=x", *ONE]


@pytest.mark.parametrize(
    ("answer", "result", "clicks"),
    [("leave_as_it_is", Status.LISTED, 0), ("was_not_saved", Status.LISTED, 1)],
)
def test_after_the_user_had_the_browser_a_lost_form_leads_to_a_question(
    world, answer, result, clicks
):
    """The user may have saved the product by hand. Starting over would list it twice."""
    world.hooks["Brand=x"] = world.controller_takes_control
    world.start(technical_retries=0)
    world.until(State.MANUAL)
    world.reload()
    world.controller.resume()
    world.until(State.ATTENTION)
    assert world.events[-1].question is Question.BY_USER
    nothing_happens(world)
    getattr(world.controller, answer)()
    assert world.end() == [result] and world.clicks == clicks


def test_saving_by_hand_during_the_wait_before_a_retry_is_noticed(world, monkeypatch):
    monkeypatch.setattr(controller_module, "RETRY_WAITS", (60,))
    world.trouble["Title=T1"] = [SurfaceClosed("gone")]
    world.start()
    world.until(State.WAITING)
    world.controller.take_control()
    world.until(State.MANUAL)
    world.controller.resume()
    world.until(State.WAITING)
    world.controller.continue_now()
    world.until(State.ATTENTION)
    assert world.events[-1].question is Question.BY_USER
    world.controller.try_again()  # not an answer to this question
    nothing_happens(world)
    world.controller.leave_as_it_is()
    assert world.end() == [Status.LISTED] and world.clicks == 0


def test_saving_by_hand_instead_of_approving_is_noticed(world):
    world.start(approve_each=True)
    world.until(State.APPROVAL)
    world.reload()  # the page after saving
    world.controller.approve()
    world.until(State.ATTENTION)
    assert "Did you save this product yourself?" in world.events[-1].text
    world.controller.leave_as_it_is()
    assert world.end() == [Status.LISTED] and world.clicks == 0


def test_a_crash_after_the_user_had_the_browser_is_not_simply_repeated(world):
    world.trouble["Brand=x"] = [NeedsUser("not found"), SurfaceClosed("crashed")]
    world.start(technical_retries=3)
    world.until(State.ATTENTION)
    world.controller.try_again()
    world.wait_for(lambda: world.events[-1:] and is_question(world, Question.BY_USER))
    world.controller.leave_as_it_is()
    assert world.end() == [Status.LISTED] and world.clicks == 0


def is_question(world, question):
    return getattr(world.events[-1], "question", None) is question


def test_looking_for_the_product_elsewhere_and_not_finding_it_starts_over(world):
    """The user followed the advice, so the form is gone. The answer is known already."""
    world.trouble["look"] = [NeedsUser("nothing appeared")]
    world.start(technical_retries=0)
    world.until(State.ATTENTION)
    world.reload()
    world.controller.was_not_saved()
    assert world.end() == [Status.LISTED]
    assert world.clicks == 2 and world.did.count("open") == 2


def test_a_page_that_reloads_to_refuse_the_product_is_sent_again(world):
    """Many websites keep what was filled in, and show the message on a new page."""
    world.hooks["CLICK"] = world.reload
    world.trouble["look"] = [PageRefused("Please fill in: Size")]
    world.start(technical_retries=0)
    world.until(State.ATTENTION)
    world.controller.try_again()
    assert world.end() == [Status.LISTED]
    assert world.did.count("open") == 1 and world.clicks == 2


def test_nothing_is_saved_while_entries_are_missing(world):
    world.trouble["entries"] = [NeedsUser("Title is gone")] * 2
    world.start()
    world.until(State.ATTENTION)
    nothing_happens(world)
    world.controller.try_again()  # still missing, so the product starts over
    assert world.end() == [Status.LISTED]
    assert world.did == ["open", "Title=T1", "Brand=x", *ONE] and world.clicks == 1


def test_entries_that_the_user_has_corrected_are_checked_again(world):
    world.trouble["entries"] = [NeedsUser("Title is gone")]
    world.start()
    world.until(State.ATTENTION)
    world.controller.try_again()
    assert world.end() == [Status.LISTED]
    assert world.did == ONE


def test_missing_entries_set_a_product_aside(world):
    world.trouble["entries"] = [NeedsUser("Title is gone")]
    statuses = world.start(2, when_stuck=WhenStuck.SET_ASIDE).end()
    assert statuses == [Status.ATTENTION, Status.LISTED] and world.clicks == 1


# --- What is kept ---------------------------------------------------------


def test_steps_are_stored_while_they_happen(world):
    seen = []
    world.hooks["Brand=x"] = lambda: seen.extend(world.kept.values())
    assert world.start().end() == [Status.LISTED]
    assert seen[-2:] == [
        ("Enter Title", StepStatus.COMPLETED, 1),
        ("Enter Brand", StepStatus.RUNNING, 1),
    ]


@pytest.mark.parametrize(
    ("moment", "shown"), [("CLICK", Status.UNCERTAIN), ("Brand=x", Status.PENDING)]
)
def test_when_nothing_can_be_stored_the_session_ends_with_true_statuses(world, moment, shown):
    """What is on the screen decides what "Continue" repeats."""
    world.hooks[moment] = lambda: world.trouble.update(store=list(Status))
    world.trouble["Brand=x"] = [None if moment == "CLICK" else SurfaceClosed("gone")]
    statuses = world.start(2, technical_retries=1).end()
    assert statuses == [shown, Status.PENDING]
    assert str(world.error) == "disk is full"
    assert world.finished is State.STOPPED and world.controller.jobs[0].detail
    told = [e.status for e in world.events if isinstance(e, JobChanged)]
    assert told[-1] is shown


def test_steps_that_cannot_be_stored_do_not_stop_a_product(world):
    world.trouble["steps"] = [OSError("disk is full")] * 3
    assert world.start().end() == [Status.LISTED]


class Pictures:
    def __init__(self):
        self.names = []

    def save(self, frame, name):
        self.names.append(name)
        return f"{name}.png"


def test_a_problem_is_kept_with_a_picture_but_never_of_a_password_page(world):
    world.pictures = Pictures()
    world.trouble["Title=T1"] = [NeedsUser("not found"), NeedsUser("not found")]
    world.hooks["Title=T1"] = lambda: setattr(world, "password", True)
    world.start()
    world.until(State.ATTENTION)
    assert world.pictures.names == []
    world.password = False
    world.controller.try_again()
    world.wait_for(lambda: world.pictures.names)
    world.controller.leave_as_it_is()
    assert world.end() == [Status.LISTED]


def test_sign_in_and_security_pages_are_never_kept_as_a_picture(world):
    world.pictures = Pictures()
    world.trouble["Title=T1"] = [Blocked("Please sign in.")]
    world.start()
    world.until(State.ATTENTION)
    world.controller.try_again()
    assert world.end() == [Status.LISTED]
    assert world.pictures.names == []


def test_a_picture_that_fails_changes_nothing(world):
    world.pictures = Pictures()
    world.pictures.save = lambda frame, name: 1 / 0
    world.trouble["Title=T1"] = [NeedsUser("not found")]
    world.start()
    world.until(State.ATTENTION)
    world.controller.try_again()
    assert world.end() == [Status.LISTED]


# --- Never twice ----------------------------------------------------------


def test_a_crash_right_after_the_click_is_never_repeated(world):
    world.trouble["CLICK"] = [SurfaceClosed("gone")]
    assert world.start(2, technical_retries=3).end() == [Status.UNCERTAIN, Status.LISTED]
    assert world.clicks == 2  # one for each product


def test_a_crash_while_checking_the_result_is_never_repeated(world):
    world.trouble["look"] = [SurfaceClosed("gone")]
    assert world.start(technical_retries=3).end() == [Status.UNCERTAIN]
    assert world.clicks == 1


def test_manual_control_right_after_the_click_does_not_click_again(world):
    world.hooks["CLICK"] = lambda: world.controller.take_control()
    world.start()
    world.until(State.MANUAL)
    world.controller.resume()
    assert world.end() == [Status.LISTED]
    assert world.clicks == 1


def test_if_the_database_fails_the_button_is_not_clicked(world):
    world.trouble["store"] = [Status.SUBMITTING]
    assert world.start().end() == [Status.FAILED]
    assert world.clicks == 0


def test_an_unclear_result_is_settled_by_the_user(world):
    world.trouble["look"] = [NeedsUser("nothing to see"), NeedsUser("still nothing")]
    world.start()
    world.until(State.ATTENTION)
    assert world.question() is Question.RESULT
    world.controller.try_again()  # only looks again
    world.wait_for(lambda: world.did.count("look") == 2)
    world.until(State.ATTENTION)
    assert world.clicks == 1
    world.controller.leave_as_it_is()
    assert world.end() == [Status.LISTED]
    assert world.clicks == 1 and world.controller.jobs[0].detail == "Confirmed by you."


@pytest.mark.parametrize(
    ("command", "status", "clicks"),
    [("was_not_saved", Status.LISTED, 2), ("skip_product", Status.UNCERTAIN, 1)],
)
def test_other_answers_to_an_unclear_result(world, command, status, clicks):
    world.trouble["look"] = [NeedsUser("nothing to see")]
    world.start()
    world.until(State.ATTENTION)
    getattr(world.controller, command)()
    assert world.end() == [status]
    assert world.clicks == clicks


def test_an_unclear_result_that_is_set_aside_stays_uncertain(world):
    world.trouble["look"] = [NeedsUser("nothing to see")]
    assert world.start(when_stuck=WhenStuck.SET_ASIDE).end() == [Status.UNCERTAIN]


def test_a_refused_form_may_be_sent_again(world):
    world.trouble["look"] = [PageRefused("Please fill in: Size"), None]
    world.start()
    world.until(State.ATTENTION)
    assert world.question() is Question.REFUSED
    assert world.stored[-1] == ("job1", Status.WORKING)  # the page said nothing was saved
    world.controller.try_again()
    assert world.end() == [Status.LISTED]
    assert world.clicks == 2


def test_an_old_refusal_that_is_still_visible_proves_nothing(world, monkeypatch):
    monkeypatch.setattr(controller_module, "OLD_MESSAGE_SECONDS", 0.5)
    old = "Please fill in: Size"
    world.trouble["look"] = [PageRefused(old), PageRefused(old), None]
    world.start()
    world.until(State.ATTENTION)
    world.controller.try_again()
    assert world.end() == [Status.LISTED]  # it waited until the old message was gone
    assert world.clicks == 2


def test_a_refusal_that_never_changes_is_a_question_for_the_user(world, monkeypatch):
    monkeypatch.setattr(controller_module, "OLD_MESSAGE_SECONDS", 0.3)
    world.trouble["look"] = [PageRefused("Please fill in: Size")] * 9
    world.start()
    world.until(State.ATTENTION)
    world.controller.try_again()
    world.wait_for(lambda: world.question() is Question.RESULT)
    assert world.clicks == 2


# --- Rhythm ---------------------------------------------------------------


def test_the_agent_waits_between_products_and_the_wait_can_be_cut_short(world):
    world.start(2, seconds_between_products=30)
    world.until(State.WAITING)
    assert world.events[-1].until is not None
    nothing_happens(world)
    world.controller.pause()
    world.until(State.PAUSED)
    world.controller.resume()
    world.until(State.WAITING)
    assert world.events[-1].until is not None  # the countdown is back
    world.controller.continue_now()
    assert world.end() == [Status.LISTED, Status.LISTED]


def test_stop_does_not_wait_for_the_next_product(world):
    world.start(2, seconds_between_products=30)
    world.until(State.WAITING)
    world.controller.stop()
    assert world.end() == [Status.LISTED, Status.PENDING]


def test_a_pause_after_a_number_of_products(world):
    world.start(3, pause_after=2)
    world.until(State.PAUSED)
    assert world.clicks == 2
    assert "2 products" in next(
        e.text for e in reversed(world.events) if isinstance(e, StateChanged)
    )
    world.controller.resume()
    assert world.end() == [Status.LISTED] * 3


# --- Anything can happen --------------------------------------------------


@pytest.mark.parametrize("seed", range(80))
def test_whatever_the_user_presses_no_product_is_saved_twice(world, seed):
    """Random commands and random problems, at random moments."""
    import random

    chance = random.Random(seed)
    world.trouble = {
        "Title=T1": chance.choices([None, NeedsUser("n"), SurfaceClosed("g")], k=3),
        "Brand=x": chance.choices([None, None, NeedsUser("n"), SurfaceClosed("g")], k=6),
        "CLICK": [],
        "look": chance.choices([None, None, NeedsUser("n"), SurfaceClosed("g")], k=6),
    }
    world.unreachable = chance.choices(["", "", "", "No connection."], k=6)
    clicked, incomplete = [], []
    original = world.click_button

    def click_button(*names, before_click, at_top):
        def note():
            before_click()
            job = world.controller._job_now
            clicked.append(job.id)
            assert job.id not in by_hand, "saved a second time"
            left = any(step.detail.startswith("left to you") for step in job.steps)
            if world.filled != {"Title", "Brand"} and not left:
                incomplete.append((job.id, set(world.filled)))

        return original(*names, before_click=note, at_top=at_top)

    world.click_button = click_button
    by_hand = set()

    def save_by_hand():
        """The user has the browser and presses Save. The page after that is a new one."""
        controller = world.controller
        with controller._changed:  # so that nothing happens in between, like in the real app
            step = controller._step_now
            has_it = controller._hold is State.MANUAL and controller.state is State.MANUAL
            has_it |= controller.state in (State.ATTENTION, State.APPROVAL)
            in_form = step and step.text.startswith(("Enter", "Press", "Your approval"))
            if has_it and in_form and not controller._answer:
                world.reload()
                by_hand.add(controller._job_now.id)

    world.start(3, approve_each=chance.random() < 0.5, technical_retries=2)
    commands = [
        world.controller.pause,
        world.controller.take_control,
        world.controller.resume,
        world.controller.resume,
        world.controller.approve,
        world.controller.try_again,
        world.controller.leave_as_it_is,
        world.controller.skip_product,
        world.controller.continue_now,
    ]
    end = time.monotonic() + 0.5
    while world.thread.is_alive() and time.monotonic() < end:
        chance.choice(commands)()
        if chance.random() < 0.03:
            world.reload()
        if chance.random() < 0.06:
            save_by_hand()
        time.sleep(chance.random() * 0.002)
    world.controller.stop()
    statuses = world.end()
    # Nobody said "it was not saved", so every product was sent at most once.
    assert len(clicked) == len(set(clicked))
    assert incomplete == [] and not by_hand & set(clicked)
    for job, status in zip(world.controller.jobs, statuses, strict=True):
        assert status not in (Status.WORKING, Status.SUBMITTING)
        if job.id in clicked:
            assert status in (Status.LISTED, Status.UNCERTAIN)
        else:
            assert status is not Status.LISTED or job.detail == "Saved by you."
