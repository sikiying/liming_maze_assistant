"""Page-scoped public configuration downloads with conservative three-way merging."""
from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path, PureWindowsPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from preset_sync import fingerprint, validate_presets
from labyrinth_events import validate_api_events
from labyrinth_guilds import GUILD_IDS
from role_professions import normalize_role_profession
from runtime_support import atomic_json, atomic_write, configuration_lock

MAX_DATA_BYTES = 8 * 1024 * 1024
_MISSING = object()
RUNTIME_LIMITS = {
    'interval_ms': (100, 5000), 'use_ocr': bool, 'screenshot_method': str,
    'auto_action_wait_seconds': (.2, 5), 'team_preclear_click_interval_seconds': (.1, .2),
    'auto_no_change_retry_seconds': (.5, 15), 'team_scroll_first_drag_distance': (3, 120),
    'team_scroll_row_drag_distance': (3, 120), 'team_scroll_top_swipe_count': (1, 30),
    'team_scroll_entry_top_swipe_count': (1, 30), 'team_scroll_bottom_top_swipe_count': (1, 30),
    'battle_failure_retry_limit': (0, 99), 'battle_failure_allow_reteam': bool,
    'auto_global_static_frames_before_action': (1, 10), 'auto_state_confirm_frames': (1, 10),
}


@dataclass(frozen=True)
class Dataset:
    label: str
    filename: str
    field: str
    identity: str = ''


DATASETS = {
    'roles': Dataset('1. 角色权重', 'role_weights.json', 'roles', 'unit_id'),
    'attributes': Dataset('2. 属性权重', 'role_weights.json', 'attribute_weights'),
    'professions': Dataset('3. 职业权重', 'role_weights.json', 'profession_rules'),
    'presets': Dataset('4. 预设队伍 / EX对策', 'team_presets.json', 'preset_teams', 'id'),
    'relic_strategies': Dataset('5. 遗物 / 商店策略', 'relic_catalog.json', 'relic_strategies', 'id'),
    'guilds': Dataset('7. 公会初始角色', 'guild_initial_roles.json', 'guild_initial_profiles', 'guild_id'),
    'api_events': Dataset('22. 接口事件选择设置', 'api_events.json', 'api_event_settings', 'event_id'),
    'runtime': Dataset('运行参数（第 24、28 页）', 'system.json', 'monitor'),
}
ROLE_FIELDS = set('name unit_id db_unit_id attr profession weight aliases hoshino_name hoshino_names name_source rarity guild_id original_unit_id labyrinth_enhance_id templates template enabled'.split())
STRATEGY_FIELDS = set('id name enabled mode free_choice_mode free_choice_fallback target_mark reserve_before_special_shop special_shop_floor special_shop_reserve special_shop_only_target_mark after_special_buy_all_target shop_priority unlisted_shop_action forbid_four_star refresh_if_affordable refresh_cost_fallback one_star_reference_price skip_four_star_shop special_shop_no_refresh shop_product_type_ids shop_product_type_order shop_product_type_selection_explicit free_choice_secondary_mark shop_relic_mark_priority'.split())
SHOP_RELIC_MARKS = {'加速', '弱体', '会心', '强化', '守备'}
ATTRIBUTES = {'火', '水', '风', '光', '暗'}
PROFESSIONS = {'输出', '破防', '增益', '弱体', '充能', '治疗', '坦克', '干扰'}


def _number(value, low=-10000, high=10000):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError('数值超出允许范围')


def _text(value):
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError('文本格式无效')


def _resource(value):
    _text(value)
    path = PureWindowsPath(value)
    if path.is_absolute() or path.drive or '..' in path.parts or ':' in value or value.startswith(('/', '\\')):
        raise ValueError('资源路径必须使用程序目录内的相对路径')


def entry_key(key, row):
    spec = DATASETS[key]
    value = row.get(spec.identity)
    if key == 'roles' and not value:
        value = 'name:' + str(row.get('name', '')).strip()
    if value is None or not str(value).strip() or len(str(value)) > 200:
        raise ValueError(f'{spec.label}缺少稳定标识')
    return str(value).strip()


