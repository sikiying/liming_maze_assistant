"""Exercise actual update packages and the Windows installer against temp clients."""
import copy
from functools import partial
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import app_update as update
from build_incremental_update import build_update


class UpdateFixture(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='liming-update-test-')
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.base, self.target = self.root / '旧 client', self.root / '新 client'
        self.base.mkdir()
        for relative, raw in {
            'liming_maze_assistant.exe': b'original executable',
            '_internal/stable.dll': b'unchanged runtime',
            'assets/a.bin': b'original asset', 'assets/z.bin': b'locked asset',
            'unit/removed.png': b'obsolete asset',
            'config/system.json': b'{"private_setting":true}',
            'config/team_presets.json': b'{"custom_teams":[]}',
            'data/history.jsonl': b'private history', 'logs/run.log': b'private log',
            'accounts.json': b'private account',
        }.items():
            path = self.base / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        update.write_version(self.base, '4.35')
        shutil.copytree(self.base, self.target)
        update.write_version(self.target, '4.36')
        (self.target / 'liming_maze_assistant.exe').write_bytes(b'updated executable')
        (self.target / 'assets/a.bin').write_bytes(b'updated asset')
        (self.target / 'assets/z.bin').write_bytes(b'updated locked asset')
        (self.target / 'assets/new.bin').write_bytes(b'new asset')
        (self.target / 'unit/removed.png').unlink()
        (self.target / 'config/system.json').write_bytes(b'{"publisher_setting":true}')
        self.result = build_update(self.base, self.target, self.root / 'published', notes='测试增量更新')
        self.package = Path(self.result['package'])
        self.manifest = json.loads((self.package.parent / 'latest.json').read_text(encoding='utf-8'))

    def stage(self, **kwargs):
        return update.stage_package(self.package, self.base, **kwargs)

    def configure_single_entry_upgrade(self):
        update.write_version(self.base, '5.0.9')
        (self.base / 'liming_maze_assistant.exe').rename(self.base / update.MAIN_EXECUTABLE)
        (self.base / update.MANAGER_EXECUTABLE).write_bytes(b'old account manager')
        (self.base / '_internal/apply_incremental_update.ps1').write_bytes(b'# old worker fixture')
        update.write_version(self.target, '5.1.0')
        (self.target / 'liming_maze_assistant.exe').unlink()
        (self.target / update.MANAGER_EXECUTABLE).write_bytes(b'combined application')
        for module in update.SINGLE_ENTRY_MODULES:
            (self.target / module).write_bytes(b'module fixture')
        shutil.copyfile(Path(update.__file__).with_name('apply_incremental_update.ps1'),
                        self.target / '_internal/apply_incremental_update.ps1')

    def rewrite_zip(self, manifest=None, extra=None, corrupt=None):
        path = self.root / 'modified.zip'
        with zipfile.ZipFile(self.package) as source, zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as target:
            for info in source.infolist():
                raw = source.read(info)
                if info.filename == 'manifest.json' and manifest is not None:
                    raw = json.dumps(manifest).encode()
                if info.filename == corrupt:
                    raw = b'corrupted'
                target.writestr(info.filename, raw)
            if extra:
                target.writestr(extra, b'unexpected')
        return path


