"""Configuration regressions seen only after relocating a release to another PC."""
import copy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import liming_maze_assistant as app
from release_config import portable_config, export_release_config, validate_release_config
from server import battle_records_server as server


class ReleaseConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.client = self.base / 'moved client'
        self.client.mkdir()
        self.enterContext(patch.object(app, 'APP_DIR', self.client))
        self.enterContext(patch.object(app, 'USER_DIR', self.base / 'isolated user data'))
        self.enterContext(patch.object(app, 'LABYRINTH_INSTANCE_DIR', self.client / 'data/instances'))
        self.enterContext(patch('native_credentials.credential_path',
                                return_value=self.base / 'isolated user data/accounts/native-game.dpapi'))



    def test_both_shipped_legacy_progress_paths_are_isolated_per_device(self):
        for setting in ('', 'logs/labyrinth_progress.json', 'data/labyrinth_progress.json',
                        str(self.client / 'data/labyrinth_progress.json')):
            with self.subTest(setting=setting):
                model = SimpleNamespace(cfg=SimpleNamespace(data={
                    'route_plan': {'progress_source': {'file': setting}}}),
                    _route_progress_provider=None, _route_progress_provider_signature=None)
                first = app.App._get_route_progress_provider(model, 'emulator-5554')
                second = app.App._get_route_progress_provider(model, 'emulator-5556')
                self.assertNotEqual(first.file_path, second.file_path)
                self.assertTrue(first.file_path.is_relative_to(self.client / 'data/instances'))
                self.assertTrue(second.file_path.is_relative_to(self.client / 'data/instances'))
        self.assertFalse(app._is_default_labyrinth_progress_file(str(self.base / 'external/progress.json')))
        self.assertFalse(app._is_default_labyrinth_progress_file(str(self.base / 'external/data/labyrinth_progress.json')))

    def test_export_preserves_strategy_and_does_not_edit_source_settings(self):
        source = self.base / 'source'
        (source / 'config').mkdir(parents=True)
        data = {'monitor': {'adb_path': 'D:/developer/adb.exe', 'mumu_path': 'D:/MuMu',
                            'serial': 'emulator-5556', 'use_ocr': False, 'click_points': {'x': 123}},
                'database': {'main_db_path': ''},
                'route_plan': {'text': 'user route', 'step_by_region': {'1': 6},
                               'progress_source': {'capture_mode': 'proxy', 'apk_path': 'D:/old/app.apk'}}}
        file = source / 'config/system.json'
        file.write_text(json.dumps(data), encoding='utf-8-sig')
        original = file.read_bytes()
        for name in ('adb/adb.exe', 'priwiki_character_names.json'):
            path = self.client / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        export_release_config(source, self.client)
        self.assertEqual(file.read_bytes(), original)
        result = json.loads((self.client / 'config/system.json').read_text(encoding='utf-8'))
        self.assertEqual(result['route_plan']['text'], data['route_plan']['text'])
        self.assertEqual(result['route_plan']['progress_source']['capture_mode'], 'proxy')
        self.assertEqual(result['monitor']['click_points'], {'x': 123})
        self.assertFalse(result['monitor']['use_ocr'])
        self.assertEqual(result['database']['main_db_path'], '')
        self.assertEqual(result['monitor']['serial'], '')
        self.assertNotIn('apk_path', result['route_plan']['progress_source'])

    def test_release_excludes_saved_account_identity_and_current_battle_state(self):
        data = {'autopcr': {'native_username': 'local-account', 'native_account_alias': 'local alias',
                            'qq': 'private id', 'base_url': 'http://127.0.0.1:13200/daily',
                            'native_reroll_until_found': True, 'area3_bosses': [319604]}}
        original = copy.deepcopy(data)
        result = portable_config('autopcr.json', data)
        self.assertEqual(data, original)
        self.assertEqual(result['autopcr']['native_username'], '')
        self.assertNotIn('qq', result['autopcr'])
        self.assertNotIn('base_url', result['autopcr'])
        self.assertEqual(result['autopcr']['area3_bosses'], [319604])
        self.assertTrue(result['autopcr']['native_reroll_until_found'])
        weights = {'owned_role_keys': ['last-run-role'], 'profession_owned_counts': {'输出': 8},
                   'roles': [{'name': 'user role', 'weight': 99}]}
        clean = portable_config('role_weights.json', weights)
        self.assertEqual(clean['roles'], weights['roles'])
        self.assertEqual(clean['owned_role_keys'], [])
        self.assertEqual(clean['profession_owned_counts'], {'输出': 0})

    def test_build_gate_rejects_machine_paths_and_missing_images(self):
        (self.client / 'config').mkdir()
        file = self.client / 'config/roles.json'
        for value, message in [('D:/developer/unit/a.png', 'absolute machine path'),
                               ('unit/missing.png', 'missing release resource')]:
            file.write_text(json.dumps({'template': value}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, message):
                validate_release_config(self.client)

    def test_export_removes_nested_account_lists_ids_and_tokens_but_preserves_local_accounts(self):
        source = self.base / 'source'
        (source / 'config').mkdir(parents=True)
        payload = {'autopcr': {'native_account_alias': 'PRIVATE-ALIAS',
                   'native_username': 'PRIVATE-USER', 'native_server_id': 'cn-4399',
                   'native_login_method': '4399-password', 'native_reroll_until_found': True},
                   'saved_accounts': [{'alias': 'PRIVATE-ALIAS', 'uid': 123456}],
                   'nested': {'login_cache': {'arbitrary-key': 'PRIVATE-SESSION'},
                              'accessToken': 'PRIVATE-TOKEN', 'viewer_id': 456789},
                   'relic_strategies': [{'id': 'user-strategy', 'name': 'my strategy'}]}
        file = source / 'config/autopcr.json'
        file.write_text(json.dumps(payload), encoding='utf-8')
        original = file.read_bytes()
        private_store = source / '.liming_maze_assistant/accounts/native-game.dpapi'
        private_store.parent.mkdir(parents=True)
        private_store.write_bytes(b'local encrypted accounts')
        for name in ('adb/adb.exe', 'priwiki_character_names.json'):
            path = self.client / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        result = export_release_config(source, self.client)
        self.assertTrue(result['account_privacy_checked'])
        text = (self.client / 'config/autopcr.json').read_text(encoding='utf-8')
        for private in ('PRIVATE-', '123456', '456789'):
            self.assertNotIn(private, text)
        clean = json.loads(text)
        self.assertEqual(clean['saved_accounts'], [])
        self.assertEqual(clean['autopcr']['native_account_alias'], '')
        self.assertEqual(clean['relic_strategies'], payload['relic_strategies'])
        self.assertEqual(clean['autopcr']['native_server_id'], 'cn-4399')
        self.assertEqual(file.read_bytes(), original)
        self.assertEqual(private_store.read_bytes(), b'local encrypted accounts')
        self.assertFalse(list(self.client.rglob('*.dpapi')))
        from native_credentials import load_credentials
        self.assertEqual(load_credentials(), {})

    def test_release_gate_rejects_account_identity_even_without_a_password(self):
        (self.client / 'config/old_config').mkdir(parents=True)
        # A leftover nested config must not escape the release gate either.
        file = self.client / 'config/old_config/autopcr.json'
        for private in ({'native_account_alias': 'PRIVATE-ALIAS'}, {'uid': 12345},
                        {'saved_accounts': ['PRIVATE-ALIAS']}, {'serviceToken': 'PRIVATE-TOKEN'}):
            file.write_text(json.dumps({'nested': private}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'account identity') as caught:
                validate_release_config(self.client)
            self.assertNotIn('PRIVATE-', str(caught.exception))

    def test_release_gate_rejects_copied_accounts_and_stale_runtime_data(self):
        (self.client / 'config').mkdir()
        (self.client / 'config/system.json').write_text('{}', encoding='utf-8')
        for relative in ('native-game.dpapi', 'accounts.json', 'data/instances/device/login.json',
                         'logs/game.log', 'liming_maze_config.json'):
            with self.subTest(relative=relative):
                path = self.client / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('PRIVATE-ACCOUNT', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'Release contains'):
                    validate_release_config(self.client)
                self.assertEqual(path.read_text(encoding='utf-8'), 'PRIVATE-ACCOUNT')
                path.unlink()

    def test_release_gate_rejects_copied_database_files(self):
        (self.client / 'config').mkdir()
        (self.client / 'config/system.json').write_text('{}', encoding='utf-8')
        for relative in ('jp10066500.db', 'assets/main.sqlite', '_internal/main.sqlite3'):
            with self.subTest(relative=relative):
                path = self.client / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'local database')
                with self.assertRaisesRegex(ValueError, '不包含数据库'):
                    validate_release_config(self.client)
                self.assertEqual(path.read_bytes(), b'local database')
                path.unlink()

    def test_config_manager_reads_bom_files_without_resetting_user_settings(self):
        directory = self.client / 'config'
        directory.mkdir()
        (directory / 'system.json').write_text(json.dumps({'monitor': {
            'interval_ms': 531, 'use_ocr': False, 'ocr_default_enabled_version': 1}}), encoding='utf-8-sig')
        (directory / 'team_presets.json').write_text(json.dumps({'preset_teams': [
            {'id': 'custom', 'name': 'custom team'}]}), encoding='utf-8-sig')
        with patch.object(app.messagebox, 'showwarning', side_effect=AssertionError('Must not reset BOM config')):
            config = app.ConfigManager(self.client / 'liming_maze_config.json')
            self.assertEqual(config.data['monitor']['interval_ms'], 531)
            self.assertFalse(config.data['monitor']['use_ocr'])
            self.assertEqual(config.data['preset_teams'][0]['id'], 'custom')
            self.assertEqual(config.data['autopcr']['backend'], 'native')
            self.assertEqual(config.data['route_plan']['progress_source']['capture_mode'], 'proxy')
            self.assertNotIn('apk_path', config.data['route_plan']['progress_source'])
            config.save()
            self.assertEqual(json.loads((directory / 'team_presets.json').read_text(encoding='utf-8'))
                             ['preset_teams'][0]['id'], 'custom')

    def test_server_default_database_is_beside_program_and_cli_override_still_works(self):
        with patch.object(server, '_application_dir', return_value=self.client), \
             patch.dict(os.environ, {'BATTLE_RECORDS_DB': ''}), patch.object(server, 'Service') as service:
            with patch.object(server.sys, 'argv', ['server']):
                server.main()
            self.assertEqual(service.call_args.args[0], self.client / 'data/battle_records.sqlite3')
            with patch.object(server.sys, 'argv', ['server', '--db', 'explicit/custom.db']):
                server.main()
            self.assertEqual(service.call_args.args[0], Path('explicit/custom.db'))

    def test_server_source_and_frozen_load_names_without_depending_on_cwd(self):
        source = self.base / 'repo/server'
        source.mkdir(parents=True)
        (source.parent / 'priwiki_character_names.json').write_text(
            '{"names":{"100101":"source-name"}}', encoding='utf-8-sig')
        with patch.object(server, '__file__', str(source / 'battle_records_server.py')), \
             patch.object(server.sys, 'frozen', False, create=True):
            self.assertEqual(server._load_unit_names()[100101], 'source-name')
        (self.client / 'priwiki_character_names.json').write_text(
            '{"names":{"100101":"release-name"}}', encoding='utf-8-sig')
        with patch.object(server, '__file__', str(self.base / '_MEI/battle_records_server.py')), \
             patch.object(server.sys, 'executable', str(self.client / 'server.exe')), \
             patch.object(server.sys, 'frozen', True, create=True):
            self.assertEqual(server._load_unit_names()[100101], 'release-name')


if __name__ == '__main__':
    unittest.main()
