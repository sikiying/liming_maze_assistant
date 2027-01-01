"""Controller review regressions: source switches, identity and Boss counts."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from liming_maze_assistant import App


class LanlyControllerReviewTests(unittest.TestCase):
    def make_app(self):
        state = dict(enter_id=42, block_id=30101, quest_id=770330101)
        planner = Mock()
        planner.poll.return_value = {'action': 'pending'}
        engine = SimpleNamespace(
            _lanly_planner=planner,
            _lanly_current_plan={'parties': [[1, 2, 3, 4, 5], [6, 7, 8, 9, 10]],
                                 'groups': [['A', 'B', 'C', 'D', 'E'], ['F', 'G', 'H', 'I', 'J']]},
            current_api_team_roster={'runToken': 'this-run'},
            _api_progress_snapshot=Mock(return_value={'enterId': 42, 'blockId': 30101}),
            _api_battle_quest_snapshot=Mock(return_value={'questId': 770330101, 'kind': 'boss'}),
            special_equipment_done=True)
        return SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {'team_decision_source': 'lanly109'}}),
            engine=engine, stop_event=threading.Event(), _auto_input_lock=threading.RLock(),
            _lanly_started_attempt=dict(uid=1, state=state, parties=[[1, 2, 3, 4, 5]],
                                        run_token='this-run', event_id='one-battle'),
            _auto_ready=lambda: True, _confirmed_boss_active_team=Mock(return_value=2),
            _find_team_start_battle_button=Mock(return_value=((733, 397), .99, 'test')),
            _boss_team_tab_point=Mock(side_effect=lambda team: {1: (83, 77), 2: (185, 77), 3: (289, 77)}[team]),
            _auto_tap_base=Mock(return_value=True), adb=Mock(), log=Mock())

    def test_source_switch_invalidates_old_plan_and_attempt_before_next_input(self):
        app = self.make_app()
        App._on_team_decision_source_changed(app, 'native', 'lanly109')
        self.assertTrue(app._team_source_change_pending)
        self.assertIsNone(app._lanly_started_attempt)
        self.assertIsNone(app.engine._lanly_current_plan)
        app.engine._lanly_planner.invalidate.assert_called_once()
        for method, values in (('tap', (100, 200)), ('swipe', (100, 200, 100, 300, 520))):
            self.assertFalse(App._send_automatic_input(app, method, 'device', *values))
        app.adb.tap.assert_not_called()
        app.adb.swipe.assert_not_called()

    def test_failure_without_started_attempt_does_not_make_up_failure_history(self):
        app = self.make_app()
        app._lanly_started_attempt = None
        self.assertEqual(App._lanly_failure_decision(app)['action'], 'error')
        app.engine._lanly_planner.record_attempt.assert_not_called()
        app.engine._lanly_planner.poll.assert_not_called()

    def test_failure_from_another_run_node_or_quest_cannot_poison_previous_attempt(self):
        for field in ('run', 'enter', 'block', 'quest'):
            with self.subTest(field=field):
                app = self.make_app()
                if field == 'run':
                    app.engine.current_api_team_roster['runToken'] = 'next-run'
                elif field in ('enter', 'block'):
                    app.engine._api_progress_snapshot.return_value[
                        'enterId' if field == 'enter' else 'blockId'] += 1
                else:
                    app.engine._api_battle_quest_snapshot.return_value['questId'] += 1
                self.assertEqual(App._lanly_failure_decision(app)['action'], 'error')
                app.engine._lanly_planner.record_attempt.assert_not_called()
                app.engine._lanly_planner.poll.assert_not_called()

    def test_one_failure_panel_is_recorded_once_while_waiting_for_replacement(self):
        app = self.make_app()
        for _ in range(5):
            self.assertEqual(App._lanly_failure_decision(app)['action'], 'pending')
        app.engine._lanly_planner.record_attempt.assert_called_once_with(
            1, app._lanly_started_attempt['state'], [[1, 2, 3, 4, 5]],
            outcome='defeat', event_id='one-battle')
        self.assertEqual(app.engine._lanly_planner.poll.call_count, 5)

    def test_pending_or_failed_decision_cannot_execute_old_native_targets(self):
        for action in ('pending', 'error', 'noop', 'manual'):
            with self.subTest(action=action):
                app = self.make_app()
                app.engine._lanly_team_plan = Mock(return_value={'action': action, 'message': 'waiting'})
                result = {'state': 'team_setup', 'team_target_names': ['stale-native-team']}
                self.assertIsNone(App._auto_control(app, 'device', None, result))
                app._auto_tap_base.assert_not_called()
                self.assertTrue(result['team_decision_blocked'])

    def test_two_party_boss_navigates_to_third_ui_tab_without_arming_battle(self):
        app = self.make_app()
        self.assertEqual(App._auto_team_party_count(app), 2)
        action = App._auto_multi_boss_finish_formation(app, 'device', None, {}, auto_equip=False)
        self.assertIsInstance(action, str)
        app._boss_team_tab_point.assert_called_once_with(3)
        app._find_team_start_battle_button.assert_not_called()
        self.assertFalse(getattr(app, '_auto_battle_running_lock', False))
        self.assertEqual(App._auto_team_party_count(app), 2)

    def test_lanly_boss_groups_use_same_normalized_names_as_avatar_observations(self):
        app = self.make_app()
        app.engine._lanly_current_plan['groups'] = [['佩可莉姆（公主）', '  凯露  ']]
        self.assertEqual(App._auto_team_build_multi_boss_targets(app, []),
                         [['佩可莉姆(公主)', '凯露']])


if __name__ == '__main__':
    unittest.main()
