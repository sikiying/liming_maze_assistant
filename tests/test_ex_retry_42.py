"""Real controller and synthetic EX decision data. The input transport is mocked."""
import unittest
from unittest.mock import patch

from liming_maze_assistant import App
from tests import test_verified_team_edit as edit


class ExRetryEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        edit.VerifiedTeamEditTests.setUpClass()

    def setUp(self):
        replay = self.replay = edit.VerifiedTeamEditTests()
        self.addCleanup(replay.doCleanups)
        replay.setUp()
        app, engine = self.app, self.engine = replay.app, replay.engine
        app._active_serial = 'mock-device'
        app._auto_retry_preserve_team = True
        app._auto_battle_failure_count = 1
        app.cfg.data['monitor']['team_decision_source'] = 'lanly109'
        engine.current_api_battle_quest.update(kind='ex', questId=4005)
        engine.current_api_progress_context.update(enterId=54826, blockId=40501, questId=4005)
        engine.route_current_target.return_value = dict(type='EX怪物')
        self.new = replay.names[:4]+[replay.names[5]]
        self.enterContext(patch.object(engine, '_lanly_team_plan', return_value=dict(
            action='team', groups=[self.new], parties=[[100001,100101,100201,100301,100501]])))
        self.old = app._lanly_started_attempt = dict(
            event_id='offline-battle', defeat_recorded=True, serial=app._active_serial,
            pause=0, decision=0, run_token='test-run', groups=[replay.names[:5]],
            state=dict(enter_id=54826, block_id=40501, quest_id=4005))
        self.assertTrue(app._prepare_retry_reteam())
        self.assertTrue(app._auto_team_force_reteam)

    def test_same_battle_verified_members_only_replace_changed_slot(self):
        case = self.replay
        case.h.visible = case.names[5:]
        action, result = case.settle()
        self.assertIn('移除', action or '', result.get('operation'))
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (461,390))
        case.h.selected.pop()
        self.assertIn('同屏1个', case.settle()[0])
        case.h.selected.append(case.names[5])
        self.assertIn('特别装备', case.settle()[0])
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._find_team_start_battle_button.assert_not_called()
        self.engine.special_equipment_flow_active = True
        self.engine.special_equipment_phase = 'post_auto'
        self.assertIn('开始战斗', case.settle()[0])

    def test_different_old_party_requires_normal_clear(self):
        self.old['groups'][0][1] = self.replay.names[5]
        self.assertIn('清空', self.replay.settle()[0])
        self.app._start_team_preclear_burst.assert_called_once()
        self.app._find_team_start_battle_button.assert_not_called()

    def test_wrong_scope_or_unchanged_lineup_cannot_authorize_edit(self):
        result = self.engine.analyze_api_team_setup(self.replay.h.frame, include_visible=False)
        def eligible():
            return App._ex_retry_previous_members(self.app, 'mock-device', result)
        self.assertEqual(len(eligible()), 5)
        for change in (dict(pause=1), dict(decision=1), dict(serial='other'), dict(event_id='other'),
                       dict(defeat_recorded=False), dict(run_token='old'), dict(groups=[self.new[::-1]])):
            with self.subTest(change=change), patch.dict(self.old, change):
                self.assertFalse(eligible())
        for change in (dict(team_api_quest_kind='boss'), dict(team_api_quest_kind='normal'),
                       dict(team_api_quest_id=4006),dict(team_api_battle_key=(54826,40502,4005)),
                       dict(team_decision_source='native'),dict(team_decision_parties=[self.new, self.new])):
            with self.subTest(change=change), patch.dict(result, change):
                self.assertFalse(eligible())
        self.app._battle_failure_allow_reteam = lambda: False
        self.assertFalse(eligible())

    def test_explicit_full_rescan_revokes_retry_edit(self):
        self.assertTrue(self.app._ex_retry_event)
        self.app._auto_team_schedule_full_rescan('test')
        self.assertFalse(self.app._ex_retry_event)
        self.assertIn('清空', self.replay.settle()[0])
        self.app._find_team_start_battle_button.assert_not_called()
