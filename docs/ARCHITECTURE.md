# Architecture

This is how the app is built, and why. All eight phases are done. Each section says which
phase it comes from. What is still missing is marked "Not there yet".

## The big picture

```
┌──────────────────────────── app/ui  (PySide6) ────────────────────────────┐
│  Main window · Dashboard · Live workspace · Settings · Logs               │
└───────┬───────────────────────────────────────────────▲───────────────────┘
        │ commands (start, pause, approve…)             │ events (signals)
┌───────▼───────────────────────────────────────────────┴───────────────────┐
│  app/automation   controller = a state machine, one product at a time     │
│                   SEE (screenshot, OpenCV, OCR) → DECIDE → ACT → VERIFY   │
└──┬─────────────────────┬──────────────────────┬───────────────────────────┘
   │ "what is this form?"│ "how does this       │ "what do I type?"
┌──▼───────────┐  ┌──────▼─────────┐  ┌─────────▼──────┐
│ app/schemas  │  │ app/marketplace│  │ app/data       │
│ field rules  │  │ one adapter    │  │ spreadsheets,  │
│ as data      │  │ per platform   │  │ images, queue  │
└──┬───────────┘  └──────┬─────────┘  └─────────┬──────┘
┌──▼─────────────────────▼──────────────────────▼───────────────────────────┐
│  app/services (settings, logging, runs, checks) · app/database (SQLite)   │
└───────────────────────────────────────────────────────────────────────────┘
```

**One rule keeps this manageable: only `app/ui` and `app/main.py` may import
Qt.** Everything below the UI is plain Python that can be tested without a
window. That includes the agent: it asks for a click, and the UI layer performs it. If you know React: `ui` is your components, `services` are your hooks
and API layer, and `database/repository.py` is the only place that knows SQL.
`tests/test_architecture.py` fails if someone breaks the rule.

## From spreadsheet to product (Phase 2, built)

```
file ─► rows of text ─► table ─► column matching ─► checked products ─► library
     spreadsheet.py   table.py  column_mapper.py  product_manager.py   SQLite
```

Each arrow is a plain function that takes data and returns data, so each can be
tested without a window. `import_service.py` runs them in order.

- **Cells stay text until we know what they mean.** Pandas is not used, because it
  guesses types while reading. In a test it turned the SKU `00123` into `123` and the
  brands `NA` and `None` into empty cells. We read cells with `openpyxl`, `xlrd` and
  Python's `csv` instead.
- **Original and cleaned values are stored separately**, so you can always see what
  the file said.
- **Matching looks at names first, then values.** Every suggestion gives its reason,
  and anything uncertain says "Please check".
- **Later copies of a product are held back**, inside a file and across files. You can
  still choose "List it anyway".

Measured with 50,000 products and 15 columns, on Linux with 4 cores: a CSV opens in
about 1 second, an Excel file in about 16, and checking takes about 10. The longest
moment the window did not respond was under 0.5 seconds. Python runs one thread at a
time, so `main.py` makes threads take shorter turns. Without that, the same check
froze the window for 1.6 seconds.

## The agent (Phase 4, built)

**The browser is embedded in the app, using Qt WebEngine, which is a real Chromium.**
You see the actual session, not a picture of one.

Every action is the same loop:

1. **See.** Take a picture of the page. OpenCV finds closed shapes: fields, buttons,
   checkboxes. They are painted over, and OCR reads the text that is left. Reading a
   whole page at once missed a button in 8 of 9 settings, so this order matters.
2. **Decide.** Connect labels and fields by position, the way people read a form. Two
   equally good candidates mean: stop and ask.
3. **Act.** Look once more. If the target has moved, start over. Then send the click or
   the keys to the browser panel.
4. **Verify.** Look again and compare.

| File in `app/automation/` | Job |
|---|---|
| `frame.py` | Pictures and positions. The only place that converts between pixels and points |
| `ocr_engine.py` | Runs Tesseract. Never reads the same picture twice |
| `visual_recognition.py` | Finds fields, labels, ticks and photos in a picture |
| `interaction_engine.py` | Fills in one field of any type, or explains why it cannot |
| `action_verifier.py` | Decides whether an action worked |
| `field_filler.py` | Picks the right action for each field type |
| `session.py` | The words of a session: states, steps, questions, options |
| `controller.py` | Runs a session, and obeys the buttons |
| `surface.py` | What the agent needs from a browser. `app/ui/browser` provides it |

