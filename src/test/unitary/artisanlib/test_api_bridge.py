"""Unit and integration tests for artisanlib.api_bridge.

Unit tests cover the pure logic and safety of the bridge with mocks (no network):
command parsing, CSWSH/token authentication, telemetry collection, milestone
mapping, and command input-validation / dispatch.

The integration test starts the real WebSocket server on a free port, connects a
real client, and checks the handshake, an ack round-trip and CSWSH rejection,
then tears the server down. It runs its own event loop via asyncio.run so it does
not depend on any pytest-asyncio configuration.
"""

import os
import json
import socket
import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QApplication

from artisanlib.api_bridge import APIBridge, _COMMANDS, _MARK_MILESTONES, _IMPORT_READERS


@pytest.fixture(scope='module', autouse=True)
def qapp() -> Any:
    # a single QApplication is required to instantiate the QObject-based bridge
    return QApplication.instance() or QApplication([])


def _free_port() -> int:
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def _make_bridge(port: int = 0) -> APIBridge:
    aw: Any = QObject()  # serves as the parent QObject and the app reference
    qmc = MagicMock()
    qmc.flagon = False
    qmc.flagstart = False
    qmc.timex = [1.0, 2.0]
    qmc.temp1 = [180.0, 181.0]
    qmc.temp2 = [90.0, 91.0]
    qmc.delta1 = [1.0, 1.1]
    qmc.delta2 = [2.0, 2.1]
    qmc.timeB = [1.0, 2.0]      # background reference arrays
    qmc.temp1B = [170.0, 171.0]
    qmc.temp2B = [88.0, 89.0]
    qmc.timeindex = [-1, 0, 0, 0, 0, 0, 0, 0]
    qmc.specialevents = []
    qmc.backgroundprofile = None
    qmc.TPalarmtimeindex = None
    qmc.statisticstimes = [0.0, 0.0, 0.0, 0.0, 0.0]
    qmc.specialeventstype = []
    qmc.specialeventsvalue = []
    qmc.specialeventsStrings = []
    qmc.backgroundEvents = []       # background event records (Plan 28), mirror specialevents*
    qmc.backgroundEtypes = []
    qmc.backgroundEvalues = []
    qmc.backgroundEStrings = []
    qmc.replayType = 0
    qmc.replayDropType = 0
    qmc.ramp_lookahead = 0
    qmc.mode = 'C'          # engine native temperature unit ('C'/'F'); serializable for hello/snapshot
    qmc.etypes = ['Air', 'Drum', 'Damper', 'Burner', '--']  # custom-event button type names
    qmc.flavorlabels = ['Acidity', 'Sweetness', 'Body', 'Aroma']  # cupping/flavor spider axes
    qmc.flavors = [5.0, 5.0, 5.0, 5.0]  # 0-10 scale (canvas.py setFlavorChartScore: value/10)
    qmc.devices = ['Omega HH806AU', 'MODBUS', 'NONE', '+MODBUS 34', '-Probat Middleware', 'S7', 'WebSocket']
    qmc.device = 3          # index 2 -> 'NONE' in the synthetic list (id = index + 1)
    qmc.delay = 2000
    qmc.min_delay = 100
    qmc.phases = [300, 300, 390, 450]  # Fahrenheit defaults (canvas.py phases_fahrenheit_defaults)
    qmc.phasesbuttonflag = False
    qmc.deltaETfilter = 7   # UI shows round((7-1)/2) = 3
    qmc.deltaBTfilter = 7
    qmc.deltaETspan = 20
    qmc.deltaBTspan = 20
    qmc.optimalSmoothing = False
    qmc.DeltaETflag = True
    qmc.DeltaBTflag = True
    qmc.swapETBT = False
    qmc.ylimit = 250
    qmc.ylimit_min = 0
    qmc.ylimit_min_max = -9999
    qmc.ylimit_max = 9999
    qmc.zlimit = 25
    qmc.zlimit_min = 0
    qmc.zlimit_min_max = -500
    qmc.zlimit_max = 500
    qmc.locktimex = False
    qmc.locktimex_start = 0.0
    qmc.locktimex_end = 600.0
    # --- roast-properties metadata (Plan 7) ---
    qmc.title = 'Roaster Scope'
    qmc.beans = 'Ethiopia Guji'
    qmc.weight = (1000.0, 850.0, 'g')
    qmc.volume = (0.0, 0.0, 'l')
    qmc.density = (700.0, 'g', 1.0, 'l')
    qmc.density_roasted = (560.0, 'g', 1.0, 'l')
    qmc.moisture_greens = 11.5
    qmc.moisture_roasted = 2.0
    qmc.whole_color = 55.0
    qmc.ground_color = 62.0
    qmc.color_system_idx = 1
    qmc.beansize_min = 14
    qmc.beansize_max = 18
    qmc.roastbatchprefix = '#'
    qmc.roastbatchnr = 42
    qmc.roastbatchpos = 1
    qmc.batchcounter = -1  # fixture starts inactive (Artisan's own real default is 0/active;
                           # -1 here just gives the tests a clean, deterministic starting state)
    qmc.roastepoch = 1700000000
    qmc.roastertype = 'Test Roaster'
    qmc.roastersize = 5.0
    qmc.ambientTemp = 20.0
    qmc.ambient_humidity = 50.0
    qmc.ambient_pressure = 1013.0
    qmc.roastingnotes = 'notes'
    qmc.cuppingnotes = 'cupping'
    qmc.calcEnergyuse = MagicMock(return_value=(
        {'BTU_batch': 1234.5, 'CO2_batch': 678.9, 'CO2_batch_per_green_kg': 0.68}, []))
    # --- analysis (Plan 17 A1) ---
    qmc.timeindexB = [-1, 0, 0, 0, 0, 0, 0, 0]
    qmc.backgroundprofile = None
    qmc.analysisresultsstr = ''
    aw.qmc = qmc
    aw.moveslider = MagicMock()
    aw.fireslideraction = MagicMock()
    aw.recordextraevent = MagicMock()
    aw.recordsliderevent = MagicMock()
    aw.buttonlistmaxlen = 4
    aw.eventslidervisibilities = [1, 1, 1, 1]
    aw.eventslideractions = [0, 0, 0, 0]
    aw.eventslidercommands = ['', '', '', '']
    aw.eventslideroffsets = [0.0, 0.0, 0.0, 0.0]
    aw.eventsliderfactors = [1.0, 1.0, 1.0, 1.0]
    aw.eventslidermin = [0, 0, 0, 0]
    aw.eventslidermax = [100, 100, 100, 100]
    aw.eventsliderBernoulli = [0, 0, 0, 0]
    aw.eventslidercoarse = [0, 0, 0, 0]
    aw.eventslidertemp = [0, 0, 0, 0]
    aw.eventsliderunits = ['', '', '', '']
    aw.eventslidervalues = [0, 0, 0, 0]
    aw.extraeventslabels = []
    aw.extraeventsdescriptions = []
    aw.extraeventstypes = []
    aw.extraeventsvalues = []
    aw.extraeventsactions = []
    aw.extraeventsactionstrings = []
    aw.extraeventsvisibility = []
    aw.extraeventbuttoncolor = []
    aw.extraeventbuttontextcolor = []
    aw.pidcontrol = MagicMock()
    aw.curFile = None
    aw.fileSave = MagicMock(return_value=True)
    aw.loadFile = MagicMock()
    aw.loadSettings = MagicMock()
    aw.loadBackgroundSignal = MagicMock()
    aw.deleteBackground = MagicMock()
    aw.exportCSV = MagicMock(return_value=True)
    aw.exportJSON = MagicMock(return_value=True)
    aw.exportExcel = MagicMock(return_value=True)
    aw.importCSV = MagicMock(return_value=True)
    aw.importJSON = MagicMock(return_value=True)
    aw.importExternal = MagicMock()
    aw.importExternalURL = MagicMock()
    aw.rankingSpreadsheetCreate = MagicMock()
    aw.roastReport = MagicMock()
    aw.QtWebEngineSupport = True
    qmc.reset = MagicMock(return_value=True)
    # PID state (aw.pidcontrol is a MagicMock; give it concrete, serializable values)
    aw.pidcontrol.pidActive = False
    aw.pidcontrol.sv = None
    aw.pidcontrol.pidKp = 15.0
    aw.pidcontrol.pidKi = 0.01
    aw.pidcontrol.pidKd = 20.0
    aw.pidcontrol.ramp_soak_engaged = 0
    qmc.pid = MagicMock()
    qmc.pid.getDuty = MagicMock(return_value=None)
    # alarm table (11 parallel arrays + semaphore), empty by default
    qmc.alarmflag = []
    qmc.alarmguard = []
    qmc.alarmnegguard = []
    qmc.alarmtime = []
    qmc.alarmoffset = []
    qmc.alarmsource = []
    qmc.alarmcond = []
    qmc.alarmtemperature = []
    qmc.alarmaction = []
    qmc.alarmbeep = []
    qmc.alarmstrings = []
    qmc.alarmSemaphore = MagicMock()
    qmc.alarmSemaphore.available.return_value = 1
    # --- comm/ports config (Plan 16) ---
    aw.ser = MagicMock()
    aw.ser.comport = 'COM3'
    aw.ser.baudrate = 9600
    aw.ser.bytesize = 8
    aw.ser.parity = 'N'
    aw.ser.stopbits = 1
    aw.ser.timeout = 2
    aw.modbus = MagicMock()
    aw.modbus.type = 0
    aw.modbus.host = '192.168.1.50'
    aw.modbus.port = 502
    aw.modbus.comport = 'COM4'
    aw.modbus.baudrate = 9600
    aw.s7 = MagicMock()
    aw.s7.host = '192.168.1.51'
    aw.s7.port = 102
    aw.s7.rack = 0
    aw.s7.slot = 1
    aw.mqtt = MagicMock()
    aw.mqtt.host = 'mqtt.example.com'
    aw.mqtt.port = 1883
    aw.mqtt.user = 'roaster'
    aw.mqtt.password = 'sekret'  # must NEVER appear in _comm_config()'s output
    aw.mqtt.topic = 'roastworld/telemetry'
    aw.ws = MagicMock()
    aw.ws.host = '192.168.1.52'
    aw.ws.port = 8080
    aw.ws.path = '/ws'
    aw.ws.machineID = 3  # wsport.py declares machineID:int (not str)
    # --- extra-device telemetry (Plan 16 A3) ---
    qmc.extradevices = [29, 6]  # 2 extra channels (device-type ids, unused by _extra_devices)
    qmc.extraname1 = ['Drum RPM', 'Gas']
    qmc.extraname2 = ['', 'Air']
    qmc.extradevicecolor1 = ['#ff0000', '#00ff00']
    qmc.extradevicecolor2 = ['#000000', '#0000ff']
    qmc.extratemp1 = [[60.0, 61.0, 62.0], [10.0]]
    qmc.extratemp2 = [[], [5.0, 5.5]]
    # --- weight-scale telemetry (Plan 16 A4) ---
    aw.scale_manager = MagicMock()
    aw.scale_manager.is_scale1_connected = MagicMock(return_value=True)
    aw.scale_manager.get_scale1_id = MagicMock(return_value='AA:BB:CC:DD:EE:FF')
    aw.scale_manager.get_scale1_last_weight = MagicMock(return_value=850)
    aw.scale_manager.is_scale2_connected = MagicMock(return_value=False)
    aw.scale_manager.get_scale2_id = MagicMock(return_value=None)
    aw.scale_manager.get_scale2_last_weight = MagicMock(return_value=None)
    aw.get_custom_scale_name = MagicMock(return_value='Kitchen Scale')
    # --- analysis (Plan 17 A1) ---
    aw.analysisfitCurves = MagicMock()
    # --- wheel graph (Plan 22) ---
    aw.getWheelGraph = MagicMock(return_value={
        'wheelnames': [['a', 'b']],
        'segmentlengths': [[60.0, 40.0]],
        'segmentsalpha': [[1.0, 1.0]],
        'wradii': [100.0],
        'startangle': [0.0],
        'projection': [0],
        'wheeltextsize': [10],
        'wheelcolor': [['#111111', '#222222']],
        'wheelparent': [[0, 0]],
        'wheeledge': 0.01,
        'wheellinewidth': 2.0,
        'wheellinecolor': '#ffffff',
        'wheeltextcolor': '#ffffff',
        'wheelaspect': 1.0,
    })
    aw.loadWheel = MagicMock()
    aw.simulator = None
    aw.simulatorpath = ''
    aw.plusAddPath = MagicMock()
    aw.disableLoadImportConvertMenus = MagicMock()
    aw.enableLoadImportConvertMenus = MagicMock()
    aw.updateWindowTitle = MagicMock()
    aw.sample_loop_running = True
    aw.simulatorAction = MagicMock()
    aw.buttonONOFF = MagicMock()
    aw.buttonSTARTSTOP = MagicMock()
    aw.pushbuttonstyles = {'OFF': '', 'STOP': ''}
    qmc.timeclock = MagicMock()
    qmc.timeclock.base = MagicMock(return_value=1000)
    qmc.safesaveflag = True
    qmc.plus_beans_reminder_on_start = True
    qmc.updateDeltaSamples = MagicMock()
    qmc.redraw = MagicMock()
    return APIBridge(aw, port or _free_port())


def _aw(bridge: APIBridge) -> Any:
    # the bridge's aw is a mock in tests; return it as Any so mock assertions type-check
    return bridge.aw


def _request(origin: 'str|None' = None, token: 'str|None' = None) -> Any:
    req = MagicMock()
    req.headers.get.return_value = origin
    req.query.get.return_value = token
    return req


# --- command parsing -----------------------------------------------------------------------------

