# Artisan — Developer Architecture Guide

> Deep-dive developer documentation for the **Artisan** roasting scope (Python + PyQt6).
> This guide is written for people who want to *understand, run, debug, and extend the codebase* —
> not for end users. For end-user docs see [artisan-scope.org/docs](https://artisan-scope.org/docs/).

Artisan is a desktop application that lets coffee roasters **record, analyze, and control** roast
profiles. It reads temperature (and other signals) from a data logger / PID / roasting machine,
plots the curves in real time, and can drive the machine back (PID, event automation).

---

## How the documentation is organized

| # | Document | What it answers |
|---|----------|-----------------|
| — | **This file** | Big-picture orientation, the two "god objects", the doc map |
| 01 | [Architecture Overview](01-architecture-overview.md) | Tech stack, process/threading model, layered architecture, directory map, startup lifecycle |
| 02 | [Data Model & Sampling Loop](02-data-model-and-sampling.md) | The roast data arrays, `timeindex` milestones, special events, the sampling thread, rendering, the `.alog` file format |
| 03 | [Device / Communication Layer](03-device-layer.md) | `serialport` facade, the device registry, protocols (MODBUS/S7/MQTT/WS/BLE), driver families, PID & control |
| 04 | [Adding a Machine or Device](04-adding-a-machine.md) | **The extensibility checklist** — path A (config only) vs path B (Python driver), the `ADD DEVICE:` tags |
| 05 | [UI & UX Layer](05-ui-and-ux.md) | Main window structure, the two UI-building styles, custom widgets, themes & dark mode, UI modes, i18n, LCDs |
| 06 | [Running, Testing & Debugging](06-running-testing-debugging.md) | Run from source, the simulator, logging/debug, tests, linters/type-checkers, CI/CD, packaging |
| 07 | [UI/UX Improvement Backlog](07-ui-ux-improvements.md) | Evidence-based, actionable ideas to improve the UI/UX and reduce tech debt |
| 08 | [Feature Research](08-feature-research.md) | Feasibility studies: multiple commands per event; adaptive roast reproduction ("run it again, same result") |

### Suggested reading order

- *New to the codebase?* → 01 → 02 → 06 (get it running with the simulator) → 03.
- *Want to add a roaster/meter?* → 01 → 03 → **04**.
- *Working on the interface?* → 05 → 07.

---

## The 30-second mental model

Almost everything in Artisan hangs off **two central objects**:

| Name | Type | Defined in | Role |
|------|------|-----------|------|
| `aw` | `ApplicationWindow(QMainWindow)` | [`main.py`](../src/artisanlib/main.py) (~28.5k lines) | The main window: menus, toolbar, LCDs, buttons, sliders, settings, file I/O, and back-references from every child |
| `aw.qmc` | `tgraphcanvas(QObject)` | [`canvas.py`](../src/artisanlib/canvas.py) (~20k lines) | The **data model + matplotlib renderer**: the roast arrays, the state machine (monitor/record), sampling result processing, redraw |
| `aw.ser` | `serialport` | [`comm.py`](../src/artisanlib/comm.py) (~7.5k lines) | The **device facade**: one method per data channel, all collected in `devicefunctionlist` |

These three files are ~40% of the whole `artisanlib` package. They are classic "god objects" —
expect large classes with `__slots__` holding 200+ attributes. When in doubt, `grep` for a symbol
name rather than scrolling.

```mermaid
flowchart LR
    HW["Roasting machine /<br/>data logger / PID"] -->|serial · MODBUS · S7<br/>MQTT · WebSocket · BLE · USB| DEV["Device layer<br/>comm.py + drivers"]
    DEV -->|"(tx, ET, BT)"| ST["SampleThread<br/>(QThread, TimeCritical)"]
    ST -->|pyqtSignal| QMC["aw.qmc (tgraphcanvas)<br/>data arrays + RoR + milestones"]
    QMC -->|blit / redraw| CANVAS["matplotlib FigureCanvas<br/>embedded in Qt"]
    QMC -->|getProfile / serialize| FILE[".alog profile file"]
    QMC -.control (PID/events).-> DEV
    AW["aw (ApplicationWindow)"] --- QMC
    AW --- DEV
```

---

## Tech stack at a glance

- **Language / runtime**: Python (project targets **3.12+**; CI runs 3.14; legacy builds use 3.8/3.11).
- **GUI**: **PyQt6** + **PyQt6-WebEngine**; **matplotlib** (Qt Agg backend) for the roast graph.
- **Numerics**: numpy, scipy, wquantiles (signal smoothing, RoR, curve fitting).
- **Device I/O**: pyserial, pymodbus, python-snap7 (Siemens S7), Phidget22, bleak (BLE),
  paho-mqtt, websockets, yoctopuce, pyusb.
- **Data**: PyYAML, protobuf, pydantic, lxml, openpyxl (Excel), qrcode.
- **Cloud**: the [`plus/`](../src/plus/) package integrates the paid **artisan.plus** service
  (inventory, scheduling, blends, sync).
- **Quality**: ruff, pylint, mypy, pyright, codespell, pytest, pre-commit (see doc 06).

---

## Where other documentation lives (don't duplicate it)

| Location | Purpose |
|----------|---------|
| [`../wiki/`](../wiki/) | User/build how-tos: `HowToRunFromSource.md`, `HowToBuildArtisan.md`, `HowToImproveTranslations.md`, `Installation.md`, `ReleaseHistory.md` |
| [`../doc/help_dialogs/`](../doc/help_dialogs/) | The **in-app help** system (authored as `.xlsx`, compiled to HTML/`.py` and shown inside dialogs) |
| [`../README.md`](../README.md) | Project summary + the full version history |
| [`../CONTRIBUTING.md`](../CONTRIBUTING.md) | Contribution workflow and the code-quality toolchain |
| **`docs/` (this folder)** | **Developer architecture & extensibility guide** (the gap these files fill) |

---

## A note on file:line references

Line numbers in this guide were accurate at the time of writing (repo at commit `b43aef111`,
version 4.2.1). Because [`main.py`](../src/artisanlib/main.py) and
[`canvas.py`](../src/artisanlib/canvas.py) change often, **every reference also names the
class/function/variable** so you can `grep` for it if a line number has drifted. When in doubt,
trust the symbol name over the number.
