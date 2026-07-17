# 01 — Architecture Overview

[← Back to index](README.md) · Next: [Data Model & Sampling →](02-data-model-and-sampling.md)

This document is the map. It covers the tech stack, the layered architecture, the process &
threading model, the startup lifecycle, and a directory tour. Later documents drill into each layer.

---

## 1. What kind of application is this?

Artisan is a **single-window Qt desktop application** with a **soft-real-time acquisition loop**.
Its three defining characteristics:

1. **Real-time acquisition + plotting.** A dedicated high-priority thread polls the hardware every
   *N* milliseconds; results are marshalled to the GUI thread and drawn with matplotlib blitting.
2. **Very wide hardware support.** ~90 machine brands, dozens of protocols. The device layer is a
   registry of interchangeable "read one sample" functions plus a folder of INI-style machine presets.
3. **Bidirectional.** It doesn't only *read* — it can *control* the machine (software PID, external
   PID, event automation, energy/gas control) by writing back over the same protocols.

---

## 2. Layered architecture

```mermaid
flowchart TB
    subgraph UI["UI layer — main.py, dialogs/*, uic/*"]
        MW["ApplicationWindow (aw)<br/>menus · toolbar · LCDs · buttons · sliders"]
        DLG["~15 large hand-written dialogs<br/>(roast_properties, events, alarms, devices, pid_dialogs…)"]
        UIC["5 Qt-Designer dialogs<br/>ui/*.ui → uic/*.py"]
    end
    subgraph MODEL["Model + render layer — canvas.py"]
        QMC["tgraphcanvas (aw.qmc)<br/>data arrays · state machine · redraw/blit"]
        MPL["MplCanvas (FigureCanvasQTAgg)"]
    end
    subgraph ACQ["Acquisition layer"]
        STH["SampleThread (QThread)"]
        SMP["sampling.py"]
    end
    subgraph DEV["Device layer — comm.py + protocol ports + drivers"]
        SER["serialport (aw.ser) — devicefunctionlist"]
        PROTO["modbusport · s7port · mqttport · wsport · ble_port"]
        DRV["per-machine drivers: santoker · kaleido · orbiter · ikawa · aillio…"]
    end
    subgraph DATA["Persistence + services"]
        ALOG[".alog profiles (util.serialize/deserialize)"]
        PLUS["plus/* — artisan.plus cloud sync (protobuf)"]
    end
    UI <--> MODEL
    MODEL <--> ACQ
    ACQ --> DEV
    MODEL <--> DATA
    DEV --> PROTO
    DEV --> DRV
```

**The dependency rule in practice:** children hold a back-reference `self.aw` to the main window and
call *up* into it via Qt signals. There is no strict layering enforcement — `tgraphcanvas` reaches
into `aw`, dialogs reach into `aw.qmc`, etc. This is the main source of coupling in the codebase.

---

## 3. Process & threading model

Artisan is careful about threading because Qt widgets may only be touched from the GUI thread.

