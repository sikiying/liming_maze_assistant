import os
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock

from config_data_sync import extract_dataset
from liming_maze_assistant import App, ConfigManager, DEFAULT_CONFIG
from timing_settings_page import TimingSettingsPage


class TimingPersistenceTests(unittest.TestCase):
    def test_fast_mode_is_local_and_does_not_replace_manual_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            cfg = ConfigManager(path)
            settings = cfg.data['monitor']
            self.assertTrue(settings['fast_verified_actions'])
            settings.update(fast_verified_actions=False, auto_state_confirm_frames=6)
            cfg.save()
            restored = ConfigManager(path).data
            self.assertFalse(restored['monitor']['fast_verified_actions'])
            self.assertEqual(restored['monitor']['auto_state_confirm_frames'], 6)
            self.assertNotIn('fast_verified_actions', extract_dataset('runtime', restored))

    def test_other_windows_keep_local_frame_and_wait_edits_without_publishing_them(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            first, second = ConfigManager(path), ConfigManager(path)
            first.data['monitor'].update(team_role_confirm_frames=6, move_target_unknown_cancel_seconds=3.5)
            first.save()
            second.data['monitor']['relic_icon_confirm_frames'] = 4
            second.save()
            restored = ConfigManager(path).data
            public = extract_dataset('runtime', restored)
            for key, value in dict(team_role_confirm_frames=6, move_target_unknown_cancel_seconds=3.5,
                                   relic_icon_confirm_frames=4).items():
                self.assertEqual(restored['monitor'][key], value)
                self.assertNotIn(key, public)
            first.data['monitor']['relic_icon_confirm_frames'] = 8
            with self.assertRaises(ValueError):
                first.save()
            self.assertEqual(ConfigManager(path).data['monitor']['relic_icon_confirm_frames'], 4)


class TimingSettingsTests(unittest.TestCase):
    def setUp(self):
        tcl = Path(__file__).resolve().parents[1] / '.build_tcl'
        os.environ['TCL_LIBRARY'] = str(tcl / 'tcl8.6')
        os.environ['TK_LIBRARY'] = str(tcl / 'tk8.6')
        self.root = root = tk.Tk()
        root.attributes('-alpha', 0)
        root.report_callback_exception = Mock()
        self.addCleanup(root.destroy)
        tab = ttk.Frame(root)
        tab.pack(fill='both', expand=True)
        content = App._create_responsive_tab_content(
            root, tab, fixed_header=True, horizontal_scroll=False, natural_height=True)
        self.canvas = content.master
        self.save = Mock(side_effect=lambda: self.page.values())
        self.page = TimingSettingsPage(
            content, root._responsive_fixed_headers[str(tab)], variables={},
            monitor={'team_role_confirm_frames': 14},
            defaults=dict(DEFAULT_CONFIG['monitor'], max_age_seconds=1800, recovery_click_interval_ms=180),
            on_save=self.save, on_return=Mock())
        self.page.pack(fill='both', expand=True)
        root.geometry('1220x560')
        root.update()

    def test_fast_toggle_saves_without_changing_frame_values(self):
        before = self.page.values()
        self.assertTrue(before['fast_verified_actions'])
        self.page.fast_toggle.invoke()
        self.save.assert_called_once()
        self.assertEqual(self.page.values(), dict(before, fast_verified_actions=False))

    def test_resize_wheel_and_keyboard_keep_all_inputs_accessible(self):
        for width, columns in ((1220, 2), (710, 1), (1200, 2), (620, 1)):
            self.root.geometry(f'{width}x540')
            self.root.update()
            self.assertEqual(self.page.columns, columns)
            height = int(self.canvas.cget('scrollregion').split()[-1])
            self.assertEqual(height, max(self.canvas.winfo_height(), self.page.winfo_reqheight()))
            for box, _ in self.page.groups:
                self.assertLessEqual(box.winfo_y() + box.winfo_height(), height)
                for child in box.winfo_children():
                    self.assertLessEqual(child.winfo_x() + child.winfo_width(), box.winfo_width())
        first = self.page.inputs['interval_ms']
        before = first.get()
        first.event_generate('<MouseWheel>', delta=-120)
        self.assertGreater(self.canvas.yview()[0], 0)
        self.assertEqual(first.get(), before)
        last = self.page.inputs['relic_icon_keep_miss_frames']
        last.event_generate('<FocusIn>')
        self.root.update()
        self.assertLessEqual(last.winfo_rooty() + last.winfo_height(),
                             self.canvas.winfo_rooty() + self.canvas.winfo_height())
        self.save.assert_not_called()
        self.root.report_callback_exception.assert_not_called()

    def test_focus_save_normalizes_input_and_preserves_existing_frame_counts(self):
        spin = self.page.inputs['auto_action_wait_seconds']
        spin.event_generate('<FocusIn>')
        spin.event_generate('<FocusOut>')
        self.save.assert_not_called()
        spin.event_generate('<FocusIn>')
        self.page.variables['auto_action_wait_seconds'].set('8.5')
        spin.event_generate('<FocusOut>')
        self.save.assert_called_once()
        self.assertEqual(float(spin.get()), 5)
        self.assertEqual(self.page.inputs['team_role_confirm_frames'].get(), '14')
        for key, raw, expected in (
                ('team_preclear_click_interval_seconds', '0.01', .1),
                ('recovery_click_interval_ms', '450', 300),
                ('role_choice_confirm_frames', '0', 2),
                ('battle_failure_retry_limit', '-1', 0),
                ('interval_ms', 'nan', 700),
                ('relic_icon_confirm_frames', '', 2)):
            self.page.variables[key].set(raw)
            self.assertEqual(self.page.values()[key], expected, key)
        self.save.side_effect = OSError('写入失败')
        self.page.save_button.invoke()
        self.assertIn('写入失败', self.page.status.cget('text'))
        self.root.report_callback_exception.assert_not_called()
