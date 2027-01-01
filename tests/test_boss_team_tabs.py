from pathlib import Path
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import App, cv_imread_unicode


def selected_members(names):
    return [SimpleNamespace(name=name, center=(x, 396), match_score=.99, match_gap=.2)
            for name, x in zip(names, (82, 177, 271, 366, 461))]


class BossTeamTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/boss_team2_selected.png'))

    def setUp(self):
        self.selected = []
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {'team_decision_source': 'native'}}),
            log=Mock(), _verified_boss_parties={},
            _boss_team_tab_observation=App._boss_team_tab_observation,
            _detect_boss_active_team=App._detect_boss_active_team,
            _configured_click_point=lambda key: (83, 77),
            _auto_ready=lambda: True, _auto_tap_base=Mock(),
            _find_special_equipment_button=Mock(return_value=((530, 397), .99)),
            _find_team_start_battle_button=Mock(return_value=((733, 397), .99, 'button')),
            _auto_team_build_batch_plan=Mock(side_effect=AssertionError('No rescan after three teams are complete')),
            _auto_team_multi_boss_mode=True,
            engine=SimpleNamespace(
                special_equipment_done=False,
                detect_selected_team_slot_occupancy=lambda _: list(range(1, len(self.selected)+1)),
                detect_selected_team_members=lambda _: selected_members(self.selected)))
        for method in ('_confirmed_boss_active_team', '_boss_team_tab_point', '_auto_multi_boss_finish_formation'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))

    @staticmethod
    def frame(active):
        frame = np.full((469, 833, 3), 30, dtype=np.uint8)
        active = (active,) if isinstance(active, int) else active
        for team, cx in enumerate((83, 185, 289), 1):
            cv2.rectangle(frame, (cx - 40, 63), (cx + 40, 89),
                          (35, 210, 245) if team in active else (245, 245, 245), -1)
            cv2.putText(frame, str(team), (cx - 5, 84), cv2.FONT_HERSHEY_SIMPLEX, .55, (20, 20, 20), 1)
        for cx in (135, 238):
            cv2.rectangle(frame, (cx - 3, 72), (cx + 3, 80), (0, 150, 255), -1)
        return frame

    def observe(self, frame, count=2):
        for _ in range(count):
            result = {'state': 'team_setup'}
            App._apply_boss_team_tab_guard(self.app, frame, result)
        return result

    def test_user_screenshot_is_team_two(self):
        self.assertEqual(App._detect_boss_active_team(self.reference), 2)
        result = self.observe(self.reference)
        self.assertEqual(result['boss_active_team_confirmed'], 2)
        self.assertTrue(any('当前队伍2' in row for row in result['details']))

    def test_each_of_three_top_tabs_is_recognized(self):
        for team in (1, 2, 3):
            self.assertEqual(App._detect_boss_active_team(self.frame(team)), team)

    def test_arrows_and_multiple_highlights_do_not_choose_a_team(self):
        for active in ((), (1, 2), (1, 2, 3)):
            self.assertEqual(App._detect_boss_active_team(self.frame(active)), 0)

    def test_bottom_buttons_or_animated_characters_cannot_change_top_team(self):
        frame = self.frame(2)
        frame[110:] = (35, 210, 245)
        self.assertEqual(App._detect_boss_active_team(frame), 2)

    def test_non_team_game_pages_have_no_selected_team(self):
        base = Path(__file__).parent / 'fixtures'
        for name in ('route_map_10202.png', 'battle_win_before_role_choice.png', 'battle_role_choice.png'):
            self.assertEqual(App._detect_boss_active_team(cv_imread_unicode(str(base / name))), 0)

    def test_switch_needs_two_current_frames_and_never_uses_cached_team(self):
        self.observe(self.frame(1))
        result = self.observe(self.frame(2), count=1)
        self.assertEqual(result['boss_active_team_confirmed'], 0)
        result = self.observe(self.frame(2), count=1)
        self.assertEqual(self.app._confirmed_boss_active_team(self.frame(2), result), 2)
        self.assertEqual(self.app._confirmed_boss_active_team(self.frame(3), result), 0)

    def test_unknown_or_departure_invalidates_previous_confirmation(self):
        self.observe(self.frame(2))
        result = self.observe(self.frame(()), count=1)
        self.assertEqual(result['boss_active_team_confirmed'], 0)
        App._apply_boss_team_tab_guard(self.app, self.frame(2), {'state': 'unknown'})
        self.assertEqual(self.observe(self.frame(2), count=1)['boss_active_team_confirmed'], 0)

    def test_third_team_completion_does_not_loop_back_into_team_two(self):
        self.selected = list('abcde')
        self.app._auto_team_batch_plan_ready = True
        self.app._auto_team_batch_plan = []
        self.app._auto_team_batch_cursor = 0
        self.app._auto_team_confirmed_slot_count = 5
        third = self.frame(3)
        result = dict(self.observe(third), team_selected_slot_count=5)
        with patch('liming_maze_assistant.time.monotonic', return_value=10):
            handled, action = App._auto_team_batch_selection_step(self.app, 'device', third, result,
                                                                 ['a', 'b', 'c', 'd', 'e'], True)
        self.assertTrue(handled)
        self.assertTrue(self.app._auto_team_multi_boss_formation_complete)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (83, 77))
        first = self.frame(1)
        result = self.observe(first)
        with patch('liming_maze_assistant.time.monotonic', return_value=11):
            App._auto_team_batch_selection_step(self.app, 'device', first, result, [], True)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (530, 397))
        self.app._find_team_start_battle_button.assert_not_called()
        self.app._auto_team_build_batch_plan.assert_not_called()

    def test_after_equipment_switch_to_team_three_before_starting(self):
        self.app.engine.special_equipment_done = True
        first = self.frame(1)
        with patch('liming_maze_assistant.time.monotonic', return_value=10):
            self.app._auto_multi_boss_finish_formation('device', first, self.observe(first), True)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (289, 77))
        self.app._find_team_start_battle_button.assert_not_called()
        third = self.frame(3)
        with patch('liming_maze_assistant.time.monotonic', return_value=11):
            self.assertIsNone(self.app._auto_multi_boss_finish_formation('device', third, self.observe(third, 1), True))
            self.app._auto_multi_boss_finish_formation('device', third, self.observe(third, 1), True)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (733, 397))
        self.assertTrue(self.app._auto_battle_running_lock)

    def test_equipment_disabled_can_start_only_from_confirmed_team_three(self):
        third = self.frame(3)
        self.app._auto_multi_boss_finish_formation('device', third, self.observe(third), False)
        self.app._find_special_equipment_button.assert_not_called()
        self.assertTrue(self.app._auto_battle_running_lock)


if __name__ == '__main__':
    unittest.main()
