"""Detail -> formation must not replay Challenge over the Start Battle button."""
from pathlib import Path
from types import MethodType
import time
import unittest
from unittest.mock import Mock, patch

import cv2

import tests.test_battle_retreat_flow as harness
from liming_maze_assistant import App, cv_imread_unicode, normalize_frame


class BattleDetailHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.BattleRetreatFlowTests.setUpClass()
        cls.frames = {name: normalize_frame(cv_imread_unicode(str(Path(__file__).parent / 'fixtures' / (name + '.png'))))
                      for name in ('ex_detail_friend_x', 'ex_detail_layout', 'normal_detail_group',
                                   'team_setup_retry_live', 'team_setup_selected_dark', 'boss_team2_selected',
                                   'boss_detail_ice_wolf_group')}
        cls.boss_full_width = normalize_frame(cv2.copyMakeBorder(
            cv_imread_unicode(str(Path(__file__).parent / 'fixtures/boss_detail_ice_wolf_group.png')),
            0, 0, 0, 14, cv2.BORDER_REPLICATE))

    def setUp(self):
        base = harness.BattleRetreatFlowTests()
        base.setUp()
        self.app, self.engine = base.app, base.engine
        # The harness chooses native teams. Use that same configuration for
        # recognition even when the installed defaults select Lanly109.
        self.enterContext(patch.object(self.engine, 'cfg', self.app.cfg))
        self.app._configured_click_point = lambda key: (710, 397) if key == 'monster_challenge' else (720, 429)
        self.app._auto_initial_session_active = False
        self.app._auto_team_selected_names = set()
        self.app._auto_team_committed_names = set()
        self.app._auto_team_click_failures = {}
        self.app._auto_team_is_boss_room = lambda *_: False
        self.app._auto_team_is_multi_boss_room = lambda *_: False
        self.app._auto_team_preclear_ready = lambda: True
        self.app._start_team_preclear_burst = Mock(return_value=True)
        self.app._find_team_start_battle_button = Mock(return_value=((720, 397), .99, 'test'))
        for method in ('_prepare_retry_reteam', '_enter_team_after_challenge', '_reset_auto_team_session',
                       '_analyze_with_team_stability', '_team_frame_stability', '_reset_team_frame_stability',
                       '_auto_team_preclear_interval_seconds'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.app._team_selection_region_signature = App._team_selection_region_signature
        self.app._boss_team_tab_observation = App._boss_team_tab_observation
        self.app._analyze_with_reuse = MethodType(App._analyze_with_reuse, self.app)
        self.app._fast_frame_signature = App._fast_frame_signature
        for method in ('_sync_api_event_context', '_sync_api_shop_context', '_sync_api_selection_context'):
            setattr(self.app, method, Mock())
        self.app._reset_auto_team_session()
        self.app._reset_team_frame_stability()
        self.app._battle_failure_allow_reteam = lambda: True
        self.engine.special_equipment_done = False
        self.engine.special_equipment_flow_active = False
        self.engine.special_equipment_phase = ''
        self.engine.current_api_battle_quest.update(name='好朋友X', kind='ex')
        self.enterContext(patch.object(self.engine, 'route_current_target', return_value={'type': 'EX怪物'}))

    def guarded(self, frame):
        result, _ = self.app._analyze_with_team_stability(frame, 'fake-device')
        self.app._apply_auto_action_guard(frame, result)
        self.app._apply_auto_click_retry_guard(frame, result)
        return result

    def control(self, frame, result):
        return App._auto_control(self.app, 'fake-device', frame, result)

    def test_fresh_api_recognizes_thin_hp_without_waiting_for_expiry(self):
        frame = self.frames['ex_detail_friend_x']
        with patch.object(self.engine, '_strict_battle_detail_type', side_effect=AssertionError('No image subtype')):
            result = self.engine.analyze(frame)
        self.assertEqual(result['state'], 'ex_monster')
        self.assertEqual(result['detected_ex_boss_name'], '好朋友X')
        self.assertTrue(result['ex_counter_team_available'])
        self.assertEqual(result['ex_counter_team_name'], '机器人')

    def test_group_enemy_without_hp_uses_common_layout_and_api_type(self):
        for name in ('normal_detail_group', 'ex_detail_layout', 'boss_detail_ice_wolf_group'):
            for kind, state in (('normal', 'normal_monster'), ('ex', 'ex_monster'), ('boss', 'boss')):
                with self.subTest(name=name, kind=kind):
                    self.engine.current_api_battle_quest['kind'] = kind
                    with patch.object(self.engine, '_strict_battle_detail_type', side_effect=AssertionError('API first')):
                        self.assertEqual(self.engine.analyze(self.frames[name])['state'], state)

    def test_boss_short_heading_at_full_width_keeps_api_identity(self):
        self.engine.current_api_progress_context['area'] = 3
        self.engine.current_api_battle_quest.update(kind='boss', name='冰霜魔狼')
        variants = (self.boss_full_width, cv2.resize(self.boss_full_width, (1600, 900)))
        for frame in variants:
            with self.subTest(shape=frame.shape):
                self.assertTrue(self.engine._battle_detail_common_anchor(frame)[0])
                with patch.object(self.engine, '_strict_battle_detail_type', side_effect=AssertionError('API first')):
                    self.assertEqual(self.engine.analyze(frame)['state'], 'boss')

    def test_boss_challenge_runs_after_button_stability_despite_enemy_animation(self):
        self.engine.current_api_progress_context['area'] = 3
        self.engine.current_api_battle_quest.update(kind='boss', name='冰霜魔狼')
        with patch.object(self.engine, 'route_current_target', return_value={'type': 'Boss(冰霜魔狼)'}):
            for index in range(6):
                frame = self.boss_full_width.copy()
                frame[110:245, 270:575] = 20 if index % 2 else 225
                result = self.guarded(frame)
                self.assertEqual(result['state'], 'boss')
                action = self.control(frame, result)
                if index < 5:
                    self.assertIsNone(action)
                    self.app._auto_tap_base.assert_not_called()
        self.assertGreater(result['auto_guard_diff'], 2.5)
        self.assertIsInstance(action, str)
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (710, 397))
        self.assertFalse(self.app._auto_team_preclear_done)

    def test_group_detail_still_requires_long_thin_heading_and_other_controls(self):
        # Clear the title line, then supply too short or too thick a substitute.
        for width, height in ((90, 2), (175, 2), (210, 12)):
            frame = self.boss_full_width.copy()
            frame[50:72, 35:300] = 0
            frame[54:54+height, 45:45+width] = 255
            self.assertFalse(self.engine._battle_detail_common_anchor(frame)[0])
        for box in ((560, 8, 790, 105), (560, 345, 833, 469), (350, 345, 620, 469)):
            frame = self.boss_full_width.copy()
            x1, y1, x2, y2 = box
            frame[y1:y2, x1:x2] = 0
            self.assertFalse(self.engine._battle_detail_common_anchor(frame)[0])

    def test_team_cards_and_white_body_are_not_hp_or_detail_underline(self):
        for name in ('team_setup_retry_live', 'team_setup_selected_dark', 'boss_team2_selected'):
            self.assertFalse(self.engine._battle_detail_common_anchor(self.frames[name])[0])
            # Even if the team title hash temporarily misses, the body cannot
            # supply a fake long HP bar or a thin detail-heading underline.
            with patch.object(self.engine, '_team_setup_title_visual', return_value=(False, 64, 0)):
                self.assertFalse(self.engine._battle_detail_common_anchor(self.frames[name])[0])

    def test_stable_challenge_button_works_with_animated_enemy(self):
        for index in range(6):
            frame = self.frames['ex_detail_friend_x'].copy()
            frame[90:225, 300:535] = 20 if index % 2 else 225
            result = self.guarded(frame)
            action = self.control(frame, result)
            if index < 5:
                self.assertIsNone(action)
                self.app._auto_tap_base.assert_not_called()
        self.assertGreater(result['auto_guard_diff'], 2.5)
        self.assertEqual(result['auto_guard_static_count'], 0)
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (710, 397))

    def test_old_detail_result_cannot_click_team_start_button(self):
        frame = self.frames['ex_detail_friend_x']
        for _ in range(6):
            old_result = self.guarded(frame)
        self.assertTrue(old_result['auto_battle_failure_button_stable'])
        for name in ('team_setup_retry_live', 'team_setup_selected_dark'):
            self.assertIsNone(self.control(self.frames[name], old_result))
        self.app._auto_tap_base.assert_not_called()
        self.assertIn('队伍编组', old_result['operation'])

    def test_selected_team_is_recognized_even_when_decorative_title_hash_misses(self):
        frame = self.frames['team_setup_selected_dark']
        confirmed, distance, _ = self.engine._team_setup_title_visual(frame)
        self.assertGreater(distance, 12)
        self.assertTrue(confirmed)
        self.assertGreater(self.engine.last_team_setup_title_debug['glyph_score'], .85)
        self.assertEqual(self.engine.analyze(frame)['state'], 'team_setup')
        self.stale_formation()
        self.app._auto_retry_preserve_team = True
        for _ in range(12):
            result = self.guarded(frame)
            self.control(frame, result)
            if self.app._start_team_preclear_burst.called:
                break
        self.assertEqual(result['state'], 'team_setup')
        self.app._start_team_preclear_burst.assert_called_once()
        self.app._find_team_start_battle_button.assert_not_called()

    def test_team_glyph_fallback_does_not_accept_other_blue_headers(self):
        # Force the existing hash to miss so this checks the added glyph path.
        with patch.object(self.engine, '_shop_purchase_confirm_phash', return_value=0):
            for name in ('role_selection_bottom_0_of_1', 'initial_role_selection_0_of_3',
                         'roles_joined', 'shop_hidden_second_row', 'battle_end_ticket', 'battle_role_choice'):
                frame = cv_imread_unicode(str(Path(__file__).parent / 'fixtures' / (name + '.png')))
                with self.subTest(name=name):
                    self.assertFalse(self.engine._team_setup_title_visual(frame)[0])

    def test_challenge_retry_waits_for_transition_despite_background_change(self):
        frame = self.frames['ex_detail_friend_x']
        for _ in range(6):
            result = self.guarded(frame)
        self.control(frame, result)
        self.app._auto_pending_click['at'] = time.monotonic() - .6
        changed = frame.copy()
        changed[90:225, 300:535] = 0
        result = self.engine.analyze(changed)
        result['auto_page_stable'] = True
        self.app._apply_auto_click_retry_guard(changed, result)
        self.assertFalse(result['auto_click_retry_ready'])
        self.app._auto_pending_click['at'] -= 2
        self.app._apply_auto_click_retry_guard(changed, result)
        self.assertTrue(result['auto_click_retry_ready'])

    def stale_formation(self):
        self.app._auto_team_session_active = True
        self.app._auto_team_preclear_done = True
        self.app._auto_team_page11_scan_done = True
        self.app._auto_team_multi_boss_mode = True
        self.app._auto_team_multi_boss_formation_complete = True
        self.engine.special_equipment_done = True
        self.engine.special_equipment_phase = 'done'

    def test_new_challenge_discards_previous_formation_completion(self):
        self.stale_formation()
        frame = self.frames['ex_detail_friend_x']
        for _ in range(6):
            result = self.guarded(frame)
        self.assertIsNotNone(self.control(frame, result))
        self.assertFalse(self.app._auto_team_preclear_done)
        self.assertFalse(self.app._auto_team_page11_scan_done)
        self.assertFalse(self.app._auto_team_multi_boss_formation_complete)
        self.assertFalse(self.engine.special_equipment_done)

    def test_reteam_setting_reaches_preclear_before_old_start_shortcuts(self):
        self.stale_formation()
        self.app._auto_retry_preserve_team = True
        self.app._auto_battle_failure_count = 4
        self.app._auto_ex_direct_start_without_counter = True
        frame = self.frames['team_setup_retry_live']
        for _ in range(12):
            result = self.guarded(frame)
            action = self.control(frame, result)
            if self.app._start_team_preclear_burst.called:
                break
        self.assertEqual(result['state'], 'team_setup')
        self.assertTrue(result.get('team_preclear_only'))
        self.assertFalse(self.app._auto_retry_preserve_team)
        self.assertEqual(self.app._auto_battle_failure_count, 4)
        self.assertFalse(self.engine.special_equipment_done)
        self.app._find_team_start_battle_button.assert_not_called()
        self.app._start_team_preclear_burst.assert_called_once()
        self.assertIn('清空', str(action))

    def test_reteam_reset_happens_once_and_preserves_user_keep_team_choice(self):
        self.stale_formation()
        self.app._auto_retry_preserve_team = True
        self.app._battle_failure_allow_reteam = lambda: False
        self.assertFalse(self.app._prepare_retry_reteam())
        self.assertTrue(self.app._auto_team_preclear_done)
        self.app._battle_failure_allow_reteam = lambda: True
        self.assertTrue(self.app._prepare_retry_reteam())
        self.app._auto_team_preclear_done = True
        self.assertFalse(self.app._prepare_retry_reteam())
        self.assertTrue(self.app._auto_team_preclear_done)


if __name__ == '__main__':
    unittest.main()
