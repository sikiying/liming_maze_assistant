"""A frame handled by the formation state machine never runs a second selector."""
import unittest
from unittest.mock import Mock

import tests.test_boss_team_flow as boss_harness


class TeamBatchAuthorityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        boss_harness.BossTeamFlowTests.setUpClass()

    def test_controller_does_not_fall_through_to_a_legacy_selector_when_batch_waits(self):
        flow = boss_harness.BossTeamFlowTests()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow.ready_for_selection()
        # Even an unexpected non-handled result may only yield this frame;
        # it must not authorize a second selector to click a stale position.
        flow.app._auto_team_batch_selection_step = Mock(return_value=(False, '等待本轮批量状态确认'))
        flow.app._auto_tap_base.reset_mock()
        result = flow.control(1)
        self.assertIn('等待本轮批量状态确认', result['operation'])
        flow.app._auto_tap_base.assert_not_called()
        flow.app._start_team_preclear_burst.assert_not_called()


if __name__ == '__main__':
    unittest.main()
