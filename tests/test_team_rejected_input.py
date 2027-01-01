"""Rejected input must not claim a battle or Boss-tab transition happened."""
import unittest
from unittest.mock import Mock

from liming_maze_assistant import App
import tests.test_battle_detail_handoff as detail_harness
import tests.test_battle_retreat_flow as failure_harness
import tests.test_boss_team_flow as boss_harness
import tests.test_lanly_controller_review as review_harness


class TeamRejectedInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        detail_harness.BattleDetailHandoffTests.setUpClass()
        boss_harness.BossTeamFlowTests.setUpClass()

    def test_native_retry_equipment_and_ex_starts_do_not_lock_battle_after_rejected_tap(self):
        for mode in ('retry', 'equipment', 'ex_fallback'):
            with self.subTest(mode=mode):
                flow = detail_harness.BattleDetailHandoffTests()
                flow.setUp()
                self.addCleanup(flow.doCleanups)
                app = flow.app
                app.cfg.data['monitor']['team_decision_source'] = 'native'
                app.cfg.data['monitor']['auto_team_operation'] = True
                app._battle_failure_allow_reteam = lambda: False
                app._auto_retry_preserve_team = mode == 'retry'
                app.engine.special_equipment_done = mode == 'equipment'
                app._auto_ex_direct_start_without_counter = mode == 'ex_fallback'
                app._auto_battle_running_lock = False
                app._auto_tap_base = Mock(return_value=False)
                result = failure_harness.BattleRetreatFlowTests.ready('team_setup', team_frame_stable=True)
                action = flow.control(flow.frames['team_setup_retry_live'], result)
                self.assertIsNone(action)
                self.assertFalse(app._auto_battle_running_lock)
                app._auto_tap_base.assert_called_once()

    def test_multi_boss_finish_does_not_lock_battle_after_rejected_start(self):
        app = review_harness.LanlyControllerReviewTests().make_app()
        app._auto_battle_running_lock = False
        app._auto_tap_base = Mock(return_value=False)
        action = App._auto_multi_boss_finish_formation(app, 'device-a', None, {}, auto_equip=False)
        self.assertIsNone(action)
        self.assertFalse(app._auto_battle_running_lock)

    def test_rejected_next_team_button_does_not_advance_pending_team_or_discard_plan(self):
        flow = boss_harness.BossTeamFlowTests()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow.ready_for_selection()
        flow.control(1)
        app = flow.app
        app._auto_team_batch_cursor = len(app._auto_team_batch_plan)
        app._auto_team_confirmed_slot_count = 5
        app._auto_tap_base = Mock(return_value=False)
        flow.control(1, occupied=5)
        app._auto_tap_base.assert_called_once()
        self.assertEqual(app._auto_team_multi_boss_pending_team, 0)
        self.assertTrue(app._auto_team_batch_plan_ready)

    def test_rejected_preclear_tab_button_does_not_wait_for_a_switch_that_never_happened(self):
        flow = boss_harness.BossTeamFlowTests()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow.app._auto_tap_base = Mock(return_value=False)
        for _ in range(6):
            flow.control(1, occupied=0)
            if flow.app._auto_tap_base.called:
                break
        self.assertTrue(flow.app._auto_tap_base.called)
        self.assertEqual(flow.app._auto_team_boss_preclear_all_pending_team, 0)


if __name__ == '__main__':
    unittest.main()
