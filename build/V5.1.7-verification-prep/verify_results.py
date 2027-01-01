"""Exercise V5.1.7 team scrolling, startup authorization, route handoff, startup notices, home navigation, bundled Lanly CPU inference, local records and previous regressions.

Run with Python 3.11 once for the account worker and once with --manager.
Both modes use the same desktop entry and its shipped _internal/*.pyc files.
The test modules, fixtures and third-party libraries remain external.
"""
import argparse
from importlib import import_module
from importlib.util import MAGIC_NUMBER, spec_from_loader
import json
import marshal
import os
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest

from PyInstaller.archive.readers import CArchiveReader
from archive_full import MODULES, probe_lanly_cpu, verify_lanly, verify_launcher


ROOT = Path(__file__).resolve().parents[2]
VERSION = '5.1.7'
CLIENT = ROOT / 'dist' / ('V' + VERSION)
BOOTSTRAP = 'desktop_entry'
LAUNCHER = '多开账户管理.exe'
MANAGER_ENTRY = 'multi_account_manager_app'
MAIN_ENTRY = 'liming_maze_assistant'
SHARED = {'lanly_runtime', 'lanly_settings', 'lanly_team_decision',
          'team_portrait_settings', 'shared_toggle_settings', 'mumu_ipc_toggle',
          'result_duration_logs', 'settlement_history', 'multi_instance', 'app_update', 'cn_role_updates',
          'battle_role_rules', 'disabled_roles_page', 'account_settings_copy'}
ASSISTANT = {'labyrinth_handoff', 'native_opening', 'native_opening_page', 'adb_discovery',
             'boss_edge_portrait', 'team_grid_view', 'team_grid_plan', 'team_sort_controls',
             'lanly_integration', 'lanly_planner',
             'team_pick_receipt', 'selected_portrait_match', 'stall_diagnostics'}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


class ClientModules:
    def __init__(self, *, manager):
        verify_launcher(CLIENT)
        self.entry = MANAGER_ENTRY if manager else MAIN_ENTRY
        self.binary = LAUNCHER
        self.required = SHARED | ({'local_account_dialog', 'native_credentials'} if manager else ASSISTANT)
        self.exe = CArchiveReader(str(CLIENT / self.binary))
        self.pyz = self.exe.open_embedded_archive('PYZ.pyz')
        self.loaded = []
        check(not (CLIENT / '自动黎明界.exe').exists(), 'Old assistant launcher is still present')
        local = {p.stem for p in ROOT.glob('*.py')}
        check(local.intersection(self.exe.toc) == {BOOTSTRAP}, 'Expected one application entry in CArchive')
        embedded = local.intersection(self.pyz.toc)
        check(not embedded, 'Application code duplicated in PYZ: ' + str(sorted(embedded)))
        self.paths = {p.stem: p for p in (CLIENT / '_internal').glob('*.pyc') if p.stem in local}
        check(self.paths.keys() == MODULES,
              'External project modules differ from reviewed set: ' + str(sorted(self.paths.keys() ^ MODULES)))
        missing = (self.required | {MANAGER_ENTRY, MAIN_ENTRY}).difference(self.paths)
        check(not missing, 'Missing shipped bytecode: ' + str(sorted(missing)))
        check(BOOTSTRAP not in self.paths, 'Desktop bootstrap duplicated in _internal')
        check(not self.paths.keys() & sys.modules.keys(), 'Application module imported before loader installation')

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.paths:
            return spec_from_loader(fullname, self, origin=str(self.paths[fullname]))

    def get_code(self, fullname):
        path = self.paths[fullname]
        check(path.is_file() and path.resolve() == path, 'Incorrect bytecode path: ' + str(path))
        blob = path.read_bytes()
        check(len(blob) > 16 and blob[:4] == MAGIC_NUMBER and int.from_bytes(blob[4:8], 'little') in (0, 1, 3),
              'Invalid Python bytecode header: ' + fullname)
        code = marshal.loads(blob[16:])
        check(isinstance(code, types.CodeType), 'Expected module bytecode: ' + fullname)
        return code

    def create_module(self, spec):
        return None

    def shipped_path(self, name):
        module = sys.modules.get(name)
        check(name in self.loaded and getattr(module, '__loader__', None) is self
              and module.__spec__.origin == str(self.paths[name]), 'Wrong packaged origin: ' + name)
        return self.paths[name].relative_to(CLIENT).as_posix()

    def exec_module(self, module):
        name = module.__name__
        # These hosts run the Python interpreter with an unfrozen sys.executable.
        # Preserve the client root for application_dir() while retaining the
        # actual bytecode path in __spec__.origin for provenance assertions.
        module.__file__ = str(CLIENT / (name + '.py'))
        code = self.get_code(name)
        self.loaded.append(name)
        exec(code, module.__dict__)


