import json
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from account_settings_copy import capture_settings, profile_runtime_path, read_profile_runtime
from liming_maze_assistant import App, ConfigManager
from multi_instance import ProfileStore, managed_launch


class AccountSettingsCopyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = ProfileStore(self.root)
        self.source = self.store.save(name='A', serial='device-a', account_alias='A',
                                      target_score_enabled=True, target_score=45000, reserved_tickets=3)
        self.target = self.store.save(name='B', serial='device-b', account_alias='B')

    def start(self, row):
        profile = managed_launch(self.root, ['--managed-profile', row['id']])
        cfg = ConfigManager(self.root / 'liming_maze_config.json')
        cfg.bind_device(profile['serial'])
        cfg.apply_managed_profile(profile)
        return cfg

    def copy_to(self, target, source):
        return self.store.save(identity=target['id'], name=target['name'], serial=target['serial'],
                               account_alias=target['account_alias'], copy_from=source['id'])

    def edit_account(self, row, alias, scope, changed=False):
        with patch('multi_instance.edit_credentials', return_value=nullcontext((scope, changed))):
            self.store.edit_account(row['account_alias'], alias, 'fixture', '', revision='fixture',
                                    server_id='cn-bilibili', login_method=None, processes={})
        return self.store.get(row['id'])

    def progress_paths(self, cfg):
        app = SimpleNamespace(cfg=cfg, _route_progress_provider=None, _route_progress_provider_signature=None)
        paths = []
        with patch('liming_maze_assistant.LABYRINTH_INSTANCE_DIR', self.root / 'instances'):
            for path in ('logs/labyrinth_progress.json', str(self.root / 'custom/progress.json')):
                with patch.dict(cfg.data['route_plan']['progress_source'], file=path):
                    provider = App._get_route_progress_provider(app, cfg.device_serial)
                    paths.append(provider.file_path)
        return paths

    def test_legacy_snapshot_survives_multiple_renames_rotation_and_restart(self):
        cfg = self.start(self.source)
        cfg.data['owned_role_keys'] = ['a-role']
        cfg.data['profession_owned_counts'] = {'test': 2}
        cfg.data['route_plan'].update(text='a-route', step_by_region={'3': 9})
        cfg.data['monitor']['lanly_threads'] = 7
        cfg.save()
        paths = self.progress_paths(cfg)
        snapshot = profile_runtime_path(self.root, self.source)
        for path in (snapshot, cfg._device_profile_path):
            legacy = json.loads(path.read_text(encoding='utf-8'))
            legacy.pop('accountScope', None)
            path.write_text(json.dumps(legacy), encoding='utf-8')

        renamed = self.edit_account(self.source, 'A-first', 'A')
        self.assertEqual(profile_runtime_path(self.root, renamed), snapshot)
        restored = read_profile_runtime(self.root, renamed)
        self.assertEqual(restored['autopcr']['account_alias'], 'A-first')
        self.assertEqual(restored['autopcr']['native_account_alias'], 'A-first')
        self.assertEqual(restored['accountScope'], 'A')
        cfg = self.start(renamed)
        self.assertEqual(self.progress_paths(cfg), paths)
        self.assertEqual(cfg.data['owned_role_keys'], ['a-role'])
        cfg.save()
        # A startup save before the manager reapplies the profile must keep the scope.
        early = ConfigManager(cfg.path)
        early.bind_device(renamed['serial'])
        early.save()
        self.assertEqual(json.loads(early._device_profile_path.read_text(encoding='utf-8'))['accountScope'], 'A')
        other = self.store.save(name='C', serial=renamed['serial'], account_alias='C')
        other_cfg = self.start(other)
        self.assertEqual(other_cfg.data['owned_role_keys'], [])
        other_cfg.data['route_plan']['text'] = 'other-route'
        other_cfg.save()
        again = self.edit_account(renamed, 'A-second', 'A')
        self.assertEqual(capture_settings(self.root, again)['settings']['route_plan']['text'], 'a-route')
        cfg = self.start(again)
        self.assertEqual(cfg.data['autopcr']['native_account_alias'], 'A-second')
        self.assertEqual(cfg.data['owned_role_keys'], ['a-role'])
        self.assertEqual(cfg.data['profession_owned_counts'], {'test': 2})
        self.assertEqual(cfg.data['route_plan']['step_by_region'], {'3': 9})
        self.assertEqual(cfg.data['monitor']['lanly_threads'], 7)
        self.assertEqual(self.progress_paths(cfg), paths)
        cfg.data['autopcr']['account_alias'] = 'C'
        self.assertEqual(self.progress_paths(cfg), self.progress_paths(other_cfg))

    def test_same_name_new_identity_transfers_preferences_only(self):
        cfg = self.start(self.source)
        cfg.data['owned_role_keys'] = ['old-role']
        cfg.data['profession_owned_counts'] = {'old': 3}
        cfg.data['autopcr'].update(native_username='old-login', difficulty='4')
        cfg.data['route_plan'].update(text='old-route', step_by_region={'3': 9})
        cfg.save()
        old_paths = self.progress_paths(cfg)
        new = self.edit_account(self.source, 'A', 'd' * 32, changed=True)
        self.assertNotEqual(profile_runtime_path(self.root, new), profile_runtime_path(self.root, self.source))
        self.assertFalse(read_profile_runtime(self.root, new))
        uninitialized = dict(new)
        uninitialized.pop('copied_settings')
        self.assertTrue(capture_settings(self.root, uninitialized)['used_shared_defaults'])
        for _ in range(2):
            cfg = self.start(new)
            self.assertEqual(cfg.data['owned_role_keys'], [])
            self.assertEqual(cfg.data['profession_owned_counts'], {})
            self.assertNotEqual(cfg.data['autopcr'].get('native_username'), 'old-login')
            self.assertNotEqual(cfg.data['route_plan']['step_by_region'], {'3': 9})
            self.assertEqual(cfg.data['autopcr']['difficulty'], '4')
            self.assertEqual(cfg.data['route_plan']['text'], 'old-route')
            for old_path, new_path in zip(old_paths, self.progress_paths(cfg)):
                self.assertNotEqual(old_path.parent, new_path.parent)
        self.assertNotIn('copied_settings', self.store.get(new['id']))
        self.assertEqual(read_profile_runtime(self.root, self.source)['owned_role_keys'], ['old-role'])
        path = profile_runtime_path(self.root, new)
        invalid = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(invalid['accountScope'], new['account_scope'])
        invalid['accountScope'] = 'other-owner'
        path.write_text(json.dumps(invalid), encoding='utf-8')
        with self.assertRaises(ValueError):
            read_profile_runtime(self.root, new)

    def test_reapplying_same_alias_with_new_identity_refreshes_login_fields(self):
        cfg = self.start(self.source)
        cfg.save()
        new = self.edit_account(self.source, 'A', 'f' * 32, changed=True)
        app = Mock(cfg=cfg)
        with patch.object(App, '_refresh_device_route_controls'), patch.object(
                App, '_refresh_team_decision_source_button'), patch.object(App, '_refresh_score_ticket_controls'):
            App._apply_managed_play_settings(app, new)
        app.autopcr_page.apply_device_settings.assert_called_once_with(cfg.data['autopcr'])
        app.autopcr_page.apply_opening_filters.assert_not_called()

    def test_copy_preserves_target_identity_game_state_and_freezes_source_at_click(self):
        a = self.start(self.source)
        a.data['autopcr'].update(native_username='source-login', native_server_id='source-server',
                                 guild_id='17', third_block_type='遗物', area3_bosses=[312505])
        a.data['monitor'].update(lanly_threads=7, lanly_use_gpu=True)
        a.data['route_plan'].update(text='source-route', manual_region=3, step_by_region={'3': 9})
        a.data['route_plan']['progress_source']['max_age_seconds'] = 98
        a.data['owned_role_keys'] = ['source-role']
        a.save()
        b = self.start(self.target)
        b.data['autopcr'].update(native_username='target-login', native_server_id='target-server')
        b.data['route_plan']['step_by_region'] = {'4': 2}
        b.data['owned_role_keys'] = ['target-role']
        b.save()

        copied = self.copy_to(self.target, self.source)
        snapshot = json.dumps(copied['copied_settings'])
        for private in ('source-login', 'source-server', 'step_by_region', 'source-role', 'device-a'):
            self.assertNotIn(private, snapshot)
        a.data['route_plan']['text'] = 'later edit'
        a.save()
        # Opening the target through the real manager launch path consumes the copy once.
        for _ in range(2):
            b = self.start(self.target)
            self.assertEqual(b.device_serial, 'device-b')
            self.assertEqual(b.data['autopcr']['native_username'], 'target-login')
            self.assertEqual(b.data['autopcr']['native_server_id'], 'target-server')
            self.assertEqual(b.data['autopcr']['native_account_alias'], 'B')
            self.assertEqual(b.data['autopcr']['area3_bosses'], [312505])
            self.assertEqual(b.data['autopcr']['guild_id'], '17')
            self.assertEqual(b.data['monitor']['target_score'], 45000)
            self.assertTrue(b.data['monitor']['target_score_enabled'])
            self.assertEqual(b.data['monitor']['reserved_tickets'], 3)
            self.assertEqual(b.data['monitor']['lanly_threads'], 7)
            self.assertFalse(b.data['monitor']['lanly_use_gpu'])
            self.assertEqual(b.data['owned_role_keys'], ['target-role'])
            self.assertEqual(b.data['route_plan']['text'], 'source-route')
            self.assertEqual(b.data['route_plan']['step_by_region'], {'4': 2})
            self.assertEqual(b.data['route_plan']['progress_source']['max_age_seconds'], 98)
        self.assertNotIn('copied_settings', self.store.get(self.target['id']))

    def test_pending_copy_is_retryable_and_can_be_used_as_a_source(self):
        a = self.start(self.source)
        a.data['autopcr']['difficulty'] = '2'
        a.save()
        copied = self.copy_to(self.target, self.source)
        c = self.store.save(name='C', serial='device-c', account_alias='C')
        self.copy_to(c, copied)
        self.assertEqual(self.start(c).data['autopcr']['difficulty'], '2')
        with patch.object(ConfigManager, '_save_device_runtime', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                a.apply_managed_profile(self.copy_to(self.source, copied))
        self.assertIn('copied_settings', self.store.get(self.source['id']))
        self.assertEqual(self.start(self.source).data['autopcr']['difficulty'], '2')

    def test_profiles_on_one_emulator_copy_the_selected_accounts_last_preferences(self):
        a = self.start(self.source)
        a.data['autopcr'].update(native_username='a-login', difficulty='4')
        a.data['owned_role_keys'] = ['a-role']
        a.data['route_plan']['step_by_region'] = {'3': 9}
        a.save()
        c = self.store.save(name='C', serial=self.source['serial'], account_alias='C')
        c_cfg = self.start(c)
        self.assertNotEqual(c_cfg.data['autopcr'].get('native_username'), 'a-login')
        self.assertEqual(c_cfg.data['owned_role_keys'], [])
        c_cfg.data['autopcr'].update(native_username='c-login', difficulty='1')
        c_cfg.data['owned_role_keys'] = ['c-role']
        c_cfg.data['route_plan']['step_by_region'] = {'4': 2}
        c_cfg.save()
        self.assertEqual(capture_settings(self.root, self.source)['settings']['autopcr']['difficulty'], '4')
        self.assertEqual(capture_settings(self.root, c)['settings']['autopcr']['difficulty'], '1')
        self.assertEqual(self.start(self.source).data['autopcr']['difficulty'], '4')
        self.copy_to(self.source, c)
        restored = self.start(self.source)
        self.assertEqual(restored.data['autopcr']['difficulty'], '1')
        self.assertEqual(restored.data['autopcr']['native_username'], 'a-login')
        self.assertEqual(restored.data['owned_role_keys'], ['a-role'])
        self.assertEqual(restored.data['route_plan']['step_by_region'], {'3': 9})
