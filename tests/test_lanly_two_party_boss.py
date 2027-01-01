"""Two recommended Boss parties still use the game's third page to start.

The real page-two fixture shows a blue `队伍3` navigation control. The other
pages are deliberately synthetic tab observations, not captured game pages.
All input is mocked; no game, ADB or model service is started.
"""
from copy import deepcopy
from types import MethodType
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App
import tests.test_boss_team_tabs as tab_harness
import tests.test_boss_team_flow as flow_harness


class TwoPartyBossNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tab_harness.BossTeamTabTests.setUpClass()
        cls.reference = tab_harness.BossTeamTabTests.reference

    def setUp(self):
        self.harness = tab_harness.BossTeamTabTests()
        self.harness.setUp()
        self.app = self.harness.app
        self.app.cfg.data['monitor']['team_decision_source'] = 'lanly109'
        self.groups = [list('ABCDE'), list('FGHIJ')]
        self.app.engine._lanly_current_plan = dict(
            parties=[list(range(1, 6)), list(range(6, 11))], groups=deepcopy(self.groups))
        self.app._auto_team_multi_boss_targets = deepcopy(self.groups)
        # Most cases start after both selected parties have already been checked.
        self.app._auto_team_boss_preclear_all_completed = True
        self.app._verified_boss_parties = {i: tuple(group) for i, group in enumerate(self.groups, 1)}
        self.app._auto_team_build_batch_plan = Mock(side_effect=AssertionError('No third party or rescan'))
        self.app._auto_team_batch_plan_ready = True
        self.app._auto_team_batch_plan = []
        self.app._auto_team_batch_cursor = 0
        self.app._auto_team_confirmed_slot_count = 5
        self.app._auto_team_selected_names = set()
        self.app._auto_team_committed_names = set()
        self.clock = 10.
        self.enterContext(patch.object(App._auto_multi_boss_finish_formation.__globals__['time'],
                                      'monotonic', side_effect=lambda: self.clock))

    def observation(self, team, *, slots=5, confirmations=2):
        frame = tab_harness.BossTeamTabTests.frame(team)
        self.harness.selected = self.groups[team - 1][:slots] if team in (1, 2) else []
        result = self.harness.observe(frame, count=confirmations)
        result['team_selected_slot_count'] = slots
        return frame, result

    def finish(self, team, *, auto_equip=False, slots=5):
        self.clock += 1.
        frame, result = self.observation(team, slots=slots)
        action = self.app._auto_multi_boss_finish_formation('device', frame, result, auto_equip)
        return action, result

    def assert_exact_two_groups(self):
        self.assertEqual(App._auto_team_party_count(self.app), 2)
        self.assertEqual(self.app.engine._lanly_current_plan['parties'],
                         [list(range(1, 6)), list(range(6, 11))])
        self.assertEqual(self.app._auto_team_multi_boss_targets, self.groups)
        self.app._auto_team_build_batch_plan.assert_not_called()

    def use_real_tap_controller(self):
        self.app._auto_tap_base = MethodType(App._auto_tap_base, self.app)
        self.app._send_automatic_input = Mock(return_value=True)
        self.app._base_to_device = App._base_to_device
        self.app._invalidate_fast_reuse = Mock()
        self.app._reset_team_frame_stability = Mock()
        self.app._reset_auto_action_guard = Mock()
        self.app.log = Mock()
        self.app._lanly_started_attempt = None

    def test_generic_start_on_second_page_navigates_without_recording_attempt(self):
        self.use_real_tap_controller()
        self.harness.selected = self.groups[1]
        self.harness.observe(self.reference)
        action = App._auto_team_start_battle(self.app, 'device', self.reference,
                                            '失败重试保留当前队伍：直接开始战斗')
        self.assertIsNone(action)
        expected = App._base_to_device(self.reference, 289, 77)
        self.app._send_automatic_input.assert_called_once_with('tap', 'device', *expected)
        self.app._find_team_start_battle_button.assert_not_called()
        self.assertIsNone(self.app._lanly_started_attempt)
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))

    def test_generic_start_requires_two_current_third_page_observations(self):
        self.use_real_tap_controller()
        third, _ = self.observation(3, slots=0, confirmations=1)
        self.assertIsNone(App._auto_team_start_battle(self.app, 'device', third, 'Boss开始战斗'))
        self.app._send_automatic_input.assert_not_called()
        self.harness.observe(third, count=1)
        action = App._auto_team_start_battle(self.app, 'device', third, 'Boss开始战斗')
        self.assertIn('开始战斗', action)
        self.app._send_automatic_input.assert_called_once_with('tap', 'device', 733, 397)
        self.assertTrue(self.app._auto_battle_running_lock)
        self.assertEqual(self.app._lanly_started_attempt['parties'],
                         [list(range(1, 6)), list(range(6, 11))])
        self.assert_exact_two_groups()

    def test_generic_start_with_ambiguous_boss_tabs_or_rejected_input_is_blocked(self):
        self.use_real_tap_controller()
        ambiguous, _ = self.observation((1, 2))
        self.assertIsNone(App._auto_team_start_battle(self.app, 'device', ambiguous, 'Boss开始战斗'))
        self.app._send_automatic_input.assert_not_called()
        third, _ = self.observation(3, slots=0)
        self.app._send_automatic_input.return_value = False
        self.assertIsNone(App._auto_team_start_battle(self.app, 'device', third, 'Boss开始战斗'))
        self.assertIsNone(self.app._lanly_started_attempt)
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))

    def test_actual_second_page_blue_navigation_does_not_arm_battle_lock(self):
        # Page two has a blue next-page control; color is not a start signal.
        self.app._find_large_blue_action_button = App._find_large_blue_action_button
        self.app._configured_click_point = lambda _key: (733, 397)
        self.app._find_team_start_battle_button = MethodType(App._find_team_start_battle_button, self.app)
        point, score, source = self.app._find_team_start_battle_button(self.reference)
        self.assertEqual(App._detect_boss_active_team(self.reference), 2)
        self.assertGreater(score, .8)
        self.assertIn('blue-contour', source)
        self.assertGreater(point[0], 680)
        result = self.harness.observe(self.reference)
        self.app._auto_multi_boss_finish_formation('device', self.reference, result, False)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (289, 77))
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))
        self.assert_exact_two_groups()

    def test_two_full_groups_then_empty_third_page_start_without_third_party(self):
        self.app._verified_boss_parties.clear()
        first, result = self.observation(1)
        handled, _ = App._auto_team_batch_selection_step(
            self.app, 'device', first, result, self.groups[0], False)
        self.assertTrue(handled)
        self.assertEqual(self.app._auto_team_multi_boss_pending_team, 2)
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))
        # The second group's completed batch is confirmed independently.
        self.app._auto_team_batch_plan_ready = True
        self.app._auto_team_confirmed_slot_count = 5
        self.app._auto_team_multi_boss_pending_team = 0
        second, result = self.observation(2)
        self.clock += 1.
        App._auto_team_batch_selection_step(self.app, 'device', second, result, self.groups[1], False)
        self.assertTrue(self.app._auto_team_multi_boss_formation_complete)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (289, 77))
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))
        # Third page stays empty; completed phase must not ask for five roles.
        third, result = self.observation(3, slots=0)
        self.clock += 1.
        handled, action = App._auto_team_batch_selection_step(self.app, 'device', third, result, [], False)
        self.assertTrue(handled)
        self.assertIn('开始战斗', action)
        self.assertTrue(self.app._auto_battle_running_lock)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (733, 397))
        self.assert_exact_two_groups()

    def test_equipment_returns_to_first_then_starts_from_empty_third(self):
        self.finish(2, auto_equip=True)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (83, 77))
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))
        self.finish(1, auto_equip=True)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (530, 397))
        self.app.engine.special_equipment_done = True
        self.finish(1, auto_equip=True)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (289, 77))
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))
        self.finish(3, auto_equip=True, slots=0)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (733, 397))
        self.assertTrue(self.app._auto_battle_running_lock)
        self.assert_exact_two_groups()

    def test_unconfirmed_or_ambiguous_tab_never_navigates_or_arms_battle(self):
        for active in ((), (1, 2), (1, 2, 3)):
            frame, result = self.observation(active)
            self.app._auto_multi_boss_finish_formation('device', frame, result, False)
        frame, result = self.observation(3, confirmations=1)
        self.app._auto_multi_boss_finish_formation('device', frame, result, False)
        self.app._auto_tap_base.assert_not_called()
        self.app._find_team_start_battle_button.assert_not_called()
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))

    def test_failed_start_retry_preserves_two_groups_and_stays_on_third(self):
        self.app.engine.special_equipment_done = True
        self.app._auto_team_multi_boss_formation_complete = True
        self.app._auto_retry_preserve_team = True
        for _ in range(3):
            # Emulate an ineffective start releasing the prelock. No actual
            # battle result is invented and no input is sent outside this mock.
            self.app._auto_battle_running_lock = False
            self.finish(3, auto_equip=True, slots=0)
            self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (733, 397))
            self.assertTrue(self.app._auto_battle_running_lock)
        self.assertFalse(any(call.args[2:4] == (185, 77)
                             for call in self.app._auto_tap_base.call_args_list))
        self.assert_exact_two_groups()