def validate_dataset(key, value, *, resource_paths=True):
    if key not in DATASETS:
        raise ValueError('未知页面数据')
    value = copy.deepcopy(value)
    spec = DATASETS[key]
    if spec.identity:
        if not isinstance(value, list) or len(value) > 3000 or any(not isinstance(row, dict) for row in value):
            raise ValueError(f'{spec.label}必须是列表')
        ids = [entry_key(key, row) for row in value]
        if len(ids) != len(set(ids)):
            raise ValueError(f'{spec.label}存在重复标识')
    elif not isinstance(value, dict) or len(value) > 100:
        raise ValueError(f'{spec.label}必须是对象')
    if key == 'presets':
        return validate_presets({'preset_teams': value})
    if key == 'api_events':
        return validate_api_events(value)
    if key == 'roles':
        for row in value:
            if 'profession' in row:
                row['profession'] = normalize_role_profession(row['profession'])
            if set(row) - ROLE_FIELDS or not str(row.get('name', '')).strip():
                raise ValueError('角色字段无效')
            _text(row['name']); _number(row.get('weight', 50))
            for name in ('aliases', 'hoshino_name', 'hoshino_names', 'name_source'):
                _text(row.get(name, ''))
            for name in ('db_unit_id', 'rarity', 'guild_id', 'original_unit_id', 'labyrinth_enhance_id'):
                if name in row:
                    _number(row[name], 0, 10**12)
            if row.get('attr', '') not in ATTRIBUTES | {''} or row.get('profession', '') not in PROFESSIONS | {''}:
                raise ValueError('角色属性或职业无效')
            templates = row.get('templates', {})
            if not isinstance(templates, dict) or set(templates) - {'1', '3', '6'}:
                raise ValueError('角色头像模板无效')
            if resource_paths:
                for path in [*templates.values(), row.get('template', '')]:
                    _resource(path)
    elif key == 'attributes':
        if set(value) - ATTRIBUTES:
            raise ValueError('未知属性')
        for number in value.values():
            _number(number)
    elif key == 'professions':
        if set(value) - PROFESSIONS:
            raise ValueError('未知职业')
        for row in value.values():
            if not isinstance(row, dict) or set(row) != {'weight', 'threshold'}:
                raise ValueError('职业规则字段无效')
            _number(row['weight'], -100, 100); _number(row['threshold'], 0, 99)
    elif key == 'relic_strategies':
        for row in value:
            if set(row) - STRATEGY_FIELDS or not str(row.get('name', '')).strip():
                raise ValueError('遗物策略字段无效')
            for name, item in row.items():
                if isinstance(item, (dict, type(None))) or not isinstance(item, (str, bool, int, float, list)):
                    raise ValueError('遗物策略值无效')
                if isinstance(item, list) and (len(item) > 500 or any(not isinstance(x, str) for x in item)):
                    raise ValueError('遗物策略列表无效')
            if 'shop_relic_mark_priority' in row:
                priority = row['shop_relic_mark_priority']
                if not isinstance(priority, list) or len(priority) > 5:
                    raise ValueError('商店遗物印记优先级最多包含五个位置')
                selected = [mark for mark in priority if mark]
                if any(mark not in SHOP_RELIC_MARKS for mark in selected) or len(set(selected)) != len(selected):
                    raise ValueError('商店遗物印记优先级包含未知或重复印记')
            for name in ('enabled', 'reserve_before_special_shop', 'special_shop_only_target_mark',
                         'after_special_buy_all_target', 'forbid_four_star', 'refresh_if_affordable',
                         'skip_four_star_shop', 'special_shop_no_refresh', 'shop_product_type_selection_explicit'):
                if name in row and not isinstance(row[name], bool):
                    raise ValueError('遗物策略开关格式无效')
            for name in ('special_shop_floor', 'special_shop_reserve', 'refresh_cost_fallback', 'one_star_reference_price'):
                if name in row:
                    _number(row[name], 0, 10**9)
    elif key == 'guilds':
        for row in value:
            if (set(row) - {'id', 'guild_id', 'name', 'enabled', 'roles'}
                    or type(row.get('guild_id')) is not int or row['guild_id'] not in GUILD_IDS):
                raise ValueError('公会配置字段无效')
            roles = row.get('roles', [])
            if not isinstance(roles, list) or len(roles) > 3 or any(not isinstance(name, str) for name in roles):
                raise ValueError('每个公会最多选择3名角色')
            if not isinstance(row.get('enabled', True), bool):
                raise ValueError('公会启用状态无效')
    elif key == 'runtime':
        if set(value) - set(RUNTIME_LIMITS):
            raise ValueError('运行参数包含设备、账号或不支持同步的字段')
        for name, item in value.items():
            rule = RUNTIME_LIMITS[name]
            if rule is bool:
                if not isinstance(item, bool):
                    raise ValueError('运行开关必须为布尔值')
            elif rule is str:
                if item not in ('自动（MuMu IPC优先）', 'MuMu IPC', 'ADB', '窗口截图'):
                    raise ValueError('未知截图方式')
            else:
                _number(item, *rule)
    return value


def extract_dataset(key, payload):
    spec = DATASETS[key]
    value = copy.deepcopy(payload.get(spec.field, [] if spec.identity else {}))
    if key == 'runtime':
        value = {name: item for name, item in value.items() if name in RUNTIME_LIMITS}
    return value


