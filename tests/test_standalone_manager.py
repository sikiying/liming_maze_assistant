import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from multi_instance import ProfileStore, MultiInstanceManager, launch_profile
from multi_account_manager_app import ManagerAdbClient, run_manager
from local_account_dialog import LocalAccountDialog
from app_update import MAIN_EXECUTABLE, MANAGER_EXECUTABLE


class ManagerEntryTests(unittest.TestCase):
    def test_frozen_manager_launches_selected_profile_visible_or_started(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            main = root / MAIN_EXECUTABLE
            main.write_bytes(b'legacy assistant')
            row = ProfileStore(root).save(name='local-account', serial='emulator-5554', account_alias='local-account')
            with patch.object(sys, 'frozen', True, create=True), \
                 patch.object(sys, 'executable', str(root / MANAGER_EXECUTABLE)), \
                 patch('multi_instance.subprocess.Popen') as popen:
                launch_profile(root, row, start=True)
                arguments = popen.call_args.args[0]
                self.assertEqual(arguments[0], str(main.resolve()))
                self.assertIn('--managed-profile', arguments)
                self.assertIn('--managed-start', arguments)
                self.assertIn('--managed-hidden', arguments)
                launch_profile(root, row)
                self.assertEqual(popen.call_args.args[0], [str(main.resolve()), '--managed-profile', row['id'],
                                                        '--serial', row['serial']])
            main.unlink()
            with patch.object(sys, 'frozen', True, create=True), patch('multi_instance.subprocess.Popen') as popen:
                with self.assertRaises(FileNotFoundError):
                    launch_profile(root, row)
                popen.assert_not_called()

    def test_single_executable_spawns_account_process_even_with_stale_legacy_program(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manager = root / MANAGER_EXECUTABLE
            manager.write_bytes(b'combined launcher')
            (root / '_internal').mkdir()
            for name in ('multi_account_manager_app', 'liming_maze_assistant'):
                (root / '_internal' / (name + '.pyc')).write_bytes(b'module')
            row = ProfileStore(root).save(name='local', serial='emulator-5554', account_alias='local')
            with patch.object(sys, 'frozen', True, create=True), patch('multi_instance.subprocess.Popen') as popen:
                for old in (False, True):
                    if old:
                        (root / MAIN_EXECUTABLE).write_bytes(b'stale')
                    launch_profile(root, row, start=True)
                    self.assertEqual(popen.call_args.args[0], [str(manager.resolve()), '--managed-profile',
                        row['id'], '--serial', row['serial'], '--managed-start', '--managed-hidden'])

    def test_manager_module_import_does_not_initialize_the_assistant(self):
        result = subprocess.run([sys.executable, '-c',
            "import multi_account_manager_app, sys; assert 'liming_maze_assistant' not in sys.modules; assert 'ocr_process' not in sys.modules"],
            capture_output=True, timeout=15, creationflags=0x08000000 if os.name == 'nt' else 0)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_manager_closing_ends_its_hidden_owner_event_loop(self):
        owner, manager = Mock(), Mock()
        manager._closed = False
        manager.close.side_effect = lambda: setattr(manager, '_closed', True)
        def event_loop():
            callback = manager.bind.call_args.args[1]
            manager._closed = True
            callback(SimpleNamespace(widget=manager))
        owner.mainloop.side_effect = event_loop
        with patch('multi_account_manager_app.tk.Tk', return_value=owner), \
             patch('multi_account_manager_app.initialize_user_storage', return_value=Path.cwd()), \
             patch('multi_account_manager_app.MultiInstanceManager', return_value=manager):
            run_manager(Path.cwd())
        owner.withdraw.assert_called_once()
        owner.after_idle.assert_called_once_with(owner.destroy)
        self.assertTrue(owner.destroy.called)

    def test_owner_exit_waits_for_pending_assistant_shutdown(self):
        owner, manager = Mock(), Mock()
        manager._closed = False
        order = []
        manager.close.side_effect = lambda: order.append('request-assistant-exit')
        def finish():
            order.append('assistants-exited')
            manager._closed = True
        manager.wait_window.side_effect = finish
        owner.destroy.side_effect = lambda: order.append('owner-exited')
        with patch('multi_account_manager_app.tk.Tk', return_value=owner), \
             patch('multi_account_manager_app.initialize_user_storage', return_value=Path.cwd()), \
             patch('multi_account_manager_app.MultiInstanceManager', return_value=manager):
            run_manager(Path.cwd())
        self.assertEqual(order, ['request-assistant-exit', 'assistants-exited', 'owner-exited'])

    def test_adb_uses_bundled_executable_and_only_queries_devices_or_connects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'adb').mkdir()
            bundled = root / 'adb/adb.exe'
            bundled.touch()
            adb = ManagerAdbClient(root)
            result = SimpleNamespace(returncode=0, stdout='List of devices attached\nemulator-5554 device model:sample\nemulator-5556 offline\n', stderr='')
            with patch('multi_account_manager_app.subprocess.run', return_value=result) as run:
                self.assertEqual(adb.devices(), [('emulator-5554', 'device'), ('emulator-5556', 'offline')])
                self.assertEqual(run.call_args.args[0], [str(bundled.resolve()), 'devices', '-l'])
                adb.connect('127.0.0.1:16384')
                self.assertEqual(run.call_args.args[0], [str(bundled.resolve()), 'connect', '127.0.0.1:16384'])


class ManagerLocalAccountTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('update_page.latest_release_version', return_value='4.46.4'))
        import tkinter as tk
        root = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root / '.build_tcl/tk8.6')
        self.root = tk.Tk()
        self.root.withdraw()
        def destroy():
            self.root.update_idletasks()
            self.root.destroy()
        self.addCleanup(destroy)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.accounts = {'existing': {}}
        self.enterContext(patch('multi_instance.load_credentials', side_effect=lambda: dict(self.accounts)))
        self.launcher = Mock()
        self.window = MultiInstanceManager(self.root, self.directory.name, launcher=self.launcher)
        self.window.withdraw()
        self.addCleanup(self.window._dispose)

    def test_add_button_saves_encrypted_account_selects_it_and_requires_profile_save(self):
        self.window.new_profile()
        self.window.serial_var.set('emulator-5554')
        self.window.alias_var.set('existing')
        saved = self.window.save_profile()
        before = self.window.store.path.read_bytes()
        self.assertIs(self.window.add_account_button.master, self.window.account_combo.master)
        self.assertEqual(int(self.window.add_account_button.grid_info()['column']), 1)
        self.window.add_account_button.invoke()
        dialog = self.window._account_dialog
        dialog.withdraw()
        dialog.alias_var.set('new-account')
        dialog.username_var.set('test-user')
        dialog.password_var.set('test-secret')
        self.assertEqual(dialog.password_entry.cget('show'), '*')
        def save_account(*args, **kwargs):
            self.accounts[args[0]] = {}
        with patch('multi_instance.save_credentials', side_effect=save_account) as save:
            self.assertTrue(dialog.save())
        save.assert_called_once_with('new-account', 'test-user', 'test-secret',
            allow_replace=False, server_id='cn-bilibili', login_method='password')
        self.assertEqual(self.window.alias_var.get(), 'new-account')
        self.assertIn('new-account', self.window.account_combo['values'])
        self.assertEqual(self.window.store.path.read_bytes(), before)
        self.window.operate('start')
        self.launcher.assert_not_called()
        self.assertTrue(all(button.instate(['disabled']) for button in self.window._launch_buttons))
        self.window.save_profile()
        payload = self.window.store.path.read_text(encoding='utf-8')
        self.assertNotIn('test-secret', payload)
        self.assertNotIn('test-user', payload)
        self.assertEqual(self.window.store.get(saved['id'])['account_alias'], 'new-account')

    def test_duplicate_account_error_keeps_editor_and_does_not_change_selection(self):
        self.window.new_profile()
        self.window.alias_var.set('existing')
        self.window.add_local_account()
        dialog = self.window._account_dialog
        dialog.withdraw()
        dialog.alias_var.set('existing')
        dialog.username_var.set('test-user')
        dialog.password_var.set('test-secret')
        with patch('multi_instance.save_credentials', side_effect=ValueError('该账号名称已存在')):
            self.assertFalse(dialog.save())
        self.assertTrue(dialog.winfo_exists())
        self.assertIn('已存在', dialog.status_var.get())
        self.assertEqual(self.window.alias_var.get(), 'existing')
        self.assertFalse(self.window.store.path.exists())

    def test_server_and_login_method_switch_clear_credentials_and_use_correct_labels(self):
        callback = Mock()
        dialog = LocalAccountDialog(self.window, on_save=callback)
        dialog.withdraw()
        dialog.username_var.set('old-user'); dialog.password_var.set('old-secret')
        dialog.server_var.set('4399渠道服')
        self.assertEqual(dialog.username_var.get(), '')
        self.assertEqual(dialog.password_var.get(), '')
        dialog.login_method_var.set('账号密码')
        self.assertIn('4399', dialog.username_label.cget('text'))
        dialog.alias_var.set('4399-local')
        dialog.username_var.set('test-user'); dialog.password_var.set('test-secret')
        self.assertTrue(dialog.save())
        callback.assert_called_once_with('4399-local', 'test-user', 'test-secret', server_id='cn-4399', login_method='password')
