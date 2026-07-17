# 05 — UI & UX Layer

[← Adding a Machine](04-adding-a-machine.md) · [Index](README.md) · Next: [Running, Testing & Debugging →](06-running-testing-debugging.md)

Everything visible lives on **`aw`**, the [`ApplicationWindow(QMainWindow)`](../src/artisanlib/main.py#L1409)
— all ~28.5k lines of it. This document explains how the window is built, the two competing UI styles,
the custom widget library, theming/dark mode, UI modes, and internationalization. For *ideas on how to
improve it*, see [doc 07](07-ui-ux-improvements.md).

---

## 1. The main window

`class ApplicationWindow(QMainWindow)` uses a large `__slots__` ([`main.py:1460`](../src/artisanlib/main.py#L1460))
and declares ~50 `pyqtSignal`s ([`:1411`](../src/artisanlib/main.py#L1411)) for cross-thread UI updates.

```mermaid
flowchart TB
    MB["QMenuBar — rebuilt per UI mode via set_menu()"]
    TB["VMToolbar (matplotlib NavigationToolbar subclass)"]
    subgraph central["central widget (main_widget)"]
        GRAPH["MplCanvas — the roast graph"]
        LCDS["temperature LCDs: time · ET · BT · ΔET · ΔBT · PID SV · PID%"]
        PHASES["phases LCDs: TP · DRY · MAI · DEV"]
        BTNS["event buttons: CHARGE · DRY · FCs · FCe · SCs · SCe · DROP · COOL · EVENT · CONTROL"]
        SLIDERS["4 event sliders"]
        EXTRA["up to 10 rows of extra event buttons"]
    end
    MB --- central
    TB --- central
```

**Menus** are built with a per-mode factory: `create_file_menu`/`create_edit_menu`/`create_roast_menu`/
`create_config_menu`/`create_tools_menu`/`create_view_menu`/`create_help_menu`
([`main.py:4377`+](../src/artisanlib/main.py#L4377)). `set_menu(ui_mode)`
([`:4542`](../src/artisanlib/main.py#L4542)) calls `menuBar().clear()` and reassembles the whole bar —
**the menu bar is rebuilt from scratch every time the UI mode changes** (a rebuild-vs-toggle choice
flagged in [doc 07](07-ui-ux-improvements.md)).

**LCDs** — seven main `QLCDNumber`s created at [`main.py:3392`](../src/artisanlib/main.py#L3392):
`lcd1`=time, `lcd2`=ET, `lcd3`=BT, `lcd4/5`=RoR ET/BT, `lcd6`=PID SV, `lcd7`=PID duty%. Colors come from
`lcdpaletteF`/`lcdpaletteB` and are applied via inline stylesheets. Up to `nLCDS = 10` extra LCD pairs
are created in a loop ([`:3845`](../src/artisanlib/main.py#L3845)). The `ArtisanLCD()` helper
([`:7743`](../src/artisanlib/main.py#L7743)) builds a standard flat-segment LCD.

**Event buttons** ([`main.py:3284`+](../src/artisanlib/main.py#L3284)) — `buttonCHARGE`, `buttonDROP`,
`buttonDRY`, `buttonCOOL`, `buttonFCs/FCe/SCs/SCe`, `buttonCONTROL` (PID), `buttonEVENT`, and SV ±5/±10/±20.
Each `clicked.connect`s to a handler on `aw.qmc`.

**Layout** is hand-built from nested `QHBoxLayout`/`QVBoxLayout` (no `.ui` file for the main window):
`level1layout`, `level3layout`, `LCDlayout`, `lowerbuttondialogLayout`, and ten near-identical
`e1..e10buttonbarLayout` blocks ([`:3643`](../src/artisanlib/main.py#L3643)).

**Toolbar** — `VMToolbar(NavigationToolbar)` ([`:741`](../src/artisanlib/main.py#L741)) subclasses
matplotlib's navigation toolbar and customizes Home/Back/Forward/Pan/Zoom plus Plus/Subscription
buttons. `set_toolbar(ui_mode)` ([`:4569`](../src/artisanlib/main.py#L4569)) adds line-config in EXPERT mode.

---

## 2. Two ways UI is built (and why it matters)

### 2a. Hand-written imperative PyQt — the majority

The base classes are in [`dialogs.py`](../src/artisanlib/dialogs.py):

- `ArtisanDialog(QDialog)` ([:39](../src/artisanlib/dialogs.py#L39)) — OK/Cancel button box,
  Ctrl+. / Ctrl+W / ESC shortcuts, `WA_DeleteOnClose`. The base for most dialogs.
- `ArtisanResizeablDialog(ArtisanDialog)` ([:125](../src/artisanlib/dialogs.py#L125)) — adds
  min/max buttons on Windows.
- Plus `ArtisanMessageBox`, `HelpDlg`, `ArtisanInputDialog`, `ArtisanComboBoxDialog`, `tareDlg`, …

These dialogs are **large and hand-coded**: `roast_properties.py` (5,944 lines), `events.py` (4,008),
`devices.py` (5,031), `pid_dialogs.py` (4,822), `alarms.py` (1,170), `colors.py` (964). Building UI,
business logic, and I/O are interleaved in one class each.

### 2b. Qt Designer `.ui` → generated `uic/*.py` — five dialogs

```mermaid
flowchart LR
    UI["ui/*.ui (XML, edit in Qt Designer)"] -->|"pyuic6 (build-derived)"| UIC["uic/*.py (generated — do not edit)"]
    UIC -->|"import Ui_… ; setupUi(self)"| CODE["Python dialog wraps it + adds logic"]
```

| `.ui` file | Generated | Used by |
|-----------|-----------|---------|
| `SliderCalculatorDialog.ui` | `uic/SliderCalculatorDialog.py` | [`events.py:3925`](../src/artisanlib/events.py#L3925) |
| `EnergyWidget.ui` (largest, 108 KB) | `uic/EnergyWidget.py` | [`roast_properties.py:2896`](../src/artisanlib/roast_properties.py#L2896) |
| `SetupWidget.ui` | `uic/SetupWidget.py` | [`roast_properties.py:585`](../src/artisanlib/roast_properties.py#L585), `:4179` |
| `MeasureDialog.ui` | `uic/MeasureDialog.py` | [`roast_properties.py:5936`](../src/artisanlib/roast_properties.py#L5936) |
| `BlendDialog.ui` | `uic/BlendDialog.py` | [`plus/blend.py:128`](../src/plus/blend.py#L128) |

**Workflow:** edit the `.ui` in Qt Designer → run `build-derived.sh` / `build-derived-win.bat`
(runs `pyuic6 -o uic/<name>.py -x ui/<name>.ui`) → the generated `Ui_…` class is imported and wrapped.
See [doc 06 §8](06-running-testing-debugging.md).

> **Inconsistency to know:** the generated widgets **skip Qt's translation flow** — e.g.
> `SetupWidget.py` has `retranslateUi(): pass` and text is hard-set in `setupUi` (`setText("Duration")`).
> Translation for these is done manually in Python after `setupUi`. This is a known rough edge (doc 07).

---

## 3. Custom widget library

[`widgets.py`](../src/artisanlib/widgets.py) — Qt subclasses that add signals/behavior:

- Inputs: `MyQComboBox`, `MyContentLimitedQComboBox`, `MyQDoubleSpinBox`, `MyQTableWidget` +
  type-aware `MyTableWidgetItem*` (correct sorting).
- `SliderUnclickable(QSlider)` — disables click-to-jump.
- Clickables: `MyQLabel`, `ClickableQLabel`, `ClickableQGroupBox`, `ClickableTextEdit`,
  `ClickableQLineEdit`, `ClickableLCDFrame`.
- `MyQLCDNumber(QLCDNumber)` — adds `clicked/left_clicked/right_clicked/double_clicked` signals.
- Event-button hierarchy: `EventPushButton` → `MajorEventPushButton` → `AnimatedMajorEventPushButton`
  (animated); plus `MinorEventPushButton`, `AuxEventPushButton`. Styled from
  [`event_button_style.py`](../src/artisanlib/event_button_style.py).

Other widget modules:

- [`qcheckcombobox.py`](../src/artisanlib/qcheckcombobox.py) — `CheckComboBox` (multi-select dropdown
  with checkboxes); used only in [`comparator.py:1039`](../src/artisanlib/comparator.py#L1039) to pick
  multiple profiles.
- [`large_lcds.py`](../src/artisanlib/large_lcds.py) — pop-out enlarged LCD windows (`LargeMainLCDs`,
  `LargeDeltaLCDs`, `LargePIDLCDs`, `LargeExtraLCDs`, `LargePhasesLCDs`, `LargeScaleLCDs`) for reading
  at a distance. Opened via View ▸ (Ctrl+L).
- [`weblcds.py`](../src/artisanlib/weblcds.py) — serves the LCD readout over a browser via an aiohttp
  WebSocket server (`WebLCDs`), for phones/tablets on the same network.
- [`notifications.py`](../src/artisanlib/notifications.py) — system-tray notifications
  (`NotificationManager` using `QSystemTrayIcon`).

---

## 4. Theming, colors & dark mode

**Dark mode** uses Qt ≥6.5's `QStyleHints.colorScheme()`:

- Detected in `class Artisan` — `self.darkmode` ([`main.py:268`](../src/artisanlib/main.py#L268)),
  compared to `Qt.ColorScheme.Dark`, and **updated live** via the `colorSchemeChanged` signal.
- Windows/Linux use the **Fusion** style to get proper dark-mode support
  ([`main.py:695`](../src/artisanlib/main.py#L695)).
- Applied through many `if self.app.darkmode:` branches (text color, transparent canvas on macOS dark,
  white/black toolbar icons at [`:6552`](../src/artisanlib/main.py#L6552)).

**Themes (`.athm`)** live in [`includes/Themes/Artisan/`](../src/includes/Themes/) (Default, Classic,
Clean, Focus, Midnight, Twilight, Aillio) — QSettings/INI files of serialized colors. The Themes menu
is populated by `populateListMenu('Themes','.athm', …)` and applied via `openThemeSettings`
([`main.py:6197`](../src/artisanlib/main.py#L6197)) → `loadSettings(theme=True)` → `qmc.redraw(True)`.

**Colors flow to both matplotlib and Qt.** Graph colors come from `qmc.palette` (`bt`, `et`, `deltabt`,
`deltaet`, `background`, `canvas`, `markers`, `text`, `timeguide`, …). `updateCanvasColors()`
([`main.py:6507`](../src/artisanlib/main.py#L6507)) syncs the figure and the Qt widgets. Qt widget
styling uses inline QSS templates: [`event_button_style.py`](../src/artisanlib/event_button_style.py)
(gradients per button state) and [`slider_style.py`](../src/artisanlib/slider_style.py).

> Colors are largely **hard-coded hex spread across many files** rather than centralized design tokens
> — a maintenance cost detailed in [doc 07](07-ui-ux-improvements.md).

---

## 5. UI modes (v4.0.0)

`class UI_MODE(IntEnum)` ([`main.py:1397`](../src/artisanlib/main.py#L1397)): `EXPERT=1`, `DEFAULT=2`,
`PRODUCTION=3`. Default is `DEFAULT`; stored under the `'UI_mode'` setting.

- Mode menu actions → `setProductionMode`/`setDefaultMode`/`setExpertMode`
  ([`:4578`+](../src/artisanlib/main.py#L4578)).
- `set_ui_mode(ui_mode)` ([`:4603`](../src/artisanlib/main.py#L4603)) updates checkmarks and calls
  `set_menu` + `set_toolbar`.
- Effects: **Production** hides the Tools menu and trims View/Help; **Expert** unlocks toolbar
  line-config and the error/message/serial logs.

---

## 6. Internationalization (i18n)

- Strings use `QApplication.translate('<context>', '<text>')` throughout (`'Menu'`, `'Button'`,
  `'Tooltip'`, `'Label'`, `'Message'` contexts). No `_n()` plural forms are used.
- Translations load at [`main.py:28247`](../src/artisanlib/main.py#L28247): Qt base translations, then
  `artisan_<locale>.qm` from [`translations/`](../src/translations/).
- Switching language **requires a restart** — `changelocale()`
  ([`main.py:25850`](../src/artisanlib/main.py#L25850)) saves the locale and closes the app.
- **30 languages** ship (`.ts` source + compiled `.qm`), **including Vietnamese**
  (`artisan_vi.ts` / `artisan_vi.qm`).
- Update flow: `pylupdate6pro.py` reads `artisan.pro` (SOURCES + TRANSLATIONS), runs `pylupdate6` to
  refresh `.ts`, then `lrelease` compiles `.ts → .qm`. See [`wiki/HowToImproveTranslations.md`](../wiki/HowToImproveTranslations.md)
  and [doc 06 §8](06-running-testing-debugging.md).

---

## 7. Where to hook a new UI element

| You want to add… | Do this |
|------------------|---------|
| A menu item / action | Add it in the relevant `create_*_menu` factory ([`main.py:4377`+](../src/artisanlib/main.py#L4377)); gate by `ui_mode` if needed |
| A simple new dialog | Subclass `ArtisanDialog`/`ArtisanResizeablDialog` ([`dialogs.py`](../src/artisanlib/dialogs.py)); hand-build the layout |
| A **complex** new dialog | Prefer a Qt Designer `.ui` → `uic/` (fits the newer pattern); wire translation manually |
| A reusable control | Add/extend a class in [`widgets.py`](../src/artisanlib/widgets.py) |
| A new color/theme knob | Add to `qmc.palette` + `updateCanvasColors()` + the `.athm` schema and [`colors.py`](../src/artisanlib/colors.py) dialog |
| A translatable string | Wrap in `QApplication.translate(context, text)`, then re-run `pylupdate` (doc 06) |

---

Next: [Running, Testing & Debugging →](06-running-testing-debugging.md) · Improvement ideas: [doc 07](07-ui-ux-improvements.md)
