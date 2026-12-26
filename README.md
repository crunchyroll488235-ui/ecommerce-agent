# Listing Agent

A desktop app that fills in e-commerce listings from a spreadsheet, using
computer vision in a browser you can watch and take over at any time.

**Status: all 8 phases are built.** The app is ready for careful tests with a real shop,
but **it has not been tried on the real TikTok page yet**. The chapter "TikTok Shop, United
States" in the guide describes how to begin, with one product and one draft.

- **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)** explains how to use the app. It is also inside
  the app: choose Help, or press F1.
- **This file** is about installing it and working on the code.

The design, the reasons behind it and the risks are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Set up

You need Python 3.11 or newer. Check with `python --version` (on macOS and Linux
the command may be `python3`).

**1. Create a virtual environment.** This is Python's version of `node_modules`: a
folder that holds this project's packages, separate from everything else.

```bash
python -m venv .venv
```

**2. Turn it on.** Do this in every new terminal. Your prompt then starts with `(.venv)`.

Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

macOS and Linux:

```bash
source .venv/bin/activate
```

**3. Install the packages.** This is `npm install`, and `requirements-dev.txt` is the
part of `package.json` that lists dependencies.

```bash
pip install -r requirements-dev.txt
```

**4. Install Tesseract**, the program that reads text from the screen. The app starts
without it, but the agent does not. Use the
[Windows installer](https://github.com/UB-Mannheim/tesseract/wiki),
`brew install tesseract` on macOS, or `sudo apt install tesseract-ocr` on Ubuntu.
The dashboard shows whether the app has found it.

## Run

```bash
python -m app
```

Your settings, database and logs are kept in your user folder. The Settings screen
shows where. To try something without touching them, use another folder:

```bash
python -m app --data-dir ./data
```

Keyboard: `Ctrl+1` to `Ctrl+9` open the screens in sidebar order (`Cmd` on macOS).

## Try the sample spreadsheets

Open **New Listing Session** and use the files in the `samples` folder. Everything
in them is invented.

| File | Profile | What it shows | Expected result |
|---|---|---|---|
| `kitchen_clean.xlsx` | General | A tidy file. SKUs keep their leading zeros, two image columns are combined | 12 ready |
| `clothing_messy.xlsx` | General | Title rows, a blank row, a hidden sheet, duplicates, missing and unclear values | 4 ready, 7 need attention |
| `electronics_europe.csv` | General | Semicolons, decimal commas (`1.299,00 €`) and an older text format | 5 ready |
| `clothing_dropdowns.xlsx` | Clothing | Dropdown values the profile does not know, and fields that depend on the category. Choose Women, Shoes, Used - Like New, then Trainers | 6 ready, 2 need attention |
| `kitchen_photos.xlsx` | Home products | Made for the practice shop: its photos are in `samples/photos` | 4 ready |
| `tiktok_home.xlsx` | TikTok Shop US | Made for the practice copy of TikTok's form. Its categories are invented and only exist there | 3 ready, 1 needs attention |

The `example.com` photo links in the first four samples do not exist, so the agent will tell
you that it could not download them. Use `kitchen_photos.xlsx` to try a full session.

## Check the code

```bash
pytest
```

```bash
ruff check .
```

```bash
mypy
```

`pytest` runs the tests, `ruff` is the ESLint of Python, and `mypy` checks types,
like `tsc`. The tests draw windows in memory, so nothing pops up. All of them together
take about 17 minutes. To leave out the ones that run the agent in a real browser:

```bash
pytest -m "not browser"
```

## Find your way around

| Path | What it does |
|---|---|
| `app/main.py` | Starts everything, in order. Read this first |
| `app/ui/` | Everything you see, and the only folder that uses Qt |
| `app/ui/theme.py` | All colours and styles, for light and dark mode |
| `app/ui/navigation.py` | The list of screens |
| `app/ui/background.py` | Runs slow work without freezing the window |
| `app/ui/importing/` | The four steps of New Listing Session |
| `app/ui/profiles/` | The profile editor |
| `app/ui/workspace/` | The Live Agent Workspace: spreadsheet, activity, progress and buttons |
| `app/ui/help_page.py` | Shows `docs/USER_GUIDE.md` inside the app |
| `app/ui/browser/` | The embedded browser, and the bridge between it and the agent |
| `app/automation/` | The agent: seeing, acting and checking. It knows nothing about windows |
| `app/automation/controller.py` | Runs a session: one product at a time, all your buttons, and what happens after a problem |
| `app/marketplace/` | What differs per shop: the practice pages and TikTok Shop US |
| `app/schemas/` | What a listing form is: field types, rules, dependencies, dropdown matching |
| `app/data/` | Reads spreadsheets, matches columns, checks products. No window, no database |
| `app/services/` | Importing, sessions, reports, settings, logging, system checks and the support file |
| `app/database/` | Tables (`migrations.py`) and queries (the `repository` files) |
| `tests/` | One file per area. `test_app_process.py` runs the real app. `test_reliability.py` breaks things on purpose |

## Good to know

- **Only one copy can be open**, so that two agents can never list the same product.
- **Logs** are one file per run, with one JSON object per line. Values that look
  like passwords, tokens or cookies are replaced with `[hidden]`.
- **Backups:** the `backups` folder has a copy of the database from before every upgrade, and
  from before a settings file was loaded. To go back to one, close the app and copy it over
  `listing-agent.db`.
- **If you change a button's name,** change it in the guide too. A test compares them.

## Licences of bundled files

IBM Plex fonts: SIL Open Font License. Lucide icons: ISC License. The full texts are
in `assets/fonts` and `assets/icons`.