def test_parse_command_valid() -> None:
    assert APIBridge._parse_command('{"cmd":"monitor","on":true}') == {'cmd': 'monitor', 'on': True}

def test_parse_command_invalid_json() -> None:
    assert APIBridge._parse_command('not json') is None

def test_parse_command_unknown_cmd() -> None:
    assert APIBridge._parse_command('{"cmd":"launch_missiles"}') is None

def test_parse_command_non_dict() -> None:
    assert APIBridge._parse_command('[1, 2, 3]') is None

def test_hello_shape() -> None:
    hello = _make_bridge()._hello()
    assert hello['type'] == 'hello'
    assert hello['protocol'] == 1
    assert set(hello['commands']) >= {'snapshot', 'profile', 'config', 'monitor', 'ping'}
    assert sorted(hello['milestones']) == sorted(_MARK_MILESTONES)
    assert isinstance(hello['interval_ms'], int)


# --- authentication (CSWSH mitigation + token) ---------------------------------------------------

def test_auth_no_origin_allowed() -> None:
    assert _make_bridge()._auth_ok(_request(origin=None)) is True

def test_auth_foreign_origin_rejected() -> None:
    assert _make_bridge()._auth_ok(_request(origin='http://evil.example')) is False

def test_auth_allow_listed_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('ARTISAN_API_BRIDGE_ORIGINS', 'http://good.example, http://ok.example')
    bridge = _make_bridge()
    assert bridge._auth_ok(_request(origin='http://good.example')) is True
    assert bridge._auth_ok(_request(origin='http://evil.example')) is False

def test_auth_token_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('ARTISAN_API_BRIDGE_TOKEN', 'secret')
    bridge = _make_bridge()
    assert bridge._auth_ok(_request(token=None)) is False
    assert bridge._auth_ok(_request(token='wrong')) is False
    assert bridge._auth_ok(_request(token='secret')) is True


# --- telemetry -----------------------------------------------------------------------------------

def test_collect_shape() -> None:
    t = _make_bridge()._collect()
    assert t['type'] == 'telemetry'
    assert t['et'] == 181.0 and t['bt'] == 91.0
    assert t['ror_et'] == 1.1 and t['ror_bt'] == 2.1
    assert t['state'] == {'monitoring': False, 'recording': False}
    assert t['timeindex'] == [-1, 0, 0, 0, 0, 0, 0, 0]
    assert t['events_count'] == 0

def test_last_empty_is_none() -> None:
    assert APIBridge._last([]) is None
    assert APIBridge._last([1.0, 2.0]) == 2.0


# --- phases ------------------------------------------------------------------------------------

def _qmc_with(timex: list, timeindex: list, tp: 'int|None' = None) -> Any:
    q = MagicMock()
    q.timex = timex
    q.timeindex = timeindex
    q.TPalarmtimeindex = tp
    return q

def test_phases_not_charged_is_zero() -> None:
    p = APIBridge._phases(_qmc_with([0.0, 1.0], [-1, 0, 0, 0, 0, 0, 0, 0]))
    assert p == {'tp': None, 'dry': 0.0, 'mai': 0.0, 'dev': 0.0}

def test_phases_full_breakdown() -> None:
    # CHARGE@idx0(t0) DRYend@idx1(t30) FCs@idx3(t90), now=t120 -> dry25% mai50% dev25%
    p = APIBridge._phases(_qmc_with([0.0, 30.0, 60.0, 90.0, 120.0],
                                    [0, 1, 3, 0, 0, 0, 0, 0], tp=2))
    assert p['dry'] == 25.0 and p['mai'] == 50.0 and p['dev'] == 25.0
    assert p['tp'] == 60.0

def test_phases_dry_only_is_100pct() -> None:
    # charged, no DRYend yet -> all elapsed time is the drying phase
    p = APIBridge._phases(_qmc_with([0.0, 30.0, 60.0], [0, 0, 0, 0, 0, 0, 0, 0]))
    assert p['dry'] == 100.0 and p['mai'] == 0.0 and p['dev'] == 0.0

def test_phases_frozen_after_drop() -> None:
    # CHARGE@t0 DRYend@t30 FCs@t90 DROP@t120, now=t150 (cooling) -> stable 25/50/25, sums to 100
    p = APIBridge._phases(_qmc_with([0.0, 30.0, 60.0, 90.0, 120.0, 150.0],
                                    [0, 1, 3, 0, 0, 0, 4, 0]))
    assert p['dry'] == 25.0 and p['mai'] == 50.0 and p['dev'] == 25.0
    assert round(p['dry'] + p['mai'] + p['dev'], 1) == 100.0

def test_collect_enriched_keys() -> None:
    t = _make_bridge()._collect()
    assert t['n'] == 2
    assert t['events_count'] == 0
    assert t['background_loaded'] is False
    assert set(t['phases']) == {'tp', 'dry', 'mai', 'dev'}


# --- milestone mapping ---------------------------------------------------------------------------

def test_mark_charge() -> None:
    bridge = _make_bridge()
    bridge._mark('charge')
    _aw(bridge).qmc.markChargeSignal.emit.assert_called_once_with(False)

def test_mark_all_milestones_covered() -> None:
    # every advertised milestone must be handled (no silently-ignored verb)
    assert set(_MARK_MILESTONES) == {'charge', 'tp', 'dry', 'fcs', 'fce', 'scs', 'sce', 'drop', 'cool'}

def test_mark_unknown_is_noop() -> None:
    bridge = _make_bridge()
    bridge._mark('bogus')
    _aw(bridge).qmc.markChargeSignal.emit.assert_not_called()


# --- dispatch: control + input validation --------------------------------------------------------

def test_dispatch_monitor_toggles_when_state_differs() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.flagon = False
    bridge._dispatch({'cmd': 'monitor', 'on': True})
    _aw(bridge).qmc.toggleMonitorSignal.emit.assert_called_once()

def test_dispatch_monitor_noop_when_already_in_state() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.flagon = True
    bridge._dispatch({'cmd': 'monitor', 'on': True})
    _aw(bridge).qmc.toggleMonitorSignal.emit.assert_not_called()

def test_dispatch_record_toggles() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.flagstart = False
    bridge._dispatch({'cmd': 'record', 'on': True})
    _aw(bridge).qmc.toggleRecorderSignal.emit.assert_called_once()

def test_dispatch_slider_valid() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'slider', 'n': 2, 'value': 50})
    _aw(bridge).moveslider.assert_called_once_with(2, 50.0)
    _aw(bridge).fireslideraction.assert_called_once_with(2)

def test_dispatch_slider_index_out_of_range() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'slider', 'n': 99, 'value': 50})
    _aw(bridge).moveslider.assert_not_called()

def test_dispatch_slider_nonfinite_value() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'slider', 'n': 0, 'value': float('inf')})
    _aw(bridge).moveslider.assert_not_called()

def test_dispatch_event_valid() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'event', 'type': 0, 'value': 50, 'description': 'gas'})
    _aw(bridge).qmc.EventRecordAction.assert_called_once()

def test_dispatch_event_type_out_of_range() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'event', 'type': 99, 'value': 50})
    _aw(bridge).qmc.EventRecordAction.assert_not_called()

def test_dispatch_event_caps_description_length() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'event', 'type': 0, 'value': 1, 'description': 'x' * 500})
    _args, kwargs = _aw(bridge).qmc.EventRecordAction.call_args
    assert len(kwargs['eventdescription']) == 200

def test_dispatch_pid_on_and_sv() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'pid', 'on': True, 'sv': 180})
    _aw(bridge).pidcontrol.setSV.assert_called_once_with(180.0)
    _aw(bridge).pidcontrol.pidOn.assert_called_once()

def test_dispatch_pid_nonfinite_sv_ignored() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'pid', 'sv': float('nan')})
    _aw(bridge).pidcontrol.setSV.assert_not_called()

def test_dispatch_ping_is_noop() -> None:
    _make_bridge()._dispatch({'cmd': 'ping'})  # must not raise


# --- snapshot ----------------------------------------------------------------------------------

def test_snapshot_shape() -> None:
    s = _make_bridge()._snapshot()
    assert s['type'] == 'snapshot'
    assert s['protocol'] == 1
    assert s['n'] == 2
    assert s['timex'] == [1.0, 2.0]
    assert s['bt'] == [90.0, 91.0] and s['et'] == [180.0, 181.0]
    assert s['ror_bt'] == [2.0, 2.1] and s['ror_et'] == [1.0, 1.1]
    assert s['timeindex'] == [-1, 0, 0, 0, 0, 0, 0, 0]
    assert s['events'] == []
    assert s['background_loaded'] is False
    assert s['bg_timex'] == [1.0, 2.0]
    assert s['bg_bt'] == [88.0, 89.0] and s['bg_et'] == [170.0, 171.0]
    assert s['bg_events'] == []
    assert s['replay_config'] == {'replayType': 0, 'replayDropType': 0, 'lookahead': 0}

def test_snapshot_exposes_bg_events() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.backgroundEvents = [1]          # index into timeB
    _aw(bridge).qmc.backgroundEtypes = [0]
    _aw(bridge).qmc.backgroundEvalues = [5.0]
    _aw(bridge).qmc.backgroundEStrings = ['Air 50']
    snap = bridge._snapshot()
    assert snap['bg_events'] == [
        {'t': 2.0, 'type': 0, 'value': 5.0, 'description': 'Air 50'}
    ]  # t = timeB[backgroundEvents[0]] = timeB[1] = 2.0 (qmc.timeB = [1.0, 2.0] in the fixture)

def test_push_snapshot_noop_when_not_started() -> None:
    _make_bridge()._push_snapshot()  # loop is None -> must not raise

def test_dispatch_snapshot_when_not_started_is_noop() -> None:
    _make_bridge()._dispatch({'cmd': 'snapshot'})  # must not raise


# --- profile -----------------------------------------------------------------------------------

def test_profile_save_with_path() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'save', 'path': 'C:/roasts/r1.alog'})
    _aw(bridge).fileSave.assert_called_once_with('C:/roasts/r1.alog')

def test_profile_save_without_path_or_curfile_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'save'})
    _aw(bridge).fileSave.assert_not_called()

def test_profile_open_sets_flag_and_loads() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'open', 'path': 'C:/roasts/r1.alog'})
    assert _aw(bridge).qmc.safesaveflag is False
    _aw(bridge).loadFile.assert_called_once_with('C:/roasts/r1.alog', quiet=True)

def test_profile_open_without_path_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'open'})
    _aw(bridge).loadFile.assert_not_called()

def test_profile_load_background() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'loadBackground', 'path': 'C:/roasts/bg.alog'})
    _aw(bridge).loadBackgroundSignal.emit.assert_called_once_with('C:/roasts/bg.alog', True)

def test_profile_clear_background_calls_delete() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'clearBackground'})
    _aw(bridge).deleteBackground.assert_called_once_with()

def test_profile_save_falls_back_to_curfile() -> None:
    bridge = _make_bridge()
    _aw(bridge).curFile = 'C:/roasts/last.alog'
    bridge._dispatch({'cmd': 'profile', 'action': 'save'})
    _aw(bridge).fileSave.assert_called_once_with('C:/roasts/last.alog')

def test_profile_unknown_action_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'bogus'})
    _aw(bridge).fileSave.assert_not_called()
    _aw(bridge).loadFile.assert_not_called()

def test_profile_open_null_path_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'open', 'path': None})
    _aw(bridge).loadFile.assert_not_called()


# --- designer -> background (loadBackgroundData) ------------------------------------------------

def _read_serialized(path: str) -> dict:
    import ast
    with open(path, encoding='utf-8') as f:
        return ast.literal_eval(f.read())

def test_load_background_data_writes_file_and_emits() -> None:
    bridge = _make_bridge()
    bridge._dispatch({
        'cmd': 'profile', 'action': 'loadBackgroundData',
        'timex': [0, 1, 2], 'bt': [200, 150, 196], 'et': [210, 165, 205],
        'timeindex': [0, 1, 0, 0, 0, 0, 2, 0], 'title': 'Designed target', 'mode': 'C',
    })
    aw = _aw(bridge)
    assert aw.loadBackgroundSignal.emit.call_count == 1
    (path, redraw) = aw.loadBackgroundSignal.emit.call_args.args
    assert redraw is True
    prof = _read_serialized(path)
    assert prof['temp2'] == [200.0, 150.0, 196.0]   # BT
    assert prof['temp1'] == [210.0, 165.0, 205.0]   # ET
    assert prof['timex'] == [0.0, 1.0, 2.0]
    assert prof['timeindex'] == [0, 1, 0, 0, 0, 0, 2, 0]
    assert prof['title'] == 'Designed target'
    assert prof['mode'] == 'C'
    assert len(prof['flavors']) >= 2                # loadbackground indexes [0] and [-1]

def test_load_background_data_rejects_length_mismatch() -> None:
    bridge = _make_bridge()
    bridge._dispatch({
        'cmd': 'profile', 'action': 'loadBackgroundData',
        'timex': [0, 1, 2], 'bt': [200, 150], 'et': [210, 165, 205],
        'timeindex': [0, 1, 0, 0, 0, 0, 2, 0],
    })
    _aw(bridge).loadBackgroundSignal.emit.assert_not_called()

def test_load_background_data_rejects_non_increasing_timex() -> None:
    bridge = _make_bridge()
    bridge._dispatch({
        'cmd': 'profile', 'action': 'loadBackgroundData',
        'timex': [0, 2, 2], 'bt': [200, 150, 196], 'et': [210, 165, 205],
        'timeindex': [0, 1, 0, 0, 0, 0, 2, 0],
    })
    _aw(bridge).loadBackgroundSignal.emit.assert_not_called()

