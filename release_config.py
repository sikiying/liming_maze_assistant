"""Export portable release settings without modifying the developer's config."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
from pathlib import Path

from opening_settings_page import native_opening_settings
from role_professions import normalize_role_profession
from guild_initial_roles import (
    GUILD_INITIAL_CONFIG_FILE, GUILD_INITIAL_CONFIG_KEYS, ensure_guild_initial_profiles,
)
from lanly_settings import DEFAULT_SETTINGS as LANLY_DEFAULT_SETTINGS, validate_settings as validate_lanly_settings


RESOURCE_DIRS = ('assets/', 'unit/', 'relic_icons/', 'reward_icons/')

# Account names and IDs are private too. Apply this to every config fragment,
# including legacy/nested fields, without touching strategy names or game IDs.
PRIVATE_CONFIG_KEYS = {
    'account', 'accounts', 'savedaccounts', 'nativeaccounts', 'accountlist',
    'accountalias', 'nativeaccountalias', 'autopcraccountalias', 'selectedaccount',
    'lastaccount', 'accountname', 'username', 'nativeusername', 'loginusername',
    'userid', 'uid', 'viewerid', 'playerid', 'channeluserid', 'channelusername',
    'qq', 'password', 'loginpassword', 'gamepassword', 'nativepassword',
    'accesskey', 'token', 'accesstoken', 'refreshtoken', 'servicetoken',
    'sessionid', 'sessionkey', 'sessiontoken', 'channeltoken', 'cookie', 'cookies',
    'logincache', 'credentialcache', 'credentials', 'savedcredentials',
}


def _private_key(key):
    return re.sub(r'[^a-z0-9]', '', str(key).lower()) in PRIVATE_CONFIG_KEYS


def _without_accounts(value):
    if isinstance(value, dict):
        return {key: ({} if isinstance(item, dict) else [] if isinstance(item, list) else '')
                if _private_key(key) else _without_accounts(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_accounts(item) for item in value]
    return value


def _check_accounts(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if _private_key(key) and item not in ('', None, [], {}):
                # Never echo a private value or an account alias used as a key.
                raise ValueError('Release contains saved account identity or login credentials')
            _check_accounts(item)
    elif isinstance(value, list):
        for item in value:
            _check_accounts(item)


def validate_release_privacy(client: Path):
    """Reject stale runtime files; never delete the user's original accounts."""
    forbidden_dirs = {'accounts', '.liming_maze_assistant', '.mitmproxy'}
    forbidden_files = {'accounts.json', 'credentials.json', 'login_cache.json',
                       'liming_maze_config.json'}
    for path in client.rglob('*'):
        parts = tuple(part.lower() for part in path.relative_to(client).parts)
        if (any(part in forbidden_dirs for part in parts) or
                path.name.lower() in forbidden_files or '.dpapi' in path.name.lower()):
            raise ValueError('Release contains an account store or legacy private configuration')
        if path.is_file() and path.suffix.lower() in {'.db', '.sqlite', '.sqlite3'}:
            raise ValueError('发布包不包含数据库文件，请使用JSON配置')
        if path.is_file() and parts[0] in {'data', 'logs', 'cache'}:
            raise ValueError('Release contains local runtime data or login caches; use a fresh output directory')


def _strings(value, key=''):
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _strings(item, f'{key}.{name}' if key else name)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, f'{key}[{index}]')
    elif isinstance(value, str):
        yield key, value