| Thread | Runs | Notes |
|--------|------|-------|
| **GUI / main thread** | The Qt event loop (`app.exec()`), all widget updates, `sample_processing`, `redraw`/`updategraphics` | Everything user-visible happens here |
| **`SampleThread`** (`QThread`) | The polling loop that reads the hardware | `TimeCriticalPriority`; see [`canvas.py` `SampleThread`](../src/artisanlib/canvas.py#L19763) |
| **asyncio loop threads** | Streaming/network drivers (Kaleido, Santoker, Orbiter, IKAWA, WebSocket) | Each `AsyncComm`/`wsport` runs its own asyncio loop in a background thread |
| **BLE / vendor threads** | bleak (BLE), Aillio USB, Phidget callbacks | Managed by their libraries |

**Cross-thread communication is always via `pyqtSignal`.** The acquisition thread never touches a
widget directly — it `emit`s `sample_processingSignal`, which is delivered on the GUI thread. The
codebase also declares ~50 signals on `ApplicationWindow` and ~30 on `tgraphcanvas` for exactly this
marshalling (e.g. `markChargeSignal`, `redrawSignal`, `updategraphicsSignal`).

**Concurrency guards:** shared roast data is protected by Qt semaphores —
`samplingSemaphore`, `profileDataSemaphore`, `updateGraphicsSemaphore`. `sample()` uses
`tryAcquire` (non-blocking) so a slow read never lets two samples overlap.

`OMP_NUM_THREADS=1` is set in [`artisan.py`](../src/artisan.py#L13) to keep numpy single-threaded —
array ops here are small and the thread overhead isn't worth it.

---

## 4. Startup lifecycle

```mermaid
sequenceDiagram
    participant OS
    participant artisan.py
    participant command_utility
    participant main.main()
    participant Artisan(app)
    participant ApplicationWindow(aw)
    OS->>artisan.py: python artisan.py [args]
    artisan.py->>artisan.py: set OMP_NUM_THREADS=1, OPENPYXL_DEFUSEDXML=False
    artisan.py->>command_utility: handleCommands()
    Note over command_utility: -v/--Version, -h/--Help → print & exit
    command_utility-->>main.main(): True (continue to GUI)
    main.main()->>Artisan(app): (already created at module load) QtSingleApplication
    Note over Artisan(app): single-instance check → 2nd instance becomes ArtisanViewer
    main.main()->>ApplicationWindow(aw): ApplicationWindow(...)
    ApplicationWindow(aw)->>ApplicationWindow(aw): build menus, LCDs, buttons, create aw.qmc / aw.ser / ports
    main.main()->>ApplicationWindow(aw): settingsLoad() + show()
    main.main()->>ApplicationWindow(aw): reload last profile OR qmc.reset()
    main.main()->>ApplicationWindow(aw): QTimer.singleShot(700, startPhidgetManager)
    main.main()->>Artisan(app): app.exec()  ← event loop
```

Key entry points:

- [`artisan.py:39`](../src/artisan.py#L39) — the real `__main__`. Runs `command_utility.handleCommands()`
  first (handles `-v`/`-h` sub-commands without booting the GUI), then `main.main()`.
- [`main.py` `main()`](../src/artisanlib/main.py#L28285) — installs the Qt message handler, constructs
  `ApplicationWindow`, loads settings, shows the window, restores the last profile, and enters `app.exec()`.
- [`main.py` `class Artisan(QtSingleApplication)`](../src/artisanlib/main.py#L245) — the `QApplication`
  subclass. Enforces single-instance (a second launch becomes **ArtisanViewer**, a read-only viewer),
  detects dark mode via `QStyleHints.colorScheme()`, and receives files/URLs (`artisan://…`, `file://…`).
- `app` and `aw` are the two global handles. `aw` is not a module global assigned once — it's reached
  via `app.activationWindow()` and, more commonly, via the `self.aw` back-reference every child stores.

**Command-line surface** (see doc 06 for details): `-v`/`--Version`, `-h`/`--Help` (case-sensitive),
and a single path argument that opens by extension (`.alog` profile, `.alrm` alarms, `.apal` palettes,
`.aset` settings, `.athm` theme).

---

## 5. Directory tour (`src/`)

```
src/
├── artisan.py                 # entry point (thin: env setup → command_utility → main.main)
├── artisanlib/                # THE application package (177 .py files, ~117k lines)
│   ├── main.py                # ApplicationWindow (aw) — the main window & app glue  ★
│   ├── canvas.py              # tgraphcanvas (aw.qmc) — data model + renderer        ★
│   ├── comm.py                # serialport (aw.ser) — device facade + registry       ★
│   ├── atypes.py              # TypedDicts describing profile & computed data (the "schema")
│   ├── sampling.py            # sampling helpers
│   ├── async_comm.py          # AsyncComm base class for socket/serial drivers       ★ (extend here)
│   ├── ble_port.py            # BLE infra + ClientBLE base class                      ★ (extend here)
│   ├── modbusport.py s7port.py s7client.py mqttport.py wsport.py   # generic protocols
│   ├── <machine>.py           # per-machine drivers OR profile importers (see doc 03)
│   ├── pid.py pid_control.py pid_dialogs.py   # software PID + Fuji/Delta external PID
│   ├── roast_properties.py events.py alarms.py phases.py axis.py colors.py devices.py … # dialogs
│   ├── widgets.py qcheckcombobox.py large_lcds.py weblcds.py notifications.py         # custom widgets
│   ├── event_button_style.py slider_style.py   # QSS style templates
│   ├── simulator.py           # replay a profile as a fake machine (dev/test)        ★
│   ├── logs.py suppress_errors.py util.py time.py filters.py curves.py statistics.py background.py …
│   └── plus/  → (actually src/plus/)
├── plus/                      # artisan.plus cloud service integration
├── ui/                        # 5 Qt Designer .ui files (XML)
├── uic/                       # generated Python from ui/ (do not edit by hand)
├── proto/                     # protobuf: artisan_roast.proto (cloud sync), IkawaCmd.proto
├── includes/
│   ├── Machines/              # 258 .aset machine presets across ~90 brands  ★ (path-A extension)
│   ├── Themes/                # .athm color themes (Default, Midnight, Twilight, …)
│   ├── logging.yaml           # logging config
│   └── fonts, icons, web templates
├── translations/             # 30 languages: artisan_<lang>.ts + .qm (incl. vi)
├── test/                     # pytest suites: unitary / smoke / sanity / uat / data
├── help/                     # generated in-app help pages
├── pyproject.toml            # ruff / mypy / pylint / pyright / pytest / coverage config
├── requirements*.txt         # runtime & dev dependencies
├── build-derived.sh / .bat   # generate uic/*.py, help, compiled translations
├── build-*.sh / *.spec       # PyInstaller packaging per OS (run on AppVeyor)
└── debian/                   # Linux packaging (control, udev rules, metainfo)

★ = the files you touch most when learning or extending.
```

---

## 6. Cross-cutting conventions worth knowing early

- **`__slots__` everywhere.** The big classes declare `__slots__` (200+ entries on
  `ApplicationWindow`). You cannot add attributes at runtime — declare them in `__slots__` first.
  This also means the classes read like a giant flat namespace.
- **Signals for everything cross-thread.** If you need to update the UI from a driver/thread, add a
  `pyqtSignal` and `emit` it; never touch a widget off the GUI thread.
- **Device id = list index.** The device registry (`qmc.devices` / `ser.devicefunctionlist`) is
  index-addressed. Ids are **append-only** to preserve backward compatibility with old profiles.
  (Details in doc 03/04.)
- **`ADD DEVICE:` tags.** Every code site that must change to add a device is tagged with the comment
  `ADD DEVICE:`. `grep -rn "ADD DEVICE:" src/` is the canonical extension checklist.
- **Profiles are `repr(dict)`, not JSON.** `.alog` files are `ast.literal_eval`-able Python dict
  literals (doc 02).
- **Two ways to build UI.** Most dialogs are hand-written PyQt; five use Qt Designer `.ui` files
  compiled to `uic/`. Regenerating derived files (`build-derived`) is required after editing `.ui`,
  `.proto`, or `.ts` (doc 05/06).
- **Line-length mismatch.** ruff enforces 80; black is configured to 100. **ruff wins** (it's what CI
  checks).

---

Next: [Data Model & Sampling Loop →](02-data-model-and-sampling.md)