def test_load_background_data_rejects_non_finite() -> None:
    bridge = _make_bridge()
    bridge._dispatch({
        'cmd': 'profile', 'action': 'loadBackgroundData',
        'timex': [0, 1, 2], 'bt': [200, float('nan'), 196], 'et': [210, 165, 205],
        'timeindex': [0, 1, 0, 0, 0, 0, 2, 0],
    })
    _aw(bridge).loadBackgroundSignal.emit.assert_not_called()

def test_load_background_data_rejects_bad_timeindex_length() -> None:
    bridge = _make_bridge()
    bridge._dispatch({
        'cmd': 'profile', 'action': 'loadBackgroundData',
        'timex': [0, 1, 2], 'bt': [200, 150, 196], 'et': [210, 165, 205],
        'timeindex': [0, 1, 2],
    })
    _aw(bridge).loadBackgroundSignal.emit.assert_not_called()

def test_load_background_data_rejects_out_of_range_timeindex() -> None:
    bridge = _make_bridge()
    bridge._dispatch({
        'cmd': 'profile', 'action': 'loadBackgroundData',
        'timex': [0, 1, 2], 'bt': [200, 150, 196], 'et': [210, 165, 205],
        'timeindex': [0, 1, 0, 0, 0, 0, 9, 0],  # DROP index 9 >= len(timex)=3
    })
    _aw(bridge).loadBackgroundSignal.emit.assert_not_called()


# --- config ------------------------------------------------------------------------------------

def test_default_push_rate_is_4hz() -> None:
    assert _make_bridge()._interval_ms == 250

def test_config_sets_interval() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'config', 'interval_ms': 100})
    assert bridge._interval_ms == 100

def test_config_clamps_interval() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'config', 'interval_ms': 999999})
    assert bridge._interval_ms == 5000
    bridge._dispatch({'cmd': 'config', 'interval_ms': 1})
    assert bridge._interval_ms == 50

def test_config_ignores_non_numeric() -> None:
    bridge = _make_bridge()
    before = bridge._interval_ms
    bridge._dispatch({'cmd': 'config', 'interval_ms': 'fast'})
    assert bridge._interval_ms == before


# --- integration: real server + real client ------------------------------------------------------

async def _client_scenario(port: int) -> None:
    import websockets
    uri = f'ws://127.0.0.1:{port}/ws'
    # a native client (no Origin header) is accepted and receives the hello handshake
    async with websockets.connect(uri) as ws:
        hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert hello['type'] == 'hello'
        assert set(_COMMANDS) <= set(hello['commands'])
        await ws.send(json.dumps({'cmd': 'ping'}))
        ack = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert ack == {'type': 'ack', 'cmd': 'ping'}
        # NOTE: the snapshot/alarms/profileData round-trips are covered by unit tests
        # (test_snapshot_shape, test_push_snapshot_*, test_alarms_*, test_profile_data_*).
        # They cannot be asserted here: those commands are dispatched via a queued Qt
        # signal delivered on the GUI thread, and asyncio.run() blocks that thread
        # in-process. The full cross-thread path is exercised by the Plan 12 E2E "golden roast".
    # a browser-like foreign Origin is rejected (CSWSH mitigation)
    rejected = False
    try:
        async with websockets.connect(
                uri, additional_headers={'Origin': 'http://evil.example'}) as ws:
            await asyncio.wait_for(ws.recv(), 5)
    except Exception:  # pylint: disable=broad-except
        rejected = True
    assert rejected, 'foreign-Origin connection was not rejected'


def test_integration_server_roundtrip() -> None:
    bridge = _make_bridge(port=_free_port())
    assert bridge.start() is True
    try:
        asyncio.run(_client_scenario(bridge._port))
    finally:
        bridge.stop()
    assert bridge._thread is None  # clean shutdown


# --- simulator hook ----------------------------------------------------------------------------

def test_simulator_hook_noop_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('ARTISAN_SIMULATE', raising=False)
    bridge = _make_bridge()
    bridge._maybe_start_simulator()
    _aw(bridge).qmc.toggleMonitorSignal.emit.assert_not_called()

def test_simulator_hook_starts_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('ARTISAN_SIMULATE', 'C:/roasts/golden.alog')
    fake_sim = object()
    monkeypatch.setattr('artisanlib.util.deserialize', lambda _p: {'timex': [], 'temp1': [], 'temp2': []})
    monkeypatch.setattr('artisanlib.simulator.Simulator', lambda _mode, _profile: fake_sim)
    bridge = _make_bridge()
    _aw(bridge).qmc.mode = 'C'
    bridge._maybe_start_simulator()
    assert _aw(bridge).simulator is fake_sim
    assert _aw(bridge).qmc.safesaveflag is False
    _aw(bridge).qmc.toggleMonitorSignal.emit.assert_called_once()
    _aw(bridge).qmc.toggleRecorderSignal.emit.assert_called_once()


def test_simulator_registered_in_commands() -> None:
    assert 'simulator' in _COMMANDS


def test_simulator_cmd_start_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sim = object()
    monkeypatch.setattr('artisanlib.util.deserialize', lambda _p: {'timex': [], 'temp1': [], 'temp2': []})
    monkeypatch.setattr('artisanlib.simulator.Simulator', lambda _mode, _profile: fake_sim)
    bridge = _make_bridge()
    aw = _aw(bridge)
    aw.qmc.mode = 'C'
    bridge._simulator_cmd({'action': 'start', 'path': 'C:/r/golden.alog'})
    assert aw.simulator is fake_sim
    assert aw.simulatorpath == 'C:/r/golden.alog'
    snap = bridge._snapshot()
    assert snap['simulator']['active'] is True
    bridge._simulator_cmd({'action': 'stop'})
    assert aw.simulator is None
    assert bridge._snapshot()['simulator']['active'] is False


# --- device catalog ----------------------------------------------------------------------------

def test_device_catalog_filters_extra_and_hidden() -> None:
    cat = APIBridge._device_catalog(_make_bridge().aw.qmc)
    names = [d['name'] for d in cat]
    assert names == ['Omega HH806AU', 'MODBUS', 'NONE', 'S7', 'WebSocket']  # '+MODBUS 34' and '-Probat…' dropped
    assert [d['id'] for d in cat] == [1, 2, 3, 6, 7]                        # id = index + 1

def test_current_device_shape() -> None:
    cur = APIBridge._current_device(_make_bridge().aw.qmc)
    assert cur == {'id': 3, 'name': 'NONE'}

def test_current_device_fuji_special_id0() -> None:
    q = _make_bridge().aw.qmc
    q.device = 0
    assert APIBridge._current_device(q) == {'id': 0, 'name': 'Fuji PID'}

def test_devices_block() -> None:
    d = _make_bridge()._devices()
    assert set(d) == {'catalog', 'current', 'sampling_ms'}
    assert d['sampling_ms'] == 2000
    assert d['current'] == {'id': 3, 'name': 'NONE'}

def test_hello_advertises_devices_and_new_commands() -> None:
    hello = _make_bridge()._hello()
    assert set(hello['commands']) >= {'device', 'sampling'}
    assert 'devices' in hello
    assert hello['devices']['current']['name'] == 'NONE'
    assert isinstance(hello['devices']['catalog'], list)


# --- device set --------------------------------------------------------------------------------

def test_device_set_changes_device_and_reinits() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'device', 'action': 'set', 'id': 2})  # 'MODBUS'
    qmc = _aw(bridge).qmc
    assert qmc.device == 2
    qmc.intChannel.cache_clear.assert_called_once()
    qmc.clearLCDs.assert_called_once()
    qmc.redraw.assert_called_once_with(recomputeAllDeltas=False)

def test_device_set_rejects_extra_channel_entry() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'device', 'action': 'set', 'id': 4})  # '+MODBUS 34'
    assert _aw(bridge).qmc.device == 3  # unchanged
    _aw(bridge).qmc.redraw.assert_not_called()

def test_device_set_rejects_out_of_range() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'device', 'action': 'set', 'id': 999})
    assert _aw(bridge).qmc.device == 3
    _aw(bridge).qmc.redraw.assert_not_called()

def test_device_set_refused_while_sampling() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.flagon = True
    bridge._dispatch({'cmd': 'device', 'action': 'set', 'id': 2})
    assert _aw(bridge).qmc.device == 3  # unchanged: no swap mid-roast
    _aw(bridge).qmc.redraw.assert_not_called()

def test_device_set_ignores_non_numeric_id() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'device', 'action': 'set', 'id': 'MODBUS'})
    assert _aw(bridge).qmc.device == 3


# --- sampling ----------------------------------------------------------------------------------

def test_sampling_sets_delay() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'sampling', 'interval_ms': 1000})
    assert _aw(bridge).qmc.delay == 1000

def test_sampling_clamps_to_min_delay() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'sampling', 'interval_ms': 10})
    assert _aw(bridge).qmc.delay == 100  # qmc.min_delay floor

def test_sampling_clamps_to_max() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'sampling', 'interval_ms': 999999})
    assert _aw(bridge).qmc.delay == 30000

def test_sampling_ignores_non_numeric() -> None:
    bridge = _make_bridge()
    before = _aw(bridge).qmc.delay
    bridge._dispatch({'cmd': 'sampling', 'interval_ms': 'slow'})
    assert _aw(bridge).qmc.delay == before


# --- roast properties --------------------------------------------------------------------------

def test_energy_summary_shape() -> None:
    e = APIBridge._energy_summary(_make_bridge().aw.qmc)
    assert e == {'btu_batch': 1234.5, 'co2_batch': 678.9,
                 'co2_per_green_kg': 0.68, 'energy_unit': 'BTU'}

def test_energy_summary_is_none_when_calc_raises() -> None:
    q = _make_bridge().aw.qmc
    q.calcEnergyuse = MagicMock(side_effect=RuntimeError('no data'))
    e = APIBridge._energy_summary(q)
    assert e == {'btu_batch': None, 'co2_batch': None,
                 'co2_per_green_kg': None, 'energy_unit': 'BTU'}

def test_properties_block_shape() -> None:
    p = APIBridge._properties_block(_make_bridge().aw.qmc)
    assert p['title'] == 'Roaster Scope'
    assert p['beans'] == 'Ethiopia Guji'
    assert p['weight_in'] == 1000.0 and p['weight_out'] == 850.0 and p['weight_unit'] == 'g'
    assert p['density'] == 700.0 and p['density_roasted'] == 560.0
    assert p['moisture_greens'] == 11.5 and p['moisture_roasted'] == 2.0
    assert p['whole_color'] == 55.0 and p['ground_color'] == 62.0
    assert p['color_system_idx'] == 1
    assert p['beansize_min'] == 14 and p['beansize_max'] == 18
    assert p['batch_prefix'] == '#' and p['batch_nr'] == 42 and p['batch_pos'] == 1
    assert p['batch_active'] is False and p['batch_counter'] == -1
    assert p['roast_epoch'] == 1700000000
    assert p['roastertype'] == 'Test Roaster' and p['roastersize'] == 5.0
    assert p['ambient_temp'] == 20.0 and p['ambient_humidity'] == 50.0 and p['ambient_pressure'] == 1013.0
    assert p['roasting_notes'] == 'notes' and p['cupping_notes'] == 'cupping'
    assert p['energy']['btu_batch'] == 1234.5

def test_properties_block_is_json_serializable() -> None:
    json.dumps(APIBridge._properties_block(_make_bridge().aw.qmc))  # must not raise

def test_snapshot_carries_properties() -> None:
    s = _make_bridge()._snapshot()
    assert 'properties' in s
    assert s['properties']['beans'] == 'Ethiopia Guji'

def test_properties_get_pushes_snapshot_noop_when_not_started() -> None:
    _make_bridge()._dispatch({'cmd': 'properties', 'action': 'get'})  # loop None -> must not raise

def test_properties_set_scalar_fields() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'properties', 'action': 'set', 'props': {
        'title': 'Kenya AA', 'beans': 'Nyeri', 'moisture_greens': 10.2,
        'whole_color': 48.0, 'batch_nr': 7, 'ambient_temp': 21.5,
        'roasting_notes': 'city+', 'beansize_max': 20}})
    q = _aw(bridge).qmc
    assert q.title == 'Kenya AA' and q.beans == 'Nyeri'
    assert q.moisture_greens == 10.2 and q.whole_color == 48.0
    assert q.roastbatchnr == 7 and q.ambientTemp == 21.5
    assert q.roastingnotes == 'city+' and q.beansize_max == 20

def test_properties_set_weight_preserves_unmentioned_tuple_slots() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'properties', 'action': 'set', 'props': {'weight_in': 1200.0}})
    q = _aw(bridge).qmc
    assert q.weight == (1200.0, 850.0, 'g')  # out + unit preserved from the fixture tuple

def test_properties_set_weight_all_slots() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'properties', 'action': 'set',
                      'props': {'weight_in': 1000.0, 'weight_out': 800.0, 'weight_unit': 'Kg'}})
    assert _aw(bridge).qmc.weight == (1000.0, 800.0, 'Kg')

def test_properties_set_density_keeps_tuple_shape() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'properties', 'action': 'set', 'props': {'density': 720.0}})
    assert _aw(bridge).qmc.density == (720.0, 'g', 1.0, 'l')

def test_properties_set_rejects_non_finite_float() -> None:
    bridge = _make_bridge()
    before = _aw(bridge).qmc.moisture_greens
    bridge._dispatch({'cmd': 'properties', 'action': 'set', 'props': {'moisture_greens': float('inf')}})
    assert _aw(bridge).qmc.moisture_greens == before  # unchanged

def test_properties_set_ignores_unknown_keys() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'properties', 'action': 'set', 'props': {'bogus': 1}})  # must not raise

def test_properties_set_without_props_is_noop() -> None:
    bridge = _make_bridge()
    before = _aw(bridge).qmc.title
    bridge._dispatch({'cmd': 'properties', 'action': 'set'})
    assert _aw(bridge).qmc.title == before


