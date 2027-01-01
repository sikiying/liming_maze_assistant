"""Original-service plans replace native weights while existing UI guards remain."""
from copy import deepcopy
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import time

from decision_source import decision_source_label
from lanly_integration import build_team_state, enabled
from liming_maze_assistant import App
import tests.test_api_team_roster as api_harness
import tests.test_battle_retreat_flow as failure_harness


class DecisionSourceConsistencyTests(unittest.TestCase):
    def test_missing_or_invalid_source_uses_same_lanly_default_as_button(self):
        for monitor in ({}, {'team_decision_source':None}, {'team_decision_source':'unsupported'}):
            with self.subTest(monitor=monitor):
                self.assertTrue(enabled(SimpleNamespace(data={'monitor':monitor})))
                self.assertEqual(decision_source_label(monitor.get('team_decision_source')), '决策：Lanly109')
        self.assertTrue(enabled(SimpleNamespace(data={})))

    def test_explicit_native_remains_native_in_engine_and_button(self):
        for value in ('native', ' NATIVE '):
            self.assertFalse(enabled(SimpleNamespace(data={'monitor':{'team_decision_source':value}})))
            self.assertEqual(decision_source_label(value), '决策：内置')

    def test_lanly_case_and_whitespace_aliases_match_button(self):
        for value in ('lanly109', ' LANLY109 ', 'Lanly109'):
            self.assertTrue(enabled(SimpleNamespace(data={'monitor':{'team_decision_source':value}})))
            self.assertEqual(decision_source_label(value), '决策：Lanly109')


class LanlyFormationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        api_harness.ApiFormationTests.setUpClass()

    def setUp(self):
        # Compose the existing frame/controller harness rather than inheriting
        # and running its entire native test suite a second time.
        self.flow = api_harness.ApiFormationTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.app, self.engine, self.cfg = self.flow.app, self.flow.engine, self.flow.cfg
        self.cfg.data['monitor']['team_decision_source'] = 'lanly109'
        self.cfg.data.setdefault('autopcr', {})['difficulty'] = 5
        self.engine.current_api_team_roster['decisionContext'] = {
            'relicsComplete': True, 'ownedRelicIds': [40001], 'gold': 1234, 'difficulty': 5}
        self.planner = Mock()
        self.enterContext(patch.object(self.engine, '_lanly_planner', self.planner, create=True))
        self.enterContext(patch.object(self.engine, '_lanly_current_plan', None, create=True))
        self.choose([list(range(5))])
        for name in ('_auto_team_party_count', '_on_team_decision_source_changed'):
            setattr(self.app, name, MethodType(getattr(App, name), self.app))

    def choose(self, groups):
        self.planner.poll.return_value = {
            'action': 'team',
            'parties': [[self.flow.roles[index]['db_unit_id'] for index in group] for group in groups]}
        return [[self.flow.roles[index]['name'] for index in group] for group in groups]

    def expand_boss(self, region=5):
        self.flow.roles.extend(dict(name=f'接口角色{index}', db_unit_id=100001+100*index,
                                    attr='火', profession='输出', weight=100-10*index)
                               for index in range(6, 17))
        self.engine.current_api_team_roster['ownedUnits'] = [
            dict(unitId=role['db_unit_id'], unitType=1) for role in self.flow.roles]
        self.engine.current_api_progress_context['area'] = region
        self.engine.current_api_battle_quest['kind'] = 'boss'

    def started(self):
        action, result = self.flow.control()
        self.assertIn('开始战斗', action)
        self.assertTrue(self.app._lanly_started_attempt)
        return deepcopy(self.app._lanly_started_attempt)

    def test_upstream_ids_override_native_role_weights_and_presets(self):
        expected = self.choose([[1, 2, 3, 4, 5]])[0]
        result = self.flow.result()
        self.assertEqual(result['team_target_names'], expected)
        self.assertNotIn(self.flow.roles[0]['name'], result['team_target_names'])
        self.assertFalse(result['team_api_lineup_unchanged'])
        self.assertEqual(result['team_decision_source'], 'lanly109')
        uid, state = self.planner.poll.call_args.args
        self.assertGreater(uid, 0)
        self.assertEqual(state['owned_relic_ids'], [40001])
        self.assertEqual(state['gold'], 1234)
        self.assertEqual(self.planner.poll.call_args.kwargs['run_token'], 'test-run')

    def test_pending_error_manual_and_noop_block_preclear_old_completion_and_start(self):
        self.engine.special_equipment_done = True
        self.app._auto_retry_preserve_team = True
        self.app._auto_team_multi_boss_formation_complete = True
        for action in ('pending', 'error', 'manual', 'noop'):
            with self.subTest(action=action):
                self.planner.poll.return_value = {'action': action, 'message': action}
                self.app._auto_tap_base.reset_mock()
                self.app._start_team_preclear_burst.reset_mock()
                self.app._find_team_start_battle_button.reset_mock()
                emitted, result = self.flow.control()
                self.assertIsNone(emitted)
                self.assertTrue(result['team_decision_blocked'])
                self.assertEqual(result['team_target_names'], [])
                self.app._auto_tap_base.assert_not_called()
                self.app._start_team_preclear_burst.assert_not_called()
                self.app._find_team_start_battle_button.assert_not_called()

    def test_pending_to_ready_race_waits_for_a_complete_new_frame_before_preclear(self):
        ready = deepcopy(self.planner.poll.return_value)
        self.planner.poll.side_effect = [{'action': 'pending', 'message': '正在计算'}, ready]
        action, result = self.flow.control()
        self.assertIsNone(action)
        self.assertTrue(result['team_decision_blocked'])
        self.app._auto_tap_base.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._find_team_start_battle_button.assert_not_called()

    def test_lanly_boss_three_parties_keep_exact_grouping_instead_of_weight_slicing(self):
        self.expand_boss()
        expected = self.choose([[16, 14, 12, 10, 8], [15, 13, 11, 9, 7], [6, 5, 4, 3, 2]])
        result = self.flow.result()
        self.assertEqual(result['team_decision_parties'], expected)
        self.assertEqual(App._auto_team_build_multi_boss_targets(self.app, ['wrong-native-first']), expected)
        self.assertEqual(App._auto_team_party_count(self.app), 3)
        self.assertTrue(App._auto_team_is_multi_boss_room(self.app))
        self.assertEqual(self.planner.poll.call_args.args[1]['party_count'], 3)

    def test_unmapped_api_pool_cannot_fall_back_to_ex_old_team_or_visual_plan(self):
        self.app._auto_ex_direct_start_without_counter = True
        with patch.object(self.engine, '_api_owned_team_roles', return_value=None):
            result = self.flow.result()
        self.assertTrue(result['team_decision_blocked'])
        self.assertIn('头像角色表', result['operation'])
        self.assertIsNone(App._auto_control(self.app, 'mock-device', self.flow.frame, result))
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._find_team_start_battle_button.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_third_boss_two_parties_drive_two_team_count(self):
        self.expand_boss(region=3)
        expected = self.choose([[10, 8, 6, 4, 2], [9, 7, 5, 3, 1]])
        self.flow.result()
        self.assertEqual(App._auto_team_party_count(self.app), 2)
        self.assertTrue(App._auto_team_is_multi_boss_room(self.app))
        self.assertEqual(App._auto_team_build_multi_boss_targets(self.app, []), expected)
        self.choose([[10, 8, 6, 4, 2]])
        self.flow.result()
        self.assertEqual(App._auto_team_party_count(self.app), 1)
        self.assertFalse(App._auto_team_is_multi_boss_room(self.app))

    def test_failed_actual_started_formation_is_recorded_once_until_new_decision(self):
        attempt = self.started()
        self.planner.poll.return_value = {'action': 'pending', 'message': '正在换队'}
        for _ in range(5):
            self.assertEqual(App._lanly_failure_decision(self.app)['action'], 'pending')
        self.planner.record_attempt.assert_called_once_with(
            attempt['uid'], attempt['state'], attempt['parties'],
            outcome='defeat', event_id=attempt['event_id'])
        self.choose([[1, 2, 3, 4, 5]])
        self.assertEqual(App._lanly_failure_decision(self.app)['action'], 'team')
        self.planner.record_attempt.assert_called_once()
        result = self.flow.result()
        self.assertEqual(result['team_target_names'], [role['name'] for role in self.flow.roles[1:]])
        self.assertTrue(App._battle_failure_allow_reteam(self.app))

    def test_unstarted_recommendation_and_other_run_cannot_be_recorded_as_defeated(self):
        self.flow.result()
        self.assertEqual(App._lanly_failure_decision(self.app)['action'], 'error')
        self.planner.record_attempt.assert_not_called()
        self.started()
        self.engine.current_api_team_roster['runToken'] = 'different-run'
        self.assertEqual(App._lanly_failure_decision(self.app)['action'], 'error')
        self.planner.record_attempt.assert_not_called()

    def test_changed_current_quest_cannot_attribute_an_old_started_party_as_a_new_loss(self):
        self.started()
        self.engine.current_api_battle_quest['questId'] += 1
        self.assertEqual(App._lanly_failure_decision(self.app)['action'], 'error')
        self.planner.record_attempt.assert_not_called()

    def test_unsent_start_click_does_not_create_actual_attempt_evidence(self):
        self.flow.result()
        self.app._send_automatic_input.return_value = False
        self.assertFalse(self.app._auto_tap_base('mock-device', self.flow.frame, 720, 397, '开始战斗'))
        self.assertFalse(getattr(self.app, '_lanly_started_attempt', None))
        self.assertEqual(App._lanly_failure_decision(self.app)['action'], 'error')
        self.planner.record_attempt.assert_not_called()

    def test_future_nan_or_infinite_quest_snapshot_blocks_before_model(self):
        for stamp in (time.time()+60, float('nan'), float('inf')):
            with self.subTest(stamp=stamp):
                self.engine.current_api_battle_quest['observedAt'] = stamp
                self.planner.poll.reset_mock()
                result = self.flow.result()
                self.assertTrue(result['team_decision_blocked'])
                self.planner.poll.assert_not_called()
    def test_source_change_invalidates_async_plan_and_blocks_old_tap_until_controller_resets(self):
        self.flow.result()
        self.assertTrue(self.engine._lanly_current_plan)
        App._on_team_decision_source_changed(self.app, 'lanly109', 'native')
        self.planner.invalidate.assert_called_once()
        self.assertIsNone(self.engine._lanly_current_plan)
        self.assertTrue(self.app._team_source_change_pending)
        self.app._auto_tap_base.reset_mock()
        self.assertFalse(self.app._auto_tap_base('mock-device', self.flow.frame, 720, 397, '旧计划开始战斗'))
        self.app._send_automatic_input.reset_mock()
        self.cfg.data['monitor']['team_decision_source'] = 'native'
        result = failure_harness.BattleRetreatFlowTests.ready('team_setup')
        self.assertIsNone(App._auto_control(self.app, 'mock-device', self.flow.frame, result))
        self.assertIn('决策来源已切换', result['operation'])
        self.app._send_automatic_input.assert_not_called()

    def test_incomplete_relic_or_cross_run_roster_blocks_before_planner_call(self):
        for broken in ('relics', 'run'):
            with self.subTest(broken=broken):
                self.planner.poll.reset_mock()
                if broken == 'relics':
                    self.engine.current_api_team_roster['decisionContext']['relicsComplete'] = False
                else:
                    self.engine.current_api_team_roster['decisionContext']['relicsComplete'] = True
                    self.engine.current_api_team_roster['enterId'] += 1
                result = self.flow.result()
                self.assertTrue(result['team_decision_blocked'])
                self.planner.poll.assert_not_called()

    def failure_control(self, decision):
        self.planner.poll.return_value = decision
        frame = failure_harness.BattleRetreatFlowTests.frames['battle_failure']
        result = failure_harness.BattleRetreatFlowTests.ready('battle_failure')
        with patch.object(self.app, '_battle_action_button_ready', return_value=True):
            action = App._auto_control(self.app, 'mock-device', frame, result)
        return action, result

    def test_failure_pending_manual_noop_error_never_click_retry(self):
        self.started()
        self.app._auto_tap_base.reset_mock()
        for action in ('pending', 'manual', 'noop', 'error'):
            with self.subTest(action=action):
                emitted, result = self.failure_control({'action': action, 'message': action})
                self.assertIsNone(emitted)
                self.app._auto_tap_base.assert_not_called()
        self.planner.record_attempt.assert_called_once()

    def test_backend_retry_run_uses_end_button_even_below_local_retry_limit(self):
        self.started()
        self.app._auto_tap_base.reset_mock()
        self.app._configured_click_point = lambda key: {
            'battle_failure_retry': (720, 429), 'battle_failure_end': (516, 429)}[key]
        # The backend changes Retry to End. The controller must first wait
        # for a fresh End-button stability observation before it may click.
        action, result = self.failure_control({'action': 'retry_run'})
        self.assertIsNone(action)
        self.app._auto_tap_base.assert_not_called()
        action, result = self.failure_control({'action': 'retry_run'})
        self.assertIn('结束', action)
        self.assertTrue(self.app._auto_retreat_after_failures)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (516, 429))


if __name__ == '__main__':
    unittest.main()