**Two witnesses.** The agent finds and operates everything by looking. To check a value,
it reads the screen and also asks the page what the field contains, without changing
anything. In a test by sight alone, OCR once read `2027-01-15` as `2027-01-19`. If the
two disagree, the page is right. Password fields are never read.

**Who is in control** is one explicit state. While the agent works, real mouse and key
events are kept away from the page. The agent's own events are marked differently, so
they pass. Pages cannot open camera, location or notification requests, and the agent
answers "no" to every question a page asks.

**It only works while you can watch.** If the browser is hidden or minimised, the agent
waits. If another program covers the window, it goes on.

Lessons from testing, each now covered by a test:

- A picture taken right after scrolling can still show the old position. Without the
  second look, the agent would have clicked where something used to be.
- When a list reaches its end, the page behind it scrolls instead.
- Two photos of the same product look 90 % alike. Each preview counts for one photo only.
- Several OCR calls at once slow each other down, so Tesseract gets one thread.

**Not there yet:** calendar pop-ups, pages inside pages (iframes), and labels in other
languages than English.

**Fallback.** Some sign-in pages refuse embedded browsers. Because the agent only knows
`BrowserSurface`, a separate Chrome window could take the panel's place. You can already
check this: open the marketplace in the workspace and sign in yourself.

## Listing profiles (Phase 3, built)

A listing form is described as **data, not code**. Adding a field means editing a
profile, never the automation engine. This is one field, as stored in the database:

```json
{
  "id": "garment_type",
  "label": "Garment type",
  "type": "dropdown",
  "options_by": {
    "field": "category",
    "options": {"Shoes": ["Trainers", "Boots"], "Tops": ["T-shirt", "Shirt"]}
  },
  "required_when": {"field": "category", "values": ["Shoes"]},
  "names": ["product type"]
}
```

| File in `app/schemas/` | Job |
|---|---|
| `field_types.py` | The 14 types, and which settings each one has |
| `listing_schema.py` | Fields, conditions and profiles, and what makes a profile impossible |
| `field_values.py` | One check per type |
| `dropdown_mapper.py` | Finds the option a value stands for |
| `starter_profiles.py` | The four examples |

How a product is filled in:

- **Parents first.** Dependencies are sorted, so Category is settled before Garment
  type, whatever their order in the form. Circles are refused when a profile is saved.
- **An unsettled parent pauses its children.** If "Hats" is not a category, there is one
  message about the category and none about the fields that depend on it.
- **Dropdown matching has three steps:** the same text (ignoring letter case and
  spacing), then a choice you made earlier, then a question to you. The nearest option is
  never picked automatically.
- **Suggestions are strict, because a wrong one is a click away from a wrong listing.** An
  early version suggested "New" for "Like new". Now every word has to be accounted for.
- **Each import keeps a copy of its profile.** Editing a profile never changes earlier
  products by surprise. "Check again" applies the new version, starting from the
  original cells.

The agent reads the real options from the page each time it opens a list. It never
reuses options it read before.

## A session, and who is in control (Phase 5, built)

```
your click ─► controller.pause() ─► mailbox ─► the agent looks into it before every action
the screen ◄─ Qt signal ◄─ StateChanged, JobChanged, StepChanged ◄─ the agent's thread
```

If you know React: the controller is a reducer that runs on its own thread. The window
sends it commands and draws the events it gets back. It never touches the agent's data.

- **There is a check before every click and key press.** That is where Pause, Take control,
  Skip and Stop take effect.
- **The browser is unlocked only when the agent certainly holds still:** during manual
  control, while it asks you something, and after a session. It is locked again the
  moment you press a button that lets the agent go on.
- **After manual control the page may look different,** so the interrupted step starts
  over. Photos that are already there are recognised and not added again.
- **Every answer belongs to one question, and every Skip to one product.** A click that
  comes too late cannot approve or skip the next product.
- **Closing the app during a session asks first.**

## Never listing the same product twice (Phases 5 to 7, built)

Built in Phase 5:

1. Just before the only click on Save, the product is stored as `submitting`.
2. After the click the agent only looks. It never clicks again on its own.
3. A success message means `listed`. A new message about missing values means that
   nothing was saved, and you are asked to correct it. Anything else is a question to you.
4. If the app or the page dies in between, the product becomes `uncertain`, shown as "May
   be listed". It is not offered again.

Tests press random buttons in random order for 80 sessions, with crashes, outages, reloads
and a user who saves by hand in between, and count the saves. Change the number of seeds in
`test_whatever_the_user_presses_no_product_is_saved_twice` to try thousands of them.

