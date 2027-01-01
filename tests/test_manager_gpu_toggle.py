"""The manager's global GPU control never performs account or game actions."""
import json
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lanly_gpu_settings import SharedLanlyGpuSettings
from lanly_settings import DEFAULT_SETTINGS
from lanly_settings_page import LanlySettingsPage
from liming_maze_assistant import App
from multi_instance import MultiInstanceManager, ProfileStore


class ManagerGpuToggleTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root / '.build_tcl/tk8.6')
        self.owner = tk.Tk()
        self.owner.attributes('-alpha', 0.0)
        self.owner.withdraw()
        self.addCleanup(self.destroy_owner)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = ProfileStore(self.root)
        self.enterContext(patch('multi_instance.load_credentials', return_value={}))
        self.launcher = Mock()

    def destroy_owner(self):
        self.owner.update_idletasks()
        for timer in self.owner.tk.call('after', 'info'):
            self.owner.after_cancel(timer)
        self.owner.destroy()

    def make_window(self):
        window = MultiInstanceManager(self.owner, self.root, launcher=self.launcher,
                                       check_updates=False)
        window.attributes('-alpha', 0.0)
        window.withdraw()
        self.addCleanup(window._dispose)
        return window

    def poll_once(self, window):
        # Reproduce a fired callback, preserving the production single timer.
        if window._timer is not None:
            window.after_cancel(window._timer)
            window._timer = None
        window._poll()
        deadline = time.monotonic() + 3
        while window._poll_pending and time.monotonic() < deadline:
            self.owner.update()
            time.sleep(.005)
        self.assertFalse(window._poll_pending)

    def select(self, window, row):
        window.tabs.selection_set(row['id'])
        window._selected()

    def test_control_works_without_accounts_and_new_profiles_use_the_same_global_value(self):
        window = self.make_window()
        self.assertIsNone(window.current_id)
        self.assertEqual(self.store.load(), [])
        self.assertTrue(window.lanly_gpu_toggle.instate(['!disabled']))
        window.lanly_gpu_toggle.invoke()
        self.assertTrue(SharedLanlyGpuSettings(self.root).read())
        self.assertIn('所有账户', window.detail_var.get())
        self.assertIn('下一场', window.detail_var.get())
        row = self.store.save(name='fixture', serial='fixture-device')
        window.refresh_profiles(select=row['id'])
        self.assertTrue(window.lanly_use_gpu_var.get())
        reopened = self.make_window()
        self.assertTrue(reopened.lanly_use_gpu_var.get())
        self.launcher.assert_not_called()

    def test_switching_profiles_does_not_switch_global_gpu_or_modify_device_files(self):
        first = self.store.save(name='A', serial='fixture-device-a')
        second = self.store.save(name='B', serial='fixture-device-b')
        device_files = []
        for serial, value in (('fixture-device-a', True), ('fixture-device-b', False)):
            path = self.root/'data'/'instances'/serial/'runtime_settings.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'deviceSerial': serial, 'monitor': {'lanly_use_gpu': value}}),
                            encoding='utf-8')
            device_files.append(path)
        window = self.make_window()
        watched = [self.store.path, *device_files]
        before = {path: path.read_bytes() for path in watched}
        window.operate = Mock()
        window.operate_all = Mock()
        self.select(window, first)
        window.lanly_gpu_toggle.invoke()
        self.select(window, second)
        self.assertTrue(window.lanly_use_gpu_var.get())
        window.new_profile()
        self.assertTrue(window.lanly_use_gpu_var.get())
        self.assertTrue(window.lanly_gpu_toggle.instate(['!disabled']))
        window.lanly_gpu_toggle.invoke()
        self.select(window, first)
        self.assertFalse(window.lanly_use_gpu_var.get())
        self.assertEqual({path: path.read_bytes() for path in watched}, before)
        self.assertEqual(list(self.root.rglob('command.*.json')), [])
        window.operate.assert_not_called()
        window.operate_all.assert_not_called()
        self.launcher.assert_not_called()

    def test_other_window_changes_are_read_by_existing_poll_without_adding_a_timer_chain(self):
        first, second = self.make_window(), self.make_window()
        original_timers = len(self.owner.tk.call('after', 'info'))
        first.lanly_gpu_toggle.invoke()
        self.assertFalse(second.lanly_use_gpu_var.get())
        self.poll_once(second)
        self.assertTrue(second.lanly_use_gpu_var.get())
        second.lanly_gpu_toggle.invoke()
        for _ in range(3):
            self.poll_once(first)
            self.assertFalse(first.lanly_use_gpu_var.get())
        self.assertEqual(len(self.owner.tk.call('after', 'info')), original_timers)
        self.launcher.assert_not_called()

    def test_failed_save_restores_shared_value_reports_error_and_does_not_touch_accounts(self):
        window = self.make_window()
        window.operate, window.operate_all = Mock(), Mock()
        with patch.object(window.lanly_gpu_settings, 'set', side_effect=OSError('fixture disk failure')), \
                patch('multi_instance.messagebox.showerror') as showerror:
            window.lanly_gpu_toggle.invoke()
        self.assertFalse(window.lanly_use_gpu_var.get())
        self.assertFalse(SharedLanlyGpuSettings(self.root).read())
        self.assertIn('失败', window.detail_var.get())
        showerror.assert_called_once()
        window.operate.assert_not_called()
        window.operate_all.assert_not_called()
        self.launcher.assert_not_called()

    def test_failed_poll_read_keeps_last_known_value_and_continues_one_timer(self):
        window = self.make_window()
        window.lanly_gpu_toggle.invoke()
        original_timers = len(self.owner.tk.call('after', 'info'))
        with patch.object(window.lanly_gpu_settings, 'poll', side_effect=OSError('fixture read failure')), \
                patch('multi_instance.messagebox.showerror') as showerror:
            self.poll_once(window)
        self.assertTrue(window.lanly_use_gpu_var.get())
        self.assertIn('读取', window.detail_var.get())
        self.assertIn('失败', window.detail_var.get())
        self.assertEqual(len(self.owner.tk.call('after', 'info')), original_timers)
        showerror.assert_not_called()
        self.poll_once(window)
        self.assertTrue(window.lanly_use_gpu_var.get())

    def test_real_control_is_left_of_update_button_without_clipping_at_supported_widths(self):
        window = self.make_window()
        window.deiconify()
        for width in (780, 960, 1280):
            with self.subTest(width=width):
                window.geometry(f'{width}x680+0+0')
                self.owner.update()
                toggle, update, status = (window.lanly_gpu_toggle, window.update_notice.update_button,
                                          window.update_notice.status_label)
                self.assertEqual(toggle.cget('text'), '启用 GPU 推理（所有账户）')
                self.assertGreaterEqual(toggle.winfo_width(), toggle.winfo_reqwidth())
                self.assertLessEqual(status.winfo_rootx()+status.winfo_width(), toggle.winfo_rootx())
                self.assertLessEqual(toggle.winfo_rootx()+toggle.winfo_width(), update.winfo_rootx())
                self.assertLessEqual(update.winfo_rootx()+update.winfo_width(),
                                     window.winfo_rootx()+window.winfo_width())

    def test_migrated_global_value_is_loaded_before_any_profile_selection(self):
        system = self.root/'config'/'system.json'
        system.parent.mkdir(parents=True)
        system.write_text(json.dumps({'monitor': {'lanly_use_gpu': True}}), encoding='utf-8')
        window = self.make_window()
        self.assertIsNone(window.current_id)
        self.assertTrue(window.lanly_use_gpu_var.get())
        self.assertTrue(SharedLanlyGpuSettings(self.root).read())
        self.assertTrue(json.loads(system.read_text(encoding='utf-8'))['monitor']['lanly_use_gpu'])

    def test_manager_main_assistant_and_page_27_share_one_setting_without_losing_other_drafts(self):
        window = self.make_window()
        assistant = SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': dict(DEFAULT_SETTINGS, team_decision_source='native'),
                                      'autopcr': {}}, device_serial='fixture-device', save=Mock()),
            _shared_lanly_gpu_settings=SharedLanlyGpuSettings(self.root),
            _shared_lanly_gpu_seen=False,
            lanly_use_gpu_var=tk.BooleanVar(master=self.owner, value=False),
            engine=SimpleNamespace(_lanly_planner=None), log=Mock())
        assistant._on_lanly_settings_changed = Mock(
            side_effect=lambda: App._on_lanly_settings_changed(assistant))
        assistant.lanly_settings_page = LanlySettingsPage(
            self.owner, config=assistant.cfg, on_change=assistant._on_lanly_settings_changed,
            on_gpu_save=lambda enabled: App._save_shared_lanly_gpu(assistant, enabled))
        page = assistant.lanly_settings_page
        self.addCleanup(page.destroy)
        page.fields['lanly_candidates'].set('128')
        window.lanly_gpu_toggle.invoke()
        self.assertTrue(App._sync_shared_lanly_gpu(assistant))
        self.assertTrue(assistant.lanly_use_gpu_var.get())
        self.assertTrue(page.fields['lanly_use_gpu'].get())
        self.assertEqual(page.fields['lanly_candidates'].get(), '128')
        assistant.cfg.save.assert_not_called()
        assistant._on_lanly_settings_changed.assert_called_once_with()
        page.fields['lanly_use_gpu'].set(False)
        self.assertTrue(page.save_settings())
        self.poll_once(window)
        self.assertFalse(window.lanly_use_gpu_var.get())
        self.assertFalse(assistant.lanly_use_gpu_var.get())
        self.assertEqual(assistant.cfg.data['monitor']['lanly_candidates'], 128)
        self.assertFalse(SharedLanlyGpuSettings(self.root).read())
        # Even a newly opened account with an obsolete device cache reads the
        # global switch before it can use that cached value.
        assistant.cfg.data['monitor']['lanly_use_gpu'] = True
        App._sync_shared_lanly_gpu(assistant, notify=False)
        self.assertFalse(assistant.cfg.data['monitor']['lanly_use_gpu'])
        self.launcher.assert_not_called()

    def test_damaged_shared_file_is_preserved_and_never_opens_repeated_poll_dialogs(self):
        window = self.make_window()
        path = window.lanly_gpu_settings.path
        path.write_text('{ damaged fixture', encoding='utf-8')
        original = path.read_bytes()
        timers = len(self.owner.tk.call('after', 'info'))
        with patch('multi_instance.messagebox.showerror') as showerror:
            window.lanly_gpu_toggle.invoke()
            showerror.assert_called_once()
            self.poll_once(window)
            self.poll_once(window)
            showerror.assert_called_once()
        self.assertFalse(window.lanly_use_gpu_var.get())
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(len(self.owner.tk.call('after', 'info')), timers)


if __name__ == '__main__':
    unittest.main()
