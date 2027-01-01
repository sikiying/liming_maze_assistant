import gc
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import user_storage as storage
from native_credentials import load_credentials, save_credentials


class UserStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name).resolve()
        self.program = self.base / 'V4.43'
        self.old_home = self.base / 'legacy-user'
        self.destination = self.base / 'Documents/LmjAutoManage'
        self.program.mkdir()
        self.old_home.mkdir()

    def write(self, root, name, content):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode('utf-8'))
        return path

    def migrate(self, **kwargs):
        return storage.initialize_user_storage(self.program, destination=self.destination,
            legacy_home=self.old_home, include_siblings=kwargs.pop('include_siblings', False), **kwargs)

    def test_default_folder_is_in_the_users_documents(self):
        with patch.dict('os.environ', {'LIMING_MAZE_USER_DATA_DIR': ''}), \
             patch('user_storage.documents_directory', return_value=self.base / 'Documents'):
            self.assertEqual(storage.user_data_directory(), self.destination)

    def test_profiles_configuration_and_encrypted_credentials_move_together(self):
        self.write(self.program, 'config/system.json', {'monitor': {'adb_path': 'custom-adb'}})
        self.write(self.program, 'data/multi_instance_profiles.json', {'profiles': [{'id': 'account-a'}]})
        self.write(self.program, 'data/instances/device/runtime_settings.json', {'deviceSerial': 'device'})
        self.write(self.program, 'data/managed_instances/account/status.json', {'heartbeat': 123})
        self.write(self.program, 'data/managed_instances/account/command.old.json', {'operation': 'start'})
        credential = self.old_home / 'accounts/native-game.dpapi'
        save_credentials('test-account', 'test-user', 'test-secret', path=credential)
        encrypted = credential.read_bytes()
        self.migrate()
        self.assertTrue((self.destination / 'config/system.json').is_file())
        self.assertTrue((self.destination / 'data/instances/device/runtime_settings.json').is_file())
        self.assertFalse((self.destination / 'data/managed_instances').exists())
        self.assertEqual((self.destination / 'accounts/native-game.dpapi').read_bytes(), encrypted)
        self.assertNotIn(b'test-secret', encrypted)
        self.assertEqual(load_credentials(self.destination / 'accounts/native-game.dpapi')['test-account']['username'], 'test-user')
        self.assertEqual(credential.read_bytes(), encrypted)
        self.assertTrue((self.program / 'config/system.json').exists())

    def test_history_is_not_migrated_twice_or_resurrected_after_user_deletion(self):
        self.write(self.program, 'config/system.json', {'original': True})
        self.write(self.old_home, 'accounts/native-game.dpapi', b'old-encrypted-bytes')
        self.migrate()
        marker = self.destination / 'migration_state.json'
        before = marker.read_bytes(), marker.stat().st_mtime_ns
        (self.destination / 'accounts/native-game.dpapi').unlink()
        self.write(self.program, 'config/system.json', {'old-file-changed-after-migration': True})
        with patch('user_storage._copy_missing', side_effect=AssertionError('must not migrate twice')):
            self.migrate()
        self.assertFalse((self.destination / 'accounts/native-game.dpapi').exists())
        self.assertEqual((marker.read_bytes(), marker.stat().st_mtime_ns), before)
        self.assertEqual(json.loads((self.destination / 'config/system.json').read_text()), {'original': True})

    def test_current_documents_configuration_and_accounts_are_never_replaced(self):
        self.write(self.program, 'config/system.json', {'old': True})
        self.write(self.old_home, 'accounts/native-game.dpapi', b'old-encrypted')
        current = self.write(self.destination, 'config/system.json', {'new': True})
        credentials = self.write(self.destination, 'accounts/native-game.dpapi', b'new-encrypted')
        self.migrate()
        self.assertEqual(json.loads(current.read_text()), {'new': True})
        self.assertEqual(credentials.read_bytes(), b'new-encrypted')

    def package_lanly_defaults(self):
        monitor = dict(team_decision_source='lanly109', lanly_candidates=64, lanly_threads=2,
                       lanly_use_gpu=False, lanly_third_boss_party_count=1, lanly_on_limit='restart',
                       battle_failure_retry_limit=10, lanly_endpoint='')
        system = self.write(self.program, 'config/system.json', {'monitor': monitor})
        gpu = self.write(self.program, 'config/lanly_gpu.json', {'schemaVersion': 1, 'useGpu': False})
        self.write(self.program, 'release_config_manifest.json', {'config_sha256': {
            'system.json': hashlib.sha256(system.read_bytes()).hexdigest(),
            'lanly_gpu.json': hashlib.sha256(gpu.read_bytes()).hexdigest()}})
        return monitor

    def test_clean_install_uses_packaged_page27_lanly_and_cpu_defaults(self):
        expected = self.package_lanly_defaults()
        self.migrate()
        self.assertEqual(json.loads((self.destination/'config/system.json').read_text())['monitor'], expected)
        self.assertFalse(json.loads((self.destination/'config/lanly_gpu.json').read_text())['useGpu'])

    def test_new_gpu_off_seed_cannot_hide_saved_legacy_gpu_true_or_page27_values(self):
        self.package_lanly_defaults()
        saved = self.write(self.destination, 'config/system.json', {'monitor': {
            'team_decision_source': 'native', 'lanly_use_gpu': True, 'lanly_candidates': 128,
            'lanly_threads': 4, 'lanly_third_boss_party_count': 2, 'lanly_on_limit': 'manual',
            'battle_failure_retry_limit': 7, 'lanly_endpoint': 'http://localhost:8901'}})
        before = saved.read_bytes()
        self.migrate()
        self.assertEqual(saved.read_bytes(), before)
        self.assertTrue(json.loads((self.destination/'config/lanly_gpu.json').read_text())['useGpu'])

    def test_saved_shared_gpu_and_explicit_native_preference_survive_defaults_migration(self):
        self.package_lanly_defaults()
        system = self.write(self.destination, 'config/system.json', {
            'monitor': {'team_decision_source': 'native', 'lanly_candidates': 256, 'lanly_use_gpu': False}})
        gpu = self.write(self.destination, 'config/lanly_gpu.json', {'schemaVersion': 1, 'useGpu': True})
        before = system.read_bytes(), gpu.read_bytes()
        self.migrate()
        self.assertEqual((system.read_bytes(), gpu.read_bytes()), before)

    def test_original_single_file_gpu_value_is_migrated_before_packaged_gpu_off_seed(self):
        self.package_lanly_defaults()
        legacy = self.write(self.old_home, 'liming_maze_config.json', {'monitor': {'lanly_use_gpu': True}})
        before = legacy.read_bytes()
        self.migrate()
        self.assertTrue(json.loads((self.destination/'config/lanly_gpu.json').read_text())['useGpu'])
        self.assertEqual(legacy.read_bytes(), before)

    def test_single_file_saved_source_and_page27_survive_seed_load_save_and_restart(self):
        from liming_maze_assistant import ConfigManager
        self.package_lanly_defaults()
        expected = dict(team_decision_source='native', lanly_use_gpu=True,
                        lanly_candidates=128, lanly_threads=4)
        legacy = self.write(self.old_home, 'liming_maze_config.json', {'monitor':expected})
        original = legacy.read_bytes()
        self.migrate()
        system = json.loads((self.destination/'config/system.json').read_text())
        self.assertEqual(system, {'monitor':expected})
        self.assertTrue(json.loads((self.destination/'config/lanly_gpu.json').read_text())['useGpu'])
        path = self.destination/'liming_maze_config.json'
        cfg = ConfigManager(path)
        self.assertEqual({key:cfg.data['monitor'][key] for key in expected}, expected)
        cfg.save()
        self.migrate()
        reopened = ConfigManager(path)
        self.assertEqual({key:reopened.data['monitor'][key] for key in expected}, expected)
        self.assertEqual(legacy.read_bytes(), original)

    def test_existing_split_wins_while_other_explicit_legacy_sections_are_materialized(self):
        from liming_maze_assistant import ConfigManager
        self.package_lanly_defaults()
        expected = dict(team_decision_source='native', lanly_use_gpu=False,
                        lanly_candidates=256, lanly_threads=8, ocr_default_enabled_version=1)
        current = self.write(self.destination, 'config/system.json', {'monitor':expected})
        original = current.read_bytes()
        self.write(self.old_home, 'liming_maze_config.json', {
            'monitor': {'team_decision_source':'lanly109', 'lanly_use_gpu':True, 'lanly_threads':4},
            'profession_owned_counts': {'输出':17}, 'owned_role_keys':['kept-role']})
        self.migrate()
        self.assertEqual(current.read_bytes(), original)
        cfg = ConfigManager(self.destination/'liming_maze_config.json')
        self.assertEqual({key:cfg.data['monitor'][key] for key in expected}, expected)
        self.assertEqual(cfg.data['profession_owned_counts']['输出'], 17)
        self.assertEqual(cfg.data['owned_role_keys'], ['kept-role'])

    def test_legacy_section_materialization_is_recorded_once_and_does_not_revive_deleted_file(self):
        self.package_lanly_defaults()
        legacy = self.write(self.old_home, 'liming_maze_config.json', {
            'monitor': {'lanly_candidates':128}, 'preset_teams':[]})
        self.migrate()
        marker = self.destination/'migration_state.json'
        before = marker.read_bytes(), marker.stat().st_mtime_ns
        state = json.loads(marker.read_text())
        self.assertIn('system.json', state['single_file_sections_v1']['materialized'])
        section = self.destination/'config/team_presets.json'
        self.assertTrue(section.exists())
        section.unlink()
        self.write(self.old_home, 'liming_maze_config.json', {'preset_teams':[{'name':'stale'}]})
        with patch('user_storage._copy_missing', side_effect=AssertionError('migration must only run once')):
            self.migrate()
        self.assertFalse(section.exists())
        self.assertEqual((marker.read_bytes(), marker.stat().st_mtime_ns), before)

    def test_destination_legacy_without_a_new_source_is_materialized_once_before_seeds(self):
        self.package_lanly_defaults()
        self.write(self.destination, 'liming_maze_config.json', {'monitor': {
            'team_decision_source':'native', 'lanly_candidates':128}})
        self.migrate()
        monitor = json.loads((self.destination/'config/system.json').read_text())['monitor']
        self.assertEqual(monitor, {'team_decision_source':'native', 'lanly_candidates':128})

    def test_older_version_history_wins_over_fresh_package_defaults(self):
        defaults = self.write(self.program, 'config/system.json', {'monitor': {'default': True}})
        self.write(self.program, 'release_config_manifest.json', {'config_sha256': {
            'system.json': hashlib.sha256(defaults.read_bytes()).hexdigest()}})
        old = self.base / 'V4.42'
        self.write(old, 'client_version.json', {'app': 'liming_maze_assistant', 'version': '4.42'})
        self.write(old, 'config/system.json', {'monitor': {'custom': True}})
        unused = self.base / 'V4.42.1'
        self.write(unused, 'client_version.json', {'app': 'liming_maze_assistant', 'version': '4.42.1'})
        unused_defaults = self.write(unused, 'config/system.json', {'monitor': {'unused_default': True}})
        self.write(unused, 'release_config_manifest.json', {'config_sha256': {
            'system.json': hashlib.sha256(unused_defaults.read_bytes()).hexdigest()}})
        self.migrate(include_siblings=True)
        self.assertEqual(json.loads((self.destination / 'config/system.json').read_text()), {'monitor': {'custom': True}})

    def test_a_failed_copy_can_resume_without_publishing_partial_files(self):
        self.write(self.program, 'config/system.json', {'original': True})
        original = storage.shutil.copy2
        def broken(source, target):
            Path(target).write_bytes(b'partial')
            raise OSError('test copy interruption')
        with patch('user_storage.shutil.copy2', side_effect=broken), self.assertRaises(OSError):
            self.migrate()
        self.assertFalse((self.destination / 'config/system.json').exists())
        self.assertFalse(list(self.destination.rglob('.migrate-*.tmp')))
        self.migrate()
        self.assertEqual(json.loads((self.destination / 'config/system.json').read_text()), {'original': True})

    def test_concurrent_startups_finish_one_migration_without_losing_data(self):
        gc.collect()
        self.write(self.program, 'config/system.json', {'kept': True})
        self.write(self.old_home, 'accounts/native-game.dpapi', b'encrypted-test-data')
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _value: self.migrate(), range(4)))
        # Concurrent Windows resolve/mkdir can expose the same directory with
        # or without the extended-path prefix. Check filesystem identity.
        self.assertTrue(all(value.samefile(self.destination) for value in results), results)
        self.assertEqual((self.destination / 'accounts/native-game.dpapi').read_bytes(), b'encrypted-test-data')
        self.assertEqual(len(json.loads((self.destination / 'migration_state.json').read_text())['sources']), 2)

    def test_progress_paths_inside_the_old_program_are_moved_into_user_storage(self):
        source = self.write(self.program, 'config/system.json', {'route_plan': {'progress_source': {
            'file': str(self.program / 'logs/labyrinth_progress.json')}}})
        before = source.read_bytes()
        self.migrate()
        migrated = json.loads((self.destination / 'config/system.json').read_text())
        self.assertEqual(migrated['route_plan']['progress_source']['file'], 'logs/labyrinth_progress.json')
        self.assertEqual(source.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
