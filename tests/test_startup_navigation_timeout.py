"""Offline coverage of the protected Home -> Adventure -> Liming transition."""
import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App
from tests import test_monitor_startup as harness


class StartupNavigationTimeoutTests(unittest.TestCase):
    def setUp(self):
        base = harness.MonitorStartupTests()
        self.addCleanup(base.doCleanups)
        app = self.app = base.app()
        app.cfg.data['autopcr'] = dict(account_alias='fixture', native_server_id='cn-bilibili')
        app.cfg.data['monitor']['auto_login_enabled'] = True
        app.cfg.data['route_plan'] = {'text': 'selected route'}
        app.cfg.device_serial = app._active_serial = app._autopcr_handoff_serial = 'offline'
        app._monitor_game_server_id = app._autopcr_handoff_game_server_id = 'cn-bilibili'
        app._autopcr_handoff_account_alias = 'fixture'
        app._autopcr_recovery_phase = 'login_navigation'
        app._native_handoff_resume_retry_count = 1
        app._autopcr_reroll_handled = app._autopcr_reroll_done = True
        app._monitor_liming_main_seen = False
        app._startup_recovery_stage = 'enter_adventure'
        app._home_nav_click_attempts = 2
        app._startup_liming_confirm_hits = 0
        app._start_autopcr_reroll = Mock(side_effect=AssertionError('Must retain selected opening'))
        app._auto_ready = lambda: True
        app._configured_click_point = lambda key: {'home_adventure_tab': (467, 448),
                                                    'adventure_liming_icon': (755, 346)}[key]
        app._auto_tap_base = Mock()
        app._send_automatic_input = Mock()
        app.engine._battle_end_dialog_safety.return_value = {}
        app.engine.detect_shop_purchase_confirm.return_value = {}
        for method in ('_handle_autopcr_recovery', '_startup_navigation_result', '_auto_home_to_adventure'):
            setattr(app, method, MethodType(getattr(App, method), app))
        self.evidence = self.enterContext(patch.object(App, '_record_stall_evidence'))
        self.clock = self.enterContext(patch('liming_maze_assistant.time.monotonic', return_value=0))
        self.frame = np.zeros((469, 833, 3), np.uint8)

    def observe(self, *times):
        for now in times:
            self.clock.return_value = now
            result = {'state': 'unknown'}
            App._recover_stalled_startup(self.app, 'offline', self.frame, result,
                                         self.app._recognition_pause_generation)
        return result

    def test_restarts_once_without_consuming_the_separate_resume_retry(self):
        app = self.app
        self.assertFalse(App._restart_stalled_game_session(app, 'offline', 'ordinary navigation'))
        self.observe(*range(0, 90, 10))
        self.evidence.assert_not_called()
        self.observe(90)
        self.assertTrue(app._startup_restart_pending)
        self.assertFalse(app._recognition_frame_current(0))
        self.assertEqual(self.evidence.call_args.args[3]['state'], 'startup_navigation')
        self.assertEqual(self.evidence.call_args.args[3]['startup_stage'], 'enter_adventure')
        self.assertEqual(app._ensure_monitor_startup_restart('offline'), (False, ''))
        self.assertEqual(app._autopcr_recovery_phase, 'restarting_game')
        app._startup_recovery_stage = 'enter_liming'
        result = self.observe(*range(100, 251, 10))
        self.assertIn('已重启过一次', result['operation'])
        self.assertTrue(result['needs_attention'])
        self.assertEqual(self.evidence.call_count, 2)
        self.assertFalse(app._startup_restart_pending)
        app._request_game_restart_on_monitor_start.assert_called_once_with('offline')
        app._start_autopcr_reroll.assert_not_called()
        self.assertEqual(app._native_handoff_resume_retry_count, 1)
        self.assertTrue(app._autopcr_reroll_handled and app._autopcr_reroll_done)
        app.cfg.save.assert_not_called()

    def test_worker_restarts_protected_game_then_requires_three_main_frames_and_matching_resume(self):
        app = self.app
        pages = iter(['unknown'] * 10 + ['home', 'home', 'adventure', 'main', 'main', 'main'])
        def capture(_):
            self.clock.return_value += 10
            page = next(pages, None)
            if page is None:
                app.stop_event.set()
            app.engine.detect_game_home.return_value = page == 'home', 'home'
            app.engine.detect_adventure_main.return_value = page == 'adventure', 'adventure'
            app.engine.detect_limimg_main_screen.return_value = page == 'main', .9, 'main'
            return self.frame.copy(), 'mock'
        app.capture.screenshot.side_effect = capture
        app.stop_event.wait = lambda _: app.stop_event.is_set()
        def released(*args, **kwargs):
            app.stop_event.set()
            return {'state': 'liming_main'}, False
        app._analyze_with_team_stability = Mock(side_effect=released)
        App._monitor_worker(app, 'offline', 1)
        app._request_game_restart_on_monitor_start.assert_called_once_with('offline')
        app._analyze_with_team_stability.assert_called_once()
        self.assertEqual(app.capture.screenshot.call_count, 16)
        self.assertEqual([c.args[2:4] for c in app._auto_tap_base.call_args_list], [(467, 448), (755, 346)])
        app._send_automatic_input.assert_not_called()
        self.assertTrue(app._monitor_liming_main_seen)
        self.assertFalse(app._startup_navigation_retried)
        self.assertIsNone(app._startup_navigation_watch)
        app.stop_event.clear()
        app._get_route_progress_provider = lambda serial: SimpleNamespace(file_path='fixture')
        self.assertTrue(app._handle_autopcr_recovery('offline', None, {})[0])
        self.assertEqual(app._autopcr_recovery_phase, 'login_navigation')
        with patch('liming_maze_assistant.confirm_handoff', side_effect=[(False, 'pending'), (True, 'matched')]) as check:
            self.assertTrue(app._handle_autopcr_recovery('offline', None, {'state': 'unknown'})[0])
            self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
            self.assertFalse(app._handle_autopcr_recovery('offline', None, {'state': 'route_map'})[0])
            check.assert_called_with('fixture', 'selected route', None)
        self.assertEqual(app._autopcr_recovery_phase, 'none')
        app._start_autopcr_reroll.assert_not_called()

    def test_progress_pause_and_capture_gaps_require_a_fresh_observation_period(self):
        app = self.app
        app._autopcr_recovery_phase = 'none'
        self.observe(*range(0, 81, 10))
        app._startup_recovery_stage = 'confirm_liming'
        self.observe(*range(90, 171, 10))
        App.toggle_recognition_pause(app)
        App.toggle_recognition_pause(app)
        self.observe(*range(180, 261, 10))
        self.observe(*range(1200, 1281, 10))
        self.evidence.assert_not_called()
        self.observe(1290)
        self.assertEqual(self.evidence.call_args.args[3]['startup_stage'], 'confirm_liming')
        self.assertTrue(app._startup_restart_pending)
        self.assertEqual(app._autopcr_recovery_phase, 'none')

    def test_protected_contexts_never_capture_or_restart(self):
        app = self.app
        for field, value in (
            ('_recognition_paused', True), ('_monitor_transport_blocked', True),
            ('_auto_end_dialog_input_blocked', True), ('_ticket_stop_pending', True),
            ('_auto_battle_running_lock', True), ('_score_retreat_context', {'pending': True}),
            ('_autopcr_reroll_in_progress', True), ('_autopcr_reroll_result_pending', True),
            ('_autopcr_recovery_phase', 'await_resume'), ('_autopcr_recovery_phase', 'handoff_error'),
            ('_startup_recovery_stage', '4399_consent'), ('_startup_recovery_stage', 'notice'),
            ('_autopcr_handoff_account_alias', 'other'), ('_autopcr_handoff_serial', 'other'),
            ('_autopcr_handoff_game_server_id', 'cn-4399'), ('_active_serial', 'other'),
        ):
            with self.subTest(field=field, value=value), patch.object(app, field, value, create=True):
                self.observe(*range(0, 201, 10))
                self.assertIsNone(app._startup_navigation_watch)
        self.evidence.assert_not_called()
        self.assertFalse(getattr(app, '_startup_restart_pending', False))

    def test_login_unknown_and_unconfirmed_main_do_not_capture_or_restart(self):
        self.app._home_nav_click_attempts = 0
        for stage in ('login', 'confirm_liming'):
            self.app._startup_recovery_stage = stage
            result = self.observe(*range(0, 201, 10))
            self.assertIn('登录或验证', result['operation'])
        self.evidence.assert_not_called()
        self.assertFalse(getattr(self.app, '_startup_restart_pending', False))

    def test_moving_frames_and_manual_login_do_not_restart(self):
        for now in range(0, 121, 10):
            self.frame.fill(now)
            self.observe(now)
        self.evidence.assert_not_called()
        self.app.cfg.data['monitor']['auto_login_enabled'] = False
        result = self.observe(*range(130, 231, 10))
        self.assertIn('请手动', result['operation'])
        self.evidence.assert_called_once()
        self.assertFalse(getattr(self.app, '_startup_restart_pending', False))

    def test_pause_while_saving_evidence_cancels_the_restart(self):
        self.evidence.side_effect = lambda *args: App.toggle_recognition_pause(self.app)
        self.observe(*range(0, 91, 10))
        self.evidence.assert_called_once()
        self.assertTrue(self.app._recognition_paused)
        self.assertFalse(getattr(self.app, '_startup_restart_pending', False))
        self.assertFalse(getattr(self.app, '_startup_navigation_retried', False))

    def test_account_change_during_evidence_capture_cannot_restart_another_account(self):
        self.evidence.side_effect = lambda *args: self.app.cfg.data['autopcr'].update(account_alias='other')
        self.observe(*range(0, 91, 10))
        self.evidence.assert_called_once()
        self.assertFalse(getattr(self.app, '_startup_restart_pending', False))

    def test_exhausted_menu_recovers_without_an_eleventh_click(self):
        app = self.app
        app._startup_adventure_click_attempts = 10
        app.engine.detect_game_home.return_value = False, ''
        app.engine.detect_adventure_main.return_value = True, 'menu'
        def capture(_):
            self.clock.return_value += 10
            if self.clock.return_value >= 110:
                app.stop_event.set()
            return self.frame.copy(), 'mock'
        app.capture.screenshot.side_effect = capture
        app.stop_event.wait = lambda _: app.stop_event.is_set()
        with patch.object(App, '_restart_stalled_game_session', return_value=True) as restart:
            App._monitor_worker(app, 'offline', 1)
        self.evidence.assert_called_once()
        restart.assert_called_once()
        app._auto_tap_base.assert_not_called()

    def test_worker_suspends_clock_during_dialog_and_never_restores_blind_taps(self):
        app = self.app
        app.engine.detect_game_home.return_value = False, ''
        app.engine.detect_adventure_main.return_value = False, ''
        app.engine.detect_limimg_main_screen.return_value = False, .352, 'loading'
        def capture(_):
            self.clock.return_value += 10
            now = self.clock.return_value
            if now >= 230:
                app.stop_event.set()
            app.engine.detect_shop_purchase_confirm.return_value = {'centered_dialog_present': 90 <= now <= 140}
            return self.frame.copy(), 'mock'
        app.capture.screenshot.side_effect = capture
        app.stop_event.wait = lambda _: app.stop_event.is_set()
        App._monitor_worker(app, 'offline', 1)
        self.assertEqual(app._startup_navigation_watch['since'], 150)
        self.evidence.assert_not_called()
        app._request_game_restart_on_monitor_start.assert_not_called()
        app._send_automatic_input.assert_not_called()
        app._auto_tap_base.assert_not_called()
