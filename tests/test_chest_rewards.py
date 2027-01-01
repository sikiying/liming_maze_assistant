"""Replay the user's score -> opened chests -> navigation sequence offline."""
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2

import tests.test_battle_retreat_flow as harness
from liming_maze_assistant import App, cv_imread_unicode, normalize_frame


class ChestRewardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.BattleRetreatFlowTests.setUpClass()
        cls.frame = normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures/chest_open_rewards.png'))
        cls.reported_frame = normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures/chest_open_rewards_20261019.png'))

    def setUp(self):
        base = harness.BattleRetreatFlowTests()
        base.setUp()
        self.app, self.engine = base.app, base.engine
        self.engine.cfg.data['monitor']['use_ocr'] = False
        self.enterContext(patch.object(self.engine, 'route_current_target', return_value=None))

    def guarded(self, frame):
        result = self.engine.analyze(frame)
        self.app._apply_auto_action_guard(frame, result)
        self.app._apply_auto_click_retry_guard(frame, result)
        return result

    def stable(self):
        for _ in range(6):
            result = self.guarded(self.frame)
        return result

    def test_real_chest_foreground_overrides_previous_battle_or_empty_api(self):
        for area in (0, 2, 5):
            self.engine.current_api_progress_context['area'] = area
            self.engine.last_state = 'battle_not_started'
            result = self.engine.analyze(self.frame)
            self.assertEqual(result['state'], 'final_boss_result')
            self.assertEqual(result['state_label'], '宝箱开封结果')
            self.assertEqual(result['final_result_phase'], 'chest_rewards')

    def test_reported_chest_blocks_cached_main_or_guild_even_when_background_matches(self):
        for state in ('battle_not_started', 'liming_main'):
            with self.subTest(state=state), patch.object(self.engine, 'detect_limimg_main_screen', return_value=(True, .8, 'geometry')):
                self.app._auto_battle_running_lock = True
                self.app._autopcr_reroll_done = True
                result = harness.BattleRetreatFlowTests.ready(state, guild_selection_confirmed=True,
                                                             liming_challenge_active=False)
                self.assertIsNone(App._auto_control(self.app, 'offline', self.reported_frame, result))
                self.assertIn('宝箱开封结果尚未确认', result['operation'])
                self.assertTrue(self.app._auto_battle_running_lock)
                self.assertTrue(self.app._autopcr_reroll_done)
        self.app._auto_reroll_unstarted_maze.assert_not_called()
        self.app._auto_tap_base.assert_not_called()
        self.app._invalidate_fast_reuse.assert_called()

    def test_reward_icons_cannot_use_geometry_to_authorize_another_run(self):
        frame = self.reported_frame.copy()
        # Vary one reward icon's colour while preserving the real modal labels.
        # This recreates the old departure-card geometry false positive.
        frame[238:303, 438:452] = (200, 60, 20)
        self.assertIsNotNone(self.engine.find_limimg_main_start_button(frame)[0])
        self.assertIsNone(self.engine.find_limimg_main_start_button(frame, require_text=True)[0])
        self.assertFalse(self.engine.detect_limimg_main_screen(frame)[0])
        self.assertFalse(self.engine.detect_limimg_main_screen(frame, require_depart_text=True)[0])

    def test_chest_keeps_reroll_blocked_while_confirm_button_is_animating(self):
        frame = self.reported_frame.copy()
        frame[393:443, 370:463] = 0
        self.assertFalse(self.engine._chest_rewards_anchor(frame)['confirmed'])
        self.assertFalse(self.engine.detect_limimg_main_screen(frame)[0])
        result = harness.BattleRetreatFlowTests.ready('battle_not_started', guild_selection_confirmed=False)
        self.assertIsNone(App._auto_control(self.app, 'offline', frame, result))
        self.app._auto_reroll_unstarted_maze.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_reported_chest_finishes_confirmation_before_any_new_opening(self):
        self.assertEqual(self.engine.analyze(self.reported_frame)['final_result_phase'], 'chest_rewards')
        for _ in range(6):
            result = self.guarded(self.reported_frame)
            action = App._auto_control(self.app, 'offline', self.reported_frame, result)
        self.assertIn('确认', action)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (416, 416))
        self.app._auto_reroll_unstarted_maze.assert_not_called()

    def test_stale_reward_api_cannot_cover_chest_confirmation(self):
        with patch.object(self.engine, '_api_choice_state', return_value={'kind': 'role_selection'}), \
             patch.object(self.engine, '_choice_controls_visible', side_effect=AssertionError('Stale reward page')):
            self.assertEqual(self.engine.detect_state(self.frame)[0], 'final_boss_result')
            self.assertEqual(self.engine.last_final_boss_result_debug['phase'], 'chest_rewards')

    def test_only_confirm_button_needs_to_be_still(self):
        self.app._auto_battle_running_lock = True
        for i in range(6):
            frame = self.frame.copy()
            frame[95:335, 40:780] = 25 if i % 2 else 225
            result = self.guarded(frame)
            action = App._auto_control(self.app, 'offline', frame, result)
            if i < 5:
                self.app._auto_tap_base.assert_not_called()
        self.assertIn('宝箱开封结果', action)
        self.assertIn('确认', action)
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (416, 416))
        self.assertFalse(self.app._auto_battle_running_lock)

    def test_score_close_then_chest_confirm_uses_separate_guard_and_attempts(self):
        score = normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures/final_boss_score_details.png'))
        self.engine.current_api_progress_context['area'] = 5
        self.engine.current_api_battle_quest['kind'] = 'boss'
        for _ in range(6):
            result = self.guarded(score)
        self.assertIn('关闭', App._auto_control(self.app, 'offline', score, result))
        self.app._final_boss_result_spam_count = 10
        self.app._auto_tap_base.reset_mock()
        for i in range(6):
            result = self.guarded(self.frame)
            action = App._auto_control(self.app, 'offline', self.frame, result)
            if i < 5:
                self.app._auto_tap_base.assert_not_called()
        self.assertIn('确认', action)
        self.assertEqual(self.app._final_boss_result_spam_count, 1)

    def test_each_glyph_required_and_common_confirm_dialogs_rejected(self):
        for x1, y1, x2, y2 in ((345, 18, 495, 54), (310, 51, 525, 83), (370, 393, 463, 443)):
            frame = self.frame.copy()
            frame[y1:y2, x1:x2] = 0
            self.assertFalse(self.engine._chest_rewards_anchor(frame)['confirmed'])
        for filename in ('battle_end_ticket', 'initial_role_selection_0_of_3', 'final_boss_score_details', 'game_home_blue_background'):
            frame = cv_imread_unicode(Path(__file__).parent / 'fixtures' / (filename + '.png'))
            self.assertFalse(self.engine._chest_rewards_anchor(frame)['confirmed'], filename)

    def test_resize_jpeg_and_one_pixel_jitter(self):
        for dimensions in ((1600, 900), (1920, 1080)):
            large = cv2.resize(self.frame, dimensions)
            frame = cv2.imdecode(cv2.imencode('.jpg', large, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)
            self.assertTrue(self.engine._chest_rewards_anchor(frame)['confirmed'])
        for i in range(6):
            frame = self.frame.copy()
            if i % 2:
                frame[:, 1:] = self.frame[:, :-1]
            result = self.guarded(frame)
        self.assertTrue(result['auto_battle_failure_button_stable'])

    def test_pause_or_different_current_frame_never_reuses_confirm(self):
        result = self.stable()
        self.app._recognition_paused = True
        self.assertIsNone(App._auto_control(self.app, 'offline', self.frame, result))
        self.app._recognition_paused = False
        other = harness.BattleRetreatFlowTests.frames['battle_failure']
        self.assertIsNone(App._auto_control(self.app, 'offline', other, result))
        self.app._auto_tap_base.assert_not_called()

    def test_unchanged_chest_stops_after_ten_tries(self):
        result = self.stable()
        self.app._final_boss_result_action_phase = 'chest_rewards'
        self.app._final_boss_result_spam_count = 10
        self.assertIsNone(App._auto_control(self.app, 'offline', self.frame, result))
        self.assertIn('10次', result['operation'])
        self.app._auto_tap_base.assert_not_called()


if __name__ == '__main__':
    unittest.main()
