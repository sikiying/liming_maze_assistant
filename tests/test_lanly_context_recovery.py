"""Missing API context must make bounded progress using safe return controls."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App
import tests.test_lanly_relic_recovery as recovery_harness


class LanlyContextRecoveryTests(unittest.TestCase):
    setUpClass = classmethod(recovery_harness.LanlyRelicRecoveryTests.setUpClass.__func__)
    make_app = recovery_harness.LanlyRelicRecoveryTests.make_app
    tick = recovery_harness.LanlyRelicRecoveryTests.tick
    until_action = recovery_harness.LanlyRelicRecoveryTests.until_action

    def setUp(self):
        recovery_harness.LanlyRelicRecoveryTests.setUp(self)
        self.engine.current_api_team_roster['decisionContext']['relicsComplete'] = True
        self.facts = deepcopy((self.engine.current_api_team_roster,
                               self.engine.current_api_progress_context,
                               self.engine.current_api_battle_quest))

    def restore(self):
        (self.engine.current_api_team_roster, self.engine.current_api_progress_context,
         self.engine.current_api_battle_quest) = deepcopy(self.facts)
        for row in (self.engine.current_api_team_roster, self.engine.current_api_progress_context,
                    self.engine.current_api_battle_quest):
            row['observedAt'] = time.time()

    def missing_all(self):
        self.engine.current_api_team_roster = None
        self.engine.current_api_progress_context = None
        self.engine.current_api_battle_quest = None

    def test_three_hour_outage_navigates_then_requires_fresh_complete_context(self):
        for row in (self.engine.current_api_team_roster, self.engine.current_api_progress_context,
                    self.engine.current_api_battle_quest):
            row['observedAt'] = time.time() - 3 * 3600
        plan = self.engine._lanly_team_plan()
        self.assertEqual(plan['recovery'], 'resume_context')
        self.app._auto_team_session_active = True
        self.app._enter_team_after_challenge = Mock()
        for state in ('team_setup', 'ex_monster', 'route_map'):
            self.until_action(state)
        self.app._enter_team_after_challenge.assert_not_called()
        self.until_action('liming_main')
        self.app._enter_team_after_challenge.assert_called_once()
        self.assertTrue(self.app._auto_team_force_reteam)
        self.assertEqual(self.app._send_automatic_input.call_count, 4)
        self.assertEqual(self.app._lanly_context_recovery['phase'], 'await_resume')
        self.engine._lanly_planner.poll.assert_not_called()
        self.restore()
        _, result = self.tick('route_map')
        self.assertIsNone(self.app._lanly_context_recovery)
        self.assertIn('已恢复', result['operation'])

    def test_no_context_at_start_can_return_but_never_select_or_start_a_battle(self):
        self.missing_all()
        for state in ('team_setup', 'ex_monster', 'route_map', 'liming_main'):
            self.until_action(state)
        for _ in range(8):
            self.tick('route_map')
        self.assertEqual(self.app._send_automatic_input.call_count, 4)
        self.engine._lanly_planner.poll.assert_not_called()
        self.restore()
        self.tick('route_map')
        self.assertIsNone(self.app._lanly_context_recovery)

    def test_repeated_expiry_at_same_node_cannot_restart_the_navigation_loop(self):
        for _ in range(2):
            self.missing_all()
            for state in ('team_setup', 'ex_monster', 'route_map', 'liming_main'):
                self.until_action(state)
            self.restore()
            self.tick('route_map')
            self.clock += 1800
        self.missing_all()
        for _ in range(25):
            _, result = self.tick()
        self.assertTrue(result['needs_attention'])
        self.assertEqual(self.app._send_automatic_input.call_count, 8)
        self.restore()
        self.tick('route_map')
        self.assertIsNone(self.app._lanly_context_recovery)
        progress = self.engine.current_api_progress_context
        App._track_lanly_resume_node(self.app, 'offline-A', progress['enterId'], progress['blockId'] + 1)
        self.missing_all()
        self.until_action('team_setup')
        self.assertEqual(self.app._send_automatic_input.call_count, 9)

    def test_late_roster_before_first_click_cancels_navigation(self):
        self.engine.current_api_team_roster = None
        self.tick()
        self.restore()
        self.tick()
        self.assertIsNone(self.app._lanly_context_recovery)
        self.app._send_automatic_input.assert_not_called()

    def test_missing_progress_and_missing_battle_also_recover(self):
        for field in ('current_api_progress_context', 'current_api_battle_quest'):
            with self.subTest(field=field):
                self.restore()
                self.app._lanly_context_recovery = None
                self.app._send_automatic_input.reset_mock()
                setattr(self.engine, field, None)
                self.assertEqual(self.engine._lanly_team_plan()['recovery'], 'resume_context')
                self.until_action('team_setup')
                self.assertEqual(self.app._send_automatic_input.call_args.args[2:4], (620, 395))

    def test_character_animation_does_not_block_stable_return_control(self):
        self.missing_all()
        self.until_action('team_setup', team_frame_stable=False, auto_page_stable=False)
        self.assertEqual(self.app._send_automatic_input.call_count, 1)
        self.assertEqual(self.app._send_automatic_input.call_args.args[2:4], (620, 395))

    def test_moving_return_control_never_clicks(self):
        self.missing_all()
        for index in range(32):
            frame = self.frames['team_setup'].copy()
            frame[386:404, 594:645] = 30 if index % 2 else 230
            self.tick(frame=frame)
        self.app._send_automatic_input.assert_not_called()

    def test_no_resume_becomes_explicit_failure_instead_of_waiting_hours(self):
        self.missing_all()
        for state in ('team_setup', 'ex_monster', 'route_map', 'liming_main'):
            self.until_action(state)
        self.clock += 13
        _, result = self.tick('route_map')
        self.assertEqual(self.app._lanly_context_recovery['phase'], 'failed')
        self.assertIn('检查代理通道', result['operation'])
        self.clock += 3 * 3600
        for _ in range(8):
            self.tick('route_map')
        self.assertEqual(self.app._send_automatic_input.call_count, 4)
        self.restore()
        self.tick('route_map')
        self.assertIsNone(self.app._lanly_context_recovery)

    def test_known_run_change_and_owner_change_cancel_even_without_roster(self):
        for change in ('run', 'account', 'server', 'device'):
            with self.subTest(change=change):
                app, engine = self.make_app('offline-A')
                engine.current_api_progress_context = None
                self.tick(app=app, engine=engine)
                self.clock += 3
                if change == 'run':
                    engine.current_api_team_roster['runToken'] = 'new-run'
                elif change == 'account':
                    app.cfg.data['autopcr']['account_alias'] = 'other-account'
                elif change == 'server':
                    app.cfg.data['autopcr']['native_server_id'] = 'cn-vivo'
                else:
                    app.cfg.device_serial = 'offline-B'
                self.tick(app=app, engine=engine)
                self.assertIsNone(app._lanly_context_recovery)
                app._send_automatic_input.assert_not_called()

    def test_complete_data_arriving_during_button_detection_cancels_tap(self):
        self.missing_all()
        self.tick()
        self.clock += 3
        self.tick()
        original = self.engine._action_button_rect
        def race(*args, **kwargs):
            rect = original(*args, **kwargs)
            self.restore()
            return rect
        with patch.object(self.engine, '_action_button_rect', side_effect=race):
            self.tick()
        self.app._send_automatic_input.assert_not_called()
        self.assertIsNone(self.app._lanly_context_recovery)

    def test_partial_resume_and_inactive_main_never_start_a_new_run(self):
        self.missing_all()
        self.tick()
        self.clock += 3
        for _ in range(14):
            self.tick('liming_main', frame=self.frames['liming_main'])
        self.app._send_automatic_input.assert_not_called()
        self.restore()
        self.engine.current_api_battle_quest = None
        self.tick('route_map')
        self.assertIsNotNone(self.app._lanly_context_recovery)

    def test_sync_retains_same_run_inventory_only_with_fresh_progress_and_owner_lease(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'progress.json'
            provider = SimpleNamespace(file_path=path, max_age_seconds=300)
            self.app._get_route_progress_provider = Mock(return_value=provider)
            def publish(*, roster_age=0, progress_age=0, token='test-run', complete=True):
                roster = deepcopy(self.facts[0])
                roster.update(observedAt=time.time() - roster_age, runToken=token, complete=complete)
                path.with_name('labyrinth_roster.json').write_text(json.dumps(roster), encoding='utf-8')
                progress = self.facts[1]
                path.write_text(json.dumps(dict(observedAt=time.time()-progress_age,
                    enterId=progress['enterId'], currentBlockId=progress['blockId'],
                    area=progress['area'], currentStatusType=5, currentQuestId=54826)), encoding='utf-8')
            def sync():
                App._sync_api_selection_context(self.app, 'offline-A')
            publish()
            sync()
            self.assertIsNotNone(self.engine._api_roster_lease)
            publish(roster_age=1000)
            sync()
            self.assertIsNotNone(self.engine.current_api_team_roster)
            self.assertLess(self.engine.current_api_team_roster['observedAt'], time.time()-900)
            self.assertGreater(len(self.engine._api_owned_team_roles()[0]), 0)
            publish(roster_age=1000, progress_age=1000)
            sync()
            self.assertIsNone(self.engine.current_api_team_roster)
            self.assertIsNone(self.engine._api_roster_lease)
            # A stale inventory cannot bootstrap its own lease after a restart.
            publish(roster_age=1000)
            sync()
            self.assertIsNone(self.engine.current_api_team_roster)
            publish()
            sync()
            self.app.cfg.data['autopcr']['account_alias'] = 'other'
            publish(roster_age=1000)
            sync()
            self.assertIsNone(self.engine.current_api_team_roster)
            publish()
            sync()
            self.app.cfg.data['autopcr']['native_server_id'] = 'cn-vivo'
            # Even a fresh file at the same location belongs to its old owner
            # until an API observation occurs after the switch.
            for _ in range(2):
                sync()
                self.assertIsNone(self.engine.current_api_team_roster)
                self.assertIsNone(self.engine._api_roster_lease)
            publish()
            sync()
            self.assertIsNotNone(self.engine.current_api_team_roster)
            publish(roster_age=1000, token='new-run')
            sync()
            self.assertIsNone(self.engine.current_api_team_roster)
            for stamp in (time.time()+30, float('nan'), 0):
                publish()
                path.with_name('labyrinth_session_handoff.json').write_text(
                    json.dumps(dict(startedAt=stamp)), encoding='utf-8')
                sync()
                self.assertIsNone(self.engine.current_api_team_roster)
                self.assertIsNone(self.engine._api_roster_lease)


if __name__ == '__main__':
    unittest.main()