# --- profile read / comparator ------------------------------------------------------------------

_FAKE_PROFILE = {
    'title': 'Ethiopia Guji',
    'mode': 'C',
    'timex': [0.0, 30.0, 60.0, 90.0, 120.0],
    'temp1': [200.0, 150.0, 170.0, 200.0, 210.0],   # ET
    'temp2': [200.0, 90.0, 150.0, 196.0, 205.0],    # BT
    'timeindex': [0, 2, 3, 0, 0, 0, 4, 0],          # CHARGE@0 DRYend@2 FCs@3 DROP@4
    'specialevents': [1],
    'specialeventstype': [0],
    'specialeventsvalue': [3.0],
    'specialeventsStrings': ['gas 50'],
    'beans': 'Ethiopia Guji',
    'weight': [1000.0, 850.0, 'g'],
    'roastbatchprefix': '#',
    'roastbatchnr': 12,
    'roastepoch': 1700000000,
    'whole_color': 55.0,
    'ground_color': 62.0,
    'roastingnotes': 'clean cup',
}

def test_profile_data_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('artisanlib.util.deserialize', lambda _p: dict(_FAKE_PROFILE))
    d = APIBridge._profile_data('C:/roasts/guji.alog')
    assert d['type'] == 'profileData'
    assert d['protocol'] == 1
    assert d['path'] == 'C:/roasts/guji.alog'
    assert d['title'] == 'Ethiopia Guji'
    assert d['mode'] == 'C'
    assert d['n'] == 5
    assert d['bt'] == [200.0, 90.0, 150.0, 196.0, 205.0]
    assert d['et'] == [200.0, 150.0, 170.0, 200.0, 210.0]
    assert d['timeindex'] == [0, 2, 3, 0, 0, 0, 4, 0]
    assert d['events'] == [{'t': 30.0, 'type': 0, 'value': 3.0, 'description': 'gas 50'}]
    # roast-metadata subset (read-only, additive; mirrors _properties_block's source keys)
    assert d['beans'] == 'Ethiopia Guji'
    assert d['weight_in'] == 1000.0 and d['weight_out'] == 850.0 and d['weight_unit'] == 'g'
    assert d['batch_prefix'] == '#' and d['batch_nr'] == 12
    assert d['roast_epoch'] == 1700000000
    assert d['whole_color'] == 55.0 and d['ground_color'] == 62.0
    assert d['roasting_notes'] == 'clean cup'

def test_profile_data_missing_file_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('artisanlib.util.deserialize', lambda _p: {})
    d = APIBridge._profile_data('C:/roasts/nope.alog')
    assert d['type'] == 'profileData' and d['n'] == 0 and d['timex'] == []
    assert d['timeindex'] == [-1, 0, 0, 0, 0, 0, 0, 0]
    # roast-metadata subset: safe defaults when the fields are absent from the .alog
    assert d['beans'] == '' and d['weight_in'] is None and d['weight_out'] is None and d['weight_unit'] == ''
    assert d['batch_prefix'] == '' and d['batch_nr'] == 0
    assert d['roast_epoch'] is None
    assert d['whole_color'] is None and d['ground_color'] is None
    assert d['roasting_notes'] == ''

def test_profile_read_dispatch_noop_when_not_started() -> None:
    _make_bridge()._dispatch({'cmd': 'profile', 'action': 'read', 'path': 'C:/roasts/guji.alog'})  # loop None -> no raise

def test_profile_read_without_path_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'profile', 'action': 'read'})  # must not raise


# --- PID tuning --------------------------------------------------------------------------------

def test_pid_tuning_applies_all_three_gains() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'pid', 'kp': 12.5, 'ki': 0.02, 'kd': 30.0})
    _aw(bridge).pidcontrol.setPID.assert_called_once_with(12.5, 0.02, 30.0)

def test_pid_partial_gains_are_ignored() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'pid', 'kp': 12.5})  # ki/kd missing
    _aw(bridge).pidcontrol.setPID.assert_not_called()

def test_pid_nonfinite_gain_is_ignored() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'pid', 'kp': float('inf'), 'ki': 0.02, 'kd': 30.0})
    _aw(bridge).pidcontrol.setPID.assert_not_called()

def test_pid_rampsoak_pads_to_eight_slots() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'pid', 'rampsoak': {'values': [200, 210], 'ramps': [60, 0], 'soaks': [0, 120]}})
    pc = _aw(bridge).pidcontrol
    assert pc.svValues == [200.0, 210.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    assert pc.svRamps == [60, 0, 0, 0, 0, 0, 0, 0]
    assert pc.svSoaks == [0, 120, 0, 0, 0, 0, 0, 0]

def test_pid_rampsoak_mismatched_lengths_ignored() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'pid', 'rampsoak': {'values': [200], 'ramps': [60, 0], 'soaks': [0]}})
    assert not isinstance(_aw(bridge).pidcontrol.svValues, list)  # untouched MagicMock default

def test_pid_rampsoak_over_eight_segments_ignored() -> None:
    bridge = _make_bridge()
    nine = list(range(9))
    bridge._dispatch({'cmd': 'pid', 'rampsoak': {'values': nine, 'ramps': nine, 'soaks': nine}})
    assert not isinstance(_aw(bridge).pidcontrol.svValues, list)


# --- PID state telemetry -----------------------------------------------------------------------

def test_pid_state_default_shape() -> None:
    t = _make_bridge()._collect()
    assert set(t['pid']) == {'active', 'sv', 'output', 'kp', 'ki', 'kd', 'rampsoak'}
    assert t['pid']['active'] is False
    assert t['pid']['sv'] is None
    assert t['pid']['output'] is None
    assert t['pid']['kp'] == 15.0 and t['pid']['ki'] == 0.01 and t['pid']['kd'] == 20.0
    assert t['pid']['rampsoak'] is False

def test_pid_state_reflects_active_and_duty() -> None:
    bridge = _make_bridge()
    _aw(bridge).pidcontrol.pidActive = True
    _aw(bridge).pidcontrol.sv = 205.0
    _aw(bridge).pidcontrol.ramp_soak_engaged = 1
    _aw(bridge).qmc.pid.getDuty.return_value = 42.0
    t = bridge._collect()
    assert t['pid']['active'] is True
    assert t['pid']['sv'] == 205.0
    assert t['pid']['output'] == 42.0
    assert t['pid']['rampsoak'] is True

def test_pid_state_in_snapshot() -> None:
    s = _make_bridge()._snapshot()
    assert 'pid' in s and set(s['pid']) == {'active', 'sv', 'output', 'kp', 'ki', 'kd', 'rampsoak'}

def test_pid_state_survives_missing_pidcontrol() -> None:
    bridge = _make_bridge()
    del bridge.aw.pidcontrol  # None path
    p = APIBridge._pid_state(bridge.aw)
    assert p['active'] is False and p['sv'] is None and p['kp'] is None


# --- alarms ------------------------------------------------------------------------------------

def _alarm_row() -> dict[str, Any]:
    return {'enabled': True, 'guard': -1, 'negguard': -1, 'time': 0, 'offset': 30,
            'source': 1, 'cond': 1, 'temperature': 200.0, 'action': 19, 'beep': False,
            'description': 'BT>200 -> PID ON'}

def test_alarms_serialize_shape() -> None:
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    qmc.alarmflag = [1]; qmc.alarmguard = [-1]; qmc.alarmnegguard = [-1]
    qmc.alarmtime = [0]; qmc.alarmoffset = [30]; qmc.alarmsource = [1]
    qmc.alarmcond = [1]; qmc.alarmtemperature = [160.0]; qmc.alarmaction = [19]
    qmc.alarmbeep = [1]; qmc.alarmstrings = ['x']
    rows = APIBridge._alarms(qmc)
    assert rows == [{'enabled': True, 'guard': -1, 'negguard': -1, 'time': 0, 'offset': 30,
                     'source': 1, 'cond': 1, 'temperature': 160.0, 'action': 19,
                     'beep': True, 'description': 'x'}]

def test_alarms_serialize_pads_ragged_arrays() -> None:
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    qmc.alarmflag = [1, 0]  # length 2, but the others stay empty
    rows = APIBridge._alarms(qmc)
    assert len(rows) == 2
    assert rows[1]['guard'] == -1 and rows[1]['action'] == -1 and rows[1]['description'] == ''

def test_apply_alarms_replaces_arrays_and_resets_state() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'alarms', 'action': 'set', 'alarms': [_alarm_row()]})
    qmc = _aw(bridge).qmc
    assert qmc.alarmflag == [1]
    assert qmc.alarmguard == [-1] and qmc.alarmnegguard == [-1]
    assert qmc.alarmtime == [0] and qmc.alarmoffset == [30]
    assert qmc.alarmsource == [1] and qmc.alarmcond == [1]
    assert qmc.alarmtemperature == [200.0] and qmc.alarmaction == [19]
    assert qmc.alarmbeep == [0] and qmc.alarmstrings == ['BT>200 -> PID ON']
    assert qmc.alarmstate == [-1]

def test_apply_alarms_caps_description_and_clamps_offset() -> None:
    bridge = _make_bridge()
    row = _alarm_row(); row['description'] = 'y' * 500; row['offset'] = -10
    bridge._dispatch({'cmd': 'alarms', 'action': 'set', 'alarms': [row]})
    qmc = _aw(bridge).qmc
    assert len(qmc.alarmstrings[0]) == 200
    assert qmc.alarmoffset == [0]

def test_apply_alarms_rejects_non_list() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'alarms', 'action': 'set', 'alarms': 'nope'})
    assert _aw(bridge).qmc.alarmflag == []  # unchanged (still the empty fixture default)

def test_apply_alarms_rejects_bad_record() -> None:
    bridge = _make_bridge()
    row = _alarm_row(); row['temperature'] = 'hot'
    bridge._dispatch({'cmd': 'alarms', 'action': 'set', 'alarms': [row]})
    assert _aw(bridge).qmc.alarmflag == []  # atomic: nothing applied on a bad record

def test_dispatch_alarms_get_noop_when_not_started() -> None:
    _make_bridge()._dispatch({'cmd': 'alarms', 'action': 'get'})  # loop is None -> must not raise

def test_alarms_unknown_action_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'alarms', 'action': 'bogus'})
    assert _aw(bridge).qmc.alarmflag == []


# --- io: recents -------------------------------------------------------------------------------

def test_io_registered_in_commands() -> None:
    assert 'io' in _make_bridge()._hello()['commands']
    assert 'io' in _COMMANDS

def test_recent_profiles_maps_paths() -> None:
    out = APIBridge._recent_profiles(['C:/roasts/a.alog', 'C:/roasts/b.alog'])
    assert out == [{'path': 'C:/roasts/a.alog', 'name': 'a.alog'},
                   {'path': 'C:/roasts/b.alog', 'name': 'b.alog'}]

def test_recent_profiles_none_is_empty() -> None:
    assert APIBridge._recent_profiles(None) == []

def test_recent_profiles_single_string() -> None:
    assert APIBridge._recent_profiles('C:/roasts/only.alog') == \
        [{'path': 'C:/roasts/only.alog', 'name': 'only.alog'}]

def test_recent_profiles_handles_backslashes_and_caps_at_20() -> None:
    assert APIBridge._recent_profiles([r'C:\roasts\win.alog'])[0]['name'] == 'win.alog'
    many = [f'C:/r/{i}.alog' for i in range(30)]
    assert len(APIBridge._recent_profiles(many)) == 20

def test_push_recents_noop_when_not_started() -> None:
    _make_bridge()._push_recents()  # loop is None -> must not raise

def test_dispatch_io_recents_when_not_started_is_noop() -> None:
    _make_bridge()._dispatch({'cmd': 'io', 'action': 'recents'})  # must not raise


# --- io: import/export -------------------------------------------------------------------------

def test_io_export_csv() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'export', 'format': 'csv', 'path': 'C:/r/a.csv'})
    _aw(b).exportCSV.assert_called_once_with('C:/r/a.csv')

def test_io_export_json() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'export', 'format': 'json', 'path': 'C:/r/a.json'})
    _aw(b).exportJSON.assert_called_once_with('C:/r/a.json')

def test_io_export_excel() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'export', 'format': 'excel', 'path': 'C:/r/a.xlsx'})
    _aw(b).exportExcel.assert_called_once_with('C:/r/a.xlsx')

def test_io_export_unknown_format_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'export', 'format': 'xlsx', 'path': 'C:/r/a.xlsx'})
    _aw(b).exportCSV.assert_not_called()
    _aw(b).exportJSON.assert_not_called()

def test_io_export_without_path_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'export', 'format': 'csv'})
    _aw(b).exportCSV.assert_not_called()

def test_io_import_csv_resets_then_loads() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'import', 'format': 'csv', 'path': 'C:/r/a.csv'})
    _aw(b).qmc.reset.assert_called_once_with(True, False)
    _aw(b).importCSV.assert_called_once_with('C:/r/a.csv')

def test_io_import_json_resets_then_loads() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'import', 'format': 'json', 'path': 'C:/r/a.json'})
    _aw(b).qmc.reset.assert_called_once_with(True, False)
    _aw(b).importJSON.assert_called_once_with('C:/r/a.json')

def test_io_import_external_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    b = _make_bridge()
    sentinel = object()
    fake_mod = MagicMock()
    fake_mod.extractProfileGiesenCSV = sentinel
    monkeypatch.setattr('importlib.import_module', lambda _name: fake_mod)
    b._dispatch({'cmd': 'io', 'action': 'import', 'format': 'giesen', 'path': 'C:/r/g.csv'})
    _aw(b).importExternal.assert_called_once()
    args, kwargs = _aw(b).importExternal.call_args
    assert args[0] is sentinel                       # the real Giesen extractor
    assert kwargs.get('filename') == 'C:/r/g.csv'    # filename bypasses the Qt dialog
    _aw(b).qmc.reset.assert_not_called()             # importExternal resets itself; bridge must not

