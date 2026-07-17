# 03 — Device / Communication Layer

[← Data Model & Sampling](02-data-model-and-sampling.md) · [Index](README.md) · Next: [Adding a Machine →](04-adding-a-machine.md)

This layer is where Artisan talks to hardware — reading temperatures and writing control commands.
It's also the layer you extend most often. This doc explains *how it's structured*; doc 04 is the
step-by-step *checklist* for adding a new machine.

---

## 1. The three roles

Artisan cleanly separates three responsibilities:

```mermaid
flowchart TB
    subgraph facade["Facade — comm.py"]
        SER["serialport (aw.ser)<br/>devicefunctionlist: one method per data channel<br/>each returns (tx, ET, BT)"]
    end
    subgraph registry["Registry (3 parallel, index-aligned lists)"]
        NAMES["qmc.devices — names (canvas.py:800)"]
        FUNCS["ser.devicefunctionlist — read fns (comm.py:377)"]
        DISP["devices.py okEvent — name → qmc.device id"]
    end
    subgraph drivers["Per-machine drivers (own protocols)"]
        D["santoker · kaleido · orbiter · ikawa · aillio · hottop · mugma · bluedot …"]
    end
    subgraph proto["Generic protocols (embedded in comm.py)"]
        P["MODBUS · S7 · MQTT · WebSocket · Phidget · Yocto"]
    end
    SER --> registry
    SER --> proto
    SER --> drivers
```

