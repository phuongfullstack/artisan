# 08 — Feature Research: Multi-Command Events & Adaptive Roast Reproduction

[← UI/UX Improvements](07-ui-ux-improvements.md) · [Index](README.md)

Feasibility research for two requested features, grounded in the existing code. Each part answers:
**what already exists**, **where the limits are**, and **what it would take to build the feature**.
Every claim carries a `file:line` you can verify.

- [Part A — Multiple commands per event](#part-a--multiple-commands-per-event)
- [Part B — Adaptive roast reproduction ("run it again, same result")](#part-b--adaptive-roast-reproduction)

---

## Part A — Multiple commands per event

### TL;DR

Firing **several commands from one event already works today** — no new code needed for the common
cases. Two built-in action types exist specifically for this:

| Action type | id | Separator | Runs |
|-------------|----|-----------|------|
| **Multiple Event** | 3 | comma `,` | other event buttons by number, supports `sleep(x)` |
| **Artisan Command** | 20 | semicolon `;` | internal commands: `button(...)`, `alarm(...)`, `slider(...)`, `PIDon`, `sleep(...)`, `popup(...)`, `playback`, … |

Device action types (MODBUS #4, S7 #15, IO/Yocto #6, RC #21, Stepper) also accept **multi-step `;`
sequences**. And an **alarm** can already fire *many* buttons at once (comma-separated, with `>value`
overrides). So "one event → many commands" is a configuration task first, a code task only if you
want a first-class multi-action UI.

### How events & actions are modeled

Custom **buttons** are stored as **parallel arrays, one element per button**
([`main.py:1902-1919`](../src/artisanlib/main.py#L1902)):

```
extraeventslabels[]  extraeventsdescriptions[]  extraeventsvalues[]  extraeventstypes[]
extraeventsactions[]        # <-- ONE action-type int per button
extraeventsactionstrings[]  # <-- ONE action string per button
extraeventbuttoncolor[]  extraeventbuttontextcolor[]  extraeventsvisibility[]
```

The recorded events (what ends up in the profile) are the four `specialevents*` arrays on
`tgraphcanvas` (see [doc 02 §3](02-data-model-and-sampling.md)). The key constraint: at the data-model
level, **each button holds exactly one `(action_type, action_string)` pair**.

The full action-type list is `custom_button_actions` at
[`events.py:124-147`](../src/artisanlib/events.py#L124); the internal integer mapping is documented at
[`main.py:8959-8962`](../src/artisanlib/main.py#L8959).

### The execution path

```mermaid
flowchart LR
    CLICK["button clicked"] --> REC["recordextraevent(i)<br/>main.py:11576"]
    REC --> EA["eventaction(action, cmd)<br/>main.py:8967"]
    EA --> EAI["eventaction_internal(action, cmd)<br/>main.py:9003 — big switch"]
    EAI -->|action 3| ME["Multiple Event<br/>split(',') → recordextraevent each<br/>main.py:9088"]
    EAI -->|action 20| AC["Artisan Command<br/>split(';') → run each subcommand<br/>main.py:10259"]
    EAI -->|action 4/15/6/21| DEV["device cmds, split(';')"]
```

- **Multiple Event** ([`main.py:9088-9102`](../src/artisanlib/main.py#L9088)) —
  `"1,3,sleep(2),5"` presses buttons 1, 3, waits 2 s, presses 5. Runs `parallel=False` to avoid UI
  races. Caveat: references buttons **by position**, so inserting/removing buttons can break it.
- **Artisan Command** ([`main.py:10259`](../src/artisanlib/main.py#L10259)) —
  `"PIDon; slider(0,50); button(CHARGE); sleep(1); popup(done)"`. The sub-command vocabulary is large
  (`button(...)` at [`:10696`](../src/artisanlib/main.py#L10696), `alarm(n,bool)`, `slider(...)`,
  `PIDon/off`, `loadBackground`, `alarmset(...)`, `ramp`, `playback`, …). `button(...)`/`slider(...)`
  let one Artisan Command indirectly trigger other buttons/sliders — arbitrary composition.
- **Alarms** already fire multiple buttons: alarm action **Event Button** (id 2) splits a
  comma-list and supports `n>value` overrides ([`canvas.py:6194-6210`](../src/artisanlib/canvas.py#L6194)).
  This is the closest existing "one trigger → many actions with per-action values" model.

### The serialization you must respect (backward-compat)

Any change to the button model touches **three** persistence sites — this is the main risk:

1. **QSettings** save [`main.py:21247-21260`](../src/artisanlib/main.py#L21247) / load
   [`main.py:19615-19647`](../src/artisanlib/main.py#L19615). Load has an **equal-length guard**
   ([`:19635-19637`](../src/artisanlib/main.py#L19635)) — if the parallel arrays disagree in length,
   **all buttons are dropped**.
2. **Palettes** (`.apal`) are a **positional 28-tuple** (`palette_entries = 28`
   [`main.py:3586`](../src/artisanlib/main.py#L3586)); `makePalette` uses fixed indices
   ([`:27270-27303`](../src/artisanlib/main.py#L27270)) — actions at `[2]`, action strings at `[4]`.
3. The dialog's working copy ([`events.py:60-61`](../src/artisanlib/events.py#L60)).

### Options to enable "multiple commands per event"

| Option | What | Code cost | Backward-compat risk |
|--------|------|-----------|----------------------|
| **(a) Use what exists** (recommended) | Configure a button as `Artisan Command` (`;`) or `Multiple Event` (`,`). To mix different device types, make "child" buttons and a `Multiple Event` "parent" that calls them. | **Zero** — docs/UX only | None |
| **(b) First-class multi-action UI** | Change `extraeventsactions` to a `list[list[...]]` (or add parallel arrays); loop in `recordextraevent`; add sub-dialog UI; migrate all 3 persistence sites | High | **High** — needs a settings/palette version bump + migration (old int → 1-element list), and `palette_entries` grows |
| **(c) Named macros** | Add `run(name)` to Artisan Command referencing a stored command sequence (like `alarmset(...)`); store macros in a new array | Medium | Low — new array read independently, doesn't trip the length guard |

**Recommendation.** For "several steps, same domain" or "mix via button/slider/PID", ship **(a)** with
a short how-to (no code). Only pursue **(b)** if a first-class "list of mixed actions on one button" UI
is a hard requirement — and budget for the migration. **(c)** is the low-risk middle ground that
reuses the Artisan Command dispatcher.

### Recipe you can use right now (option a)

1. Config ▸ Events ▸ Buttons — add a button, set **Action = Artisan Command**.
2. Action string, e.g.: `slider(3,60); sleep(2); slider(0,40); popup(Ramp set)`.
3. Or **Action = Multiple Event** with `2,4,sleep(1),6` to chain existing buttons.

---

## Part B — Adaptive roast reproduction

> *"After roasting to a profile, a 'run again' action that guarantees the next batch matches the
> previous one, auto-adjusting heat so the temperature curve matches — because the first (cold) batch
> differs from later (warm) batches."*

This is the classic **reproduce-a-roast** problem. The crucial distinction:

```mermaid
flowchart TB
    subgraph OL["OPEN-LOOP replay (replays ACTIONS)"]
        direction LR
        A1["reference gas/air events"] --> A2["re-apply same gas at same time/BT"] --> A3["result: BT drifts if machine hotter/colder"]
    end
    subgraph CL["CLOSED-LOOP follow (tracks the CURVE)"]
        direction LR
        B1["SV = reference BT at t+lookahead"] --> B2["PID: error = SV − BT"] --> B3["auto raise/lower power → BT tracks reference"]
    end
```

The user's "auto-adjust for a cold vs warm machine" is fundamentally a **closed-loop** requirement:
replaying the *same actions* on a hotter machine gives a hotter curve; only feedback on BT fixes it.

### What already exists (by degree of automation)

| Mechanism | Nature | Automation | Where |
|-----------|--------|------------|-------|
| Background + `timealign` | Load a past roast as reference; align on CHARGE/DRY/FCs/DROP | manual load, auto-align | [`canvas.py:5909`](../src/artisanlib/canvas.py#L5909); [`background.py`](../src/artisanlib/background.py) |
| **Playback Aid** (`backgroundReproduce`) | Blinking prompt + beep when it's time to adjust gas/air | semi-auto (human acts) | [`canvas.py:6475-6489`](../src/artisanlib/canvas.py#L6475) |
| **Playback Events** (`backgroundPlaybackEvents`) | Auto-moves gas/air sliders, with linear ramping | **auto (open-loop actuator)** | [`canvas.py:6528-6532`](../src/artisanlib/canvas.py#L6528), [`:6668-6677`](../src/artisanlib/canvas.py#L6668) |
| **Playback DROP** | Auto-marks DROP by time/BT/ET | auto | [`canvas.py:6345-6360`](../src/artisanlib/canvas.py#L6345) |
| **PID Follow Background** (`svMode=2`) | SV = reference BT at `t+lookahead`; PID closes the loop | **auto (closed-loop)** | [`pid_control.py:1658-1718`](../src/artisanlib/pid_control.py#L1658); [`canvas.py:5184-5191`](../src/artisanlib/canvas.py#L5184) |
| Fuji SV/RS replay | Replays SV / Ramp-Soak commands into a Fuji PID | auto (Fuji only) | [`canvas.py:6495-6522`](../src/artisanlib/canvas.py#L6495) |
| Profile Transposer | Warp a reference (time & BT) offline | manual/offline | [`transposer.py`](../src/artisanlib/transposer.py) |
| Alarms | Threshold BT/ET/time → slider/PID/SV/Playback | semi-auto (fixed thresholds) | [`alarms.py:898-924`](../src/artisanlib/alarms.py#L898) |
| `load*FromBackground` | Reference carries its PID tuning / alarms / ramp-soak | auto on load | [`main.py:14510-14519`](../src/artisanlib/main.py#L14510) |

**Replay trigger modes** (`replayType`, [`canvas.py:1352`](../src/artisanlib/canvas.py#L1352); UI
[`background.py:196-206`](../src/artisanlib/background.py#L196)): `0=by time`, `1=by BT`, `2=by ET`,
`3=time/BT`, `4=time/ET`. Replaying **by BT** is what makes reproduction robust to a different CHARGE
temperature — the actions slide with the actual bean progress, not the clock.

### The "cold first batch vs warm later batch" problem — where it stands

- **Handled (auto):** **PID follow-background** is closed-loop, so a hotter machine produces a negative
  `SV − BT` error and the PID **backs off power automatically**; `svLookahead` compensates thermal lag
  ([`pid_control.py:1706`](../src/artisanlib/pid_control.py#L1706)). This is the most direct answer to
  "auto-compute heat so the curve matches." Requires a PID-controllable machine (MODBUS/S7/TC4/Fuji/
  software PID).
- **Partly handled (auto):** **replay-by-BT/ET** decouples actions from wall-clock time.
- **The gaps:**
  1. **Pre-TP is forced to by-time** ([`canvas.py:6465-6473`](../src/artisanlib/canvas.py#L6465),
     tooltip [`background.py:233`](../src/artisanlib/background.py#L233)) — exactly the early phase where
     a cold vs warm machine differs most is *not* tracked by BT.
  2. **No adaptive learning between batches** — nothing stores "batch N deviated from the reference by
     X, so nudge batch N+1." (`grep adaptive|feedforward|learn` finds no control logic.)
  3. **Alarms can't reference the background** — alarm sources are only `DeltaET/DeltaBT/ET/BT/extras`
     ([`alarms.py:804-815`](../src/artisanlib/alarms.py#L804)), so you can't alarm on "BT deviates from
     reference by X."
  4. **No explicit charge-temp guard** — no prompt/check that you charged at the reference's CHARGE
     temperature (the nearest thing is follow-background returning SV = reference CHARGE temp pre-charge,
     [`pid_control.py:1687-1702`](../src/artisanlib/pid_control.py#L1687)).
  5. **No single unified button** — the pieces live in the Background dialog (Playback), the PID dialog
     (Follow), Tools ▸ Transposer, and Config ▸ Alarms; the user must enable each.
- **BBP / preheat is accounting only** — `preheatenergies`/`betweenbatchenergies` and `roastbatchpos`
  ([`canvas.py:17100`](../src/artisanlib/canvas.py#L17100)) affect the **energy/CO₂ calculator**, not
  control. They do *not* steer a batch.

### Design proposal

#### Phase 1 — "Reproduce previous roast" button (assemble existing pieces, low risk)

A single action/menu item that turns on the pieces that already exist:

```mermaid
flowchart LR
    BTN["Reproduce (auto-adjust)"] --> S1["load target as background + timealign(CHARGE)"]
    BTN --> S2["svMode=2 Follow Background + PID on<br/>loadpidfrombackground"]
    BTN --> S3["Playback Events ON (non-PID channels: air/drum) + ramping"]
    BTN --> S4["Playback Aid ON + beep (human oversight)"]
    BTN --> S5["Playback DROP ON (by BT)"]
```

Code touch points: add an action in `main.py` that calls the same setters the dialogs use
(`background.py` `setplaybackevent`/`setreproduce`, the PID dialog's follow-background setter,
`loadpidfrombackground` [`pid_control.py:1161`](../src/artisanlib/pid_control.py#L1161)). Reuse
`updatePlaybackIndicator` ([`main.py:12384`](../src/artisanlib/main.py#L12384)) for status. **No new
control theory — just orchestration.** This alone gives closed-loop reproduction with cold/warm
compensation on PID-controlled machines.

#### Phase 2 — Close the remaining gaps (genuinely new work)

| Gap | Proposed change | Touch point |
|-----|-----------------|-------------|
| Pre-TP not BT-tracked | Add an option to allow replay-by-BT from CHARGE | [`canvas.py:6460-6473`](../src/artisanlib/canvas.py#L6460) |
| No cross-batch learning | Store BT−reference deviation per batch; add a feed-forward offset to SV / gas next batch | extend `bbpPrevRoast`/cache [`canvas.py:16697`](../src/artisanlib/canvas.py#L16697); add offset in `calcSV` [`pid_control.py:1706`](../src/artisanlib/pid_control.py#L1706) or ramp [`canvas.py:6625`](../src/artisanlib/canvas.py#L6625) |
| No deviation alarms | Add "background BT/ET" as an alarm source | [`alarms.py:804-815`](../src/artisanlib/alarms.py#L804) |
| No charge-temp guard | Compare live CHARGE BT vs `temp2B[timeindexB[0]]`, warn pre-charge | CHARGE/autoCHARGE path [`canvas.py:5121`](../src/artisanlib/canvas.py#L5121) |

### Feasibility summary

| Machine type | Best reproduction path today | Cold/warm auto-compensation? |
|--------------|------------------------------|------------------------------|
| PID-controllable (MODBUS/S7/TC4/Fuji/software PID) | **Follow Background** (closed-loop) + Playback for non-PID channels | **Yes**, automatic within PID authority |
| Manual gas/air only | Playback Aid (prompts) + Playback Events (open-loop) | **No** — open-loop can't self-correct; needs the Phase-2 feed-forward model |

### One-line takeaway

Artisan already has the two pillars — **event replay** (Aid / Events / DROP) and **closed-loop PID
follow-background** (which auto-compensates a hotter/colder machine). A **Phase-1 "Reproduce" button**
can be assembled from existing parts with no new control logic; **truly guaranteed** reproduction on
manual machines, early-phase BT tracking, deviation alarms, and cross-batch adaptive learning are the
**net-new** pieces.

---

[← Back to index](README.md)
