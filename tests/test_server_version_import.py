import json
from pathlib import Path
import shutil
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.request import urlopen
import zipfile

import app_update as update
from server_settings import server_settings
from update_repository import UpdateRepository
from version_importer import ClientSource, VersionImporter
from server.battle_records_server import Handler, Service, ThreadingHTTPServer
from test_app_update import UpdateFixture


class ServerStorageTests(unittest.TestCase):
    def test_relative_paths_are_always_beside_server_and_cli_overrides_env_and_json(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'server_settings.json').write_text(json.dumps(dict(versions_dir='所有版本', updates_dir='仓库')),
                                                     encoding='utf-8-sig')
            settings = server_settings(root, environ={})
            self.assertEqual(settings['versions_dir'], root / '所有版本')
            self.assertEqual(settings['updates_dir'], root / '仓库')
            settings = server_settings(root, updates='command-cache', environ={'LIMING_UPDATES_DIR': 'env-cache',
                                                                              'LIMING_VERSIONS_DIR': 'env-versions'})
            self.assertEqual(settings['updates_dir'], root / 'command-cache')
            self.assertEqual(settings['versions_dir'], root / 'env-versions')

    def test_invalid_settings_and_overlapping_source_cache_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for payload in ([], {'versions_dir': ''}, {'auto_import': 'yes'}, {'scan_interval_seconds': 0},
                            {'versions_dir': 'same', 'updates_dir': 'same/cache'}, {'unknown': 'value'}):
                (root / 'server_settings.json').write_text(json.dumps(payload), encoding='utf-8')
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    server_settings(root, environ={})


