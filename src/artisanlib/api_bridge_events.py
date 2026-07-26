"""Events & automation layout serialization for the API bridge.

Maps Artisan ``ApplicationWindow`` event/slider/button state to the versioned
``events_layout`` / ``slider_state`` wire blocks and applies client patches back.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Final

_log: Final[logging.Logger] = logging.getLogger(__name__)

EVENTS_LAYOUT_SCHEMA: Final[int] = 2
SLIDER_STATE_SCHEMA: Final[int] = 1
MAX_EVENT_BUTTONS: Final[int] = 64
MAX_COMMAND_LEN: Final[int] = 4096
MAX_LABEL_LEN: Final[int] = 200

# Indices match EventsDlg.custom_button_actions in events.py (not the sorted combo).
ACTION_SLUGS: Final[list[str]] = [
    'none',
    'serial',
    'call_program',
    'multiple_event',
    'modbus',
    'dta',
    'io',
    'hottop_heater',
    'hottop_fan',
    'hottop_command',
    'pid_action',
    'fuji',
    'pwm',
    'vout',
    's7',
    'aillio_r1_heater',
    'aillio_r1_fan',
    'aillio_r1_drum',
    'aillio_r1_command',
    'artisan',
    'rc',
    'websocket',
    'stepper',
]

_SLUG_TO_INDEX: Final[dict[str, int]] = {s: i for i, s in enumerate(ACTION_SLUGS)}


def action_slug_to_index(slug: str) -> int | None:
    if not isinstance(slug, str):
        return None
    key = slug.strip().lower()
    if key not in _SLUG_TO_INDEX:
        return None
    return _SLUG_TO_INDEX[key]


def index_to_action_slug(index: int) -> str:
    if 0 <= index < len(ACTION_SLUGS):
        return ACTION_SLUGS[index]
    return 'custom'


def artisan_event_type_to_semantics(artisan_type: int) -> dict[str, Any]:
    t = int(artisan_type)
    if 0 <= t <= 3:
        return {'mode': 'channel', 'channel': t, 'value_kind': 'absolute'}
    if t == 4:
        return {'mode': 'none'}
    if t == 9:
        return {'mode': 'untyped'}
    if 5 <= t <= 8:
        return {'mode': 'channel', 'channel': t - 5, 'value_kind': 'relative'}
    if 10 <= t <= 13:
        return {'mode': 'channel', 'channel': t - 10, 'value_kind': 'relative_percent'}
    return {'mode': 'custom', 'artisan_type': t}


def semantics_to_artisan_event_type(sem: Any) -> int | None:
    if not isinstance(sem, dict):
        return None
    mode = str(sem.get('mode', '')).lower()
    if mode == 'none':
        return 4
    if mode == 'untyped':
        return 9
    if mode == 'custom':
        try:
            return int(sem['artisan_type'])
        except (KeyError, TypeError, ValueError):
            return None
    if mode != 'channel':
        return None
    try:
        ch = int(sem['channel'])
    except (KeyError, TypeError, ValueError):
        return None
    if not 0 <= ch <= 3:
        return None
    vk = str(sem.get('value_kind', 'absolute')).lower()
    if vk == 'absolute':
        return ch
    if vk == 'relative':
        return ch + 5
    if vk == 'relative_percent':
        return ch + 10
    return None


def _list_attr(aw: Any, name: str, default: list[Any]) -> list[Any]:
    val = getattr(aw, name, None)
    if isinstance(val, list):
        return val
    return default


def _binding_from_aw(action_index: int, command: str) -> dict[str, str]:
    return {
        'action': index_to_action_slug(int(action_index)),
        'command': str(command)[:MAX_COMMAND_LEN],
    }


def _slider_surface(aw: Any, n: int) -> dict[str, Any]:
    vis = _list_attr(aw, 'eventslidervisibilities', [0, 0, 0, 0])
    actions = _list_attr(aw, 'eventslideractions', [0, 0, 0, 0])
    commands = _list_attr(aw, 'eventslidercommands', ['', '', '', ''])
    offsets = _list_attr(aw, 'eventslideroffsets', [0.0, 0.0, 0.0, 0.0])
    factors = _list_attr(aw, 'eventsliderfactors', [1.0, 1.0, 1.0, 1.0])
    mins = _list_attr(aw, 'eventslidermin', [0, 0, 0, 0])
    maxs = _list_attr(aw, 'eventslidermax', [100, 100, 100, 100])
    bern = _list_attr(aw, 'eventsliderBernoulli', [0, 0, 0, 0])
    coarse = _list_attr(aw, 'eventslidercoarse', [0, 0, 0, 0])
    temp = _list_attr(aw, 'eventslidertemp', [0, 0, 0, 0])
    units = _list_attr(aw, 'eventsliderunits', ['', '', '', ''])
    return {
        'channel': n,
        'visible': bool(int(vis[n])) if n < len(vis) else False,
        'range': {'min': int(mins[n]) if n < len(mins) else 0, 'max': int(maxs[n]) if n < len(maxs) else 100},
        'scale': {
            'factor': float(factors[n]) if n < len(factors) else 1.0,
            'offset': float(offsets[n]) if n < len(offsets) else 0.0,
            'bernoulli': bool(int(bern[n])) if n < len(bern) else False,
            'coarse': int(coarse[n]) if n < len(coarse) else 0,
            'unit': str(units[n]) if n < len(units) else '',
            'temp_display': bool(int(temp[n])) if n < len(temp) else False,
        },
        'binding': _binding_from_aw(actions[n] if n < len(actions) else 0,
                                  commands[n] if n < len(commands) else ''),
    }


def _button_surface(aw: Any, i: int) -> dict[str, Any]:
    labels = _list_attr(aw, 'extraeventslabels', [])
    descriptions = _list_attr(aw, 'extraeventsdescriptions', [])
    types = _list_attr(aw, 'extraeventstypes', [])
    values = _list_attr(aw, 'extraeventsvalues', [])
    actions = _list_attr(aw, 'extraeventsactions', [])
    commands = _list_attr(aw, 'extraeventsactionstrings', [])
    visibility = _list_attr(aw, 'extraeventsvisibility', [])
    bg = _list_attr(aw, 'extraeventbuttoncolor', [])
    fg = _list_attr(aw, 'extraeventbuttontextcolor', [])
    et = int(types[i]) if i < len(types) else 4
    return {
        'id': f'btn-{i}',
        'label': str(labels[i])[:MAX_LABEL_LEN] if i < len(labels) else '',
        'description': str(descriptions[i])[:MAX_LABEL_LEN] if i < len(descriptions) else '',
        'semantics': artisan_event_type_to_semantics(et),
        'value': float(values[i]) if i < len(values) else 0.0,
        'binding': _binding_from_aw(actions[i] if i < len(actions) else 0,
                                  commands[i] if i < len(commands) else ''),
        'presentation': {
            'visible': bool(int(visibility[i])) if i < len(visibility) else True,
            'bg_color': str(bg[i]) if i < len(bg) else '#808080',
            'text_color': str(fg[i]) if i < len(fg) else 'white',
        },
    }


def build_events_layout(aw: Any) -> dict[str, Any]:
    qmc = aw.qmc
    etypes = list(getattr(qmc, 'etypes', ['', '', '', '', '--'])[:4])
    while len(etypes) < 4:
        etypes.append('')
    buttons_len = len(_list_attr(aw, 'extraeventstypes', []))
    buttons = [_button_surface(aw, i) for i in range(buttons_len)]
    bpr = int(getattr(aw, 'buttonlistmaxlen', 4))
    return {
        'schema': EVENTS_LAYOUT_SCHEMA,
        'layout': {'buttons_per_row': bpr},
        'channels': [{'name': str(etypes[i])} for i in range(4)],
        'sliders': [_slider_surface(aw, i) for i in range(4)],
        'buttons': buttons,
        'extensions': {},
    }


def build_slider_state(aw: Any) -> dict[str, Any]:
    values = _list_attr(aw, 'eventslidervalues', [0, 0, 0, 0])
    vals = [int(values[i]) if i < len(values) else 0 for i in range(4)]
    return {'schema': SLIDER_STATE_SCHEMA, 'values': vals}


def build_capabilities() -> dict[str, Any]:
    return {
        'config_schemas': {'events_layout': EVENTS_LAYOUT_SCHEMA},
        'automation_actions': list(ACTION_SLUGS),
    }


def finalize_events_layout(aw: Any) -> None:
    for method in (
        'updateSliderMinMax',
        'updateSlidersProperties',
        'update_extraeventbuttons_visibility',
        'realignbuttons',
        'settooltip',
    ):
        fn = getattr(aw, method, None)
        if callable(fn):
            try:
                fn()
            except Exception as e:  # pylint: disable=broad-except
                _log.exception('finalize_events_layout %s failed: %s', method, e)


def _validate_binding(binding: Any) -> tuple[int, str] | None:
    if not isinstance(binding, dict):
        return None
    idx = action_slug_to_index(str(binding.get('action', 'none')))
    if idx is None:
        return None
    cmd = str(binding.get('command', ''))
    if len(cmd) > MAX_COMMAND_LEN:
        return None
    return idx, cmd


def _apply_channels(qmc: Any, channels: list[Any]) -> bool:
    if len(channels) != 4:
        return False
    names: list[str] = []
    for ch in channels:
        if not isinstance(ch, dict):
            return False
        name = str(ch.get('name', '')).strip()
        if not name:
            return False
        names.append(name[:MAX_LABEL_LEN])
    for i, name in enumerate(names):
        qmc.etypes[i] = name
    return True


def _apply_sliders(aw: Any, sliders: list[Any]) -> bool:
    if len(sliders) != 4:
        return False
    vis: list[int] = []
    actions: list[int] = []
    commands: list[str] = []
    offsets: list[float] = []
    factors: list[float] = []
    mins: list[int] = []
    maxs: list[int] = []
    bern: list[int] = []
    coarse: list[int] = []
    temp: list[int] = []
    units: list[str] = []
    for i, raw in enumerate(sliders):
        if not isinstance(raw, dict):
            return False
        scale = raw.get('scale') if isinstance(raw.get('scale'), dict) else {}
        rng = raw.get('range') if isinstance(raw.get('range'), dict) else {}
        binding = _validate_binding(raw.get('binding'))
        if binding is None:
            return False
        act_i, cmd = binding
        try:
            mn = int(rng.get('min', 0))
            mx = int(rng.get('max', 100))
        except (TypeError, ValueError):
            return False
        if mn > mx:
            mn, mx = mx, mn
        vis.append(1 if raw.get('visible') else 0)
        actions.append(act_i)
        commands.append(cmd)
        offsets.append(float(scale.get('offset', 0)))
        factors.append(float(scale.get('factor', 1.0)) or 1.0)
        mins.append(mn)
        maxs.append(mx)
        bern.append(1 if scale.get('bernoulli') else 0)
        coarse.append(int(scale.get('coarse', 0)))
        temp.append(1 if scale.get('temp_display') else 0)
        units.append(str(scale.get('unit', ''))[:32])
    aw.eventslidervisibilities = vis
    aw.eventslideractions = actions
    aw.eventslidercommands = commands
    aw.eventslideroffsets = offsets
    aw.eventsliderfactors = factors
    aw.eventslidermin = mins
    aw.eventslidermax = maxs
    aw.eventsliderBernoulli = bern
    aw.eventslidercoarse = coarse
    aw.eventslidertemp = temp
    aw.eventsliderunits = units
    return True


def _apply_buttons(aw: Any, buttons: list[Any]) -> bool:
    if len(buttons) > MAX_EVENT_BUTTONS:
        return False
    labels: list[str] = []
    descriptions: list[str] = []
    types: list[int] = []
    values: list[float] = []
    actions: list[int] = []
    commands: list[str] = []
    visibility: list[int] = []
    bg: list[str] = []
    fg: list[str] = []
    for raw in buttons:
        if not isinstance(raw, dict):
            return False
        label = str(raw.get('label', '')).strip()
        if not label:
            return False
        sem = semantics_to_artisan_event_type(raw.get('semantics'))
        if sem is None:
            return False
        binding = _validate_binding(raw.get('binding'))
        if binding is None:
            return False
        act_i, cmd = binding
        pres = raw.get('presentation') if isinstance(raw.get('presentation'), dict) else {}
        try:
            val = float(raw.get('value', 0))
        except (TypeError, ValueError):
            return False
        if not math.isfinite(val):
            return False
        labels.append(label.replace('\\n', '\n')[:MAX_LABEL_LEN])
        descriptions.append(str(raw.get('description', ''))[:MAX_LABEL_LEN])
        types.append(sem)
        values.append(val)
        actions.append(act_i)
        commands.append(cmd)
        visibility.append(1 if pres.get('visible', True) else 0)
        bg.append(str(pres.get('bg_color', '#808080'))[:32])
        fg.append(str(pres.get('text_color', 'white'))[:32])
    n = len(buttons)
    aw.extraeventslabels = labels
    aw.extraeventsdescriptions = descriptions
    aw.extraeventstypes = types
    aw.extraeventsvalues = values
    aw.extraeventsactions = actions
    aw.extraeventsactionstrings = commands
    aw.extraeventsvisibility = visibility
    aw.extraeventbuttoncolor = bg
    aw.extraeventbuttontextcolor = fg
    return True


def apply_events_layout_set(aw: Any, payload: dict[str, Any]) -> bool:
    """Apply a partial or full events layout patch. Returns False if rejected."""
    schema = payload.get('schema')
    if schema is not None and int(schema) != EVENTS_LAYOUT_SCHEMA:
        _log.warning('APIBridge: events_layout unsupported schema %r', schema)
        return False
    qmc = aw.qmc
    changed = False
    labels = payload.get('labels')
    if isinstance(labels, list) and len(labels) == 4 and 'channels' not in payload:
        clean = [str(x).strip() for x in labels]
        if not all(clean):
            _log.warning('APIBridge: events set rejects empty labels')
            return False
        for i, name in enumerate(clean):
            qmc.etypes[i] = name
        changed = True
    channels = payload.get('channels')
    if channels is not None:
        if not _apply_channels(qmc, channels):
            _log.warning('APIBridge: events set invalid channels %r', channels)
            return False
        changed = True
    layout = payload.get('layout')
    if isinstance(layout, dict) and 'buttons_per_row' in layout:
        try:
            bpr = int(layout['buttons_per_row'])
        except (TypeError, ValueError):
            _log.warning('APIBridge: events set invalid buttons_per_row')
            return False
        if not 1 <= bpr <= 32:
            _log.warning('APIBridge: events set buttons_per_row out of range %r', bpr)
            return False
        aw.buttonlistmaxlen = bpr
        changed = True
    sliders = payload.get('sliders')
    if sliders is not None:
        if not _apply_sliders(aw, sliders):
            _log.warning('APIBridge: events set invalid sliders')
            return False
        changed = True
    buttons = payload.get('buttons')
    if buttons is not None:
        if not isinstance(buttons, list):
            return False
        if not _apply_buttons(aw, buttons):
            _log.warning('APIBridge: events set invalid buttons')
            return False
        changed = True
    if changed:
        finalize_events_layout(aw)
    return changed


def dispatch_automation(aw: Any, qmc: Any, payload: dict[str, Any]) -> None:
    op = str(payload.get('op', 'invoke'))
    if op != 'invoke':
        _log.warning('APIBridge: automation unknown op %r', op)
        return
    target = payload.get('target')
    if not isinstance(target, dict):
        _log.warning('APIBridge: automation missing target')
        return
    kind = str(target.get('kind', '')).lower()
    phase = str(payload.get('phase', 'move')).lower()
    value = payload.get('value')
    if kind == 'slider':
        try:
            ch = int(target.get('channel', -1))
        except (TypeError, ValueError):
            return
        if not 0 <= ch <= 3:
            return
        if value is None:
            _log.warning('APIBridge: automation slider needs value')
            return
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        if not math.isfinite(v):
            return
        if phase == 'commit':
            if hasattr(aw, 'recordsliderevent'):
                aw.moveslider(ch, v)
                aw.recordsliderevent(ch)
            else:
                aw.moveslider(ch, v)
                aw.fireslideraction(ch)
        else:
            aw.moveslider(ch, v)
            aw.fireslideraction(ch)
    elif kind == 'button':
        try:
            idx = int(target.get('index', -1))
        except (TypeError, ValueError):
            return
        n_buttons = len(_list_attr(aw, 'extraeventstypes', []))
        if not 0 <= idx < n_buttons:
            _log.warning('APIBridge: automation button index out of range %r', idx)
            return
        val_override: int | None = None
        if value is not None:
            try:
                val_override = int(round(float(value)))
            except (TypeError, ValueError):
                return
        aw.recordextraevent(idx, value=val_override)
    elif kind == 'channel_log':
        try:
            ch = int(target.get('channel', 4))
        except (TypeError, ValueError):
            return
        if not 0 <= ch <= 4:
            return
        try:
            ev_val = float(value if value is not None else 0)
        except (TypeError, ValueError):
            return
        if not math.isfinite(ev_val):
            return
        desc = str(payload.get('description', ''))[:200]
        qmc.EventRecordAction(
            extraevent=None, eventtype=ch, eventvalue=ev_val, eventdescription=desc)
    else:
        _log.warning('APIBridge: automation unknown target kind %r', kind)


def dispatch_extra_event_press(aw: Any, payload: dict[str, Any]) -> None:
    if str(payload.get('action', '')) != 'press':
        return
    try:
        idx = int(payload.get('index', -1))
    except (TypeError, ValueError):
        return
    val_override: int | None = None
    if 'value' in payload:
        try:
            val_override = int(round(float(payload['value'])))
        except (TypeError, ValueError):
            return
    n_buttons = len(_list_attr(aw, 'extraeventstypes', []))
    if not 0 <= idx < n_buttons:
        _log.warning('APIBridge: extra_event index out of range %r', idx)
        return
    aw.recordextraevent(idx, value=val_override)