class SinglePartyBossStartFlowTests(unittest.TestCase):
    """A single filled party must also leave the editor for the third page."""

    setUpClass = classmethod(flow_harness.BossTeamFlowTests.setUpClass.__func__)
    scan = flow_harness.BossTeamFlowTests.scan
    control = flow_harness.BossTeamFlowTests.control
    ready_for_selection = flow_harness.BossTeamFlowTests.ready_for_selection

    def setUp(self):
        flow_harness.BossTeamFlowTests.setUp(self)
        self.app.cfg.data['monitor']['auto_special_equipment'] = False
        self.app._auto_team_is_multi_boss_room = lambda *_: False
        self.ready_for_selection()
        self.app._auto_team_multi_boss_mode = False
        self.app._auto_team_boss_layout = True
        self.app._auto_team_target_signature = tuple(self.names[:5])
        self.app._auto_team_batch_plan_ready = True
        self.app._auto_team_batch_plan = []
        self.app._auto_team_batch_cursor = 0
        self.app._auto_team_confirmed_slot_count = 5

    def request_third_page(self):
        self.control(1, occupied=5)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (289, 77))
        self.assertTrue(self.app._auto_team_start_tab_pending)
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))
        self.app._find_special_equipment_button.assert_not_called()

    def test_completed_single_party_without_equipment_starts_on_empty_third_page(self):
        self.request_third_page()
        self.control(3, occupied=0)
        self.assertEqual([call.args[2:4] for call in self.app._auto_tap_base.call_args_list],
                         [(289, 77), (733, 397)])
        self.assertTrue(self.app._auto_battle_running_lock)
        self.assertFalse(self.app._auto_team_start_tab_pending)
        self.app._auto_team_run_page11_sequence_scan.assert_not_called()

    def test_rejected_tab_input_does_not_enter_pending_start_phase(self):
        self.app._auto_tap_base.return_value = False
        self.control(1, occupied=5)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (289, 77))
        self.assertFalse(self.app._auto_team_start_tab_pending)
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))

    def test_reset_revokes_pending_start_navigation(self):
        self.request_third_page()
        before = self.app._auto_tap_base.call_count
        self.app._reset_auto_team_session()
        self.assertFalse(self.app._auto_team_start_tab_pending)
        self.assertEqual(self.app._auto_tap_base.call_count, before)
        self.app._find_special_equipment_button.assert_not_called()

    def test_pause_during_single_party_start_navigation_never_clicks_start(self):
        self.request_third_page()
        before = self.app._auto_tap_base.call_count
        self.app._recognition_paused = True
        self.control(3, occupied=0)
        self.assertEqual(self.app._auto_tap_base.call_count, before)
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))

    def test_stop_during_single_party_start_navigation_never_clicks_start(self):
        self.request_third_page()
        before = self.app._auto_tap_base.call_count
        self.app.stop_event.set()
        self.control(3, occupied=0)
        self.assertEqual(self.app._auto_tap_base.call_count, before)
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))

    def test_rejected_start_input_does_not_arm_lock_or_restart_editing(self):
        self.request_third_page()
        self.app._auto_tap_base.return_value = False
        self.control(3, occupied=0)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (733, 397))
        self.assertFalse(getattr(self.app, '_auto_battle_running_lock', False))
        self.app._auto_team_run_page11_sequence_scan.assert_not_called()


if __name__ == '__main__':
    unittest.main()