class VersionImportTests(UpdateFixture):
    def setUp(self):
        super().setUp()
        self.drop = self.root / 'versions input'
        self.drop.mkdir()
        self.repository = UpdateRepository(self.root / 'server archive')
        self.scanner = VersionImporter(self.drop, self.repository, log=Mock())

    def add_zip(self, client, name, prefix='client'):
        path = self.drop / name
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as bundle:
            for file in client.rglob('*'):
                if file.is_file():
                    bundle.write(file, prefix + '/' + file.relative_to(client).as_posix())
        return path

    def scan_stable(self):
        self.scanner.scan_once()
        self.scanner.scan_once()

    def test_single_entry_folder_and_zip_preserve_modules_on_upgrade_and_rollback(self):
        self.configure_single_entry_upgrade()
        self.assertEqual(ClientSource(self.target).version, '5.1.0')
        self.add_zip(self.base, 'V5.0.9.zip', 'V5.0.9')
        path = self.add_zip(self.target, 'V5.1.0.zip', 'V5.1.0')
        self.assertEqual(ClientSource(path).version, '5.1.0')
        self.scan_stable()
        self.assertEqual(self.repository.latest_version(), '5.1.0')
        with zipfile.ZipFile(self.repository.root / 'versions/5.1.0/program.zip') as archive:
            for name in (update.MANAGER_EXECUTABLE, *update.SINGLE_ENTRY_MODULES):
                self.assertIn('files/' + name, archive.namelist())
            self.assertNotIn('files/' + update.MAIN_EXECUTABLE, archive.namelist())
        for base, target, folder in (('5.0.9', '5.1.0', self.base), ('5.1.0', '5.0.9', self.target)):
            manifest = self.repository.manifest(base, target)
            stage, _ = update.stage_package(self.repository.package(target, base), folder, expected=manifest)
            self.assertEqual(update.verify_install(folder, stage)['version'], target)
            worker, _ = update.prepare_install(folder, stage, restart=False, restart_target='manager')
            self.assertEqual(worker.read_bytes(), (self.target / '_internal/apply_incremental_update.ps1').read_bytes())

    def test_incomplete_manager_is_not_a_client_even_with_a_valid_backup(self):
        self.configure_single_entry_upgrade()
        (self.base / update.MAIN_EXECUTABLE).unlink()
        (self.target / update.SINGLE_ENTRY_MODULES[0]).unlink()
        for folder, label in ((self.base, 'old'), (self.target, 'new')):
            backup = folder / '.updates' / 'stage' / 'backup'
            update.write_version(backup, '4.35')
            (backup / update.MAIN_EXECUTABLE).write_bytes(b'backup')
            for source in (folder, self.add_zip(folder, label + '.zip')):
                with self.assertRaisesRegex(ValueError, '完整客户端'):
                    ClientSource(source)

    def test_full_version_zip_keeps_zero_patch_through_import_upgrade_and_rollback(self):
        update.write_version(self.base, '4.45')
        update.write_version(self.target, '4.46.0')
        (self.target / 'account_tickets.py').write_text('# account ticket reader\n', encoding='utf-8')
        self.add_zip(self.base, 'V4.45.zip', 'V4.45')
        path = self.add_zip(self.target, 'V4.46.0.zip', 'V4.46.0')
        self.assertEqual(ClientSource(path).version, '4.46.0')
        self.scan_stable()
        self.assertEqual(self.repository.latest_version(), '4.46.0')
        self.assertEqual([row['version'] for row in self.repository.versions()], ['4.46.0', '4.45'])
        self.assertTrue((self.repository.root / 'versions/4.46.0/program.zip').is_file())
        self.assertFalse((self.repository.root / 'versions/4.46').exists())
        for base, target, client in (('4.45', '4.46.0', self.base), ('4.46.0', '4.45', self.target)):
            manifest = self.repository.manifest(base, target)
            self.assertEqual((manifest['base_version'], manifest['version']), (base, target))
            stage, _ = update.stage_package(self.repository.package(target, base), client, expected=manifest)
            self.assertEqual(update.verify_install(client, stage)['version'], target)
        with zipfile.ZipFile(self.repository.root / 'versions/4.46.0/program.zip') as bundle:
            self.assertIn('files/account_tickets.py', bundle.namelist())
        self.assertEqual(UpdateRepository(self.repository.root).latest_version(), '4.46.0')

    def test_zip_is_detected_by_metadata_after_stability_and_private_data_is_not_archived(self):
        source = self.add_zip(self.base, 'arbitrary file name.zip', 'outer/client')
        before = source.read_bytes()
        self.scanner.scan_once()
        self.assertEqual(self.repository.versions(), [])
        self.scanner.scan_once()
        self.assertEqual(self.repository.latest_version(), '4.35')
        self.assertEqual(source.read_bytes(), before)
        with zipfile.ZipFile(self.repository.root / 'versions/4.35/program.zip') as bundle:
            self.assertIn('files/liming_maze_assistant.exe', bundle.namelist())
            self.assertFalse(any('/config/' in name or '/data/' in name for name in bundle.namelist()))

    def test_folder_and_newer_zip_are_imported_and_old_versions_survive(self):
        folder = self.drop / '旧版/client'
        shutil.copytree(self.base, folder)
        self.add_zip(self.target, 'new.zip')
        self.scan_stable()
        self.assertEqual(self.repository.latest_version(), '4.36')
        self.assertEqual([row['version'] for row in self.repository.versions()], ['4.36', '4.35'])
        manifest = self.repository.manifest('4.35')
        stage, _ = update.stage_package(self.repository.package('4.36', '4.35'), self.base, expected=manifest)
        update.verify_install(self.base, stage)

    def test_client_zip_ignores_nested_update_staging_when_identifying_the_version(self):
        staged = self.base / '.updates/staged/files'
        staged.mkdir(parents=True)
        update.write_version(staged, '4.36')
        (staged / 'liming_maze_assistant.exe').write_bytes(b'staged update')
        path = self.add_zip(self.base, 'client-with-local-cache.zip')
        self.assertEqual(ClientSource(path).version, '4.35')
        self.scan_stable()
        self.assertEqual(self.repository.latest_version(), '4.35')
        with zipfile.ZipFile(self.repository.root / 'versions/4.35/program.zip') as bundle:
            self.assertFalse(any('.updates/' in name for name in bundle.namelist()))

    def test_version_named_zip_with_chinese_programs_is_recognized_and_archived(self):
        (self.target / 'liming_maze_assistant.exe').rename(self.target / update.MAIN_EXECUTABLE)
        (self.target / update.MANAGER_EXECUTABLE).write_bytes(b'named manager')
        update.write_version(self.target, '4.42')
        self.add_zip(self.target, 'V4.42.zip', 'V4.42')
        self.scan_stable()
        self.assertEqual(self.repository.latest_version(), '4.42')
        with zipfile.ZipFile(self.repository.root / 'versions/4.42/program.zip') as bundle:
            self.assertIn('files/' + update.MAIN_EXECUTABLE, bundle.namelist())
            self.assertIn('files/' + update.MANAGER_EXECUTABLE, bundle.namelist())

    def test_same_version_is_never_overwritten(self):
        self.add_zip(self.base, 'a.zip')
        self.scan_stable()
        archive = self.repository.root / 'versions/4.35/program.zip'
        before = archive.read_bytes()
        (self.base / 'liming_maze_assistant.exe').write_bytes(b'changed same version')
        self.add_zip(self.base, 'b.zip')
        self.scan_stable()
        self.assertEqual(archive.read_bytes(), before)
        self.assertTrue(any(row['state'] == 'archived' for row in self.scanner.status()['items']))

    def test_manual_rollback_is_not_undone_when_an_older_version_is_added(self):
        self.add_zip(self.base, 'old.zip'); self.add_zip(self.target, 'new.zip')
        self.scan_stable()
        self.repository.activate('4.35')
        older = self.root / 'even older'
        shutil.copytree(self.base, older)
        update.write_version(older, '4.34')
        self.add_zip(older, 'older.zip')
        self.scan_stable()
        self.assertEqual(self.repository.latest_version(), '4.35')

    def test_partial_zip_is_retried_after_it_finishes_copying(self):
        path = self.drop / 'copying.zip'
        path.write_bytes(b'not a complete ZIP')
        self.scanner.scan_once()
        self.assertEqual(self.repository.versions(), [])
        self.add_zip(self.base, path.name)
        self.scan_stable()
        self.assertEqual(self.repository.latest_version(), '4.35')

    def test_unreadable_zip_does_not_prevent_other_versions_from_importing(self):
        self.add_zip(self.base, 'unsupported.zip')
        self.add_zip(self.target, 'valid.zip')
        original = ClientSource._zip_items
        def read_items(bundle):
            if Path(bundle.filename).name == 'unsupported.zip':
                raise NotImplementedError('unsupported compression')
            return original(bundle)
        with patch.object(ClientSource, '_zip_items', side_effect=read_items):
            self.scan_stable()
        self.assertEqual(self.repository.latest_version(), '4.36')
        self.assertTrue(any(row['file'] == 'unsupported.zip' and row['state'] == 'error'
                            for row in self.scanner.status()['items']))

    def test_invalid_zip_paths_duplicate_paths_and_delta_packages_are_rejected(self):
        for index, bad in enumerate(('../outside.exe', '/absolute.exe', 'C:/outside.exe')):
            path = self.drop / f'bad-{index}.zip'
            with zipfile.ZipFile(path, 'w') as bundle:
                bundle.writestr(bad, b'bad')
            with self.assertRaises(ValueError):
                ClientSource(path)
        path = self.add_zip(self.base, 'case-conflict.zip')
        with zipfile.ZipFile(path, 'a') as bundle:
            bundle.writestr('client/ASSETS/a.bin', b'conflicting file')
        with self.assertRaisesRegex(ValueError, '大小写'):
            ClientSource(path)
        path = self.add_zip(self.base, 'symlink.zip')
        with zipfile.ZipFile(path, 'a') as bundle:
            info = zipfile.ZipInfo('client/assets/link')
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            bundle.writestr(info, '../outside')
        with self.assertRaisesRegex(ValueError, '符号链接'):
            ClientSource(path)
        path = self.add_zip(self.base, 'delta.zip')
        with zipfile.ZipFile(path, 'a') as bundle:
            bundle.writestr('manifest.json', '{}')
        with self.assertRaisesRegex(ValueError, '增量'):
            ClientSource(path)

    def test_new_deltas_do_not_extract_all_unchanged_assets(self):
        self.repository.publish(self.base, warm_cache=False)
        self.repository.publish(self.target, warm_cache=False)
        with patch.object(self.repository, '_extract_snapshot', side_effect=AssertionError('must not extract whole snapshots')):
            manifest = self.repository.manifest('4.35', '4.36')
        self.assertEqual(manifest['version'], '4.36')
        stage, _ = update.stage_package(self.repository.package('4.36', '4.35'), self.base, expected=manifest)
        update.verify_install(self.base, stage)


