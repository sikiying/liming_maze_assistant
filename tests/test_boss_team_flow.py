"""Exercise the real controller across Boss team changes and scan recovery."""
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import tests.test_battle_retreat_flow as harness
import tests.test_boss_team_tabs as tab_harness
from liming_maze_assistant import App


class BossTeamFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.BattleRetreatFlowTests.setUpClass()

    def setUp(self):
        base = harness.BattleRetreatFlowTests()
        base.setUp()
        self.app, self.engine = base.app, base.engine
        self.selected = []
        self.enterContext(patch.object(self.engine, 'detect_selected_team_slot_occupancy',
                                       side_effect=lambda _: list(range(1, len(self.selected)+1))))
        self.enterContext(patch.object(self.engine, 'detect_selected_team_members',
                                       side_effect=lambda _: tab_harness.selected_members(self.selected)))
        self.engine.reset_team_role_scan()
        self.engine.special_equipment_done = False
        self.app.cfg.data['monitor'].update(auto_team_operation=True, auto_special_equipment=True)
        self.app._auto_initial_session_active = False
        self.app._auto_team_selected_names = set()
        self.app._auto_team_committed_names = set()
        self.app._auto_team_click_failures = {}
        self.app._configured_click_point = lambda key: (83, 77)
        self.app._auto_team_is_boss_room = lambda *_: True
        self.app._auto_team_is_multi_boss_room = lambda *_: True
        self.app._auto_team_preclear_ready = lambda: True
        self.app._start_team_preclear_burst = Mock()
        self.app._team_test_pull_to_top = Mock()
        self.app._find_team_start_battle_button = Mock(return_value=((733, 397), .99, 'test'))
        self.app._find_special_equipment_button = Mock(return_value=((530, 397), .99))
        self.app._auto_team_run_page11_sequence_scan = Mock(side_effect=self.scan)
        self.app._boss_team_tab_observation = App._boss_team_tab_observation
        self.app._detect_boss_active_team = App._detect_boss_active_team
        for method in ('_reset_auto_team_session', '_prepare_retry_reteam', '_confirmed_boss_active_team',
                       '_boss_team_tab_point', '_auto_team_preclear_interval_seconds',
                       '_auto_team_schedule_full_rescan', '_auto_team_build_multi_boss_targets',
                       '_auto_team_build_batch_plan', '_auto_team_batch_selection_step',
                       '_auto_multi_boss_finish_formation'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.app._reset_auto_team_session()
        self.enterContext(patch.object(self.engine, 'route_current_target', return_value={'type': 'boss'}))
        self.enterContext(patch.object(self.engine, '_shop_page_visual_dual_anchor', return_value=(False, 0, 0, '')))
        self.now = 100.0
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.now))
        self.names = [f'测试角色{i:02}' for i in range(15)]

    def scan(self, *_):
        roles = [SimpleNamespace(name=name, score=100-i, match_score=.99, excluded=False,
                                 center=(90+(i % 5)*90, 145)) for i, name in enumerate(self.names)]
        self.engine.team_seen_roles = {role.name: role for role in roles}
        self.engine.team_seen_excluded_roles = {}
        self.engine.team_marker_confirmed = set()
        self.engine.team_scan_completed = True
        return {'rows': [dict(global_row=i+1, screen_row=1, count=5, roles=roles[i*5:i*5+5])
                         for i in range(3)], 'boss_mode': True, 'drag_count': 2}

    def control(self, team, occupied=0, observations=2):
        self.now += 1.0
        start = (team - 1) * 5
        self.selected = self.names[start:start + occupied]
        frame = tab_harness.BossTeamTabTests.frame(team)
        result = harness.BattleRetreatFlowTests.ready(
            'team_setup', team_frame_stable=True, team_selected_slot_count=occupied,
            team_selected_occupied_slots=list(range(1, occupied+1)), team_target_names=self.names[:5])
        for _ in range(observations):
            self.app._apply_boss_team_tab_guard(frame, result)
        action = App._auto_control(self.app, 'mock-device', frame, result)
        # The worker concatenates this value into the operation text.
        self.assertTrue(action is None or isinstance(action, str), repr(action))
        if action:
            result['operation'] = '【已执行自动操作】' + action
        return result

    def ready_for_selection(self, team=1):
        self.app._auto_team_session_active = True
        self.app._auto_team_multi_boss_mode = True
        self.app._auto_team_multi_boss_active_team = team
        self.app._auto_team_boss_preclear_all_completed = True
        self.app._auto_team_preclear_done = True
        self.app._auto_team_page11_scan_done = True
        self.app._auto_team_page11_scan_summary = self.scan()
        self.app._auto_team_multi_boss_targets = [self.names[i:i+5] for i in (0, 5, 10)]

    def finish_selection(self, team):
        # Simulate successful clicks and the observed five occupied slots;
        # keep the actual controller and completion/transition state machine.
        self.app._auto_team_batch_cursor = len(self.app._auto_team_batch_plan)
        self.app._auto_team_confirmed_slot_count = 5
        self.control(team, occupied=5)

    def complete_preclear(self, start_team):
        current = start_team
        for _ in range(24):
            count = self.app._auto_tap_base.call_count
            self.control(current)
            if self.app._auto_tap_base.call_count > count:
                point = self.app._auto_tap_base.call_args.args[2:4]
                self.assertIn(point, ((83, 77), (185, 77), (289, 77)))
                current = {(83, 77): 1, (185, 77): 2, (289, 77): 3}[point]
            if self.app._auto_team_preclear_done:
                self.assertEqual(current, 1)
                return
        self.fail('Preclear did not finish within 24 observations')

    def test_entering_at_team_three_preclears_once_then_plans_team_one(self):
        self.complete_preclear(3)
        self.control(1)  # Shared scan.
        self.control(1)  # Build team 1 plan.
        self.assertEqual(self.app._auto_team_multi_boss_active_team, 1)
        self.assertEqual(self.app._auto_team_target_signature, tuple(self.names[:5]))
        self.assertEqual([c.args[2:4] for c in self.app._auto_tap_base.call_args_list],
                         [(83, 77), (185, 77), (289, 77), (83, 77)])

    def test_three_teams_then_equipment_and_start_through_controller(self):
        self.ready_for_selection()
        for team in (1, 2, 3):
            self.control(team)
            self.assertEqual(self.app._auto_team_target_signature, tuple(self.names[(team-1)*5:team*5]))
            self.finish_selection(team)
            if team < 3:
                self.assertEqual(self.app._auto_team_multi_boss_pending_team, team+1)
                count = self.app._auto_tap_base.call_count
                self.control(team, occupied=5)  # Old frame while waiting for the next tab.
                self.assertEqual(self.app._auto_tap_base.call_count, count+1)
                self.assertEqual(self.app._auto_tap_base.call_args.args[2:4],
                                 (185, 77) if team == 1 else (289, 77))
        self.assertTrue(self.app._auto_team_multi_boss_formation_complete)
        self.control(1, occupied=5)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (530, 397))
        self.engine.special_equipment_done = True
        self.control(1, occupied=5)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (289, 77))
        self.control(3, occupied=5)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (733, 397))
        self.assertTrue(self.app._auto_battle_running_lock)
        self.app._auto_team_run_page11_sequence_scan.assert_not_called()

    def test_wrong_highlight_returns_to_planned_team_before_clearing(self):
        self.ready_for_selection(3)
        self.app._auto_team_preclear_done = False
        self.control(1, occupied=5)
        self.app._start_team_preclear_burst.assert_not_called()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (289, 77))
        self.assertEqual(self.app._auto_team_multi_boss_active_team, 3)

    def test_third_team_missing_coordinate_restarts_all_three_consistently(self):
        self.ready_for_selection(3)
        # Missing coordinates are recoverable. A confirmed NPC is a separate exclusion.
        self.engine.team_seen_roles[self.names[10]].center = None
        self.control(3)
        self.assertEqual(self.app._auto_team_full_retry_count, 1)
        self.assertEqual(self.app._auto_team_multi_boss_active_team, 1)
        self.assertEqual(self.app._auto_team_multi_boss_pending_team, 0)
        self.assertTrue(self.app._auto_team_boss_preclear_all_active)
        self.assertFalse(self.app._auto_team_multi_boss_formation_complete)
        self.complete_preclear(3)
        self.control(1)
        self.control(1)
        self.assertEqual(self.app._auto_team_target_signature, tuple(self.names[:5]))
        self.assertEqual(self.app._auto_team_full_retry_count, 1)
        self.assertFalse(self.app._auto_team_boss_preclear_all_active)
        self.assertTrue(self.app._auto_team_batch_plan_ready)

    def test_scan_recovery_has_a_limit_and_cannot_restart_forever(self):
        self.ready_for_selection(3)
        self.assertTrue(self.app._auto_team_schedule_full_rescan('first'))
        self.assertTrue(self.app._auto_team_schedule_full_rescan('second'))
        self.assertFalse(self.app._auto_team_schedule_full_rescan('third'))
        self.assertTrue(self.app._auto_team_selection_halted)
        self.control(3, occupied=5)
        self.app._auto_tap_base.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()

    def test_lost_shared_pool_also_restarts_all_three(self):
        self.ready_for_selection(3)
        self.engine.reset_team_role_scan()
        self.control(3)
        self.assertEqual(self.app._auto_team_multi_boss_active_team, 1)
        self.assertTrue(self.app._auto_team_boss_preclear_all_active)
        self.assertFalse(self.app._auto_team_multi_boss_targets)

    def test_single_team_boss_stays_on_team_one(self):
        self.ready_for_selection()
        self.app._auto_team_multi_boss_mode = False
        self.control(2, occupied=5)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (83, 77))
        self.app._start_team_preclear_burst.assert_not_called()

    def test_preclear_in_progress_returns_status_without_tuple(self):
        self.ready_for_selection()
        self.app._auto_team_preclear_done = False
        self.app._auto_team_preclear_burst_active = True
        self.control(1, occupied=3)
        self.app._auto_tap_base.assert_not_called()

    def test_unconfirmed_highlight_never_changes_or_clears_a_team(self):
        self.ready_for_selection(3)
        self.control(2, occupied=5, observations=1)
        self.app._auto_tap_base.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()


if __name__ == '__main__':
    unittest.main()
