r"""Verify the V5.1.7 full Windows release against the published V5.1.6.

Run .build_venv\Scripts\python.exe -B -X utf8 build\V5.1.7-verification-prep\verify_package.py
after both launcher self-checks and dist\V5.1.7.zip plus the .zip.sha256 file.
Pass --frozen to check only the launcher and external modules and their self-checks before zipping.
This read-only audit never builds or installs an update package.
"""
import argparse
from datetime import datetime, timezone
import json
import marshal
import os
from pathlib import Path
import sys
import tempfile
import types
from unittest.mock import patch
import importlib.util
from archive_full import (MODULES, LANLY_DOC, BASELINE_SHA256, CHANGED_MODULES, LOOSE_CHANGES,
                          LAUNCHER_SHA256, latest_code_mtime_ns, verify_layout, verify_lanly, verify_launcher)

BUILD = Path(__file__).resolve().parents[1]
ROOT = BUILD.parent
BASE_VERSION, VERSION = '5.1.6', '5.1.7'
BASE = ROOT / 'dist' / ('V' + BASE_VERSION)
TARGET = ROOT / 'dist' / ('V' + VERSION)
FAST = 'fast_verified_actions'
GRID_MODULES = {'team_grid_plan', 'team_grid_view', 'team_sort_controls'}
ROLE_MODULES = {'battle_role_rules', 'disabled_roles_page', 'cn_role_updates', 'multi_instance'}
SELECTION_MODULES = {'boss_edge_portrait', 'team_pick_receipt', 'selected_portrait_match', 'stall_diagnostics'}
SHARED_SWITCHES = {'team_portrait_settings', 'shared_toggle_settings', 'mumu_ipc_toggle'}
LANLY_SHARED = {'lanly_runtime', 'lanly_team_decision', 'lanly_settings'}
LANLY_MODULES = {'lanly_integration', 'lanly_planner'} | LANLY_SHARED
ROLE_METHODS = {'_sync_disabled_roles', '_battle_party_matches', '_battle_roles_verified'}
sys.dont_write_bytecode = True
sys.path.insert(0, str(BUILD / 'V4.46.35-verification-prep'))
import verify_release as audit
from verify_release import check, read_json, file_hash


def verify_baseline():
    previous = read_json(BUILD / (BASE.name + '-package-verification.json'))
    check(previous['ok'] is True and previous['version'] == BASE_VERSION and previous['phase'] == 'full',
          'Invalid public baseline report')
    check(previous['full']['sha256'] == BASELINE_SHA256 and audit.verify_full(BASE) == previous['full'],
          'Base distribution differs from published V5.1.6')
    verify_launcher(BASE)
    return previous