def put_dataset(key, payload, value):
    spec = DATASETS[key]
    if key == 'runtime':
        monitor = payload.setdefault('monitor', {})
        for name in RUNTIME_LIMITS:
            monitor.pop(name, None)
        monitor.update(copy.deepcopy(value))
    else:
        payload[spec.field] = copy.deepcopy(value)


def read_local(root, keys=None):
    result, files = {}, {}
    for key in keys or DATASETS:
        name = DATASETS[key].filename
        if name not in files:
            path = Path(root) / 'config' / name
            files[name] = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
            if not isinstance(files[name], dict):
                raise ValueError(f'{name}顶层必须为对象')
        result[key] = extract_dataset(key, files[name])
    return result


def public_bundle(root):
    return {'schema': 1, 'datasets': {key: validate_dataset(key, value) for key, value in read_local(root).items()}}


def validate_bundle(payload):
    if not isinstance(payload, dict) or payload.get('schema') != 1 or not isinstance(payload.get('datasets'), dict):
        raise ValueError('不是支持的页面数据文件')
    if not payload['datasets'] or set(payload['datasets']) - set(DATASETS):
        raise ValueError('页面数据为空或包含未知页面')
    result = {key: validate_dataset(key, value) for key, value in payload['datasets'].items()}
    return {'schema': 1, 'datasets': result, 'revision': fingerprint(result)}


def data_url(update_url):
    parts = urlsplit(str(update_url).strip())
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
        raise ValueError('请输入有效的 http/https 数据地址')
    return urlunsplit((parts.scheme, parts.netloc, '/api/config-data', '', ''))


def download_bundle(url):
    parts = urlsplit(str(url).strip())
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
        raise ValueError('请输入有效的 http/https 数据地址')
    try:
        with urlopen(Request(url, headers={'Accept': 'application/json'}), timeout=15) as response:
            raw = response.read(MAX_DATA_BYTES + 1)
    except HTTPError as exc:
        raise ValueError('服务端尚未提供页面数据，请更新服务端' if exc.code == 404 else f'数据读取失败：HTTP {exc.code}') from exc
    except URLError as exc:
        raise ValueError(f'无法连接数据服务器：{exc.reason}') from exc
    if len(raw) > MAX_DATA_BYTES:
        raise ValueError('页面数据超过8 MiB')
    try:
        return validate_bundle(json.loads(raw.decode('utf-8-sig')))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('服务器返回的页面数据不是有效JSON') from exc


def _entries(key, value):
    if DATASETS[key].identity:
        return {entry_key(key, row): row for row in value}
    return dict(value)


def _entry_hash(key, value):
    if key == 'presets':
        value = {name: item for name, item in value.items() if name != 'id'}
    def canonical(item):
        # Tk numeric editors save floats; JSON publishers may write integers.
        # Compare their values so merely saving 20 as 20.0 is not a local edit.
        if isinstance(item, float) and math.isfinite(item) and item.is_integer():
            return int(item)
        if isinstance(item, dict):
            return {name: canonical(child) for name, child in item.items()}
        if isinstance(item, list):
            return [canonical(child) for child in item]
        return item
    return fingerprint(canonical(value))


def seed_baseline(datasets):
    return {key: {identity: {'hash': _entry_hash(key, row), 'local_key': identity}
                  for identity, row in _entries(key, value).items()} for key, value in datasets.items()}


def load_baseline(root, source):
    directory = Path(root) / 'config'
    state_path = directory / 'data_sync_state.json'
    state = json.loads(state_path.read_text(encoding='utf-8-sig')) if state_path.exists() else {}
    if source in state.get('sources', {}):
        return copy.deepcopy(state['sources'][source])
    seed = directory / 'data_sync_baseline.json'
    return json.loads(seed.read_text(encoding='utf-8-sig')).get('datasets', {}) if seed.exists() else {}


def merge_dataset(key, local, remote, baseline=None, mode='incremental'):
    if mode not in ('incremental', 'replace'):
        raise ValueError('未知数据更新模式')
    validate_dataset(key, remote)
    baseline = copy.deepcopy(baseline or {})
    current, incoming = _entries(key, local), _entries(key, remote)
    counts = dict(added=0, updated=0, kept=0, same=0, removed=0)
    result = copy.deepcopy(current)
    used = set()
    for identity, item in incoming.items():
        prior = baseline.get(identity, {})
        local_key = prior.get('local_key', identity)
        old = current.get(local_key)
        if old is None and DATASETS[key].identity and key in ('presets', 'roles', 'relic_strategies'):
            matches = [(k, row) for k, row in current.items() if row.get('name') == item.get('name')]
            if len(matches) == 1:
                local_key, old = matches[0]
        if local_key in used:
            raise ValueError('多个服务器条目对应同一本地条目')
        used.add(local_key)
        same = old is not None and _entry_hash(key, old) == _entry_hash(key, item)
        if mode == 'incremental' and not same:
            if (old is None and identity in baseline) or (old is not None and _entry_hash(key, old) != prior.get('hash')):
                counts['kept'] += 1
                continue
        adopted = copy.deepcopy(item)
        if key == 'presets' and old is not None:
            adopted['id'] = old['id']
        result[local_key] = adopted
        baseline[identity] = {'hash': _entry_hash(key, adopted), 'local_key': local_key}
        counts['same' if same else 'added' if old is None else 'updated'] += 1
    if mode == 'replace':
        counts['removed'] = len(set(current) - used)
        # Replacement follows server order and removes local-only entries.
        result = {}
        baseline = {}
        for identity, item in incoming.items():
            result[identity] = copy.deepcopy(item)
            baseline[identity] = {'hash': _entry_hash(key, item), 'local_key': identity}
    else:
        counts['kept'] += len(set(current) - used)
    value = list(result.values()) if DATASETS[key].identity else result
    return value, baseline, counts


