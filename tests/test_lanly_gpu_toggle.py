"""The top GPU shortcut edits the same device setting as page 27."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import threading
import tkinter as tk
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import liming_maze_assistant as app_module
from liming_maze_assistant import App, ConfigManager
from lanly_settings import DEFAULT_SETTINGS
from lanly_settings_page import LanlySettingsPage
from update_page import UpdateStatusBar


class LanlyGpuToggleTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root / '.build_tcl/tk8.6')
        self.app = App.__new__(App)
        tk.Tk.__init__(self.app)
        self.app.attributes('-alpha', 0.0)
        self.app.withdraw()
        self.addCleanup(self.destroy_app)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app.cfg = SimpleNamespace(
            data={'monitor': dict(DEFAULT_SETTINGS, team_decision_source='native', untouched='keep'),
                  'autopcr': {'account_alias': 'fixture-a'}},
            device_serial='fixture-device-a', _save_lock=threading.RLock(), save=Mock())
        self.app.serial_var = tk.StringVar(master=self.app, value='fixture-device-a')
        self.app.log = Mock()
        self.app.engine = SimpleNamespace(_lanly_planner=None)
        self.app.update_notice = UpdateStatusBar(
            self.app, app_dir=self.directory.name, data_dir=self.directory.name,
            on_open=Mock(), auto_check=False)
        self.app.update_notice.pack(fill='x')
        App._build_lanly_gpu_toggle(self.app)
        self.app.lanly_settings_page = LanlySettingsPage(
            self.app, config=self.app.cfg, serial_var=self.app.serial_var,
            on_change=self.app._on_lanly_settings_changed)
        self.app.lanly_settings_page.pack(fill='both', expand=True)
        self.addCleanup(self.app.lanly_settings_page.close)

    def destroy_app(self):
        self.app.update_idletasks()
        for timer in self.app.tk.call('after', 'info'):
            self.app.after_cancel(timer)
        self.app.destroy()

    def test_real_update_bar_places_gpu_immediately_left_of_update_at_both_widths(self):
        app = self.app
        app.deiconify()
        for width in (820, 1280):
            with self.subTest(width=width):
                app.geometry(f'{width}x700+0+0')
                app.update()
                toggle, update, status = (app.lanly_gpu_toggle, app.update_notice.update_button,
                                          app.update_notice.status_label)
                ipc = app.force_mumu_ipc_toggle
                self.assertTrue(ipc.instate(['selected']))
                self.assertTrue(ipc.winfo_ismapped())
                self.assertGreaterEqual(ipc.winfo_width(), ipc.winfo_reqwidth())
                self.assertLessEqual(status.winfo_rootx()+status.winfo_width(), ipc.winfo_rootx())
                self.assertLessEqual(ipc.winfo_rootx()+ipc.winfo_width(), toggle.winfo_rootx())
                self.assertIs(toggle.master, app.update_notice)
                self.assertIn('GPU', toggle.cget('text'))
                self.assertEqual(update.cget('text'), '更新软件')
                self.assertGreaterEqual(toggle.winfo_width(), toggle.winfo_reqwidth())
                self.assertLessEqual(toggle.winfo_rootx()+toggle.winfo_width(), update.winfo_rootx())
                self.assertLessEqual(status.winfo_rootx()+status.winfo_width(), toggle.winfo_rootx())
                self.assertLessEqual(update.winfo_rootx()+update.winfo_width(),
                                     app.winfo_rootx()+app.winfo_width())

    def test_actual_app_build_wires_real_gpu_shortcut_and_page_27_without_game_components(self):
        app = self.app
        for child in app.winfo_children():
            child.destroy()
        app.cfg.path = Path(self.directory.name)/'config.json'
        app.cfg.data['menu_visibility'] = {}
        app._managed_profile, app._screen_w = None, 1280
        app._on_notebook_tab_changed = Mock()
        for name in dir(App):
            if name.startswith('_build_'):
                setattr(app, name, Mock())
        app._build_lanly_gpu_toggle = MethodType(App._build_lanly_gpu_toggle, app)
        app._build_lanly_settings_tab = MethodType(App._build_lanly_settings_tab, app)
        with patch.object(app_module.sys, 'argv', ['fixture', '--runtime-check']):
            App._build_ui(app)
        self.assertIsInstance(app.update_notice, UpdateStatusBar)
        self.assertIs(app.lanly_gpu_toggle.master, app.update_notice)
        self.assertEqual(app._tab_labels['lanly_settings'], '27. Lanly109 决策设置')
        self.assertIsInstance(app.lanly_settings_page, LanlySettingsPage)
        app.lanly_gpu_toggle.invoke()
        self.assertTrue(app.cfg.data['monitor']['lanly_use_gpu'])
        self.assertTrue(app.lanly_settings_page.fields['lanly_use_gpu'].get())

    def test_toolbar_toggle_preserves_current_battle_options_until_existing_lifecycle_allows_change(self):
        app = self.app
        snapshot, battle_identity = {'use_gpu': False}, ('fixture-run', 770311601)
        planner = SimpleNamespace(invalidate=Mock())
        app.engine = SimpleNamespace(_lanly_planner=planner, _lanly_battle_settings=snapshot,
                                     _lanly_settings_battle_identity=battle_identity)
        app._auto_team_session_active = True
        self.assertTrue(app.set_lanly_use_gpu(True))
        self.assertIs(app.engine._lanly_battle_settings, snapshot)
        self.assertEqual(app.engine._lanly_settings_battle_identity, battle_identity)
        planner.invalidate.assert_not_called()
        self.assertIn('下一场', app.log.call_args.args[0])

    def test_toolbar_save_only_changes_gpu_and_preserves_other_page_drafts(self):
        app, page = self.app, self.app.lanly_settings_page
        page.fields['lanly_candidates'].set('128')
        page.fields['lanly_threads'].set('4')
        original = deepcopy(app.cfg.data['monitor'])
        self.assertTrue(app.set_lanly_use_gpu(True))
        self.assertEqual(app.cfg.data['monitor'], dict(original, lanly_use_gpu=True))
        app.cfg.save.assert_called_once_with()
        self.assertTrue(app.lanly_use_gpu_var.get())
        self.assertTrue(page.fields['lanly_use_gpu'].get())
        self.assertEqual(page.fields['lanly_candidates'].get(), '128')
        self.assertEqual(page.fields['lanly_threads'].get(), '4')
        self.assertTrue(page.is_dirty())

    def test_page_draft_only_changes_top_after_page_is_saved_in_both_directions(self):
        app, page = self.app, self.app.lanly_settings_page
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                page.fields['lanly_use_gpu'].set(enabled)
                self.assertEqual(app.lanly_use_gpu_var.get(), not enabled)
                self.assertEqual(app.cfg.data['monitor']['lanly_use_gpu'], not enabled)
                self.assertTrue(page.save_settings())
                self.assertEqual(app.lanly_use_gpu_var.get(), enabled)
                self.assertEqual(app.cfg.data['monitor']['lanly_use_gpu'], enabled)
                self.assertFalse(page.is_dirty())

    def test_real_toggle_command_persists_and_notifies_existing_settings_lifecycle(self):
        app = self.app
        app._on_lanly_settings_changed = Mock()
        app.lanly_gpu_toggle.invoke()
        self.assertTrue(app.cfg.data['monitor']['lanly_use_gpu'])
        self.assertTrue(app.lanly_use_gpu_var.get())
        self.assertTrue(app.lanly_settings_page.fields['lanly_use_gpu'].get())
        app.cfg.save.assert_called_once_with()
        app._on_lanly_settings_changed.assert_called_once_with()

    def test_failed_toolbar_save_rolls_back_top_and_leaves_page_drafts_untouched(self):
        app, page = self.app, self.app.lanly_settings_page
        page.fields['lanly_candidates'].set('128')
        original, loaded = deepcopy(app.cfg.data), deepcopy(page._loaded)
        app.cfg.save.side_effect = OSError('fixture save failure')
        app._on_lanly_settings_changed = Mock()
        with patch.object(app_module.messagebox, 'showerror') as showerror:
            app.lanly_gpu_toggle.invoke()
        self.assertEqual(app.cfg.data, original)
        self.assertFalse(app.lanly_use_gpu_var.get())
        self.assertFalse(page.fields['lanly_use_gpu'].get())
        self.assertEqual(page.fields['lanly_candidates'].get(), '128')
        self.assertEqual(page._loaded, loaded)
        app._on_lanly_settings_changed.assert_not_called()
        showerror.assert_called_once()

    def test_non_boolean_programmatic_values_never_change_saved_configuration(self):
        app = self.app
        original = deepcopy(app.cfg.data)
        for enabled in (1, 0, 'true', 'false', None):
            with self.subTest(enabled=enabled), self.assertRaises(ValueError):
                app.set_lanly_use_gpu(enabled)
        self.assertEqual(app.cfg.data, original)
        self.assertFalse(app.lanly_use_gpu_var.get())
        app.cfg.save.assert_not_called()

    def prepare_device_switch(self):
        app = self.app
        app.capture = SimpleNamespace(reset_mumu=Mock())
        app.route_text = Mock()
        for name in ('route_manual_region_var', 'route_progress_file_var', 'route_progress_max_age_var',
                     'target_score_var', 'reserved_tickets_var'):
            setattr(app, name, tk.StringVar(master=app))
        app.auto_login_var = tk.BooleanVar(master=app)
        app.target_score_enabled_var = tk.BooleanVar(master=app)
        app.monitor_thread = app._auto_login_pending = None
        app._cancel_automatic_login = Mock()
        app.load_profession_rules_to_ui = Mock()

    def test_two_devices_restore_independent_gpu_values_through_actual_switch_refresh(self):
        app, page = self.app, self.app.lanly_settings_page
        app.cfg = ConfigManager(Path(self.directory.name)/'config.json')
        app.cfg.bind_device('fixture-device-a')
        page.cfg = app.cfg
        page.reload_settings()
        App._refresh_lanly_gpu_toggle(app)
        self.prepare_device_switch()
        self.assertTrue(app.set_lanly_use_gpu(True))
        page.fields['lanly_candidates'].set('999')
        app.serial_var.set('fixture-device-b')
        App._on_device_selected(app)
        self.assertEqual(app.cfg.device_serial, 'fixture-device-b')
        self.assertFalse(app.lanly_use_gpu_var.get())
        self.assertFalse(page.fields['lanly_use_gpu'].get())
        self.assertEqual(page.fields['lanly_candidates'].get(), '64')
        app.serial_var.set('fixture-device-a')
        App._on_device_selected(app)
        self.assertTrue(app.lanly_use_gpu_var.get())
        self.assertTrue(page.fields['lanly_use_gpu'].get())
        restored = ConfigManager(Path(self.directory.name)/'config.json')
        restored.bind_device('fixture-device-b')
        self.assertFalse(restored.data['monitor']['lanly_use_gpu'])
        restored.bind_device('fixture-device-a')
        self.assertTrue(restored.data['monitor']['lanly_use_gpu'])


if __name__ == '__main__':
    unittest.main()