def test_import_readers_has_new_formats() -> None:
    for fmt in ('ikawa', 'kaleido', 'loring', 'roest', 'stronghold'):
        assert fmt in _IMPORT_READERS

def test_io_import_ikawa_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    b = _make_bridge()
    sentinel = object()
    fake_mod = MagicMock()
    fake_mod.extractProfileIkawaCSV = sentinel
    monkeypatch.setattr('importlib.import_module', lambda _name: fake_mod)
    b._dispatch({'cmd': 'io', 'action': 'import', 'format': 'ikawa', 'path': 'C:/r/i.csv'})
    _aw(b).importExternal.assert_called_once()
    args, kwargs = _aw(b).importExternal.call_args
    assert args[0] is sentinel
    assert kwargs.get('filename') == 'C:/r/i.csv'

def test_io_import_unknown_format_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'import', 'format': 'bogus', 'path': 'C:/r/x'})
    _aw(b).importCSV.assert_not_called()
    _aw(b).importExternal.assert_not_called()

def test_io_import_without_path_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'import', 'format': 'csv'})
    _aw(b).importCSV.assert_not_called()


# --- URL imports (IKAWA URL, allowlisted RoastLog) -----------------------------------------------

def test_import_url_ikawa(monkeypatch: pytest.MonkeyPatch) -> None:
    b = _make_bridge()
    sentinel = object()
    fake_mod = MagicMock()
    fake_mod.extractProfileIkawaURL = sentinel
    monkeypatch.setattr('importlib.import_module', lambda _name: fake_mod)
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'ikawa',
                 'url': 'https://link.ikawacoffee.com/roast/abc123'})
    _aw(b).importExternalURL.assert_called_once()
    args, _kwargs = _aw(b).importExternalURL.call_args
    assert args[0] is sentinel

def test_import_url_roastlog_allowed_host(monkeypatch: pytest.MonkeyPatch) -> None:
    b = _make_bridge()
    sentinel = object()
    fake_mod = MagicMock()
    fake_mod.extractProfileRoastLog = sentinel
    monkeypatch.setattr('importlib.import_module', lambda _name: fake_mod)
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'roastlog',
                 'url': 'https://roastlog.com/roasts/profiles/?rid=42'})
    _aw(b).importExternalURL.assert_called_once()

def test_import_url_roastlog_rejects_wrong_host() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'roastlog',
                 'url': 'https://evil.example.com/roasts/profiles/?rid=42'})
    _aw(b).importExternalURL.assert_not_called()

def test_import_url_roastlog_rejects_file_scheme() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'roastlog',
                 'url': 'file:///etc/passwd'})
    _aw(b).importExternalURL.assert_not_called()

def test_import_url_ikawa_rejects_file_scheme() -> None:
    # defense in depth: every URL-import format is scheme-restricted, not just roastlog
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'ikawa', 'url': 'file:///etc/passwd'})
    _aw(b).importExternalURL.assert_not_called()

def test_import_url_unknown_format_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'bogus', 'url': 'https://x.example/1'})
    _aw(b).importExternalURL.assert_not_called()

def test_import_url_without_url_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'ikawa'})
    _aw(b).importExternalURL.assert_not_called()

def test_import_url_roastlog_rejects_http_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    # Security fix: RoastLog must use https only (prevents MITM redirect-to-file:// attacks).
    # Even with the correct host, plain http:// is rejected.
    b = _make_bridge()
    sentinel = object()
    fake_mod = MagicMock()
    fake_mod.extractProfileRoastLog = sentinel
    monkeypatch.setattr('importlib.import_module', lambda _name: fake_mod)
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'roastlog',
                 'url': 'http://roastlog.com/roasts/profiles/?rid=42'})
    # importExternalURL should NOT be called because http:// is rejected for roastlog
    _aw(b).importExternalURL.assert_not_called()

def test_import_url_ikawa_accepts_http_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    # Confirm that http:// URLs still work for ikawa (the fix is roastlog-specific).
    # IKAWA doesn't fetch from the network (decodes base64 from the URL query string),
    # so both http and https are acceptable for this format.
    b = _make_bridge()
    sentinel = object()
    fake_mod = MagicMock()
    fake_mod.extractProfileIkawaURL = sentinel
    monkeypatch.setattr('importlib.import_module', lambda _name: fake_mod)
    b._dispatch({'cmd': 'io', 'action': 'importURL', 'format': 'ikawa',
                 'url': 'http://link.ikawacoffee.com/roast/abc123'})
    _aw(b).importExternalURL.assert_called_once()


# --- native temperature unit (Plan 11) ---------------------------------------------------------

def test_hello_advertises_unit() -> None:
    hello = _make_bridge()._hello()
    assert hello['unit'] == 'C'  # from qmc.mode

def test_snapshot_advertises_unit() -> None:
    s = _make_bridge()._snapshot()
    assert s['unit'] == 'C'  # from qmc.mode

def test_hello_unit_follows_mode() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.mode = 'F'
    assert bridge._hello()['unit'] == 'F'
    assert bridge._snapshot()['unit'] == 'F'


# --- events (custom-button) config (Plan 13) ---------------------------------------------------

def test_hello_advertises_event_types() -> None:
    assert _make_bridge()._hello()['event_config']['types'] == ['Air', 'Drum', 'Damper', 'Burner']

def test_snapshot_advertises_event_types() -> None:
    assert _make_bridge()._snapshot()['event_config']['types'] == ['Air', 'Drum', 'Damper', 'Burner']

def test_events_set_reflects_in_snapshot() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'events', 'action': 'set', 'labels': ['Gas', 'Fan', 'Drum', 'Cool']})
    assert b._snapshot()['event_config']['types'] == ['Gas', 'Fan', 'Drum', 'Cool']

def test_events_set_writes_first_four_etypes() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'events', 'action': 'set', 'labels': ['Gas', 'Fan', 'Drum', 'Cool']})
    assert list(_aw(b).qmc.etypes[:4]) == ['Gas', 'Fan', 'Drum', 'Cool']
    assert _aw(b).qmc.etypes[4] == '--'  # sentinel untouched

def test_events_set_wrong_length_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'events', 'action': 'set', 'labels': ['Gas', 'Fan']})
    assert list(_aw(b).qmc.etypes[:4]) == ['Air', 'Drum', 'Damper', 'Burner']

def test_events_set_empty_label_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'events', 'action': 'set', 'labels': ['Gas', '', 'Drum', 'Cool']})
    assert list(_aw(b).qmc.etypes[:4]) == ['Air', 'Drum', 'Damper', 'Burner']


def test_hello_advertises_events_layout_schema() -> None:
    h = _make_bridge()._hello()
    assert h['events_layout']['schema'] == 2
    assert len(h['events_layout']['channels']) == 4
    assert len(h['events_layout']['sliders']) == 4
    assert h['slider_state']['values'] == [0, 0, 0, 0]
    assert 'automation' in h['commands']
    assert h['capabilities']['config_schemas']['events_layout'] == 2


def test_automation_extra_event_press() -> None:
    b = _make_bridge()
    aw = _aw(b)
    aw.extraeventstypes = [4]
    aw.extraeventslabels = ['Start']
    aw.extraeventsdescriptions = ['']
    aw.extraeventsvalues = [0.0]
    aw.extraeventsactions = [0]
    aw.extraeventsactionstrings = ['']
    aw.extraeventsvisibility = [1]
    aw.extraeventbuttoncolor = ['#808080']
    aw.extraeventbuttontextcolor = ['white']
    b._dispatch({'cmd': 'extra_event', 'action': 'press', 'index': 0})
    aw.recordextraevent.assert_called_once_with(0, value=None)


def test_automation_slider_move() -> None:
    b = _make_bridge()
    aw = _aw(b)
    b._dispatch({
        'cmd': 'automation',
        'op': 'invoke',
        'target': {'kind': 'slider', 'channel': 1},
        'value': 42,
    })
    aw.moveslider.assert_called_once_with(1, 42)
    aw.fireslideraction.assert_called_once_with(1)


def test_events_set_buttons_reflected_in_layout() -> None:
    b = _make_bridge()
    btn = {
        'id': 'btn-0',
        'label': 'Gas On',
        'description': '',
        'semantics': {'mode': 'none'},
        'value': 0,
        'binding': {'action': 'serial', 'command': 'ON'},
        'presentation': {'visible': True, 'bg_color': '#808080', 'text_color': 'white'},
    }
    b._dispatch({'cmd': 'events', 'action': 'set', 'schema': 2, 'buttons': [btn]})
    layout = b._snapshot()['events_layout']
    assert len(layout['buttons']) == 1
    assert layout['buttons'][0]['label'] == 'Gas On'
    assert _aw(b).extraeventslabels == ['Gas On']


# --- auto-batch (Plan 13) -----------------------------------------------------------------------

def test_batch_activate_starts_counter_at_zero() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'batch', 'action': 'set', 'active': True})
    assert _aw(b).qmc.batchcounter == 0

def test_batch_deactivate_sets_counter_to_minus_one() -> None:
    b = _make_bridge()
    _aw(b).qmc.batchcounter = 5
    b._dispatch({'cmd': 'batch', 'action': 'set', 'active': False})
    assert _aw(b).qmc.batchcounter == -1

def test_batch_activate_when_already_active_keeps_counter() -> None:
    b = _make_bridge()
    _aw(b).qmc.batchcounter = 7
    b._dispatch({'cmd': 'batch', 'action': 'set', 'active': True})
    assert _aw(b).qmc.batchcounter == 7  # already running; do not reset an in-progress count

def test_batch_set_reflects_in_snapshot_properties() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'batch', 'action': 'set', 'active': True})
    p = b._snapshot()['properties']
    assert p['batch_active'] is True and p['batch_counter'] == 0

def test_batch_set_non_bool_active_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'batch', 'action': 'set', 'active': 'yes'})
    assert _aw(b).qmc.batchcounter == -1  # fixture default unchanged


# --- flavor / cupping chart (Plan 13) -----------------------------------------------------------

def test_snapshot_advertises_flavors() -> None:
    s = _make_bridge()._snapshot()
    assert s['flavors']['labels'] == ['Acidity', 'Sweetness', 'Body', 'Aroma']
    assert s['flavors']['scores'] == [5.0, 5.0, 5.0, 5.0]

def test_flavors_set_writes_scores() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'flavors', 'action': 'set', 'scores': [8.0, 6.5, 3.0, 9.5]})
    assert list(_aw(b).qmc.flavors) == [8.0, 6.5, 3.0, 9.5]

def test_flavors_set_reflects_in_snapshot() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'flavors', 'action': 'set', 'scores': [1.0, 2.0, 3.0, 4.0]})
    assert b._snapshot()['flavors']['scores'] == [1.0, 2.0, 3.0, 4.0]

def test_flavors_set_wrong_length_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'flavors', 'action': 'set', 'scores': [1.0, 2.0]})
    assert list(_aw(b).qmc.flavors) == [5.0, 5.0, 5.0, 5.0]

def test_flavors_set_out_of_range_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'flavors', 'action': 'set', 'scores': [11.0, 2.0, 3.0, 4.0]})
    assert list(_aw(b).qmc.flavors) == [5.0, 5.0, 5.0, 5.0]

def test_flavors_set_negative_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'flavors', 'action': 'set', 'scores': [-1.0, 2.0, 3.0, 4.0]})
    assert list(_aw(b).qmc.flavors) == [5.0, 5.0, 5.0, 5.0]

def test_flavors_set_non_numeric_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'flavors', 'action': 'set', 'scores': ['x', 2.0, 3.0, 4.0]})
    assert list(_aw(b).qmc.flavors) == [5.0, 5.0, 5.0, 5.0]


# --- phases config -------------------------------------------------------------------------------

def test_phases_config_shape() -> None:
    cfg = APIBridge._phases_config(_make_bridge().aw.qmc)
    assert cfg == {'values': [300, 300, 390, 450], 'auto': False}

def test_phases_set_updates_values_and_auto() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'phases', 'action': 'set', 'values': [140, 160, 195, 225], 'auto': True})
    qmc = _aw(bridge).qmc
    assert qmc.phases == [140, 160, 195, 225]
    assert qmc.phasesbuttonflag is True
    qmc.redraw.assert_called_once_with(recomputeAllDeltas=False)

def test_phases_set_rejects_non_monotonic() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'phases', 'action': 'set', 'values': [200, 150, 390, 450]})
    assert _aw(bridge).qmc.phases == [300, 300, 390, 450]  # unchanged
    _aw(bridge).qmc.redraw.assert_not_called()

def test_phases_set_partial_auto_only() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'phases', 'action': 'set', 'auto': True})
    qmc = _aw(bridge).qmc
    assert qmc.phases == [300, 300, 390, 450]  # values untouched
    assert qmc.phasesbuttonflag is True
    qmc.redraw.assert_called_once_with(recomputeAllDeltas=False)

def test_phases_set_ignores_wrong_length() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'phases', 'action': 'set', 'values': [1, 2, 3]})
    assert _aw(bridge).qmc.phases == [300, 300, 390, 450]
    _aw(bridge).qmc.redraw.assert_not_called()

def test_hello_and_snapshot_advertise_phases_config() -> None:
    bridge = _make_bridge()
    hello = bridge._hello()
    assert set(hello['commands']) >= {'phases'}
    assert hello['phases_config'] == {'values': [300, 300, 390, 450], 'auto': False}
    s = bridge._snapshot()
    assert s['phases_config'] == {'values': [300, 300, 390, 450], 'auto': False}