Built in Phase 6: on a real marketplace, a product that was saved there, or may have been,
is left out of every later session. It is recognised by its SKU, or by its title if it has
none, also after a new import. You can allow it again in the Automation History.

Built in Phase 7: you settle an uncertain product in the history, after looking in your
shop. The agent does not look there by itself. It would have to know the marketplace's list
of products, which nobody has seen in this app yet, and a wrong "it is not there" would
create a duplicate.

## When something goes wrong (Phase 7, built)

There are three kinds of problems, and each has one owner:

| Kind | Example | What happens |
|---|---|---|
| `_Technical` | Crash, frozen page, lost form | The product starts over, after a wait. The number of tries is limited |
| `_Unreachable` | Website down | The same, then the session holds. The next product would have the same problem |
| `NeedsUser`, `Blocked` | Missing field, security check | A question to you |

**Could it have been saved?** This comes before every retry:

- The agent has pressed Save: never repeated, the product is `uncertain`.
- The user had the browser since the form was opened: asked, because the user may have saved it.
- Otherwise: certainly not saved, so starting over is safe.

**A form can become empty without anyone noticing.** The browser counts how often a page was
loaded. The controller compares that number before and after every field, and again right
before the click on Save. Before Phase 7, a page that reloaded halfway led to a save with
half of the values. A website that sends the browser on before the first field is fine.

**A frozen page never comes back,** and blocks every later page too. After 15 seconds without
an answer the app ends the process of that page, like "End page" in Chrome.

**Steps are stored while they happen** (about 2 ms each), so a crash cannot erase them. A
session that broke off is put right at the next start: `submitting` becomes `uncertain`,
`working` becomes `pending`.

**How it was tested:** a shop on a local web server decides what is really saved. The app is
killed again and again, often within a second of the save. Then the app's memory is compared
with the server's. `tests/test_reliability.py` has a short version of this.

**The last check (Phase 8).** A website can also empty a form without loading a page. So
before your approval, or before saving without it, the agent compares every text it entered
with what the page contains now. `14.50` and `$14.5` count as the same number, but `145.0` does
not. Only texts are compared. Dropdowns, ticks and photos were checked when they were filled in.

## Marketplace adapters (Phase 6, built)

An adapter answers the questions that differ per shop. The controller never contains an
`if marketplace == …`.

| Question | In the adapter |
|---|---|
| Where is an empty form? | `new_listing_address` |
| Which steps fill it in, and how does each field look? | `entries` |
| Which photos are accepted? | `photo_rules` |
| Which button saves, and what proves it? | `save_buttons`, `success`, `refusals` |
| Where may only a person go on? | `obstacle` |
| How wide must the page be? | `page_width` |

**TikTok Shop US** (`tiktok_adapter.py`). The rules, labels and layout come from TikTok's
public guide "How to Add Products to Your Shop" (13 November 2026) and its screenshots.
Known limits of that knowledge:

| Shown in the guide | Not shown, so not assumed |
|---|---|
| All sections, labels and required fields | What the open category and brand lists look like |
| Rules for photos and names | The message after saving a draft |
| The buttons for saving and submitting | The sign-in and security pages |

So there are three safety nets. "Check the form" looks at the real page without touching
it. The first session has one product. And whatever the agent cannot verify, it asks.

**The practice copy** (`assets/practice/seller_form.html`) is built from the same
screenshots. It can also misbehave: a sign-in page, a security check, a silent save. The
parts that the guide does not show are marked as assumptions in that file.

What the real screenshots taught the agent's eyes, each now covered by a test:

- A card around several fields is not one big field. Its labels must stay readable.
- Suggestions can stand between a label and its field. They are tinted, and fields are not.
- The gray header of a table looks like a field too. The row of fields below gives it away.
- A light gray button on a gray page has no outline. Then its text has to be enough.
- Boxes such as length, width and height say what they are only while they are empty. The
  agent empties each one, reads it, and then fills it in.
- Leaving a field can move the whole page just before a click.
- The round help sign behind a label is read as random letters. It is covered first. The
  word "a" looks similar, but has another word right behind it.

Lessons from running it under heavy load, with control taken at random moments:

- A scroll movement needs an end. Otherwise the browser closes the next dropdown.
- A word that was only searched for is not a choice, even if it stands in the field.
- However the app is ended, the agent must not keep waiting for an answer.
- The frame that shows you where the agent works must not be in the agent's own pictures.

**Not there yet:** variations (several SKUs in one listing), videos, size charts, and
multiple warehouses.

