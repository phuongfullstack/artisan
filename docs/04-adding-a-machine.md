# 04 — Adding a Machine or Device

[← Device Layer](03-device-layer.md) · [Index](README.md) · Next: [UI & UX →](05-ui-and-ux.md)

This is the practical extension guide. It assumes you've read [doc 03](03-device-layer.md) (the device
layer concepts). The single most useful command before you start:

```bash
grep -rn "ADD DEVICE:" src/
```

The codebase tags **every** site that must change to add a device with the comment `ADD DEVICE:`
(~13 sites across `comm.py`, `devices.py`, and `canvas.py`). That grep *is* the master checklist.

---

## 1. First decide: which path?

```mermaid
flowchart TD
    Q{"Does the machine speak a<br/>generic protocol?<br/>(MODBUS / S7 / MQTT / WebSocket)"}
    Q -->|Yes| A["PATH A — config only<br/>Write one .aset preset.<br/>No Python. No new device id."]
    Q -->|"No — bespoke protocol<br/>(custom serial/TCP/BLE frames)"| B["PATH B — Python driver<br/>New driver module + register at<br/>~14 sites (the ADD DEVICE: tags)."]
```

Evidence from git history confirms these are genuinely two different workflows:

- **Path A**: commits like `ddc93936e` / `9334ed75f` (Schuilenburg & Joper PLC) **only add/edit
  `.aset` files**.
- **Path B**: commit `1740d961e` ("adds support for Orbiter smart roaster") touches
  `async_comm.py, canvas.py, comm.py, devices.py, main.py` (+ the `orbiter.py` driver in `9c1919a74`).
  It's the cleanest reference PR for the full path.

---

## 2. PATH A — generic-protocol machine (no code)

Use this for anything that talks MODBUS, Siemens S7, MQTT, or WebSocket. Examples already in the
tree: Schuilenburg (Unitronics/PLC MODBUS), Joper (PLC), Pratter (Autonics/PLC), Giesen (S7),
ROEST (MQTT).

**Checklist:**

1. **Identify the base protocol device id:** MODBUS `29`, S7 `79`, MQTT `201`, WebSocket `111`.
2. **Create the folder + file:** `src/includes/Machines/<Brand>/<Model>.aset`.
   (Underscores in the filename become spaces in the menu; subfolders become submenus.)
3. **Fill in the `.aset`** (INI/QSettings). At minimum `[Device] id=<protocol id>` plus the
   protocol-specific section and any extra channels/curves. Copy the closest existing preset —
   e.g. [`ROEST/200.aset`](../src/includes/Machines/ROEST/) for MQTT, `Schuilenburg/PLC.aset` for MODBUS.

   ```ini
   [Device]
   id=201
   [MQTT]
   host=coap.roestcoffee.com
   channel_nodes=data.bt,data.et,...
   [ExtraDev]
   extradevices=202,203,...
   [events]
   default_etypes_set=...
   ```
4. **Done.** Config ▸ Machine shows the new entry automatically — no registration, no rebuild
   (`.aset` files are read at runtime via `os.walk`).

> **How to author an `.aset` in practice:** it's easiest to configure a machine fully inside Artisan
> (Config ▸ Device, Ports, Events, colors…), then use **Help ▸ Save Settings** (or the machine-setup
> export) to dump a `.aset`, and finally drop that file into `includes/Machines/<Brand>/`.

---

## 3. PATH B — bespoke-protocol machine (Python driver)

Use this when the machine has its own serial/TCP/BLE framing (Santoker, Kaleido, Orbiter, IKAWA,
Mugma, Aillio, Hottop, BlueDOT…). Below, `<Machine>` / `<machine>` is your machine's name and
`<id>` is the **next free integer** (append to the end of the device lists — never insert).

```mermaid
flowchart LR
    S1["1. Write driver<br/>artisanlib/&lt;machine&gt;.py"] --> S2["2. Register in canvas.py<br/>(devices[] + connect/disconnect + list flags)"]
    S2 --> S3["3. Add read fn in comm.py<br/>(&lt;Machine&gt;_BTET + devicefunctionlist)"]
    S3 --> S4["4. Wire dialog in devices.py<br/>(elif meter == …)"]
    S4 --> S5["5. ApplicationWindow attrs in main.py<br/>(self.&lt;machine&gt;, host/port, signals)"]
    S5 --> S6["6. (recommended) .aset preset + tests + translations"]
```

### Step 1 — Write the driver `src/artisanlib/<machine>.py`