def test_phases_set_rejects_infinity() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'phases', 'action': 'set', 'values': [float('inf'), 2, 3, 4]})
    assert _aw(bridge).qmc.phases == [300, 300, 390, 450]  # unchanged from fixture default
    _aw(bridge).qmc.redraw.assert_not_called()


# --- curves config -------------------------------------------------------------------------------

def test_curves_config_shape() -> None:
    cfg = APIBridge._curves_config(_make_bridge().aw.qmc)
    assert cfg == {
        'et_filter': 7, 'bt_filter': 7, 'et_span': 20, 'bt_span': 20,
        'optimal_smoothing': False, 'show_et': True, 'show_bt': True, 'swap_et_bt': False,
    }

def test_curves_set_updates_filters_and_spans() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'et_filter': 11, 'bt_span': 15})
    qmc = _aw(bridge).qmc
    assert qmc.deltaETfilter == 11
    assert qmc.deltaBTspan == 15
    qmc.updateDeltaSamples.assert_called_once()
    qmc.redraw_keep_view.assert_called_once_with(
        recomputeAllDeltas=True, re_smooth_foreground=False, re_smooth_background=False,
        forceRenewAxis=False)

def test_curves_set_clamps_filter_and_span() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'et_filter': 999, 'et_span': -5})
    qmc = _aw(bridge).qmc
    assert qmc.deltaETfilter == 81
    assert qmc.deltaETspan == 0

def test_curves_set_optimal_smoothing_resmooths() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'optimal_smoothing': True})
    qmc = _aw(bridge).qmc
    assert qmc.optimalSmoothing is True
    qmc.redraw_keep_view.assert_called_once_with(
        recomputeAllDeltas=True, re_smooth_foreground=True, re_smooth_background=True,
        forceRenewAxis=False)

def test_curves_set_show_flags_force_axis_renew() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'show_bt': False})
    qmc = _aw(bridge).qmc
    assert qmc.DeltaBTflag is False
    qmc.redraw_keep_view.assert_called_once_with(
        recomputeAllDeltas=True, re_smooth_foreground=False, re_smooth_background=False,
        forceRenewAxis=True)

def test_curves_set_swap_et_bt_no_redraw() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'swap_et_bt': True})
    qmc = _aw(bridge).qmc
    assert qmc.swapETBT is True
    qmc.redraw_keep_view.assert_not_called()  # matches curves.py changeSwapETBT: no redraw

def test_curves_set_ignores_non_numeric_filter() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'et_filter': 'fast'})
    assert _aw(bridge).qmc.deltaETfilter == 7  # unchanged

def test_hello_and_snapshot_advertise_curves_config() -> None:
    bridge = _make_bridge()
    hello = bridge._hello()
    assert set(hello['commands']) >= {'curves'}
    assert hello['curves_config']['swap_et_bt'] is False
    s = bridge._snapshot()
    assert s['curves_config']['et_filter'] == 7

def test_curves_set_rejects_infinity_et_filter() -> None:
    """Infinity in et_filter should be rejected; qmc value unchanged and no exception."""
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    assert qmc.deltaETfilter == 7  # fixture default
    # Dispatch with infinity; should complete normally without raising
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'et_filter': float('inf')})
    # et_filter unchanged
    assert qmc.deltaETfilter == 7
    # redraw should not have been called (no actual change)
    qmc.redraw_keep_view.assert_not_called()

def test_curves_set_rejects_nan_bt_span() -> None:
    """NaN in bt_span should be rejected; qmc value unchanged."""
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    assert qmc.deltaBTspan == 20  # fixture default
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'bt_span': float('nan')})
    # bt_span unchanged
    assert qmc.deltaBTspan == 20
    # redraw should not have been called (no actual change)
    qmc.redraw_keep_view.assert_not_called()

def test_curves_set_noop_payload_skips_snapshot() -> None:
    """Empty/no-op payload should not trigger redraw or snapshot push."""
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    # Mock _push_snapshot to verify it's not called
    bridge._push_snapshot = MagicMock()
    # Empty curves set command (no recognized fields)
    bridge._dispatch({'cmd': 'curves', 'action': 'set'})
    # No redraw called
    qmc.redraw_keep_view.assert_not_called()
    # Snapshot was not pushed (no fields were valid/changed)
    bridge._push_snapshot.assert_not_called()

def test_curves_set_all_invalid_fields_skips_snapshot() -> None:
    """Payload with only invalid/rejected fields should not trigger redraw or snapshot."""
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    # Mock _push_snapshot to verify it's not called
    bridge._push_snapshot = MagicMock()
    # All fields are invalid or non-numeric
    bridge._dispatch({'cmd': 'curves', 'action': 'set',
                      'et_filter': 'not-a-number',
                      'et_span': float('inf')})
    # No redraw called (all fields rejected)
    qmc.redraw_keep_view.assert_not_called()
    # Snapshot was not pushed (all fields were invalid/rejected)
    bridge._push_snapshot.assert_not_called()

def test_curves_set_swap_et_bt_only_pushes_snapshot() -> None:
    """Setting swap_et_bt ONLY should push snapshot but not redraw (changed aggregate gate)."""
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    # Mock _push_snapshot to verify it's called exactly once
    bridge._push_snapshot = MagicMock()
    # Set swap_et_bt only (no other curve config fields)
    assert qmc.swapETBT is False  # verify starting state
    bridge._dispatch({'cmd': 'curves', 'action': 'set', 'swap_et_bt': True})
    # Verify swap was applied
    assert qmc.swapETBT is True
    # Redraw should not be called (swap_et_bt doesn't set any redraw flags)
    qmc.redraw_keep_view.assert_not_called()
    # But snapshot SHOULD be called once (swap_et_bt sets changed=True aggregate flag)
    bridge._push_snapshot.assert_called_once()


# --- axes config -------------------------------------------------------------------------------

def test_axes_config_shape() -> None:
    cfg = APIBridge._axes_config(_make_bridge().aw.qmc)
    assert cfg == {
        'temp_max': 250, 'temp_min': 0, 'ror_max': 25, 'ror_min': 0,
        'time_locked': False, 'time_start_s': 0.0, 'time_end_s': 600.0,
    }

def test_axes_set_updates_temp_and_ror_limits() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'axes', 'action': 'set',
                       'temp_max': 260, 'temp_min': 20, 'ror_max': 30, 'ror_min': -5})
    qmc = _aw(bridge).qmc
    assert (qmc.ylimit, qmc.ylimit_min) == (260, 20)
    assert (qmc.zlimit, qmc.zlimit_min) == (30, -5)
    qmc.redraw.assert_called_once_with(recomputeAllDeltas=False)

def test_axes_set_rejects_inverted_temp_limits() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'axes', 'action': 'set', 'temp_max': 10, 'temp_min': 20})
    qmc = _aw(bridge).qmc
    assert (qmc.ylimit, qmc.ylimit_min) == (250, 0)  # unchanged

def test_axes_set_clamps_to_hard_bounds() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'axes', 'action': 'set', 'temp_max': 99999, 'temp_min': -99999})
    qmc = _aw(bridge).qmc
    assert (qmc.ylimit, qmc.ylimit_min) == (9999, -9999)

def test_axes_set_updates_time_lock() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'axes', 'action': 'set',
                       'time_locked': True, 'time_start_s': 30.0, 'time_end_s': 900.0})
    qmc = _aw(bridge).qmc
    assert qmc.locktimex is True
    assert (qmc.locktimex_start, qmc.locktimex_end) == (30.0, 900.0)
    qmc.redraw.assert_called_once_with(recomputeAllDeltas=False)

def test_axes_set_rejects_inverted_time_window() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'axes', 'action': 'set', 'time_start_s': 900.0, 'time_end_s': 30.0})
    qmc = _aw(bridge).qmc
    assert (qmc.locktimex_start, qmc.locktimex_end) == (0.0, 600.0)  # unchanged

def test_hello_and_snapshot_advertise_axes_config() -> None:
    bridge = _make_bridge()
    hello = bridge._hello()
    assert set(hello['commands']) >= {'axes'}
    assert hello['axes_config']['temp_max'] == 250
    s = bridge._snapshot()
    assert s['axes_config']['time_locked'] is False

def test_axes_set_rejects_infinity_temp_max() -> None:
    """Infinity in temp_max should be rejected; qmc ylimit unchanged and no exception."""
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    assert qmc.ylimit == 250  # fixture default
    # Dispatch with infinity; should complete normally without raising
    bridge._dispatch({'cmd': 'axes', 'action': 'set', 'temp_max': float('inf'), 'temp_min': 0})
    # ylimit unchanged
    assert qmc.ylimit == 250
    # redraw should not have been called (no actual change)
    qmc.redraw.assert_not_called()

def test_axes_set_rejects_infinity_time_window() -> None:
    """Infinity in time_start_s should be rejected; qmc locktimex times unchanged."""
    bridge = _make_bridge()
    qmc = _aw(bridge).qmc
    assert (qmc.locktimex_start, qmc.locktimex_end) == (0.0, 600.0)  # fixture defaults
    # Dispatch with infinity; should complete normally without raising
    bridge._dispatch({'cmd': 'axes', 'action': 'set', 'time_start_s': float('inf'), 'time_end_s': 900.0})
    # locktimex times unchanged
    assert (qmc.locktimex_start, qmc.locktimex_end) == (0.0, 600.0)
    # redraw should not have been called (no actual change)
    qmc.redraw.assert_not_called()


# --- report generation --------------------------------------------------------------------------

def test_report_registered_in_commands() -> None:
    assert 'report' in _make_bridge()._hello()['commands']
    assert 'report' in _COMMANDS

def test_report_ranking_csv() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'report', 'action': 'ranking', 'format': 'csv',
                 'profiles': ['C:/r/a.alog', 'C:/r/b.alog'], 'path': 'C:/r/rank.csv'})
    _aw(b).rankingSpreadsheetCreate.assert_called_once_with(
        'C:/r/rank.csv', ['C:/r/a.alog', 'C:/r/b.alog'], 'csv')

def test_report_ranking_excel() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'report', 'action': 'ranking', 'format': 'excel',
                 'profiles': ['C:/r/a.alog'], 'path': 'C:/r/rank.xlsx'})
    _aw(b).rankingSpreadsheetCreate.assert_called_once_with('C:/r/rank.xlsx', ['C:/r/a.alog'], 'excel')

def test_report_ranking_rejects_empty_profiles() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'report', 'action': 'ranking', 'format': 'csv',
                 'profiles': [], 'path': 'C:/r/rank.csv'})
    _aw(b).rankingSpreadsheetCreate.assert_not_called()

def test_report_ranking_rejects_non_string_profiles() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'report', 'action': 'ranking', 'format': 'csv',
                 'profiles': ['C:/r/a.alog', 42], 'path': 'C:/r/rank.csv'})
    _aw(b).rankingSpreadsheetCreate.assert_not_called()

def test_report_ranking_rejects_unknown_format() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'report', 'action': 'ranking', 'format': 'pdf',
                 'profiles': ['C:/r/a.alog'], 'path': 'C:/r/rank.pdf'})
    _aw(b).rankingSpreadsheetCreate.assert_not_called()

def test_report_roast_pdf() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'report', 'action': 'roastPdf', 'path': 'C:/r/roast.pdf'})
    _aw(b).roastReport.assert_called_once_with(pdf_filename='C:/r/roast.pdf')

def test_report_roast_pdf_refused_without_webengine() -> None:
    b = _make_bridge()
    _aw(b).QtWebEngineSupport = False
    b._dispatch({'cmd': 'report', 'action': 'roastPdf', 'path': 'C:/r/roast.pdf'})
    _aw(b).roastReport.assert_not_called()

def test_report_roast_pdf_refused_while_monitoring() -> None:
    b = _make_bridge()
    _aw(b).qmc.flagon = True
    b._dispatch({'cmd': 'report', 'action': 'roastPdf', 'path': 'C:/r/roast.pdf'})
    _aw(b).roastReport.assert_not_called()

def test_report_roast_pdf_without_path_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'report', 'action': 'roastPdf'})
    _aw(b).roastReport.assert_not_called()

def test_report_unknown_action_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'report', 'action': 'bogus'})
    _aw(b).rankingSpreadsheetCreate.assert_not_called()
    _aw(b).roastReport.assert_not_called()


# --- comm/ports config (read block) -------------------------------------------------------------

def test_comm_config_shape() -> None:
    cfg = _make_bridge()._comm_config()
    assert cfg == {
        'serial': {'comport': 'COM3', 'baudrate': 9600, 'bytesize': 8, 'parity': 'N',
                   'stopbits': 1, 'timeout': 2},
        'modbus': {'type': 0, 'host': '192.168.1.50', 'port': 502, 'comport': 'COM4', 'baudrate': 9600},
        's7': {'host': '192.168.1.51', 'port': 102, 'rack': 0, 'slot': 1},
        'mqtt': {'host': 'mqtt.example.com', 'port': 1883, 'user': 'roaster',
                'topic': 'roastworld/telemetry'},  # NOTE: no 'password' key
        'ws': {'host': '192.168.1.52', 'port': 8080, 'path': '/ws', 'machineID': 3},
    }

def test_comm_config_never_echoes_mqtt_password() -> None:
    cfg = _make_bridge()._comm_config()
    assert 'password' not in cfg['mqtt']

def test_hello_and_snapshot_advertise_comm_config() -> None:
    bridge = _make_bridge()
    hello = bridge._hello()
    assert hello['comm_config']['serial']['comport'] == 'COM3'
    s = bridge._snapshot()
    assert 'password' not in s['comm_config']['mqtt']


# --- comm/ports config (setter) ------------------------------------------------------------------