## Final polish (Phase 8, built)

**Reports** (`report_service.py`, `report_writer.py`) are written in one move, so a full disk
never leaves half a file. A text that begins with `=` stays a text, because Excel could
otherwise load something from the internet or start a program. Products that may be listed are
not in the sheet for importing again.

**Settings file** (`configuration_service.py`). Everything in it is checked before anything is
changed, and you see the changes first. A copy of the database is made before. Nothing is
deleted. The confirmation that you have read a marketplace's rules is never in the file.

**Diagnostics.** The check for Tesseract reads a small picture, because a version number does
not prove that it can read. The support file replaces your user folder with `~`. It leaves out
the address of your listing form, and its list of sessions has no names of files or products.
The logs inside can mention both, and the app says so.

**Speed,** measured before and after, on Linux with 4 cores:

| What | Before | After |
|---|---|---|
| One product on the TikTok practice copy | 48 s | 38 s |
| Choosing a session in the history, with 50,000 products | 0.7 s | 0.1 s |
| Opening that spreadsheet in the workspace | 3.3 s | 2.1 s |

The agent saves time in two places. If a page was quiet, looks the same, and nobody has
touched it since, it does not wait for it to become quiet again. And it no longer waits for
pictures that never come, see below. Most of the remaining time is waiting on purpose.

**Two faults that only showed on a busy computer.** A test failed in about one of ten runs:
the agent said that an option was missing, although it was in the list.

- The browser sometimes accepts a scroll or a click, but does not draw the result until
  something else asks for a picture. The agent took the still picture for the end of the list.
  Now it asks for a fresh picture after every action (`redraw`), and asks the page whether
  there is room to scroll (`can_scroll`). After that, 145 runs under load had no failure.
- The agent's clicks had no time. So two clicks on the same spot counted as a double click,
  even minutes apart. That marks text, and marked text is hard to read.

## Database

SQLite in one file, using Python's built-in `sqlite3` and plain SQL. The schema
changes through numbered migrations in `app/database/migrations.py`, which run
automatically at startup after a backup copy is made.

Tables are added in the phase that first uses them, so their design comes from
real needs. Phase 1 has `app_settings` and `app_runs`. Phase 2 adds `imports`,
`products` and `saved_mappings`. Phase 3 adds `listing_profiles` and
`option_matches`. Phase 5 adds `automation_sessions`, `listing_jobs` and `action_logs`.
They keep their own copy of names and titles, so the history survives when you remove a
spreadsheet. Phase 6 adds what a product is recognised by, and a list of the example
profiles that were handed out, so that deleted ones do not come back. Phase 7 adds the
number of the try and a picture to each step.

Marketplace passwords are never stored. You sign in yourself inside the browser,
which keeps the session in its own profile folder.

## Differences from the suggested structure

| Suggested | Here | Why |
|---|---|---|
| `data/` and `logs/` in the project | Your user app-data folder | Updating or moving the code cannot erase your data |
| Pandas | Direct cell reading | It changes values while reading, see above |
| PyAutoGUI | Events sent to the embedded browser | Your mouse stays yours, see above |
| All folders created up front | Created when a phase needs them | No empty files pretending to be features |

## Risks

| Risk | Plan |
|---|---|
| **Marketplace rules may not allow this.** TikTok Shop US: the seller terms (15 October 2026) contain no direct ban on filling in your own listings with software, but forbid use "in any manner that is not expressly authorized" in their API section. The general terms forbid automated extraction of data. eBay: news reports quote a ban on all automated access without permission, so there is no eBay adapter. | The user reads the rules and confirms it before the first real session. Written permission from seller support is recommended. The official Excel template for bulk uploads stays an alternative |
| The real form differs from the guide | "Check the form" before the first product, and no step counts without a check |
| Sign-in refuses the embedded browser | Could not be tested without an account. If it happens, `BrowserSurface` allows a separate Chrome window |
| OCR misreads text | Read small boxes, verify every action, stop when unsure |
| The page layout changes | Look for labels and boxes, never fixed positions. Schemas are editable data |
| Screen scaling (125 %, 150 %) shifts clicks | Convert image to screen positions in one place, tested at several scales |
| Duplicate listings after a crash | The `submitting` state above, and a question whenever it is not certain |
| The app ends a frozen page although the computer is only very slow | 15 seconds without any answer. The product starts over, nothing is lost |
| Heavy OCR freezes the window | The agent runs on its own thread, and OCR is a separate program |
