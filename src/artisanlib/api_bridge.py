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
import logging
from threading import Thread
from contextlib import suppress
from typing import Final, Any, TYPE_CHECKING

from aiohttp import web, WSMsgType

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot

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
    'snapshot', 'profile', 'config', 'device', 'sampling', 'properties', 'ping']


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
        """The handshake frame: protocol version, commands, milestones, push interval, device config."""
        return {'type': 'hello', 'protocol': PROTOCOL_VERSION, 'commands': _COMMANDS,
                'milestones': sorted(_MARK_MILESTONES), 'interval_ms': self._interval_ms,
                'devices': self._devices()}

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
            'properties': self._properties_block(qmc),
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
        from artisanlib.util import deserialize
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
        }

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

    def _pid(self, payload:dict[str, Any]) -> None:
        pidcontrol = getattr(self.aw, 'pidcontrol', None)
        if pidcontrol is None:
            return
        if 'sv' in payload:
            sv = float(payload['sv'])
            if math.isfinite(sv):
                pidcontrol.setSV(sv)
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
        elif action == 'read':
            if not path:
                return
            self._push_profile_data(path) # broadcast the deserialized arrays; no engine mutation
        else:
            _log.warning('APIBridge: unknown profile action %r', action)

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
            from artisanlib.util import deserialize
            from artisanlib.simulator import Simulator
            profile = deserialize(path)
            qmc = self.aw.qmc
            self.aw.simulator = Simulator(qmc.mode, profile)
            qmc.timeclock.setBase(1000)              # 1x speed
            qmc.updateDeltaSamples()
            qmc.safesaveflag = False                 # suppress the headless "Save profile?" modal
            qmc.plus_beans_reminder_on_start = False # skip the plus roast-properties prompt
            qmc.toggleMonitorSignal.emit()           # ON  (start acquisition)
            qmc.toggleRecorderSignal.emit()          # START (record)
            _log.info('APIBridge: simulator started from %s', path)
        except Exception as e: # pylint: disable=broad-except
            _log.exception(e)
