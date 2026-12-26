"""The agent in the real embedded browser, on the practice copy of TikTok's form."""

import json
import threading

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWebEngineCore import QWebEngineScript

from app.automation.controller import SessionController
from app.automation.form_check import FormCheck
from app.automation.interaction_engine import InteractionEngine
from app.automation.ocr_engine import OcrEngine, find_tesseract
from app.automation.session import (
    Job,
    JobStatus,
    Question,
    SessionOptions,
    SessionState,
    StateChanged,
    StepChanged,
    StepStatus,
)
from app.automation.visual_recognition import Shape, best_text, box_for, look
from app.config import ASSETS_DIR
from app.data.file_manager import FileManager
from app.marketplace.tiktok_adapter import TikTokCopy
from app.schemas.starter_profiles import TIKTOK
from app.ui.browser.browser_panel import BrowserPanel

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(find_tesseract() is None, reason="Tesseract is not installed"),
]

LONG = 110_000  # milliseconds
SAMPLES = ASSETS_DIR.parent / "samples"
PRODUCT = {
    "images": ["photos/jar.jpg", "photos/jar-open.jpg"],
    "title": "Amber storage jar with lid, 34 fl oz",
    "category": "Kitchen & Dining > Food Storage > Jars",
    "brand": "Clayworks",
    "description": "Keeps coffee, tea or flour fresh and dark.\nThe lid closes tightly.",
    "price": "22.90",
    "list_price": "26.00",
    "quantity": "18",
    "sku": "KP-03",
    "identifier": "036000291452",
    "carcinogens": "No",
    "reproductive": "Yes",
    "dangerous": "Not sure",
    "package_weight": "1.9",
    "package_length": "6",
    "package_width": "5",
    "package_height": "9.5",
}


class Desk(QObject):
    """A browser, an agent, and a user who answers questions as told."""

    event = Signal(object)

    def __init__(self, qtbot, folder):
        super().__init__()
        self.qtbot, self.folder = qtbot, folder
        self.panel = BrowserPanel(folder / "browser")
        self.steps, self.questions, self.answers = {}, [], []
        self.controller = None
        self.event.connect(self._happened)

    def _happened(self, event):
        if isinstance(event, StepChanged):
            self.steps[event.step.text] = event.step
        elif isinstance(event, StateChanged) and event.question:
            self.questions.append(event)
            getattr(self.controller, self.answers.pop(0) if self.answers else "stop")()

    def engine(self, adapter):
        def make(checkpoint):
            return InteractionEngine(
                self.panel.surface,
                OcrEngine(),
                checkpoint=checkpoint,
                obstacle=adapter.obstacle,
                patience=5,
            )

        return make

    def list(self, *fields, options="", answers=(), size=(1120, 780), **changes):
        """Fill in these fields of the product, or all of them. Returns the final status."""
        self.panel.resize(*size)
        self.panel.show()
        self.answers = list(answers)
        values = {key: PRODUCT[key] for key in fields or PRODUCT} | changes
        job = Job("job", None, 2, "Jar", values, SAMPLES)
        adapter = TikTokCopy(options)
        self.controller = SessionController(
            [job],
            TIKTOK,
            adapter,
            self.panel.surface,
            self.engine(adapter),
            FileManager(self.folder / "photos"),
            self,
            SessionOptions(approve_each=False),
            self.event.emit,
        )
        self.panel.lock()
        self.run(self.controller.run)
        return job.status

    def run(self, work):
        done = []
        thread = threading.Thread(target=lambda: done.append(work()))
        thread.start()
        self.qtbot.waitUntil(lambda: bool(done), timeout=LONG)
        thread.join()
        self.qtbot.wait(50)
        return done[0]

    def ask(self, script):
        """What the page really contains, without going through the agent."""
        found = []
        world = QWebEngineScript.ScriptWorldId.MainWorld.value
        self.panel.page.runJavaScript(f"JSON.stringify({script})", world, found.append)
        self.qtbot.waitUntil(lambda: bool(found))
        return json.loads(found[0])

    @property
    def form(self):
        return self.ask("({...formValues, photos: formValues.photos.map(p => p.name), saves})")

    # the store
    def save_job(self, job):
        pass

    def save_step(self, job, step):
        pass

    def finish(self, state):
        pass


@pytest.fixture
def desk(qtbot, tmp_path):
    result = Desk(qtbot, tmp_path)
    yield result
    result.panel.shut_down()
    result.panel.close()
    result.panel.deleteLater()
    qtbot.wait(50)


EXPECTED = {
    "photos": ["jar.jpg", "jar-open.jpg"],
    "name": PRODUCT["title"],
    "category": PRODUCT["category"],
    "brand": "Clayworks",
    "description": PRODUCT["description"],
    "price": "22.90",
    "list_price": "26.00",
    "stock": "18",
    "sku": "KP-03",
    "code": "036000291452",
    "carcinogens": "No",
    "repro": "Yes",
    "dangerous": "Not sure",
    "weight": "1.9",
    "package_length": "6",
    "package_width": "5",
    "package_height": "9.5",
    "savedAs": "draft",
    "saves": 1,
}


def test_a_whole_product_becomes_one_draft(desk):
    """The page suggests a wrong category, a weight and sizes. All of them are replaced."""
    assert desk.list() is JobStatus.LISTED
    assert desk.form == EXPECTED
    assert desk.questions == []
    assert {step.status for step in desk.steps.values()} == {StepStatus.COMPLETED}


def test_the_same_in_a_narrow_window_with_a_photo_menu_and_no_hints(desk):
    assert desk.list(options="menu=1&plain=1", size=(880, 700)) is JobStatus.LISTED
    assert desk.panel.view.zoomFactor() < 0.85
    assert desk.form == EXPECTED