def test_comm_set_serial() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'serial',
                 'comport': 'COM7', 'baudrate': 115200})
    qmc = _aw(b)
    assert (_aw(b).ser.comport, _aw(b).ser.baudrate) == ('COM7', 115200)
    qmc.qmc.intChannel.cache_clear.assert_called_once()
    qmc.qmc.clearLCDs.assert_called_once()

def test_comm_set_modbus_partial() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'modbus', 'host': '10.0.0.5'})
    assert _aw(b).modbus.host == '10.0.0.5'
    assert _aw(b).modbus.port == 502  # untouched

def test_comm_set_mqtt_password_write_only() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'mqtt', 'password': 'newsekret'})
    assert _aw(b).mqtt.password == 'newsekret'
    assert 'password' not in b._comm_config()['mqtt']  # still never echoed back

def test_comm_set_rejects_unknown_protocol() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'bogus', 'host': 'x'})
    _aw(b).qmc.intChannel.cache_clear.assert_not_called()

def test_comm_set_rejects_non_finite_port() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 's7', 'port': float('inf')})
    assert _aw(b).s7.port == 102  # unchanged

def test_comm_set_refused_while_monitoring() -> None:
    b = _make_bridge()
    _aw(b).qmc.flagon = True
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'serial', 'comport': 'COM9'})
    assert _aw(b).ser.comport == 'COM3'  # unchanged
    _aw(b).qmc.intChannel.cache_clear.assert_not_called()

def test_comm_set_noop_does_not_reinit() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'serial'})  # no fields given
    _aw(b).qmc.intChannel.cache_clear.assert_not_called()

def test_comm_set_serial_timeout_preserves_float() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'serial', 'timeout': 0.5})
    assert _aw(b).ser.timeout == 0.5

def test_comm_set_serial_timeout_rejects_non_finite() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'serial', 'timeout': float('inf')})
    assert _aw(b).ser.timeout == 2  # unchanged from fixture default

def test_comm_set_broadcasts_snapshot_on_change() -> None:
    """A successful comm set must echo the change back (regression: was missing)."""
    b = _make_bridge()
    # Mock _push_snapshot to verify it's called exactly once
    b._push_snapshot = MagicMock()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'serial',
                 'comport': 'COM7', 'baudrate': 115200})
    assert (_aw(b).ser.comport, _aw(b).ser.baudrate) == ('COM7', 115200)
    b._push_snapshot.assert_called_once()

def test_comm_set_noop_does_not_broadcast_snapshot() -> None:
    """No recognized fields -> changed stays False -> no snapshot push."""
    b = _make_bridge()
    b._push_snapshot = MagicMock()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'serial'})  # no fields given
    _aw(b).qmc.intChannel.cache_clear.assert_not_called()
    b._push_snapshot.assert_not_called()

def test_comm_set_refused_while_monitoring_does_not_broadcast_snapshot() -> None:
    """Bridge policy refusal (qmc.flagon) must not push a snapshot either."""
    b = _make_bridge()
    _aw(b).qmc.flagon = True
    b._push_snapshot = MagicMock()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'serial', 'comport': 'COM9'})
    assert _aw(b).ser.comport == 'COM3'  # unchanged
    b._push_snapshot.assert_not_called()

def test_comm_set_ws_machine_id_is_int() -> None:
    """wsport.py declares machineID:int and serializes it as a number on the wire (wsport.py:373);
    the bridge must not stringify it (regression: was set_str, corrupting the field to a str)."""
    b = _make_bridge()
    b._dispatch({'cmd': 'comm', 'action': 'set', 'protocol': 'ws', 'machineID': 5})
    assert _aw(b).ws.machineID == 5
    assert isinstance(_aw(b).ws.machineID, int)
    assert not isinstance(_aw(b).ws.machineID, str)
    cfg = b._comm_config()
    assert cfg['ws']['machineID'] == 5
    assert isinstance(cfg['ws']['machineID'], int)
    assert not isinstance(cfg['ws']['machineID'], str)


# --- extra-device telemetry (read-only) ----------------------------------------------------------

def test_extra_devices_shape() -> None:
    out = APIBridge._extra_devices(_make_bridge().aw.qmc)
    assert out == [
        {'name1': 'Drum RPM', 'name2': '', 'color1': '#ff0000', 'color2': '#000000',
         't1': 62.0, 't2': None},
        {'name1': 'Gas', 'name2': 'Air', 'color1': '#00ff00', 'color2': '#0000ff',
         't1': 10.0, 't2': 5.5},
    ]

def test_extra_devices_empty_when_none_configured() -> None:
    q = _make_bridge().aw.qmc
    q.extradevices = []
    q.extraname1 = q.extraname2 = q.extradevicecolor1 = q.extradevicecolor2 = []
    q.extratemp1 = q.extratemp2 = []
    assert APIBridge._extra_devices(q) == []

def test_hello_advertises_extra_devices() -> None:
    hello = _make_bridge()._hello()
    assert len(hello['extra_devices']) == 2

def test_snapshot_and_telemetry_advertise_extra_devices() -> None:
    bridge = _make_bridge()
    assert len(bridge._snapshot()['extra_devices']) == 2
    assert len(bridge._collect()['extra_devices']) == 2


# --- scale telemetry (read-only) -----------------------------------------------------------------

def test_scale_state_shape() -> None:
    out = APIBridge._scale_state(_make_bridge().aw)
    assert out == {
        'scale1': {'connected': True, 'id': 'AA:BB:CC:DD:EE:FF', 'name': 'Kitchen Scale', 'weight_g': 850},
        'scale2': {'connected': False, 'id': None, 'name': None, 'weight_g': None},
    }

def test_hello_advertises_scale() -> None:
    assert _make_bridge()._hello()['scale']['scale1']['weight_g'] == 850

def test_snapshot_and_telemetry_advertise_scale() -> None:
    bridge = _make_bridge()
    assert bridge._snapshot()['scale']['scale1']['connected'] is True
    assert bridge._collect()['scale']['scale1']['connected'] is True


# --- machine presets (read-only list) -------------------------------------------------------

def test_machine_presets_lists_aset_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machines_dir = tmp_path / 'Machines'
    (machines_dir / 'Aillio').mkdir(parents=True)
    (machines_dir / 'Aillio' / 'Bullet_R1.aset').write_text('[General]\n')
    (machines_dir / 'Behmor').mkdir(parents=True)
    (machines_dir / 'Behmor' / '1600.aset').write_text('[General]\n')
    bridge = _make_bridge()
    monkeypatch.setattr(bridge, '_machines_root', lambda: str(machines_dir))
    out = bridge._machine_presets()
    assert {'manufacturer': 'Aillio', 'model': 'Bullet_R1', 'path': str(machines_dir / 'Aillio' / 'Bullet_R1.aset')} in out
    assert {'manufacturer': 'Behmor', 'model': '1600', 'path': str(machines_dir / 'Behmor' / '1600.aset')} in out

def test_machine_presets_empty_dir_returns_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty_dir = tmp_path / 'Machines'
    empty_dir.mkdir()
    bridge = _make_bridge()
    monkeypatch.setattr(bridge, '_machines_root', lambda: str(empty_dir))
    assert bridge._machine_presets() == []

def test_dispatch_machine_list_when_not_started_is_noop() -> None:
    _make_bridge()._dispatch({'cmd': 'machine', 'action': 'list'})  # _loop is None -> must not raise

def test_machine_list_unsupported_action_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'machine', 'action': 'frobnicate', 'id': 'anything'})  # unknown action; must not raise
    _aw(b).loadSettings.assert_not_called()

def test_machine_registered_in_commands() -> None:
    assert 'machine' in _make_bridge()._hello()['commands']


# --- machine presets: apply (Plan 29) ---------------------------------------------------------

def test_machine_apply_calls_loadsettings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machines = tmp_path / 'Machines'
    (machines / 'Aillio').mkdir(parents=True)
    aset = machines / 'Aillio' / 'Bullet_R1.aset'
    aset.write_text('[Device]\n')
    bridge = _make_bridge()
    monkeypatch.setattr(bridge, '_machines_root', lambda: str(machines))
    bridge._dispatch({'cmd': 'machine', 'action': 'apply', 'path': str(aset)})
    _aw(bridge).loadSettings.assert_called_once_with(
        fn=str(aset), remember=False, machine=True, reload=False
    )

def test_machine_apply_rejects_path_outside_machines_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machines = tmp_path / 'Machines'
    machines.mkdir()
    outside = tmp_path / 'evil.aset'
    outside.write_text('[Device]\n')
    bridge = _make_bridge()
    monkeypatch.setattr(bridge, '_machines_root', lambda: str(machines))
    bridge._dispatch({'cmd': 'machine', 'action': 'apply', 'path': str(outside)})
    _aw(bridge).loadSettings.assert_not_called()

def test_machine_apply_rejects_non_aset_under_machines_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machines = tmp_path / 'Machines'
    (machines / 'Aillio').mkdir(parents=True)
    evil = machines / 'Aillio' / 'notes.txt'
    evil.write_text('not a preset')
    bridge = _make_bridge()
    monkeypatch.setattr(bridge, '_machines_root', lambda: str(machines))
    bridge._dispatch({'cmd': 'machine', 'action': 'apply', 'path': str(evil)})
    _aw(bridge).loadSettings.assert_not_called()

def test_machine_apply_refused_while_sampling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machines = tmp_path / 'Machines'
    (machines / 'Aillio').mkdir(parents=True)
    aset = machines / 'Aillio' / 'Bullet_R1.aset'
    aset.write_text('[Device]\n')
    bridge = _make_bridge()
    monkeypatch.setattr(bridge, '_machines_root', lambda: str(machines))
    _aw(bridge).qmc.flagon = True
    bridge._dispatch({'cmd': 'machine', 'action': 'apply', 'path': str(aset)})
    _aw(bridge).loadSettings.assert_not_called()


# --- analysis: curve fit (Plan 17 A1) -------------------------------------------------------

def test_analyze_registered_in_commands() -> None:
    assert 'analyze' in _make_bridge()._hello()['commands']
    assert 'analyze' in _COMMANDS

def test_analyze_fit_ln() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]  # CHARGE + DROP present
    bridge._dispatch({'cmd': 'analyze', 'action': 'fit', 'type': 'ln'})
    _aw(bridge).analysisfitCurves.assert_called_once_with(0)

def test_analyze_fit_quadratic() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]
    bridge._dispatch({'cmd': 'analyze', 'action': 'fit', 'type': 'quadratic'})
    _aw(bridge).analysisfitCurves.assert_called_once_with(2)

def test_analyze_fit_cubic() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]
    bridge._dispatch({'cmd': 'analyze', 'action': 'fit', 'type': 'cubic'})
    _aw(bridge).analysisfitCurves.assert_called_once_with(3)

def test_analyze_fit_bkgnd() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]
    _aw(bridge).qmc.background = True
    _aw(bridge).qmc.timeindexB = [0, 10, 20, 0, 30, 0, 40]
    bridge._dispatch({'cmd': 'analyze', 'action': 'fit', 'type': 'bkgnd'})
    _aw(bridge).analysisfitCurves.assert_called_once_with(4)

def test_analyze_unknown_type_is_noop() -> None:
    bridge = _make_bridge()
    _aw(bridge).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]
    bridge._dispatch({'cmd': 'analyze', 'action': 'fit', 'type': 'unknown'})
    _aw(bridge).analysisfitCurves.assert_not_called()

def test_analyze_unknown_action_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'analyze', 'action': 'bogus', 'type': 'ln'})
    _aw(bridge).analysisfitCurves.assert_not_called()

def test_analyze_missing_action_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'analyze', 'type': 'ln'})
    _aw(bridge).analysisfitCurves.assert_not_called()

def test_analyze_missing_type_is_noop() -> None:
    bridge = _make_bridge()
    bridge._dispatch({'cmd': 'analyze', 'action': 'fit'})
    _aw(bridge).analysisfitCurves.assert_not_called()

def test_analyze_fit_no_longer_supports_all() -> None:
    # 'all' -> exp=-1 was explicitly excluded: analysisfitCurves(-1) runs ln/cubic/quadratic
    # sequentially and each overwrites shared background-comparison state, so the final result
    # would silently reflect whichever fit ran last (quadratic) -- a confusing "last-fit-wins".
    bridge = _make_bridge()
    _aw(bridge).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]
    bridge._dispatch({'cmd': 'analyze', 'action': 'fit', 'type': 'all'})
    _aw(bridge).analysisfitCurves.assert_not_called()

def test_analyze_fit_requires_charge() -> None:
    b = _make_bridge()
    _aw(b).qmc.timeindex = [-1, 0, 0, 0, 0, 0, 0]  # no CHARGE
    b._analyze({'action': 'fit', 'type': 'ln'})
    assert _aw(b).analysisfitCurves.call_count == 0

def test_analyze_fit_requires_drop() -> None:
    b = _make_bridge()
    _aw(b).qmc.timeindex = [0, 10, 20, 0, 30, 0, 0]  # CHARGE present, DROP (index 6) == 0
    b._analyze({'action': 'fit', 'type': 'cubic'})
    assert _aw(b).analysisfitCurves.call_count == 0

def test_analyze_fit_bkgnd_requires_background_data() -> None:
    b = _make_bridge()
    _aw(b).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]  # CHARGE + DROP present
    _aw(b).qmc.background = False
    b._analyze({'action': 'fit', 'type': 'bkgnd'})
    assert _aw(b).analysisfitCurves.call_count == 0

def test_analyze_fit_bkgnd_with_background_present() -> None:
    b = _make_bridge()
    _aw(b).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]
    _aw(b).qmc.background = True
    _aw(b).qmc.timeindexB = [0, 10, 20, 0, 30, 0, 40]
    b._analyze({'action': 'fit', 'type': 'bkgnd'})
    _aw(b).analysisfitCurves.assert_called_once_with(4)

