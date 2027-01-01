"""Actual score-detail screenshots must close, never select reward characters."""
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2

import tests.test_battle_retreat_flow as harness
from liming_maze_assistant import App, cv_imread_unicode, normalize_frame


class FinalScoreDetailsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.BattleRetreatFlowTests.setUpClass()
        cls.frame = normalize_frame(cv_imread_unicode(str(Path(__file__).parent / 'fixtures/final_boss_score_details.png')))
        cls.latest_frame = normalize_frame(cv_imread_unicode(str(Path(__file__).parent / 'fixtures/final_boss_score_details_47600.png')))

    def setUp(self):
        base = harness.BattleRetreatFlowTests()
        base.setUp()
        self.app, self.engine = base.app, base.engine
        self.engine.current_api_progress_context['area'] = 5
        self.engine.current_api_battle_quest['kind'] = 'boss'
        self.enterContext(patch.object(self.engine, 'route_current_target', return_value=None))
        # The detected Close button must not use an old/custom Next point.
        self.app._configured_click_point = lambda *_: (50, 50)

    def guarded(self, frame):
        result = self.engine.analyze(frame)
        self.app._apply_auto_action_guard(frame, result)
        self.app._apply_auto_click_retry_guard(frame, result)
        return result

    def control(self, frame, result):
        return App._auto_control(self.app, 'mock-device', frame, result)

    def stable(self, animate=False):
        for i in range(6):
            frame = self.frame.copy()
            if animate:
                frame[100:360, :55] = 25 if i % 2 else 225
                frame[240:345, 360:395] = 25 if i % 2 else 225
            result = self.guarded(frame)
        return frame, result

    def test_user_screenshot_is_score_details_with_close(self):
        result = self.engine.analyze(self.frame)
        self.assertEqual(result['state'], 'final_boss_result')
        self.assertEqual(result['final_result_phase'], 'score_details')
        self.assertIn('关闭', result['operation'])
        self.assertLess(self.engine.last_final_boss_result_debug['upper_white'], .35)

    def test_resized_and_compressed_capture_still_matches(self):
        large = cv2.resize(self.frame, (1600, 900))
        encoded = cv2.imencode('.jpg', large, [cv2.IMWRITE_JPEG_QUALITY, 90])[1]
        frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        self.assertTrue(self.engine._final_boss_result_dual_anchor(frame)[0])
        self.assertEqual(self.engine.last_final_boss_result_debug['phase'], 'score_details')

    def test_old_reward_api_cannot_override_score_foreground(self):
        with patch.object(self.engine, '_api_choice_state', return_value={'kind': 'role_selection'}), \
             patch.object(self.engine, '_choice_controls_visible', side_effect=AssertionError('No reward controls')):
            self.assertEqual(self.engine.detect_state(self.frame)[0], 'final_boss_result')

    def test_animation_does_not_block_stable_close_button(self):
        for i in range(6):
            frame = self.frame.copy()
            frame[100:360, :55] = 25 if i % 2 else 225
            frame[240:345, 360:395] = 25 if i % 2 else 225
            result = self.guarded(frame)
            action = self.control(frame, result)
            if i < 5:
                self.app._auto_tap_base.assert_not_called()
        self.assertGreater(result['auto_guard_diff'], 2.5)
        self.app._auto_tap_base.assert_called_once()
        x, y = self.app._auto_tap_base.call_args.args[2:4]
        self.assertTrue(400 <= x <= 435 and 420 <= y <= 442)
        self.assertIn('关闭', action)

    def test_previous_next_attempts_do_not_consume_close_attempts(self):
        self.app._final_boss_result_action_phase = 'rewards'
        self.app._final_boss_result_spam_count = 10
        frame, result = self.stable()
        self.assertIn('关闭', self.control(frame, result))
        self.assertEqual(self.app._final_boss_result_spam_count, 1)

    def test_paused_or_new_page_cannot_reuse_close_click(self):
        frame, result = self.stable()
        self.app._recognition_paused = True
        self.assertIsNone(self.control(frame, result))
        self.app._recognition_paused = False
        failure = harness.BattleRetreatFlowTests.frames['battle_failure']
        self.assertIsNone(self.control(failure, result))
        self.app._auto_tap_base.assert_not_called()

    def test_score_glyphs_are_required_and_other_pages_rejected(self):
        for box in ((82, 184, 195, 228), (365, 406, 470, 458)):
            frame = self.frame.copy()
            x1, y1, x2, y2 = box
            frame[y1:y2, x1:x2] = (110, 80, 100)
            self.assertFalse(self.engine._final_boss_result_dual_anchor(frame)[0])
        for name in ('battle_role_choice', 'battle_end_retreat', 'battle_end_ticket', 'ex_detail_friend_x',
                     'boss_team2_selected', 'route_map_10202', 'battle_win_before_role_choice'):
            frame = cv_imread_unicode(str(Path(__file__).parent / 'fixtures' / (name + '.png')))
            with self.subTest(name=name):
                self.assertFalse(self.engine._final_boss_result_dual_anchor(frame)[0])

    def test_fresh_api_non_final_battle_rejects_result(self):
        self.engine.current_api_progress_context['area'] = 2
        self.assertFalse(self.engine._final_boss_result_dual_anchor(self.frame)[0])

    def test_resuming_on_score_details_releases_previous_battle_lock(self):
        self.app._auto_battle_running_lock = True
        self.app._auto_battle_lock_confirmed_by_buttons = True
        frame, result = self.stable()
        self.assertIn('关闭', self.control(frame, result))
        self.assertFalse(self.app._auto_battle_running_lock)

    def test_one_pixel_glyph_center_jitter_does_not_reset_stability(self):
        for i in range(6):
            frame = self.frame.copy()
            if i % 2:
                frame[:, 1:] = self.frame[:, :-1]
            result = self.guarded(frame)
        self.assertTrue(result['auto_battle_failure_button_stable'])
        self.assertIn('关闭', self.control(frame, result))

    def test_latest_score_page_closes_with_previous_map_and_reward_context(self):
        self.engine.last_state = 'route_map'
        self.app._final_boss_result_action_phase = 'rewards'
        self.app._final_boss_result_spam_count = 1
        self.engine.cfg.data['monitor']['use_ocr'] = False
        with patch.object(self.engine, '_api_choice_state', return_value={'kind': 'role_selection'}):
            for index in range(6):
                frame = self.latest_frame.copy()
                # Background animation must not reset the Close-button guard.
                frame[100:360, :55] = 25 if index % 2 else 225
                result = self.guarded(frame)
                self.assertEqual(result['state'], 'final_boss_result')
                self.assertEqual(result['final_result_phase'], 'score_details')
                action = self.control(frame, result)
                if index < 5:
                    self.app._auto_tap_base.assert_not_called()
        self.assertIn('关闭', action)
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (423, 435))
        self.assertEqual(self.app._final_boss_result_spam_count, 1)

    def test_latest_score_page_survives_emulator_resize_and_compression(self):
        frame = cv2.resize(self.latest_frame, (1920, 1080))
        encoded = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1]
        frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        result = self.engine.analyze(frame)
        self.assertEqual(result['state'], 'final_boss_result')
        self.assertEqual(result['final_result_phase'], 'score_details')
        self.assertIn('关闭', result['operation'])


if __name__ == '__main__':
    unittest.main()