def verify_fast_actions(target):
    entry = external_code('liming_maze_assistant')
    app = next(v for v in entry.co_consts if isinstance(v, types.CodeType) and v.co_name == 'App')
    methods = {v.co_name for v in app.co_consts if isinstance(v, types.CodeType)}
    expected = {'_restart_game_process', '_team_detail_button', '_close_team_role_detail', '_monitor_start_clicked', '_start_managed_session', '_verification_busy', '_reconcile_native_opening_after_login', '_poll_automatic_login',
                '_sync_team_portrait_check', '_verified_pick_after_scroll', '_auto_team_api_scroll_page', '_auto_multi_boss_finish_formation',
                '_equipment_transition_pending', '_equipment_next_page', '_equipment_observation', '_reward_card_scope', '_reward_card_regions', '_reward_just_tapped', '_result_path_for_device', '_remember_battle_retreat', '_save_retreat_result', '_complete_failure_retreat', '_team_grid_landing_step', '_wait_route_floor_entry', '_route_floor_entry_matches',
                '_ex_retry_previous_members', '_advance_win_loot', '_win_loot_target', '_reward_popup_regions',
                '_first_team_sort', '_first_sort_context', '_close_startup_notice',
                '_shop_view_confirmed', '_route_crossed_floor', '_team_grid_step', '_verified_reward_target', '_observe_route_back_retry', '_recover_stalled_startup', '_recover_stalled_navigation', '_record_stall_evidence',
                '_shop_purchase_receipt', '_shop_can_resume', '_verify_managed_opening', '_verified_target', '_verified_shop_target', '_invalidate_fast_reuse',
                '_auto_initial_grid_batch', '_observe_team_api_view', '_auto_team_retain_members', '_auto_team_api_selection_step'}
    check(expected <= methods, 'Missing fast-action methods: ' + str(sorted(expected - methods)))
    check(ROLE_METHODS <= methods, 'Missing battle exclusion methods: ' + str(sorted(ROLE_METHODS - methods)))
    capture = next(v for v in entry.co_consts if isinstance(v, types.CodeType) and v.co_name == 'ScreenCaptureManager')
    binding = {'prepare_game_restart', '_guarded_mumu_screenshot', '_probe_mumu_instance'}
    check(binding <= {v.co_name for v in capture.co_consts if isinstance(v, types.CodeType)},
          'Missing pre-restart MuMu capture methods')
    check(any(isinstance(v, types.CodeType) and v.co_name == 'mumu_instance_for_serial'
              for v in external_code('adb_discovery').co_consts), 'Missing live MuMu instance lookup')
    numeric = set(audit.TIMING_PROBE) - {'max_age_seconds', 'recovery_click_interval_ms'}
    check(audit.MONITOR_TIMING_KEYS == numeric | {FAST}, 'Unexpected timing keys or missing fast toggle')
    return {'frozen_methods': sorted(expected), 'monitor_keys': sorted(audit.MONITOR_TIMING_KEYS),
            'mumu_capture_methods': sorted(binding), 'mumu_instance_lookup': True}


def verify_public_config(target):
    validation = audit.validate_release_config(target)
    source = BUILD / (target.name + '-config-source')
    if not source.exists():
        source = BASE
    # Keep the existing numeric range checks separate from the fast checkbox.
    with patch.object(audit, 'MONITOR_TIMING_KEYS', audit.MONITOR_TIMING_KEYS - {FAST}):
        features = audit.verify_fixed_features(target, source, BASE)
    baseline = read_json(BASE / 'release_config_manifest.json')
    manifest = read_json(target / 'release_config_manifest.json')
    for section in ('guild_initial_profiles', 'shop_catalog', 'config_sha256'):
        check(manifest[section] == baseline[section], 'Public baseline changed: ' + section)
    folder = target / 'config'
    actual = {p.relative_to(folder).as_posix(): file_hash(p) for p in folder.rglob('*') if p.is_file()}
    # The sync baseline is generated after release_config_manifest.json.
    check(actual.pop('data_sync_baseline.json') == file_hash(BASE / 'config/data_sync_baseline.json'),
          'Generated synchronization baseline changed')
    check(actual == manifest['config_sha256'], 'Public configuration hashes or file set differ')
    monitor = read_json(folder / 'system.json')['monitor']
    check(not {FAST, 'force_mumu_ipc', 'team_portrait_check_enabled'}.intersection(monitor),
          'Public config overrides a shared or default setting')
    check('disabled_role_ids' not in monitor, 'Account exclusions in public configuration')
    check(not (target / 'data/multi_instance_profiles.json').exists(), 'Account profiles inside distribution')
    return dict(public_config_validation=validation, config_source=source.relative_to(ROOT).as_posix(),
                fixed_features=features, changed_public_configs=[])


def external_code(name):
    raw = (TARGET / '_internal' / (name + '.pyc')).read_bytes()
    check(raw[:4] == importlib.util.MAGIC_NUMBER and len(raw) > 16, 'Bad Python ABI: ' + name)
    return marshal.loads(raw[16:])


