"""Missing relics refresh through real UI anchors with per-device ownership.

Screens come from public regression fixtures. The active-main fixture adds a
controlled pink badge to the real menu. Transport and resulting page changes
are controlled, while the controller, input guards and navigation CV are real.
"""
from copy import deepcopy
from pathlib import Path
import threading
from types import MethodType
import unittest
from unittest.mock import Mock, patch

from lanly_integration import blocked_result
from liming_maze_assistant import App, DecisionEngine, cv_imread_unicode, normalize_frame
from tests import test_api_team_roster as base


class LanlyRelicRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.ApiFormationTests.setUpClass()
        cls.frames = {name: normalize_frame(cv_imread_unicode(str(
            Path(__file__).parent / 'fixtures' / filename)))
            for name, filename in (
                ('team_setup', 'team_setup_retry_live.png'),
                ('ex_monster', 'ex_detail_layout.png'),
                ('route_map', 'route_map_10202.png'),
                ('liming_main', 'liming_main_no_challenge_live.png'),
                ('battle_end_blocked', 'battle_end_reward_exit_map.png'),
                ('battle_running', 'battle_controls_off_reference.png'),
                ('boss_team2', 'boss_team2_selected.png'))}
        cls.active_main = cls.frames['liming_main'].copy()
        cls.active_main[218:239, 480:543] = (180, 20, 235)

    def setUp(self):
        self.clock = 100.
        # Archived classes carry their own time namespace. Patch the namespace
        # the selected controller actually uses, so the frozen replay is exact.
        self.enterContext(patch.object(App._auto_recover_lanly_context.__globals__['time'],
                                      'monotonic', side_effect=lambda: self.clock))
        self.app, self.engine = self.make_app('offline-A')

    def make_app(self, serial):
        fixture = base.ApiFormationTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        app, old = fixture.app, fixture.engine
        cfg = app.cfg
        cfg.device_serial = serial
        cfg.data['monitor'].update(team_decision_source='lanly109', auto_team_operation=True)
        cfg.data['autopcr'] = dict(difficulty=5, account_alias=serial)
        engine = DecisionEngine(cfg)
        engine.current_api_team_roster = deepcopy(old.current_api_team_roster)
        engine.current_api_progress_context = deepcopy(old.current_api_progress_context)
        engine.current_api_battle_quest = deepcopy(old.current_api_battle_quest)
        engine.current_api_battle_quest['kind'] = 'ex'
        engine.current_api_team_roster['decisionContext'] = dict(
            difficulty=5, relicsComplete=False, ownedRelicIds=[40001], gold=0)
        engine._lanly_planner = Mock()
        engine._lanly_planner.poll.return_value = dict(action='pending', message='test planner pending')
        app.engine = engine
        app._active_serial = serial
        app._auto_input_lock = threading.RLock()
        app._recognition_pause_generation = app._team_decision_generation = 0
        app._startup_recovery_generation = app._managed_start_generation = 0
        app._auto_last_action_at = 0.
        app._auto_end_dialog_input_blocked = False
        for name in ('_confirmed_boss_active_team', '_apply_boss_team_tab_guard'):
            setattr(app, name, MethodType(getattr(App, name), app))
        app._detect_boss_active_team = App._detect_boss_active_team
        app._boss_team_tab_observation = App._boss_team_tab_observation
        return app, engine

    def tick(self, state='team_setup', *, app=None, engine=None, frame=None, **flags):
        app, engine = app or self.app, engine or self.engine
        if frame is None:
            frame = self.active_main if state == 'liming_main' else self.frames[state]
        frame = frame.copy()
        self.clock += .25
        if state == 'team_setup':
            plan = engine._lanly_team_plan()
            result = blocked_result(plan.get('message', ''), plan.get('inputs'))
        else:
            result = dict(state=state, state_score=.99)
        result.update(auto_state_confirmed=True, auto_wait_ready=True,
                      auto_page_stable=True, auto_click_retry_ready=True, team_frame_stable=True)
        result.update(flags)
        App._apply_boss_team_tab_guard(app, frame, result)
        before = app._send_automatic_input.call_count
        action = App._auto_control(app, app._active_serial, frame, result)
        self.assertLessEqual(app._send_automatic_input.call_count - before, 1)
        return action, result

    def until_action(self, state, **kwargs):
        for _ in range(22):
            action, result = self.tick(state, **kwargs)
            if action:
                return action, result
        self.fail(f'No navigation action on {state}: {result.get("operation")}')

    def test_missing_relic_error_is_structured_and_blocked_roster_has_real_count(self):
        plan = self.engine._lanly_team_plan()
        self.assertEqual(plan['recovery'], 'resume_relics')
        self.assertEqual(plan['reason'], 'missing_relic_inventory')
        result = blocked_result(plan['message'], plan['inputs'])
        self.assertTrue(result['team_api_roster_complete'])
        self.assertEqual(result['team_api_total_role_count'], 6)
        self.assertEqual(result['team_api_expected_rows'], 1)
        self.assertEqual(result['team_api_run_token'], 'test-run')
        self.engine._lanly_planner.poll.assert_not_called()

    def test_real_team_detail_map_main_navigation_then_resume_releases_recovery(self):
        expected = [(620,395), (520,398)]
        for state in ('team_setup', 'ex_monster', 'route_map', 'liming_main'):
            self.until_action(state)
        calls = self.app._send_automatic_input.call_args_list
        self.assertEqual([call.args[2:4] for call in calls[:2]], expected)
        back = self.engine.find_route_back_button(self.frames['route_map'])[0]
        self.assertEqual(calls[2].args[2:4], back)
        self.assertEqual(calls[3].args[2:4], (525,270))
        self.assertEqual(self.app._lanly_context_recovery['phase'], 'await_resume')
        for _ in range(8):
            self.tick('route_map')
        self.assertEqual(self.app._send_automatic_input.call_count, 4)
        self.engine.current_api_team_roster['decisionContext']['relicsComplete'] = True
        _action, result = self.tick('route_map')
        self.assertIsNone(self.app._lanly_context_recovery)
        self.assertIn('已恢复', result['operation'])
        self.assertEqual(self.app._send_automatic_input.call_count, 4)

    def test_late_inventory_before_first_click_cancels_navigation(self):
        self.tick()
        self.engine.current_api_team_roster['decisionContext']['relicsComplete'] = True
        self.tick()
        self.assertIsNone(self.app._lanly_context_recovery)
        self.app._send_automatic_input.assert_not_called()

    def test_no_resume_after_departure_stops_with_explicit_state_and_accepts_late_data(self):
        for state in ('team_setup', 'ex_monster', 'route_map', 'liming_main'):
            self.until_action(state)
        self.clock += 13
        for _ in range(12):
            _action, result = self.tick('route_map')
        self.assertEqual(self.app._lanly_context_recovery['phase'], 'failed')
        self.assertIn('已停止本轮导航', result['operation'])
        self.assertEqual(self.app._send_automatic_input.call_count, 4)
        self.engine.current_api_team_roster['decisionContext']['relicsComplete'] = True
        self.tick('route_map')
        self.assertIsNone(self.app._lanly_context_recovery)

    def test_ineffective_cancel_is_bounded_without_selecting_or_starting(self):
        for _ in range(60):
            self.tick()
        self.assertEqual(self.app._send_automatic_input.call_count, 2)
        self.assertEqual(self.app._lanly_context_recovery['phase'], 'failed')
        self.assertTrue(all(call.args[2:4] == (620,395)
                            for call in self.app._send_automatic_input.call_args_list))

    def test_pending_or_service_error_never_requests_relic_navigation(self):
        for response in (dict(action='pending', message='pending'), dict(action='error', message='HTTP error')):
            with patch.object(self.engine, '_lanly_team_plan', return_value=response):
                for _ in range(15):
                    self.tick()
            self.assertIsNone(getattr(self.app, '_lanly_context_recovery', None))
        self.app._send_automatic_input.assert_not_called()

    def test_automatic_team_disabled_never_navigates(self):
        self.app.cfg.data['monitor']['auto_team_operation'] = False
        for _ in range(20):
            self.tick()
        self.app._send_automatic_input.assert_not_called()

    def test_unstable_unconfirmed_or_retry_blocked_page_never_navigates(self):
        self.tick()
        self.clock += 3
        for flag in ('auto_state_confirmed', 'auto_wait_ready', 'auto_click_retry_ready', 'team_frame_stable'):
            for _ in range(4):
                self.tick(**{flag:False})
        self.app._send_automatic_input.assert_not_called()

    def test_new_device_account_pause_source_managed_or_run_cancels_old_owner(self):
        changes = (
            lambda app, engine: setattr(app, '_active_serial', 'offline-B'),
            lambda app, engine: app.cfg.data['autopcr'].update(account_alias='changed'),
            lambda app, engine: setattr(app, '_recognition_pause_generation', 1),
            lambda app, engine: setattr(app, '_team_decision_generation', 1),
            lambda app, engine: setattr(app, '_managed_start_generation', 1),
            lambda app, engine: engine.current_api_progress_context.update(blockId=54827),
            lambda app, engine: engine.current_api_team_roster.update(enterId=54827),
            lambda app, engine: engine.current_api_battle_quest.update(questId=88888),
            lambda app, engine: engine.current_api_team_roster.update(runToken='new-run'))
        for change in changes:
            with self.subTest(change=change):
                app, engine = self.make_app('offline-A')
                self.tick(app=app, engine=engine)
                self.clock += 3
                change(app, engine)
                self.tick(app=app, engine=engine)
                self.assertIsNone(app._lanly_context_recovery)
                app._send_automatic_input.assert_not_called()

    def test_pausing_or_stopping_clears_the_navigation_session(self):
        for paused in (True, False):
            app, engine = self.make_app('offline-A')
            self.tick(app=app, engine=engine)
            if paused:
                app._recognition_paused = True
            else:
                app.stop_event.set()
            self.tick(app=app, engine=engine)
            self.assertIsNone(app._lanly_context_recovery)
            app._send_automatic_input.assert_not_called()

    def test_late_resume_or_owner_switch_during_button_cv_prevents_the_tap(self):
        for changed in ('resume', 'device'):
            with self.subTest(changed=changed):
                app, engine = self.make_app('offline-A')
                self.tick(app=app, engine=engine)
                self.clock += 3
                self.tick(app=app, engine=engine)
                original = engine._action_button_rect
                def race(*args, **kwargs):
                    rect = original(*args, **kwargs)
                    if changed == 'resume':
                        engine.current_api_team_roster['decisionContext']['relicsComplete'] = True
                    else:
                        app.cfg.device_serial = 'offline-B'
                    return rect
                with patch.object(engine, '_action_button_rect', side_effect=race):
                    self.tick(app=app, engine=engine)
                app._send_automatic_input.assert_not_called()
                self.assertIsNone(app._lanly_context_recovery)

    def test_expired_roster_cannot_navigate_using_previous_owner(self):
        self.tick()
        self.engine.current_api_team_roster['observedAt'] = 0
        self.clock += 4
        for _ in range(4):
            self.tick()
        self.app._send_automatic_input.assert_not_called()

    def test_risky_foreground_and_manual_battle_release_recovery_without_navigation(self):
        self.tick()
        self.clock += 3
        # Real reward-exit modal must stay ahead of the recovery entry even if
        # an obsolete classifier labels the current capture as team_setup.
        _action, result = self.tick(frame=self.frames['battle_end_blocked'])
        self.app._send_automatic_input.assert_not_called()
        self.assertTrue(self.app._auto_end_dialog_input_blocked)
        self.tick('battle_running')
        self.assertIsNone(self.app._lanly_context_recovery)

    def test_boss_team2_uses_confirmed_top_tab_and_never_clicks_white_team1_as_cancel(self):
        self.engine.current_api_battle_quest['kind'] = 'boss'
        self.until_action('team_setup', frame=self.frames['boss_team2'])
        self.assertEqual(self.app._send_automatic_input.call_args.args[2:4], (83,77))

    def test_menu_without_active_challenge_never_starts_a_new_run(self):
        self.tick()
        self.clock += 4
        for _ in range(10):
            self.tick('liming_main', frame=self.frames['liming_main'])
        self.app._send_automatic_input.assert_not_called()

    def test_two_instances_keep_recovery_progress_and_input_serials_independent(self):
        other, engine = self.make_app('offline-B')
        self.tick()
        self.tick(app=other, engine=engine)
        self.until_action('team_setup')
        self.assertEqual(self.app._send_automatic_input.call_count, 1)
        other._send_automatic_input.assert_not_called()
        self.assertIsNot(self.app._lanly_context_recovery, other._lanly_context_recovery)
        self.until_action('team_setup', app=other, engine=engine)
        self.assertEqual(other._send_automatic_input.call_args.args[1], 'offline-B')
        self.assertEqual(self.app._send_automatic_input.call_args.args[1], 'offline-A')
        other.engine.current_api_team_roster['decisionContext']['relicsComplete'] = True
        self.tick(app=other, engine=engine)
        self.assertIsNone(other._lanly_context_recovery)
        self.assertIsNotNone(self.app._lanly_context_recovery)


if __name__ == '__main__':
    unittest.main()
