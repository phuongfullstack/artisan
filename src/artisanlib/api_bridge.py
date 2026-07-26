#
# ABOUT
# API Bridge for Artisan
#
# A small, general, documented WebSocket API that exposes Artisan's live roast telemetry and a set of
# control commands to a SEPARATE external process (e.g. a custom UI). It lets Artisan run as an open
# "core engine" behind an arm's-length protocol so that another program can drive it without importing
# artisanlib. This module itself imports artisanlib and is therefore, like the rest of Artisan, GPL;
# it is kept deliberately thin (transport plus command mapping only).
#
# It reuses two patterns already present in Artisan: the aiohttp WebSocket server lifecycle of
# weblcds.py (start/stop on a background asyncio loop) and the "message to aw.qmc signal" control
# mapping of wsport.py.
#
# Threading: the aiohttp server runs its own asyncio loop on a daemon thread. Incoming commands are
# marshalled to the GUI thread via commandSignal (a queued connection) so Qt and the roast model are
# only ever touched from the GUI thread. Telemetry is collected by a QTimer on the GUI thread and
# handed to the loop for broadcasting.
#
# Security: the server binds to localhost only and is disabled by default (enabled via the env var
# ARTISAN_API_BRIDGE_PORT). To mitigate cross-site WebSocket hijacking, connections carrying a browser
# Origin header are rejected unless that origin is allow-listed via ARTISAN_API_BRIDGE_ORIGINS
# (comma-separated). An optional shared secret ARTISAN_API_BRIDGE_TOKEN, passed by the client as the
# query parameter ?token=..., adds authentication. Do not bind the server to a public interface.
#
# LICENSE
# This program or module is free software: you can redistribute it and/or
# modify it under the terms of the GNU General Public License as published
# by the Free Software Foundation, either version 2 of the License, or
# version 3 of the License, or (at your option) any later version. It is
# provided for educational purposes and is distributed in the hope that
# it will be useful, but WITHOUT ANY WARRANTY; without even the implied
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
# the GNU General Public License for more details.

import os
import json
import math
import asyncio
from artisanlib import api_bridge_events as _abe
import logging
import importlib
from threading import Thread
from contextlib import suppress
from typing import Final, Any, TYPE_CHECKING

from aiohttp import web, WSMsgType

from PyQt6.QtCore import QObject, QTimer, QSettings, QUrl, pyqtSignal, pyqtSlot

from artisanlib.util import serialize, toStringList

if TYPE_CHECKING:
    from aiohttp.web import Request # pylint: disable=unused-import
    from artisanlib.main import ApplicationWindow # pylint: disable=unused-import


_log: Final[logging.Logger] = logging.getLogger(__name__)

# the roast milestones exposed by the "mark" command; all mark signals take a single bool argument
# except markTP which takes none. Order mirrors qmc.timeindex (see docs/02-data-model-and-sampling.md).
_MARK_MILESTONES: Final[frozenset[str]] = frozenset(
    {'charge', 'tp', 'dry', 'fcs', 'fce', 'scs', 'sce', 'drop', 'cool'})

# protocol version advertised in the hello/snapshot frames; clients refuse a mismatched major
PROTOCOL_VERSION: Final[int] = 1

# the accepted command verbs; anything else is ignored
_COMMANDS: Final[list[str]] = [
    'monitor', 'record', 'mark', 'event', 'slider', 'pid',
    'snapshot', 'profile', 'config', 'device', 'sampling', 'properties', 'alarms', 'io',
    'events', 'batch', 'flavors', 'phases', 'curves', 'axes', 'report', 'comm', 'machine',
    'analyze', 'transform', 'wheel', 'replay', 'simulator', 'ping', 'automation', 'extra_event']

# third-party profile READERS reachable via aw.importExternal (module, extractor fn, file glob).
# Artisan already ships these parsers; the bridge only routes a format string to the right one.
_IMPORT_READERS: Final[dict[str, tuple[str, str, str]]] = {
    'cropster':   ('artisanlib.cropster',   'extractProfileCropsterXLS',   '*.xls'),
    'giesen':     ('artisanlib.giesen',     'extractProfileGiesenCSV',     '*.csv'),
    'petroncini': ('artisanlib.petroncini', 'extractProfilePetronciniCSV', '*.csv'),
    'ikawa':      ('artisanlib.ikawa',      'extractProfileIkawaCSV',      '*.csv'),
    'kaleido':    ('artisanlib.kaleido',    'extractProfileKaleidoCSV',    '*.csv'),
    'loring':     ('artisanlib.loring',     'extractProfileLoringCSV',     '*.csv'),
    'roest':      ('artisanlib.roest',      'extractProfileRoestCSV',      '*.csv'),
    'stronghold': ('artisanlib.stronghold', 'extractProfileStrongholdXLSX','*.xlsx'),
}

# URL-based third-party importers. Unlike _IMPORT_READERS (local file path), these fetch or
# decode a client-supplied URL. RoastLog's extractor performs a real network/file fetch with NO
# validation of its own (roastlog.py mounts a file:// adapter) — _ALLOWED_URL_HOSTS below is the
# bridge's own mandatory allowlist, not something Artisan provides. IKAWA's URL extractor does not
# fetch anything (it decodes a base64 payload embedded in the URL's own query string) but is still
# scheme-restricted on principle, as a defense-in-depth measure for the whole command family.
_IMPORT_URL_READERS: Final[dict[str, tuple[str, str]]] = {
    'ikawa':    ('artisanlib.ikawa',    'extractProfileIkawaURL'),
    'roastlog': ('artisanlib.roastlog', 'extractProfileRoastLog'),
}

# exact-match host allowlist per format; only enforced for formats that actually fetch a URL.
# ikawa's extractor never leaves this list (it only ever gets host-validated at the scheme level).
_ALLOWED_URL_HOSTS: Final[dict[str, frozenset[str]]] = {
    'roastlog': frozenset({'roastlog.com'}),
}

# per-format scheme allowlist. Only formats with stricter-than-default requirements have an entry.
# roastlog must be https-only (prevents MITM redirect-to-file:// attacks). Formats absent from this
# dict fall back to the default ('http', 'https').
_ALLOWED_URL_SCHEMES: Final[dict[str, frozenset[str]]] = {
    'roastlog': frozenset({'https'}),
}


