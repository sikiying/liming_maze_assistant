import os
from pathlib import Path
import queue
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lanly_settings_page import LanlySettingsPage
from liming_maze_assistant import App, ConfigManager
from multi_instance import ProfileStore
from native_opening_page import NativeOpeningPage


class IdleWindow(SimpleNamespace):
    _apply_managed_play_settings = App._apply_managed_play_settings
    _save_target_score_settings = App._save_target_score_settings
    _save_autopcr_settings = App._save_autopcr_settings


class IdleManagedStartTests(unittest.TestCase):
    def test_saved_copy_and_subsequent_account_edits_reach_an_open_idle_window(self):
        tcl = Path(__file__).resolve().parents[1] / '.build_tcl'
        if (tcl / 'tcl8.6/init.tcl').exists():
            env = patch.dict(os.environ, TCL_LIBRARY=str(tcl / 'tcl8.6'), TK_LIBRARY=str(tcl / 'tk8.6'))
            env.start()
            self.addCleanup(env.stop)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        store = ProfileStore(directory)
        source = store.save(name='A', serial='device-a', account_alias='A', auto_login=False,
                            target_score_enabled=True, target_score=44000, reserved_tickets=3)
        target = store.save(name='B', serial='device-b', account_alias='B', auto_login=False)

        def config(profile):
            cfg = ConfigManager(directory / 'liming_maze_config.json')
            cfg.bind_device(profile['serial'])
            cfg.apply_managed_profile(profile)
            return cfg

        a = config(source)
        a.data['autopcr'].update(difficulty='4', perfect_start=True)
        a.data['route_plan'].update(text='copied route', manual_region=3)
        a.data['monitor']['lanly_threads'] = 7
        a.save()
        b = config(target)
        window = IdleWindow(cfg=b, _managed_profile=target, _managed_start_generation=0,
                            _managed_connection_queue=queue.Queue(), _managed_run_token='test-worker',
                            _auto_login_pending=None, latest_analysis={}, log=Mock(),
                            serial_var=tk.StringVar(root, 'device-b'), device_combo=ttk.Combobox(root),
                            adb=Mock(devices=Mock(return_value=[('device-b', 'device')])),
                            start_monitor=Mock(), _on_lanly_settings_changed=Mock(),
                            _on_team_decision_source_changed=Mock(), auto_login_var=tk.BooleanVar(root),
                            target_score_var=tk.StringVar(root), target_score_enabled_var=tk.BooleanVar(root),
                            reserved_tickets_var=tk.StringVar(root), route_text=tk.Text(root),
                            route_manual_region_var=tk.StringVar(root), route_progress_file_var=tk.StringVar(root),
                            route_progress_max_age_var=tk.StringVar(root))
        window.lanly_settings_page = LanlySettingsPage(root, config=b)
        App._build_target_score_controls(window, ttk.Frame(root))
        credentials = {'B': dict(username='target-user', password='test')}
        with patch('native_opening_page.load_credentials', return_value=credentials):
            window.autopcr_page = NativeOpeningPage(
                root, settings=b.data['autopcr'], on_settings_change=window._save_autopcr_settings,
                on_run=Mock(), device_provider=lambda: (window.adb, 'device-b'))
        page = window.autopcr_page
        client = SimpleNamespace(alias='B', logged_in=True, session=Mock(profile={'device_serial': 'device-b'}))
        page.client = client

        def start():
            with patch('liming_maze_assistant.USER_DIR', directory):
                App._managed_start(window)
                window._managed_connection_thread.join(3)
                self.assertFalse(window._managed_connection_thread.is_alive())
                App._poll_managed_instance_once(window)
            self.assertEqual(window._managed_error, '')
            self.assertIs(page.client, client)
            self.assertTrue(App._native_login_ready(window, 'device-b', 'B'))
            client.session.close.assert_not_called()

        fields = dict(identity=target['id'], name='B', serial='device-b', account_alias='B', auto_login=False)
        store.save(**fields, copy_from=source['id'])
        start()
        self.assertNotIn('copied_settings', store.get(target['id']))
        self.assertEqual(page.username_var.get(), 'target-user')
        self.assertEqual(page._native_snapshot['difficulty'], '4')
        self.assertTrue(page.perfect_start_var.get())
        self.assertEqual(window.route_text.get('1.0', 'end-1c'), 'copied route')
        self.assertEqual(window.route_manual_region_var.get(), '3')
        self.assertEqual(window.lanly_settings_page.fields['lanly_threads'].get(), '7')
        self.assertEqual(window.target_score_entry.get(), '44000')
        self.assertEqual(window.reserved_tickets_entry.get(), '3')
        self.assertTrue(window.target_score_enabled_var.get())
        self.assertFalse(window.auto_login_var.get())

        store.save(**fields, target_score_enabled=False, target_score=47000, reserved_tickets=8)
        start()
        self.assertEqual(window.target_score_entry.get(), '47000')
        self.assertFalse(window.target_score_enabled_var.get())
        self.assertEqual(window.reserved_tickets_entry.get(), '8')
        self.assertEqual(b.data['monitor']['reserved_tickets'], 8)
        self.assertEqual(window.route_text.get('1.0', 'end-1c'), 'copied route')
        self.assertEqual(window.start_monitor.call_count, 2)


if __name__ == '__main__':
    unittest.main()