1. **`serialport`** ([`comm.py:236`](../src/artisanlib/comm.py#L236)) — the object `aw.ser`. A facade
   that gathers **every** device's "read one sample" function. Each channel is a method returning
   `tuple[time_ms, channel2/ET, channel1/BT]`.
2. **The device registry** — three parallel, **index-aligned** lists. The index *is* the device id:
   - `qmc.devices` — display names ([`canvas.py:800`](../src/artisanlib/canvas.py#L800))
   - `ser.devicefunctionlist` — the read functions ([`comm.py:377`](../src/artisanlib/comm.py#L377))
   - the `if/elif meter == …` dispatch in the config dialog ([`devices.py`](../src/artisanlib/devices.py))
     that maps a chosen name → `qmc.device` id
3. **Per-machine drivers** — separate modules for machines with bespoke protocols. Most inherit
   `AsyncComm` (socket/serial) or `ClientBLE` (Bluetooth).

The sampling loop calls straight through the registry:

```python
self.aw.ser.devicefunctionlist[self.aw.qmc.device]()       # canvas.py:19782  main device
self.aw.extraser[i].devicefunctionlist[extradevices[i]]()  # canvas.py:19798  extra devices
```

> **The core invariant:** **device id = index in these lists, and the lists are append-only.**
> Never insert or remove in the middle — old `.alog` profiles store the numeric id, so reordering
> silently corrupts how existing profiles map to devices.

---

## 2. `serialport` and the read functions

`class serialport` ([`comm.py:236`](../src/artisanlib/comm.py#L236)) holds the shared serial config
(`comport`, `baudrate`, `bytesize`, `parity`, `stopbits`, `timeout`) plus per-device state. Its heart
is the read-function list:

```python
# comm.py:377
self.devicefunctionlist: list[Callable[..., tuple[float,float,float]]] = [
    self.fujitemperature,  # 0
    self.HH806AU,          # 1
    ...
]
```

The **shape of a read function** is always the same:

```python
def Santoker_BTET(self) -> tuple[float, float, float]:
    tx = self.aw.qmc.timeclock.elapsedMilli()   # 1. timestamp
    t1 = self.aw.santoker.getET()               # 2. read from the driver object
    t2 = self.aw.santoker.getBT()
    if self.aw.qmc.mode == 'F':                 # 3. convert °C→°F if needed
        t1 = fromCtoFstrict(t1); t2 = fromCtoFstrict(t2)
    return tx, t1, t2                            # 4. (time, ET, BT); return -1 if not connected
```

Modern examples: `Santoker_BTET` ([`comm.py:2084`](../src/artisanlib/comm.py#L2084)),
`Kaleido_BTET` ([`:2182`](../src/artisanlib/comm.py#L2182)),
`Orbiter_BTET` ([`:2267`](../src/artisanlib/comm.py#L2267)),
`Mugma_BTET` ([`:2144`](../src/artisanlib/comm.py#L2144)),
`Ikawa` ([`:2324`](../src/artisanlib/comm.py#L2324)).

### Generic protocols are inlined into `serialport`

Not every device has a driver class. The big general protocols are read directly inside `comm.py`:

- **MODBUS** — `MODBUS()` ([`comm.py:1639`](../src/artisanlib/comm.py#L1639)),
  `MODBUSread()` ([`:3159`](../src/artisanlib/comm.py#L3159)) → reads via `aw.modbus`
- **WebSocket** — `WS()` ([`:1954`](../src/artisanlib/comm.py#L1954)),
  `WSread()` ([`:1921`](../src/artisanlib/comm.py#L1921))
- **MQTT** — `MQTTread()` ([`:1983`](../src/artisanlib/comm.py#L1983))
- **S7** — read via `aw.s7` (device ids 79–82)
- **Phidget / Yocto** — many methods (e.g. `PHIDGET1048` [`:412`](../src/artisanlib/comm.py#L412),
  `YOCTOtemperatures` [`:6541`](../src/artisanlib/comm.py#L6541))

---

## 3. Protocol files (reference table)

| File | Role | Object |
|------|------|--------|
| [`modbusport.py`](../src/artisanlib/modbusport.py) | `class modbusport` ([:87](../src/artisanlib/modbusport.py#L87)). MODBUS RTU/TCP via pymodbus. Reads registers/coils (float/BCD/word/long), batches reads by register range (`readActiveRegisters`, `register_sequences`); writes for control (`writeRegister`, `writeCoil`). | `aw.modbus` |
| [`s7port.py`](../src/artisanlib/s7port.py) | `class s7port` ([:40](../src/artisanlib/s7port.py#L40)). Siemens S7 via snap7. Read/write DB float/int/bool; `setPID`/`setTarget` for PLC PID control. | `aw.s7` |
| [`s7client.py`](../src/artisanlib/s7client.py) | Thin `S7Client(snap7.client.Client)` — wraps `destroy()` for cleanup. | — |
| [`mqttport.py`](../src/artisanlib/mqttport.py) | `class mqttport` ([:39](../src/artisanlib/mqttport.py#L39)) on paho-mqtt. Subscribes topics, parses nodes via expressions (`compile_node_expressions`, `update_data`), `publish` for control. Used by ROEST and generic MQTT machines. | `aw.mqtt` |
| [`wsport.py`](../src/artisanlib/wsport.py) | `class wsport` ([:41](../src/artisanlib/wsport.py#L41)). WebSocket client on its own asyncio loop; request/response correlated by message id. | `aw.ws` |
| [`ble_port.py`](../src/artisanlib/ble_port.py) | BLE infra over bleak. `class BLE` ([:42](../src/artisanlib/ble_port.py#L42)) low-level; **`class ClientBLE(QObject)`** ([:255](../src/artisanlib/ble_port.py#L255)) is the **base class for BLE drivers** (`add_notify/add_write/add_read`, `start/stop`, `on_start/on_connect/on_disconnect` hooks). | — |
| [`bluedot.py`](../src/artisanlib/bluedot.py) | `class BlueDOT(ClientBLE)` ([:33](../src/artisanlib/bluedot.py#L33)) — the **shortest BLE driver** (~100 lines). Great template: declares UUIDs, `notify_callback`, `getBT/getET`. | `aw.thermoworksBlueDOT` |
| [`async_comm.py`](../src/artisanlib/async_comm.py) | **The most important base for modern drivers.** See §4. | — |
| [`ports.py`](../src/artisanlib/ports.py) | Not a protocol — the **Config ▸ Ports** UI: `comportDlg`, `scanModbusDlg`, `scanS7Dlg`. | — |

---

## 4. Driver families (patterns to copy)

There are **two driver families** plus one legacy style.

### 4.1 `AsyncComm`-based (socket/serial) — the recommended pattern

[`async_comm.py` `class AsyncComm`](../src/artisanlib/async_comm.py#L254) runs an asyncio loop in a
background thread (`AsyncLoopThread`). A subclass only overrides:

- `read_msg(stream)` — parse one message from the stream (async)
- `reset_readings()` — reset values on disconnect
- and calls `super().__init__(host, port, serial, connected_handler, disconnected_handler)`

The base handles **everything else**: connect/reconnect loop, write queue, ACK-aware sends
(`send_await`/`write_await`), `start`/`stop`. It supports **both TCP and serial** depending on the
`serial` argument — including `clear_HUPCL` to stop ESP32/Orbiter boards rebooting on connect.

**Canonical full example — [`santoker.py`](../src/artisanlib/santoker.py):**
`class Santoker(AsyncComm)` ([:94](../src/artisanlib/santoker.py#L94)) defines protocol constants,
state getters (`getBT/getET/getPower/…`), a `register_reading` decoder that also fires charge/dry/
fcs/scs/drop **event handlers** (so the machine can auto-mark CHARGE/DROP), `read_msg` (frame + CRC),
and `create_msg`/`send_msg` for control commands. It even overrides `start`/`stop` to branch between
socket and BLE (Santoker Cube). Same family: `orbiter.py`, `mugma.py`, `hottop.py`, `kaleido.py`
(`KaleidoPort`, which wraps both serial and WebSocket).

### 4.2 `ClientBLE`-based (Bluetooth LE)

Template: `bluedot.py`; larger: `ikawa.py` (`class IKAWA_BLE(ClientBLE)`
[:357](../src/artisanlib/ikawa.py#L357)). In `__init__` you declare service/characteristic UUIDs via
`add_device_description/add_notify/add_write`, handle data in `notify_callback`, and expose getters.
`start()`/`stop()` come from the base.

### 4.3 Legacy self-managed drivers

`aillio_r1.py` / `aillio_r2.py` (`class AillioR1`/`AillioR2`) use pyusb and their own threads and
inherit nothing. This shows the base class is *recommended, not required* — but prefer `AsyncComm`
for anything new.

### 4.4 ⚠️ Driver vs. importer — a common trap

**Many files are named after a roaster brand but are NOT communication drivers** — they are
**profile importers** (File ▸ Import from a vendor's exported file):

| File | Actually is… | The real machine connects via… |
|------|--------------|-------------------------------|
| [`giesen.py`](../src/artisanlib/giesen.py) | CSV importer | **S7** (Giesen `.aset` uses `[Device] id=79`) |
| [`loring.py`](../src/artisanlib/loring.py) | CSV importer | (its own setup) |
| [`roest.py`](../src/artisanlib/roest.py) | CSV importer **+** a cloud REST dialog (`getMachines`, `ROESTdialog`) | **MQTT** (ROEST `.aset` uses `[Device] id=201` + `[MQTT]`) |
| `petroncini.py`, `stronghold.py`, `hibean.py`, `cropster.py`, `roastlog.py`, `roastpath.py` | importers | — |

> **Rule of thumb:** a filename matching a brand does **not** imply a comm driver. Check whether the
> class inherits `AsyncComm`/`ClientBLE` (driver) or just exposes `extractProfile…` functions (importer).

---

## 5. Machine presets — `includes/Machines/*.aset`

[`includes/Machines/`](../src/includes/Machines/) holds **258 `.aset` files** across ~90 brand folders
(e.g. `ROEST/`, `Santoker/`, `Orbiter/OB-1.aset`, `Giesen/W6A.aset`, `Schuilenburg/PLC.aset`).

Each `.aset` is an **INI-style QSettings file** — a ready-made preset that configures *everything* for
a machine in one click: device id, serial/network settings, extra devices, curve colors, MQTT/MODBUS
node mapping, quantifiers, events. Example `ROEST/200.aset`:

```ini
[Device]
id=201                                          ; MQTT
[MQTT]
host=coap.roestcoffee.com
channel_nodes=data.bt,data.et,...
[ExtraDev]
extradevices=202,203,...
[events]
default_etypes_set=...
```

**How presets reach the menu (no code needed):** `populateListMenu('Machines','.aset', …)`
([`main.py:5810`](../src/artisanlib/main.py#L5810), called from `populateMachineMenu`
[`:5882`](../src/artisanlib/main.py#L5882)) does an `os.walk` of the `Machines` folder — each subfolder
becomes a submenu, each `.aset` becomes a `QAction`. Selecting one calls
`openMachineSettings` → `loadSettings(machine=True)` ([`:5885`](../src/artisanlib/main.py#L5885)) which
**merges** the preset into the current config.

> **Consequence:** a machine that speaks a *generic* protocol (MODBUS/S7/MQTT/WebSocket) needs **no
> Python at all** — just a correct `.aset`. That's why most of the 258 presets have no driver.

---

## 6. PID & control (writing back to the machine)

Reading is half the story; Artisan also drives the roaster.

- [`pid.py`](../src/artisanlib/pid.py) — `class PID` ([:75](../src/artisanlib/pid.py#L75)): the pure
  **software PID** that runs *inside* Artisan (anti-windup/back-calculation, derivative filtering,
  `update` computes duty, `setTarget/setPID/setLimits`, `setControl` attaches a callback that pushes
  duty out to hardware — Phidget/Yocto/Arduino). Used when the machine has no hardware PID.
- [`pid_control.py`](../src/artisanlib/pid_control.py):
  - `class FujiPID` ([:44](../src/artisanlib/pid_control.py#L44)) — hardware Fuji PXG/PXR/PXF PID over
    MODBUS (`setsv`, ramp/soak `setrampsoak`, `setsegment`).
  - `class PIDcontrol` ([:1140](../src/artisanlib/pid_control.py#L1140)) — the coordinator that chooses
    software vs external PID (`externalPIDControl`), `pidOn`, `togglePID`, `setEnergy`. This is where
    PID output is wired to sliders/energy and to the control ports.
- [`pid_dialogs.py`](../src/artisanlib/pid_dialogs.py) — the PID config dialogs (`PID_DlgControl` for
  software; `PX…pidDlgControl` for Fuji; `DTApidDlgControl` for Delta DTA).

**Where the actual writes happen:** `modbusport.writeRegister/writeCoil`,
`s7port.writeFloat/writeInt/writeBool/setTarget`, the `phidgetOUT*`/`yocto*` methods in `comm.py`, and
each driver's `send_msg` (e.g. `Santoker.send_msg` [`santoker.py:355`](../src/artisanlib/santoker.py#L355)).
**Auto CHARGE/DROP** is emitted by the driver via a handler, which `canvas.py` turns into a
`markXSignal` (e.g. Orbiter `comm.py:2276`, Kaleido `comm.py:2191`, Santoker `charge_handler`
`canvas.py:13480`).

---

## 7. Summary for extenders

- `grep -rn "ADD DEVICE:" src/` first — the codebase self-documents every site you must change.
- Decide the path up front: **A** (just an `.aset`) for MODBUS/S7/MQTT/WebSocket machines; **B**
  (driver + registry) for a bespoke protocol.
- Never reorder/remove entries in `qmc.devices` / `devicefunctionlist` — ids are positional.
- Prefer inheriting `AsyncComm` or `ClientBLE` to reuse connect/reconnect, the write queue, and
  ACK-aware `send_await`.
- Remember the driver-vs-importer distinction (§4.4).

The full step-by-step is in **[doc 04 →](04-adding-a-machine.md)**.
