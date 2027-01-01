"""API enemy identity cannot replace the current battle result or dialog."""
import copy
from pathlib import Path
from types import MethodType, SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode, normalize_frame


class BattleForegroundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        cfg.save = Mock(side_effect=AssertionError('No config writes'))
        cls.engine = DecisionEngine(cfg)
        base = Path(__file__).parent / 'fixtures'
        cls.failure = cv_imread_unicode(str(base / 'battle_failure_with_ex_api.png'))
        cls.failure_summary = normalize_frame(cv_imread_unicode(str(base / 'battle_failure_team_summary.png')))
        cls.failure_dark = normalize_frame(cv_imread_unicode(str(base / 'battle_failure_dark_character.png')))
        cls.failure_ice_wolf = cv_imread_unicode(str(base / 'battle_failure_ice_wolf_team_summary.png'))
        cls.failure_ice_wolf_live = [cv_imread_unicode(str(path)) for path in
                                     sorted((base / 'battle_failure_ice_wolf_live').glob('frame_*.png'))]
        cls.retry_flash = normalize_frame(cv_imread_unicode(str(base / 'battle_failure_retry_tap_flash.png')))
        cls.win = cv_imread_unicode(str(base / 'battle_win_before_role_choice.png'))
        cls.guild = cv_imread_unicode(str(base / 'guild_selection_unstarted.png'))
        cls.detail = cv_imread_unicode(str(base / 'ex_detail_layout.png'))

    def setUp(self):
        self.engine.current_api_battle_quest = {
            'kind': 'ex', 'name': '熔岩龙', 'questId': 1,
            'observedAt': time.time(), 'maxAgeSeconds': 300,
        }
        self.engine.waiting_for_role_join_popup = False
        self.engine.last_state = 'unknown'
        cfg = SimpleNamespace(data=copy.deepcopy(self.engine.cfg.data))
        # These fixtures exercise foreground/button safety, without a Lanly
        # planner or evidence of an automatically started model formation.
        cfg.data['monitor'].update(team_decision_source='native', auto_global_static_frames_before_action=5,
                                   auto_global_static_diff_threshold=2.5, auto_state_confirm_frames=5)
        self.app = SimpleNamespace(
            cfg=cfg, engine=self.engine, stop_event=threading.Event(),
            _handle_autopcr_recovery=lambda *_: (False, None),
            _auto_ready=lambda: True, _auto_tap_base=Mock(), log=Mock(),
            _battle_failure_retry_limit=lambda: 10, _battle_failure_allow_reteam=lambda: False,
            _refresh_battle_failure_count_ui=Mock(),
            _auto_battle_running_lock=True, _auto_last_battle_identity='ex:熔岩龙',
            _configured_click_point=lambda name: {
                'battle_failure_retry': (720, 429), 'battle_failure_end': (516, 429),
            }[name],
        )
        for method in ('_api_event_choice_target', '_apply_api_event_button_guard', '_apply_boss_team_tab_guard',
                       '_apply_auto_action_guard', '_apply_battle_failure_button_guard', '_battle_failure_action_target',
                       '_apply_auto_click_retry_guard', '_auto_click_retry_seconds',
                       '_battle_action_button_ready', '_battle_api_identity'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.app._auto_guard_signature = App._auto_guard_signature
        App._reset_auto_action_guard(self.app)

    def result(self):
        # Exercise the same guards as the monitor, rather than forcing them
        # true and overlooking a whole-page-animation deadlock.
        for _ in range(6):
            result = self.guarded_result(self.failure)
        return result

    def guarded_result(self, frame):
        result = self.engine.analyze(frame)
        self.app._apply_auto_action_guard(frame, result)
        self.app._apply_auto_click_retry_guard(frame, result)
        return result

    def animated_frame(self, index, *, missing=False, shift=0, dim=False):
        frame = normalize_frame(self.failure).copy()
        # Preserve the real title and button pixels. Alter the hint/character
        # area enough to make whole-page stability impossible.
        frame[140:350, 280:600] = 25 if index % 2 else 190
        if shift or missing or dim:
            buttons = frame[404:452, 410:797].copy()
            frame[404:452, 410:807] = 20
            if not missing:
                if dim:
                    buttons = (buttons.astype(np.float32) * .7).astype(np.uint8)
                frame[404:452, 410 + shift:797 + shift] = buttons
        return frame

    def test_real_failure_stays_failure_for_all_api_enemy_kinds(self):
        for kind in ('normal', 'ex', 'boss'):
            with self.subTest(kind=kind):
                self.engine.current_api_battle_quest['kind'] = kind
                self.assertEqual(self.engine.detect_state(self.failure)[0], 'battle_failure')
                self.assertEqual(self.engine.analyze(self.failure)['state'], 'battle_failure')

    def test_late_api_probe_cannot_replace_confirmed_failure_even_if_layout_matches(self):
        with patch.object(self.engine, '_battle_detail_common_anchor', return_value=(True, 1.0, 'false match')) as probe:
            self.assertEqual(self.engine.analyze(self.failure)['state'], 'battle_failure')
        probe.assert_not_called()

    def test_confirmed_victory_is_not_replaced_by_previous_enemy(self):
        with patch.object(self.engine, '_battle_detail_common_anchor', return_value=(True, 1.0, 'false match')) as probe:
            self.assertEqual(self.engine.analyze(self.win)['state'], 'battle_success')
        probe.assert_not_called()

    def test_guild_picker_is_not_replaced_by_previous_enemy(self):
        with patch.object(self.engine, '_battle_detail_common_anchor', return_value=(True, 1.0, 'false match')) as probe:
            self.assertEqual(self.engine.analyze(self.guild)['state'], 'battle_not_started')
        probe.assert_not_called()

    def test_result_background_and_two_buttons_are_not_a_detail_layout(self):
        self.assertFalse(self.engine._battle_detail_common_anchor(self.failure)[0])
        self.assertFalse(self.engine._battle_detail_common_anchor(self.win)[0])

    def test_common_layout_still_accepts_hp_buttons_and_attribute_capsule(self):
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        cv2.rectangle(frame, (590, 25), (720, 45), (230, 190, 10), -1)
        cv2.rectangle(frame, (250, 285), (600, 297), (20, 80, 240), -1)
        cv2.rectangle(frame, (600, 380), (780, 415), (240, 130, 20), -1)
        cv2.rectangle(frame, (400, 380), (580, 415), (240, 240, 240), -1)
        self.assertTrue(self.engine._battle_detail_common_anchor(frame)[0])

    def test_real_detail_keeps_api_type_and_name(self):
        for kind, expected in (('normal', 'normal_monster'), ('ex', 'ex_monster'), ('boss', 'boss')):
            with self.subTest(kind=kind):
                self.engine.current_api_battle_quest['kind'] = kind
                with patch.object(self.engine, 'detect_state', return_value=('ex_monster', .99, 'visual EX', [])), \
                     patch.object(self.engine, '_strict_battle_detail_type', side_effect=AssertionError('API type first')):
                    result = self.engine.analyze(self.detail)
                self.assertEqual(result['state'], expected)
                self.assertTrue(any('接口优先' in str(d) and '熔岩龙' in str(d) for d in result['details']))

    def test_failure_retries_at_correct_point_and_counts_same_page_once(self):
        for _ in range(2):
            action = App._auto_control(self.app, 'fake-device', self.failure, self.result())
            self.assertIn('战斗失败第1次', action)
        self.assertEqual(self.app._auto_battle_failure_count, 1)
        self.assertFalse(self.app._auto_battle_running_lock)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (720, 429))
        self.assertTrue(self.app._auto_retry_preserve_team)

    def test_failure_limit_uses_end_button_instead_of_challenge(self):
        self.app._auto_battle_failure_count = 10
        action = App._auto_control(self.app, 'fake-device', self.failure, self.result())
        self.assertIn('已点击『结束』', action)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (516, 429))
        self.assertTrue(self.app._auto_retreat_after_failures)

    def test_animated_failure_runs_complete_pipeline_for_retry_and_end(self):
        for previous_count, point in ((0, (720, 429)), (10, (516, 429))):
            with self.subTest(previous_count=previous_count):
                self.app._auto_battle_failure_count = previous_count
                self.app._auto_battle_failure_latched = False
                self.app._auto_tap_base.reset_mock()
                App._reset_auto_action_guard(self.app)
                for index in range(6):
                    frame = self.animated_frame(index)
                    result = self.guarded_result(frame)
                    self.assertEqual(result['state'], 'battle_failure')
                    action = App._auto_control(self.app, 'fake-device', frame, result)
                    if index < 5:
                        self.assertIsNone(action)
                        self.app._auto_tap_base.assert_not_called()
                self.assertGreater(result['auto_guard_diff'], 2.5)
                self.assertEqual(result['auto_guard_static_count'], 0)
                self.assertTrue(result['auto_battle_failure_button_stable'])
                self.assertTrue(result['auto_state_confirmed'])
                self.assertIsNotNone(action)
                self.app._auto_tap_base.assert_called_once()
                self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], point)
                self.assertEqual(self.app._auto_battle_failure_count, previous_count + 1)

    def test_failure_with_missing_or_moving_buttons_never_clicks(self):
        for mode in ('missing', 'moving'):
            with self.subTest(mode=mode):
                App._reset_auto_action_guard(self.app)
                for index in range(8):
                    frame = self.animated_frame(index, missing=mode == 'missing',
                                                shift=8 if mode == 'moving' and index % 2 else 0)
                    result = self.guarded_result(frame)
                    self.assertEqual(result['state'], 'battle_failure')
                    self.assertFalse(result['auto_battle_failure_button_stable'])
                    self.assertIsNone(App._auto_control(self.app, 'fake-device', frame, result))
                self.app._auto_tap_base.assert_not_called()
                self.assertFalse(hasattr(self.app, '_auto_battle_failure_count'))

    def test_team_summary_failure_with_neon_background_retries_or_ends(self):
        for previous_count, point in ((0, (720, 429)), (10, (516, 429))):
            with self.subTest(previous_count=previous_count):
                self.setUp()
                self.app._auto_battle_failure_count = previous_count
                for index in range(6):
                    frame = self.failure_summary.copy()
                    # Keep the real button/background junction intact; animate
                    # the battle characters behind the result summary.
                    frame[205:360, 200:605] = 20 if index % 2 else 230
                    result = self.guarded_result(frame)
                    self.assertEqual(result['state'], 'battle_failure')
                    action = App._auto_control(self.app, 'fake-device', frame, result)
                    if index < 5:
                        self.assertIsNone(action)
                        self.app._auto_tap_base.assert_not_called()
                self.assertGreater(result['auto_guard_diff'], 2.5)
                self.assertEqual(result['auto_guard_static_count'], 0)
                self.assertTrue(result['auto_battle_failure_button_stable'])
                self.assertIsNotNone(action)
                self.app._auto_tap_base.assert_called_once()
                self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], point)
                self.assertEqual(self.app._auto_battle_failure_count, previous_count + 1)

    def test_team_summary_missing_moving_or_disabled_retry_cannot_click(self):
        for mode in ('missing', 'moving', 'disabled'):
            with self.subTest(mode=mode):
                self.setUp()
                for index in range(7):
                    frame = self.failure_summary.copy()
                    button = frame[416:461, 609:795].copy()
                    frame[416:461, 609:805] = 20
                    if mode != 'missing':
                        if mode == 'disabled':
                            button = cv2.cvtColor(cv2.cvtColor(button, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
                        shift = 8 if mode == 'moving' and index % 2 else 0
                        frame[416:461, 609 + shift:795 + shift] = button
                    result = self.guarded_result(frame)
                    self.assertEqual(result['state'], 'battle_failure')
                    self.assertFalse(result['auto_battle_failure_button_stable'])
                    self.assertIsNone(App._auto_control(self.app, 'fake-device', frame, result))
                self.app._auto_tap_base.assert_not_called()
                self.assertFalse(hasattr(self.app, '_auto_battle_failure_count'))

    def test_ice_wolf_failure_user_screenshot_keeps_both_buttons_enabled(self):
        variants = (self.failure_ice_wolf,
                    cv2.copyMakeBorder(self.failure_ice_wolf, 0, 0, 0, 14, cv2.BORDER_REPLICATE))
        for frame in variants:
            with self.subTest(shape=frame.shape):
                self.assertEqual(self.engine.analyze(frame)['state'], 'battle_failure')
                for action, point in (('retry', (720, 429)), ('end', (516, 429))):
                    self.assertIsNotNone(self.engine._battle_failure_action_button_rect(frame, point, action))

    def test_ice_wolf_live_sequence_retries_or_ends_after_local_confirmation(self):
        # Six consecutive, unmodified 1600x900 read-only ADB captures of the
        # user's stuck page. The battle scene moves while the buttons stay still.
        self.assertEqual(len(self.failure_ice_wolf_live), 6)
        for previous_count, point in ((0, (720, 429)), (10, (516, 429))):
            with self.subTest(previous_count=previous_count):
                self.setUp()
                self.engine.current_api_battle_quest.update(kind='boss', name='冰霜魔狼')
                self.app._auto_battle_failure_count = previous_count
                rectangles = []
                for index, frame in enumerate(self.failure_ice_wolf_live):
                    result = self.guarded_result(frame)
                    self.assertEqual(result['state'], 'battle_failure')
                    rectangles.append(result['auto_battle_failure_button_rect'])
                    self.assertEqual(result['auto_battle_failure_button_hits'], index)
                    action = App._auto_control(self.app, 'fake-device', frame, result)
                    if index < 5:
                        self.assertIsNone(action)
                        self.app._auto_tap_base.assert_not_called()
                self.assertTrue(all(rect == rectangles[0] for rect in rectangles))
                self.assertEqual(result['auto_battle_failure_button_diff'], 0)
                self.assertTrue(result['auto_battle_failure_button_stable'])
                self.assertIsNotNone(action)
                self.app._auto_tap_base.assert_called_once()
                self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], point)
                self.assertEqual(self.app._auto_battle_failure_count, previous_count + 1)

    def test_blue_background_or_partial_button_cannot_replace_retry(self):
        for top, bottom in ((371, 469), (422, 469)):
            with self.subTest(top=top):
                frame = self.failure_summary.copy()
                # A solid patch extending to the bottom edge must still be
                # rejected, even with its click point inside the blue region.
                frame[top:bottom, 610:795] = (230, 130, 20)
                self.assertIsNone(self.engine._battle_failure_action_button_rect(frame, (720, 429), 'retry'))

    def test_dark_character_failure_buttons_keep_their_frames_despite_background_light(self):
        colors = [(200, 125, 60), (225, 190, 120), (235, 235, 235),
                  (25, 25, 25), (180, 160, 130), (230, 160, 60)]
        for previous_count, point in ((0, (720, 429)), (10, (516, 429))):
            with self.subTest(previous_count=previous_count):
                self.setUp()
                self.app._auto_battle_failure_count = previous_count
                for index, color in enumerate(colors):
                    frame = self.failure_dark.copy()
                    frame[120:350, :195] = 20 if index % 2 else 225
                    # Broad changing light surrounds BOTH complete, unchanged
                    # buttons. A small color-mask opening cannot isolate them.
                    frame[375:469, 376:833] = color
                    for x1, y1, x2, y2 in ((411, 405, 592, 450), (612, 405, 793, 450)):
                        frame[y1:y2, x1:x2] = self.failure_dark[y1:y2, x1:x2]
                    result = self.guarded_result(frame)
                    self.assertEqual(result['state'], 'battle_failure')
                    action = App._auto_control(self.app, 'fake-device', frame, result)
                    if index < 5:
                        self.assertIsNone(action)
                        self.app._auto_tap_base.assert_not_called()
                self.assertGreater(result['auto_guard_diff'], 2.5)
                self.assertEqual(result['auto_battle_failure_button_diff'], 0)
                self.assertTrue(result['auto_battle_failure_button_stable'])
                self.assertIsNotNone(action)
                self.app._auto_tap_base.assert_called_once()
                self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], point)

    def test_dark_character_original_failure_can_retry_and_end(self):
        for previous_count, point in ((0, (720, 429)), (10, (516, 429))):
            with self.subTest(previous_count=previous_count):
                self.setUp()
                self.app._auto_battle_failure_count = previous_count
                for _ in range(6):
                    result = self.guarded_result(self.failure_dark)
                action = App._auto_control(self.app, 'fake-device', self.failure_dark, result)
                self.assertIsNotNone(action)
                self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], point)

    def test_real_retry_click_flash_invalidates_button_confirmation(self):
        result = self.result()
        # The read-only capture has a click flash over the label and frame.
        # It is a transition, not evidence that we should repeatedly click.
        self.assertIsNone(App._auto_control(self.app, 'fake-device', self.retry_flash, result))
        self.app._auto_tap_base.assert_not_called()

    def test_disappearing_button_invalidates_confirmed_result_before_count_or_tap(self):
        result = self.result()
        frame = self.animated_frame(0, missing=True)
        self.assertIsNone(App._auto_control(self.app, 'fake-device', frame, result))
        self.app._auto_tap_base.assert_not_called()
        self.assertFalse(hasattr(self.app, '_auto_battle_failure_count'))
        self.assertIsNone(self.app._auto_battle_failure_button_guard)

    def test_fading_button_restarts_stability_confirmation(self):
        self.result()
        frame = self.animated_frame(0, dim=True)
        result = self.guarded_result(frame)
        self.assertEqual(result['state'], 'battle_failure')
        self.assertFalse(result['auto_battle_failure_button_stable'])
        self.assertIsNone(App._auto_control(self.app, 'fake-device', frame, result))
        self.app._auto_tap_base.assert_not_called()

    def test_changed_target_cannot_reuse_retry_button_confirmation_for_end(self):
        result = self.result()
        self.app._auto_battle_failure_count = 10
        self.assertIsNone(App._auto_control(self.app, 'fake-device', self.failure, result))
        result = self.guarded_result(self.failure)
        self.assertFalse(result['auto_battle_failure_button_stable'])
        self.assertEqual(result['auto_battle_failure_button_key'][0], 'end')
        self.app._auto_tap_base.assert_not_called()

    def test_stable_failure_button_still_obeys_action_wait_and_state_confirmation(self):
        result = self.result()
        self.app._auto_ready = lambda: False
        result = self.guarded_result(self.failure)
        self.assertTrue(result['auto_page_stable'])
        self.assertFalse(result['auto_wait_ready'])
        self.assertIsNone(App._auto_control(self.app, 'fake-device', self.failure, result))
        self.app._auto_ready = lambda: True
        self.app.cfg.data['monitor']['auto_state_confirm_frames'] = 20
        result = self.guarded_result(self.failure)
        self.assertTrue(result['auto_page_stable'])
        self.assertFalse(result['auto_state_confirmed'])
        self.assertIsNone(App._auto_control(self.app, 'fake-device', self.failure, result))
        self.app._auto_tap_base.assert_not_called()

    def test_background_animation_does_not_release_click_retry_timer(self):
        self.result()
        self.app.cfg.data['monitor']['auto_no_change_retry_seconds'] = 10
        self.app._auto_pending_click = {
            'state': 'battle_failure', 'at': 100.0, 'label': '重新挑战',
            'sig': App._auto_guard_signature(self.animated_frame(0)),
        }
        with patch('liming_maze_assistant.time.monotonic', return_value=101):
            frame = self.animated_frame(1)
            result = self.guarded_result(frame)
            self.assertTrue(result['auto_page_stable'])
            self.assertGreater(result['auto_click_retry_visual_diff'], 4.5)
            self.assertFalse(result['auto_click_retry_ready'])
            self.assertIsNone(App._auto_control(self.app, 'fake-device', frame, result))
        self.app._auto_tap_base.assert_not_called()
        with patch('liming_maze_assistant.time.monotonic', return_value=111):
            result = self.guarded_result(frame)
            self.assertTrue(result['auto_click_retry_ready'])
            self.assertIsNotNone(App._auto_control(self.app, 'fake-device', frame, result))
        self.app._auto_tap_base.assert_called_once()

    def test_unknown_frame_resets_local_button_confirmation(self):
        self.result()
        blank = np.zeros((469, 833, 3), dtype=np.uint8)
        result = self.guarded_result(blank)
        self.assertNotEqual(result['state'], 'battle_failure')
        self.assertIsNone(self.app._auto_battle_failure_button_guard)
        result = self.guarded_result(self.failure)
        self.assertFalse(result['auto_battle_failure_button_stable'])

    def test_old_detail_result_cannot_click_challenge_on_current_failure(self):
        result = {'state': 'ex_monster', 'state_score': .99}
        self.assertIsNone(App._auto_control(self.app, 'fake-device', self.failure, result))
        self.app._auto_tap_base.assert_not_called()
        self.assertIn('拦截详情页挑战', result['operation'])

    def test_pause_blocks_controller_before_analysis_or_failure_count(self):
        self.app._recognition_paused = True
        self.assertIsNone(App._auto_control(self.app, 'fake-device', self.failure, self.result()))
        self.app._auto_tap_base.assert_not_called()
        self.assertFalse(hasattr(self.app, '_auto_battle_failure_count'))


if __name__ == '__main__':
    unittest.main()
