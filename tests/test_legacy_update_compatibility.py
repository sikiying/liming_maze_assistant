"""Run new deltas through the actual updater frozen in the V4.45 executable."""
import json
import os
from pathlib import Path
import subprocess
from types import ModuleType
import unittest
from unittest.mock import patch

import app_update as update
from build_incremental_update import build_update
from test_app_update import UpdateFixture
from update_repository import UpdateRepository


def load_legacy_updater():
    executable = Path(__file__).resolve().parents[1] / 'dist/V4.45' / update.MAIN_EXECUTABLE
    if not executable.is_file():
        raise unittest.SkipTest('V4.45 executable is required for the frozen-updater compatibility check')
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(executable)).open_embedded_archive('PYZ.pyz')
    module = ModuleType('legacy_v445_app_update')
    module.__file__ = str(executable.parent / 'app_update.py')
    exec(archive.extract('app_update'), module.__dict__)
    return module


class SingleEntryCompatibilityTests(UpdateFixture):
    def check_frozen_pair(self, version):
        root = Path(__file__).resolve().parents[1] / 'dist' / ('V' + version)
        names = (update.MANAGER_EXECUTABLE, update.MAIN_EXECUTABLE)
        if not all((root / name).is_file() for name in names):
            self.skipTest(f'V{version} frozen executables are required for this compatibility check')
        from PyInstaller.archive.readers import CArchiveReader
        self.configure_single_entry_upgrade()
        update.write_version(self.base, version)
        result = build_update(self.base, self.target, self.root / 'single-entry')
        for name in names:
            with self.subTest(program=name):
                archive = CArchiveReader(str(root / name)).open_embedded_archive('PYZ.pyz')
                old = ModuleType('legacy_app_update')
                old.__file__ = str(self.root / '_MEImissing/app_update.py')
                exec(archive.extract('app_update'), old.__dict__)
                self.assertEqual(old.APP_VERSION, version)
                stage, _ = old.stage_package(result['package'], self.base)
                role = 'manager' if name == update.MANAGER_EXECUTABLE else 'client'
                worker, plan = old.prepare_install(self.base, stage, restart=False, restart_target=role)
                self.assertEqual(worker.read_bytes(), (self.target / '_internal/apply_incremental_update.ps1').read_bytes())
                self.assertEqual(json.loads(plan.read_text(encoding='utf-8'))['restart_target'], role)

    def test_frozen_4x_updaters_can_prepare_single_entry_upgrade(self):
        self.check_frozen_pair('4.46.36')

    def test_frozen_500_updaters_can_prepare_single_entry_upgrade(self):
        self.check_frozen_pair('5.0.0')

    def test_frozen_509_updaters_can_prepare_single_entry_upgrade(self):
        self.check_frozen_pair('5.0.9')


