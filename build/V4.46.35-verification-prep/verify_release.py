"""Audit the two EXEs and both offline update artifacts against the public baseline."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import marshal
from pathlib import Path
import shutil
import sys
import tempfile
import types
from zipfile import ZipFile

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app_update import APP_ID, MAIN_EXECUTABLE, MANAGER_EXECUTABLE, VERSION_FILE, file_hash, validate_manifest
from build_incremental_update import INSTALLER_PATH, delta_inventory, inventory
from release_config import portable_config, validate_release_config
from timing_settings_page import GROUPS, MONITOR_TIMING_KEYS
from verify_route_replay import TIMING_PROBE, ROLE_CHOICE_DEFAULTS

COMMON_MODULES = {'account_tickets', 'account_settings_copy', 'settlement_history', 'multi_instance',
                  'config_data_sync', 'runtime_support', 'app_update'}
ASSISTANT_MODULES = {'native_opening', 'native_opening_page', 'native_game_session', 'labyrinth_proxy',
                     'labyrinth_score', 'device_proxy_cleanup', 'labyrinth_certificate', 'page_navigation',
                     'cn_role_updates', 'labyrinth_events', 'labyrinth_route_return', 'timing_settings_page',
                     'opening_settings_page', 'lanly_settings_page', 'data_update_page'}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def normalized(code):
    constants = tuple(normalized(v) if isinstance(v, types.CodeType) else v for v in code.co_consts)
    return code.replace(co_filename='<source>', co_firstlineno=1, co_linetable=b'', co_consts=constants)


def verify_module(name, code):
    source = (ROOT / (name + '.py')).read_bytes()
    built = compile(source, name + '.py', 'exec', dont_inherit=True, optimize=0)
    check(normalized(built) == normalized(code), 'Frozen bytecode differs: ' + name)
    return hashlib.sha256(source).hexdigest()


def old_updater(executable):
    archive = CArchiveReader(str(executable))
    code = archive.open_embedded_archive('PYZ.pyz').extract('app_update')
    module = types.ModuleType('old_packaged_app_update')
    exec(code, module.__dict__)
    return module


def frozen_code(executable, *, manager, version):
    archive = CArchiveReader(str(executable))
    pyz = archive.open_embedded_archive('PYZ.pyz')
    entry = 'multi_account_manager_app' if manager else 'liming_maze_assistant'
    checks = {'CArchive/' + entry: verify_module(entry, marshal.loads(archive.extract(entry)))}
    expected = COMMON_MODULES if manager else COMMON_MODULES | ASSISTANT_MODULES
    check(expected.issubset(pyz.toc), 'Missing required modules: ' + str(expected.difference(pyz.toc)))
    for source in sorted(ROOT.glob('*.py')):
        if source.stem in pyz.toc:
            checks['PYZ/' + source.stem] = verify_module(source.stem, pyz.extract(source.stem))
    check(old_updater(executable).APP_VERSION == version, 'Wrong EXE version: ' + executable.name)
    return {'executable': executable.name, 'sha256': file_hash(executable), 'module_source_sha256': checks}


def runtime_reports(version, build, target):
    results = {}
    for name, pattern in [('assistant', 'runtime-check/runtime_check_*.json'),
                          ('manager', 'manager-runtime-check/manager_runtime_check_*.json')]:
        paths = sorted(build.glob(pattern), key=lambda p: p.stat().st_mtime)
        check(bool(paths), 'No runtime report found: ' + pattern)
        path = paths[-1]
        data = read_json(path)
        check(data['ok'] is True and data['version'] == 'V' + version, 'Bad runtime report: ' + str(path))
        if name == 'assistant':
            check('123' in data['ocr_text'] and data['ocr_worker_stopped'] is True, 'OCR check failed')
            check(Path(data['runtime_dir']).resolve() == (target / '_internal').resolve(), 'Wrong checked client')
        else:
            for key in ('account_tickets_column', 'account_tickets_refresh', 'reserved_tickets_column',
                        'update_installer_prepare', 'isolated_copy_once_migration', 'manager_waits_for_assistants',
                        'no_game_or_ocr_engine_loaded'):
                check(data.get(key) is True, 'Manager check failed: ' + key)
        results[name] = {'file': str(path.relative_to(ROOT)), 'sha256': file_hash(path), 'result': data}
    return results


def stream_hash(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(chunk)
    return digest.hexdigest()


def package_metadata(path):
    fields = path.with_suffix('.zip.sha256').read_text(encoding='utf-8-sig').strip().split(maxsplit=1)
    digest = file_hash(path)
    check(fields == [digest, path.name], 'Package checksum file mismatch: ' + path.name)
    return {'file': str(path.relative_to(ROOT)), 'bytes': path.stat().st_size, 'sha256': digest}


def package_entries(archive):
    # ZIP created by Windows Compress-Archive can use backslashes.
    names = {}
    for item in archive.infolist():
        name = item.filename.replace('\\', '/')
        if item.is_dir() or name.endswith('/'):
            continue
        check(name not in names, 'Duplicate ZIP member: ' + name)
        names[name] = item
    check(archive.testzip() is None, 'ZIP CRC verification failed')
    return names


def verify_full(target):
    archive_path = target.parent / (target.name + '.zip')
    metadata = package_metadata(archive_path)
    files = {p.relative_to(target).as_posix(): p for p in target.rglob('*') if p.is_file()}
    with ZipFile(archive_path) as archive:
        names = package_entries(archive)
        expected = {target.name + '/' + path for path in files}
        check(set(names) == expected, 'Full ZIP file set differs: ' + str(sorted(expected ^ names.keys())[:12]))
        for name, path in files.items():
            info = names[target.name + '/' + name]
            check(info.file_size == path.stat().st_size, 'Full ZIP size differs: ' + name)
            with archive.open(info) as stream:
                check(stream_hash(stream) == file_hash(path), 'Full ZIP payload differs: ' + name)
    return dict(metadata, files=len(files), crc_verified=True, all_release_bytes_verified=True)


def verify_incremental(base, target, version, base_version, notes):
    folder = target.parent / (target.name + '_update')
    latest = read_json(folder / 'latest.json')
    metadata = latest['package']
    path = folder / f'{APP_ID}_{base_version}_to_{version}.zip'
    result = package_metadata(path)
    check((result['sha256'], result['bytes']) == (metadata['sha256'], metadata['size']), 'latest.json package mismatch')
    check(metadata['url'] == path.name, 'Unexpected package URL in local release manifest')
    client = old_updater(base / MAIN_EXECUTABLE)
    manager = old_updater(base / MANAGER_EXECUTABLE)
    with ZipFile(path) as archive:
        names = package_entries(archive)
        manifest = json.loads(archive.read('manifest.json'))
        check({**manifest, 'package': metadata} == latest, 'Embedded manifest differs from latest.json')
        for validate in (validate_manifest, client.validate_manifest, manager.validate_manifest):
            validate(manifest)
            validate(latest)
        check(manifest['version'] == version and manifest['base_version'] == base_version, 'Incorrect update version pair')
        check(manifest['notes'].strip() == notes.read_text(encoding='utf-8-sig').strip(), 'Incorrect release notes')
        old = delta_inventory(inventory(base))
        new = delta_inventory(inventory(target))
        expected = {p for p in new if p == INSTALLER_PATH or p not in old or new[p]['sha256'] != old[p]['sha256']}
        files = {row['path']: row for row in manifest['files']}
        removed = {row['path']: row for row in manifest['delete']}
        check(files.keys() == expected and removed.keys() == old.keys() - new.keys(), 'Incomplete incremental delta')
        check({MAIN_EXECUTABLE, MANAGER_EXECUTABLE, VERSION_FILE, INSTALLER_PATH} <= files.keys(),
              'Missing an executable, version record or bootstrap installer')
        check(not any(name.split('/')[0].lower() in {'config', 'data', 'logs', '.updates'}
                      for name in files.keys() | removed.keys()), 'Update touches local state')
        check(names.keys() == {'manifest.json', *('files/' + p for p in files)}, 'Extra or missing incremental payloads')
        for name, row in files.items():
            check(row['size'] == new[name]['size'] and row['sha256'] == new[name]['sha256'], 'New digest differs: ' + name)
            check(row['previous_sha256'] == old.get(name, {}).get('sha256'), 'Previous digest differs: ' + name)
            with archive.open(names['files/' + name]) as stream:
                check(stream_hash(stream) == row['sha256'], 'Packaged delta bytes differ: ' + name)
        for name, row in removed.items():
            check(row['previous_sha256'] == old[name]['sha256'], 'Deleted base file digest differs: ' + name)
        for name in (*files, *removed):
            client.managed_path(name)
            manager.managed_path(name)
    # The base EXEs must be able to stage the real package and verify it against
    # the exact old files. Use an isolated directory instead of altering dist.
    with tempfile.TemporaryDirectory(prefix='verify-base-update-') as directory:
        scratch = Path(directory)
        for name in (files.keys() | removed.keys()) & old.keys():
            previous = scratch / name
            previous.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base / name, previous)
        stage, _ = client.stage_package(path, scratch, expected=latest)
        for updater in (client, manager):
            check(updater.verify_install(scratch, stage)['version'] == version, 'Old EXE stage verification failed')
    return dict(result, changed=sorted(files), deleted=sorted(removed), crc_verified=True,
                validated_by_both_base_exes=True, staged_and_verified_by_base_updaters=True,
                matched_full_new_and_base_inventory=True)


def verify_fixed_features(target, config_source, base):
    settings = {}
    for name in ('role_weights.json', 'battle_analysis_units.json', 'system.json', 'autopcr.json'):
        settings[name] = read_json(target / 'config' / name)
        original = read_json(config_source / 'config' / name)
        check(original == read_json(base / 'config' / name), 'Source differs from public baseline: ' + name)
        check(settings[name] == portable_config(name, original), 'Wrong public configuration source: ' + name)
    keys = [field.key for _, fields, _ in GROUPS for field in fields]
    check(len(GROUPS) == 4 and len(keys) == 21 and set(keys) == set(TIMING_PROBE),
          'Timing page must expose exactly the expected 21 fields')
    check(set(MONITOR_TIMING_KEYS) == set(keys) - {'max_age_seconds', 'recovery_click_interval_ms'},
          'Timing fields mapped to wrong configuration sections')
    system = settings['system.json']
    check('timing_settings' not in system['menu_visibility']['hidden_tabs'], 'Page 28 is hidden')
    values = {key: system['monitor'].get(key, ROLE_CHOICE_DEFAULTS.get(key)) for key in MONITOR_TIMING_KEYS}
    values['max_age_seconds'] = system['route_plan']['progress_source']['max_age_seconds']
    values['recovery_click_interval_ms'] = settings['autopcr.json']['autopcr']['recovery_click_interval_ms']
    for _, fields, _ in GROUPS:
        for field in fields:
            check(field.low <= values[field.key] <= field.high, 'Invalid release setting: ' + field.key)
    roles = [r for r in settings['role_weights.json']['roles'] if r.get('db_unit_id') == 136401]
    check(len(roles) == 1, 'Missing or duplicated new role')
    role = roles[0]
    check((role['name'], role['attr'], role['profession'], role['labyrinth_enhance_id']) ==
          ('优衣（圣诞节）', '火', '坦克', 1001), 'Incorrect CN role data')
    unit = settings['battle_analysis_units.json']['units']['136401']
    check((unit['name'], unit['attribute'], unit['profession'], unit['attackType']) ==
          (role['name'], role['attr'], role['profession'], 'magic'), 'Wrong battle data for new role')
    points = settings['system.json']['monitor']['event_recognition']['click_points_by_type']['slot_machine_gamble_stage_3']
    check(points == [[295, 388], [536, 388]], 'Shipped final-slot event uses wrong default positions')
    added = [r for r in settings['role_weights.json']['roles'] if r.get('db_unit_id') == 136301]
    check(len(added) == 1 and added[0]['profession'] == '增益' and added[0]['attr'] == '水'
          and added[0]['labyrinth_enhance_id'] == 1001 and added[0]['weight'] == 50,
          'New CN role incorrect')
    check(settings['battle_analysis_units.json']['units']['136301'] == dict(
          name='美空（圣诞节）', attribute='水', attackType='magic', profession='增益'), 'Misora analysis data')
    check(settings['role_weights.json']['roles']
          == read_json(base / 'config/role_weights.json')['roles'], 'Existing roles changed')
    click = settings['system.json']['monitor']['click_points']
    previous = read_json(base / 'config/system.json')['monitor']['click_points']
    direct = {'route_return_target_'+row: {'x':416, 'y':y}
              for row,y in [('up',126), ('middle',247), ('down',365)]}
    check(click == {**previous, **direct}, 'Click calibration differs from public defaults')
    for template in ('unit/icon_unit_136411.png', 'unit/icon_unit_136431.png',
                     'unit/icon_unit_136311.png', 'unit/icon_unit_136331.png'):
        check(file_hash(target / template) == file_hash(ROOT / template), 'Wrong template: ' + template)
    forbidden = [path.relative_to(target).as_posix() for path in target.rglob('*') if path.is_file() and
                 (path.suffix.lower() == '.db' or path.name.lower() in {'download_latest_db.bat', 'download_latest_jp_db.bat'}
                  or path.suffixes[-2:] == ['.db', '.br'])]
    check(not forbidden, 'Database or standalone downloader found in distributable: ' + str(forbidden))
    return {'timing_page_visible': True, 'timing_groups': [title for title, _, _ in GROUPS],
            'timing_settings': values, 'timing_count': len(keys), 'existing_cn_unit': 136301,
            'role_and_battle_metadata': True, 'event_3316_default_buttons': points,
            'route_return_points': direct, 'all_previous_click_points_unchanged': True,
            'both_role_portraits_match': True, 'excluded_standalone_databases_and_scripts': True}


def verify_release(args):
    version, base_version = args.version, args.base_version
    target = ROOT / 'dist' / ('V' + version)
    base = ROOT / 'dist' / ('V' + base_version)
    work = ROOT / 'build' / target.name
    report = {'version': version, 'base_version': base_version, 'checked_at': datetime.now(timezone.utc).isoformat()}
    info = read_json(target / VERSION_FILE)
    prior = read_json(base / VERSION_FILE)
    check(info['version'] == version and info['channel'] == prior['channel'] and prior['version'] == base_version,
          'Client metadata does not match release parameters')
    if args.phase in ('frozen', 'all'):
        report['frozen'] = [frozen_code(target / exe, manager=manager, version=version)
                            for exe, manager in ((MAIN_EXECUTABLE, False), (MANAGER_EXECUTABLE, True))]
        sidecars = {}
        for path in target.glob('*.py'):
            digest = file_hash(path)
            check(file_hash(ROOT / path.name) == digest, 'Loose release module differs: ' + path.name)
            sidecars[path.name] = digest
        check('labyrinth_mitm_addon.py' in sidecars, 'Proxy addon missing')
        report['loose_source_sha256'] = sidecars
        report['runtime'] = runtime_reports(version, work, target)
    if args.phase in ('packages', 'all'):
        report['full'] = verify_full(target)
        report['incremental'] = verify_incremental(base, target, version, base_version,
                                                   ROOT / 'build' / (target.name + '-release-notes.txt'))
        report['public_config_validation'] = validate_release_config(target)
        config_source = ROOT / 'build' / (target.name + '-config-source')
        report['config_source'] = config_source.relative_to(ROOT).as_posix()
        report['fixed_features'] = verify_fixed_features(target, config_source, base)
        base_configs = read_json(base / 'release_config_manifest.json')
        configs = read_json(target / 'release_config_manifest.json')
        check(base_configs['guild_initial_profiles'] == configs['guild_initial_profiles']
              and base_configs['shop_catalog'] == configs['shop_catalog'], 'Public guild/shop data differs')
        for name, digest in configs['config_sha256'].items():
            check(file_hash(target / 'config' / name) == digest, 'Config manifest hash differs: ' + name)
        report['changed_public_configs'] = sorted(k for k in base_configs['config_sha256'].keys() | configs['config_sha256'].keys()
                                                   if configs['config_sha256'].get(k) != base_configs['config_sha256'].get(k))
    report['ok'] = True
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    parser.add_argument('--base-version', required=True)
    parser.add_argument('--phase', choices=('all', 'frozen', 'packages'), default='all')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = verify_release(args)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'ok': True, 'phase': args.phase, 'report': str(args.output)}, ensure_ascii=False))
