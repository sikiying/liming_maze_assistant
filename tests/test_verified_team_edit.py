"""Offline API formation replay. Every capture is new and all input is mocked."""
import unittest
from types import MethodType
from unittest.mock import patch

import cv2
import numpy as np

from liming_maze_assistant import App, SPECIAL_EQUIPMENT_BUTTON_PATH, cv_imread_unicode
from tests import test_api_team_roster as harness


class VerifiedTeamEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.ApiFormationTests.setUpClass()

    def setUp(self):
        self.h = harness.ApiFormationTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.app, self.engine = self.h.app, self.h.engine
        self.h.cfg.data['monitor'].update(fast_verified_actions=True,
            auto_global_static_frames_before_action=4, auto_state_confirm_frames=4,
            auto_no_change_retry_seconds=1., team_static_frames_before_recognition=2)
        self.h.roles[5]['weight'] = 200
        self.names = [r['name'] for r in self.h.roles]
        self.gap = .12
        self.engine.detect_selected_team_members.side_effect = self.selected_matches
        self.enterContext(patch.object(self.engine, 'detect_state', return_value=('team_setup', .99, '', [])))
        self.enterContext(patch('liming_maze_assistant.time.sleep'))
        self.now = 100.
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.now))

    def selected_matches(self, frame):
        roles = self.h.matches(self.h.selected)
        for role, x in zip(roles, (82, 177, 271, 366, 461)):
            role.center = (x, 396)
            role.match_gap = self.gap
        return roles

    def frame(self):
        self.now += .25
        frame = self.h.frame.copy()
        result, _ = self.app._analyze_with_team_stability(frame, 'mock-device')
        self.app._apply_auto_action_guard(frame, result)
        self.app._apply_auto_click_retry_guard(frame, result)
        return App._auto_control(self.app, 'mock-device', frame, result), result

    def settle(self):
        for _ in range(5):
            action, result = self.frame()
            if action:
                break
        return action, result

    def test_retain_four_recheck_then_pick_one_without_scroll_and_keep_equipment(self):
        self.h.scroll_metrics.update(at_top=False, ratio=.7)
        self.h.visible = self.names[5:]
        action, _ = self.settle()
        self.assertIn('移除', action)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (461, 390))
        self.h.selected.pop()
        action, _ = self.settle()
        self.assertIn('同屏1个', action)
        self.h.selected.append(self.names[5])
        action, _ = self.settle()
        self.assertIn('特别装备', action)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)
        self.app._find_team_start_battle_button.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._auto_team_api_scroll_page.assert_not_called()
        self.assertFalse(self.app._auto_team_preclear_done)
        self.engine.special_equipment_flow_active = True
        self.engine.special_equipment_phase = 'post_auto'
        action, result = self.settle()
        self.assertEqual(len(result['team_api_verified_slots']), 5)
        self.assertIn('开始战斗', action)
        self.assertTrue(self.app._auto_battle_running_lock)

    def test_no_start_after_a_different_member_returns_from_equipment(self):
        self.settle()
        self.h.selected.pop()
        self.settle()
        self.h.selected.append(self.names[5])
        self.assertIn('特别装备', self.settle()[0])
        self.h.selected[-1] = self.names[4]
        self.engine.special_equipment_flow_active = True
        self.engine.special_equipment_phase = 'post_auto'
        self.settle()
        self.app._find_team_start_battle_button.assert_not_called()
        self.assertFalse(self.engine.special_equipment_done)
        self.assertTrue(self.app._auto_team_force_reteam)

    def test_complete_equipment_button_and_five_members_finish_before_global_wait(self):
        self.app._special_button_template = cv_imread_unicode(str(SPECIAL_EQUIPMENT_BUTTON_PATH), cv2.IMREAD_GRAYSCALE)
        self.app._find_special_equipment_button = MethodType(App._find_special_equipment_button, self.app)
        pos, score = self.app._find_special_equipment_button(self.h.frame)
        self.assertGreaterEqual(score, .70)
        self.assertLessEqual(abs(pos[0] - 534), 2)
        self.assertLessEqual(abs(pos[1] - 394), 2)
        self.assertEqual(self.app._find_special_equipment_button(np.zeros_like(self.h.frame))[1], 0)
        self.assertIn('移除', self.settle()[0])
        self.h.selected.pop()
        self.assertIn('同屏1个', self.settle()[0])
        self.h.selected.append(self.names[5])
        self.app._reset_team_frame_stability()
        self.app._reset_auto_action_guard()
        for _ in range(3):
            action, result = self.frame()
            self.assertFalse(action)
        action, result = self.frame()
        self.assertTrue(result['fast_verified_action'])
        self.assertEqual(result['auto_guard_static_count'], 3)
        self.assertEqual(len(result['team_api_verified_slots']), 5)
        self.assertIn('特别装备', action)
        self.app._find_team_start_battle_button.assert_not_called()

    def test_unmatched_equipment_button_cannot_shorten_global_wait(self):
        self.app._find_special_equipment_button.return_value = ((531, 382), 0.0)
        self.settle()
        self.h.selected.pop()
        self.settle()
        self.h.selected.append(self.names[5])
        self.app._reset_team_frame_stability()
        self.app._reset_auto_action_guard()
        for _ in range(4):
            action, result = self.frame()
            self.assertFalse(action)
            self.assertFalse(result.get('fast_verified_action'))
        self.assertIn('特别装备', self.frame()[0])

    def test_two_frame_defaults_still_require_a_second_identity_observation(self):
        self.h.cfg.data['monitor'].update(auto_global_static_frames_before_action=2, auto_state_confirm_frames=2)
        for _ in range(3):
            self.frame()
            self.app._auto_tap_base.assert_not_called()
            self.app._start_team_preclear_burst.assert_not_called()
        self.assertIn('移除', self.frame()[0])

    def test_slow_first_observation_after_removal_still_gets_a_second_capture(self):
        self.h.cfg.data['monitor'].update(auto_global_static_frames_before_action=2, auto_state_confirm_frames=2)
        self.assertIn('移除', self.settle()[0])
        self.h.selected.pop()
        self.now += 4.
        for _ in range(3):
            action, result = self.frame()
        self.assertTrue(result['auto_page_stable'])
        self.assertEqual(len(result['team_api_candidate_slots']), 4)
        self.assertNotIn('team_api_verified_slots', result)
        self.assertIsNone(action)
        self.assertIsNotNone(self.app._auto_team_keep_plan)
        self.assertEqual(self.app._auto_tap_base.call_count, 1)
        action, result = self.frame()
        self.assertEqual(len(result['team_api_verified_slots']), 4)
        self.assertIn('同屏1个', action)
        self.app._start_team_preclear_burst.assert_not_called()

    def test_slow_removal_with_persistent_uncertainty_still_times_out(self):
        self.assertIn('移除', self.settle()[0])
        self.h.selected.pop()
        self.gap = .02
        self.now += 4.
        self.settle()
        self.assertIsNotNone(self.app._auto_team_keep_plan)
        for _ in range(10):
            _, result = self.frame()
        self.assertIn('已取消', result['operation'])
        self.assertIsNone(self.app._auto_team_keep_plan)
        self.assertTrue(self.app._auto_team_force_reteam)
        self.assertEqual(self.app._auto_tap_base.call_count, 1)

    def test_stale_ex_data_during_replacement_never_starts_a_partial_party(self):
        self.engine.current_api_battle_quest['kind'] = 'ex'
        self.app._auto_ex_direct_start_without_counter = True
        with patch.object(self.engine, 'route_current_target', return_value={'type': 'EX怪物'}):
            self.settle()
            self.h.selected.pop()
            self.engine.current_api_team_roster['complete'] = False
            self.settle()
        self.app._find_team_start_battle_button.assert_not_called()
        self.assertFalse(self.app._auto_ex_direct_start_without_counter)
        self.assertFalse(self.app._auto_team_preclear_done)
        self.assertIsNone(self.app._auto_team_keep_plan)

    def test_two_replacements_relocate_second_slot_after_compaction(self):
        new = dict(self.h.roles[5], name='第七位', db_unit_id=100601)
        self.h.roles.append(new)
        self.engine.current_api_team_roster['ownedUnits'].append(dict(unitId=100601, unitType=1))
        self.h.selected = [self.names[i] for i in (0, 4, 1, 3, 2)]
        self.settle()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (177, 390))
        self.h.selected.pop(1)
        self.settle()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (271, 390))
        self.h.selected.pop(2)
        self.h.visible = [new['name'], self.names[5]]
        action, _ = self.settle()
        self.assertIn('同屏2个', action)
        self.app._start_team_preclear_burst.assert_not_called()

    def test_repeated_old_frame_cannot_prove_identity(self):
        result = self.h.result()
        for _ in range(3):
            App._observe_team_api_view(self.app, 'mock-device', self.h.frame, result)
        self.assertNotIn('team_api_verified_slots', result)

    def test_mode_off_low_confidence_forced_retry_or_saved_conflict_use_full_clear(self):
        for case in ('disabled', 'gap', 'retry', 'saved', 'boss'):
            with self.subTest(case=case):
                self.app._reset_auto_team_session()
                self.app._reset_team_frame_stability()
                self.app._reset_auto_action_guard()
                self.app._start_team_preclear_burst.reset_mock()
                self.h.cfg.data['monitor']['fast_verified_actions'] = case != 'disabled'
                self.gap = .04 if case == 'gap' else .10
                self.app._auto_team_force_reteam = case == 'retry'
                self.engine.current_api_team_roster['decks'] = (
                    [dict(deckNumber=131, unitIds=[100501])] if case == 'saved' else [])
                self.engine.current_api_battle_quest['kind'] = 'boss' if case == 'boss' else 'normal'
                self.settle()
                self.app._auto_tap_base.assert_not_called()
                self.app._start_team_preclear_burst.assert_called_once()

    def test_unexpected_order_after_removal_does_not_trigger_blind_input(self):
        self.settle()
        self.h.selected.pop()
        self.h.selected.reverse()
        self.settle()
        self.assertEqual(self.app._auto_tap_base.call_count, 1)
        self.now += 3
        _, result = self.frame()
        self.assertIn('已取消', result['operation'])
        self.assertIsNone(self.app._auto_team_keep_plan)
        self.assertFalse(self.app._auto_team_preclear_done)
        self.app._find_team_start_battle_button.assert_not_called()

    def test_changed_target_abandons_partial_selection_before_input(self):
        self.settle()
        self.h.selected.pop()
        self.h.roles[5]['weight'] = 1
        _, result = self.settle()
        self.assertIn('已取消', result['operation'])
        self.assertIsNone(self.app._auto_team_keep_plan)
        self.assertEqual(self.app._auto_tap_base.call_count, 1)
        self.assertTrue(self.app._auto_team_force_reteam)

    def test_ex_unchanged_verifies_every_identity_and_still_equips(self):
        self.engine.current_api_battle_quest['kind'] = 'ex'
        self.h.roles[5]['weight'] = 1
        with patch.object(self.engine, 'route_current_target', return_value={'type': 'EX怪物'}):
            action, _ = self.settle()
        self.assertIn('特别装备', action)
        self.app._find_team_start_battle_button.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()

    def test_all_targets_confirmed_during_page_guard_no_top_or_extra_frame(self):
        self.h.ready_to_pick()
        self.h.scroll_metrics.update(at_top=False, ratio=.6)
        for _ in range(4):
            self.frame()
            self.app._auto_tap_base.assert_not_called()
        action, result = self.frame()
        self.assertTrue(result['team_api_verified_view'])
        self.assertIn('同屏5个', action)
        self.app._auto_team_api_scroll_page.assert_not_called()
        self.assertEqual(self.app._auto_tap_base.call_count, 5)

    def test_newly_cleared_roster_rechecks_visible_five_before_returning_to_top(self):
        self.h.selected.clear()
        self.h.scroll_metrics.update(at_top=False, ratio=.6)
        self.settle()
        self.assertFalse(self.app._auto_team_preclear_done)
        self.frame()
        self.assertTrue(self.app._auto_team_preclear_done)
        self.frame()
        self.app._auto_tap_base.assert_not_called()
        action, _ = self.frame()
        self.assertIn('同屏5个', action)
        self.app._auto_team_api_scroll_page.assert_not_called()


if __name__ == '__main__':
    unittest.main()