class LegacyUpdaterCompatibilityTests(UpdateFixture):
    @classmethod
    def setUpClass(cls):
        cls.legacy = load_legacy_updater()

    @unittest.skipUnless(os.name == 'nt', 'Windows frozen manager update preparation')
    def test_actual_4466_manager_installs_an_unchanged_worker_from_the_delta(self):
        executable = Path(__file__).resolve().parents[1] / 'dist/V4.46.6' / update.MANAGER_EXECUTABLE
        if not executable.is_file():
            self.skipTest('V4.46.6 manager executable is required')
        from PyInstaller.archive.readers import CArchiveReader
        archive = CArchiveReader(str(executable)).open_embedded_archive('PYZ.pyz')
        old = ModuleType('legacy_v4466_manager_update')
        old.__file__ = str(self.root / '_MEImissing/app_update.py')
        exec(archive.extract('app_update'), old.__dict__)
        raw = Path(update.__file__).with_name('apply_incremental_update.ps1').read_bytes()
        for root in (self.base, self.target):
            (root / '_internal/apply_incremental_update.ps1').write_bytes(raw)
        result = build_update(self.base, self.target, self.root / 'manager-bootstrap')
        stage, _ = old.stage_package(result['package'], self.base)
        worker, plan = old.prepare_install(self.base, stage, restart=False, restart_target='manager')
        self.assertEqual(worker.read_bytes(), raw)
        process = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
            'Bypass', '-File', str(worker), '-PlanPath', str(plan)], capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(process.returncode, 0, process.stderr.decode(errors='replace'))
        status = json.loads((self.base / '.updates/last_result.json').read_text(encoding='utf-8-sig'))
        self.assertTrue(status['success'], status)
        self.assertEqual(status['installer_revision'], 3)
        self.assertEqual(old.installed_version(self.base), '4.36')

    def test_direct_packages_omit_added_changed_and_deleted_frozen_helpers(self):
        for operation in ('add', 'change', 'delete'):
            with self.subTest(operation=operation):
                old_helper, new_helper = self.base / 'account_tickets.py', self.target / 'account_tickets.py'
                old_helper.unlink(missing_ok=True)
                new_helper.unlink(missing_ok=True)
                if operation != 'add':
                    old_helper.write_bytes(b'old frozen module copy')
                if operation != 'delete':
                    new_helper.write_bytes(b'new frozen module copy')
                result = build_update(self.base, self.target, self.root / ('compatible-' + operation))
                manifest = json.loads((Path(result['package']).parent / 'latest.json').read_text(encoding='utf-8'))
                self.assertNotIn('account_tickets.py', [row['path'] for row in manifest['files'] + manifest['delete']])
                self.legacy.validate_manifest(manifest)
                stage, _ = self.legacy.stage_package(Path(result['package']), self.base, expected=manifest)
                self.legacy.verify_install(self.base, stage)
                self.assertEqual((self.base / 'config/system.json').read_bytes(), b'{"private_setting":true}')

    def test_server_rebuilds_an_unsafe_cached_package_without_replacing_history(self):
        (self.target / 'account_tickets.py').write_bytes(b'legacy loose module copy')
        repository = UpdateRepository(self.root / 'repository')
        repository.publish(self.base, notes='old release', warm_cache=False)
        repository.publish(self.target, notes='new release', warm_cache=False)
        snapshot = repository.root / 'versions/4.36/program.zip'
        archived_bytes = snapshot.read_bytes()
        old_cache = repository.root / 'versions/4.36/packages/4.35'
        old_cache.parent.mkdir(parents=True)
        # Emulate the already-issued 4.46.0 server policy and its persisted cache.
        with patch('update_repository.delta_inventory', side_effect=lambda rows: rows):
            repository._build_archive_delta('4.35', '4.36', old_cache, 'new release')
        unsafe = json.loads((old_cache / 'latest.json').read_text(encoding='utf-8'))
        old_hash = unsafe['package']['sha256']
        with self.assertRaisesRegex(ValueError, 'account_tickets.py'):
            self.legacy.validate_manifest(unsafe)
        fixed = repository.manifest('4.35', '4.36')
        self.assertNotEqual(fixed['package']['sha256'], old_hash)
        self.assertNotIn('account_tickets.py', [row['path'] for row in fixed['files'] + fixed['delete']])
        package = repository.package('4.36', '4.35', expected_hash=fixed['package']['sha256'])
        stage, _ = self.legacy.stage_package(package, self.base, expected=fixed)
        self.legacy.verify_install(self.base, stage)
        self.assertEqual(snapshot.read_bytes(), archived_bytes)
        self.assertEqual(repository.package('4.36', '4.35', expected_hash=old_hash).parent, old_cache)
        rollback = repository.manifest('4.36', '4.35')
        self.assertNotIn('account_tickets.py', [row['path'] for row in rollback['files'] + rollback['delete']])
        stage, _ = self.legacy.stage_package(repository.package('4.35', '4.36'), self.target, expected=rollback)
        self.legacy.verify_install(self.target, stage)


if __name__ == '__main__':
    unittest.main()
