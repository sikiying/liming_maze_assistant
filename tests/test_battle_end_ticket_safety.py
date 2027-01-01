"""Only an explicit ticket refund may finish a retreat; paid exits never dispatch input."""
from pathlib import Path
from types import MethodType
import threading
import time
import unittest
from unittest.mock import Mock, patch

import cv2

import tests.test_battle_retreat_flow as harness
import tests.test_monitor_startup as startup_harness
from liming_maze_assistant import App, cv_imread_unicode, normalize_frame


class BattleEndTicketSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.BattleRetreatFlowTests.setUpClass()
        fixtures = Path(__file__).parent / 'fixtures'
        cls.refund = cv_imread_unicode(fixtures / 'battle_end_refund_map.png')
        cls.paid_exit = cv_imread_unicode(fixtures / 'battle_end_reward_exit_map.png')

    def setUp(self):
        self.base = harness.BattleRetreatFlowTests()
        self.base.setUp()
        self.app, self.engine = self.base.app, self.base.engine
        self.enterContext(patch.dict(self.engine.cfg.data['monitor'], use_ocr=False))

    def drive(self, frame):
        for _ in range(6):
            result = self.engine.analyze(frame)
            self.app._apply_auto_action_guard(frame, result)
            self.app._apply_auto_click_retry_guard(frame, result)
            action = self.base.control(frame, result)
        return action, result

    def test_user_screenshots_share_buttons_but_only_first_proves_a_refund(self):
        safe = self.engine._battle_end_dialog_safety(self.refund)
        paid = self.engine._battle_end_dialog_safety(self.paid_exit)
        self.assertAlmostEqual(safe['title_score'], paid['title_score'])
        self.assertAlmostEqual(safe['confirm_score'], paid['confirm_score'])
        self.assertTrue(safe['confirmed'])
        self.assertGreater(safe['no_reward_score'], .98)
        self.assertGreater(safe['refund_score'], .98)
        self.assertFalse(paid['confirmed'])
        self.assertTrue(paid['reward_exit'])
        self.assertEqual(paid['state'], 'battle_end_blocked')
        self.assertFalse(self.engine._battle_end_ticket_confirm_dual_anchor(self.paid_exit)[0])

    def test_resized_and_compressed_images_preserve_the_distinction(self):
        for original, expected in ((self.refund, 'battle_end_ticket_confirm'),
                                   (self.paid_exit, 'battle_end_blocked')):
            for size in ((833, 469), (1280, 720), (1920, 1080)):
                with self.subTest(state=expected, size=size):
                    frame = cv2.resize(original, size)
                    encoded = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1]
                    frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
                    self.assertEqual(self.engine.detect_state(frame, use_ocr=False)[0], expected)

    def test_enemy_and_pending_reward_apis_cannot_override_paid_exit(self):
        for kind in ('normal', 'ex', 'boss'):
            with self.subTest(kind=kind):
                self.engine.current_api_battle_quest['kind'] = kind
                self.engine.current_api_progress_context['area'] = 5
                with patch.object(self.engine, '_api_choice_state', return_value={'kind': 'role_selection'}):
                    self.assertEqual(self.engine.detect_state(self.paid_exit)[0], 'battle_end_blocked')
                    self.assertEqual(self.engine.analyze(self.paid_exit)['state'], 'battle_end_blocked')

    def test_lightweight_unknown_scan_also_keeps_paid_exit_foreground(self):
        self.engine.last_state = 'unknown'
        self.engine._unknown_deep_scan_last_at = time.monotonic()
        self.engine.current_api_progress_context = None
        self.engine.current_api_battle_quest = None
        with patch.object(self.engine, '_api_choice_state', return_value=None), \
             patch.object(self.engine, '_api_shop_snapshot', return_value=None), \
             patch.object(self.engine, '_api_event_info', return_value=None), \
             patch.object(self.engine, 'detect_adventure_main', return_value=(True, 'stale navigation')):
            result = self.engine.analyze(self.paid_exit)
        self.assertEqual(result['state'], 'battle_end_blocked')
        self.assertIn('消耗门票', result['operation'])

    def test_either_missing_refund_sentence_blocks_confirmation(self):
        for x1, y1, x2, y2 in ((270, 143, 565, 180), (300, 262, 535, 300)):
            frame = normalize_frame(self.refund)
            frame[y1:y2, x1:x2] = 255
            with self.subTest(box=(x1, y1, x2, y2)):
                self.assertFalse(self.engine._battle_end_ticket_confirm_dual_anchor(frame)[0])
                self.assertEqual(self.engine.detect_state(frame)[0], 'battle_end_blocked')
                self.app._auto_retreat_after_failures = True
                self.assertIsNone(self.base.control(frame, self.base.ready('battle_end_ticket_confirm')))
        self.app._auto_tap_base.assert_not_called()
        self.app._send_automatic_input.assert_not_called()

    def test_missing_text_assets_never_restore_the_old_button_only_confirmation(self):
        for attribute in ('battle_end_no_reward_text_template', 'battle_end_refund_text_template',
                          'battle_end_ticket_confirm_template'):
            with self.subTest(attribute=attribute), patch.object(self.engine, attribute, None):
                self.assertFalse(self.engine._battle_end_ticket_confirm_dual_anchor(self.refund)[0])
                self.assertEqual(self.engine.detect_state(self.refund)[0], 'battle_end_blocked')
        with patch.object(self.engine, 'battle_end_reward_exit_text_template', None):
            self.assertEqual(self.engine.detect_state(self.paid_exit)[0], 'battle_end_blocked')
        with patch.object(self.engine, 'battle_end_confirm_title_template', None):
            self.assertEqual(self.engine.detect_state(self.paid_exit)[0], 'battle_end_blocked')

    def test_paid_exit_remains_blocked_even_with_both_refund_sentences_present(self):
        frame = normalize_frame(self.paid_exit)
        refund = normalize_frame(self.refund)
        for x1, y1, x2, y2 in ((270, 143, 565, 180), (300, 262, 535, 300)):
            frame[y1:y2, x1:x2] = refund[y1:y2, x1:x2]
        debug = self.engine._battle_end_dialog_safety(frame)
        self.assertGreater(debug['no_reward_score'], .98)
        self.assertGreater(debug['refund_score'], .98)
        self.assertTrue(debug['reward_exit'])
        self.assertFalse(debug['confirmed'])

    def test_stale_states_cannot_click_paid_exit_in_any_retreat_workflow(self):
        states = ('battle_end_ticket_confirm', 'battle_end_confirm', 'battle_failure',
                  'shop_close_confirm', 'shop_purchase_confirm', 'date_change_dialog',
                  'final_boss_result', 'liming_main', 'route_map', 'boss', 'unknown')
        for workflow in ('manual', 'failure_limit', 'target_score'):
            self.app._auto_retreat_after_failures = workflow == 'failure_limit'
            self.app._auto_battle_failure_count = 11
            pending = dict(serial='mock-device', score=49800, target=50000)
            self.app._score_retreat_context = pending if workflow == 'target_score' else None
            for state in states:
                with self.subTest(workflow=workflow, state=state):
                    result = self.base.ready(state)
                    self.assertIsNone(self.base.control(self.paid_exit, result))
                    self.assertIn('消耗门票', result['operation'])
                    self.assertTrue(self.app._auto_end_dialog_input_blocked)
                    self.assertEqual(self.app._auto_battle_failure_count, 11)
            if workflow == 'target_score':
                self.assertIs(self.app._score_retreat_context, pending)
        self.app._auto_tap_base.assert_not_called()
        self.app._send_automatic_input.assert_not_called()
        self.app._auto_reroll_unstarted_maze.assert_not_called()

    def test_paid_exit_never_dispatches_even_when_the_controller_is_bypassed(self):
        self.app._auto_current_state_for_action = 'shop_close_confirm'
        self.assertFalse(App._auto_tap_base(self.app, 'mock-device', self.paid_exit, 512, 322, 'generic confirm'))
        self.app._send_automatic_input.assert_not_called()
        self.assertIsNone(getattr(self.app, '_auto_pending_click', None))

    def test_observed_paid_exit_blocks_background_taps_and_swipes_until_it_disappears(self):
        self.app.adb = Mock()
        self.app._auto_input_lock = threading.RLock()
        self.base.control(self.paid_exit, self.base.ready('battle_end_blocked'))
        self.assertFalse(App._send_automatic_input(self.app, 'tap', 'mock-device', 512, 322))
        self.assertFalse(App._send_automatic_input(self.app, 'swipe', 'mock-device', 0, 0, 512, 322, 480))
        self.app.adb.tap.assert_not_called()
        self.app.adb.swipe.assert_not_called()
        self.base.control(self.refund, self.base.ready('battle_end_ticket_confirm'))
        self.assertFalse(self.app._auto_end_dialog_input_blocked)
        self.assertTrue(App._send_automatic_input(self.app, 'tap', 'mock-device', 512, 322))
        self.app.adb.tap.assert_called_once()

    def test_first_image_can_finish_an_authorized_failure_retreat(self):
        self.app._auto_retreat_after_failures = True
        self.app._auto_battle_failure_count = 11
        action, result = self.drive(self.refund)
        self.assertEqual(result['state'], 'battle_end_ticket_confirm')
        self.assertIn('等待返回主菜单', action)
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (512, 322))
        self.app._send_automatic_input.assert_called_once()
        self.assertTrue(self.app._auto_retreat_after_failures)

    def test_first_image_can_finish_an_authorized_target_score_retreat(self):
        self.app.cfg.data['monitor'].update(target_score_enabled=True, target_score=50000)
        self.app._handle_score_retreat = MethodType(App._handle_score_retreat, self.app)
        self.app._score_retreat_context = dict(serial='mock-device', score=49800, target=50000)
        action, _ = self.drive(self.refund)
        self.assertIn('返还迷宫通行证', action)
        self.app._send_automatic_input.assert_called_once()
        self.assertIsNotNone(self.app._score_retreat_context)

    def test_paid_exit_repeated_frames_never_dispatch_or_start_a_new_opening(self):
        self.app._auto_retreat_after_failures = True
        action, result = self.drive(self.paid_exit)
        self.assertIsNone(action)
        self.assertEqual(result['state'], 'battle_end_blocked')
        self.app._auto_tap_base.assert_not_called()
        self.app._send_automatic_input.assert_not_called()
        self.app._auto_reroll_unstarted_maze.assert_not_called()

    def test_normal_final_boss_results_and_rewards_are_not_exit_dialogs(self):
        self.engine.current_api_progress_context['area'] = 5
        self.engine.current_api_battle_quest['kind'] = 'boss'
        for name in ('final_boss_score_details.png', 'chest_open_rewards.png'):
            frame = cv_imread_unicode(Path(__file__).parent / 'fixtures' / name)
            with self.subTest(name=name):
                self.assertFalse(self.engine._battle_end_dialog_safety(frame)['visible'])
                self.assertEqual(self.engine.detect_state(frame)[0], 'final_boss_result')

    def test_monitor_blocks_paid_exit_before_startup_recovery_or_normal_analysis(self):
        for main_seen in (False, True):
            with self.subTest(main_seen=main_seen):
                app = startup_harness.MonitorStartupTests.app(self)
                app.engine = self.engine
                app._monitor_liming_main_seen = main_seen
                app._monitor_startup_required = not main_seen
                app._startup_click_spam_active = True
                app._auto_team_preclear_burst_active = True
                app._ensure_monitor_startup_restart = Mock(return_value=(False, ''))
                app._startup_navigation_result = Mock(side_effect=AssertionError('No startup actions'))
                app._analyze_with_team_stability = Mock(side_effect=AssertionError('No generic actions'))
                app.capture.screenshot.return_value = (self.paid_exit, 'offline')
                app.stop_event.wait = lambda _: (app.stop_event.set() or True)
                App._monitor_worker(app, 'offline', 1)
                self.assertTrue(app._auto_end_dialog_input_blocked)
                self.assertFalse(app._startup_click_spam_active)
                self.assertFalse(app._auto_team_preclear_burst_active)
                app._queue_result.assert_called_once()
                self.assertEqual(app._queue_result.call_args.args[1]['state'], 'battle_end_blocked')
                app._startup_navigation_result.assert_not_called()
                app._analyze_with_team_stability.assert_not_called()
                app._auto_control.assert_not_called()


if __name__ == '__main__':
    unittest.main()