def test_analyze_fit_pushes_success_result() -> None:
    b = _make_bridge()
    _aw(b).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]
    _aw(b).qmc.analysisresultsstr = 'ln fit: r2=0.99'
    b._push_analyze_result = MagicMock()  # type: ignore[method-assign]
    b._analyze({'action': 'fit', 'type': 'ln'})
    b._push_analyze_result.assert_called_once_with(True, 'ln fit: r2=0.99')

def test_analyze_fit_pushes_failure_result_on_missing_charge() -> None:
    b = _make_bridge()
    _aw(b).qmc.timeindex = [-1, 0, 0, 0, 0, 0, 0]  # no CHARGE
    b._push_analyze_result = MagicMock()  # type: ignore[method-assign]
    b._analyze({'action': 'fit', 'type': 'ln'})
    b._push_analyze_result.assert_called_once_with(False, '')

def test_analyze_fit_pushes_failure_result_on_missing_background() -> None:
    b = _make_bridge()
    _aw(b).qmc.timeindex = [0, 10, 20, 0, 30, 0, 40]
    _aw(b).qmc.background = False
    b._push_analyze_result = MagicMock()  # type: ignore[method-assign]
    b._analyze({'action': 'fit', 'type': 'bkgnd'})
    b._push_analyze_result.assert_called_once_with(False, '')

# --- transform (profile transposer) ---------------------------------------------------------

def test_transform_apply_wrong_action_is_noop() -> None:
    b = _make_bridge()
    with patch('artisanlib.transposer.profileTransformatorDlg') as mock_cls:
        b._dispatch({'cmd': 'transform', 'action': 'list'})
    mock_cls.assert_not_called()

def test_transform_apply_sets_mapping_mode() -> None:
    b = _make_bridge()
    mock_dlg = MagicMock()
    mock_dlg.time_target_widgets = [None, None, None, None]
    mock_dlg.temp_target_widgets = [None, None, None, None, None]
    with patch('artisanlib.transposer.profileTransformatorDlg', return_value=mock_dlg):
        b._transform({'action': 'apply', 'mapping_mode': 2})
    assert _aw(b).qmc.transMappingMode == 2

def test_transform_apply_rejects_out_of_range_mapping_mode() -> None:
    b = _make_bridge()
    _aw(b).qmc.transMappingMode = 0
    with patch('artisanlib.transposer.profileTransformatorDlg') as mock_cls:
        b._transform({'action': 'apply', 'mapping_mode': 5})
    mock_cls.assert_not_called()
    assert _aw(b).qmc.transMappingMode == 0  # unchanged

def test_transform_apply_fills_time_target_widgets_in_order() -> None:
    b = _make_bridge()
    time_widgets = [MagicMock(), MagicMock(), None, MagicMock()]  # DRY, FCs, SCs(unset), DROP
    mock_dlg = MagicMock()
    mock_dlg.time_target_widgets = time_widgets
    mock_dlg.temp_target_widgets = [None, None, None, None, None]
    with patch('artisanlib.transposer.profileTransformatorDlg', return_value=mock_dlg):
        b._transform({'action': 'apply', 'target_times': [600, 900, None, 1200]})
    time_widgets[0].setText.assert_called_once()  # DRY -> set
    time_widgets[1].setText.assert_called_once()  # FCs -> set
    time_widgets[3].setText.assert_called_once()  # DROP -> set
    mock_dlg.apply.assert_called_once()

def test_transform_apply_fills_temp_target_widgets_in_order() -> None:
    b = _make_bridge()
    temp_widgets = [MagicMock(), None, MagicMock(), MagicMock(), MagicMock()]  # CHARGE,DRY(unset),FCs,SCs,DROP
    mock_dlg = MagicMock()
    mock_dlg.time_target_widgets = [None, None, None, None]
    mock_dlg.temp_target_widgets = temp_widgets
    with patch('artisanlib.transposer.profileTransformatorDlg', return_value=mock_dlg):
        b._transform({'action': 'apply', 'target_temps': [200.0, None, 205.0, 210.0, 400.0]})
    temp_widgets[0].setText.assert_called_once_with('200.00')
    temp_widgets[2].setText.assert_called_once_with('205.00')
    temp_widgets[3].setText.assert_called_once_with('210.00')
    temp_widgets[4].setText.assert_called_once_with('400.00')
    mock_dlg.apply.assert_called_once()

def test_transform_apply_ignores_non_finite_values() -> None:
    b = _make_bridge()
    time_widgets = [MagicMock(), None, None, None]
    mock_dlg = MagicMock()
    mock_dlg.time_target_widgets = time_widgets
    mock_dlg.temp_target_widgets = [None, None, None, None, None]
    with patch('artisanlib.transposer.profileTransformatorDlg', return_value=mock_dlg):
        b._transform({'action': 'apply', 'target_times': [float('inf'), None, None, None]})
    time_widgets[0].setText.assert_not_called()
    mock_dlg.apply.assert_called_once()

def test_transform_apply_disposes_dialog() -> None:
    b = _make_bridge()
    mock_dlg = MagicMock()
    mock_dlg.time_target_widgets = [None, None, None, None]
    mock_dlg.temp_target_widgets = [None, None, None, None, None]
    with patch('artisanlib.transposer.profileTransformatorDlg', return_value=mock_dlg):
        b._transform({'action': 'apply'})
    mock_dlg.deleteLater.assert_called_once()

def test_transform_registered_in_commands() -> None:
    assert 'transform' in _make_bridge()._hello()['commands']

def test_dispatch_transform_apply_when_not_started_is_noop() -> None:
    b = _make_bridge()
    mock_dlg = MagicMock()
    mock_dlg.time_target_widgets = [None, None, None, None]
    mock_dlg.temp_target_widgets = [None, None, None, None, None]
    with patch('artisanlib.transposer.profileTransformatorDlg', return_value=mock_dlg):
        b._dispatch({'cmd': 'transform', 'action': 'apply'})  # _loop is None -> must not raise


# --- wheel graph (Plan 22) ------------------------------------------------------------------------

_VALID_WHEEL: dict[str, Any] = {
    'wheelnames': [['x', 'y', 'z']],
    'segmentlengths': [[30.0, 30.0, 40.0]],
    'segmentsalpha': [[0.5, 0.5, 0.5]],
    'wradii': [100.0],
    'startangle': [10.0],
    'projection': [1],
    'wheeltextsize': [12],
    'wheelcolor': [['#aaaaaa', '#bbbbbb', '#cccccc']],
    'wheelparent': [[0, 0, 0]],
    'wheeledge': 0.02,
    'wheellinewidth': 3.0,
    'wheellinecolor': '#000000',
    'wheeltextcolor': '#ffffff',
    'wheelaspect': 0.8,
}


def test_wheel_config_in_hello() -> None:
    b = _make_bridge()
    assert b._hello()['wheel_config'] == _aw(b).getWheelGraph.return_value


def test_wheel_config_in_snapshot() -> None:
    b = _make_bridge()
    assert b._snapshot()['wheel_config'] == _aw(b).getWheelGraph.return_value


def test_wheel_registered_in_commands() -> None:
    assert 'wheel' in _COMMANDS
    assert 'wheel' in _make_bridge()._hello()['commands']


def test_wheel_set_valid_writes_all_fields() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'wheel', 'action': 'set', 'wheel': _VALID_WHEEL})
    qmc = _aw(b).qmc
    assert qmc.wheelnames == _VALID_WHEEL['wheelnames']
    assert qmc.segmentlengths == _VALID_WHEEL['segmentlengths']
    assert qmc.segmentsalpha == _VALID_WHEEL['segmentsalpha']
    assert qmc.wradii == _VALID_WHEEL['wradii']
    assert qmc.startangle == _VALID_WHEEL['startangle']
    assert qmc.projection == _VALID_WHEEL['projection']
    assert qmc.wheeltextsize == _VALID_WHEEL['wheeltextsize']
    assert qmc.wheelcolor == _VALID_WHEEL['wheelcolor']
    assert qmc.wheellabelparent == _VALID_WHEEL['wheelparent']
    assert qmc.wheeledge == _VALID_WHEEL['wheeledge']
    assert qmc.wheellinewidth == _VALID_WHEEL['wheellinewidth']
    assert qmc.wheellinecolor == _VALID_WHEEL['wheellinecolor']
    assert qmc.wheeltextcolor == _VALID_WHEEL['wheeltextcolor']
    assert qmc.wheelaspect == _VALID_WHEEL['wheelaspect']


def test_wheel_set_rejects_length_mismatch() -> None:
    b = _make_bridge()
    before = _aw(b).qmc.wheelnames
    bad = {**_VALID_WHEEL, 'segmentlengths': [[30.0, 30.0]]}  # one short of wheelnames[0]
    b._dispatch({'cmd': 'wheel', 'action': 'set', 'wheel': bad})
    assert _aw(b).qmc.wheelnames == before  # unmodified (still the untouched MagicMock attr)


def test_wheel_set_rejects_non_finite() -> None:
    b = _make_bridge()
    before = _aw(b).qmc.startangle
    bad = {**_VALID_WHEEL, 'startangle': [float('nan')]}
    b._dispatch({'cmd': 'wheel', 'action': 'set', 'wheel': bad})
    assert _aw(b).qmc.startangle == before


def test_wheel_set_rejects_ring_count_mismatch() -> None:
    b = _make_bridge()
    bad = {**_VALID_WHEEL, 'wradii': []}  # shorter than wheelnames (n=1) — still rejected
    before = _aw(b).qmc.wradii
    b._dispatch({'cmd': 'wheel', 'action': 'set', 'wheel': bad})
    assert _aw(b).qmc.wradii == before


def test_wheel_set_accepts_surplus_scalar_slots_and_truncates() -> None:
    # Artisan's shipped default has wheeltextsize=[10,10,10,10] for a 3-ring demo
    # (canvas.py:2260). Surplus slots must round-trip: accepted, truncated to n on write.
    b = _make_bridge()
    surplus = {
        **_VALID_WHEEL,
        'wradii': [100.0, 999.0],
        'startangle': [0.0, 999.0],
        'projection': [0, 9],
        'wheeltextsize': [12, 99],
    }
    b._dispatch({'cmd': 'wheel', 'action': 'set', 'wheel': surplus})
    qmc = _aw(b).qmc
    assert qmc.wradii == [100.0]
    assert qmc.startangle == [0.0]
    assert qmc.projection == [0]
    assert qmc.wheeltextsize == [12]


def test_wheel_set_rejects_non_dict_wheel() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'wheel', 'action': 'set', 'wheel': 'not-a-dict'})  # must not raise


def test_wheel_load_calls_loadwheel_and_echoes(tmp_path: Path) -> None:
    b = _make_bridge()
    p = tmp_path / 'x.wg'
    p.write_text('{}', encoding='utf-8')
    b._dispatch({'cmd': 'wheel', 'action': 'load', 'path': str(p)})
    _aw(b).loadWheel.assert_called_once_with(str(p))


def test_wheel_load_missing_file_does_not_call_loadwheel() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'wheel', 'action': 'load', 'path': 'C:/does/not/exist.wg'})
    _aw(b).loadWheel.assert_not_called()


def test_wheel_load_without_path_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'wheel', 'action': 'load'})
    _aw(b).loadWheel.assert_not_called()


def test_wheel_save_calls_serialize_and_getwheelgraph(tmp_path: Path) -> None:
    b = _make_bridge()
    p = tmp_path / 'out.wg'
    with patch('artisanlib.api_bridge.serialize') as mock_serialize:
        b._dispatch({'cmd': 'wheel', 'action': 'save', 'path': str(p)})
    mock_serialize.assert_called_once_with(str(p), _aw(b).getWheelGraph.return_value)


def test_wheel_save_without_path_is_noop() -> None:
    b = _make_bridge()
    with patch('artisanlib.api_bridge.serialize') as mock_serialize:
        b._dispatch({'cmd': 'wheel', 'action': 'save'})
    mock_serialize.assert_not_called()


def test_wheel_unknown_action_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'wheel', 'action': 'bogus'})  # must not raise


def test_dispatch_wheel_set_when_not_started_is_noop() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'wheel', 'action': 'set', 'wheel': _VALID_WHEEL})  # _loop is None -> must not raise


# --- replay settings (Plan 28 bridge) ---------------------------------------------------------

def test_replay_config_in_hello_and_snapshot() -> None:
    b = _make_bridge()
    _aw(b).qmc.replayType = 2
    _aw(b).qmc.replayDropType = 1
    _aw(b).qmc.ramp_lookahead = 5
    cfg = {'replayType': 2, 'replayDropType': 1, 'lookahead': 5}
    assert b._hello()['replay_config'] == cfg
    assert b._snapshot()['replay_config'] == cfg


def test_replay_registered_in_commands() -> None:
    assert 'replay' in _COMMANDS


def test_replay_set_updates_qmc_fields() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'replay', 'action': 'set', 'replayType': 3, 'replayDropType': 2, 'lookahead': 12})
    assert _aw(b).qmc.replayType == 3
    assert _aw(b).qmc.replayDropType == 2
    assert _aw(b).qmc.ramp_lookahead == 12


def test_replay_set_rejects_out_of_range() -> None:
    b = _make_bridge()
    b._dispatch({'cmd': 'replay', 'action': 'set', 'replayType': 9})
    assert _aw(b).qmc.replayType == 0
    b._dispatch({'cmd': 'replay', 'action': 'set', 'replayDropType': 4})
    assert _aw(b).qmc.replayDropType == 0
    b._dispatch({'cmd': 'replay', 'action': 'set', 'lookahead': 1000})
    assert _aw(b).qmc.ramp_lookahead == 0