class AutoImportHttpTests(UpdateFixture):
    def test_running_service_detects_new_files_and_delivers_upgrade_without_restart(self):
        drop, cache = self.root / 'all versions', self.root / 'cache'
        service = Service(self.root / 'records.sqlite3', updates_path=cache, version_source=drop,
                          auto_import=True, scan_interval=.05)
        service.version_importer.log = Mock()
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.service = service
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            service.version_importer.start()
            origin = f'http://127.0.0.1:{server.server_port}'
            with urlopen(origin + '/health', timeout=2) as response:
                self.assertTrue(json.load(response)['ok'])
            with urlopen(origin + '/api/updates/import-status', timeout=2) as response:
                self.assertTrue(json.load(response)['enabled'])
            for client, version in ((self.base, '4.35'), (self.target, '4.36')):
                drop.mkdir(exist_ok=True)
                copying = drop / 'upload.uploading'
                with zipfile.ZipFile(copying, 'w') as bundle:
                    for file in client.rglob('*'):
                        if file.is_file():
                            bundle.write(file, 'client/' + file.relative_to(client).as_posix())
                copying.rename(drop / f'{version}.zip')
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline:
                    try:
                        if service.updates.latest_version() == version:
                            break
                    except FileNotFoundError:
                        pass
                    time.sleep(.02)
                else:
                    self.fail(f'Version {version} was not imported: {service.version_importer.status()}')
            versions = update.list_versions(origin)
            self.assertEqual(versions['latest'], '4.36')
            self.assertEqual([row['version'] for row in versions['versions']], ['4.36', '4.35'])
            manifest, source = update.check_update(origin, '4.35')
            package = self.root / 'download.zip'
            update.download_package(manifest, source, package)
            stage, _ = update.stage_package(package, self.base, expected=manifest)
            self.assertEqual(update.verify_install(self.base, stage)['version'], '4.36')
        finally:
            service.version_importer.stop()
            server.shutdown()
            server.server_close()
            worker.join(3)


if __name__ == '__main__':
    unittest.main()
