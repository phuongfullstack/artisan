# 09 — Commercialization & the GPL Boundary (Open-Core over a Protocol)

[← Feature Research](08-feature-research.md) · [Index](README.md)

> ⚠️ **Not legal advice.** This document summarizes a working analysis of how to build a commercial
> product that leverages Artisan's core under its license. It is engineering/strategy notes, not a
> legal opinion. Have an IP lawyer review the arm's-length boundary for your specific distribution
> model before shipping.

This captures the reasoning chain and the chosen architecture: **run Artisan as an open (GPL) core
behind a documented API, and keep your value (UI, logic, AI, cloud) in a separate, closed program that
talks to it over a protocol.**

---

## 1. The license, precisely

- [LICENSE](../LICENSE) is **GNU GPL Version 3**.
- Source headers grant *"either version 2 of the License, or version 3 … or (at your option) any later
  version"* — you may comply under **GPLv2 / v3 / later**. All are **strong copyleft**.
- **Not LGPL** (no linking exception). **Not AGPL** (network interaction is not "conveying").
- Copyright: Marko Luther + contributors. Relicensing (a commercial license) requires their permission.

## 2. The two tests that actually decide everything

Forget "am I shipping the file called Artisan." GPL attaches to a **derivative work** when you
**distribute (convey)** it. So:

1. **Is your software a *derivative work*?** — does it *contain / link / modify / port* Artisan code?
   - Imports `artisanlib`, embeds it, or is a line-by-line port/translation → **yes, derivative**.
   - Reimplements only the *ideas* (clean-room), or is a *separate process talking over a protocol* →
     **no** (that part isn't derivative).
2. **Do you *distribute* it?** — convey a binary/source to someone else.
   - Ship to customers → yes.
   - Run internally, or **SaaS** where users never receive the binary → **no** (GPLv3 ≠ AGPL).

### The decision matrix

| | **Distribute to customers** | **Don't distribute** (internal / SaaS) |
|---|---|---|
| **Derivative** (contains/links Artisan code) | ❌ your software must be **GPL (open source)** | ✅ **no disclosure required** |
| **Clean-room** (ideas only) | ✅ can stay closed (not derivative) | ✅ can stay closed |

Only the **Derivative + Distribute** cell forces you open. Change either axis and you keep your code.

## 3. The four strategic paths (and why we chose one)

| Path | Leverages Artisan *code*? | Keep your code closed? | Effort | Note |
|------|---------------------------|------------------------|--------|------|
| **A. GPL-compliant, monetize around it** | ✅ | ❌ distributed parts are GPL | Low | The artisan.plus model |
| **B. Commercial license** (dual-license) | ✅ | ✅ | Negotiation + fees | Only full escape to a closed, distributed, embedded product; needs all copyright holders |
| **C. Clean-room rewrite** | ❌ (ideas only) | ✅ | Very high | Own everything, but rebuild the device ecosystem |
| **D. Open-core over a protocol** ⭐ | ✅ | ✅ (the closed part) | Medium | **Chosen** — see below |

## 4. Why a pure "use existing API" route does NOT work

Artisan has **no general-purpose external control API** (see [doc 03](03-device-layer.md); investigated
directly). The only inbound servers are:

- **WebLCDs** ([weblcds.py](../src/artisanlib/weblcds.py)) — an aiohttp server that **pushes read-only**
  BT/ET/time to browsers. No control.
- **Single-instance IPC + `artisan://`** ([qtsingleapplication.py](../src/artisanlib/qtsingleapplication.py),
  [main.py open_url](../src/artisanlib/main.py#L350)) — **opens files only**, and only when not sampling.

`wsport`/`mqttport` are Artisan-as-**client** for *device* integration (Artisan reads from hardware);
`plus/` is outbound cloud sync. The only way an external process can drive Artisan is by **faking a
WebSocket device** ([wsport.py:159-224](../src/artisanlib/wsport.py#L159)) — a fixed, limited command
set (CHARGE/DROP/crack marks + on/off), with Artisan connecting *out* to you. **Not enough for a real
UI.**

**Conclusion:** to control Artisan fully from your own UI you must write a bridge that links
`artisanlib` — and that bridge is a derivative work → GPL. This is unavoidable *unless* you buy a
commercial license or go SaaS.

## 5. The chosen architecture — Path D

```mermaid
flowchart LR
    subgraph CLOSED["YOURS — closed (stays closed even when distributed)"]
        UI["UI (Electron/TS) + business logic + AI/cloud"]
    end
    subgraph OPEN["You distribute this OPEN under GPL"]
        API["API bridge (imports artisanlib)"]
        CORE["Artisan running headless / offscreen<br/>tgraphcanvas · comm · pid · ~90 device drivers"]
        API --> CORE
    end
    UI <-->|"general documented protocol, arm's-length<br/>WebSocket/REST — never import in-process"| API
```

- **Core:** run Artisan **offscreen** (`QT_QPA_PLATFORM=offscreen`; verified to boot cleanly, ~1.8 s
  startup). Reuses the entire device ecosystem, PID, sampling, math, `.alog` I/O.
- **API bridge (GPL, open, you distribute it):** a small module that imports `artisanlib`, runs a
  WebSocket server, and maps messages ↔ `aw`/`aw.qmc` signals. Building blocks already exist in
  Artisan — combine the **server pattern** of [weblcds.py](../src/artisanlib/weblcds.py) with the
  **command-mapping pattern** of [wsport.py](../src/artisanlib/wsport.py).
- **Your closed program:** a separate process (Electron/TS) talking to the bridge over the protocol.
  Not a derivative → stays closed even when shipped to customers.

### The 5 conditions that keep your closed part closed

1. **Separate process.** Your code never imports the Python/GPL code in-process.
2. **General, documented protocol.** Commands + telemetry, not raw Artisan internal data structures.
3. **Complete source for the whole GPL side**, under GPL, no added restrictions (no NDA, no
   redistribution ban).
4. **Thin bridge, no secret sauce.** Since it's forced open, keep only transport + command mapping in
   it; all IP lives on the closed side.
5. **Separable works.** Ideally the API is usable by third-party clients — publish it as a real project.

> **Residual risk:** the boundary is judged by *intimacy*, not merely "we used a socket." Exchanging
> complex internal structures over a socket can still be deemed one combined work. Design the protocol
> as a genuine public API to make the arm's-length position strong.

## 6. Minimizing how much you must share

Ranked by how much of *your own* code stays private:

| Technique | You must open | Note |
|-----------|---------------|------|
| **Upstream the control API into Artisan** ⭐ | ~nothing of yours | The GPL-linked piece becomes an Artisan *feature*, community-maintained; you consume a released capability |
| **SaaS / don't distribute** ⭐ | nothing (if users never get the binary) | GPLv3 network use ≠ conveying; host core+bridge server-side, ship only the closed client. Needs a hybrid (local device agent) because hardware is client-side |
| **Require users to install Artisan themselves** | only the bridge | You don't distribute Artisan at all |
| **Thin, value-free bridge** | the bridge (but it holds no IP) | Keep all value on the closed side |
| **Use Artisan unmodified** | nothing extra | Every change you make to Artisan must be shared; make none |

**Best combo:** upstream the control API + keep UI/logic closed across the process boundary + SaaS
where the device topology allows → your product-code disclosure approaches zero.

**The only full escape** (embed Artisan code in a closed, *distributed* desktop product): **buy a
commercial license (Path B)**.

## 7. The API contract (design starting point)

Keep this a **general, documented API** — it doubles as the arm's-length evidence. Suggested surface,
mapped to signals that already exist on `aw` / `aw.qmc`:

### Telemetry (core → client, streamed)

| Field | Source |
|-------|--------|
| `t` (elapsed s) | `aw.qmc.timex[-1]` |
| `bt`, `et` | `aw.qmc.temp2[-1]`, `aw.qmc.temp1[-1]` |
| `ror_bt`, `ror_et` | `aw.qmc.delta2[-1]`, `aw.qmc.delta1[-1]` |
| `timeindex` (milestones) | `aw.qmc.timeindex` |
| `events` | `aw.qmc.specialevents*` |
| `state` | `flagon` (monitor) / `flagstart` (recording) |

(Model the push shape on `updateWebLCDs`, [canvas.py:4361](../src/artisanlib/canvas.py#L4361).)

### Commands (client → core)

| Command | Maps to |
|---------|---------|
| `monitor(on\|off)` | `toggleMonitorSignal` |
| `record(start\|stop)` | `toggleRecorderSignal` |
| `mark(charge\|dry\|fcs\|fce\|scs\|sce\|drop\|cool)` | `markChargeSignal` / `markDRYSignal` / `markFCsSignal` / `markFCeSignal` / `markSCsSignal` / `markSCeSignal` / `markDropSignal` / `markCoolSignal` |
| `event(type, value, [description])` | `recordextraevent()` ([main.py:11576](../src/artisanlib/main.py#L11576)) |
| `slider(n, value)` | `moveslider` / `fireslideraction` |
| `pid(on\|off\|sv=…)` | `PIDcontrol` API ([pid_control.py](../src/artisanlib/pid_control.py)) |
| `profile(load\|save\|loadBackground\|clearBackground, path)` | file I/O + background overlay ([main.py fileSave/loadFile](../src/artisanlib/main.py#L17370), [deleteBackground](../src/artisanlib/main.py#L25695)) |

All control signals already exist and are invoked internally or via the narrow `wsport` device path —
the bridge simply exposes them over a clean protocol. Emit signals (don't call widget methods directly)
so everything stays on the GUI thread (see [doc 01 §3](01-architecture-overview.md)).

### 7.1 Prototype implementation (built & verified in this repo)

A working minimal bridge exists: [`artisanlib/api_bridge.py`](../src/artisanlib/api_bridge.py) plus a
small hook in [`main.py`](../src/artisanlib/main.py) (`__slots__` entry, startup in `__init__`, shutdown
in `closeEvent`). It is deliberately thin (transport + command mapping only) and, because it imports
`artisanlib`, it lives on the **GPL/open side** of the boundary — exactly as intended.

**Enable it** with an environment variable (no UI needed — ideal for the headless engine):

```bash
cd src
ARTISAN_API_BRIDGE_PORT=8765 python artisan.py        # add QT_QPA_PLATFORM=offscreen to run headless
# clients connect to ws://127.0.0.1:8765/ws
```

**Protocol** (JSON over WebSocket, `protocol: 1`):

- On connect the server sends `{"type":"hello","protocol":1,"commands":[…],"milestones":[…],"interval_ms":250,"unit":"C"}`
  including a read-only device-configuration block:
  `"devices": { "catalog": [{"id":int,"name":str}, …], "current": {"id":int,"name":str}, "sampling_ms":int }`.
  `catalog` lists only primary, user-selectable machines (Artisan's `+`extra-channel and `-`hidden
  entries are filtered out); `id` is the Artisan device id (`qmc.devices` index + 1).
  `unit` is the engine's **native** temperature scale (`"C"`/`"F"`, from `qmc.mode`); the client
  converts for display and never asks the engine to switch scale (avoids mid-roast series corruption
  and headless modal stalls). `event_config` carries the 4 custom-event button type names
  (`{"types":[…]}` from `qmc.etypes[:4]`, distinct from the `events[]` roast-event log below); the
  client renames them via `{"cmd":"events","action":"set","labels":[4]}`; the change is echoed back
  in `event_config` on both `hello` and every `snapshot`.
- The client requests `{"cmd":"snapshot"}` (and does so on every (re)connect) to receive a full
  `{"type":"snapshot", protocol, unit, n, state, timex[], bt[], et[], ror_bt[], ror_et[], timeindex[8], events[], phases, background_loaded, event_config}`.
- It streams `{"type":"telemetry", n, state:{monitoring,recording}, t, et, bt, ror_et, ror_bt, timeindex[8], phases:{tp,dry,mai,dev}, events_count, background_loaded}` at ~4 Hz (configurable).
- Clients send commands: `monitor{on}`, `record{on}`, `mark{milestone}`, `event{type,value,description}`,
  `slider{n,value}`, `pid{on,sv}`, `snapshot{}`, `profile{action,path}`, `config{interval_ms}`,
  `device{action:"set",id}`, `sampling{interval_ms}`, `ping`; each is `ack`-ed. Commands are marshalled
  to the GUI thread and mapped to existing `aw.qmc` signals.
- `device{action:"set",id}` sets the current machine (mapped to `qmc.device` plus the same
  reinitialization the device dialog runs; refused while sampling is active, and for non-primary or
  out-of-range ids). `sampling{interval_ms}` sets the acquisition interval (`qmc.delay`, clamped to
  `[qmc.min_delay, 30000]` ms — distinct from `config{interval_ms}`, which sets the telemetry push
  rate). Comm-channel connection parameters (serial/MODBUS/S7/MQTT/WS) are read via `comm_config` and set
  via `comm{action:'set'}` (see below); per-channel register/topic/node tables remain configured
  in Artisan's own dialogs and are out of scope for this API version. Extra-device telemetry is
  read via `extra_devices` (see below); creating/reassigning extra-device channels remains out of
  scope.
- The `snapshot` frame additionally carries a `properties` object — the roast metadata
  (`title, beans, weight_in/out/unit, volume_*, density, density_roasted, moisture_greens/roasted,
  whole_color/ground_color, color_system_idx, beansize_min/max, batch_prefix/nr/pos, batch_active,
  batch_counter, roast_epoch, roastertype, roastersize, ambient_temp/humidity/pressure, roasting_notes,
  cupping_notes`) plus a read-only `energy` rollup (`btu_batch, co2_batch, co2_per_green_kg, energy_unit`).
  All keys map 1:1 to documented `aw.qmc` attributes; energy comes from `qmc.calcEnergyuse()`.
  `batch_active`/`batch_counter` reflect Artisan's own auto-increment batch system (`qmc.batchcounter`,
  `-1`=inactive); the bridge adds no increment logic — `qmc.incBatchCounter()` (already wired to DROP)
  does the counting.
- Clients may send `properties{action:'get'}` (re-broadcasts a snapshot) and
  `properties{action:'set', props:{…}}` (validated attribute writes on the GUI thread, then a snapshot echo).
- `{"cmd":"batch","action":"set","active":bool}` toggles the auto-batch system on/off; toggling on
  from inactive starts the counter at 0 (next DROP becomes batch #1), toggling on while already active
  leaves the running count untouched. Echoed via a snapshot (`properties.batch_active/batch_counter`).
- The `snapshot` frame also carries `flavors:{labels:[…], scores:[…]}` (`qmc.flavorlabels`/`qmc.flavors`,
  a 0-10 cupping/flavor spider chart). Clients send `{"cmd":"flavors","action":"set","scores":[…]}`
  (validated: same length as `labels`, each a finite number in `[0,10]`), echoed via a snapshot.
- The client may request `{"cmd":"profile","action":"read","path":"…"}` to receive a read-only
  `{"type":"profileData", protocol, path, title, mode, n, timex[], bt[], et[], timeindex[8], events[]}`
  deserialized from an `.alog` file. This mutates no engine state and is used to overlay/compare past roasts.
- Telemetry & snapshot now also carry `pid:{active,sv,output,kp,ki,kd,rampsoak}` — the live PID
  controller state (duty `output` in %, `null` when the software PID has no output / a hardware PID
  is in use).
- The `pid` command additionally accepts `kp,ki,kd` (all three required to apply a tuning) and
  `rampsoak:{values[],ramps[],soaks[]}` (≤ 8 segments; ramps/soaks in seconds), mapping to
  `pidcontrol.setPID` and the fixed 8-slot `pidcontrol.svValues/svRamps/svSoaks` table.
- New `alarms` command: `{action:"get"}` broadcasts `{"type":"alarms",protocol,alarms:[…]}`;
  `{action:"set",alarms:[…]}` replaces the alarm table. Each alarm record is
  `{enabled,guard,negguard,time,offset,source,cond,temperature,action,beep,description}` mapping to
  the parallel `aw.qmc.alarm*` arrays; the trigger state is reset on set.
- Profile I/O: the client sends `{"cmd":"io","action":"export","format":"csv|json","path":…}` or
  `{"cmd":"io","action":"import","format":"csv|json|cropster|giesen|petroncini","path":…}`; the server
  runs Artisan's own file handler and replies with `{"type":"io_result",action,format,ok,path}`.
  `{"cmd":"io","action":"recents"}` returns `{"type":"recents","files":[{"path","name"}]}` sourced from
  Artisan's `recentFileList`. `.alog` save/open reuse the existing `profile{action,path}` command.
- `hello`/`snapshot` carry three additional read-only core-config blocks:
  `"phases_config": {"values":[int,int,int,int], "auto":bool}` (roast-phase temperature
  thresholds + auto-adjust-from-events flag); `"curves_config": {"et_filter":int,
  "bt_filter":int, "et_span":int, "bt_span":int, "optimal_smoothing":bool, "show_et":bool,
  "show_bt":bool, "swap_et_bt":bool}` (RoR smoothing/delta-span/visibility/ET-BT swap);
  `"axes_config": {"temp_max":int, "temp_min":int, "ror_max":int, "ror_min":int,
  "time_locked":bool, "time_start_s":float, "time_end_s":float}` (graph axis window).
- New commands: `phases{action:"set", values?:[int,int,int,int], auto?:bool}` (values must be
  non-decreasing); `curves{action:"set", et_filter?, bt_filter?, et_span?, bt_span?,
  optimal_smoothing?, show_et?, show_bt?, swap_et_bt?}` (all fields optional/partial;
  `et_filter`/`bt_filter` clamped to `[1,81]`, `et_span`/`bt_span` to `[0,30]`);
  `axes{action:"set", temp_max?, temp_min?, ror_max?, ror_min?, time_locked?, time_start_s?,
  time_end_s?}` (temp/RoR pairs must satisfy max>min and are clamped to the engine's hard
  bounds; time window must satisfy end>start). All three echo the updated block via `snapshot`.
  Fuji PID autotune (hardware-only, blocking dialog) and the rest of Artisan's Curves/Axes dialogs
  (equation plotter, graph style, grid/legend, interpolation) remain out of scope for this API
  version — see the phase-2 design spec §4. Comm-channel config and extra-device/scale telemetry
  are now covered via `comm_config`/`comm{action:'set'}`/`extra_devices`/`scale` (see below).
- `io{action:'export'}` gains format `"excel"` (via `aw.exportExcel`). `io{action:'import'}` gains
  formats `"ikawa"`/`"kaleido"`/`"loring"`/`"roest"`/`"stronghold"` (third-party CSV/XLSX readers,
  same allow-list mechanism as the existing cropster/giesen/petroncini formats).
- New action `io{action:'importURL', format:"ikawa"|"roastlog", url:string}` imports a profile
  from a URL instead of a local file. `roastlog` fetches the URL server-side and is allowlisted to
  `https://roastlog.com` only (Artisan's own RoastLog reader performs no URL validation and can
  read local files via a mounted `file://` adapter — the bridge enforces the allowlist, not
  Artisan). `ikawa` decodes the profile from the URL itself and performs no fetch.
- New command `report{action:'ranking', format:'csv'|'excel', profiles:[string,...], path:string}`
  writes a multi-profile ranking spreadsheet (maps to `aw.rankingSpreadsheetCreate`; does not touch
  the live roast state). `report{action:'roastPdf', path:string}` renders the current single roast
  to PDF (maps to `aw.roastReport(pdf_filename=path)`); refused if the engine has no QtWebEngine
  support, or while `monitor`ing is active (bridge-added safety — this is a slow, blocking
  operation; Artisan's own dialog has no such guard). Both broadcast a `report_result`
  frame (`{type, action, format, ok, path}`) on completion, mirroring `io_result`.
- Out of scope for this API version: Production reports and the Ranking HTML/PDF report have no
  dialog-free primitive in Artisan's source (the profile-picker and output-path dialogs are fused
  into the same method with no bypass) and are not bridged. Server-side graph image/PDF/SVG export
  is likewise not bridged — the client renders its own chart and can export it directly.
- `hello`/`snapshot` carry a `comm_config` block: `{serial:{comport,baudrate,bytesize,parity,
  stopbits,timeout}, modbus:{type,host,port,comport,baudrate}, s7:{host,port,rack,slot},
  mqtt:{host,port,user,topic}, ws:{host,port,path,machineID}}` — **minimal common connection
  parameters only**; per-channel register/topic/node tables are out of scope for this API
  version. `mqtt.password` is intentionally never present in this read block (write-only).
- New command `comm{action:'set', protocol:'serial'|'modbus'|'s7'|'mqtt'|'ws', ...fields}` sets
  the given protocol's connection params (partial/optional per field) and reinitializes exactly
  like a primary device change (`intChannel.cache_clear()`, `clearLCDs()`). Refused while
  `monitor`ing is active — a bridge-added safety measure; Artisan's own comm-config dialog has
  no such guard.
- `hello`/`snapshot`/`telemetry` all carry `extra_devices: [{name1,name2,color1,color2,t1,t2}, …]`
  — read-only multi-channel telemetry for any extra devices already configured in Artisan.
  Creating/reassigning an extra-device channel is out of scope.
- `hello`/`snapshot`/`telemetry` all carry `scale: {scale1:{connected,id,name,weight_g},
  scale2:{...}}` — read-only weight-scale telemetry. Pairing a new physical scale is out of scope.
- New command `machine{action:'list'}` pushes a `machines` frame (`{type:'machines',
  presets:[{manufacturer,model,path}, …]}`) enumerating Artisan's shipped `.aset` machine-preset
  files. **There is no `apply` action** — the real apply path is an interactive, multi-dialog
  wizard with no headless-safe equivalent; only the list is bridged.
- New command `analyze{action:'fit', type:'ln'|'quadratic'|'cubic'|'bkgnd'}` runs Artisan's
  post-roast curve-fit analysis (maps to `aw.analysisfitCurves`); requires CHARGE and DROP
  events in the loaded/live profile (refused with `ok:false` otherwise), and for `'bkgnd'`
  additionally requires an existing background profile with its own CHARGE/DROP. **Side effect
  (mirrors GPL exactly, not bridge-added):** a successful fit of `'ln'`/`'quadratic'`/`'cubic'`
  REPLACES the roast's background profile with the fitted curve equation — this is Artisan's
  own `analysisfitCurves` behavior, not something the bridge suppresses or adds. Broadcasts an
  `analyze_result` frame (`{type, ok, result}`) where `result` is the same pretty-printed
  RMSE/MSE/RoR-delta comparison table the desktop UI shows. `type:'bkgnd'` re-fits against the
  already-loaded background and has no background-replacement side effect. The "fit all three"
  aggregate mode is not bridged — call one `type` at a time.
- New command `transform{action:'apply', mapping_mode?:0|1|2, target_times?:[DRY,FCs,SCs,DROP],
  target_temps?:[CHARGE,DRY,FCs,SCs,DROP]}` remaps a loaded profile's time/temperature landmarks
  (Artisan's Profile Transposer). `mapping_mode` is discrete(0, default)/linear(1)/quadratic(2);
  either target list may omit entries (`null`) to leave that landmark unchanged. Maps directly to
  the real `profileTransformatorDlg.apply()` (constructed headlessly, never shown) — no
  reimplemented math. Unlike `comm{set}`/`device{set}`, this has **no monitoring gate**, matching
  the real desktop menu action exactly (verified: no such guard exists in Artisan's own
  `transform()`). Echoes the transformed profile via the existing `snapshot` frame
  (`timex`/`bt`/`et` reflect the new mapping).
- New action `profile{action:'loadBackgroundData', timex:[…], bt:[…], et:[…], timeindex:[8],
  title?:str, mode?:'C'|'F'}` lets a client load a drawn/generated profile as the engine's
  background without an `.alog` file on disk: the bridge validates the arrays (equal-length,
  finite, `timex` strictly increasing, `timeindex` exactly 8 ints), builds a `ProfileData`-shaped
  dict (`temp1`←`et`, `temp2`←`bt`, Artisan's ET/BT convention),   writes it via `util.serialize` to
  a fixed temp-dir path (overwritten each call), and emits the same verified
  `loadBackgroundSignal` the existing `loadBackground` action uses — no new engine method.
- `hello`/`snapshot` carry a `wheel_config` block: the exact `Wheel` shape (`wheelnames`,
  `segmentlengths`, `segmentsalpha`, `wradii`, `startangle`, `projection`, `wheeltextsize`,
  `wheelcolor`, `wheelparent`, `wheeledge`, `wheellinewidth`, `wheellinecolor`, `wheeltextcolor`,
  `wheelaspect`) already produced verbatim by `aw.getWheelGraph()` — the Wheel Graph is a generic
  hierarchical multi-ring diagram (e.g. the SCA flavor wheel), independent of roast telemetry. New
  command `wheel{action:'set', wheel:{...}}` validates the whole structure (equal per-ring array
  lengths, finite numbers, non-empty strings) before atomically writing every corresponding
  `qmc.wheel*` attribute — all-or-nothing, mirroring `alarms{action:'set'}`'s whole-array-replace
  pattern; echoes via `snapshot.wheel_config`. `wheel{action:'load'|'save', path:string}` map to the
  real `aw.loadWheel(path)` / `serialize(path, aw.getWheelGraph())` (the same two calls the desktop
  Wheel Graph Editor's own Open/Save File buttons make) and broadcast a `wheel_result`
  frame (`{type, action, ok, path}`). No monitoring gate — wheel data has no relation to roast
  state, matching the desktop dialog itself (openable regardless of `flagon`).
- `hello`/`snapshot` carry `replay_config`: `{replayType, replayDropType, lookahead}` — the same
  three integers the Background dialog's Playback tab edits on `qmc.replayType`, `qmc.replayDropType`,
  and `qmc.ramp_lookahead` (`background.py` `changeReplayTypeidx` / `changeReplayDropTypeidx` /
  `lookahead_changed`; replay semantics in `canvas.py`). New command
  `replay{action:'set', replayType?:0..4, replayDropType?:0..2, lookahead?:0..999}` assigns only the
  fields present (partial update allowed), validates ranges, and echoes via `snapshot.replay_config`.
  Engine playback toggles that auto-drive sliders or beeps (`backgroundReproduce`,
  `backgroundPlaybackEvents`, `turn_playback_event_ON/OFF`) are **not** exposed — settings-only.

**Security model.** The server binds to **localhost only** and is off unless the env var is set. Because
browsers can reach localhost, the bridge mitigates **cross-site WebSocket hijacking (CSWSH)**: any
handshake carrying a browser `Origin` header is rejected unless that origin is allow-listed via
`ARTISAN_API_BRIDGE_ORIGINS` (native clients send no Origin and are allowed). An optional shared secret
`ARTISAN_API_BRIDGE_TOKEN` (client passes `?token=…`) adds authentication. Commands are input-validated
(bounded slider index / event type, finite numeric values, capped description length).

**Verified** (headless / offscreen, no hardware): hello handshake; telemetry streaming; a full
control round-trip in **both** directions (`monitor on → monitoring=true`, `monitor off →
monitoring=false`); all commands acked; **CSWSH** — a foreign-`Origin` handshake is rejected (403)
while a native client is accepted; and clean `start()`/`stop()` lifecycle. Log confirms
`APIBridge listening on ws://127.0.0.1:8765/ws`.

> ⚠️ **Headless caveat found during verification.** Some actions open **modal dialogs** (e.g. `record`
> / START can trigger a reset/confirmation prompt when a profile is loaded — [canvas.py:14558](../src/artisanlib/canvas.py#L14558)).
> A modal dialog **blocks the GUI thread**, which stalls telemetry. For a real headless deployment you
> must run Artisan configured to suppress such prompts (preload settings/profile, disable confirmations)
> — or have the bridge avoid commands that can prompt. This is a *deployment* concern, not a bridge bug.

## 8. Packaging

- Package the Python core+bridge with PyInstaller (Artisan already ships specs — see
  [doc 06 §7](06-running-testing-debugging.md)).
- The closed client (Electron) **spawns** that binary as a child process and connects to
  `ws://127.0.0.1:<port>`.
- Distribute as **separate programs** (mere aggregation): the GPL core+bridge openly (ideally a public
  repo / upstream PR), the closed client on its own.

## 9. What NOT to do

- ❌ Distribute a derivative work closed-source because "I didn't ship Artisan separately." Distributing
  *your* derivative is distributing GPL material.
- ❌ A "thin bridge" that in-process loads your closed code — that links your code to GPL → derivative.
  The boundary must be process + protocol, not a trick.
- ❌ Ship a GPL binary without offering its complete corresponding source.
- ❌ Rebrand/rename to pretend a derivative isn't a derivative.
- ❌ Port `canvas.py`/`comm.py` line-by-line to another language and call it "new" — translation is a
  derivative work.

## 10. Bottom line

- **Your plan is sound:** open-source the API/bridge (the GPL-linked part), keep your UI/logic closed in
  a separate process talking over a protocol. Compliant, and it preserves Artisan's device moat.
- Hold the **5 boundary conditions** (esp. separate process + general protocol + thin bridge).
- To share even less: **upstream the API** and/or go **SaaS**. To share nothing while shipping a closed
  embedded desktop product: **commercial license**.

---

[← Back to index](README.md)