def verify_frozen():
    verify_launcher(TARGET)
    info = read_json(TARGET/audit.VERSION_FILE)
    check(info['version']==VERSION and info['channel']==read_json(BASE/audit.VERSION_FILE)['channel']=='beta', 'Wrong version')
    exe = TARGET/audit.MANAGER_EXECUTABLE
    check(set(TARGET.glob('*.exe'))=={exe}, 'Unexpected program in root')
    archive = audit.CArchiveReader(str(exe))
    pyz = archive.open_embedded_archive('PYZ.pyz')
    embedded = {src.stem for src in ROOT.glob('*.py') if src.stem in pyz.toc}
    check(not embedded, 'App code in shared runtime: '+str(embedded))
    launcher = marshal.loads(archive.extract('desktop_entry'))
    hashes = {'CArchive/desktop_entry': audit.verify_module('desktop_entry',launcher)}
    check('liming_maze_assistant' not in archive.toc and 'multi_account_manager_app' not in archive.toc,
          'Old script inside executable')
    files = {f.stem for f in (TARGET/'_internal').glob('*.pyc')}
    check(files == MODULES, 'Unexpected module set: '+str(files ^ MODULES))
    required = (audit.ASSISTANT_MODULES | audit.COMMON_MODULES | {'multi_account_manager_app', 'liming_maze_assistant', 'adb_discovery',
                'native_opening_page', 'local_account_dialog', 'native_credentials'}
                | GRID_MODULES | LANLY_MODULES | SELECTION_MODULES | ROLE_MODULES | SHARED_SWITCHES)
    check(required <= files, 'Missing required modules: '+str(required-files))
    for name in sorted(files):
        hashes['PYC/'+name] = audit.verify_module(name, external_code(name))
    check(set(['--manager-runtime-check', 'liming_maze_assistant']).issubset(
        str(x) for x in next(c for c in launcher.co_consts if isinstance(c, types.CodeType) and c.co_name=='dispatch').co_consts),
        'Launcher modes inconsistent')
    frozen_update = types.ModuleType('client_update')
    exec(external_code('app_update'), frozen_update.__dict__)
    check(frozen_update.APP_VERSION == VERSION and frozen_update.client_executable(TARGET)==exe, 'Wrong app_update')
    sidecars = {f.name:file_hash(f) for f in TARGET.glob('*.py')}
    for name,digest in sidecars.items():
        check(file_hash(ROOT/name)==digest, 'Loose release module differs: '+name)
    report = dict(ok=True, version=VERSION, base_version=BASE_VERSION,
        frozen=[dict(executable=exe.name,sha256=file_hash(exe),module_source_sha256=hashes)],
        runtime=audit.runtime_reports(VERSION,BUILD/TARGET.name,TARGET), loose_source_sha256=sidecars,
        fast_actions=verify_fast_actions(TARGET), lanly_resources=verify_lanly(TARGET),
        single_entry=True, external_modules=len(files), embedded_project_modules=sorted(embedded),
        runtime_modules=len(pyz.toc), module_sha256={k:file_hash(TARGET/'_internal'/(k+'.pyc')) for k in sorted(files)})
    check(file_hash(ROOT/'MULTI_ACCOUNT_README.md') == file_hash(TARGET/'MULTI_ACCOUNT_README.md'),
          'User documentation missing or changed')
    check(not (TARGET/'data'/'team_portrait').exists(), 'Local portrait checking settings inside distribution')
    check(not (TARGET/'data'/'force_mumu_ipc').exists(), 'Local capture preference inside distribution')
    check(not (TARGET/'data'/'settlement_scores').exists(), 'Local results inside distribution')
    private = [p.relative_to(TARGET).as_posix() for p in TARGET.rglob('*') if p.is_file()
               and (p.name.startswith(('frame-', 'stall_')) and p.suffix.lower() in ('.png', '.json')
                    or p.name in {'labyrinth_roster.json', 'portrait_replay.py'}
                    or any(part.startswith('check-live-') for part in p.parts))]
    check(not private, 'Local recordings or roster bundled: ' + str(private[:3]))
    check(file_hash(TARGET / audit.INSTALLER_PATH) == file_hash(ROOT / 'apply_incremental_update.ps1'),
          'Bundled installer differs from current source')
    latest_code = latest_code_mtime_ns(TARGET)
    for key in ('assistant', 'manager'):
        runtime = report['runtime'][key]
        check((ROOT / runtime['file']).stat().st_mtime_ns >= latest_code,
              'Self-check report predates the release code: ' + key)
        check(runtime['result'].get('update_installer_available') is True,
              'Bundled installer missing in self-check: ' + key)
    assistant = report['runtime']['assistant']['result']
    check(assistant.get('multi_instance_manager_available') is True
          and assistant.get('automatic_login_available') is True, 'Assistant feature checks failed')
    check(report['runtime']['manager']['result']['real_game_actions'] is False,
          'Manager runtime check was not isolated')
    return report


