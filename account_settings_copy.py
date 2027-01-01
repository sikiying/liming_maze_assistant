"""Transfer saved play preferences between accounts without transferring game state."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from config_sections import CONFIG_SECTION_FILES
from lanly_settings import DEFAULT_SETTINGS as LANLY_SETTINGS
from runtime_support import labyrinth_instance_slug


RUN_SETTINGS = ('reserved_tickets', 'target_score_enabled', 'target_score')
OPENING_FILTERS = (
    'guild_name', 'guild_id', 'difficulty', 'max_count', 'native_reroll_until_found',
    'perfect_start', 'third_block_type', 'second_block_type', 'recovery_click_interval_ms',
    'area3_bosses', 'area5_bosses',
)
PLANNER_SETTINGS = tuple(key for key in LANLY_SETTINGS if key != 'lanly_use_gpu')
ROUTE_FIELDS = ('text', 'manual_region')
PROGRESS_SETTINGS = ('file', 'max_age_seconds', 'capture_mode', 'proxy_enabled')


def _read_object(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f'{path.name} 配置格式无效')
    return value


def read_device_settings(root, serial):
    directory = Path(root) / 'data' / 'instances' / labyrinth_instance_slug(serial)
    result = _read_object(directory / 'runtime_settings.json')
    if result and result.get('deviceSerial') != serial:
        raise ValueError('保存的设备配置与 ADB 序列号不一致')
    return result


def read_shared_section(root, section):
    directory = Path(root) / 'config'
    path = directory / CONFIG_SECTION_FILES[section]
    if path.exists() or any((directory / name).exists() for name in CONFIG_SECTION_FILES.values()):
        return _read_object(path)
    return _read_object(Path(root) / 'liming_maze_config.json')


def _select(mapping, keys):
    return {key: deepcopy(mapping[key]) for key in keys if key in mapping}


def portable_settings(data):
    route = data.get('route_plan', {})
    return {
        'autopcr': _select(data.get('autopcr', {}), OPENING_FILTERS),
        'monitor': _select(data.get('monitor', {}), PLANNER_SETTINGS),
        'route_plan': {**_select(route, ROUTE_FIELDS),
                       'progress_source': _select(route.get('progress_source', {}), PROGRESS_SETTINGS)},
    }


def profile_account_scope(profile):
    """An account keeps its original storage key across display-name changes."""
    return profile.get('account_scope') or profile['account_alias']


def runtime_account_scope(saved):
    # Before accountScope was persisted the display name was also the storage key.
    return saved.get('accountScope') or saved.get('autopcr', {}).get('account_alias', '')


def profile_runtime_path(root, profile):
    identity = json.dumps([profile['id'], profile_account_scope(profile)], ensure_ascii=False)
    key = hashlib.sha256(identity.encode('utf-8')).hexdigest()
    return Path(root) / 'data' / 'profile_runtime' / (key + '.json')


def read_profile_runtime(root, profile):
    saved = _read_object(profile_runtime_path(root, profile))
    if saved:
        scope = profile_account_scope(profile)
        if runtime_account_scope(saved) != scope or not isinstance(saved.get('autopcr'), dict):
            raise ValueError('保存的运行配置与账号不一致')
        saved['accountScope'] = scope
        saved['autopcr'].update(account_alias=profile['account_alias'], native_account_alias=profile['account_alias'])
    return saved


def capture_settings(root, source):
    """Freeze the source now, including a copy it has not yet launched with."""
    if source.get('copied_settings'):
        pending = source['copied_settings']
        return {'token': uuid4().hex, 'settings': portable_settings(pending['settings']),
                'used_shared_defaults': pending.get('used_shared_defaults', False)}

    serial = source['serial']
    device = read_device_settings(root, serial)
    device_scope = runtime_account_scope(device)
    source_scope = profile_account_scope(source)
    # Several saved profiles may take turns on the same emulator.
    if not device or device_scope != source_scope:
        previous = read_profile_runtime(root, source)
        if previous:
            return {'token': uuid4().hex, 'settings': portable_settings(previous)}
        if device_scope:
            device = {}
    shared = read_shared_section(root, 'system')
    opening = read_shared_section(root, 'autopcr').get('autopcr', {})
    settings = portable_settings({
        'autopcr': {**opening, **device.get('autopcr', {})},
        'monitor': {**shared.get('monitor', {}), **device.get('monitor', {})},
        'route_plan': device.get('route_plan', shared.get('route_plan', {})),
    })
    if not device and not device_scope:
        selected = (Path(root) / 'data' / 'instances' / labyrinth_instance_slug(serial)
                    / 'labyrinth_selected_opening.json')
        route = _read_object(selected).get('routeText')
        if isinstance(route, str):
            settings['route_plan']['text'] = route
    return {'token': uuid4().hex, 'settings': settings,
            'used_shared_defaults': bool(device_scope and device_scope != source_scope)}


def apply_settings(data, preferences, defaults):
    """Keep the target's identity, roster and current route progress intact."""
    settings = portable_settings(preferences)
    progress = data['route_plan'].setdefault('progress_source', {})
    progress.update(_select(defaults['route_plan']['progress_source'], PROGRESS_SETTINGS))
    progress.update(settings['route_plan'].pop('progress_source'))
    for section, keys in (('autopcr', OPENING_FILTERS), ('monitor', PLANNER_SETTINGS), ('route_plan', ROUTE_FIELDS)):
        data[section].update(_select(defaults[section], keys))
        data[section].update(settings[section])