def portable_config(name: str, original: dict) -> dict:
    """Keep strategies/calibration; remove machine locations and session state."""
    data = copy.deepcopy(original)
    if name == 'system.json':
        monitor = data.setdefault('monitor', {})
        monitor.update(adb_path='adb/adb.exe', mumu_path='', serial='', connect_address='', auto_login_enabled=True)
        lanly = {key: monitor.get(key, default) for key, default in LANLY_DEFAULT_SETTINGS.items()}
        # These are installation seeds, not an export of the developer's
        # shared switch or private service address. Existing user settings are
        # preserved by the separate copy-once migration/update workflows.
        lanly.update(lanly_use_gpu=False, lanly_endpoint='')
        try:
            monitor.update(validate_lanly_settings(lanly))
        except (ValueError, RuntimeError) as exc:
            raise ValueError('第27页 Lanly109 发布配置无效：' + str(exc)) from exc
        monitor['team_decision_source'] = 'lanly109'
        database = data.setdefault('database', {})
        database.update(main_db_path='', cn_db_path='', hoshino_data_path='',
                        name_cache_path='priwiki_character_names.json',
                        hoshino_cache_path='hoshino_character_names.json')
        route = data.setdefault('route_plan', {})
        route['manual_region'] = 0
        route['step_by_region'] = {str(area): 1 for area in range(1, 6)}
        route['player_step_by_region'] = {str(area): 0 for area in range(1, 6)}
        progress = route.setdefault('progress_source', {})
        progress.update(file='logs/labyrinth_progress.json', capture_mode='proxy', proxy_enabled=True)
        for obsolete in ('apk_path', 'parse_in_emulator'):
            progress.pop(obsolete, None)
    elif name == 'lanly_gpu.json':
        data = {'schemaVersion': 1, 'useGpu': False}
    elif name == 'autopcr.json':
        account = native_opening_settings(data.get('autopcr', {}))
        data['autopcr'] = account
        for field in ('qq', 'account_alias', 'native_account_alias', 'native_username',
                      'password', 'login_password', 'game_password', 'access_key', 'token'):
            if field in account:
                account[field] = ''
    elif name == 'relic_catalog.json':
        runtime = data.get('shop_runtime')
        if isinstance(runtime, dict):
            runtime.pop('has_discount_node_25', None)
            runtime.pop('is_relief_center_10', None)
    elif name == 'role_weights.json':
        for role in data.get('roles', []):
            if isinstance(role, dict) and 'profession' in role:
                role['profession'] = normalize_role_profession(role['profession'])
        data['owned_role_keys'] = []
        data['profession_owned_counts'] = {key: 0 for key in data.get('profession_owned_counts', {})}
    elif name == 'team_presets.json':
        data.setdefault('preset_team_runtime', {})['current_ex_stage'] = ''
    return _without_accounts(data)


def validate_release_config(client: Path, *, expected_guild_profiles=None) -> dict:
    """Fail the build on developer paths or missing configured resources."""
    files = sorted((client / 'config').rglob('*.json'))
    if not files:
        raise ValueError('Release config directory is empty')
    validate_release_privacy(client)
    resource_count = 0
    missing_optional_icons = []
    effective = {}
    for file in files:
        data = json.loads(file.read_text(encoding='utf-8-sig'))
        effective.update(data)
        _check_accounts(data)
        optional_icons = {}
        if file.name == 'shop_character_products.json':
            for index, row in enumerate(data.get('shop_character_products', [])):
                product_id = row.get('id', 0)
                if (row.get('icon_optional') is True and row.get('db_name')
                        and isinstance(product_id, int) and product_id > 0):
                    optional_icons[f'shop_character_products[{index}].icon'] = (
                        f'reward_icons/icon_labyrinth_icon_summon_unit_{product_id}.png')
        for key, text in _strings(data):
            if Path(text).is_absolute() or (len(text) >= 3 and text[1:3] in (':/', ':\\')):
                raise ValueError(f'{file.name}:{key} contains an absolute machine path')
            normalized = text.replace('\\', '/')
            if normalized.startswith(RESOURCE_DIRS):
                path = (client / normalized).resolve()
                if not path.is_relative_to(client.resolve()):
                    raise ValueError(f'{file.name}:{key} references a missing release resource: {text}')
                if not path.is_file():
                    # A DB-only product's suggested thumbnail is optional.
                    # Explicitly configured icons and all templates must exist.
                    if optional_icons.get(key) == normalized:
                        missing_optional_icons.append(normalized)
                        continue
                    raise ValueError(f'{file.name}:{key} references a missing release resource: {text}')
                resource_count += 1
    for name in ('adb/adb.exe', 'priwiki_character_names.json'):
        if not (client / name).is_file():
            raise ValueError(f'Required release resource is missing: {name}')
    guild_file = client / 'config' / GUILD_INITIAL_CONFIG_FILE
    if not guild_file.is_file():
        raise ValueError('发布包缺少第7页公会角色配置')
    guilds = json.loads(guild_file.read_text(encoding='utf-8-sig'))
    normalized = copy.deepcopy(guilds)
    normalized['roles'] = effective.get('roles', [])
    ensure_guild_initial_profiles(normalized)
    if guilds.get('guild_initial_profiles') != normalized['guild_initial_profiles']:
        raise ValueError('发布包第7页公会角色配置不完整')
    manifest_path = client / 'release_config_manifest.json'
    if expected_guild_profiles is None and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
        expected_guild_profiles = manifest.get('guild_initial_profiles')
    if expected_guild_profiles is not None and guilds['guild_initial_profiles'] != expected_guild_profiles:
        raise ValueError('发布包第7页公会角色与导出时的选择不一致，已停止打包')
    system = json.loads((client / 'config' / 'system.json').read_text(encoding='utf-8-sig'))
    monitor = system.get('monitor', {})
    if not isinstance(monitor, dict) or not set(LANLY_DEFAULT_SETTINGS).issubset(monitor):
        raise ValueError('发布包缺少完整的第27页 Lanly109 配置')
    try:
        lanly = validate_lanly_settings(monitor)
    except (ValueError, RuntimeError) as exc:
        raise ValueError('发布包第27页 Lanly109 配置无效：' + str(exc)) from exc
    if any(type(monitor[key]) is not type(value) or monitor[key] != value for key, value in lanly.items()):
        raise ValueError('发布包第27页 Lanly109 配置未采用规范类型')
    if (monitor.get('team_decision_source') != 'lanly109' or monitor['lanly_use_gpu'] is not False
            or monitor['lanly_endpoint'] != ''):
        raise ValueError('发布包应默认使用 Lanly109、关闭 GPU 并使用内置服务')
    gpu_file = client / 'config' / 'lanly_gpu.json'
    if not gpu_file.is_file():
        raise ValueError('发布包缺少全局 GPU 初始配置')
    gpu = json.loads(gpu_file.read_text(encoding='utf-8-sig'))
    if (not isinstance(gpu, dict) or set(gpu) != {'schemaVersion', 'useGpu'}
            or type(gpu.get('schemaVersion')) is not int or gpu['schemaVersion'] != 1
            or gpu.get('useGpu') is not False):
        raise ValueError('发布包全局 GPU 初始配置必须显式关闭且不包含账户状态')
    return {'config_files': len(files), 'resource_references': resource_count, 'account_privacy_checked': True,
            'lanly_settings_checked': True, 'lanly_decision_source': 'lanly109', 'lanly_gpu_default': False,
            'guild_initial_selected_roles': sum(bool(name) for row in guilds['guild_initial_profiles']
                                               for name in row['roles']),
            'missing_optional_catalog_icons': missing_optional_icons}