def load_suite(loader, name):
    if name not in {'test_managed_verification', 'test_native_opening', 'test_opening_auto_reconcile'}:
        return loader.loadTestsFromName('tests.' + name)
    # The reconcile module imports AutomaticLoginTests for its fixture. Run
    # that class only from its owner, test_multi_account_manager.
    module = import_module('tests.' + name)
    cases = [cls for cls in vars(module).values() if isinstance(cls, type)
             and cls.__module__ == module.__name__ and issubclass(cls, unittest.TestCase)]
    if name == 'test_native_opening':
        # ProtocolTests includes OS-bound credential storage. Keep the four
        # opening, recovery and page suites on the isolated client fixtures.
        cases = [cls for cls in cases if cls.__name__ != 'ProtocolTests']
        required = {'NativePreparationRecoveryTests', 'OpeningTests', 'RecoveryTests', 'NativePageTests'}
        check(required <= {cls.__name__ for cls in cases}, 'Missing native opening tests')
    return unittest.TestSuite(loader.loadTestsFromTestCase(cls) for cls in cases)


def run(manager):
    sys.dont_write_bytecode = True
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    os.environ['LIMING_LANLY_REAL_HTTP'] = '1'
    sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
    os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
    os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')
    with tempfile.TemporaryDirectory(dir=ROOT/'build', prefix='frozen-tests-517-') as temp:
        os.environ['LIMING_MAZE_USER_DATA_DIR'] = temp
        os.environ['LIMING_MAZE_LEGACY_HOME'] = str(Path(temp)/'empty-legacy')
        shutil.copytree(CLIENT/'config', Path(temp)/'config')
        resources = verify_lanly(CLIENT)
        modules = ClientModules(manager=manager)
        sys.meta_path.insert(0, modules)
        for key in ('lanly_runtime', 'lanly_settings', 'lanly_team_decision'):
            check(import_module(key).__loader__ is modules, 'Non-shipped Lanly module: ' + key)
        if not manager:
            import importlib.util
            check((CLIENT / 'labyrinth_handoff.py').read_bytes() == (ROOT / 'labyrinth_handoff.py').read_bytes(),
                  'Loose handoff module differs from source')
            for key in ('labyrinth_battle_records', 'labyrinth_mitm_addon'):
                path = CLIENT / (key + '.py')
                check(path.read_bytes() == (ROOT / path.name).read_bytes(), 'Loose source mismatch: ' + key)
                spec = importlib.util.spec_from_file_location(key, path)
                shipped = importlib.util.module_from_spec(spec)
                sys.modules[key] = shipped
                spec.loader.exec_module(shipped)
            addon = sys.modules['labyrinth_mitm_addon']
            check(addon.record_run_start is sys.modules['settlement_history'].record_run_start, 'Proxy timing hook missing')
        names = ['test_team_portrait_toggle_ui', 'test_disabled_roles_page', 'test_result_duration_ui', 'test_result_duration_logs']
        # Tests importing the assistant belong to the assistant run; never use
        # an unfrozen assistant as a stand-in when testing the standalone EXE.
        names += [
            'test_standalone_manager', 'test_manager_lifecycle_hangs',
            'test_manager_proxy_clear_ui', 'test_manager_updates', 'test_account_edit_513',
        ] if manager else [
            'test_battle_start_517', 'test_team_scroll_516', 'test_login_session_516', 'test_opening_backend',
            'test_api_unknown_motion_recovery', 'test_api_coverage_session', 'test_api_team_gesture_list_model',
            'test_route_handoff_515', 'test_route_worker_ownership', 'test_route_worker_start_failure',
            'test_unstarted_opening', 'test_route_return', 'test_route_map_api', 'test_labyrinth_score',
            'test_startup_notice_41', 'test_home_navigation', 'test_4399_startup_consent',
            'test_mumu_prebind_511', 'test_mumu_capture_recovery', 'test_mumu_binding_authority', 'test_monitor_device_offline',
            'test_lanly_runtime', 'test_lanly_settings', 'test_lanly_planner', 'test_lanly_liveness',
            'test_lanly_team_decision', 'test_battle_records',
            'test_force_mumu_ipc_505', 'test_lanly_gpu_toggle',
            'test_team_role_detail_508', 'test_native_scan_input_guard', 'test_preclear_speed_40', 'test_boss_team_flow',
            'test_restart_verification_507', 'test_managed_verification', 'test_native_opening', 'test_opening_auto_reconcile',
            'test_pick_receipt_502', 'test_portrait_502', 'test_stall_recovery_502', 'test_team_speed_502',
            'test_selected_portrait_match', 'test_selected_identity_recheck', 'test_team_identity_commit',
            'test_selected_team_stability', 'test_team_batch_authority', 'test_team_rejected_input',
            'test_team_preposition_39', 'test_team_scroll_gesture', 'test_api_team_scroll_input',
            'test_navigation_stalls', 'test_stall_diagnostics',
            'test_disabled_battle_roles', 'test_lanly_disabled_roles', 'test_team_conflict_511', 'test_team_npc_source_512',
            'test_multi_account_manager', 'test_account_settings_copy', 'test_manager_gpu_toggle',
            'test_api_team_roster', 'test_boss_team_tabs', 'test_lanly_integration',
            'test_lanly_two_party_boss', 'test_selected_team_owned_identity',
            'test_results_43', 'test_settlement_history', 'test_result_duration', 'test_labyrinth_handoff', 'test_labyrinth_proxy_binary', 'test_boss_seek_44', 'test_equipment_speed_44',
            'test_floor_speed_44', 'test_reward_confirm_44', 'test_verified_actions', 'test_reward_animation_42',
            'test_reward_speed_38', 'test_screen_speed_41', 'test_first_sort_41', 'test_team_sort_controls_41',
            'test_team_grid_view', 'test_team_grid_plan', 'test_grid_recovery_42', 'test_team_grid_recovery',
            'test_floor_transfer_42', 'test_boss_speed_38', 'test_boss_real_fixture_api',
            'test_floor_and_retain_41', 'test_route_speed_38', 'test_battle_end_ticket_safety',
            'test_verified_team_edit', 'test_ex_retry_42', 'test_shop_purchase_recovery']
        if not manager:
            current = {p.stem for p in (ROOT / 'tests').glob('test_*504.py') if p.is_file()}
            required = {'test_boss_edge_portrait_504', 'test_boss_recovery_504', 'test_boss_sort_controls_504',
                        'test_excluded_positions_504', 'test_portrait_504', 'test_team_portrait_check_504'}
            check(required <= current, 'Missing V5.0.4 tests: ' + str(sorted(required - current)))
            names += sorted(current)
        # Load the selected suites without hardcoding their case counts.
        check(len(names) == len(set(names)), 'Duplicate module names in the frozen test run')
        loader = unittest.TestLoader()
        suites = {name: load_suite(loader, name) for name in names}
        counts = {name: suite.countTestCases() for name, suite in suites.items()}
        if loader.errors:
            raise RuntimeError('\n'.join(loader.errors))
        check(all(counts.values()), 'Empty regression suite: ' + str(counts))
        suite = unittest.TestSuite(suites.values())
        def case_ids(suite):
            for test in suite:
                if isinstance(test, unittest.TestSuite):
                    yield from case_ids(test)
                else:
                    yield test.id()
        ids = list(case_ids(suite))
        check(len(ids) == len(set(ids)), 'Duplicate test cases in the frozen test run')
        missing = (modules.required | {modules.entry}).difference(modules.loaded)
        check(not missing, 'Modules did not load from packaged bytecode: ' + str(sorted(missing)))
        wrong_origin = {name for name in modules.required | {modules.entry}
                        if getattr(sys.modules.get(name), '__loader__', None) is not modules
                        or sys.modules[name].__spec__.origin != str(modules.paths[name])}
        check(not wrong_origin, 'Modules replaced by external code: ' + str(sorted(wrong_origin)))
        if manager:
            check('liming_maze_assistant' not in sys.modules, 'Manager loaded the assistant')
        else:
            app = sys.modules[modules.entry]
            check(app.CONFIG_PATH.parent == Path(temp) and app.APP_DIR == CLIENT, 'Wrong data or program directory')
            for key in ('labyrinth_battle_records', 'labyrinth_mitm_addon'):
                check(Path(sys.modules[key].__file__).resolve() == CLIENT / (key + '.py'),
                      'Loose module replaced by source fallback: ' + key)
        check(sys.modules['app_update'].APP_VERSION == VERSION, 'Wrong frozen version')
        cpu = probe_lanly_cpu(CLIENT, Path(temp) / 'lanly-probe')
        total = sum(counts.values())
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        ok = result.wasSuccessful() and not result.skipped and result.testsRun == total
        print(json.dumps(dict(version=VERSION, binary=modules.binary, entry=BOOTSTRAP, mode=modules.entry,
                              module_location='_internal/*.pyc', shipped_modules=sorted(modules.loaded),
                              lanly=resources['version'], verified_lanly_files=len(resources['sha256']), cpu=cpu,
                              ok=ok, tests=result.testsRun, skipped=len(result.skipped), suites=counts),ensure_ascii=False))
        return 0 if ok else 1

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manager', action='store_true', help='Test the standalone account manager')
    raise SystemExit(run(parser.parse_args().manager))