@pytest.mark.parametrize(
    ("gate", "message"),
    [("signin", "sign in"), ("security", "security check"), ("busy", "limits")],
)
def test_the_agent_stops_where_a_person_is_needed(desk, gate, message):
    assert desk.list("title", options=f"gate={gate}") is JobStatus.PENDING
    (question,) = desk.questions
    assert question.state is SessionState.ATTENTION and question.question is Question.REFUSED
    assert message in question.text


def test_a_page_that_says_nothing_is_saved_only_once(desk):
    answers = ["try_again", "skip_product"]
    status = desk.list("title", "price", options="result=silent", answers=answers)
    assert status is JobStatus.UNCERTAIN
    assert [item.question for item in desk.questions] == [Question.RESULT] * 2
    assert desk.form["saves"] == 1


def test_a_missing_price_is_reported_and_nothing_counts_as_saved(desk):
    assert desk.list("title", answers=["skip_product"]) is JobStatus.SKIPPED
    assert "Enter the price" in desk.questions[0].text
    assert desk.form["saves"] == 0


@pytest.mark.parametrize(
    ("category", "message"),
    [
        ("Kitchen & Dining > Food Storage > Barrels", "no “Barrels” in “Food Storage”. It offers"),
        ("Jars", "not a complete category"),
    ],
)
def test_a_category_is_never_guessed(desk, category, message):
    desk.list("title", "price", category=category)
    assert message in desk.questions[0].text


def test_photos_that_are_there_already_are_not_added_twice(desk):
    adapter = TikTokCopy("plain=1")
    desk.panel.resize(1120, 780)
    desk.panel.show()
    desk.panel.lock()
    engine = desk.engine(adapter)(lambda: None)
    names = ("Upload main image", "Upload image", "Local file")
    files = [SAMPLES / "photos" / f"{name}.jpg" for name in ("jar", "jar-open", "bowl")]

    def work():
        desk.panel.surface.open(adapter.new_listing_address(TIKTOK, {}))
        engine.upload_to_tiles(*names, files[:2])
        engine.upload_to_tiles(*names, files[:2], again=True)
        return engine.upload_to_tiles(*names, files, again=True)

    assert desk.run(work) == "3 photos recognised on screen"
    assert desk.form["photos"] == ["jar.jpg", "jar-open.jpg", "bowl.jpg"]


def test_a_category_far_down_a_list_is_found(desk):
    desk.list("title", "price", category="Garden > Planters > Outdoor Planters")
    assert desk.form["category"] == "Garden > Planters > Outdoor Planters"


def change_page(desk, script):
    """Change the copy each time it has loaded."""
    code = QWebEngineScript()
    code.setSourceCode(script)
    code.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
    code.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    desk.panel.page.scripts().insert(code)


def test_a_weight_in_another_unit_is_not_typed_in(desk):
    change_page(desk, "$('weight').parentNode.firstChild.textContent = 'Kilogram (kg)'")
    desk.list("title", "package_weight")
    assert "should be in Pound (lb), but the field shows “Kilogram" in desk.questions[0].text
    assert desk.form["weight"] == "0.43"


def test_sizes_are_not_guessed_when_the_boxes_say_nothing(desk):
    change_page(
        desk,
        "for (const s of ['length','width','height']) $('package_' + s).placeholder = ''",
    )
    sizes = [key for key in PRODUCT if key.startswith("package_") and key != "package_weight"]
    desk.list("title", *sizes)
    text = desk.questions[0].text
    assert "do not say which is which" in text and "length 6 inch, width 5 inch" in text


def test_the_check_finds_every_field_and_changes_nothing(desk, qtbot):
    adapter = TikTokCopy()
    desk.panel.resize(1120, 780)
    desk.panel.show()
    desk.panel.lock()
    desk.run(lambda: desk.panel.surface.open(adapter.new_listing_address(TIKTOK, {})))
    before = desk.form
    check = FormCheck(TIKTOK, adapter, desk.engine(adapter), desk.event.emit)
    report = desk.run(check.run)
    assert report.missing == () and report.found == 16
    assert "Nothing was clicked or typed" in report.summary
    assert desk.form == before
    assert desk.ask("document.activeElement === document.body")


@pytest.mark.parametrize("size", [(880, 640), (1180, 780)])
def test_labels_are_found_wherever_the_page_happens_to_be(desk, qtbot, size):
    """At some positions, the round help signs used to be read as part of the label."""
    adapter, reader = TikTokCopy(), OcrEngine()
    desk.panel.resize(*size)
    desk.panel.show()
    desk.run(lambda: desk.panel.surface.open(adapter.new_listing_address(TIKTOK, {})))
    desk.run(lambda: desk.panel.surface.fit(adapter.page_width))
    zoom, seen = desk.panel.view.zoomFactor(), 0
    labels = {"Product name": 90, "Category": 90, "Retail price": 90, "Stock": 90, "Seller SKU": 90}
    where = (
        "[...document.querySelectorAll('.label, th')].map(e => "
        "[e.textContent.replace('?', '').trim(), e.getBoundingClientRect().top])"
    )
    for position in (*range(150, 420, 37), *range(1080, 1400, 41)):
        desk.ask(f"(scrollTo(0, {position}), 1)")
        qtbot.wait(60)
        view = look(desk.run(desk.panel.surface.capture), reader)
        for text, top in desk.ask(where):
            if text in labels and 4 < top * zoom < view.frame.size.height - labels[text]:
                hits = best_text(text, list(view.texts))
                assert len(hits) == 1, f"{text} at {position}: {[t.text for t in view.texts]}"
                assert box_for(hits[0].area, view, Shape(reach=90)), f"{text} at {position}"
                seen += 1
    assert seen > 25
