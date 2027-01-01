"""Exercise the manual test page's actual Tk buttons with public screenshots."""
from copy import deepcopy
import json
import os
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import liming_maze_assistant as module
from liming_maze_assistant import App, DecisionEngine


ROOT = Path(__file__).resolve().parents[1]


class TeamTestPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')
        cls.data = deepcopy(module.DEFAULT_CONFIG)
        cls.data.update(json.loads((ROOT/'config/role_weights.json').read_text('utf-8-sig')))
        cls.data['monitor']['use_ocr'] = False
        cls.index = DecisionEngine(SimpleNamespace(data=deepcopy(cls.data)))
        cls.index._ensure_fast_role_index()

    def setUp(self):
        app = App.__new__(App)
        tk.Tk.__init__(app)
        app.attributes('-alpha', 0.0)
        app.withdraw()
        self.app = app
        self.addCleanup(app.destroy)
        app.report_callback_exception = Mock()
        app.cfg = SimpleNamespace(data=deepcopy(self.data), device_serial='fixture-device', save=Mock())
        app.cfg.data['monitor'].update(team_decision_source='lanly109',
            team_scroll_first_drag_distance=30, team_scroll_row_drag_distance=80,
            team_scroll_entry_top_swipe_count=1, team_scroll_bottom_top_swipe_count=1,
            click_points={'team_scroll_drag_start': {'x': 692, 'y':235}})
        app.engine = DecisionEngine(app.cfg)
        for name in ('fast_role_matrix', 'fast_role_meta', 'fast_role_signature'):
            setattr(app.engine, name, getattr(self.index, name))
        app._team_test_engine = None
        app._team_test_busy = False
        app._team_test_auto_stop = False
        app._app_closing = False
        app.log = Mock()
        app.adb = SimpleNamespace(swipe=Mock(), tap=Mock())
        app._save_monitor_config = Mock()
        app._select_tab = Mock()
        app.serial_var = tk.StringVar(app, value='fixture-device')
        for name in ('team_scroll_first_drag_distance', 'team_scroll_row_drag_distance',
                     'team_scroll_entry_top_swipe_count', 'team_scroll_bottom_top_swipe_count'):
            setattr(app, name+'_var', tk.StringVar(app, value=str(app.cfg.data['monitor'][name])))
        app.tab_team_test = ttk.Frame(app)
        app.tab_team_test.pack(fill='both', expand=True)
        app._build_team_test_tab()
        app.update_idletasks()
        self.frame('team_setup_selected_dark.png')
        self.errors = self.enterContext(patch.object(module.messagebox, 'showerror'))
        self.infos = self.enterContext(patch.object(module.messagebox, 'showinfo'))
        self.warnings = self.enterContext(patch.object(module.messagebox, 'showwarning'))

    def frame(self, filename):
        self.current_frame = module.normalize_frame(module.cv_imread_unicode(str(ROOT/'tests/fixtures'/filename)))
        self.app.latest_frame = self.current_frame.copy()
        self.app.capture = SimpleNamespace(screenshot=Mock(
            side_effect=lambda _serial: (self.current_frame.copy(), 'fixture')))
        def respond_to_swipe(_serial, _x1, y1, _x2, y2, _duration):
            if y2 <= y1:
                return
            # Controlled fake top response: keep real fixture portraits, move
            # its real detected thumb to the top after a downward gesture.
            metrics = DecisionEngine._team_scrollbar_metrics(
                self.current_frame, boss_mode='boss' in filename)
            if metrics.get('detected'):
                x, y = metrics['thumb_x'], metrics['track_y1']
                w, h = metrics['thumb_w'], metrics['thumb_h']
                color = self.current_frame[metrics['thumb_cy'], metrics['thumb_cx']].copy()
                self.current_frame[y:metrics['track_y2'], x:x+w] = 190
                self.current_frame[y:y+h, x:x+w] = color
        self.app.adb.swipe.side_effect = respond_to_swipe

    def run_button(self, name, *, timeout=6):
        button = getattr(self.app, name)
        button.invoke()
        deadline = time.monotonic()+timeout
        def check():
            if (not self.app._team_test_busy or self.app.report_callback_exception.called
                    or time.monotonic()>=deadline):
                self.app.quit()
                return
            self.app.after(10, check)
        self.app.after(0, check)
        self.app.mainloop()
        self.assertFalse(self.app._team_test_busy, self.app.team_test_status_var.get())
        self.app.report_callback_exception.assert_not_called()
        worker = getattr(self.app, '_team_test_worker', None)
        if worker is not None:
            worker.join(timeout=.3)
        for name in ('team_test_capture_btn', 'team_test_latest_btn', 'team_test_scroll_btn',
                     'team_test_auto_btn', 'team_test_reset_btn'):
            self.assertEqual(str(getattr(self.app,name).cget('state')), 'normal')
        self.app.adb.tap.assert_not_called()
        return getattr(self.app, '_team_test_snapshot_data', None)

    def test_latest_real_normal_fixture_stays_visual_with_lanly_default_and_no_automatic_authorization(self):
        with patch.object(App, '_automatic_team_input_guard', side_effect=AssertionError('manual page')), \
                patch.object(DecisionEngine, '_lanly_team_plan', side_effect=AssertionError('visual test')), \
                patch.object(DecisionEngine, 'analyze_api_team_setup', side_effect=AssertionError('visual test')):
            snap = self.run_button('team_test_latest_btn')
        self.errors.assert_not_called()
        self.assertEqual(len(snap['rows']), 16)
        self.assertEqual(snap['row1_count'], 8)
        self.assertEqual(snap['row2_count'], 8)
        self.assertEqual(self.app.cfg.data['monitor']['team_decision_source'], 'lanly109')
        self.app.adb.swipe.assert_not_called()
        self.assertEqual(len(self.app.team_test_tree.get_children()), 16)

    def test_real_normal_capture_recovers_complete_eight_card_first_row(self):
        snap = self.run_button('team_test_capture_btn')
        self.errors.assert_not_called()
        self.assertEqual(snap['row1_count'], 8)
        self.assertFalse(snap['scan_completed'])
        self.assertEqual(len(self.app._team_test_seq_rows), 1)

    def test_real_retry_capture_does_not_claim_seven_card_bottom_when_eighth_card_exists(self):
        self.frame('team_setup_retry_live.png')
        snap = self.run_button('team_test_capture_btn')
        self.errors.assert_not_called()
        self.assertEqual(snap['row1_count'], 8)
        self.assertFalse(snap['scan_completed'])

    def test_real_boss_capture_accepts_its_actual_complete_second_screen_row(self):
        self.frame('boss_team2_selected.png')
        snap = self.run_button('team_test_capture_btn')
        self.errors.assert_not_called()
        self.assertEqual(snap['row2_count'], 8)
        self.assertEqual(snap['seq_screen_row'], 2)
        self.assertFalse(snap['scan_completed'])
        self.assertTrue(DecisionEngine._team_scrollbar_metrics(self.current_frame, boss_mode=True)['at_top'])

    def test_one_pixel_higher_boss_row_keeps_single_row_layout_with_legacy_screen_row_one(self):
        self.frame('boss_team2_selected.png')
        shifted = self.current_frame.copy()
        shifted[156:325, 40:785] = self.current_frame[157:326, 40:785]
        self.current_frame = shifted
        snap = self.run_button('team_test_capture_btn')
        self.errors.assert_not_called()
        self.assertEqual(snap['row1_count'], 8)
        self.assertEqual(snap['seq_screen_row'], 1)
        self.assertTrue(self.app._team_test_single_row_layout)
        self.assertEqual(self.app._team_test_single_row_position['origin'], 156)
        engine = self.app._get_team_test_engine()
        anchor = engine._hoshino_square_candidates(self.current_frame, 'team')[:1]
        with patch.object(engine, '_hoshino_square_candidates', return_value=anchor):
            snap = self.run_button('team_test_capture_btn')
        self.errors.assert_not_called()
        self.assertEqual(snap['row1_count'], 8)
        self.assertTrue(self.app._team_test_single_row_layout)
        self.assertEqual(self.app._team_test_single_row_position['origin'], 156)
        self.frame('boss_team2_selected.png')
        mixed = self.current_frame.copy()
        mixed[156:243, 53:138] = 237
        mixed[156:241, 53:138] = self.current_frame[157:242, 53:138]
        self.current_frame = mixed
        snap = self.run_button('team_test_capture_btn')
        self.errors.assert_not_called()
        self.assertEqual(snap['seq_screen_row'], 1)
        self.assertEqual(snap['row1_count'], 8)
        self.assertFalse(snap['scan_completed'])
        self.assertEqual(len(self.app._team_test_seq_rows[0]['roles']), 8)
        self.assertEqual(len(self.app._team_test_seq_rows[0]['signature']), 8)
        self.assertEqual(len(snap['rows']), 8)
        self.assertEqual(self.app._team_test_single_row_position['origin'], 157)

    def test_manual_capture_remains_available_after_idle_monitor_stop_and_pause(self):
        self.app.stop_event = threading.Event()
        self.app.stop_event.set()
        self.app._recognition_paused = True
        self.app._team_source_change_pending = True
        self.app._active_serial = 'previous-monitor-device'
        with patch.object(App, '_automatic_team_input_guard', side_effect=AssertionError('manual page')):
            self.run_button('team_test_capture_btn')
        self.errors.assert_not_called()
        self.assertGreater(self.app.adb.swipe.call_count, 0)

    def test_background_recognition_failure_reports_error_and_unlocks_all_buttons(self):
        with patch.object(self.app, '_team_test_snapshot', side_effect=RuntimeError('fixture read failure')):
            self.run_button('team_test_latest_btn')
        self.errors.assert_called_once()

    def test_tk_render_failure_reports_error_and_unlocks_in_finally(self):
        with patch.object(self.app, '_render_team_test_result', side_effect=RuntimeError('fixture rendering failure')):
            self.run_button('team_test_latest_btn')
        self.errors.assert_called_once()

    def test_thread_start_failure_does_not_leave_manual_page_permanently_locked(self):
        with patch.object(module.threading.Thread, 'start', side_effect=RuntimeError('fixture thread unavailable')):
            self.run_button('team_test_latest_btn')
        self.errors.assert_called_once()

    def test_device_change_after_first_manual_top_swipe_cancels_remaining_input_and_old_result(self):
        self.app.cfg.data['monitor']['team_scroll_entry_top_swipe_count'] = 3
        self.app.adb.swipe.side_effect = lambda *_args: setattr(self.app.cfg, 'device_serial', 'fixture-other-device')
        self.run_button('team_test_capture_btn')
        self.assertEqual(self.app.adb.swipe.call_count, 1)
        self.assertEqual(self.app._team_test_seq_rows, [])
        self.assertIsNone(getattr(self.app, '_team_test_snapshot_data', None))
        self.assertIn('旧测试结果已丢弃', self.app.team_test_status_var.get())
        self.errors.assert_not_called()

    def test_old_generation_callback_cannot_replace_newer_task_status(self):
        release = threading.Event()
        self.addCleanup(release.set)
        rendered = Mock()
        self.app._render_team_test_result = rendered
        def snapshot(_frame):
            self.assertTrue(release.wait(2))
            return {'annotated': self.current_frame, 'rows': []}
        with patch.object(self.app, '_team_test_snapshot', side_effect=snapshot):
            self.app.team_test_latest_btn.invoke()
            def replace():
                self.app._team_test_task_generation += 1
                self.app._set_team_test_busy(False, 'newer task status')
                release.set()
            self.app.after(10, replace)
            deadline = time.monotonic()+3
            def check():
                if not self.app._team_test_worker.is_alive() or time.monotonic()>deadline:
                    self.app.quit()
                else:
                    self.app.after(10, check)
            self.app.after(20, check)
            self.app.mainloop()
        rendered.assert_not_called()
        self.errors.assert_not_called()
        self.assertFalse(self.app._team_test_busy)
        self.assertEqual(self.app.team_test_status_var.get(), 'newer task status')

    def test_template_reload_after_first_swipe_cancels_before_getter_has_observed_new_index(self):
        self.app.cfg.data['monitor']['team_scroll_entry_top_swipe_count'] = 3
        def invalidate(*_args):
            self.app.engine.fast_role_matrix = None
            self.app.engine.fast_role_signature = None
        self.app.adb.swipe.side_effect = invalidate
        self.run_button('team_test_capture_btn')
        self.assertEqual(self.app.adb.swipe.call_count, 1)
        self.assertEqual(self.app._team_test_seq_rows, [])
        self.assertIn('头像索引已更新', self.app.team_test_status_var.get())
        self.errors.assert_not_called()

    def test_boss_next_row_and_auto_scan_do_not_claim_bottom_when_drag_did_not_move_the_list(self):
        self.frame('boss_team2_selected.png')
        self.run_button('team_test_capture_btn')
        snap = self.run_button('team_test_scroll_btn')
        self.assertFalse(snap['scan_completed'])
        self.assertEqual(snap['total_count'], 8)
        self.errors.assert_not_called()
        self.run_button('team_test_reset_btn')
        self.run_button('team_test_auto_btn')
        self.errors.assert_called_once()
        self.assertFalse(self.app._team_test_seq_completed)
        self.assertEqual(sum(len(row['roles']) for row in self.app._team_test_seq_rows), 8)
        self.assertIn('扫描未完成', self.errors.call_args.args[1])

    def test_distance_save_for_swipe_worker_runs_on_ui_thread_only(self):
        main_thread = threading.get_ident()
        self.app._save_monitor_config.side_effect = lambda: self.assertEqual(threading.get_ident(), main_thread)
        original_get = self.app.serial_var.get
        def selected_serial():
            self.assertEqual(threading.get_ident(), main_thread)
            return original_get()
        self.app.serial_var.get = selected_serial
        self.run_button('team_test_capture_btn')
        self.app._save_monitor_config.assert_called_once_with()
        self.errors.assert_not_called()

    def test_next_row_before_first_row_reports_recoverable_error_and_unlocks(self):
        self.run_button('team_test_scroll_btn')
        self.errors.assert_called_once()
        self.app.adb.swipe.assert_not_called()

    def test_reset_and_configuration_navigation_buttons_work_without_game_input(self):
        self.run_button('team_test_latest_btn')
        self.run_button('team_test_reset_btn')
        self.assertEqual(self.app._team_test_seq_rows, [])
        self.assertEqual(self.app.team_test_tree.get_children(), ())
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        for button in descendants(self.app.tab_team_test):
            if isinstance(button, ttk.Button):
                self.assertNotEqual(button.cget('text'), '保存找顶部参数')
                if button.cget('text') in ('保存距离参数', '去第9页设置页面拖动起点', '28. 等待时间与校验次数'):
                    button.invoke()
        self.app._save_monitor_config.assert_called_once_with()
        self.app._select_tab.assert_any_call('click_settings')
        self.app._select_tab.assert_any_call('timing_settings')
        self.app.adb.swipe.assert_not_called()


if __name__ == '__main__':
    unittest.main()