class APIBridge(QObject):
    """Exposes Artisan telemetry and control over a local WebSocket. Lives on the GUI thread."""

    __slots__ = [ 'aw', '_host', '_port', '_interval_ms', '_token', '_allowed_origins',
                  '_loop', '_thread', '_runner', '_clients', '_timer' ]

    # emitted from the asyncio server thread; delivered (queued) on the GUI thread to _dispatch
    commandSignal = pyqtSignal(object)

    def __init__(self, aw:'ApplicationWindow', port:int, host:str = '127.0.0.1',
                 interval_ms:int = 250) -> None:
        super().__init__(aw)
        self.aw = aw
        self._host:str = host
        self._port:int = port
        self._interval_ms:int = interval_ms
        # CSWSH / auth guards, configured via environment (see module header)
        self._token:str|None = os.environ.get('ARTISAN_API_BRIDGE_TOKEN') or None
        self._allowed_origins:frozenset[str] = frozenset(
            o.strip() for o in os.environ.get('ARTISAN_API_BRIDGE_ORIGINS', '').split(',') if o.strip())
        self._loop:asyncio.AbstractEventLoop|None = None       # asyncio loop (background thread)
        self._thread:Thread|None = None                        # thread running the asyncio loop
        self._runner:web.AppRunner|None = None                 # aiohttp runner (for cleanup)
        self._clients:set[web.WebSocketResponse] = set()       # connected clients (asyncio thread)
        self._timer:QTimer|None = None                         # telemetry timer (GUI thread)
        self.commandSignal.connect(self._dispatch)

    # --- lifecycle (mirrors weblcds.WebView) ------------------------------------------------------

    @staticmethod
    def _run_loop(loop:asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
            for task in asyncio.all_tasks(loop):
                task.cancel()
            for t in [t for t in asyncio.all_tasks(loop) if not (t.done() or t.cancelled())]:
                with suppress(asyncio.CancelledError):
                    loop.run_until_complete(t)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)
        finally:
            loop.close()

    def start(self) -> bool:
        """Start the WebSocket server and the telemetry timer. Returns True on success."""
        try:
            self._loop = asyncio.new_event_loop()
            self._thread = Thread(target=self._run_loop, args=(self._loop,), daemon=True)
            self._thread.start()
            asyncio.run_coroutine_threadsafe(self._startup(), self._loop).result()
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._push_telemetry)
            self._timer.start(self._interval_ms)
            _log.info('APIBridge listening on ws://%s:%s/ws', self._host, self._port)
            QTimer.singleShot(2000, self._maybe_start_simulator) # defer until the app is up
            return True
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)
            self.stop()
            return False

    def stop(self) -> None:
        """Stop the telemetry timer, shut down the server and join the background thread."""
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self._loop is not None:
            if self._runner is not None:
                with suppress(Exception):
                    asyncio.run_coroutine_threadsafe(self._runner.cleanup(), self._loop).result()
                self._runner = None
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._loop = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._clients.clear()

    # --- aiohttp server (runs on the asyncio thread) ----------------------------------------------

    async def _startup(self) -> None:
        app = web.Application()
        app.add_routes([web.get('/ws', self._ws_handler)])
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, self._host, self._port).start()

    def _auth_ok(self, request:'Request') -> bool:
        # Mitigate cross-site WebSocket hijacking: browsers always send an Origin header on the
        # handshake, native clients do not. Reject any browser origin that is not allow-listed.
        origin = request.headers.get('Origin')
        if origin is not None and origin not in self._allowed_origins:
            _log.warning('APIBridge: rejected connection from origin %r', origin)
            return False
        # Optional shared-secret token
        if self._token is not None and request.query.get('token') != self._token:
            _log.warning('APIBridge: rejected connection with missing/invalid token')
            return False
        return True

    @staticmethod
    def _device_name(qmc:Any, dev_id:int) -> str:
        # map a device id back to its display name. id = index+1 in qmc.devices; id 0 is the
        # Fuji PID, which has no entry in qmc.devices (handled specially by the GPL dialog).
        names = qmc.devices
        if 1 <= dev_id <= len(names):
            return str(names[dev_id - 1])
        if dev_id == 0:
            return 'Fuji PID'
        return '?'

    @staticmethod
    def _device_catalog(qmc:Any) -> list[dict[str, Any]]:
        # the primary, user-selectable machines. Artisan prefixes extra-channel devices with '+'
        # and hidden/deprecated ones with '-'; both are excluded from a "pick your machine" list.
        out:list[dict[str, Any]] = []
        for i, name in enumerate(qmc.devices):
            if name[:1] in ('+', '-'):
                continue
            out.append({'id': i + 1, 'name': str(name)})
        return out

    @staticmethod
    def _current_device(qmc:Any) -> dict[str, Any]:
        dev_id = int(qmc.device)
        return {'id': dev_id, 'name': APIBridge._device_name(qmc, dev_id)}

    def _devices(self) -> dict[str, Any]:
        # documented device-configuration block carried in the hello frame (read-only inventory).
        qmc = self.aw.qmc
        return {
            'catalog': self._device_catalog(qmc),
            'current': self._current_device(qmc),
            'sampling_ms': int(qmc.delay),
        }

    def _hello(self) -> dict[str, Any]:
        """The handshake frame: protocol version, commands, milestones, push interval, device
        config, unit, and the phases/curves/axes core-config blocks."""
        return {'type': 'hello', 'protocol': PROTOCOL_VERSION, 'commands': _COMMANDS,
                'capabilities': _abe.build_capabilities(),
                'milestones': sorted(_MARK_MILESTONES), 'interval_ms': self._interval_ms,
                'devices': self._devices(),
                'event_config': self._event_config(),  # custom-event button type names (etypes[:4])
                'events_layout': _abe.build_events_layout(self.aw),
                'slider_state': _abe.build_slider_state(self.aw),
                'unit': self.aw.qmc.mode,  # engine's native temperature unit ('C'/'F')
                'phases_config': self._phases_config(self.aw.qmc),
                'curves_config': self._curves_config(self.aw.qmc),
                'axes_config': self._axes_config(self.aw.qmc),
                'comm_config': self._comm_config(),
                'extra_devices': self._extra_devices(self.aw.qmc),
                'scale': self._scale_state(self.aw),
                'wheel_config': self._wheel_config(),
                'replay_config': self._replay_config(),
                'simulator': self._simulator_block()}

    def _replay_config(self) -> dict[str, Any]:
        # Background replay mode settings (Tools → Background → Playback tab). Plain qmc ints;
        # background.py changeReplayTypeidx / changeReplayDropTypeidx / lookahead_changed.
        qmc = self.aw.qmc
        return {
            'replayType': int(getattr(qmc, 'replayType', 0)),
            'replayDropType': int(getattr(qmc, 'replayDropType', 0)),
            'lookahead': int(getattr(qmc, 'ramp_lookahead', 0)),
        }

    def _set_replay(self, payload:dict[str, Any]) -> None:
        if str(payload.get('action', '')) != 'set':
            return
        qmc = self.aw.qmc
        if 'replayType' in payload:
            try:
                rt = int(payload['replayType'])
            except (TypeError, ValueError):
                _log.warning('APIBridge: replay set replayType non-integer %r', payload.get('replayType'))
                return
            if not 0 <= rt <= 4:
                _log.warning('APIBridge: replay set replayType out of range %r', rt)
                return
            qmc.replayType = rt
        if 'replayDropType' in payload:
            try:
                rdt = int(payload['replayDropType'])
            except (TypeError, ValueError):
                _log.warning('APIBridge: replay set replayDropType non-integer %r',
                             payload.get('replayDropType'))
                return
            if not 0 <= rdt <= 2:
                _log.warning('APIBridge: replay set replayDropType out of range %r', rdt)
                return
            qmc.replayDropType = rdt
        if 'lookahead' in payload:
            try:
                la = int(payload['lookahead'])
            except (TypeError, ValueError):
                _log.warning('APIBridge: replay set lookahead non-integer %r', payload.get('lookahead'))
                return
            if not 0 <= la <= 999:
                _log.warning('APIBridge: replay set lookahead out of range %r', la)
                return
            qmc.ramp_lookahead = la
        self._push_snapshot()

    def _event_config(self) -> dict[str, Any]:
        # the 4 custom-event button type names (Artisan's qmc.etypes[0..3]; etypes[4] is the '--' sentinel)
        return {'types': [str(t) for t in list(self.aw.qmc.etypes)[:4]]}

    def _set_event_config(self, payload:dict[str, Any]) -> None:
        if str(payload.get('action', '')) != 'set':
            return
        if not _abe.apply_events_layout_set(self.aw, payload):
            return
        self._push_snapshot()  # echo the change back to clients

    def _set_batch(self, payload:dict[str, Any]) -> None:
        # toggles Artisan's own auto-increment batch-counter system (qmc.batchcounter == -1 is
        # "inactive"; >= 0 is "active" and qmc.incBatchCounter() - already wired to DROP - bumps it).
        # The bridge adds no new increment logic; it only flips the on/off switch.
        if str(payload.get('action', '')) != 'set':
            return
        active = payload.get('active')
        if not isinstance(active, bool):
            _log.warning('APIBridge: batch set needs a boolean "active", got %r', active)
            return
        qmc = self.aw.qmc
        if active and qmc.batchcounter < 0:
            qmc.batchcounter = 0  # start counting; first DROP after this becomes batch #1
        elif not active:
            qmc.batchcounter = -1
        self._push_snapshot()  # echo the new state back (properties.batch_active/batch_counter)

    @staticmethod
    def _flavors_block(qmc:Any) -> dict[str, Any]:
        # invariant (canvas.py): len(qmc.flavorlabels) == len(qmc.flavors) > 0
        return {'labels': [str(x) for x in qmc.flavorlabels], 'scores': [float(v) for v in qmc.flavors]}

    def _set_flavors(self, payload:dict[str, Any]) -> None:
        if str(payload.get('action', '')) != 'set':
            return
        scores = payload.get('scores')
        qmc = self.aw.qmc
        n = len(qmc.flavorlabels)
        if not isinstance(scores, list) or len(scores) != n:
            _log.warning('APIBridge: flavors set needs %d scores, got %r', n, scores)
            return
        try:
            clean = [float(v) for v in scores]
        except (TypeError, ValueError):
            _log.warning('APIBridge: flavors set received non-numeric scores')
            return
        # 0-10 scale (canvas.py setFlavorChartScore: overall-score/10)
        if any(not math.isfinite(v) or v < 0 or v > 10 for v in clean):
            _log.warning('APIBridge: flavors set scores must be finite numbers in [0,10]')
            return
        for i, v in enumerate(clean):
            qmc.flavors[i] = v
        self._push_snapshot()  # echo the change back (snapshot.flavors)

    @staticmethod
    def _phases_config(qmc:Any) -> dict[str, Any]:
        # roast-phase temperature thresholds (Drying/Maillard/Finishing boundaries, qmc.mode units)
        # + the auto-adjust-from-events flag (phases.py pushbuttonflag / events2phases).
        return {'values': [int(v) for v in qmc.phases], 'auto': bool(qmc.phasesbuttonflag)}

    def _set_phases(self, payload:dict[str, Any]) -> None:
        # mirrors phases.py updatephases(): write phases[0..3] + phasesbuttonflag, then a plain
        # redraw (recomputeAllDeltas=False) — phase boundaries don't affect RoR delta computation.
        if str(payload.get('action', '')) != 'set':
            return
        qmc = self.aw.qmc
        changed = False
        values = payload.get('values')
        if values is not None:
            if not isinstance(values, list) or len(values) != 4:
                _log.warning('APIBridge: phases set needs exactly 4 values, got %r', values)
                return
            try:
                clean_float = [float(v) for v in values]
            except (TypeError, ValueError):
                _log.warning('APIBridge: phases set received non-numeric values: %r', values)
                return
            # reject non-finite values (Infinity, NaN) before rounding
            if any(not math.isfinite(v) for v in clean_float):
                _log.warning('APIBridge: phases set values must be finite numbers')
                return
            clean = [int(round(v)) for v in clean_float]
            if any(a > b for a, b in zip(clean, clean[1:], strict=False)):
                _log.warning('APIBridge: phases set values must be non-decreasing, got %r', clean)
                return
            for i, v in enumerate(clean):
                qmc.phases[i] = v
            changed = True
        auto = payload.get('auto')
        if isinstance(auto, bool):
            qmc.phasesbuttonflag = auto
            changed = True
        if not changed:
            return
        qmc.redraw(recomputeAllDeltas=False)
        self._push_snapshot()  # echo the change back (snapshot.phases_config)

    @staticmethod
    def _curves_config(qmc:Any) -> dict[str, Any]:
        # RoR smoothing filter + delta span + optimal-smoothing + curve-visibility + ET<->BT swap
        # (curves.py CurvesDlg, "Rate of Rise" + "Input Filter" groups only — see plan scope note).
        # et_filter/bt_filter are the raw qmc values (odd ints); the UI shows (raw-1)/2 — that
        # conversion is a pure renderer-side helper (curves-utils.ts), the bridge stays engine-native.
        return {
            'et_filter': int(qmc.deltaETfilter), 'bt_filter': int(qmc.deltaBTfilter),
            'et_span': int(qmc.deltaETspan), 'bt_span': int(qmc.deltaBTspan),
            'optimal_smoothing': bool(qmc.optimalSmoothing),
            'show_et': bool(qmc.DeltaETflag), 'show_bt': bool(qmc.DeltaBTflag),
            'swap_et_bt': bool(qmc.swapETBT),
        }

    def _set_curves(self, payload:dict[str, Any]) -> None:
        # NOTE on redraw flags (verified per-field in curves.py): changeDeltaETfilter/BTfilter
        # (2410-2443) and changeDeltaETspan/BTspan (2333-2344) call plain
        # redraw_keep_view(recomputeAllDeltas=True) — no re-smooth/axis flags. Only
        # changeOptimalSmoothingFlag (2446-2448) adds re_smooth_foreground/background=True, and
        # only changeDeltaET/BT (2323-2329, 2362-2368, the show/hide toggle) forces the axis renew.
        # swapETBT (2488-2489) sets no redraw at all. changed_recompute alone (filter/span) still
        # needs *a* redraw (recomputeAllDeltas=True) even though it sets no extra flags.
        if str(payload.get('action', '')) != 'set':
            return
        qmc = self.aw.qmc
        changed_recompute = False
        changed_span = False
        changed_optimal = False
        changed_visibility = False
        changed = False  # aggregate: true if any qmc field was successfully written
        if 'et_filter' in payload:
            try:
                v = float(payload['et_filter'])
                if not math.isfinite(v):
                    _log.warning('APIBridge: curves set et_filter must be finite, got %r', payload['et_filter'])
                else:
                    qmc.deltaETfilter = max(1, min(81, int(round(v))))
                    changed_recompute = True
                    changed = True
            except (TypeError, ValueError):
                _log.warning('APIBridge: curves set received non-numeric et_filter: %r', payload['et_filter'])
        if 'bt_filter' in payload:
            try:
                v = float(payload['bt_filter'])
                if not math.isfinite(v):
                    _log.warning('APIBridge: curves set bt_filter must be finite, got %r', payload['bt_filter'])
                else:
                    qmc.deltaBTfilter = max(1, min(81, int(round(v))))
                    changed_recompute = True
                    changed = True
            except (TypeError, ValueError):
                _log.warning('APIBridge: curves set received non-numeric bt_filter: %r', payload['bt_filter'])
        if 'et_span' in payload:
            try:
                v = float(payload['et_span'])
                if not math.isfinite(v):
                    _log.warning('APIBridge: curves set et_span must be finite, got %r', payload['et_span'])
                else:
                    qmc.deltaETspan = max(0, min(30, int(round(v))))
                    changed_recompute = True
                    changed_span = True
                    changed = True
            except (TypeError, ValueError):
                _log.warning('APIBridge: curves set received non-numeric et_span: %r', payload['et_span'])
        if 'bt_span' in payload:
            try:
                v = float(payload['bt_span'])
                if not math.isfinite(v):
                    _log.warning('APIBridge: curves set bt_span must be finite, got %r', payload['bt_span'])
                else:
                    qmc.deltaBTspan = max(0, min(30, int(round(v))))
                    changed_recompute = True
                    changed_span = True
                    changed = True
            except (TypeError, ValueError):
                _log.warning('APIBridge: curves set received non-numeric bt_span: %r', payload['bt_span'])
        if isinstance(payload.get('optimal_smoothing'), bool):
            qmc.optimalSmoothing = payload['optimal_smoothing']
            changed_recompute = True
            changed_optimal = True
            changed = True
        if isinstance(payload.get('show_et'), bool):
            qmc.DeltaETflag = payload['show_et']
            changed_recompute = True
            changed_visibility = True
            changed = True
        if isinstance(payload.get('show_bt'), bool):
            qmc.DeltaBTflag = payload['show_bt']
            changed_recompute = True
            changed_visibility = True
            changed = True
        if isinstance(payload.get('swap_et_bt'), bool):
            qmc.swapETBT = payload['swap_et_bt']  # curves.py changeSwapETBT: no redraw needed
            changed = True
        if changed_span:
            qmc.updateDeltaSamples()  # recompute deltaETsamples/deltaBTsamples from the new span
        if changed_recompute:
            qmc.redraw_keep_view(recomputeAllDeltas=True,
                                  re_smooth_foreground=changed_optimal,
                                  re_smooth_background=changed_optimal,
                                  forceRenewAxis=changed_visibility)
        if changed:
            self._push_snapshot()  # echo the change back (snapshot.curves_config)

    @staticmethod
    def _axes_config(qmc:Any) -> dict[str, Any]:
        # graph axis window (axis.py WindowsDlg, temp/RoR limits + time-axis lock only — see plan
        # scope note). locktimex=True means the time axis stays fixed at locktimex_start/end instead
        # of being recomputed from the profile on load/redraw.
        return {
            'temp_max': int(qmc.ylimit), 'temp_min': int(qmc.ylimit_min),
            'ror_max': int(qmc.zlimit), 'ror_min': int(qmc.zlimit_min),
            'time_locked': bool(qmc.locktimex),
            'time_start_s': float(qmc.locktimex_start), 'time_end_s': float(qmc.locktimex_end),
        }

    def _comm_config(self) -> dict[str, Any]:
        # minimal common connection parameters per comm protocol (ports.py comportDlg /
        # main.py setcommport() — per-channel register/topic/node tables are explicitly out of
        # scope, see plan scope note). mqtt.password is write-only: never echoed here.
        aw = self.aw
        return {
            'serial': {
                'comport': str(aw.ser.comport), 'baudrate': int(aw.ser.baudrate),
                'bytesize': int(aw.ser.bytesize), 'parity': str(aw.ser.parity),
                'stopbits': aw.ser.stopbits, 'timeout': aw.ser.timeout,
            },
            'modbus': {
                'type': int(aw.modbus.type), 'host': str(aw.modbus.host), 'port': int(aw.modbus.port),
                'comport': str(aw.modbus.comport), 'baudrate': int(aw.modbus.baudrate),
            },
            's7': {
                'host': str(aw.s7.host), 'port': int(aw.s7.port),
                'rack': int(aw.s7.rack), 'slot': int(aw.s7.slot),
            },
            'mqtt': {
                'host': str(aw.mqtt.host), 'port': int(aw.mqtt.port),
                'user': str(aw.mqtt.user), 'topic': str(aw.mqtt.topic),
            },
            'ws': {
                'host': str(aw.ws.host), 'port': int(aw.ws.port),
                'path': str(aw.ws.path), 'machineID': int(aw.ws.machineID),
            },
        }

    @staticmethod
    def _extra_devices(qmc:Any) -> list[dict[str, Any]]:
        # read-only multi-channel telemetry: name/color/current-value per configured extra
        # channel (canvas.py qmc.extradevices/extraname1-2/extradevicecolor1-2/extratemp1-2).
        # Creating/reassigning an extra channel is out of scope (see plan scope note).
        def last(seq:list[float]) -> float|None:
            return seq[-1] if seq else None
        n = len(qmc.extradevices)
        out:list[dict[str, Any]] = []
        for i in range(n):
            out.append({
                'name1': str(qmc.extraname1[i]) if i < len(qmc.extraname1) else '',
                'name2': str(qmc.extraname2[i]) if i < len(qmc.extraname2) else '',
                'color1': str(qmc.extradevicecolor1[i]) if i < len(qmc.extradevicecolor1) else '',
                'color2': str(qmc.extradevicecolor2[i]) if i < len(qmc.extradevicecolor2) else '',
                't1': last(qmc.extratemp1[i]) if i < len(qmc.extratemp1) else None,
                't2': last(qmc.extratemp2[i]) if i < len(qmc.extratemp2) else None,
            })
        return out

    @staticmethod
    def _scale_state(aw:Any) -> dict[str, Any]:
        # read-only weight-scale telemetry (scale.py ScaleManager's already-public getters).
        # Pairing a physical scale (BLE scan/connect) is out of scope (see plan scope note).
        mgr = aw.scale_manager

        def one(connected_fn:str, id_fn:str, weight_fn:str) -> dict[str, Any]:
            scale_id = getattr(mgr, id_fn)()
            return {
                'connected': bool(getattr(mgr, connected_fn)()),
                'id': scale_id,
                'name': aw.get_custom_scale_name(scale_id) if scale_id else None,
                'weight_g': getattr(mgr, weight_fn)(),
            }
        return {
            'scale1': one('is_scale1_connected', 'get_scale1_id', 'get_scale1_last_weight'),
            'scale2': one('is_scale2_connected', 'get_scale2_id', 'get_scale2_last_weight'),
        }

    @staticmethod
    def _machines_root() -> str:
        # the real Machines directory Artisan ships (main.py populateMachineMenu ->
        # populateListMenu('Machines', '.aset', ...)); a method (not a module constant) so tests
        # can monkeypatch it to a temp directory instead of walking the real ~200-entry tree.
        import os as _os
        return _os.path.join(_os.path.dirname(_os.path.dirname(__file__)), 'includes', 'Machines')

    def _machine_presets(self) -> list[dict[str, str]]:
        # read-only: enumerate the .aset preset files Artisan ships, mirroring the menu
        # population's os.walk (main.py:5842-5853). See _apply_machine() for applying one of
        # these presets via the verified aw.loadSettings() loader (not the interactive wizard).
        root = self._machines_root()
        out:list[dict[str, str]] = []
        if not os.path.isdir(root):
            return out
        for manufacturer in sorted(os.listdir(root)):
            manufacturer_dir = os.path.join(root, manufacturer)
            if not os.path.isdir(manufacturer_dir):
                continue
            for fname in sorted(os.listdir(manufacturer_dir)):
                if fname.endswith('.aset'):
                    out.append({
                        'manufacturer': manufacturer,
                        'model': fname[:-len('.aset')],
                        'path': os.path.join(manufacturer_dir, fname),
                    })
        return out

    def _push_machines(self) -> None:
        loop = self._loop
        if loop is None:
            return
        frame = {'type': 'machines', 'presets': self._machine_presets()}
        with suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._broadcast(frame), loop)

    def _machine(self, payload:dict[str, Any]) -> None:
        action = str(payload.get('action', ''))
        if action == 'list':
            self._push_machines()
        elif action == 'apply':
            self._apply_machine(payload)
        else:
            _log.warning('APIBridge: unsupported machine action %r (only "list"/"apply" exist)',
                         payload.get('action'))

    def _apply_machine(self, payload:dict[str, Any]) -> None:
        # Apply a shipped machine preset (.aset: device + comm + events + LCDs) via Artisan's
        # verified settings loader. Bypasses openMachineSettings' interactive modals (headless-unsafe).
        p = payload.get('path')
        path = p if isinstance(p, str) else ''
        if not path:
            return
        # trust boundary: the path must be a real preset file under the Machines root
        root = os.path.realpath(self._machines_root())
        target = os.path.realpath(path)
        if not (target == root or target.startswith(root + os.sep)) or not os.path.isfile(target):
            _log.warning('APIBridge: refusing machine apply for non-preset path %r', path)
            return
        if not target.lower().endswith('.aset'):
            _log.warning('APIBridge: refusing machine apply for non-.aset path %r', path)
            return
        # unsafe to reset device/comm/reset-workspace mid-roast (loadSettings resets + stops monitor)
        if bool(getattr(self.aw.qmc, 'flagon', False)):
            _log.warning('APIBridge: refusing machine apply while sampling is active')
            return
        self.aw.loadSettings(fn=target, remember=False, machine=True, reload=False)

    def _set_comm(self, payload:dict[str, Any]) -> None:
        # bridge-added safety net: Artisan's own comm-port dialog has NO mid-roast gate anywhere
        # (verified: grep -c flagon on ports.py/comm.py/wsport.py = 0) — this refusal is bridge
        # policy, not mirrored GPL behavior. Mirrors main.py setcommport()'s per-protocol field
        # writes + its universal follow-up (qmc.intChannel.cache_clear(); qmc.clearLCDs()).
        if str(payload.get('action', '')) != 'set':
            return
        qmc = self.aw.qmc
        if bool(getattr(qmc, 'flagon', False)):
            _log.warning('APIBridge: refusing comm config change while monitoring is active')
            return
        protocol = str(payload.get('protocol', ''))
        target = {'serial': self.aw.ser, 'modbus': self.aw.modbus, 's7': self.aw.s7,
                   'mqtt': self.aw.mqtt, 'ws': self.aw.ws}.get(protocol)
        if target is None:
            _log.warning('APIBridge: comm set unknown protocol %r', protocol)
            return

        def set_str(field:str) -> bool:
            if field not in payload:
                return False
            setattr(target, field, str(payload[field]))
            return True

        def set_int(field:str) -> bool:
            if field not in payload:
                return False
            try:
                v = float(payload[field])
            except (TypeError, ValueError):
                _log.warning('APIBridge: comm set %s.%s received non-numeric value', protocol, field)
                return False
            if not math.isfinite(v):
                _log.warning('APIBridge: comm set %s.%s must be finite', protocol, field)
                return False
            setattr(target, field, int(round(v)))
            return True

        def set_float(field:str) -> bool:
            if field not in payload:
                return False
            try:
                v = float(payload[field])
            except (TypeError, ValueError):
                _log.warning('APIBridge: comm set %s.%s received non-numeric value', protocol, field)
                return False
            if not math.isfinite(v):
                _log.warning('APIBridge: comm set %s.%s must be finite', protocol, field)
                return False
            setattr(target, field, v)
            return True

        changed = False
        if protocol == 'serial':
            changed |= set_str('comport')
            changed |= set_int('baudrate')
            changed |= set_int('bytesize')
            changed |= set_str('parity')
            changed |= set_int('stopbits')
            changed |= set_float('timeout')
        elif protocol == 'modbus':
            changed |= set_int('type')
            changed |= set_str('host')
            changed |= set_int('port')
            changed |= set_str('comport')
            changed |= set_int('baudrate')
        elif protocol == 's7':
            changed |= set_str('host')
            changed |= set_int('port')
            changed |= set_int('rack')
            changed |= set_int('slot')
        elif protocol == 'mqtt':
            changed |= set_str('host')
            changed |= set_int('port')
            changed |= set_str('user')
            changed |= set_str('password')  # write-only; never read back, see _comm_config
            changed |= set_str('topic')
        elif protocol == 'ws':
            changed |= set_str('host')
            changed |= set_int('port')
            changed |= set_str('path')
            changed |= set_int('machineID')
        if not changed:
            return
        qmc.intChannel.cache_clear()
        qmc.clearLCDs()
        self._push_snapshot()  # echo the change back (snapshot.comm_config)

    def _wheel_config(self) -> dict[str, Any]:
        # Wheel Graph (artisanlib/wheels.py WheelDlg) — a generic hierarchical multi-ring polar-bar
        # diagram (e.g. the SCA flavor wheel), unrelated to roast telemetry. Reuses aw.getWheelGraph()
        # verbatim (main.py:26764) — already the exact wire shape, no new mapping invented.
        return dict(self.aw.getWheelGraph())

    def _set_wheel(self, payload:dict[str, Any]) -> None:
        action = str(payload.get('action', ''))
        if action == 'set':
            wheel = payload.get('wheel')
            if not isinstance(wheel, dict) or not self._wheel_valid(wheel):
                _log.warning('APIBridge: wheel set rejected invalid structure')
                self._push_wheel_result('set', False, '')
                return
            qmc = self.aw.qmc
            n = len(wheel['wheelnames'])
            # Truncate per-ring scalar lists to the ring count. Artisan's own shipped default
            # (canvas.py:2255-2260) has wheeltextsize=[10,10,10,10] for a 3-ring demo — len>=n is
            # accepted by _wheel_valid; we keep only the first n on write so qmc stays consistent.
            qmc.wheelnames = wheel['wheelnames']
            qmc.segmentlengths = wheel['segmentlengths']
            qmc.segmentsalpha = wheel['segmentsalpha']
            qmc.wradii = list(wheel['wradii'][:n])
            qmc.startangle = list(wheel['startangle'][:n])
            qmc.projection = list(wheel['projection'][:n])
            qmc.wheeltextsize = list(wheel['wheeltextsize'][:n])
            qmc.wheelcolor = wheel['wheelcolor']
            qmc.wheellabelparent = wheel['wheelparent']  # wire name 'wheelparent' -> qmc attr wheellabelparent
            qmc.wheeledge = wheel['wheeledge']
            qmc.wheellinewidth = wheel['wheellinewidth']
            qmc.wheellinecolor = wheel['wheellinecolor']
            qmc.wheeltextcolor = wheel['wheeltextcolor']
            qmc.wheelaspect = wheel['wheelaspect']
            self._push_wheel_result('set', True, '')
            self._push_snapshot()  # echo the change back (snapshot.wheel_config)
        elif action == 'load':
            path = payload.get('path')
            if not isinstance(path, str) or not path:
                _log.warning('APIBridge: wheel load with no path')
                return
            # aw.loadWheel() (main.py:26783) swallows its own OSError/ValueError internally (logs +
            # sendmessage, never raises) so a missing/invalid file cannot be distinguished from
            # success by return value alone; a pre-flight existence check is the honest signal we
            # can give the client without changing GPL behavior.
            ok = os.path.exists(path)
            if ok:
                self.aw.loadWheel(path)
                self._push_snapshot()  # echo the loaded wheel back (snapshot.wheel_config)
            self._push_wheel_result('load', ok, path)
        elif action == 'save':
            path = payload.get('path')
            if not isinstance(path, str) or not path:
                _log.warning('APIBridge: wheel save with no path')
                return
            ok = False
            try:
                serialize(path, dict(self.aw.getWheelGraph()))
                ok = True
            except OSError as e:
                _log.exception(e)
            self._push_wheel_result('save', ok, path)
        else:
            _log.warning('APIBridge: unknown wheel action %r', action)

    @staticmethod
    def _wheel_valid(wheel:dict[str, Any]) -> bool:
        # all-or-nothing structural validation before any qmc.wheel* attribute is written.
        names = wheel.get('wheelnames')
        if not isinstance(names, list) or not names or \
                not all(isinstance(ring, list) and all(isinstance(s, str) for s in ring) for ring in names):
            return False
        n = len(names)
        for key in ('segmentlengths', 'segmentsalpha', 'wheelcolor', 'wheelparent'):
            field = wheel.get(key)
            if not isinstance(field, list) or len(field) != n:
                return False
            for ring_idx, ring in enumerate(field):
                if not isinstance(ring, list) or len(ring) != len(names[ring_idx]):
                    return False
                numeric_ok = key not in ('segmentlengths', 'segmentsalpha') or \
                    all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in ring)
                color_ok = key != 'wheelcolor' or all(isinstance(v, str) and v for v in ring)
                parent_ok = key != 'wheelparent' or all(isinstance(v, int) and not isinstance(v, bool) for v in ring)
                if not (numeric_ok and color_ok and parent_ok):
                    return False
        # Per-ring scalar lists: accept len >= n (Artisan's shipped default has a spare
        # wheeltextsize slot — canvas.py:2260). Callers truncate to n on write.
        for key in ('wradii', 'startangle'):
            field = wheel.get(key)
            if not isinstance(field, list) or len(field) < n or \
                    not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                            for v in field[:n]):
                return False
        for key in ('projection', 'wheeltextsize'):
            field = wheel.get(key)
            if not isinstance(field, list) or len(field) < n or \
                    not all(isinstance(v, int) and not isinstance(v, bool) for v in field[:n]):
                return False
        for key in ('wheeledge', 'wheellinewidth', 'wheelaspect'):
            v = wheel.get(key)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
                return False
        for key in ('wheellinecolor', 'wheeltextcolor'):
            v = wheel.get(key)
            if not isinstance(v, str) or not v:
                return False
        return True

    def _push_wheel_result(self, action:str, ok:bool, path:str) -> None:
        loop = self._loop
        if loop is None:
            return
        frame = {'type': 'wheel_result', 'action': action, 'ok': ok, 'path': path}
        with suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._broadcast(frame), loop)

    def _set_axes(self, payload:dict[str, Any]) -> None:
        if str(payload.get('action', '')) != 'set':
            return
        qmc = self.aw.qmc
        changed = False
        temp_max, temp_min = payload.get('temp_max'), payload.get('temp_min')
        if temp_max is not None and temp_min is not None:
            try:
                temp_max_f = float(temp_max)
                temp_min_f = float(temp_min)
            except (TypeError, ValueError):
                _log.warning('APIBridge: axes set received non-numeric temp_max/temp_min')
            else:
                if not math.isfinite(temp_max_f) or not math.isfinite(temp_min_f):
                    _log.warning('APIBridge: axes set temp_max/temp_min must be finite, got %r/%r',
                                 temp_max, temp_min)
                else:
                    temp_max_i = int(round(temp_max_f))
                    temp_min_i = int(round(temp_min_f))
                    if temp_max_i > temp_min_i:
                        lo, hi = int(qmc.ylimit_min_max), int(qmc.ylimit_max)
                        qmc.ylimit = max(lo, min(hi, temp_max_i))
                        qmc.ylimit_min = max(lo, min(hi, temp_min_i))
                        changed = True
                    else:
                        _log.warning('APIBridge: axes set needs temp_max > temp_min, got %r/%r',
                                     temp_max_i, temp_min_i)
        ror_max, ror_min = payload.get('ror_max'), payload.get('ror_min')
        if ror_max is not None and ror_min is not None:
            try:
                ror_max_f = float(ror_max)
                ror_min_f = float(ror_min)
            except (TypeError, ValueError):
                _log.warning('APIBridge: axes set received non-numeric ror_max/ror_min')
            else:
                if not math.isfinite(ror_max_f) or not math.isfinite(ror_min_f):
                    _log.warning('APIBridge: axes set ror_max/ror_min must be finite, got %r/%r',
                                 ror_max, ror_min)
                else:
                    ror_max_i = int(round(ror_max_f))
                    ror_min_i = int(round(ror_min_f))
                    if ror_max_i > ror_min_i:
                        lo, hi = int(qmc.zlimit_min_max), int(qmc.zlimit_max)
                        qmc.zlimit = max(lo, min(hi, ror_max_i))
                        qmc.zlimit_min = max(lo, min(hi, ror_min_i))
                        changed = True
                    else:
                        _log.warning('APIBridge: axes set needs ror_max > ror_min, got %r/%r',
                                     ror_max_i, ror_min_i)
        if isinstance(payload.get('time_locked'), bool):
            qmc.locktimex = payload['time_locked']
            changed = True
        start, end = payload.get('time_start_s'), payload.get('time_end_s')
        if start is not None and end is not None:
            try:
                start_f = float(start)
                end_f = float(end)
            except (TypeError, ValueError):
                _log.warning('APIBridge: axes set received non-numeric time_start_s/time_end_s')
            else:
                if not math.isfinite(start_f) or not math.isfinite(end_f):
                    _log.warning('APIBridge: axes set time_start_s/time_end_s must be finite, got %r/%r',
                                 start, end)
                elif end_f > start_f:
                    qmc.locktimex_start, qmc.locktimex_end = start_f, end_f
                    changed = True
                else:
                    _log.warning('APIBridge: axes set needs time_end_s > time_start_s, got %r/%r',
                                 start_f, end_f)
        if not changed:
            return
        qmc.redraw(recomputeAllDeltas=False)
        self._push_snapshot()  # echo the change back (snapshot.axes_config)

    def _analyze(self, payload:dict[str, Any]) -> None:
        # bridge-added: mirrors analysisfitCurves' own precondition checks (main.py:27500 CHARGE
        # required, main.py:27504 DROP required, main.py:27595/27601 background data + CHARGE/DROP
        # required for the 'bkgnd' fit) so the client gets an explicit ok=False instead of a stale
        # or empty analysisresultsstr from a silently-skipped fit.
        if str(payload.get('action', '')) != 'fit':
            return
        type_map = {'ln': 0, 'quadratic': 2, 'cubic': 3, 'bkgnd': 4}
        fit_type = str(payload.get('type', ''))
        exp = type_map.get(fit_type)
        if exp is None:
            _log.warning('APIBridge: analyze fit unknown type %r', fit_type)
            return
        qmc = self.aw.qmc
        if not (qmc.timeindex[0] > -1 and qmc.timeindex[6]):
            self._push_analyze_result(False, '')
            return
        if exp == 4 and not (qmc.background and qmc.timeindexB[0] > -1 and qmc.timeindexB[6]):
            self._push_analyze_result(False, '')
            return
        self.aw.analysisfitCurves(exp)
        self._push_analyze_result(True, str(getattr(qmc, 'analysisresultsstr', '') or ''))

    def _push_analyze_result(self, ok:bool, result:str) -> None:
        loop = self._loop
        if loop is None:
            return
        frame = {'type': 'analyze_result', 'ok': ok, 'result': result}
        with suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._broadcast(frame), loop)

    def _transform(self, payload:dict[str, Any]) -> None:
        # Profile Transposer (artisanlib/transposer.py). Unlike comm{set}/device{set}, the real
        # GPL transform() menu action (main.py:27987-27990) has NO monitoring gate anywhere in its
        # code path -- verified, not an oversight -- so this deliberately does not add one either.
        if str(payload.get('action', '')) != 'apply':
            return
        qmc = self.aw.qmc
        mapping_mode = payload.get('mapping_mode')
        if mapping_mode is not None:
            try:
                mm = int(mapping_mode)
            except (TypeError, ValueError):
                _log.warning('APIBridge: transform apply non-numeric mapping_mode: %r', mapping_mode)
                return
            if mm not in (0, 1, 2):
                _log.warning('APIBridge: transform apply mapping_mode out of range: %r', mm)
                return
            qmc.transMappingMode = mm

        from artisanlib.transposer import profileTransformatorDlg
        from artisanlib.util import stringfromseconds

        # constructed but never shown (.show()/.exec() never called) -- building the dialog's
        # widgets runs no nested event loop and cannot stall the GUI thread
        dlg = profileTransformatorDlg(self.aw, self.aw)
        try:
            target_times = payload.get('target_times')  # [DRY, FCs, SCs, DROP] seconds or null
            if isinstance(target_times, list) and dlg.time_target_widgets is not None:
                for widget, value in zip(dlg.time_target_widgets, target_times, strict=False):
                    if widget is None or value is None:
                        continue
                    try:
                        v = float(value)
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(v):
                        widget.setText(stringfromseconds(v))

            target_temps = payload.get('target_temps')  # [CHARGE, DRY, FCs, SCs, DROP] or null
            if isinstance(target_temps, list) and dlg.temp_target_widgets is not None:
                for widget, value in zip(dlg.temp_target_widgets, target_temps, strict=False):
                    if widget is None or value is None:
                        continue
                    try:
                        v = float(value)
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(v):
                        widget.setText(f'{v:.2f}')

            dlg.apply() # re-reads target_times/target_temps from the widgets just filled
        finally:
            dlg.deleteLater()

        self._push_snapshot()  # echo the transformed profile back (timex/bt/et already in snapshot)

    async def _ws_handler(self, request:'Request') -> 'web.StreamResponse':
        if not self._auth_ok(request):
            return web.Response(status=403, text='forbidden')
        ws:web.WebSocketResponse = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self._clients.add(ws)
        with suppress(Exception):
            await ws.send_json(self._hello())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    payload = self._parse_command(msg.data)
                    if payload is not None:
                        self.commandSignal.emit(payload) # -> GUI thread (queued)
                        with suppress(Exception):
                            await ws.send_json({'type': 'ack', 'cmd': payload.get('cmd')})
                elif msg.type == WSMsgType.ERROR:
                    _log.error('APIBridge websocket error: %s', ws.exception())
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)
        finally:
            self._clients.discard(ws)
        return ws

    @staticmethod
    def _parse_command(data:str) -> dict[str, Any]|None:
        # parse one text frame; return the payload only if it is a known command
        try:
            payload = json.loads(data)
        except (ValueError, TypeError):
            return None
        if isinstance(payload, dict) and payload.get('cmd') in _COMMANDS:
            return payload
        return None

    async def _broadcast(self, data:dict[str, Any]) -> None:
        dead = []
        for ws in list(self._clients):
            try:
                await ws.send_json(data)
            except Exception: # pylint: disable=broad-except
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    # --- telemetry (collected on the GUI thread) --------------------------------------------------

    @staticmethod
    def _last(seq:list[Any]) -> float|None:
        return seq[-1] if seq else None

    @staticmethod
    def _phases(qmc:Any) -> dict[str, float|None]:
        # live three-phase breakdown as % of the CHARGE->end window, derived from milestone times.
        # timeindex = [CHARGE, DRYend, FCs, FCe, SCs, SCe, DROP, COOL]; 0 means "not set".
        # end = DROP time once dropped (percentages then freeze), else "now".
        ti = qmc.timeindex
        tx = qmc.timex
        charge_i = ti[0]
        empty = {'tp': None, 'dry': 0.0, 'mai': 0.0, 'dev': 0.0}
        if charge_i < 0 or charge_i >= len(tx):
            return empty
        t_charge = tx[charge_i]
        t_now = tx[-1] if tx else t_charge

        def at(slot:int) -> float|None:
            idx = ti[slot]
            return tx[idx] if 0 < idx < len(tx) else None

        t_dryend, t_fcs, t_drop = at(1), at(2), at(6)
        end = t_drop if t_drop is not None else t_now
        total = end - t_charge
        if total <= 0:
            return empty
        dry = (t_dryend if t_dryend is not None else end) - t_charge
        if t_dryend is not None:
            mai = (t_fcs if t_fcs is not None else end) - t_dryend
        else:
            mai = 0.0
        dev = (end - t_fcs) if t_fcs is not None else 0.0
        tp_i = getattr(qmc, 'TPalarmtimeindex', None)
        tp = tx[tp_i] if (tp_i is not None and 0 <= tp_i < len(tx)) else None
        return {'tp': tp,
                'dry': round(dry * 100.0 / total, 1),
                'mai': round(mai * 100.0 / total, 1),
                'dev': round(dev * 100.0 / total, 1)}

    @staticmethod
    def _events(qmc:Any) -> list[dict[str, Any]]:
        # special events serialized as clean records (time, type, value, description)
        tx = qmc.timex
        idxs = qmc.specialevents
        types = qmc.specialeventstype
        values = qmc.specialeventsvalue
        strings = qmc.specialeventsStrings
        out:list[dict[str, Any]] = []
        for i, ix in enumerate(idxs):
            out.append({
                't': tx[ix] if 0 <= ix < len(tx) else None,
                'type': types[i] if i < len(types) else None,
                'value': values[i] if i < len(values) else None,
                'description': strings[i] if i < len(strings) else '',
            })
        return out

    @staticmethod
    def _background_events(qmc:Any) -> list[dict[str, Any]]:
        # background event records, mirroring _events() but indexed into the background time
        # array (timeB); read-only serialization of qmc.backgroundEvents/Etypes/Evalues/EStrings.
        timeB = qmc.timeB
        idxs = qmc.backgroundEvents
        types = qmc.backgroundEtypes
        values = qmc.backgroundEvalues
        strings = qmc.backgroundEStrings
        out:list[dict[str, Any]] = []
        for i, ix in enumerate(idxs):
            out.append({
                't': timeB[ix] if 0 <= ix < len(timeB) else None,
                'type': types[i] if i < len(types) else None,
                'value': values[i] if i < len(values) else None,
                'description': strings[i] if i < len(strings) else '',
            })
        return out

    @staticmethod
    def _pid_state(aw:Any) -> dict[str, Any]:
        # live PID controller state: active flag, current SV, software-PID duty output %, gains,
        # and whether a ramp/soak pattern is engaged. All fields are plain JSON scalars or null.
        pidcontrol = getattr(aw, 'pidcontrol', None)
        if pidcontrol is None:
            return {'active': False, 'sv': None, 'output': None,
                    'kp': None, 'ki': None, 'kd': None, 'rampsoak': False}
        output = None
        pid = getattr(getattr(aw, 'qmc', None), 'pid', None)
        if pid is not None:
            try:
                output = pid.getDuty() # software PID duty %, or None if inactive / hardware PID
            except Exception: # pylint: disable=broad-except
                output = None
        sv = getattr(pidcontrol, 'sv', None)
        return {
            'active': bool(getattr(pidcontrol, 'pidActive', False)),
            'sv': (sv if (sv is None or math.isfinite(sv)) else None),
            'output': output,
            'kp': getattr(pidcontrol, 'pidKp', None),
            'ki': getattr(pidcontrol, 'pidKi', None),
            'kd': getattr(pidcontrol, 'pidKd', None),
            'rampsoak': bool(getattr(pidcontrol, 'ramp_soak_engaged', 0)),
        }

    @staticmethod
    def _alarms(qmc:Any) -> list[dict[str, Any]]:
        # the alarm table serialized as clean records; parallel qmc arrays (see alarms.py).
        flags = list(qmc.alarmflag)
        n = len(flags)

        def col(name:str, default:Any) -> list[Any]:
            seq = getattr(qmc, name, [])
            seq = list(seq) if isinstance(seq, (list, tuple)) else []
            return [seq[i] if i < len(seq) else default for i in range(n)]

        guard = col('alarmguard', -1)
        negguard = col('alarmnegguard', -1)
        times = col('alarmtime', 0)
        offset = col('alarmoffset', 0)
        source = col('alarmsource', 0)
        cond = col('alarmcond', 0)
        temp = col('alarmtemperature', 0.0)
        action = col('alarmaction', -1)
        beep = col('alarmbeep', 0)
        strings = col('alarmstrings', '')
        out:list[dict[str, Any]] = []
        for i in range(n):
            out.append({
                'enabled': bool(flags[i]),
                'guard': int(guard[i]), 'negguard': int(negguard[i]),
                'time': int(times[i]), 'offset': int(offset[i]),
                'source': int(source[i]), 'cond': int(cond[i]),
                'temperature': float(temp[i]), 'action': int(action[i]),
                'beep': bool(beep[i]), 'description': str(strings[i]),
            })
        return out

    @staticmethod
    def _energy_summary(qmc:Any) -> dict[str, float|str|None]:
        # read-only energy/CO2 rollup from Artisan's own model (canvas.calcEnergyuse); we do not
        # re-implement the energy calculation. Values are BTU / grams CO2; the client formats/units.
        empty:dict[str, float|str|None] = {'btu_batch': None, 'co2_batch': None,
                                           'co2_per_green_kg': None, 'energy_unit': 'BTU'}
        try:
            metrics, _ = qmc.calcEnergyuse()
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)
            return empty

        def g(key:str) -> float|None:
            v = metrics.get(key)
            return float(v) if isinstance(v, (int, float)) else None
        return {'btu_batch': g('BTU_batch'), 'co2_batch': g('CO2_batch'),
                'co2_per_green_kg': g('CO2_batch_per_green_kg'), 'energy_unit': 'BTU'}

    @staticmethod
    def _properties_block(qmc:Any) -> dict[str, Any]:
        # compact, documented roast-metadata block mapped 1:1 to existing qmc attributes.
        # weight/volume are (in, out, unit); density[0] is g/l (see canvas.py comments).
        weight = qmc.weight
        volume = qmc.volume
        return {
            'title': str(qmc.title),
            'beans': str(qmc.beans),
            'weight_in': float(weight[0]), 'weight_out': float(weight[1]), 'weight_unit': str(weight[2]),
            'volume_in': float(volume[0]), 'volume_out': float(volume[1]), 'volume_unit': str(volume[2]),
            'density': float(qmc.density[0]),
            'density_roasted': float(qmc.density_roasted[0]),
            'moisture_greens': float(qmc.moisture_greens),
            'moisture_roasted': float(qmc.moisture_roasted),
            'whole_color': float(qmc.whole_color),
            'ground_color': float(qmc.ground_color),
            'color_system_idx': int(qmc.color_system_idx),
            'beansize_min': int(qmc.beansize_min),
            'beansize_max': int(qmc.beansize_max),
            'batch_prefix': str(qmc.roastbatchprefix),
            'batch_nr': int(qmc.roastbatchnr),
            'batch_pos': int(qmc.roastbatchpos),
            'batch_active': bool(qmc.batchcounter > -1),  # auto-increment system on/off
            'batch_counter': int(qmc.batchcounter),  # global running counter (increments on DROP)
            'roast_epoch': int(qmc.roastepoch),
            'roastertype': str(qmc.roastertype),
            'roastersize': float(qmc.roastersize),
            'ambient_temp': float(qmc.ambientTemp),
            'ambient_humidity': float(qmc.ambient_humidity),
            'ambient_pressure': float(qmc.ambient_pressure),
            'roasting_notes': str(qmc.roastingnotes),
            'cupping_notes': str(qmc.cuppingnotes),
            'energy': APIBridge._energy_summary(qmc),
        }

    def _snapshot(self) -> dict[str, Any]:
        qmc = self.aw.qmc
        return {
            'type': 'snapshot',
            'protocol': PROTOCOL_VERSION,
            'unit': qmc.mode,  # engine's native temperature unit ('C'/'F')
            'n': len(qmc.timex),
            'state': {'monitoring': bool(qmc.flagon), 'recording': bool(qmc.flagstart)},
            'timex': list(qmc.timex),
            'bt': list(qmc.temp2),
            'et': list(qmc.temp1),
            'ror_bt': list(qmc.delta2),
            'ror_et': list(qmc.delta1),
            'timeindex': list(qmc.timeindex),
            'events': self._events(qmc),
            'phases': self._phases(qmc),
            'background_loaded': getattr(qmc, 'backgroundprofile', None) is not None,
            'bg_timex': list(qmc.timeB),   # background reference curve (timeB/temp2B=BT/temp1B=ET)
            'bg_bt': list(qmc.temp2B),
            'bg_et': list(qmc.temp1B),
            'bg_events': self._background_events(qmc),
            'properties': self._properties_block(qmc),
            'pid': self._pid_state(self.aw),
            'event_config': self._event_config(),  # echoed here too so events{set} reflects via snapshot
            'events_layout': _abe.build_events_layout(self.aw),
            'slider_state': _abe.build_slider_state(self.aw),
            'flavors': self._flavors_block(qmc),
            'phases_config': self._phases_config(qmc),
            'curves_config': self._curves_config(qmc),
            'axes_config': self._axes_config(qmc),
            'comm_config': self._comm_config(),
            'extra_devices': self._extra_devices(qmc),
            'scale': self._scale_state(self.aw),
            'wheel_config': self._wheel_config(),
            'replay_config': self._replay_config(),
            'simulator': self._simulator_block(),
        }

    def _collect(self) -> dict[str, Any]:
        qmc = self.aw.qmc
        return {
            'type': 'telemetry',
            'n': len(qmc.timex),
            'state': {'monitoring': bool(qmc.flagon), 'recording': bool(qmc.flagstart)},
            't': self._last(qmc.timex),
            'et': self._last(qmc.temp1),
            'bt': self._last(qmc.temp2),
            'ror_et': self._last(qmc.delta1),
            'ror_bt': self._last(qmc.delta2),
            'timeindex': list(qmc.timeindex),
            'phases': self._phases(qmc),
            'events_count': len(qmc.specialevents),
            'background_loaded': getattr(qmc, 'backgroundprofile', None) is not None,
            'pid': self._pid_state(self.aw),
            'extra_devices': self._extra_devices(qmc),
            'scale': self._scale_state(self.aw),
            'simulator': self._simulator_block(),
        }

    def _push_telemetry(self) -> None:
        loop = self._loop
        if loop is None or not self._clients: # benign fast-path read; broadcast runs on the loop
            return
        try:
            data = self._collect() # read the model on the GUI thread
            asyncio.run_coroutine_threadsafe(self._broadcast(data), loop)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)

    def _push_snapshot(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            data = self._snapshot() # read the model on the GUI thread
            asyncio.run_coroutine_threadsafe(self._broadcast(data), loop)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)

    @staticmethod
    def _profile_data(path:str) -> dict[str, Any]:
        # read-only: deserialize an .alog to a clean, documented JSON frame WITHOUT touching the
        # engine model. Lets a client load N past profiles for comparison as pure data.
        from artisanlib.util import decodeLocalStrict, deserialize
        profile = deserialize(path)
        timex:list[float] = list(profile.get('timex', []))
        et:list[float] = list(profile.get('temp1', []))   # Artisan temp1 == ET
        bt:list[float] = list(profile.get('temp2', []))   # Artisan temp2 == BT
        ti:list[int] = list(profile.get('timeindex', [-1, 0, 0, 0, 0, 0, 0, 0]))
        idxs = profile.get('specialevents', [])
        types = profile.get('specialeventstype', [])
        values = profile.get('specialeventsvalue', [])
        strings = profile.get('specialeventsStrings', [])
        events:list[dict[str, Any]] = []
        for i, ix in enumerate(idxs):
            events.append({
                't': timex[ix] if 0 <= ix < len(timex) else None,
                'type': types[i] if i < len(types) else None,
                'value': values[i] if i < len(values) else None,
                'description': strings[i] if i < len(strings) else '',
            })

        def num(v:Any) -> float|None:
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

        # roast-metadata subset (read-only, additive): same source keys ApplicationWindow writes
        # into a serialized .alog (see profileProductionData()/_properties_block() for the same
        # mapping against the live qmc model). Locale-encoded strings are decoded symmetrically to
        # how they are encodeLocalStrict()-ed on save; weight is a serialized [in, out, unit] list.
        weight = profile.get('weight')
        weight_in:float|None = None
        weight_out:float|None = None
        weight_unit = ''
        if isinstance(weight, (list, tuple)):
            if len(weight) > 0:
                weight_in = num(weight[0])
            if len(weight) > 1:
                weight_out = num(weight[1])
            if len(weight) > 2:
                weight_unit = decodeLocalStrict(weight[2], 'g')

        return {
            'type': 'profileData',
            'protocol': PROTOCOL_VERSION,
            'path': path,
            'title': str(profile.get('title') or ''),
            'mode': str(profile.get('mode') or ''),
            'n': len(timex),
            'timex': timex,
            'bt': bt,
            'et': et,
            'timeindex': (ti + [-1, 0, 0, 0, 0, 0, 0, 0])[:8],
            'events': events,
            'beans': decodeLocalStrict(profile.get('beans'), ''),
            'weight_in': weight_in,
            'weight_out': weight_out,
            'weight_unit': weight_unit,
            'batch_prefix': decodeLocalStrict(profile.get('roastbatchprefix'), ''),
            'batch_nr': int(profile.get('roastbatchnr') or 0),
            'roast_epoch': num(profile.get('roastepoch')),
            'whole_color': num(profile.get('whole_color')),
            'ground_color': num(profile.get('ground_color')),
            'roasting_notes': decodeLocalStrict(profile.get('roastingnotes'), ''),
        }

    @staticmethod
    def _recent_profiles(raw:Any) -> list[dict[str, str]]:
        # Artisan stores recent profile paths in QSettings('recentFileList'). Normalize (a one-element
        # list can come back as a bare str), cap, and reduce to clean {path, name} records.
        if isinstance(raw, str):
            files = [raw] if raw else []
        else:
            files = toStringList(raw)
        out:list[dict[str, str]] = []
        for p in files[:20]:
            name = p.replace('\\', '/').rsplit('/', 1)[-1]
            out.append({'path': p, 'name': name})
        return out

    def _push_recents(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            raw = QSettings().value('recentFileList')  # Artisan's own recent-files store
            frame = {'type': 'recents', 'files': self._recent_profiles(raw)}
            asyncio.run_coroutine_threadsafe(self._broadcast(frame), loop)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)

    def _push_io_result(self, action:str, fmt:str, ok:bool, path:str) -> None:
        loop = self._loop
        if loop is None:
            return
        frame = {'type': 'io_result', 'action': action, 'format': fmt, 'ok': ok, 'path': path}
        with suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._broadcast(frame), loop)

    def _push_report_result(self, action:str, fmt:str, ok:bool, path:str) -> None:
        loop = self._loop
        if loop is None:
            return
        frame = {'type': 'report_result', 'action': action, 'format': fmt, 'ok': ok, 'path': path}
        with suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._broadcast(frame), loop)

    def _push_alarms(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            data = {'type': 'alarms', 'protocol': PROTOCOL_VERSION,
                    'alarms': self._alarms(self.aw.qmc)} # read the model on the GUI thread
            asyncio.run_coroutine_threadsafe(self._broadcast(data), loop)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)

    def _push_profile_data(self, path:str) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            data = self._profile_data(path) # file read on the GUI thread; engine untouched
            asyncio.run_coroutine_threadsafe(self._broadcast(data), loop)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)

    # --- command dispatch (runs on the GUI thread via the queued signal) --------------------------

    @pyqtSlot(object)
    def _dispatch(self, payload:dict[str, Any]) -> None:
        cmd = payload.get('cmd')
        try:
            if cmd == 'ping':
                return
            if cmd == 'snapshot':
                self._push_snapshot()
                return
            if cmd == 'monitor':
                if bool(payload.get('on', True)) != bool(self.aw.qmc.flagon):
                    self.aw.qmc.toggleMonitorSignal.emit()
            elif cmd == 'record':
                if bool(payload.get('on', True)) != bool(self.aw.qmc.flagstart):
                    self.aw.qmc.toggleRecorderSignal.emit()
            elif cmd == 'mark':
                self._mark(str(payload.get('milestone', '')).lower())
            elif cmd == 'event':
                etype = int(payload.get('type', 4))
                value = float(payload.get('value', 0))
                if not 0 <= etype <= 4 or not math.isfinite(value):
                    _log.warning('APIBridge: invalid event type/value: %r/%r', etype, value)
                    return
                self.aw.qmc.EventRecordAction(
                    extraevent=None, eventtype=etype, eventvalue=value,
                    eventdescription=str(payload.get('description', ''))[:200])
            elif cmd == 'slider':
                n = int(payload.get('n', -1))
                value = float(payload.get('value', 0))
                if not 0 <= n <= 3 or not math.isfinite(value):
                    _log.warning('APIBridge: invalid slider index/value: %r/%r', n, value)
                    return
                self.aw.moveslider(n, value)
                self.aw.fireslideraction(n)
            elif cmd == 'pid':
                self._pid(payload)
            elif cmd == 'profile':
                self._profile(payload)
            elif cmd == 'config':
                self._config(payload)
            elif cmd == 'device':
                self._set_device(payload)
            elif cmd == 'sampling':
                self._set_sampling(payload)
            elif cmd == 'properties':
                self._properties(payload)
            elif cmd == 'alarms':
                self._alarms_cmd(payload)
            elif cmd == 'io':
                self._io(payload)
            elif cmd == 'report':
                self._report(payload)
            elif cmd == 'comm':
                self._set_comm(payload)
            elif cmd == 'machine':
                self._machine(payload)
            elif cmd == 'events':
                self._set_event_config(payload)
            elif cmd == 'automation':
                _abe.dispatch_automation(self.aw, self.aw.qmc, payload)
            elif cmd == 'extra_event':
                _abe.dispatch_extra_event_press(self.aw, payload)
            elif cmd == 'batch':
                self._set_batch(payload)
            elif cmd == 'flavors':
                self._set_flavors(payload)
            elif cmd == 'phases':
                self._set_phases(payload)
            elif cmd == 'curves':
                self._set_curves(payload)
            elif cmd == 'axes':
                self._set_axes(payload)
            elif cmd == 'analyze':
                self._analyze(payload)
            elif cmd == 'transform':
                self._transform(payload)
            elif cmd == 'wheel':
                self._set_wheel(payload)
            elif cmd == 'replay':
                self._set_replay(payload)
            elif cmd == 'simulator':
                self._simulator_cmd(payload)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)

    def _mark(self, milestone:str) -> None:
        qmc = self.aw.qmc
        table = {
            'charge': lambda: qmc.markChargeSignal.emit(False),
            'tp': lambda: qmc.markTPSignal.emit(), # noqa: PLW0108 # bare .emit trips mypy no-untyped-call
            'dry': lambda: qmc.markDRYSignal.emit(False),
            'fcs': lambda: qmc.markFCsSignal.emit(False),
            'fce': lambda: qmc.markFCeSignal.emit(False),
            'scs': lambda: qmc.markSCsSignal.emit(False),
            'sce': lambda: qmc.markSCeSignal.emit(False),
            'drop': lambda: qmc.markDropSignal.emit(False),
            'cool': lambda: qmc.markCoolSignal.emit(False),
        }
        fn = table.get(milestone)
        if fn is not None:
            fn()
        else:
            _log.warning('APIBridge: unknown milestone %r', milestone)

    @staticmethod
    def _pid_rampsoak(pidcontrol:Any, rs:dict[str, Any]) -> None:
        # write ramp/soak segments into the fixed 8-slot SV table (pidcontrol.svLen stays 8);
        # values are target SVs, ramps/soaks are seconds. Extra slots are zero-padded (inactive).
        values, ramps, soaks = rs.get('values'), rs.get('ramps'), rs.get('soaks')
        if not (isinstance(values, list) and isinstance(ramps, list) and isinstance(soaks, list)):
            return
        n = len(values)
        if n == 0 or n > 8 or len(ramps) != n or len(soaks) != n:
            return
        try:
            v = [float(x) for x in values]
            r = [int(x) for x in ramps]
            s = [int(x) for x in soaks]
        except (ValueError, TypeError):
            return
        if not all(math.isfinite(x) for x in v):
            return
        pad = 8 - n
        pidcontrol.svValues = v + [0.0]*pad
        pidcontrol.svRamps = r + [0]*pad
        pidcontrol.svSoaks = s + [0]*pad

    def _pid(self, payload:dict[str, Any]) -> None:
        pidcontrol = getattr(self.aw, 'pidcontrol', None)
        if pidcontrol is None:
            return
        # p-i-d tuning: apply only when all three gains are present and finite
        if all(k in payload for k in ('kp', 'ki', 'kd')):
            try:
                kp, ki, kd = float(payload['kp']), float(payload['ki']), float(payload['kd'])
            except (ValueError, TypeError):
                kp = ki = kd = math.nan
            if math.isfinite(kp) and math.isfinite(ki) and math.isfinite(kd):
                pidcontrol.setPID(kp, ki, kd)
        # ramp/soak segments
        rs = payload.get('rampsoak')
        if isinstance(rs, dict):
            self._pid_rampsoak(pidcontrol, rs)
        # setpoint (unchanged behaviour)
        if 'sv' in payload:
            try:
                sv = float(payload['sv'])
            except (ValueError, TypeError):
                sv = math.nan
            if math.isfinite(sv):
                pidcontrol.setSV(sv)
        # on/off (unchanged behaviour)
        if payload.get('on') is True:
            pidcontrol.pidOn()
        elif payload.get('on') is False:
            pidcontrol.pidOff()

    def _profile(self, payload:dict[str, Any]) -> None:
        action = str(payload.get('action', ''))
        p = payload.get('path')
        path = p if isinstance(p, str) else ''
        if action == 'save':
            target = path or getattr(self.aw, 'curFile', None)
            if not target:
                _log.warning('APIBridge: profile save with no path and no current file')
                return
            self.aw.fileSave(target)
        elif action == 'open':
            if not path:
                return
            self.aw.qmc.safesaveflag = False # suppress the modal "Save profile?" prompt (headless)
            self.aw.loadFile(path, quiet=True)
        elif action == 'loadBackground':
            if not path:
                return
            self.aw.loadBackgroundSignal.emit(path, True) # queued -> loads on the GUI thread
        elif action == 'loadBackgroundData':
            self._load_background_data(payload)
        elif action == 'clearBackground':
            self.aw.deleteBackground() # aw method (main.py); runs on the GUI thread (dispatch is queued there)
        elif action == 'read':
            if not path:
                return
            self._push_profile_data(path) # broadcast the deserialized arrays; no engine mutation
        else:
            _log.warning('APIBridge: unknown profile action %r', action)

    def _load_background_data(self, payload:dict[str, Any]) -> None:
        # Build an .alog from client-drawn arrays and load it as the engine background via the SAME
        # verified path action=='loadBackground' uses. temp1==ET, temp2==BT (Artisan convention).
        import os
        import tempfile
        from artisanlib.util import serialize

        def _floats(key:str) -> list[float] | None:
            raw = payload.get(key)
            if not isinstance(raw, list):
                return None
            out:list[float] = []
            for v in raw:
                try:
                    f = float(v)
                except (ValueError, TypeError):
                    return None
                if not math.isfinite(f):
                    return None
                out.append(f)
            return out

        timex = _floats('timex')
        bt = _floats('bt')
        et = _floats('et')
        if timex is None or bt is None or et is None:
            return
        n = len(timex)
        if n < 2 or n > 100000 or len(bt) != n or len(et) != n:
            return
        for i in range(1, n):
            if not timex[i] > timex[i - 1]:
                return
        ti_raw = payload.get('timeindex')
        if not isinstance(ti_raw, list) or len(ti_raw) != 8:
            return
        timeindex:list[int] = []
        for v in ti_raw:
            try:
                timeindex.append(int(v))
            except (ValueError, TypeError):
                return
        # reject out-of-range indices (-1 is Artisan's "no CHARGE" sentinel; 0..n-1 valid)
        for idx in timeindex:
            if idx < -1 or idx >= n:
                return
        mode = payload.get('mode')
        if mode not in ('C', 'F'):
            mode = self.aw.qmc.mode
        title = str(payload.get('title') or 'Designed target')
        profile:dict[str, Any] = {
            'title': title,
            'mode': mode,
            'timex': timex,
            'temp1': et,   # Artisan temp1 == ET
            'temp2': bt,   # Artisan temp2 == BT
            'timeindex': timeindex,
            'specialevents': [],
            'specialeventstype': [],
            'specialeventsvalue': [],
            'specialeventsStrings': [],
            'flavors': [0.0, 0.0],   # loadbackground() indexes [0] and [-1]; >=2 required
        }
        path = os.path.join(tempfile.gettempdir(), 'roaster-designer-bg.alog')
        serialize(path, profile)
        self.aw.loadBackgroundSignal.emit(path, True) # queued -> loads on the GUI thread

    def _config(self, payload:dict[str, Any]) -> None:
        if 'interval_ms' in payload:
            try:
                ms = int(payload['interval_ms'])
            except (ValueError, TypeError):
                return
            self._interval_ms = max(50, min(5000, ms)) # clamp to a sane range
            if self._timer is not None:
                self._timer.setInterval(self._interval_ms)

    def _set_device(self, payload:dict[str, Any]) -> None:
        # set the primary machine. Mirrors the reinitialization the GPL device dialog runs on
        # accept (devices.py: qmc.device = id; intChannel.cache_clear(); clearLCDs(); redraw()).
        # Comm-channel params (host/port/serial) are NOT touched here (see plan scope note).
        if str(payload.get('action', '')) != 'set':
            return
        try:
            dev_id = int(payload['id'])
        except (KeyError, ValueError, TypeError):
            _log.warning('APIBridge: device set with missing/non-numeric id: %r', payload.get('id'))
            return
        qmc = self.aw.qmc
        names = qmc.devices
        if not 1 <= dev_id <= len(names):
            _log.warning('APIBridge: device id out of range: %r', dev_id)
            return
        if str(names[dev_id - 1])[:1] in ('+', '-'):
            _log.warning('APIBridge: %r is not a selectable primary device', names[dev_id - 1])
            return
        if bool(getattr(qmc, 'flagon', False)):
            _log.warning('APIBridge: refusing device change while sampling is active')
            return
        qmc.device = dev_id
        qmc.intChannel.cache_clear()                 # device type / int channels changed
        qmc.clearLCDs()
        qmc.redraw(recomputeAllDeltas=False)
        _log.info('APIBridge: device set to %s (id %s)', names[dev_id - 1], dev_id)

    def _set_sampling(self, payload:dict[str, Any]) -> None:
        # set the device sampling interval (qmc.delay, in ms). Distinct from config{interval_ms},
        # which sets the telemetry *push* rate. Clamp to [qmc.min_delay, 30000].
        if 'interval_ms' not in payload:
            return
        try:
            ms = int(payload['interval_ms'])
        except (ValueError, TypeError):
            return
        qmc = self.aw.qmc
        lo = int(getattr(qmc, 'min_delay', 100))
        qmc.delay = max(lo, min(30000, ms))
        _log.info('APIBridge: sampling interval set to %s ms', qmc.delay)

    # roast-properties field setters keyed by JSON name; each maps to the qmc attribute the
    # GPL roast-properties dialog writes. floats are validated finite before assignment.
    _STR_FIELDS:Final[dict[str, str]] = {
        'title': 'title', 'beans': 'beans',
        'roasting_notes': 'roastingnotes', 'cupping_notes': 'cuppingnotes'}
    _FLOAT_FIELDS:Final[dict[str, str]] = {
        'moisture_greens': 'moisture_greens', 'moisture_roasted': 'moisture_roasted',
        'whole_color': 'whole_color', 'ground_color': 'ground_color',
        'ambient_temp': 'ambientTemp', 'ambient_humidity': 'ambient_humidity',
        'ambient_pressure': 'ambient_pressure', 'roastersize': 'roastersize'}
    _INT_FIELDS:Final[dict[str, str]] = {
        'beansize_min': 'beansize_min', 'beansize_max': 'beansize_max',
        'batch_nr': 'roastbatchnr', 'color_system_idx': 'color_system_idx'}

    def _set_properties(self, props:dict[str, Any]) -> None:
        qmc = self.aw.qmc
        for key, attr in self._STR_FIELDS.items():
            if key in props:
                setattr(qmc, attr, str(props[key])[:2000])
        for key, attr in self._FLOAT_FIELDS.items():
            if key in props:
                try:
                    v = float(props[key])
                except (ValueError, TypeError):
                    continue
                if math.isfinite(v):
                    setattr(qmc, attr, v)
        for key, attr in self._INT_FIELDS.items():
            if key in props:
                try:
                    setattr(qmc, attr, int(props[key]))
                except (ValueError, TypeError):
                    continue
        # weight tuple (in, out, unit): patch only the mentioned slots
        if any(k in props for k in ('weight_in', 'weight_out', 'weight_unit')):
            w = qmc.weight
            try:
                wi = float(props.get('weight_in', w[0]))
                wo = float(props.get('weight_out', w[1]))
            except (ValueError, TypeError):
                wi, wo = float(w[0]), float(w[1])
            wu = str(props.get('weight_unit', w[2]))
            if math.isfinite(wi) and math.isfinite(wo):
                qmc.weight = (wi, wo, wu)
        # green-bean density: keep Artisan's fixed (value, 'g', 1, 'l') tuple shape
        if 'density' in props:
            try:
                d0 = float(props['density'])
            except (ValueError, TypeError):
                d0 = float('nan')
            if math.isfinite(d0):
                d = qmc.density
                qmc.density = (d0, d[1], d[2], d[3])

    def _io(self, payload:dict[str, Any]) -> None:
        action = str(payload.get('action', ''))
        if action == 'recents':
            self._push_recents()
            return
        if action == 'importURL':
            self._import_url(payload)
            return
        fmt = str(payload.get('format', '')).lower()
        p = payload.get('path')
        path = p if isinstance(p, str) else ''
        if not path:
            _log.warning('APIBridge: io %r with no path', action)
            return
        ok = False
        try:
            if action == 'export':
                if fmt == 'csv':
                    ok = bool(self.aw.exportCSV(path))
                elif fmt == 'json':
                    ok = bool(self.aw.exportJSON(path))
                elif fmt == 'excel':
                    ok = bool(self.aw.exportExcel(path))
                else:
                    _log.warning('APIBridge: unsupported export format %r', fmt)
                    return
            elif action == 'import':
                if fmt == 'csv':
                    self.aw.qmc.reset(True, False)   # matches fileImport(reset=True) (main.py fileImportCSV)
                    ok = bool(self.aw.importCSV(path))
                elif fmt == 'json':
                    self.aw.qmc.reset(True, False)
                    ok = bool(self.aw.importJSON(path))
                elif fmt in _IMPORT_READERS:
                    module, attr, ext = _IMPORT_READERS[fmt]
                    extractor = getattr(importlib.import_module(module), attr)
                    # importExternal(filename=...) resets + reads + setProfile itself; do not pre-reset
                    self.aw.importExternal(extractor, f'Import {fmt}', ext, filename=path)
                    ok = len(self.aw.qmc.timex) > 0  # returns None; success == a profile loaded
                else:
                    _log.warning('APIBridge: unsupported import format %r', fmt)
                    return
            else:
                _log.warning('APIBridge: unknown io action %r', action)
                return
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)
            ok = False
        self._push_io_result(action, fmt, ok, path)

    def _import_url(self, payload:dict[str, Any]) -> None:
        # url-based import: IKAWA (decodes the URL itself, no fetch) and RoastLog (fetches the
        # URL — allowlisted to https://roastlog.com only; see _ALLOWED_URL_HOSTS docstring above).
        fmt = str(payload.get('format', '')).lower()
        raw_url = payload.get('url')
        if not isinstance(raw_url, str) or not raw_url:
            _log.warning('APIBridge: importURL with no url')
            return
        if fmt not in _IMPORT_URL_READERS:
            _log.warning('APIBridge: unsupported importURL format %r', fmt)
            return
        qurl = QUrl(raw_url)
        scheme = qurl.scheme().lower()
        # check scheme: use format-specific allowlist if present, otherwise default to http/https
        allowed_schemes = _ALLOWED_URL_SCHEMES.get(fmt, frozenset({'http', 'https'}))
        if scheme not in allowed_schemes:
            _log.warning('APIBridge: importURL rejects scheme %r for format %r', scheme, fmt)
            return
        allowed_hosts = _ALLOWED_URL_HOSTS.get(fmt)
        if allowed_hosts is not None and qurl.host().lower() not in allowed_hosts:
            _log.warning('APIBridge: importURL rejects host %r for format %r', qurl.host(), fmt)
            return
        try:
            module, attr = _IMPORT_URL_READERS[fmt]
            extractor = getattr(importlib.import_module(module), attr)
            self.aw.importExternalURL(extractor, f'Import {fmt} URL', qurl)
            ok = len(self.aw.qmc.timex) > 0
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)
            ok = False
        self._push_report_result('importURL', fmt, ok, raw_url)  # see Task A4 for _push_report_result

    def _report(self, payload:dict[str, Any]) -> None:
        action = str(payload.get('action', ''))
        if action == 'ranking':
            fmt = str(payload.get('format', '')).lower()
            profiles = payload.get('profiles')
            p = payload.get('path')
            path = p if isinstance(p, str) else ''
            if fmt not in ('csv', 'excel'):
                _log.warning('APIBridge: report ranking unsupported format %r', fmt)
                return
            if not path or not isinstance(profiles, list) or not profiles or \
                    not all(isinstance(x, str) for x in profiles):
                _log.warning('APIBridge: report ranking needs a non-empty profiles list + path')
                return
            ok = False
            try:
                self.aw.rankingSpreadsheetCreate(path, profiles, fmt)
                ok = True
            except Exception as e: # pylint: disable=broad-except
                _log.exception(e)
            self._push_report_result('ranking', fmt, ok, path)
        elif action == 'roastPdf':
            p = payload.get('path')
            path = p if isinstance(p, str) else ''
            if not path:
                _log.warning('APIBridge: report roastPdf with no path')
                return
            if not bool(getattr(self.aw, 'QtWebEngineSupport', False)):
                _log.warning('APIBridge: report roastPdf unavailable (no QtWebEngine support)')
                return
            if bool(getattr(self.aw.qmc, 'flagon', False)):
                # bridge-added safety net: Artisan's own roastReport has no mid-roast guard, but
                # this is a slow, GUI-thread-blocking operation (QWebEngineView + processEvents
                # pump) this bridge chooses not to run during an active roast.
                _log.warning('APIBridge: refusing roastPdf report while monitoring is active')
                return
            ok = False
            try:
                self.aw.roastReport(pdf_filename=path)
                ok = os.path.exists(path)  # roastReport returns None; infer success from the file
            except Exception as e: # pylint: disable=broad-except
                _log.exception(e)
            self._push_report_result('roastPdf', 'pdf', ok, path)
        else:
            _log.warning('APIBridge: unknown report action %r', action)

    def _alarms_cmd(self, payload:dict[str, Any]) -> None:
        action = str(payload.get('action', 'get'))
        if action == 'get':
            self._push_alarms()
        elif action == 'set':
            self._apply_alarms(payload.get('alarms'))
        else:
            _log.warning('APIBridge: unknown alarms action %r', action)

    def _apply_alarms(self, alarms:Any) -> None:
        # replace the whole alarm table atomically and reset the trigger state (see selectAlarmSet).
        if not isinstance(alarms, list):
            _log.warning('APIBridge: alarms set with no alarm list')
            return
        flag:list[int] = []
        guard:list[int] = []
        negguard:list[int] = []
        times:list[int] = []
        offset:list[int] = []
        source:list[int] = []
        cond:list[int] = []
        temperature:list[float] = []
        action:list[int] = []
        beep:list[int] = []
        strings:list[str] = []
        try:
            for a in alarms:
                if not isinstance(a, dict):
                    _log.warning('APIBridge: invalid alarm record; ignoring set')
                    return
                flag.append(1 if a.get('enabled') else 0)
                guard.append(int(a.get('guard', -1)))
                negguard.append(int(a.get('negguard', -1)))
                times.append(int(a.get('time', 0)))
                offset.append(max(0, int(a.get('offset', 0))))
                source.append(int(a.get('source', 0)))
                cond.append(int(a.get('cond', 0)))
                t = float(a.get('temperature', 0.0))
                temperature.append(t if math.isfinite(t) else 0.0)
                action.append(int(a.get('action', -1)))
                beep.append(1 if a.get('beep') else 0)
                strings.append(str(a.get('description', ''))[:200])
        except (ValueError, TypeError):
            _log.warning('APIBridge: invalid alarm field; ignoring set')
            return
        qmc = self.aw.qmc
        sema = getattr(qmc, 'alarmSemaphore', None)
        if sema is not None:
            sema.acquire(1)
        try:
            qmc.alarmflag = flag
            qmc.alarmguard = guard
            qmc.alarmnegguard = negguard
            qmc.alarmtime = times
            qmc.alarmoffset = offset
            qmc.alarmsource = source
            qmc.alarmcond = cond
            qmc.alarmtemperature = temperature
            qmc.alarmaction = action
            qmc.alarmbeep = beep
            qmc.alarmstrings = strings
            qmc.alarmstate = [-1] * len(flag) # -1 = not triggered (mirrors canvas.selectAlarmSet)
        finally:
            if sema is not None and sema.available() < 1:
                sema.release(1)

    def _properties(self, payload:dict[str, Any]) -> None:
        action = str(payload.get('action', 'get'))
        if action == 'set':
            props = payload.get('props')
            if isinstance(props, dict):
                self._set_properties(props)
            self._push_snapshot() # echo the updated block back so all clients reconcile
        elif action == 'get':
            self._push_snapshot()
        else:
            _log.warning('APIBridge: unknown properties action %r', action)

    def _maybe_start_simulator(self) -> None:
        # dev/test only: if ARTISAN_SIMULATE=<path.alog> is set, replay it headless (no hardware).
        path = os.environ.get('ARTISAN_SIMULATE')
        if not path:
            return
        try:
            self._start_simulator(path, speed=1, auto_monitor=True)
            _log.info('APIBridge: simulator started from %s', path)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)

    def _simulator_block(self) -> dict[str, Any]:
        aw = self.aw
        active = aw.simulator is not None
        path = getattr(aw, 'simulatorpath', '') or None
        speed = 1
        if active:
            try:
                base = int(aw.qmc.timeclock.base())
            except Exception: # pylint: disable=broad-except
                base = 1000
            speed = max(1, min(4, base // 1000))
        return {'active': active, 'path': path, 'speed': speed}

    def _start_simulator(self, path: str, speed: int = 1, auto_monitor: bool = True) -> None:
        from artisanlib.util import deserialize
        from artisanlib.simulator import Simulator
        if self.aw.simulator is not None:
            self._stop_simulator()
        profile = deserialize(path)
        qmc = self.aw.qmc
        self.aw.plusAddPath(profile, path)
        self.aw.simulator = Simulator(qmc.mode, profile)
        self.aw.simulatorpath = path
        self.aw.disableLoadImportConvertMenus()
        qmc.timeclock.setBase(1000 * max(1, min(4, speed)))
        qmc.updateDeltaSamples()
        qmc.safesaveflag = False
        qmc.plus_beans_reminder_on_start = False
        if auto_monitor:
            if not qmc.flagon:
                qmc.toggleMonitorSignal.emit()
            if not qmc.flagstart:
                qmc.toggleRecorderSignal.emit()
        self.aw.simulatorAction.setChecked(True)
        self.aw.updateWindowTitle()

    def _stop_simulator(self) -> None:
        if self.aw.simulator is None:
            return
        self.aw.simulator = None
        qmc = self.aw.qmc
        qmc.timeclock.setBase(1000)
        self.aw.sample_loop_running = True
        self.aw.buttonONOFF.setStyleSheet(self.aw.pushbuttonstyles['OFF'])
        self.aw.buttonSTARTSTOP.setStyleSheet(self.aw.pushbuttonstyles['STOP'])
        qmc.updateDeltaSamples()
        self.aw.simulatorAction.setChecked(False)
        self.aw.updateWindowTitle()
        self.aw.enableLoadImportConvertMenus()
        qmc.redraw(recomputeAllDeltas=False)

    def _simulator_cmd(self, payload: dict[str, Any]) -> None:
        action = str(payload.get('action', ''))
        if action == 'get':
            self._push_snapshot()
            return
        if action == 'stop':
            self._stop_simulator()
            self._push_snapshot()
            return
        if action == 'start':
            p = payload.get('path')
            if not isinstance(p, str) or not p:
                _log.warning('APIBridge: simulator start requires a path')
                return
            try:
                speed = int(payload.get('speed', 1))
            except (TypeError, ValueError):
                speed = 1
            auto = payload.get('autoMonitor', True)
            try:
                self._start_simulator(p, speed=speed, auto_monitor=bool(auto))
            except Exception as e: # pylint: disable=broad-except
                _log.exception(e)
            self._push_snapshot()