def plan_updates(local, remote, baseline, keys, mode):
    result, state, counts = {}, copy.deepcopy(baseline), {}
    for key in keys:
        if key not in remote:
            raise ValueError(f'服务器尚未发布{DATASETS[key].label}')
        result[key], state[key], counts[key] = merge_dataset(key, local[key], remote[key], state.get(key), mode)
    return result, state, counts


def apply_updates(root, source, expected_local, values, baseline, expected_baseline):
    """Validate every selected page, back up, then atomically replace each file."""
    root = Path(root)
    for key, value in values.items():
        validate_dataset(key, value, resource_paths=key != 'roles')
        if key == 'roles':
            previous_roles = _entries(key, expected_local[key])
            for row in value:
                old = previous_roles.get(entry_key(key, row), {})
                if row.get('templates', {}) != old.get('templates', {}) or row.get('template', '') != old.get('template', ''):
                    for path in [*row.get('templates', {}).values(), row.get('template', '')]:
                        _resource(path)
    with configuration_lock(root / 'config'):
        if read_local(root, values) != expected_local or load_baseline(root, source) != expected_baseline:
            raise ValueError('本地数据在预览后已变化，请重新检查；未替换任何页面')
        paths = {root / 'config' / DATASETS[key].filename for key in values}
        state_path = root / 'config/data_sync_state.json'
        paths.add(state_path)
        originals = {path: path.read_bytes() if path.exists() else None for path in paths}
        payloads = {path: json.loads(raw.decode('utf-8-sig')) if raw else {} for path, raw in originals.items()}
        for key, value in values.items():
            put_dataset(key, payloads[root / 'config' / DATASETS[key].filename], value)
        teams = payloads.get(root / 'config/team_presets.json')
        if teams is not None:
            ids = {row['id'] for row in teams.get('preset_teams', [])}
            runtime = teams.get('preset_team_runtime', {})
            if runtime.get('manual_team_id') and runtime['manual_team_id'] not in ids:
                runtime['manual_team_id'] = ''
        relics = payloads.get(root / 'config/relic_catalog.json')
        if relics is not None:
            ids = {row['id'] for row in relics.get('relic_strategies', [])}
            runtime = relics.get('relic_strategy_runtime', {})
            if runtime.get('active_strategy_id') and runtime['active_strategy_id'] not in ids:
                runtime['active_strategy_id'] = ''
        state = payloads[state_path]
        state.setdefault('sources', {})[source] = copy.deepcopy(baseline)
        state['schema'] = 1
        backup = root / '.updates/data-backups' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])
        backup.mkdir(parents=True)
        for path, raw in originals.items():
            if raw is not None:
                (backup / path.name).write_bytes(raw)
        atomic_json(backup / 'manifest.json', {'source': source, 'datasets': list(values),
                                             'absent': [path.name for path, raw in originals.items() if raw is None]})
        written = []
        try:
            for path in sorted(paths):
                atomic_json(path, payloads[path]); written.append(path)
        except Exception:
            for path in reversed(written):
                raw = originals[path]
                if raw is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, raw)
            raise
    return backup


def merge_shared_changes(memory_before, local, disk_before, disk):
    """An unrelated save in an old window must never undo a data download."""
    if local == memory_before or local == disk:
        return disk if disk is _MISSING else copy.deepcopy(disk)
    if disk == disk_before:
        return local if local is _MISSING else copy.deepcopy(local)
    if all(isinstance(value, dict) for value in (memory_before, local, disk_before, disk)):
        result = {}
        for key in set(memory_before) | set(local) | set(disk_before) | set(disk):
            value = merge_shared_changes(memory_before.get(key, _MISSING), local.get(key, _MISSING),
                                         disk_before.get(key, _MISSING), disk.get(key, _MISSING))
            if value is not _MISSING:
                result[key] = value
        return result
    raise ValueError('另一个窗口已修改此页面数据，请重新打开助手后再编辑；已有数据未覆盖')
