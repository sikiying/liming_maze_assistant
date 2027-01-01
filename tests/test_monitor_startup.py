"""Monitor start/stop/close recovery, using fake threads and ADB only."""
from types import MethodType, SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App


class DeferredThread:
    def __init__(self, *, target, args=(), **kwargs):
        self.target, self.args = target, args
        self.alive = False
        self.hold_join = False

    def start(self):
        self.alive = True

    def is_alive(self):
        return self.alive

    def join(self, **kwargs):
        if not self.hold_join:
            self.alive = False

    def run(self):
        try:
            self.target(*self.args)
        finally:
            self.alive = False


class MonitorStartupTests(unittest.TestCase):
    def app(self):
        server = SimpleNamespace(id='cn-bilibili', label='test', package='test.game', channel=False)
        app = SimpleNamespace(
            monitor_thread=None, stop_event=threading.Event(), download_stop_event=threading.Event(),
            cfg=SimpleNamespace(data={'monitor': {}, 'autopcr': {}}, save=Mock()),
            engine=Mock(current_api_event_id='', api_marked_role_names=set(), api_marked_role_ids=set()),
            serial_var=SimpleNamespace(get=lambda: 'offline'),
            _labyrinth_proxy=object(),
            _auto_input_lock=threading.RLock(), _recognition_pause_generation=0,
            _recognition_paused=False, _monitor_liming_main_seen=True,
            _startup_game_restart_done=True, _startup_recovery_generation=0,
            _autopcr_recovery_phase='none', _game_server_for_run=lambda: server,
            adb=SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0, stdout='', stderr=''))),
            capture=Mock(),
            _save_monitor_config=lambda: 1, _auto_click_retry_seconds=lambda: .5,
        )
        for name in ('log', 'after', '_queue_operation_status', '_queue_log_line', '_queue_result',
                     '_queue_stop_cleanup_done', '_start_labyrinth_proxy', '_stop_labyrinth_proxy',
                     '_update_recognition_pause_button_text',
                     '_reset_auto_team_session', '_reset_team_frame_stability', '_reset_auto_action_guard',
                     '_check_labyrinth_proxy_health', '_note_capture_geometry', '_apply_auto_action_guard',
                     '_apply_auto_click_retry_guard', '_auto_control', 'save_attr_weights_silent',
                     'save_profession_rules', 'destroy'):
            setattr(app, name, Mock())
        for name in ('start_monitor', 'stop_monitor', '_stop_monitor_cleanup_worker', '_resume_start_after_stop_cleanup',
                     '_arm_monitor_startup_recovery', '_cancel_monitor_startup_recovery',
                     '_ensure_monitor_startup_restart', '_confirm_startup_liming_main',
                     '_stop_startup_click_spam', '_start_startup_click_spam', '_recognition_frame_current',
                     '_startup_recovery_taps_allowed'):
            setattr(app, name, MethodType(getattr(App, name), app))
        app.engine.detect_startup_notice.return_value = (False, '')
        def restarted(_):
            app._startup_game_restart_done = True
        app._request_game_restart_on_monitor_start = Mock(side_effect=restarted)
        app._monitor_worker = Mock()
        self.enterContext(patch('liming_maze_assistant.configured_game_server', return_value=server))
        self.enterContext(patch('liming_maze_assistant.require_installed_client', return_value='test.game'))
        self.enterContext(patch('liming_maze_assistant.threading.Thread', DeferredThread))
        return app

    def test_every_start_requires_new_restart_even_if_previous_main_was_seen(self):
        app = self.app()
        for _ in range(2):
            app.start_monitor()
            self.assertTrue(app._monitor_startup_required)
            self.assertFalse(app._monitor_liming_main_seen)
            self.assertFalse(app._startup_game_restart_done)
            self.assertEqual(app._ensure_monitor_startup_restart('offline'), (False, ''))
            app._ensure_monitor_startup_restart('offline')
            app._monitor_liming_main_seen = True
            app.stop_monitor()
            self.assertFalse(app._monitor_liming_main_seen)
            app._stop_cleanup_thread.run()
        self.assertEqual(app._request_game_restart_on_monitor_start.call_count, 2)

    def test_start_while_running_queues_fresh_start_after_cleanup(self):
        app = self.app()
        app.start_monitor()
        first = app.monitor_thread
        app.start_monitor()
        self.assertTrue(app.stop_event.is_set())
        self.assertTrue(app._start_after_stop_cleanup)
        app._stop_cleanup_thread.run()
        app._resume_start_after_stop_cleanup()
        self.assertIsNot(app.monitor_thread, first)
        self.assertFalse(app.stop_event.is_set())
        self.assertTrue(app._startup_restart_pending)

    def test_fast_stop_start_waits_for_old_restart_thread(self):
        app = self.app()
        app.start_monitor()
        previous = DeferredThread(target=lambda: None)
        previous.start()
        previous.hold_join = True
        app._startup_game_restart_thread = previous
        app.stop_monitor()
        app.start_monitor()
        self.assertTrue(app._start_after_stop_cleanup)
        app._stop_cleanup_thread.run()
        app._resume_start_after_stop_cleanup()
        self.assertTrue(app.stop_event.is_set())
        previous.alive = False
        app._resume_start_after_stop_cleanup()
        self.assertFalse(app.stop_event.is_set())
        self.assertTrue(app._startup_restart_pending)
        app._ensure_monitor_startup_restart('offline')
        app._request_game_restart_on_monitor_start.assert_called_once_with('offline')

    def test_old_navigation_phase_cannot_skip_menu_recovery(self):
        app = self.app()
        app._autopcr_recovery_phase = 'wait_liming_main'
        app.start_monitor()
        self.assertEqual(app._autopcr_recovery_phase, 'none')
        self.assertTrue(app._monitor_startup_required)
        self.assertFalse(app._monitor_liming_main_seen)

    def test_fast_restart_waits_for_previous_route_verification_worker(self):
        app = self.app()
        app.start_monitor()
        previous = DeferredThread(target=lambda: None)
        previous.start()
        previous.hold_join = True
        app._auto_route_runtime_thread = previous
        app.stop_monitor()
        app.start_monitor()
        app._stop_cleanup_thread.run()
        app._resume_start_after_stop_cleanup()
        self.assertTrue(app.stop_event.is_set())
        self.assertTrue(app._start_after_stop_cleanup)
        previous.alive = False
        app._resume_start_after_stop_cleanup()
        self.assertFalse(app.stop_event.is_set())
        self.assertTrue(app._startup_restart_pending)

    def test_unknown_submission_and_limit_keep_their_outcome_but_still_restart(self):
        for phase in ('handoff_error', 'reroll_limit'):
            with self.subTest(phase=phase):
                app = self.app()
                app._autopcr_recovery_phase = phase
                app._autopcr_reroll_handled = True
                app.start_monitor()
                app._ensure_monitor_startup_restart('offline')
                self.assertEqual(app._autopcr_recovery_phase, phase)
                self.assertTrue(app._autopcr_reroll_handled)
                app._request_game_restart_on_monitor_start.assert_called_once()

    def test_inflight_reroll_defers_restart_without_losing_it(self):
        app = self.app()
        app._arm_monitor_startup_recovery()
        app._autopcr_reroll_in_progress = True
        self.assertTrue(app._ensure_monitor_startup_restart('offline')[0])
        self.assertTrue(app._startup_restart_pending)
        app._request_game_restart_on_monitor_start.assert_not_called()
        app._autopcr_reroll_in_progress = False
        app._ensure_monitor_startup_restart('offline')
        app._request_game_restart_on_monitor_start.assert_called_once()

    def test_old_restart_cannot_launch_or_overwrite_new_session_after_stop(self):
        app = self.app()
        app._arm_monitor_startup_recovery()
        App._request_game_restart_on_monitor_start(app, 'offline')
        old = app._startup_game_restart_thread
        app.stop_event.set()
        app._cancel_monitor_startup_recovery()
        app.stop_event.clear()
        app._arm_monitor_startup_recovery()
        old.run()
        app.adb.run.assert_not_called()
        self.assertTrue(app._startup_restart_pending)
        self.assertFalse(app._startup_game_restart_done)

    def test_stop_during_force_stop_prevents_old_launch_even_after_event_clears(self):
        app = self.app()
        app._arm_monitor_startup_recovery()
        def stop_and_rearm(*args, **kwargs):
            app.stop_event.set()
            app._cancel_monitor_startup_recovery()
            app.stop_event.clear()
            app._arm_monitor_startup_recovery()
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        app.adb.run.side_effect = stop_and_rearm
        App._request_game_restart_on_monitor_start(app, 'offline')
        app._startup_game_restart_thread.run()
        app.adb.run.assert_called_once()
        self.assertIn('force-stop', app.adb.run.call_args.args[0])
        self.assertFalse(app._startup_game_restart_done)
        self.assertTrue(app._startup_restart_pending)

    def test_three_consecutive_main_frames_required_on_every_run(self):
        app = self.app()
        app._arm_monitor_startup_recovery()
        app._startup_click_spam_active = True
        app.engine.detect_limimg_main_screen.side_effect = [(True, .9, 'main'), (False, 0, 'loading')] + [(True, .9, 'main')] * 3
        results = [app._confirm_startup_liming_main(None)[0] for _ in range(5)]
        self.assertEqual(results, [False, False, False, False, True])
        self.assertFalse(app._startup_click_spam_active)
        app._arm_monitor_startup_recovery()
        app.engine.detect_limimg_main_screen.side_effect = None
        app.engine.detect_limimg_main_screen.return_value = (True, .9, 'main')
        self.assertFalse(app._confirm_startup_liming_main(None)[0])
        self.assertEqual(app._startup_recovery_stage, 'confirm_liming')

    def test_pause_invalidates_scheduled_startup_taps_and_preserves_navigation_stage(self):
        app = self.app()
        app._monitor_liming_main_seen = False
        app._base_to_device = lambda frame, x, y: (x, y)
        app._configured_click_point = lambda _: (469, 460)
        app._autopcr_recovery_interval_seconds = lambda: .18
        app._send_automatic_input = Mock(return_value=True)
        app._start_startup_click_spam('offline', None)
        delayed = app._startup_click_spam_thread
        app._startup_recovery_stage = 'enter_liming'
        App.toggle_recognition_pause(app)
        App.toggle_recognition_pause(app)
        delayed.run()
        app._start_startup_click_spam('offline', None)
        app._send_automatic_input.assert_not_called()
        self.assertEqual(app._startup_recovery_stage, 'enter_liming')
        app._request_game_restart_on_monitor_start.assert_not_called()

    def test_temporary_pause_does_not_consume_handoff_deadline(self):
        app = self.app()
        app._autopcr_recovery_phase = 'await_resume'
        app._native_handoff_started_at = 100
        app._native_handoff_resume_retry_count = 1
        with patch('liming_maze_assistant.time.monotonic', return_value=110):
            App.toggle_recognition_pause(app)
        with patch('liming_maze_assistant.time.monotonic', return_value=510):
            App.toggle_recognition_pause(app)
        self.assertEqual(app._native_handoff_started_at, 500)
        self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
        self.assertEqual(app._native_handoff_resume_retry_count, 1)

    def test_worker_does_not_publish_startup_action_from_frame_invalidated_by_pause(self):
        app = self.app()
        app._monitor_liming_main_seen = False
        app.capture.screenshot.return_value = (np.zeros((469, 833, 3), np.uint8), 'mock')
        def pause_while_analyzing(*_):
            App.toggle_recognition_pause(app)
            app.stop_event.set()
            return {'state': 'adventure_main', 'operation': 'stale action'}
        app._startup_navigation_result = Mock(side_effect=pause_while_analyzing)
        App._monitor_worker(app, 'offline', 1)
        app._queue_result.assert_not_called()
        app._auto_control.assert_not_called()

    def test_restart_failure_blocks_capture_and_page_actions(self):
        app = self.app()
        app._arm_monitor_startup_recovery()
        def failure(_):
            app._startup_game_restart_error = 'launch failed'
        app._request_game_restart_on_monitor_start.side_effect = failure
        app.stop_event.wait = lambda _: (app.stop_event.set() or True)
        App._monitor_worker(app, 'offline', 1)
        app.capture.screenshot.assert_not_called()
        app._auto_control.assert_not_called()
        self.assertFalse(app._monitor_liming_main_seen)

    def test_worker_protects_all_three_frames_despite_stale_handoff_error(self):
        app = self.app()
        app._arm_monitor_startup_recovery()
        app._autopcr_recovery_phase = 'handoff_error'
        app._handle_autopcr_recovery = Mock(side_effect=AssertionError('Cannot bypass startup'))
        app._startup_navigation_result = Mock(return_value=None)
        app.engine.detect_limimg_main_screen.return_value = (True, .9, 'main')
        app.engine.detect_shop_purchase_confirm.return_value = {}
        frame = np.zeros((469, 833, 3), np.uint8)
        app.capture.screenshot.return_value = (frame, 'mock')
        app.stop_event.wait = lambda _: app.stop_event.is_set()
        def analyze(*args, **kwargs):
            app.stop_event.set()
            return {'state': 'liming_main'}, False
        app._analyze_with_team_stability = Mock(side_effect=analyze)
        App._monitor_worker(app, 'offline', 1)
        self.assertEqual(app.capture.screenshot.call_count, 3)
        self.assertEqual(app._queue_result.call_count, 2)
        app._analyze_with_team_stability.assert_called_once()
        self.assertTrue(app._monitor_liming_main_seen)
        self.assertFalse(app._monitor_startup_required)
        self.assertEqual(app._autopcr_recovery_phase, 'handoff_error')

    def test_close_cancels_old_recovery_and_fresh_app_starts_from_restart(self):
        app = self.app()
        app.start_monitor()
        App.on_close(app)
        self.assertTrue(app.stop_event.is_set())
        self.assertFalse(app._monitor_liming_main_seen)
        app.destroy.assert_not_called()
        app.engine._lanly_planner = None
        app._exit_cleanup_thread.run()
        App._poll_exit_cleanup(app)
        app.destroy.assert_called_once()
        fresh = self.app()
        fresh.start_monitor()
        fresh._ensure_monitor_startup_restart('offline')
        fresh._request_game_restart_on_monitor_start.assert_called_once()
        self.assertFalse(fresh._monitor_liming_main_seen)

    def test_startup_login_error_keeps_selected_map_handoff_and_reaches_main(self):
        app = self.app()
        app._arm_monitor_startup_recovery()
        app._autopcr_recovery_phase = 'await_resume'
        app._startup_navigation_result = Mock(return_value=None)
        app.engine.detect_limimg_main_screen.side_effect = [(False, 0, '6002')] + [(True, .9, 'main')] * 3
        app.engine.detect_shop_purchase_confirm.side_effect = [
            {'autopcr_error': True, 'confirm_center': (416, 322)}, {}, {},
        ]
        app._start_startup_click_spam = Mock()
        app._auto_tap_base = Mock()
        app.capture.screenshot.return_value = (np.zeros((469, 833, 3), np.uint8), 'mock')
        app.stop_event.wait = lambda _: app.stop_event.is_set()
        def analyze(*args, **kwargs):
            app.stop_event.set()
            return {'state': 'liming_main'}, False
        app._analyze_with_team_stability = Mock(side_effect=analyze)
        App._monitor_worker(app, 'offline', 1)
        self.assertEqual(app.capture.screenshot.call_count, 4)
        app._auto_tap_base.assert_called_once()
        self.assertEqual(app._autopcr_recovery_phase, 'restarting_game')
        self.assertTrue(app._monitor_liming_main_seen)
        self.assertFalse(app._monitor_startup_required)



    def test_post_reroll_notice_then_adventure_reaches_main_even_after_three_minutes(self):
        app = self.app()
        app._monitor_liming_main_seen = False
        app._autopcr_recovery_phase = 'login_navigation'
        app._native_handoff_started_at = 1
        app._auto_ready = lambda: True
        app._configured_click_point = lambda key: {
            'home_adventure_tab': (467, 448), 'adventure_liming_icon': (755, 346),
            'autopcr_return_title': (431, 436)}[key]
        app._base_to_device = lambda frame, x, y: (x, y)
        app._autopcr_recovery_interval_seconds = lambda: .18
        app._auto_tap_base = Mock()
        app._send_automatic_input = Mock()
        for name in ('_startup_navigation_result', '_auto_home_to_adventure', '_handle_autopcr_recovery'):
            setattr(app, name, MethodType(getattr(App, name), app))
        app.engine.detect_game_home.side_effect = [(value, 'home') for value in (True, False, True, True, False, False, False, False)]
        app.engine.detect_adventure_main.side_effect = [(value, 'adventure') for value in (False, True, False, False, False)]
        app.engine.detect_limimg_main_screen.side_effect = [(False, 0, 'notice')] + [(True, .9, 'main')] * 3
        app.engine.detect_shop_purchase_confirm.return_value = {}
        app.capture.screenshot.return_value = (np.zeros((469, 833, 3), np.uint8), 'mock')
        app.stop_event.wait = lambda _: app.stop_event.is_set()
        def analyze(*args, **kwargs):
            app.stop_event.set()
            return {'state': 'liming_main'}, False
        app._analyze_with_team_stability = Mock(side_effect=analyze)
        with patch('liming_maze_assistant.time.monotonic', return_value=400):
            App._monitor_worker(app, 'offline', 1)
        self.assertEqual(app.capture.screenshot.call_count, 8)
        self.assertEqual([call.args[2:4] for call in app._auto_tap_base.call_args_list], [(467, 448), (755, 346)])
        self.assertEqual(app._autopcr_recovery_phase, 'login_navigation')
        self.assertTrue(app._monitor_liming_main_seen)
        self.assertIn('通知或未知页面继续点击', app._queue_result.call_args_list[1].args[1]['operation'])
        # A delayed worker from the notice may not tap after main confirmation.
        app._startup_click_spam_thread.run()
        app._send_automatic_input.assert_not_called()


if __name__ == '__main__':
    unittest.main()