def shop_configuration_signature(data: dict) -> dict:
    """Compare effective UI types and purchase policy, not just copied JSON."""
    from liming_maze_assistant import (
        shop_character_products, shop_product_types, active_shop_product_types, shop_catalog_prices,
        DEFAULT_SHOP_RELIC_MARK_PRIORITY,
    )
    types = shop_product_types(data)
    known_ids = {row['id'] for row in types}
    strategies = []
    for strategy in data.get('relic_strategies', []):
        selected = strategy.get('shop_product_type_ids', [])
        missing = set(selected) - known_ids if isinstance(selected, list) else set()
        if missing:
            raise ValueError(f"策略「{strategy.get('name', '')}」所选商品类型没有有效目录数据：{', '.join(sorted(missing))}")
        strategies.append({
            'id': strategy.get('id'),
            'selected': [row['id'] for row in active_shop_product_types(data, strategy)],
            'order': strategy.get('shop_product_type_order', []),
            'relic_mark_priority': copy.deepcopy(strategy.get('shop_relic_mark_priority', list(DEFAULT_SHOP_RELIC_MARK_PRIORITY))),
            'list_prices': shop_catalog_prices(data, strategy),
        })
    return {'characters': shop_character_products(data), 'types': types, 'strategies': strategies}


def materialize_release_settings(payloads: dict, source: Path) -> tuple[dict, dict]:
    """Preserve page 7 selections and page 19's catalogue before clearing paths."""
    from liming_maze_assistant import read_shop_character_products_from_database, shop_character_products

    original = {}
    for data in payloads.values():
        original.update(copy.deepcopy(data))
    # The dedicated file owns page 7 after migration. Old team files may still
    # contain an empty or outdated copy, including an intentionally cleared row.
    if GUILD_INITIAL_CONFIG_FILE in payloads:
        guilds = payloads[GUILD_INITIAL_CONFIG_FILE]
        for key, default in zip(GUILD_INITIAL_CONFIG_KEYS, ([], {})):
            original[key] = copy.deepcopy(guilds.get(key, default))
    expected_guilds = _without_accounts(ensure_guild_initial_profiles(original))
    configured = str(original.get('database', {}).get('main_db_path', '') or '').strip()
    if configured:
        database = Path(configured).expanduser()
        if not database.is_absolute():
            database = source / database
        original['database']['main_db_path'] = str(database.resolve())
        # The database is optional input for filling old placeholder rows; it
        # is never shipped. Saved JSON must also be exportable on its own.
        # Clear an unavailable path so later lookups cannot reuse stale DB rows.
        try:
            read_shop_character_products_from_database(database, strict=True)
        except ValueError:
            original['database']['main_db_path'] = ''
    expected = shop_configuration_signature(original)
    exported = {name: portable_config(name, data) for name, data in payloads.items()}
    exported.setdefault('system.json', portable_config('system.json', {}))
    exported['lanly_gpu.json'] = portable_config('lanly_gpu.json', {})
    for data in exported.values():
        for key in GUILD_INITIAL_CONFIG_KEYS:
            data.pop(key, None)
    exported[GUILD_INITIAL_CONFIG_FILE] = portable_config(GUILD_INITIAL_CONFIG_FILE, {
        key: original[key] for key in GUILD_INITIAL_CONFIG_KEYS
    })
    if 'shop_character_products.json' in exported or expected['characters']:
        exported.setdefault('shop_character_products.json', {})['shop_character_products'] = \
            shop_character_products(original)
    combined = {}
    for data in exported.values():
        combined.update(data)
    if shop_configuration_signature(combined) != expected:
        raise ValueError('发布前后第5/19页商品名称、价格、类型或策略不一致，已停止打包')
    if combined.get('guild_initial_profiles') != expected_guilds:
        raise ValueError('发布前后第7页公会角色不一致，已停止打包')
    return exported, expected


