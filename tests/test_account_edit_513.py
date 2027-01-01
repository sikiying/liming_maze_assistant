"""Exercise the real manager and Windows credential vault with test-only data."""
import json
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from account_settings_copy import profile_runtime_path
from game_servers import LOGIN_METHOD_LABELS, game_server
from multi_instance import MultiInstanceManager
from native_credentials import load_credentials, save_credentials


@unittest.skipUnless(os.name == 'nt', 'Uses Windows DPAPI')
class AccountEditTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault = self.root / 'test-accounts.bin'
        self.enterContext(patch('native_credentials.credential_path', return_value=self.vault))
        tcl = Path(__file__).resolve().parents[1] / '.build_tcl'
        if tcl.is_dir():
            self.enterContext(patch.dict(os.environ, TCL_LIBRARY=str(tcl / 'tcl8.6'), TK_LIBRARY=str(tcl / 'tk8.6')))
        owner = tk.Tk()
        owner.withdraw()
        self.addCleanup(owner.destroy)
        self.addCleanup(owner.update_idletasks)
        self.window = MultiInstanceManager(owner, self.root, launcher=Mock(), check_updates=False)
        self.window.withdraw()
        self.addCleanup(self.window._dispose)
        self.store = self.window.store

    def bind(self, *, server='cn-bilibili', method='password'):
        save_credentials('原名称', 'test-user', 'test-secret', server_id=server, login_method=method)
        self.window.refresh_accounts()
        row = self.store.save(name='原名称', account_alias='原名称', serial='emulator-5554', auto_login=False,
                              reserved_tickets=3, target_score_enabled=True, target_score=12345,
                              disabled_role_ids=[100201])
        self.window.refresh_profiles(select=row['id'])
        return row

    def edit(self):
        self.assertTrue(self.window.edit_account_button.instate(['!disabled']))
        self.window.edit_account_button.invoke()
        dialog = self.window._account_dialog
        dialog.withdraw()
        self.assertTrue(dialog.editing)
        self.assertEqual(dialog.alias_var.get(), self.window.alias_var.get())
        self.assertEqual(dialog.password_entry.cget('show'), '*')
        self.assertEqual(dialog.password_var.get(), '')
        return dialog

    def snapshot(self):
        return self.vault.read_bytes(), self.store.path.read_bytes()

    def test_add_then_edit_before_saving_first_profile(self):
        window = self.window
        window.new_profile()
        window.serial_var.set('emulator-5554')
        self.assertIs(window.edit_account_button.master, window.add_account_button.master)
        self.assertEqual(int(window.edit_account_button.grid_info()['column']), 2)
        self.assertTrue(window.edit_account_button.instate(['disabled']))
        window.add_account_button.invoke()
        dialog = window._account_dialog
        dialog.withdraw()
        dialog.alias_var.set('原名称')
        dialog.username_var.set('test-user')
        dialog.password_var.set('test-secret')
        self.assertTrue(dialog.save(), dialog.status_var.get())
        dialog = self.edit()
        self.assertEqual(dialog.username_var.get(), 'test-user')
        dialog.alias_var.set('新名称')
        self.assertTrue(dialog.save(), dialog.status_var.get())
        self.assertFalse(self.store.path.exists())
        self.assertEqual(window.alias_var.get(), '新名称')
        self.assertEqual(window.serial_var.get(), 'emulator-5554')
        self.assertEqual(window.save_profile()['account_scope'], load_credentials()['新名称']['account_scope'])
        self.assertNotIn(b'test-user', self.store.path.read_bytes())
        self.assertNotIn(b'test-secret', self.store.path.read_bytes())
        self.assertNotIn(b'test-secret', self.vault.read_bytes())
        window.launcher.assert_not_called()

    def test_rename_all_bindings_preserves_verification_and_unsaved_draft(self):
        row = self.bind()
        other = self.store.save(name='原名称', account_alias='原名称', serial='d2', disabled_role_ids=[100301])
        unrelated = self.store.save(name='其他', account_alias='其他', serial='d3')
        marker = self.store.verification_path(row)
        marker.parent.mkdir(parents=True)
        marker.write_text('{}', encoding='utf-8')
        window = self.window
        window.refresh_profiles(select=row['id'])
        window.serial_var.set('d4')
        window.reserved_tickets_var.set('7')
        window.target_score_var.set('23456')
        window.auto_login_var.set(True)
        window.copy_source_combo.current(1)
        window.copy_disabled_roles_var.set(True)
        window.disabled_roles_page.preview_sync([100101])
        dialog = self.edit()
        dialog.alias_var.set('  新名称  ')
        self.assertTrue(dialog.save(), dialog.status_var.get())
        accounts = load_credentials()
        self.assertEqual(list(accounts), ['新名称'])
        self.assertEqual(accounts['新名称']['password'], 'test-secret')
        self.assertNotIn('原名称', window.account_combo['values'])
        self.assertIn('新名称', window.account_combo['values'])
        renamed = [dict(r, account_alias='新名称', name='新名称', account_scope='原名称') for r in (row, other)]
        self.assertEqual(self.store.load(), [*renamed, unrelated])
        for r in renamed:
            self.assertEqual(window.tabs.item(r['id'], 'text'), '新名称')
        self.assertEqual(self.store.verification_path(renamed[0]), marker)
        self.assertTrue(self.store.display_status(renamed[0])['verificationRequired'])
        self.assertEqual(window.current_id, row['id'])
        self.assertEqual(window.copy_source_combo.current(), 1)
        self.assertTrue(window.copy_disabled_roles_var.get())
        self.assertTrue(window._has_unsaved_changes())
        self.assertTrue(window.start_all_button.instate(['disabled']))
        self.assertEqual(window.save_profile(), dict(renamed[0], serial='d4', reserved_tickets=7,
                                                   target_score=23456, auto_login=True, disabled_role_ids=[100101]))
        self.assertFalse(window._has_unsaved_changes())

    def test_reuse_former_alias_and_refresh_login_cannot_share_progress(self):
        row = self.bind()
        dialog = self.edit()
        dialog.alias_var.set('新名称')
        self.assertTrue(dialog.save(), dialog.status_var.get())
        save_credentials('新名称', 'test-user', 'updated', require_same_identity=True)
        self.assertEqual(load_credentials()['新名称']['account_scope'], '原名称')
        self.window.save_new_local_account('原名称', 'different', 'test-only', server_id='cn-bilibili')
        rebound = self.window.save_profile()
        self.assertEqual(rebound['account_scope'], load_credentials()['原名称']['account_scope'])
        self.assertNotEqual(profile_runtime_path(self.root, row), profile_runtime_path(self.root, rebound))
        self.window.alias_var.set('新名称')
        restored = self.window.save_profile()
        self.assertEqual(profile_runtime_path(self.root, row), profile_runtime_path(self.root, restored))

    def test_cancel_and_change_password_without_changing_identity(self):
        self.bind()
        before = self.snapshot()
        dialog = self.edit()
        dialog.alias_var.set('取消')
        dialog.password_var.set('unused-secret')
        dialog.cancel()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(dialog.password_var.get(), '')
        dialog = self.edit()
        dialog.password_var.set('new-secret')
        self.assertTrue(dialog.save(), dialog.status_var.get())
        self.assertEqual(dialog.password_var.get(), '')
        self.assertEqual(load_credentials()['原名称']['password'], 'new-secret')
        self.assertEqual(self.store.path.read_bytes(), before[1])
        self.assertNotIn(b'new-secret', self.vault.read_bytes())
        self.assertNotIn('password', self.window._accounts['原名称'])

    def test_duplicate_and_stale_edits_do_not_overwrite_accounts(self):
        self.bind()
        save_credentials('已存在', 'other-user', 'other-secret')
        before = self.snapshot()
        dialog = self.edit()
        dialog.alias_var.set('已存在')
        self.assertFalse(dialog.save())
        self.assertIn('已存在', dialog.status_var.get())
        self.assertEqual(self.snapshot(), before)
        dialog.alias_var.set('新名称')
        save_credentials('原名称', 'test-user', 'concurrent-password')
        latest = self.snapshot()
        self.assertFalse(dialog.save())
        self.assertIn('其他窗口', dialog.status_var.get())
        self.assertEqual(self.snapshot(), latest)
        self.assertEqual(self.window.alias_var.get(), '原名称')
        self.assertTrue(dialog.winfo_exists())

    def test_identity_change_requires_secret_and_copies_only_preferences(self):
        row = self.bind()
        runtime = profile_runtime_path(self.root, row)
        runtime.parent.mkdir(parents=True)
        runtime.write_text(json.dumps({'autopcr': {'account_alias': '原名称', 'guild_id': 3},
                                       'route_plan': {'text': 'route', 'progress': 8}}), encoding='utf-8')
        before = self.snapshot()
        dialog = self.edit()
        dialog.username_var.set('another-user')
        self.assertFalse(dialog.save())
        self.assertIn('密码', dialog.status_var.get())
        self.assertEqual(self.snapshot(), before)
        dialog.password_var.set('another-secret')
        self.assertTrue(dialog.save(), dialog.status_var.get())
        account = load_credentials()['原名称']
        updated = self.store.get(row['id'])
        self.assertEqual(account['username'], 'another-user')
        self.assertNotEqual(account['account_scope'], '原名称')
        self.assertEqual(updated['account_scope'], account['account_scope'])
        self.assertNotEqual(self.store.verification_path(updated), self.store.verification_path(row))
        prefs = updated['copied_settings']['settings']
        self.assertEqual(prefs['autopcr'], {'guild_id': 3})
        self.assertEqual(prefs['route_plan']['text'], 'route')
        self.assertNotIn('progress', prefs['route_plan'])
        self.assertFalse(self.window._has_unsaved_changes())

    def test_changing_server_or_login_method_requires_new_secret_even_for_same_username(self):
        self.bind(server='cn-4399', method='password')
        before = self.snapshot()
        dialog = self.edit()
        self.assertEqual(dialog.server_var.get(), game_server('cn-4399').label)
        self.assertEqual(dialog.selected_method(), 'password')
        dialog.password_var.set('must-be-cleared')
        dialog.server_var.set(game_server('cn-bilibili').label)
        self.assertEqual(dialog.password_var.get(), '')
        dialog.username_var.set('test-user')
        self.assertFalse(dialog.save())
        self.assertEqual(self.snapshot(), before)
        dialog.server_var.set(game_server('cn-4399').label)
        dialog.login_method_var.set(LOGIN_METHOD_LABELS['credentials'])
        dialog.username_var.set('test-user')
        self.assertFalse(dialog.save())
        self.assertIn('access_key', dialog.status_var.get())
        self.assertEqual(self.snapshot(), before)
        dialog.password_var.set('test-access-key')
        self.assertTrue(dialog.save(), dialog.status_var.get())
        account = load_credentials()['原名称']
        self.assertEqual(account['login_method'], 'credentials')
        self.assertEqual(account['password'], 'test-access-key')

    def test_profile_write_error_rolls_back_encrypted_credentials(self):
        self.bind()
        before = self.snapshot()
        dialog = self.edit()
        dialog.alias_var.set('新名称')
        dialog.password_var.set('new-secret')
        with patch('multi_instance.atomic_json', side_effect=OSError('模拟保存失败')):
            self.assertFalse(dialog.save())
        self.assertIn('模拟保存失败', dialog.status_var.get())
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.window.alias_var.get(), '原名称')
        self.assertTrue(dialog.save(), dialog.status_var.get())
        self.assertEqual(load_credentials()['新名称']['password'], 'new-secret')

    def running_worker(self):
        row = self.bind()
        worker = self.store.directory(row['id'])
        worker.mkdir(parents=True)
        status = dict(profileId=row['id'], accountAlias='原名称', deviceSerial=row['serial'],
                      runToken='fake-worker', heartbeat=time.time(), state='running')
        (worker / 'status.json').write_text(json.dumps(status), encoding='utf-8')
        return worker, status

    def test_declining_to_close_associated_worker_sends_no_commands(self):
        worker, _ = self.running_worker()
        before = self.snapshot()
        dialog = self.edit()
        dialog.password_var.set('new-secret')
        with patch('multi_instance.messagebox.askyesno', return_value=False) as confirm:
            self.assertFalse(dialog.save())
        confirm.assert_called_once()
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(list(worker.glob('command.*.json')))
        self.assertTrue(dialog.winfo_exists())
        self.window.launcher.assert_not_called()

    def test_saving_unchanged_fields_does_not_disrupt_a_running_worker(self):
        worker, status = self.running_worker()
        before = self.snapshot()
        dialog = self.edit()
        with patch('multi_instance.messagebox.askyesno') as confirm:
            self.assertTrue(dialog.save(), dialog.status_var.get())
        confirm.assert_not_called()
        self.assertFalse(list(worker.glob('command.*.json')))
        self.assertEqual(self.snapshot(), before)

    def test_confirming_close_waits_for_worker_exit_then_saves_once(self):
        worker, status = self.running_worker()
        process = Mock()
        process.poll.return_value = None
        self.window.processes[status['profileId']] = process
        before = self.snapshot()
        dialog = self.edit()
        dialog.alias_var.set('新名称')
        dialog.password_var.set('new-secret')
        with patch('multi_instance.messagebox.askyesno', return_value=True) as confirm, \
             patch.object(dialog, 'after') as schedule:
            self.assertFalse(dialog.save())
            self.assertTrue(dialog.save_button.instate(['disabled']))
            self.assertFalse(dialog.save())
            self.assertEqual(self.snapshot(), before)
            command, = worker.glob('command.*.json')
            self.assertEqual(json.loads(command.read_text(encoding='utf-8')),
                             dict(runToken=status['runToken'], operation='close'))
            status['state'] = 'closed'
            (worker / 'status.json').write_text(json.dumps(status), encoding='utf-8')
            schedule.call_args.args[1]()
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(schedule.call_count, 2)
            process.poll.return_value = 0
            schedule.call_args.args[1]()
        confirm.assert_called_once()
        self.assertFalse(dialog.winfo_exists())
        self.assertEqual(self.store.get(status['profileId'])['account_alias'], '新名称')
        self.assertEqual(load_credentials()['新名称']['password'], 'new-secret')
        self.assertEqual(list(worker.glob('command.*.json')), [command])
        self.window.launcher.assert_not_called()