class UpdatePackageTests(UpdateFixture):
    def test_combined_manager_needs_both_modules_and_wins_over_stale_exe(self):
        self.configure_single_entry_upgrade()
        self.assertEqual(update.client_executable(self.base), self.base / update.MAIN_EXECUTABLE)
        (self.base / update.MAIN_EXECUTABLE).unlink()
        self.assertIsNone(update.client_executable(self.base))
        self.assertEqual(update.client_executable(self.target), self.target / update.MANAGER_EXECUTABLE)
        for name in update.SINGLE_ENTRY_MODULES:
            path = self.target / name
            path.write_bytes(b'')
            self.assertIsNone(update.client_executable(self.target))
            path.unlink()
            self.assertIsNone(update.client_executable(self.target))
            path.write_bytes(b'fixture')
        (self.target / update.MAIN_EXECUTABLE).write_bytes(b'leftover')
        self.assertEqual(update.client_executable(self.target), self.target / update.MANAGER_EXECUTABLE)

    def test_combined_upgrade_requires_complete_result_before_shutdown(self):
        self.configure_single_entry_upgrade()
        result = build_update(self.base, self.target, self.root / 'single-entry')
        stage, manifest = update.stage_package(result['package'], self.base)
        manifest['files'] = [row for row in manifest['files'] if row['path'] != update.SINGLE_ENTRY_MODULES[0]]
        update.write_json(stage / 'manifest.json', manifest)
        with self.assertRaisesRegex(ValueError, '配套模块'):
            update.prepare_install(self.base, stage)
        self.assertFalse((stage / 'install-plan.json').exists())
        self.assertEqual(update.installed_version(self.base), '5.0.9')

    def test_combined_version_only_update_reuses_existing_modules(self):
        self.configure_single_entry_upgrade()
        copy = self.root / 'next'
        shutil.copytree(self.target, copy)
        update.write_version(copy, '5.1.1')
        result = build_update(self.target, copy, self.root / 'single-version')
        stage, manifest = update.stage_package(result['package'], self.target)
        self.assertEqual({row['path'] for row in manifest['files']},
                         {update.VERSION_FILE, '_internal/apply_incremental_update.ps1'})
        self.assertEqual(update.verify_install(self.target, stage)['version'], '5.1.1')
        (self.target / update.SINGLE_ENTRY_MODULES[1]).unlink()
        with self.assertRaisesRegex(ValueError, '配套模块'):
            update.verify_install(self.target, stage)

    def test_version_only_delta_includes_the_unchanged_installer(self):
        script = self.base / '_internal/apply_incremental_update.ps1'
        script.write_bytes(Path(update.__file__).with_name('apply_incremental_update.ps1').read_bytes())
        target = self.root / 'version-only-target'
        shutil.copytree(self.base, target)
        update.write_version(target, '4.36')
        result = build_update(self.base, target, self.root / 'version-only-package')
        stage, manifest = update.stage_package(result['package'], self.base)
        self.assertEqual({row['path'] for row in manifest['files']},
                         {update.VERSION_FILE, '_internal/apply_incremental_update.ps1'})
        row = next(row for row in manifest['files'] if row['path'].endswith('.ps1'))
        self.assertEqual(row['sha256'], row['previous_sha256'])
        self.assertEqual((stage / 'files' / row['path']).read_bytes(), script.read_bytes())

    def test_only_changes_are_packaged_and_private_files_are_preserved(self):
        names = {row['path'] for row in self.manifest['files']}
        self.assertEqual(names, {'assets/a.bin', 'assets/z.bin', 'assets/new.bin',
                                 'liming_maze_assistant.exe', update.VERSION_FILE})
        self.assertEqual([row['path'] for row in self.manifest['delete']], ['unit/removed.png'])
        stage, manifest = self.stage(expected=self.manifest)
        self.assertEqual(update.verify_install(self.base, stage), update.manifest_core(manifest))
        self.assertEqual((self.base / 'config/system.json').read_bytes(), b'{"private_setting":true}')
        self.assertFalse((self.base / 'assets/new.bin').exists())
        self.assertEqual((stage / 'files/assets/new.bin').read_bytes(), b'new asset')

    def test_version_comparison_is_numeric_and_base_specific(self):
        self.assertGreater(update.version_key('4.100'), update.version_key('4.99'))
        self.assertEqual(update.version_key('4.36.0'), update.version_key('4.36'))
        self.assertFalse(update.compatible_manifest(self.manifest, '4.36'))
        with self.assertRaisesRegex(ValueError, '适用于'):
            update.compatible_manifest(self.manifest, '4.34')
        with self.assertRaisesRegex(ValueError, '无需安装'):
            self.stage(current='4.36')

    def test_modified_base_or_stage_stops_before_any_replacement(self):
        stage, _ = self.stage()
        (self.base / 'assets/a.bin').write_bytes(b'local customization')
        with self.assertRaisesRegex(ValueError, '基础文件已变动'):
            update.verify_install(self.base, stage)
        self.assertEqual(update.installed_version(self.base), '4.35')
        (self.base / 'assets/a.bin').write_bytes(b'original asset')
        (stage / 'files/assets/a.bin').write_bytes(b'altered after download')
        with self.assertRaisesRegex(ValueError, '暂存文件校验失败'):
            update.verify_install(self.base, stage)

    def test_path_aliases_traversal_and_private_paths_are_rejected(self):
        for path in ('../escape', '/assets/a', 'assets/../config/system.json', 'config/system.json',
                     'data/history', 'accounts.json', '_internal/config/system.json',
                     'assets/a:stream', 'assets\\a', 'assets/NUL.txt', 'assets/a.', 'assets/a '):
            with self.subTest(path=path), self.assertRaises(ValueError):
                update.managed_path(path)
        for path in ('assets/new.png', '_internal/runtime.dll', '使用说明.txt'):
            self.assertEqual(update.managed_path(path), path)

    def test_undeclared_archive_members_and_corrupt_files_are_rejected(self):
        for extra in ('../outside.txt', 'files/config/system.json', 'extra.exe'):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, '未声明'):
                update.stage_package(self.rewrite_zip(extra=extra), self.base)
        with self.assertRaisesRegex(ValueError, '大小|校验'):
            update.stage_package(self.rewrite_zip(corrupt='files/assets/a.bin'), self.base)
        self.assertFalse((self.root / 'outside.txt').exists())

    def test_manifest_identity_duplicates_and_mismatched_download_are_rejected(self):
        for mutate in (lambda m: m.update(app='other'),
                       lambda m: m['files'].append(dict(m['files'][0], path=m['files'][0]['path'].upper())),
                       lambda m: m['files'][0].update(path='config/system.json')):
            manifest = copy.deepcopy(self.manifest)
            mutate(manifest)
            with self.assertRaises(ValueError):
                update.validate_manifest(manifest)
        manifest = copy.deepcopy(self.manifest)
        manifest['notes'] = 'different published manifest'
        with self.assertRaisesRegex(ValueError, '不一致'):
            self.stage(expected=manifest)

    def test_cancelled_extraction_removes_only_its_own_staging_directory(self):
        event = threading.Event()
        event.set()
        with self.assertRaisesRegex(ValueError, '取消'):
            self.stage(cancel=event)
        self.assertEqual(list((self.base / '.updates').glob('update-*')), [])
        self.assertTrue((self.base / 'assets/a.bin').is_file())

    def test_baseline_version_must_be_explicit_for_legacy_releases(self):
        (self.base / update.VERSION_FILE).unlink()
        with self.assertRaisesRegex(ValueError, 'base-version'):
            build_update(self.base, self.target, self.root / 'legacy-failed')
        result = build_update(self.base, self.target, self.root / 'legacy', base_version='4.35')
        self.assertEqual(result['base_version'], '4.35')

    def test_online_check_download_and_stage_with_relative_package_url(self):
        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=self.package.parent))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/latest.json'
            manifest, source = update.check_update(url)
            downloaded = self.root / 'download.zip'
            progress = []
            update.download_package(manifest, source, downloaded, progress=lambda *args: progress.append(args))
            self.assertTrue(progress)
            self.assertEqual(update.file_hash(downloaded), self.manifest['package']['sha256'])
            stage, _ = update.stage_package(downloaded, self.base, expected=manifest)
            self.assertEqual(update.verify_install(self.base, stage)['version'], '4.36')
            broken = copy.deepcopy(manifest)
            broken['package']['sha256'] = '0' * 64
            downloaded.unlink()
            with self.assertRaisesRegex(ValueError, '校验失败'):
                update.download_package(broken, source, downloaded)
            self.assertFalse(downloaded.exists())
        finally:
            server.shutdown()
            server.server_close()
            worker.join(3)

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell installer')
    def test_directory_junction_cannot_redirect_installed_payload(self):
        stage, _ = self.stage()
        outside = self.root / 'outside'
        outside.mkdir()
        moved = self.base / 'original-assets'
        (self.base / 'assets').rename(moved)
        # Creation is a native PowerShell operation; no shell-built deletion.
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
            '& { param($link,$target) New-Item -ItemType Junction -Path $link -Target $target | Out-Null }',
            str(self.base / 'assets'), str(outside)], capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        with self.assertRaises(ValueError):
            update.verify_install(self.base, stage)
        self.assertEqual(list(outside.iterdir()), [])