def export_release_config(source: Path, client: Path, *, allow_missing_catalog_thumbnails=False) -> dict:
    destination = client / 'config'
    destination.mkdir(parents=True, exist_ok=True)
    payloads = {file.name: json.loads(file.read_text(encoding='utf-8-sig'))
                for file in sorted((source / 'config').glob('*.json'))
                if file.name not in {'data_sync_state.json', 'data_sync_baseline.json', 'data_update_settings.json'}}
    exported, signature = materialize_release_settings(payloads, source)
    if allow_missing_catalog_thumbnails:
        # Keep DB-backed merchandise when its standard suggested thumbnail is
        # unavailable. Custom icon paths and all recognition templates still
        # require real files. Only the fresh release copy receives this flag.
        for row in exported.get('shop_character_products.json', {}).get('shop_character_products', []):
            product_id = row.get('id', 0)
            canonical = f'reward_icons/icon_labyrinth_icon_summon_unit_{product_id}.png'
            icon = str(row.get('icon', '')).replace('\\', '/')
            if (isinstance(product_id, int) and product_id > 0 and row.get('db_name')
                    and icon == canonical and not (client / canonical).is_file()
                    and not (source / canonical).is_file()):
                row['icon_optional'] = True
                for item in signature['characters']:
                    if item['id'] == product_id:
                        item['icon_optional'] = True
    for name, data in exported.items():
        (destination / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    from config_data_sync import public_bundle, seed_baseline
    baseline = seed_baseline(public_bundle(client)['datasets'])
    (destination / 'data_sync_baseline.json').write_text(
        json.dumps({'schema': 1, 'datasets': baseline}, ensure_ascii=False, indent=2), encoding='utf-8')
    result = validate_release_config(
        client, expected_guild_profiles=exported[GUILD_INITIAL_CONFIG_FILE]['guild_initial_profiles'])
    result.update(shop_types=len(signature['types']), character_products=len(signature['characters']))
    # Keep an audit of this exact export. The running desktop can legitimately
    # save new route/owned-role state while the executable is being built.
    manifest = {'config_sha256': {
        name: hashlib.sha256((destination / name).read_bytes()).hexdigest() for name in exported
    }, 'shop_catalog': signature,
        'guild_initial_profiles': exported[GUILD_INITIAL_CONFIG_FILE]['guild_initial_profiles'],
        'validation': result}
    (client / 'release_config_manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--client', type=Path, required=True)
    parser.add_argument('--allow-missing-catalog-thumbnails', action='store_true',
                        help='保留数据库中存在但缺少标准缩略图的商品，仍校验自定义图片及识别模板')
    args = parser.parse_args()
    print('Portable release config verified:', export_release_config(args.source, args.client,
        allow_missing_catalog_thumbnails=args.allow_missing_catalog_thumbnails))
