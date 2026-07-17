# 06 — Running, Testing & Debugging

[← UI & UX](05-ui-and-ux.md) · [Index](README.md) · Next: [UI/UX Improvement Backlog →](07-ui-ux-improvements.md)

The practical, command-first reference. **All commands run from `src/`** unless noted. See also
[`wiki/HowToRunFromSource.md`](../wiki/HowToRunFromSource.md) for the venv setup narrative.

---

## 1. Run from source

```bash
cd d:/pet-projects/artisan/src
python -m pip install -r requirements.txt   # PyQt6, numpy, scipy, matplotlib, device libs…
python artisan.py                           # launch
```

- Requires **Python 3.12+** (`pyproject.toml` `requires-python`; CI runs 3.14). Use a **virtualenv**.
- The entry point [`artisan.py`](../src/artisan.py) sets `OMP_NUM_THREADS=1` and
  `OPENPYXL_DEFUSEDXML=False` itself — **no env vars for you to set**.

**Command-line surface** — handled in two places:

`command_utility.handleCommands()` ([`command_utility.py:21`](../src/artisanlib/command_utility.py#L21)):

| Command | Effect |
|---------|--------|
| `python artisan.py -v` / `--Version` | print version, exit (no GUI) |
| `python artisan.py -h` / `--Help` | print help, exit (no GUI) |

> ⚠️ These flags are **case-sensitive** — `--Version`/`--Help` (capital first letter). `-V`,
> `--version`, `--help` are **not** recognized (see `test_command_utility.py`).

A single **path argument** opens by extension ([`main.py:28345`+](../src/artisanlib/main.py#L28345)):

```bash
python artisan.py profile.alog     # open a roast profile
python artisan.py settings.aset    # load settings
python artisan.py alarms.alrm      # load alarms   (.apal palettes, .athm theme also work)
```

URL schemes work too: `artisan://roast/…`, `artisan://profile?url=…`, `file://…`.

**ArtisanViewer** ([`main.py:245`](../src/artisanlib/main.py#L245)) — a read-only second instance.
Single-instance is enforced by `QtSingleApplication`; launching `python artisan.py` **while one
instance is already running** makes the new one start in Viewer mode (restricted: no scheduler, uses
`artisanViewer.log`).

---

## 2. The simulator — develop without hardware

This is the single most useful dev/debug tool. [`simulator.py` `class Simulator`](../src/artisanlib/simulator.py#L32)
replays a recorded profile's `temp1/temp2/timex` (and extra devices) as if it were a live machine.

> **There is no `-simulator` CLI flag.** The simulator is enabled at runtime from the UI.

```
1. python artisan.py
2. Open/locate a recorded .alog profile (File ▸ Open, or pass the path)
3. Tools ▸ Simulator  → pick the .alog to replay
4. Press ON to start acquisition; press START to record the replayed roast
```

Speed control: hold a modifier while clicking **Tools ▸ Simulator** — SHIFT = 1×, ALT = 2×,
CTRL/CMD = 4× (`simulate()` at [`main.py:27993`](../src/artisanlib/main.py#L27993); it stretches
`timeclock.setBase`). The title bar shows `@<speed>x <profile> **` while simulating. Click again
(no modifier) to exit. This exercises the whole record/alarm/PID pipeline offline.

---

## 3. Logging & debugging

**Config:** [`includes/logging.yaml`](../src/includes/logging.yaml), loaded via `logging.config.dictConfig`
([`main.py:624`](../src/artisanlib/main.py#L624)). Handlers: `console` (StreamHandler, ERROR) and
`file` (RotatingFileHandler, INFO, ~800 KB × 2 backups).

**Log file location** — inside the Artisan data directory (`getDataDirectory()`), file `artisan.log`
(or `artisanViewer.log`):

| OS | Path |
|----|------|
| Windows | `%localappdata%\artisan-scope\Artisan\artisan.log` |
| macOS | `~/Library/Application Support/artisan-scope/Artisan/artisan.log` |
| Linux | `~/.config/artisan-scope/Artisan/artisan.log` |

```bash
# tail the log live (macOS/Linux)
tail -f ~/Library/Application\ Support/artisan-scope/Artisan/artisan.log
# Windows
notepad %localappdata%\artisan-scope\Artisan\artisan.log
```

**Turn on DEBUG logging:**

- In-app toggle: **ALT+CTRL-click** (or ALT+SHIFT-click) the *Plus* button →
  `debugLogLevelToggle()` ([`util.py:655`](../src/artisanlib/util.py#L655)). State persists in QSettings
  and is restored on next launch (you'll see "debug logging ON").
- Programmatic: `setDebugLogLevel()` / `debugLogLevelActive()` in
  [`util.py`](../src/artisanlib/util.py#L615); `setDeviceDebugLogLevel()` enables DEBUG for `pymodbus`.
- A `DuplicateFilter` ([`main.py:644`](../src/artisanlib/main.py#L644)) suppresses repeated messages —
  but it is **disabled in DEBUG mode**, so debug logs show everything.

**Error handling:** there is **no Sentry**. A global `sys.excepthook`
([`main.py:28064`](../src/artisanlib/main.py#L28064)) logs the exception and shows a dialog inviting the
user to file a GitHub issue (with settings + traceback + per-frame locals). Qt log messages are routed
into the logger via `qt_message_handler`. In-app viewers: **Help ▸ Error / Serial / Message**
([`logs.py`](../src/artisanlib/logs.py)). `suppress_errors.py` provides `suppress_stdout_stderr` to
silence noisy native (C/Fortran) libraries at the file-descriptor level.

---

## 4. Tests

```bash
cd d:/pet-projects/artisan/src
pip install -r requirements-dev.txt          # pytest, pytest-cov/asyncio/mock/datadir, hypothesis…
pytest                                        # run everything (testpaths=test)
pytest test/unitary/artisanlib/test_pid.py    # one file
pytest -k pid                                 # filter by name
pytest -m linux                               # only tests marked for a platform
pytest --cov --cov-report=html                # coverage → .htmlcov/
```

Config: `[tool.pytest.ini_options]` in [`pyproject.toml`](../src/pyproject.toml) (`addopts = "-ra -v"`,
`testpaths = ["test"]`, `pythonpath = ["."]`). [`conftest.py`](../src/conftest.py) registers platform
markers (`darwin`/`linux`/`win32`) and auto-skips off-platform tests.

Suite layout (~53 test files under [`test/`](../src/test/)):

| Folder | What |
|--------|------|
| `test/unitary/artisanlib/` | ~34 unit tests: device drivers & utils (`test_modbus`, `test_s7port`, `test_kaleido`, `test_santoker`, `test_pid`, `test_filters`, `test_comm`, `test_command_utility`, …) |
| `test/unitary/plus/` | cloud layer tests (`test_account`, `test_blend`, `test_roast`, `test_sync`, …) |
| `test/smoke/` | `test_main_smoke.py` — boots `main` with Qt **fully mocked** (no real Qt) |
| `test/sanity/` | `test_load_save.py` — round-trips `.alog`/`.json`/`.csv` against real vendor sample data in `test/sanity/data/` |
| `test/uat/` | `test_pid_uat.py` — a "happy path" roast acceptance test for the PID |
| `test/data/`, `test/sanity/data/` | sample profiles in many vendor formats |

> CI runs pytest on **macOS** (`.github/workflows/pytest.yaml`) because the Ubuntu runner lacks Qt libs.
> The AppVeyor build jobs do **not** run unit tests (that step is commented out).

---

## 5. Linters & type checkers

All configured in [`pyproject.toml`](../src/pyproject.toml). CONTRIBUTING names the four core tools:
ruff + pylint (linters), mypy + pyright (type checkers).

```bash
cd d:/pet-projects/artisan/src
pip install -r requirements-dev.txt

ruff check .          # lint  (rule set E,F,UP,B,A,C4,SIM,RET,PLE… ; line-length 80 ; target py312)
mypy                  # strict type check (disallow_untyped_defs, warn_unreachable, …)
pyright               # second type checker
pylint plus artisanlib
codespell             # spell check
```

Exact CI pylint invocation (matches `.github/workflows/pylint.yaml`):

```bash
pylint --disable=C,R,E0401,E0611 --extension-pkg-allow-list=PyQt6 \
  --load-plugins=pylint.extensions.no_self_use,pylint.extensions.private_import plus artisanlib
```

**pre-commit** ([`.pre-commit-config.yaml`](../.pre-commit-config.yaml)) — hooks: `check-yaml`,
`check-xml`, `end-of-file-fixer`, `trailing-whitespace`, `double-quote-string-fixer`, `check-ast`,
`pyupgrade --py312-plus` (excludes `uic/`, `translations/`, `includes/`, `test/data/`).

```bash
pre-commit install            # install the git hook
pre-commit run --all-files    # run all hooks manually
```

> **Gotcha:** ruff enforces `line-length = 80` while black is configured to `100`. **ruff wins** —
> it's what CI checks.

---

## 6. Continuous integration

**GitHub Actions** ([`.github/workflows/`](../.github/workflows/)), on push/PR to `master`, Python 3.14:

| Workflow | Does |
|----------|------|
| `ruff.yaml` | ruff over `./src` |
| `pylint.yaml` | the pylint command above, on `src/plus` and `src/artisanlib` |
| `mypy.yml` | mypy in `src/` (`fail_on_error: true`) |
| `pytest.yaml` | pytest on **macos-latest** (Qt libs) |
| `codespell.yml` | spell check on `src` |
| `metainfo.yaml` | on `v*` tags: verify the tag matches the version in the Debian `metainfo.xml` |

**AppVeyor** ([`.appveyor.yml`](../.appveyor.yml)) is the **release build** matrix: Windows (VS 2022),
macOS (Ventura, Intel), Linux (Ubuntu 22.04). Each job: set version from the git hash → install →
run the OS build script → collect artifacts (`.exe` / `.dmg` / `.deb`/`.rpm`/`.AppImage`) → upload.

---

## 7. Packaging (release builds)

> The `build-*.sh`/`.bat` scripts are **designed to run on AppVeyor** — they check for `$APPVEYOR`
> and exit early if run locally. To build locally you must call `build-derived*` + `pyinstaller <spec>`
> by hand.

| OS | Script | PyInstaller spec | Output |
|----|--------|------------------|--------|
| Windows | `build-win3-pi.bat` | [`artisan-win.spec`](../src/artisan-win.spec) | NSIS `*-setup.exe` |
| macOS | `build-macos3.sh` | [`artisan-mac.spec`](../src/artisan-mac.spec) | `.app` / `.dmg` |
| Linux | `build-linux.sh` + `build-linux-pkg.sh` | [`artisan-linux.spec`](../src/artisan-linux.spec) | `.AppImage`, `.deb`, `.rpm` |

Notes: a runtime hook (`pyinstaller_hooks/rthooks/pyi_rth_mplconfig.py`) is intentionally empty to stop
matplotlib rebuilding its font cache on every launch. Linux packaging lives in
[`debian/`](../src/debian/) (control files, `artisan.udev` rules for USB/serial access, and the
`metainfo.xml` that the `metainfo.yaml` workflow version-checks).

---

## 8. Generating derived files (`build-derived`)

Run this **after editing any `.ui`, `.ts`, or help `.xlsx`** — the generated files are committed and
consumed at runtime.

```bash
cd d:/pet-projects/artisan/src
export PYUIC=pyuic6
./build-derived.sh          # macOS/Linux
# Windows:
set PYTHON_PATH=<site-packages> && build-derived-win.bat
```

What it does:

1. **Help:** `xlsx_to_artisan_help.py all` → `help/*.py` from `doc/help_dialogs/Input_files/*.xlsx`.
2. **UI:** `pyuic6 -o uic/<name>.py -x ui/<name>.ui` for each `.ui`.
3. **Translations (extract):** `pylupdate6pro.py` (reads `artisan.pro`) → refresh `translations/*.ts`.
4. **Translations (compile):** `lrelease` → `translations/*.qm`.
5. (with an OS arg) zips help/translations/uic into `generated-<os>.zip`.

**Protobuf is NOT part of `build-derived`.** The `*_pb2.py` files are committed; regenerate manually
when you change a `.proto`:

```bash
protoc --python_out=. --pyi_out=. proto/IkawaCmd.proto
```

(`artisan_roast.proto` uses `edition = "2024"`, so it needs a recent protoc matching `protobuf==7.35.1`.)

---

## 9. Cheat sheet

| Task | Command (from `src/`) |
|------|-----------------------|
| Install runtime deps | `pip install -r requirements.txt` |
| Install dev deps | `pip install -r requirements-dev.txt` |
| Run | `python artisan.py` |
| Version / Help | `python artisan.py -v` / `python artisan.py -h` |
| Open a profile | `python artisan.py profile.alog` |
| **Debug without hardware** | run → **Tools ▸ Simulator** → pick `.alog` (SHIFT/ALT/CTRL = 1×/2×/4×) |
| Enable debug log | in-app: ALT+CTRL-click the Plus button |
| Test | `pytest` |
| Test + coverage | `pytest --cov --cov-report=html` |
| Lint | `ruff check .` |
| Type check | `mypy` and `pyright` |
| Spell check | `codespell` |
| Pre-commit | `pre-commit install` then `pre-commit run --all-files` |
| Regenerate derived files | `./build-derived.sh` (Win: `build-derived-win.bat`) |

---

Next: [UI/UX Improvement Backlog →](07-ui-ux-improvements.md)
