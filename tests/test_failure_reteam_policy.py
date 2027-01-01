"""Replay failures through real formation guards with the persisted reteam switch."""
from types import MethodType
import unittest

import tests.test_battle_detail_handoff as detail_harness
import tests.test_battle_retreat_flow as failure_harness
import tests.test_boss_team_flow as boss_harness
from liming_maze_assistant import App


class FailureReteamPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        detail_harness.BattleDetailHandoffTests.setUpClass()

    def setUp(self):
        self.flow = detail_harness.BattleDetailHandoffTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.app, self.engine = self.flow.app, self.flow.engine
        self.app._battle_failure_allow_reteam = MethodType(App._battle_failure_allow_reteam, self.app)
        self.app.cfg.data['monitor']['battle_failure_allow_reteam'] = True

    def drive(self, frame, expected):
        action = None
        for _ in range(12):
            result = self.flow.guarded(frame)
            self.assertEqual(result['state'], expected)
            action = self.flow.control(frame, result)
            if action is not None:
                break
        return action, result

    def fail(self):
        action, _ = self.drive(failure_harness.BattleRetreatFlowTests.frames['battle_failure'], 'battle_failure')
        self.assertIn('重新挑战', action)
        self.assertTrue(self.app._auto_retry_preserve_team)
        self.app._find_team_start_battle_button.reset_mock()
        self.app._start_team_preclear_burst.reset_mock()
        return action

    def require_preclear(self):
        action, result = self.drive(self.flow.frames['team_setup_retry_live'], 'team_setup')
        self.assertTrue(result.get('team_preclear_only'))
        self.assertIn('清空', action)
        self.app._start_team_preclear_burst.assert_called_once()
        self.app._find_team_start_battle_button.assert_not_called()
        self.assertFalse(self.app._auto_retry_preserve_team)
        self.assertFalse(self.engine.special_equipment_done)
        self.assertFalse(self.app._auto_team_page11_scan_done)
        self.assertFalse(self.app._auto_team_multi_boss_formation_complete)
        self.assertFalse(self.app._auto_ex_direct_start_without_counter)

    def test_enabled_failure_directly_returning_to_formation_discards_all_old_completion(self):
        self.flow.stale_formation()
        self.app._auto_ex_direct_start_without_counter = True
        self.fail()
        self.require_preclear()
        self.assertEqual(self.app._auto_battle_failure_count, 1)

    def test_enabled_retry_via_an_ex_without_counter_still_rebuilds(self):
        self.engine.current_api_battle_quest['name'] = '没有任何启用对策的测试敌人'
        self.fail()
        action, result = self.drive(self.flow.frames['ex_detail_friend_x'], 'ex_monster')
        self.assertIn('挑战', action)
        self.assertFalse(result['ex_counter_team_available'])
        self.assertTrue(self.app._auto_ex_direct_start_without_counter)
        self.require_preclear()

    def test_setting_enabled_after_the_retry_click_takes_effect_on_formation_entry(self):
        self.app.cfg.data['monitor']['battle_failure_allow_reteam'] = False
        self.fail()
        self.app.cfg.data['monitor']['battle_failure_allow_reteam'] = True
        self.require_preclear()

    def test_each_new_loss_rebuilds_again_without_consuming_the_setting(self):
        for loss in range(1, 4):
            self.flow.stale_formation()
            self.fail()
            self.assertEqual(self.app._auto_battle_failure_count, loss)
            self.require_preclear()
            self.assertTrue(self.app.cfg.data['monitor']['battle_failure_allow_reteam'])
            # The next real battle releases the once-per-loss latch.
            self.flow.control(failure_harness.BattleRetreatFlowTests.frames['battle_failure'],
                              failure_harness.BattleRetreatFlowTests.ready('battle_running'))

    def test_clearing_the_counter_does_not_cancel_a_pending_reteam(self):
        self.fail()
        self.app._auto_battle_failure_count = 0
        self.require_preclear()

    def test_disabling_automatic_formation_does_not_start_the_old_team(self):
        self.flow.stale_formation()
        self.app.cfg.data['monitor']['auto_team_operation'] = False
        self.fail()
        _, result = self.drive(self.flow.frames['team_setup_retry_live'], 'team_setup')
        self.app._find_team_start_battle_button.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()
        self.assertFalse(self.engine.special_equipment_done)
        self.assertEqual(result['state'], 'team_setup')

    def test_disabled_reteam_retains_the_explicit_keep_team_behavior(self):
        self.app.cfg.data['monitor']['battle_failure_allow_reteam'] = False
        self.fail()
        action, _ = self.drive(self.flow.frames['team_setup_retry_live'], 'team_setup')
        self.assertIn('保留当前队伍', action)
        self.app._find_team_start_battle_button.assert_called_once()
        self.app._start_team_preclear_burst.assert_not_called()


class BossFailureReteamPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        boss_harness.BossTeamFlowTests.setUpClass()

    def test_retry_from_completed_third_team_must_preclear_all_teams(self):
        flow = boss_harness.BossTeamFlowTests()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        app, engine = flow.app, flow.engine
        app._battle_failure_allow_reteam = MethodType(App._battle_failure_allow_reteam, app)
        app.cfg.data['monitor']['battle_failure_allow_reteam'] = True
        flow.ready_for_selection(team=3)
        app._auto_team_multi_boss_formation_complete = True
        engine.special_equipment_done = True
        app._auto_retry_preserve_team = True
        app._auto_battle_failure_count = 2
        flow.complete_preclear(start_team=3)
        app._find_team_start_battle_button.assert_not_called()
        app._find_special_equipment_button.assert_not_called()
        self.assertFalse(engine.special_equipment_done)
        self.assertFalse(app._auto_team_multi_boss_formation_complete)
        self.assertEqual(app._auto_battle_failure_count, 2)


if __name__ == '__main__':
    unittest.main()