@unittest.skipUnless(os.name == 'nt', 'Windows PowerShell installer')
class InstallerTests(UpdateFixture):
    def test_frozen_manager_can_use_the_installed_shared_worker(self):
        installed = self.base / '_internal/apply_incremental_update.ps1'
        installed.write_bytes(Path(update.__file__).with_name('apply_incremental_update.ps1').read_bytes())
        stage, _ = self.stage()
        with patch.object(update, '__file__', str(self.root / '_MEImissing/app_update.py')):
            worker, plan = update.prepare_install(self.base, stage, restart=False, restart_target='manager')
        self.assertEqual(worker.read_bytes(), installed.read_bytes())
        self.assertEqual(json.loads(plan.read_text(encoding='utf-8'))['restart_target'], 'manager')

    def test_missing_embedded_and_shared_workers_has_an_actionable_error(self):
        stage, _ = self.stage()
        with patch.object(update, '__file__', str(self.root / '_MEImissing/app_update.py')):
            with self.assertRaisesRegex(FileNotFoundError, '完整解压最新版客户端'):
                update.prepare_install(self.base, stage, restart=False)

    def test_manager_restart_plan_preserves_target_and_rejects_unknown_program(self):
        stage, _ = self.stage()
        _, plan = update.prepare_install(self.base, stage, restart_target='manager')
        self.assertEqual(json.loads(plan.read_text(encoding='utf-8'))['restart_target'], 'manager')
        with self.assertRaisesRegex(ValueError, '启动的程序无效'):
            update.prepare_install(self.base, stage, restart_target='../other.exe')

    def test_prepare_install_uses_the_verified_target_installer(self):
        installer = self.target / '_internal/apply_incremental_update.ps1'
        installer.write_text('# verified target installer\n', encoding='utf-8-sig')
        result = build_update(self.base, self.target, self.root / 'new-installer')
        stage, _ = update.stage_package(result['package'], self.base)
        worker, _ = update.prepare_install(self.base, stage, restart=False)
        self.assertEqual(worker.read_bytes(), installer.read_bytes())

    def test_tampered_staged_worker_does_not_fall_back_to_a_local_worker(self):
        installer = self.target / '_internal/apply_incremental_update.ps1'
        installer.write_text('# verified target installer\n', encoding='utf-8-sig')
        result = build_update(self.base, self.target, self.root / 'tampered-worker')
        stage, _ = update.stage_package(result['package'], self.base)
        (stage / 'files/_internal/apply_incremental_update.ps1').write_bytes(b'altered')
        with self.assertRaisesRegex(ValueError, '暂存文件校验失败'):
            update.prepare_install(self.base, stage, restart=False)

    def test_installer_environment_does_not_reuse_the_old_bootloader(self):
        stage, _ = self.stage()
        with patch.object(update.sys, 'frozen', True, create=True), \
             patch.dict(os.environ, {'_PYI_ARCHIVE_FILE': 'old.exe', '_MEIPASS2': 'old-runtime'}), \
             patch('app_update.subprocess.Popen') as launch:
            update.launch_installer(self.base, stage)
        environment = launch.call_args.kwargs['env']
        self.assertEqual(environment['PYINSTALLER_RESET_ENVIRONMENT'], '1')
        self.assertNotIn('_PYI_ARCHIVE_FILE', environment)
        self.assertNotIn('_MEIPASS2', environment)

    def run_installer(self, stage):
        script, plan = update.prepare_install(self.base, stage, parent_pid=2147483647, restart=False)
        process = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
            'Bypass', '-File', str(script), '-PlanPath', str(plan)], capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(process.returncode, 0, process.stderr.decode(errors='replace'))
        return json.loads((self.base / '.updates/last_result.json').read_text(encoding='utf-8-sig'))

    def test_real_installer_replaces_deletes_and_backs_up_without_touching_local_state(self):
        private = {name: (self.base / name).read_bytes() for name in
                   ('config/system.json', 'config/team_presets.json', 'data/history.jsonl', 'logs/run.log', 'accounts.json')}
        stage, _ = self.stage()
        result = self.run_installer(stage)
        self.assertTrue(result['success'], result)
        self.assertEqual(update.installed_version(self.base), '4.36')
        self.assertEqual((self.base / 'liming_maze_assistant.exe').read_bytes(), b'updated executable')
        self.assertEqual((self.base / 'assets/a.bin').read_bytes(), b'updated asset')
        self.assertFalse((self.base / 'unit/removed.png').exists())
        self.assertEqual((stage / 'backup/assets/a.bin').read_bytes(), b'original asset')
        for name, raw in private.items():
            self.assertEqual((self.base / name).read_bytes(), raw)

    def test_manager_executable_is_included_and_can_be_installed_with_the_assistant(self):
        (self.target / 'liming_multi_account_manager.exe').write_bytes(b'account manager executable')
        result = build_update(self.base, self.target, self.root / 'two-exe-update')
        stage, manifest = update.stage_package(result['package'], self.base)
        self.assertIn('liming_multi_account_manager.exe', {row['path'] for row in manifest['files']})
        status = self.run_installer(stage)
        self.assertTrue(status['success'], status)
        self.assertEqual((self.base / 'liming_multi_account_manager.exe').read_bytes(), b'account manager executable')

    def test_chinese_executable_names_can_upgrade_and_rollback_legacy_names(self):
        legacy = self.root / 'legacy-client'
        shutil.copytree(self.base, legacy)
        (self.target / 'liming_maze_assistant.exe').rename(self.target / update.MAIN_EXECUTABLE)
        (self.target / update.MANAGER_EXECUTABLE).write_bytes(b'named manager executable')
        private = (self.base / 'config/system.json').read_bytes()
        result = build_update(self.base, self.target, self.root / 'named-upgrade')
        stage, _ = update.stage_package(result['package'], self.base)
        self.assertTrue(self.run_installer(stage)['success'])
        self.assertFalse((self.base / 'liming_maze_assistant.exe').exists())
        self.assertTrue((self.base / update.MAIN_EXECUTABLE).is_file())
        self.assertTrue((self.base / update.MANAGER_EXECUTABLE).is_file())
        self.assertEqual((self.base / 'config/system.json').read_bytes(), private)
        result = build_update(self.base, legacy, self.root / 'named-rollback', allow_downgrade=True)
        stage, _ = update.stage_package(result['package'], self.base)
        self.assertTrue(self.run_installer(stage)['success'])
        self.assertTrue((self.base / 'liming_maze_assistant.exe').is_file())
        self.assertFalse((self.base / update.MAIN_EXECUTABLE).exists())
        self.assertFalse((self.base / update.MANAGER_EXECUTABLE).exists())
        self.assertEqual((self.base / 'config/system.json').read_bytes(), private)

    def test_file_occupancy_failure_rolls_back_preceding_replacements(self):
        stage, _ = self.stage()
        with (self.base / 'assets/z.bin').open('rb'):
            result = self.run_installer(stage)
        self.assertFalse(result['success'])
        self.assertEqual((self.base / 'assets/a.bin').read_bytes(), b'original asset')
        self.assertFalse((self.base / 'assets/new.bin').exists())
        self.assertEqual((self.base / 'assets/z.bin').read_bytes(), b'locked asset')
        self.assertEqual(update.installed_version(self.base), '4.35')
        self.assertTrue((self.base / 'unit/removed.png').exists())
        self.assertEqual((stage / 'backup/assets/a.bin').read_bytes(), b'original asset')

    def test_worker_rechecks_hashes_after_gui_has_exited(self):
        stage, _ = self.stage()
        script, plan = update.prepare_install(self.base, stage, parent_pid=2147483647, restart=False)
        (self.base / 'assets/a.bin').write_bytes(b'changed after GUI preflight')
        process = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
            'Bypass', '-File', str(script), '-PlanPath', str(plan)], capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(process.returncode, 0)
        result = json.loads((self.base / '.updates/last_result.json').read_text(encoding='utf-8-sig'))
        self.assertFalse(result['success'])
        self.assertEqual((self.base / 'assets/a.bin').read_bytes(), b'changed after GUI preflight')
        self.assertEqual(update.installed_version(self.base), '4.35')

    def test_real_installer_returns_to_selected_older_version(self):
        result = build_update(self.target, self.base, self.root / 'rollback', allow_downgrade=True)
        stage, manifest = update.stage_package(result['package'], self.target)
        self.assertTrue(manifest['rollback'])
        before_config = (self.target / 'config/system.json').read_bytes()
        script, plan = update.prepare_install(self.target, stage, parent_pid=2147483647, restart=False)
        process = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
            'Bypass', '-File', str(script), '-PlanPath', str(plan)], capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(process.returncode, 0, process.stderr)
        status = json.loads((self.target / '.updates/last_result.json').read_text(encoding='utf-8-sig'))
        self.assertTrue(status['success'], status)
        self.assertEqual(update.installed_version(self.target), '4.35')
        self.assertEqual((self.target / 'liming_maze_assistant.exe').read_bytes(), b'original executable')
        self.assertEqual((self.target / 'unit/removed.png').read_bytes(), b'obsolete asset')
        self.assertFalse((self.target / 'assets/new.bin').exists())
        self.assertEqual((self.target / 'config/system.json').read_bytes(), before_config)


if __name__ == '__main__':
    unittest.main()