- Inherit **`AsyncComm`** ([`async_comm.py:254`](../src/artisanlib/async_comm.py#L254)) for socket/serial,
  or **`ClientBLE`** ([`ble_port.py:255`](../src/artisanlib/ble_port.py#L255)) for BLE.
- Override `read_msg` (parse a frame) and `reset_readings`; expose `getBT/getET/…`; add `send_msg` if
  you need to control the machine; accept `*_handler` callbacks for auto CHARGE/DROP.
- Templates: shortest → [`bluedot.py`](../src/artisanlib/bluedot.py); full-featured →
  [`santoker.py`](../src/artisanlib/santoker.py) / [`orbiter.py`](../src/artisanlib/orbiter.py).

### Step 2 — Register in `canvas.py` (all the `ADD DEVICE:` tags)

| What | Where | When |
|------|-------|------|
| Append name to `qmc.devices` | [`canvas.py:800`](../src/artisanlib/canvas.py#L800) | **always** (main device: plain name; extra channels: prefix `+`) |
| Add to `phidgetDevices` | [`:1013`](../src/artisanlib/canvas.py#L1013) | only if a Phidget |
| Add id to `nonSerialDevices` | [`:1054`](../src/artisanlib/canvas.py#L1054) | if BLE/socket (not the standard serial port config) |
| Add to `nonTempDevices` | [`:1087`](../src/artisanlib/canvas.py#L1087) | if a channel is power/fan/RoR, not a temperature |
| `specialDevices` / `binaryDevices` | [`:1180`](../src/artisanlib/canvas.py#L1180) / [`:1190`](../src/artisanlib/canvas.py#L1190) | binary/special channels; update `dummy_or_special_device` [`:2617`](../src/artisanlib/canvas.py#L2617) if needed |
| Update `intChannel` | [`:4471`](../src/artisanlib/canvas.py#L4471) (tag at [`:4466`](../src/artisanlib/canvas.py#L4466)) | if the channel returns ints |
| **Connect logic** | the `ADD DEVICE:` block at [`:13442`](../src/artisanlib/canvas.py#L13442) | **always** — `elif self.device == <id>:` import driver, create `self.aw.<machine> = …(serial/host, handlers)`, `setLogging`, `.start()` (models: Santoker `:13461`, Kaleido `:13503`, Orbiter `:13544`) |
| **Disconnect logic** | around [`:13688`](../src/artisanlib/canvas.py#L13688) | **always** — `elif self.device == <id> and self.aw.<machine> is not None: self.aw.<machine>.stop(); self.aw.<machine> = None` |

### Step 3 — Add the read function in `comm.py`

Tag at [`comm.py:375`](../src/artisanlib/comm.py#L375).

1. Write `def <Machine>_BTET(self) -> tuple[float,float,float]:` (and any extra channels) reading from
   `self.aw.<machine>`. Model: `Santoker_BTET` [`:2084`](../src/artisanlib/comm.py#L2084).
2. Append those methods to `self.devicefunctionlist` ([`:377`](../src/artisanlib/comm.py#L377)) **in the
   exact index order matching `qmc.devices`**.

### Step 4 — Wire the config dialog in `devices.py`

Tags at [`devices.py:4582`](../src/artisanlib/devices.py#L4582) / `4590` / `4597`.

1. In `okEvent`, add `elif meter == '<Main device name>': self.aw.qmc.device = <id>`
   (models: Santoker [`:4295`](../src/artisanlib/devices.py#L4295), Orbiter [`:4540`](../src/artisanlib/devices.py#L4540)).
   The Meter combobox auto-populates from `qmc.devices`, so you don't touch the widget list.
2. Add an entry to `devssettings` ([`:4599`](../src/artisanlib/devices.py#L4599)) for the default serial
   settings (and `ssettings` [`:4594`](../src/artisanlib/devices.py#L4594) if you need a new serial preset).
3. *(optional)* Add a host/port GroupBox if the machine is networked (models: Santoker/Kaleido
   GroupBoxes at [`devices.py:1302`](../src/artisanlib/devices.py#L1302)/`1335`).

### Step 5 — Add attributes & signals on `ApplicationWindow` (`main.py`)

1. Declare `self.<machine>: <Driver>|None = None` (remember `__slots__`!). Model: `self.orbiter`.
2. Add host/port/BLE flags if networked (`<machine>Host/<machine>Port/<machine>BLE`) and load/save
   them in `loadSettings`/`closeEvent`.
3. If the machine is controllable via Alarms/Events, add a `pyqtSignal` + slot to send commands
   (model: `orbiterSendMessageSignal`/`orbiterSendMessage`).

### Step 6 — Recommended finishing touches

- Create `src/includes/Machines/<Brand>/<Model>.aset` pointing `[Device] id=<new id>` so users get
  a one-click setup (Path A applied on top of your driver).
- Add a unit test in `src/test/unitary/artisanlib/` (see `test_comm.py`, `test_kaleido.py`,
  `test_santoker.py` for patterns).
- Update translations for any new UI strings (see [doc 06 §8](06-running-testing-debugging.md)).

---

## 4. The one rule you must not break

> **Device id = index into three parallel lists (`qmc.devices`, `ser.devicefunctionlist`, and the
> `devices.py` dispatch). Ids are APPEND-ONLY.** Inserting or removing in the middle renumbers every
> device after it and silently breaks every saved profile that references those ids.

If you ever need to "remove" a device, leave a placeholder in the list rather than deleting the slot.

---

## 5. Quick reference: touch-count per path

| Path | Files touched | Rebuild needed? |
|------|---------------|-----------------|
| **A** (generic protocol) | 1 new `.aset` | No — read at runtime |
| **B** (bespoke driver) | 1 new driver + ~8 sites in `canvas.py` + 2 in `comm.py` + 3 in `devices.py` + a few attrs/signals in `main.py` (+ optional `.aset`, tests, translations) | Only if you add new `.ui`/`.ts`/`.proto` (see doc 06) |

---

Next: [UI & UX Layer →](05-ui-and-ux.md)