def verify_changes(report, previous):
    def check_delta(label, current, baseline, expected):
        removed = baseline.keys() - current.keys()
        check(not removed, f'{label} removed: {sorted(removed)}')
        changed = {k for k, v in current.items() if baseline.get(k) != v}
        check(changed == expected, f'{label} missing: {sorted(expected - changed)}, '
              f'unexpected: {sorted(changed - expected)}')
        return sorted(changed)

    check(previous['ok'] and previous['phase'] == 'full' and previous['version'] == BASE_VERSION
          and previous['full']['sha256'] == BASELINE_SHA256 and len(previous['frozen']) == 1,
          'Unexpected baseline verification record')
    prior, current = previous['frozen'][0], report['frozen'][0]
    check(prior['sha256'] == current['sha256'] == LAUNCHER_SHA256 and
          prior['module_source_sha256']['CArchive/desktop_entry'] ==
          current['module_source_sha256']['CArchive/desktop_entry'], 'Launcher or desktop_entry changed')
    def app_sources(row):
        return {name.removeprefix('PYC/'): digest for name, digest in row['module_source_sha256'].items()
                if name.startswith('PYC/')}
    changed = check_delta('External sources', app_sources(current), app_sources(prior), CHANGED_MODULES)
    bytecode = check_delta('External bytecode', report['module_sha256'], previous['module_sha256'], CHANGED_MODULES)
    docs = {'MULTI_ACCOUNT_README.md','UPDATE_README.md', LANLY_DOC}
    loose = check_delta('Loose release files',
                        {**report['loose_source_sha256'], **{doc: file_hash(TARGET / doc) for doc in docs}},
                        {**previous['loose_source_sha256'], **{doc: file_hash(BASE / doc) for doc in docs}}, LOOSE_CHANGES)
    report['release_changes'] = dict(changed_app_sources=changed, changed_bytecode=bytecode,
                                     entry='desktop_entry', launcher_unchanged=True, loose_changes=loose)


def run(frozen_only):
    print('Checking one frozen launcher, compiled modules, role exclusions, grid modules and runtime reports', flush=True)
    report = verify_frozen()
    if frozen_only:
        verify_changes(report, read_json(BUILD / (BASE.name + '-package-verification.json')))
    else:
        print('Checking published V5.1.6 baseline and public configuration', flush=True)
        previous = verify_baseline()
        report['base_full'] = previous['full']
        verify_changes(report, previous)
        report.update(verify_public_config(TARGET))
        print('Checking V5.1.7 full ZIP, SHA-256, CRC and every member', flush=True)
        report['full'] = audit.verify_full(TARGET)
        report['archive_layout'] = verify_layout()
    report['phase'] = 'frozen' if frozen_only else 'full'
    report['completed_at'] = datetime.now(timezone.utc).isoformat()
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frozen', action='store_true', help='Verify the launcher, shipped code and self-check reports')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=BUILD, prefix='verify-517-') as scratch:
        with patch.object(tempfile, 'tempdir', scratch), patch.dict(os.environ, {
            'LIMING_MAZE_USER_DATA_DIR': str(Path(scratch) / 'user'),
            'LIMING_MAZE_LEGACY_HOME': str(Path(scratch) / 'legacy'),
            'TMP': scratch, 'TEMP': scratch, 'PYTHONDONTWRITEBYTECODE': '1',
        }):
            report = run(args.frozen)
    suffix = '-frozen-verification.json' if args.frozen else '-package-verification.json'
    output = BUILD / (TARGET.name + suffix)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(dict(ok=True, phase=report['phase'], report=str(output)), ensure_ascii=False))
