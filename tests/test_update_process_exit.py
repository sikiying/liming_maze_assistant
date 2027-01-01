"""Exercise locked EXEs, residual processes and post-install restart on Windows."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import app_update as update
from build_incremental_update import build_update
from test_app_update import UpdateFixture


@unittest.skipUnless(os.name == 'nt', 'Windows executable replacement')
class UpdateProcessExitTests(UpdateFixture):
    @classmethod
    def setUpClass(cls):
        cls.compilation = tempfile.TemporaryDirectory(prefix='update-process-exes-')
        cls.addClassCleanup(cls.compilation.cleanup)
        root = Path(cls.compilation.name)
        compiler = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        if not compiler.is_file():
            raise unittest.SkipTest('Windows .NET Framework C# compiler unavailable')
        source = r'''
using System;
using System.Diagnostics;
using System.IO;
using System.Threading;
class TestClient {
    static void Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        if (args.Length > 1 && args[0] == "--hold-lock") {
            Directory.CreateDirectory(Path.Combine(root, ".updates"));
            using (var file = File.Open(Path.Combine(root, ".updates/install.lock"), FileMode.OpenOrCreate,
                                       FileAccess.ReadWrite, FileShare.None)) {
                File.WriteAllText(args[1], Process.GetCurrentProcess().Id.ToString());
                while (true) Thread.Sleep(50);
            }
        }
        if (args.Length > 1 && args[0] == "--linger") {
            File.WriteAllText(args[1], Process.GetCurrentProcess().Id.ToString());
            while (true) Thread.Sleep(50);
        }
        File.WriteAllText(Path.Combine(root, "restarted.txt"), "__BUILD__|reset=" +
            Environment.GetEnvironmentVariable("PYINSTALLER_RESET_ENVIRONMENT") + "|archive=" +
            Environment.GetEnvironmentVariable("_PYI_ARCHIVE_FILE"));
        File.WriteAllText(Path.Combine(root, "restarted-program.txt"),
            Path.GetFileName(Process.GetCurrentProcess().MainModule.FileName) + "|" + String.Join(" ", args));
    }
}
'''
        cls.executables = {}
        for build in ('old', 'new'):
            file = root / (build + '.cs')
            file.write_text(source.replace('__BUILD__', build), encoding='utf-8-sig')
            executable = root / (build + '.exe')
            result = subprocess.run([str(compiler), '/nologo', '/target:winexe', '/out:' + str(executable), str(file)],
                                    capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                raise RuntimeError(result.stdout.decode(errors='replace') + result.stderr.decode(errors='replace'))
            cls.executables[build] = executable

    def setUp(self):
        super().setUp()
        self.program = self.base / 'liming_maze_assistant.exe'
        shutil.copyfile(self.executables['old'], self.program)
        shutil.copyfile(self.executables['new'], self.target / self.program.name)

    def start_helper(self, executable, mode='--linger'):
        ready = self.root / ('ready-' + str(time.time_ns()))
        process = subprocess.Popen([str(executable), mode, str(ready)], creationflags=subprocess.CREATE_NO_WINDOW)
        def cleanup():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail('Test helper exited before becoming ready')
            time.sleep(.02)
        self.assertTrue(ready.exists())
        return process

    def build_stage(self, suffix):
        result = build_update(self.base, self.target, self.root / suffix)
        return update.stage_package(result['package'], self.base)[0]

    def install(self, stage, *, restart=False, parent_pid=2147483647, restart_target='client', serial=''):
        script, plan = update.prepare_install(self.base, stage, parent_pid=parent_pid,
                                               restart=restart, shutdown_timeout=1,
                                               restart_target=restart_target, serial=serial)
        environment = dict(os.environ, _PYI_ARCHIVE_FILE='stale.exe', _PYI_PARENT_PROCESS_LEVEL='1')
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                                 'Bypass', '-File', str(script), '-PlanPath', str(plan)],
                                capture_output=True, timeout=25, env=environment,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        return json.loads((self.base / '.updates/last_result.json').read_text(encoding='utf-8-sig'))

    def test_reaps_owned_background_processes_then_installs_and_starts_the_new_exe(self):
        manager = self.base / update.MANAGER_EXECUTABLE
        shutil.copyfile(self.executables['old'], manager)
        shutil.copyfile(self.executables['new'], self.target / manager.name)
        elsewhere = self.root / 'another-installation'
        elsewhere.mkdir()
        unrelated_exe = elsewhere / self.program.name
        shutil.copyfile(self.executables['old'], unrelated_exe)
        parent = self.start_helper(self.program)
        background = self.start_helper(self.program)
        manager_process = self.start_helper(manager)
        unrelated = self.start_helper(unrelated_exe)
        private = (self.base / 'config/system.json').read_bytes()
        stage = self.build_stage('process-update')
        status = self.install(stage, restart=True, parent_pid=unrelated.pid)
        self.assertTrue(status['success'], status)
        for process in (parent, background, manager_process):
            process.wait(timeout=3)
            self.assertIn(process.pid, status['terminated_processes'])
        self.assertIsNone(unrelated.poll(), 'Another installation and an unrelated parent PID must survive')
        self.assertEqual(update.installed_version(self.base), '4.36')
        self.assertEqual((self.base / 'config/system.json').read_bytes(), private)
        deadline = time.monotonic() + 5
        marker = self.base / 'restarted.txt'
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(marker.read_text(encoding='utf-8-sig'), 'new|reset=1|archive=')

    def test_invalid_payload_does_not_terminate_a_running_client(self):
        process = self.start_helper(self.program)
        stage = self.build_stage('invalid-process-update')
        script, plan = update.prepare_install(self.base, stage, restart=False, shutdown_timeout=1)
        (stage / 'files' / self.program.name).write_bytes(b'corrupt staged executable')
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                                 'Bypass', '-File', str(script), '-PlanPath', str(plan)],
                                capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0)
        status = json.loads((self.base / '.updates/last_result.json').read_text(encoding='utf-8-sig'))
        self.assertFalse(status['success'])
        self.assertIsNone(process.poll())
        self.assertEqual(status['terminated_processes'], [])
        self.assertEqual(update.installed_version(self.base), '4.35')

    def test_manager_update_restarts_manager_without_opening_assistant_or_serial_args(self):
        manager = self.base / update.MANAGER_EXECUTABLE
        shutil.copyfile(self.executables['old'], manager)
        shutil.copyfile(self.executables['new'], self.target / manager.name)
        stage = self.build_stage('manager-restart-update')
        status = self.install(stage, restart=True, restart_target='manager', serial='emulator-5554')
        self.assertTrue(status['success'], status)
        marker = self.base / 'restarted-program.txt'
        deadline = time.monotonic()+5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(marker.read_text(encoding='utf-8-sig'), update.MANAGER_EXECUTABLE + '|')

    def test_single_entry_upgrade_restarts_selected_device_and_rolls_back_to_manager(self):
        self.configure_single_entry_upgrade()
        for folder, build in ((self.base, 'old'), (self.target, 'new')):
            shutil.copyfile(self.executables[build], folder / update.MANAGER_EXECUTABLE)
        old = self.root / 'old'
        shutil.copytree(self.base, old)
        marker = self.base / 'restarted-program.txt'
        for target, role, args in ((self.target, 'client', '--serial emulator-5554'), (old, 'manager', '')):
            rollback = target == old
            result = build_update(self.base, target, self.root / ('down' if rollback else 'up'),
                                  allow_downgrade=rollback)
            stage, _ = update.stage_package(result['package'], self.base)
            status = self.install(stage, restart=True, restart_target=role, serial='emulator-5554')
            self.assertTrue(status['success'], status)
            self.assertEqual(status['installer_revision'], 3)
            deadline = time.monotonic() + 5
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertEqual(marker.read_text(encoding='utf-8-sig'), update.MANAGER_EXECUTABLE + '|' + args)
            marker.unlink()
            expected = update.MAIN_EXECUTABLE if rollback else update.MANAGER_EXECUTABLE
            self.assertEqual(update.client_executable(self.base).name, expected)
            self.assertEqual((self.base / 'config/system.json').read_bytes(), b'{"private_setting":true}')
        self.assertEqual((self.base / '_internal/apply_incremental_update.ps1').read_bytes(), b'# old worker fixture')
        self.assertFalse(any((self.base / path).exists() for path in update.SINGLE_ENTRY_MODULES))

    def test_startup_gate_distinguishes_an_active_install_lock_from_a_stale_file(self):
        self.assertFalse(update.is_update_installing(self.base))
        process = self.start_helper(self.program, '--hold-lock')
        self.assertTrue(update.is_update_installing(self.base))
        process.terminate()
        process.wait(timeout=5)
        self.assertTrue((self.base / '.updates/install.lock').exists())
        self.assertFalse(update.is_update_installing(self.base))

    def test_update_exit_does_not_wait_for_a_stale_non_daemon_thread(self):
        script = self.root / 'stale-thread.py'
        project = Path(__file__).resolve().parents[1]
        script.write_text('''import pathlib, sys, threading, time
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, PROJECT)
import liming_maze_assistant as app
root = pathlib.Path(DIRECTORY)
for name in ('ASSET_DIR', 'ROLE_TEMPLATE_DIR', 'UNIT_ICON_DIR', 'EVENT_TEXT_TEMPLATE_DIR',
             'EVENT_CHOICE_TEMPLATE_DIR', 'STATE_TEMPLATE_DIR', 'USER_DIR'):
    setattr(app, name, root)
app.STATE_LABELS = {}
def loop():
    (root / 'cleanup-finished').touch()
    threading.Thread(target=lambda: time.sleep(30), daemon=False).start()
instance = SimpleNamespace(mainloop=loop, _exit_for_update=True)
with patch.object(app, 'App', return_value=instance), patch.object(app, 'initialize_user_storage'), \\
     patch.object(app, 'is_update_installing', return_value=False), \\
     patch('multi_instance.managed_launch', return_value=None), patch.object(sys, 'frozen', True, create=True):
    app.main()
(root / 'returned-with-live-thread').touch()
'''.replace('PROJECT', repr(str(project))).replace('DIRECTORY', repr(str(self.root))), encoding='utf-8')
        process = subprocess.Popen([sys.executable, str(script)], creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.assertEqual(process.wait(timeout=12), 0)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
        self.assertTrue((self.root / 'cleanup-finished').exists())
        self.assertFalse((self.root / 'returned-with-live-thread').exists())

    def test_manager_update_exit_releases_the_exe_despite_stale_library_threads(self):
        script = self.root / 'manager-stale-thread.py'
        project = Path(__file__).resolve().parents[1]
        script.write_text('''import pathlib, sys, threading, time
from unittest.mock import patch
sys.path.insert(0, PROJECT)
import multi_account_manager_app as manager
root = pathlib.Path(DIRECTORY)
def closed_for_update():
    (root / 'manager-cleanup-finished').touch()
    threading.Thread(target=lambda: time.sleep(30), daemon=False).start()
    return True
with patch.object(manager, 'run_manager', closed_for_update), patch.object(sys, 'frozen', True, create=True):
    manager.main([])
(root / 'manager-returned-with-live-thread').touch()
'''.replace('PROJECT', repr(str(project))).replace('DIRECTORY', repr(str(self.root))), encoding='utf-8')
        process = subprocess.Popen([sys.executable, str(script)], creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.assertEqual(process.wait(timeout=12), 0)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
        self.assertTrue((self.root / 'manager-cleanup-finished').exists())
        self.assertFalse((self.root / 'manager-returned-with-live-thread').exists())


if __name__ == '__main__':
    unittest.main()
