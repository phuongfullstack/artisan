# 02 — Data Model & Sampling Loop

[← Architecture Overview](01-architecture-overview.md) · [Index](README.md) · Next: [Device Layer →](03-device-layer.md)

This is the heart of Artisan. If you understand the roast data arrays, the milestone index, and the
sampling→processing→render pipeline, you understand ~80% of what makes the app tick. Everything here
lives on **`aw.qmc`**, the [`tgraphcanvas(QObject)`](../src/artisanlib/canvas.py#L203) instance.

---

## 1. The roast data arrays

A roast is stored as a set of **parallel Python lists**, all the same length and index-aligned. They
are declared in `tgraphcanvas.__init__` around [`canvas.py:1427`](../src/artisanlib/canvas.py#L1427).

| Array | Meaning | Notes |
|-------|---------|-------|
| `timex` | timestamp (seconds) of each sample | *The* most important array; the x-axis for everything |
| `temp1` | **ET** (Environmental / air Temperature) | channel 2 |
| `temp2` | **BT** (Bean Temperature) | channel 1 — the roaster's primary curve |
| `delta1` | RoR of ET (ΔET/min) | may contain `None` |
| `delta2` | RoR of BT (ΔBT/min) | may contain `None` |
| `stemp1` / `stemp2` | **smoothed** temp1/temp2 used at `redraw()` time | recomputed on full redraw |
| `tstemp1` / `tstemp2` | smoothed values computed *during* `sample()` for live RoR | |
| `ctimex1/2`, `ctemp1/2` | temp arrays with **dropouts removed** (`-1` → gap) | fed to the plot lines so gaps aren't bridged |
| `unfiltereddelta1/2`, `*_pure` | raw (unfiltered) RoR for projections/math | |

There is a **parallel `on_*` family** (`on_timex`, `on_temp1`, `on_temp2`, …) declared around
[`canvas.py:1452`](../src/artisanlib/canvas.py#L1452). These are used when the app is **monitoring
(ON) but not yet recording** — they hold only a short tail of data. This distinction is the single
most confusing thing for newcomers, so:

> **Invariant:** when `flagstart` is `True` (recording), live data goes into `timex/temp1/temp2/…`.
> When only `flagon` is `True` (monitoring), it goes into the `on_*` arrays. The plotting/LCD code
> picks the array family based on these flags.

```mermaid
flowchart LR
    subgraph "aligned by index i"
        T["timex[i] (s)"]
        E["temp1[i] = ET"]
        B["temp2[i] = BT"]
        D1["delta1[i] = ΔET"]
        D2["delta2[i] = ΔBT"]
    end
    TI["timeindex[0..7]"] -->|points into| T
    TI -->|points into| B
```

---

## 2. Milestones — the `timeindex` array

Roast milestones are **not stored as timestamps**. Instead, `timeindex` is an 8-element list of
**indices into `timex`/`temp*`**:

[`canvas.py:1488`](../src/artisanlib/canvas.py#L1488) — `self.timeindex = [-1,0,0,0,0,0,0,0]`

| Position | Milestone | Meaning |
|----------|-----------|---------|
| `timeindex[0]` | **CHARGE** | beans dropped into the drum (init `-1` because `0` is a valid index → `-1` means "not set") |
| `timeindex[1]` | **DRY END** | end of the drying phase |
| `timeindex[2]` | **FCs** | First Crack start |
| `timeindex[3]` | **FCe** | First Crack end |
| `timeindex[4]` | **SCs** | Second Crack start |
| `timeindex[5]` | **SCe** | Second Crack end |
| `timeindex[6]` | **DROP** | beans discharged |
| `timeindex[7]` | **COOL END** | cooling finished |

So the *time* of DRY END is `timex[timeindex[1]]`, and the BT *temperature* at FCs is
`temp2[timeindex[2]]`. This indirection is why the arrays must never be re-indexed carelessly.

> **Watch out:** because `timeindex[0]` initializes to `-1`, "no CHARGE yet" is `timeindex[0] == -1`,
> not `== 0`. Reset happens at [`canvas.py:7915`](../src/artisanlib/canvas.py#L7915).

---

## 3. Custom / special events

Beyond the 8 milestones, roasters log **special events** (gas changed to 60%, damper opened, etc.).
These are four more parallel arrays (declared ~[`canvas.py:1785`](../src/artisanlib/canvas.py#L1785)):

| Array | Meaning |
|-------|---------|
| `specialevents` | index into `timex` (when it happened) |
| `specialeventstype` | event type 0–3 (the four configurable event kinds); type 4 = a main milestone |
| `specialeventsvalue` | the value (e.g. gas level) |
| `specialeventsStrings` | free-text description |

`consolidateSpecialEvents()` ([`main.py:17158`](../src/artisanlib/main.py#L17158)) makes sure all four
stay the same length before saving. Event *buttons* and *sliders* (configured in
[`events.py`](../src/artisanlib/events.py)) are how these get written during a roast.

---

## 4. The type "schema" — `atypes.py`

[`atypes.py`](../src/artisanlib/atypes.py) contains **no enums**; it's a set of `TypedDict`s that
describe the shapes of the data:

- **`ProfileData`** ([`atypes.py:128`](../src/artisanlib/atypes.py#L128)) — the full schema of an
  `.alog` file: `timex`, `temp1`, `temp2`, `timeindex`, `specialevents*`, `extradevices`,
  `extratimex/extratemp*`, alarms, PID settings, energy metadata, …
- **`ComputedProfileInformation`** ([`atypes.py:28`](../src/artisanlib/atypes.py#L28)) — *derived*
  values computed from a profile: `CHARGE_BT`, `TP` (turning point), `FCs_time`, per-phase RoR, AUC
  (area under curve), BTU/CO₂, etc.
- Plus `ExtraDeviceSettings`, `Palette` (a 28-tuple of event button/slider config), `EnergyMetrics`,
  `AlarmSet`, `SerialSettings`, `RecentRoast`, …

Reading `atypes.py` is the fastest way to learn "what fields exist" without scrolling `main.py`.

---

## 5. The sampling loop (acquisition → data)

```mermaid
sequenceDiagram
    participant ST as SampleThread (QThread, TimeCritical)
    participant DEV as aw.ser.devicefunctionlist[device]
    participant QMC as aw.qmc.sample_processing (GUI thread)
    participant MPL as matplotlib line.set_data
    loop every `delay` ms while flagon
        ST->>ST: accurate_delay() (sleep + busy-wait)
        ST->>DEV: read main device → (tx, ET, BT)
        ST->>DEV: read each extra device
        ST->>QMC: emit sample_processingSignal(flagstart, t1s, t2s, txs)
        QMC->>QMC: filter dropouts/spikes, append to arrays
        QMC->>QMC: compute smoothed temps + RoR (delta1/delta2)
        QMC->>QMC: auto-detect CHARGE/TP/DROP → emit markXSignal
        QMC->>MPL: set_data on l_temp1/l_temp2/l_delta1/l_delta2
        QMC->>QMC: emit updategraphicsSignal → blit
    end
```

### Producer side — `SampleThread`

[`canvas.py` `class SampleThread(QThread)`](../src/artisanlib/canvas.py#L19763):

- `sample_main_device()` ([`:19778`](../src/artisanlib/canvas.py#L19778)) reads the main device via
  `self.aw.ser.devicefunctionlist[self.aw.qmc.device]()` — the registry lookup that returns `(tx, t1, t2)`.
  Handles ET/BT swap and simulator mode.
- `sample_extra_device(i)` ([`:19794`](../src/artisanlib/canvas.py#L19794)) reads each extra device.
- `sample()` ([`:19809`](../src/artisanlib/canvas.py#L19809)) uses `samplingSemaphore.tryAcquire`
  (non-blocking, so reads never overlap), collects all readings, then **emits**
  `sample_processingSignal` ([`:19856`](../src/artisanlib/canvas.py#L19856)).
- `run()` ([`:19885`](../src/artisanlib/canvas.py#L19885)) is the loop: compute `interval = delay/base`,
  sleep with `accurate_delay()` (hybrid sleep + busy-wait for ms precision), call `sample()` while
  `flagon`. Runs at `TimeCriticalPriority`.

The thread is created by `Athreadserver.createSampleThread()`
([`canvas.py:19952`](../src/artisanlib/canvas.py#L19952)), which wires
`sample_processingSignal.connect(qmc.sample_processing)` and starts it — kicked off from `OnMonitor`
via `QTimer.singleShot(200, …)` ([`canvas.py:13618`](../src/artisanlib/canvas.py#L13618)).

### Consumer side — `sample_processing` (GUI thread)

[`canvas.py` `sample_processing()`](../src/artisanlib/canvas.py#L4701) is where raw readings become
plotted data. In order, it:

1. Acquires `profileDataSemaphore`.
2. **Chooses the target arrays** — `timex/temp*` if recording, else the `on_*` tail.
3. Applies math expressions (extra-device formulas, ET/BT functions).
4. Applies **input filters** (`inputFilter` — dropout/spike/duplicate handling).
5. Appends to `temp1/temp2/timex` and the dropout-free `ctimex/ctemp` arrays.
6. Computes smoothed temps via `decay_average` → `tstemp1/tstemp2`.
7. Updates the **software PID** if enabled.
8. Computes **RoR** via `compute_ror` → `delta1/delta2`, with smoothing (`deltaETfilter`/
   `deltaBTfilter`) and clamping (`RoRlimit`).
9. When recording, calls `set_data` on the matplotlib line objects, auto-grows the x-axis, and
   **auto-detects** CHARGE/TP/DROP/DRY/FCs (via `BTbreak`/`findTP`) emitting `markChargeSignal` etc.
10. Emits `updategraphicsSignal` to trigger a fast redraw.

The signal filtering primitives live in [`filters.py`](../src/artisanlib/filters.py) — streaming
`LiveLFilter` (IIR), `LiveSosFilter` (second-order sections), `LiveMedian`, `LiveMean`. The clock is
[`time.py` `ArtisanTime`](../src/artisanlib/time.py#L22) (`qmc.timeclock`), a `perf_counter`-based
clock whose `base` is stretched when running the simulator.

---

## 6. Rendering — matplotlib inside Qt

matplotlib is embedded via the Qt Agg backend:
[`canvas.py:98`](../src/artisanlib/canvas.py#L98) imports `FigureCanvasQTAgg as FigureCanvas`.
[`class MplCanvas(FigureCanvas)`](../src/artisanlib/canvas.py#L167) wraps a `Figure` and *is* a
QWidget. Inside `tgraphcanvas`: `self.ax` is the temperature axis, `self.delta_ax = ax.twinx()` is the
RoR axis on the right, and mouse events (`onclick`, `onpick`, `onmove`) are connected to matplotlib
event handlers.

There are **two distinct draw paths** — know which one you want:

| Path | When | Cost |
|------|------|------|
| [`redraw()`](../src/artisanlib/canvas.py#L9499) | full replot — load profile, config change, resize | recomputes smoothing & deltas, redraws background, `canvas.draw()` — **expensive** |
| [`updategraphics()`](../src/artisanlib/canvas.py#L5566) | live per-sample update | uses **blitting**: `ax.draw_artist(...)` per line + `canvas.blit(bbox)` — **cheap** |

`updategraphics()` caches the static background (`ax_background`); on the first call (or after a full
redraw) it calls `updateBackground()` to fill the cache, then blits only the moving artists. This is
why smooth 60fps-ish updates are possible on a 28k-line data array.

Cross-thread redraws go through `redrawSignal` / `redrawKeepViewSignal` (never call `redraw()` from a
worker thread).

---

## 7. The state machine: monitor vs record vs background

```mermaid
stateDiagram-v2
    [*] --> OFF
    OFF --> MONITOR: ON (OnMonitor) — flagon=True, start SampleThread
    MONITOR --> RECORDING: START (OnRecorder) — flagstart=True, reset timer
    RECORDING --> MONITOR: STOP (OffRecorder) — flagstart=False, autosave
    MONITOR --> OFF: OFF (OffMonitor) — flagon=False, stop thread
    note right of RECORDING
        data → timex/temp1/temp2
        milestones written to timeindex
    end note
    note right of MONITOR
        data → on_timex/on_temp1/on_temp2
        (short tail only, not persisted)
    end note
```

- `flagon` ([`canvas.py:1315`](../src/artisanlib/canvas.py#L1315)) = **monitoring** (sampling, curves
  live, but nothing is being recorded).
- `flagstart` ([`canvas.py:1316`](../src/artisanlib/canvas.py#L1316)) = **recording** into the
  persistent arrays.
- Transitions: `OnMonitor()`/`OffMonitor()` ([`:13409`](../src/artisanlib/canvas.py#L13409)/
  [`:13843`](../src/artisanlib/canvas.py#L13843)), `OnRecorder()`/`OffRecorder()`
  ([`:14354`](../src/artisanlib/canvas.py#L14354)/[`:14465`](../src/artisanlib/canvas.py#L14465)).
- **Background profile:** a previously-recorded roast drawn faintly for comparison.
  `qmc.background` toggles visibility; `qmc.backgroundprofile: ProfileData|None` holds it. Managed via
  [`background.py`](../src/artisanlib/background.py) (alignment, offset, showing background events).

---

## 8. Profile persistence — the `.alog` format

**`.alog` files are `repr()` of a Python `dict`** — not JSON. This is unusual but simple:

- **Write:** [`util.py serialize()`](../src/artisanlib/util.py#L1006) does `f.write(repr(obj))`.
- **Read:** [`util.py deserialize()`](../src/artisanlib/util.py#L1013) does
  `ast.literal_eval(f.read())` — safe (no arbitrary code execution, unlike `eval`).

The dict is a `ProfileData` (see §4). The round-trip:

```mermaid
flowchart LR
    QMC["aw.qmc.* (live arrays)"] -->|getProfile| PD["ProfileData dict"]
    PD -->|serialize / repr| ALOG[".alog file"]
    ALOG -->|deserialize / literal_eval| PD2["ProfileData dict"]
    PD2 -->|setProfile / setProfileDict| QMC2["aw.qmc.*"]
```

- **Save:** [`getProfile()`](../src/artisanlib/main.py#L17049) builds the dict from `qmc.*` (metadata,
  `timeindex`, `specialevents*`, `timex`, temps, extra devices, alarms, PID, energy, SHA-256 hash);
  [`fileSave()`](../src/artisanlib/main.py#L17370) writes it and updates recent-files state.
- **Load:** [`loadFile()`](../src/artisanlib/main.py#L13720) checks the first char is `{`, resets the
  canvas, deserializes, patches legacy data, then `setProfileDict(...)` maps it back onto `qmc.*` and
  redraws.

### Protobuf is *not* the local format

[`proto/artisan_roast.proto`](../src/proto/artisan_roast.proto) (edition 2024, package
`artisan.roast.v1`) is the **binary schema for syncing a roast to the artisan.plus cloud** (the
[`plus/`](../src/plus/) package). Its `Milestones` message (`charge_idx`, `dry_end_idx`, … `drop_idx`)
mirrors `timeindex` order. [`proto/IkawaCmd.proto`](../src/proto/IkawaCmd.proto) is a separate
protobuf for the IKAWA roaster's command channel. The `*_pb2.py` files are pre-generated and committed.

---

## 9. Supporting modules (one-liners)

| Module | Role |
|--------|------|
| [`curves.py`](../src/artisanlib/curves.py) | The Curves config dialog (smoothing, RoR filter, symbolic math). The actual algorithms (`smooth_list`, `compute_ror`, `decay_average`) live in `canvas.py`. |
| [`phases.py`](../src/artisanlib/phases.py) / `phases_canvas.py` | Roast phase thresholds (Drying/Maillard/Development) → `qmc.phases`; drives auto-DRY/auto-FCs |
| [`events.py`](../src/artisanlib/events.py) | Custom event buttons/sliders, quantifiers → writes `specialevents*` |
| [`statistics.py`](../src/artisanlib/statistics.py) | Which stats to display (phase times, RoR, AUC) |
| [`background.py`](../src/artisanlib/background.py) | Background/comparison profile management |
| [`filters.py`](../src/artisanlib/filters.py) | Streaming signal filters (IIR, SOS, median, mean) |
| [`time.py`](../src/artisanlib/time.py) | `ArtisanTime` high-resolution clock (`qmc.timeclock`) |
| [`util.py`](../src/artisanlib/util.py) | serialize/deserialize, temp conversions, time formatting, CSV, resource paths |

---

Next: [Device / Communication Layer →](03-device-layer.md)
