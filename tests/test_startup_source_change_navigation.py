"""Replay real Adventure frames with the input gate that blocked startup."""
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App
import tests.test_home_navigation as navigation_harness


class StartupSourceChangeNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        navigation_harness.HomeNavigationTests.setUpClass()
        cls.adventure = navigation_harness.HomeNavigationTests.bright_adventure

    def setUp(self):
        fixture = navigation_harness.HomeNavigationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.app, self.engine = fixture.app, fixture.engine
        self.app.adb = SimpleNamespace(tap=Mock())
        self.app._active_serial = 'offline'
        self.app._auto_last_action_at = 0
        self.app._auto_retry_preserve_team = True
        self.app._auto_ex_direct_start_without_counter = True
        self.app._team_source_change_pending = False
        self.app._startup_adventure_click_attempts = 0
        self.app._startup_adventure_last_click_at = 0
        self.engine._lanly_planner = Mock()
        for name in ('_auto_tap_base', '_send_automatic_input', '_auto_ready'):
            setattr(self.app, name, MethodType(getattr(App, name), self.app))

    def source_changed(self):
        App._on_team_decision_source_changed(self.app, 'lanly109', 'lanly109')
        self.assertTrue(self.app._team_source_change_pending)

    def navigate(self, frame=None, *, at=100, serial='offline', generation=0):
        with patch('liming_maze_assistant.time.monotonic', return_value=at):
            return self.app._startup_navigation_result(
                serial, self.adventure if frame is None else frame, generation)

    def test_reported_adventure_unknown_sequence_consumes_pending_and_taps_real_entrance(self):
        self.source_changed()
        blank = np.zeros_like(self.adventure)
        observed = []
        with patch.object(self.engine, '_ocr_recovery_roi', return_value=''):
            for index, frame in enumerate((self.adventure, blank, self.adventure, blank, self.adventure)):
                result = self.navigate(frame, at=100 + index*2)
                observed.append(result['state'] if result else 'unknown')
        self.assertEqual(observed, ['adventure_main','unknown','adventure_main','unknown','adventure_main'])
        self.assertFalse(self.app._team_source_change_pending)
        self.assertEqual(self.app._startup_adventure_click_attempts, 3)
        self.assertEqual(self.app.adb.tap.call_count, 3)
        self.assertTrue(all(call.args == ('offline',755,346) for call in self.app.adb.tap.call_args_list))
        self.app._reset_auto_team_session.assert_called_once()
        self.assertFalse(self.app._auto_retry_preserve_team)
        self.assertFalse(self.app._auto_ex_direct_start_without_counter)
        self.assertTrue(self.app._auto_team_force_reteam)

    def test_pause_stop_old_generation_and_foreign_device_never_acknowledge_or_click(self):
        for condition in ('pause','stop','generation','serial'):
            with self.subTest(condition=condition):
                self.app._recognition_paused = condition == 'pause'
                self.app.stop_event.clear()
                if condition == 'stop':
                    self.app.stop_event.set()
                self.app._recognition_pause_generation = 1 if condition == 'generation' else 0
                self.app._team_source_change_pending = True
                result = self.navigate(serial='other-device' if condition == 'serial' else 'offline')
                self.assertIsNone(result)
                self.assertTrue(self.app._team_source_change_pending)
                self.assertEqual(self.app._startup_adventure_click_attempts, 0)
        self.app.adb.tap.assert_not_called()
        self.app._reset_auto_team_session.assert_not_called()

    def test_pause_during_anchor_detection_still_blocks_the_final_input(self):
        self.source_changed()
        detector = self.engine.detect_adventure_main
        def pause_after_detection(*args, **kwargs):
            answer = detector(*args, **kwargs)
            self.app._recognition_paused = True
            self.app._recognition_pause_generation += 1
            return answer
        with patch.object(self.engine, 'detect_adventure_main', side_effect=pause_after_detection):
            self.assertIsNone(self.navigate())
        self.app.adb.tap.assert_not_called()
        self.assertEqual(self.app._startup_adventure_click_attempts, 0)

    def test_source_change_during_detection_blocks_that_frame_then_next_frame_resets(self):
        detector = self.engine.detect_adventure_main
        def change_after_detection(*args, **kwargs):
            answer = detector(*args, **kwargs)
            self.source_changed()
            return answer
        with patch.object(self.engine, 'detect_adventure_main', side_effect=change_after_detection):
            self.navigate()
        self.app.adb.tap.assert_not_called()
        self.assertTrue(self.app._team_source_change_pending)
        self.assertEqual(self.app._startup_adventure_click_attempts, 0)
        self.navigate(at=102)
        self.app.adb.tap.assert_called_once_with('offline',755,346)
        self.assertFalse(self.app._team_source_change_pending)

    def test_proxy_cleanup_block_does_not_consume_entrance_attempts(self):
        self.source_changed()
        self.app._proxy_cleanup_active = True
        for index in range(3):
            self.navigate(at=100+index*2)
        self.app.adb.tap.assert_not_called()
        self.assertEqual(self.app._startup_adventure_click_attempts, 0)
        self.app._proxy_cleanup_active = False
        self.navigate(at=108)
        self.app.adb.tap.assert_called_once_with('offline',755,346)

    def test_ten_accepted_entrance_taps_bound_retries_without_releasing_startup_protection(self):
        self.source_changed()
        for index in range(13):
            result = self.navigate(at=100+index*2)
        self.assertEqual(self.app.adb.tap.call_count, 10)
        self.assertEqual(self.app._startup_adventure_click_attempts, 10)
        self.assertIn('停止重复点击', result['operation'])
        self.assertEqual(self.app._startup_recovery_stage, 'enter_liming')
        self.assertFalse(self.app._startup_recovery_taps_allowed())

    def test_failed_reset_keeps_input_gate_closed(self):
        self.source_changed()
        self.app._reset_auto_team_session.side_effect = RuntimeError('synthetic reset failure')
        with self.assertRaisesRegex(RuntimeError, 'synthetic reset failure'):
            self.navigate()
        self.assertTrue(self.app._team_source_change_pending)
        self.app.adb.tap.assert_not_called()

    def test_reroll_menu_navigation_advances_only_after_an_accepted_input(self):
        self.app._autopcr_recovery_phase = 'click_adventure'
        self.app._autopcr_adventure_click_attempts = 0
        self.app._proxy_cleanup_active = True
        handled, message = App._handle_autopcr_recovery(
            self.app, 'offline', self.adventure, {'state':'adventure_main'})
        self.assertTrue(handled)
        self.assertIn('尚未发送', message)
        self.assertEqual(self.app._autopcr_recovery_phase, 'click_adventure')
        self.assertEqual(self.app._autopcr_adventure_click_attempts, 0)
        self.app.adb.tap.assert_not_called()
        self.app._proxy_cleanup_active = False
        App._handle_autopcr_recovery(self.app, 'offline', self.adventure, {'state':'adventure_main'})
        self.assertEqual(self.app._autopcr_recovery_phase, 'wait_liming_main')
        self.assertEqual(self.app._autopcr_adventure_click_attempts, 1)
        self.app.adb.tap.assert_called_once_with('offline',755,346)
        self.app._proxy_cleanup_active = True
        App._handle_autopcr_recovery(self.app, 'offline', self.adventure, {'state':'adventure_main'})
        self.assertEqual(self.app._autopcr_adventure_click_attempts, 1)

    def test_reroll_menu_retries_are_bounded_and_can_still_confirm_arrival(self):
        self.app._autopcr_recovery_phase = 'wait_liming_main'
        self.app._autopcr_adventure_click_attempts = 10
        handled, message = App._handle_autopcr_recovery(
            self.app, 'offline', self.adventure, {'state':'adventure_main'})
        self.assertTrue(handled)
        self.assertIn('停止重复点击', message)
        self.app.adb.tap.assert_not_called()
        self.app._queue_operation_status = Mock()
        self.assertEqual(App._handle_autopcr_recovery(
            self.app, 'offline', self.adventure, {'state':'liming_main'}), (False,None))
        self.assertEqual(self.app._autopcr_recovery_phase, 'none')

    def test_regular_team_controller_still_reconfirms_after_the_shared_reset(self):
        self.source_changed()
        result = {'state':'team_setup'}
        self.assertIsNone(App._auto_control(self.app, 'offline', self.adventure, result))
        self.assertIn('重新确认', result['operation'])
        self.assertFalse(self.app._team_source_change_pending)
        self.app._reset_auto_team_session.assert_called_once()
        self.app.adb.tap.assert_not_called()


if __name__ == '__main__':
    unittest.main()
