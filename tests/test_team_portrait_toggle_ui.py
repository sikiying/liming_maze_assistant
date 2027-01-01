"""Exercise the shared team check without opening an account or game."""
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from multi_instance import MultiInstanceManager, ProfileStore
from runtime_support import ConfigurationBusyError, configuration_lock
from team_portrait_settings import SharedTeamPortraitSettings


class TeamPortraitStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.setting = SharedTeamPortraitSettings(self.root)

    def test_default_off_and_no_published_preference_until_explicit_save(self):
        self.assertFalse(self.setting.read())
        self.assertFalse(self.setting.poll())
        self.assertFalse(self.setting.path.exists())
        other = SharedTeamPortraitSettings(self.root)
        self.assertTrue(self.setting.set(True))
        self.assertTrue(other.read())
        self.assertFalse(other.set(False))
        self.assertFalse(self.setting.poll())
        self.assertTrue(self.setting.path.is_file())
        self.assertFalse((self.root / 'config').exists())

    def test_locked_poll_is_nonblocking_and_failed_write_preserves_saved_value(self):
        self.setting.set(False)
        before = self.setting.path.read_bytes()
        with configuration_lock(self.setting.path.parent):
            with self.assertRaises(ConfigurationBusyError):
                self.setting.poll()
        with patch('runtime_support.atomic_replace', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.setting.set(True)
        self.assertEqual(self.setting.path.read_bytes(), before)
        self.assertFalse(self.setting.poll())

    def test_invalid_inputs_and_damaged_files_cannot_disable_checks(self):
        for value in (0, 1, None, 'false'):
            with self.assertRaises(ValueError):
                self.setting.set(value)
        self.setting.path.parent.mkdir(parents=True, exist_ok=True)
        for raw in (b'[]', b'{', b'{"schemaVersion":1,"enabled":0}',
                    b'{"schemaVersion":true,"enabled":false}', b' ' * 4097):
            self.setting.path.write_bytes(raw)
            for action in (self.setting.read, self.setting.poll, lambda: self.setting.set(False)):
                with self.assertRaises(ValueError):
                    action()
            self.assertEqual(self.setting.path.read_bytes(), raw)


class TeamPortraitToggleTests(unittest.TestCase):
    def setUp(self):
        libs = Path(__file__).resolve().parents[1] / '.build_tcl'
        self.enterContext(patch.dict(os.environ, TCL_LIBRARY=str(libs / 'tcl8.6'),
                                     TK_LIBRARY=str(libs / 'tk8.6')))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('multi_instance.load_credentials', return_value={}))
        self.enterContext(patch.object(MultiInstanceManager, 'refresh_devices'))
        self.owner = tk.Tk()
        self.owner.withdraw()
        self.addCleanup(self.owner.destroy)
        self.addCleanup(self.owner.update_idletasks)
        self.launcher = Mock()
        self.setting = SharedTeamPortraitSettings(self.root)

    def window(self):
        win = MultiInstanceManager(self.owner, self.root, launcher=self.launcher, check_updates=False)
        win.attributes('-alpha', 0)
        self.addCleanup(win._dispose)
        return win

    def refresh(self, win):
        if win._timer is not None:
            win.after_cancel(win._timer)
            win._timer = None
        win._poll()
        until = time.monotonic() + 3
        while win._poll_pending and time.monotonic() < until:
            self.owner.update()
            time.sleep(.005)
        self.assertFalse(win._poll_pending)

    def test_controls_share_one_row_at_minimum_and_normal_size(self):
        win = self.window()
        ipc = win.force_mumu_ipc_toggle
        gpu, portrait = win.lanly_gpu_toggle, win.team_portrait_toggle
        bar = win.update_notice
        self.assertIn('强制启用 MuMu IPC', ipc.cget('text'))
        self.assertTrue(ipc.instate(['selected']))
        self.assertIs(ipc.master, gpu.master)
        self.assertEqual(portrait.cget('text'), '编队头像校验（所有账户）')
        self.assertIs(portrait.master, gpu.master)
        for width in (780, 1040, 1280):
            win.geometry(f'{width}x600+0+0')
            for message in ('当前版本', '当前版本可更新，点击更新软件查看详情。' * 3):
                with self.subTest(width=width, status=message):
                    bar.status_var.set(message)
                    self.owner.update()
                    last = bar.status_label.winfo_rootx() + bar.status_label.winfo_width()
                    centers = []
                    for control in (ipc, gpu, portrait, bar.update_button):
                        self.assertTrue(control.winfo_ismapped())
                        self.assertGreaterEqual(control.winfo_rootx(), last)
                        self.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth())
                        centers.append(control.winfo_rooty() + control.winfo_height() / 2)
                        last = control.winfo_rootx() + control.winfo_width()
                    self.assertLessEqual(last, win.winfo_rootx() + win.winfo_width())
                    self.assertEqual(centers[0], centers[1])
                    self.assertLessEqual(max(centers) - min(centers), 1)

    def test_all_accounts_and_reopened_windows_share_one_setting_independent_of_gpu(self):
        store = ProfileStore(self.root)
        rows = [store.save(name=name, serial=name) for name in ('A', 'B')]
        before = store.path.read_bytes()
        win = self.window()
        gpu = win.lanly_gpu_settings.path.read_bytes()
        self.assertFalse(win.team_portrait_var.get())
        self.assertFalse(self.setting.path.exists())
        self.assertIn('禁用角色', win.team_portrait_notice_var.get())
        self.assertIn('人数', win.team_portrait_notice_var.get())
        win.team_portrait_toggle.invoke()
        self.assertTrue(self.setting.read())
        self.assertEqual(win.team_portrait_notice_var.get(), '')
        self.assertEqual(gpu, win.lanly_gpu_settings.path.read_bytes())
        for row in rows:
            win.tabs.selection_set(row['id'])
            win._selected()
            self.assertTrue(win.team_portrait_var.get())
        win.lanly_gpu_toggle.invoke()
        self.assertTrue(win.lanly_use_gpu_var.get())
        self.assertTrue(self.setting.read())
        second = self.window()
        self.assertTrue(second.team_portrait_var.get())
        second.team_portrait_toggle.invoke()
        self.refresh(win)
        self.assertFalse(win.team_portrait_var.get())
        self.assertFalse(self.setting.read())
        self.assertIn('人数', win.team_portrait_notice_var.get())
        self.assertTrue(win.lanly_use_gpu_var.get())
        self.assertTrue(win.force_mumu_ipc_toggle.instate(['selected']))
        self.assertEqual(store.path.read_bytes(), before)
        self.assertEqual(list(self.root.rglob('command.*.json')), [])
        self.launcher.assert_not_called()

    def test_stale_refresh_cannot_revert_toggle_with_no_selected_profile(self):
        win = self.window()
        self.assertIsNone(win.current_id)
        win._read_poll(win.store, win.ticket_store, win.lanly_gpu_settings, win._poll_results,
                       win._poll_generation, '', {}, win.team_portrait_settings)
        win._poll_pending = True
        win.team_portrait_toggle.invoke()
        self.refresh(win)
        self.assertTrue(win.team_portrait_var.get())
        self.assertTrue(self.setting.poll())
        self.launcher.assert_not_called()

    def test_damaged_file_reverts_to_on_and_refuses_to_overwrite(self):
        self.setting.set(False)
        win = self.window()
        self.assertFalse(win.team_portrait_var.get())
        self.setting.path.write_text('{', encoding='utf-8')
        self.refresh(win)
        self.assertTrue(win.team_portrait_var.get())
        self.assertIn('读取编队头像校验设置失败', win.detail_var.get())
        with patch('multi_instance.messagebox.showerror') as error:
            win.team_portrait_toggle.invoke()
        error.assert_called_once()
        self.assertTrue(win.team_portrait_var.get())
        self.assertTrue(self.window().team_portrait_var.get())
        self.assertEqual(self.setting.path.read_text('utf-8'), '{')
        self.launcher.assert_not_called()
