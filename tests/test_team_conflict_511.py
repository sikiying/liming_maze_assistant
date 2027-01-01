"""Replan a two-party Boss without rewriting ownership or accepting stale results."""
from copy import deepcopy
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import lanly_integration as integration
from liming_maze_assistant import App, DecisionEngine
from tests import test_lanly_disabled_roles as fixture


class TeamConflictTests(unittest.TestCase):
    def setUp(self):
        source = fixture.LanlyDisabledRolesTests()
        source.setUp()
        source.ids = [100101 + 100*i for i in range(28)]
        source.configure(28, [], area=3, kind='boss')
        source.roster['ownedUnits'][-1]['unitType'] = 2
        self.ids = source.ids
        self.plan = source.plan
        engine = self.engine = source.engine
        engine.cfg.data.update(monitor={}, autopcr={'account_alias': 'test'})
        engine.cfg.device_serial = 'offline'
        engine.api_marked_role_names = set()
        engine.reset_team_role_scan = MethodType(DecisionEngine.reset_team_role_scan, engine)
        for key in ('team_marker_confirmed', 'team_excluded_names'):
            setattr(engine, key, set())
        for key in ('team_marker_streaks', 'team_seen_excluded_roles', 'team_seen_roles', 'team_visible_role_streaks'):
            setattr(engine, key, {})
        engine._lanly_planner.poll.side_effect = lambda uid, state, **kw: dict(
            action='team', parties=[state['owned_unit_ids'][:5], state['owned_unit_ids'][5:10]])
        self.app = SimpleNamespace(engine=engine, cfg=engine.cfg, log=Mock(), _auto_team_session_active=True,
            _auto_team_multi_boss_mode=True, _auto_team_multi_boss_active_team=2,
            _auto_team_selected_names=set(), _auto_team_committed_names=set(), _auto_team_click_failures={},
            _reset_team_frame_stability=Mock(), _auto_team_page11_scan_summary={'source':'api'})
        self.app._auto_team_schedule_full_rescan = MethodType(App._auto_team_schedule_full_rescan, self.app)
        self.result = dict(team_api_roster=True, team_api_run_token='run', team_api_roster_complete=True,
                           team_api_battle_key=(42, 10101, 770110101), team_api_quest_id=770110101)
        self.name = str(self.ids[8])

    def conflict(self, *, npc=False):
        groups = self.plan()['groups']
        self.app._auto_team_multi_boss_targets = groups
        if npc:
            self.engine.current_api_team_roster['ownedUnits'][self.ids.index(int(self.name))]['unitType'] = 2
        else:
            self.engine.team_marker_confirmed.add(self.name)
        self.assertEqual(App._auto_team_batch_selection_step(
            self.app, 'offline', None, self.result, groups[1], False), (True, None))

    def test_duplicate_hits_cannot_confirm_in_one_frame(self):
        roles = [SimpleNamespace(name=self.name, marker_raw=True) for _ in range(2)]
        confirm = DecisionEngine._apply_team_marker_confirmation
        confirm(self.engine, roles)
        self.assertFalse(self.engine.team_marker_confirmed)
        self.assertEqual([r.marker_confirm_hits for r in roles], [1, 1])
        roles[0].marker_raw = False
        confirm(self.engine, roles)
        self.assertFalse(self.engine.team_marker_confirmed)
        confirm(self.engine, roles[1:])
        confirm(self.engine, roles[1:])
        self.assertEqual(self.engine.team_marker_confirmed, {self.name})

    def test_boss_keeps_all_28_grid_cells_and_ignores_old_visual_conflict(self):
        before = deepcopy(self.engine.current_api_team_roster)
        self.app._confirmed_boss_active_team = Mock(return_value=2)
        self.app._auto_team_api_selection_step = Mock(return_value=(True, None))
        self.conflict()
        self.app._auto_team_api_selection_step.assert_called_once()
        self.assertNotIn('operation', self.result)
        self.assertEqual(len(self.app._auto_team_multi_boss_targets), 2)
        self.assertFalse(getattr(self.app, '_auto_team_full_retry_count', 0))
        result = self.plan()
        pool = self.engine._lanly_current_plan['state']['owned_unit_ids']
        self.assertEqual(len(pool), 27)
        self.assertNotIn(self.ids[-1], pool)
        self.assertIn(self.ids[8], pool)
        self.assertIn(self.name, result['groups'][1])
        self.assertEqual(len(set(sum(result['groups'], []))), 10)
        self.assertEqual(before, self.engine.current_api_team_roster)
        self.assertFalse(self.engine.cfg._managed_play_profile['disabled_role_ids'])

    def test_fresh_api_npc_change_invalidates_the_old_multi_party_plan(self):
        self.conflict(npc=True)
        self.assertIn('队伍2', self.result['operation'])
        self.assertIn(self.name + '（接口 NPC）', self.result['operation'])
        self.assertFalse(self.app._auto_team_multi_boss_targets)
        self.assertTrue(self.app._auto_team_boss_preclear_all_active)
        self.assertNotIn(self.name, sum(self.plan()['groups'], []))
        self.assertEqual(len(self.engine._lanly_current_plan['state']['owned_unit_ids']), 26)
        self.engine.current_api_team_roster['ownedUnits'][8]['unitType'] = 1
        self.assertIn(self.name, self.plan()['groups'][1])

    def test_stale_recommendation_and_api_white_marker_stay_blocked(self):
        old = self.plan()['parties']
        self.engine.api_marked_role_names.add(self.name)
        self.assertNotIn(self.name, self.plan()['groups'][1])
        self.engine._lanly_planner.poll.side_effect = None
        self.engine._lanly_planner.poll.return_value = dict(action='team', parties=old)
        self.assertEqual(self.plan()['action'], 'error')
        self.assertIn(self.name, App._excluded_team_members(self.app))

    def test_second_conflict_still_stops(self):
        self.conflict(npc=True)
        self.name = str(self.ids[9])
        self.conflict(npc=True)
        self.assertTrue(self.app._auto_team_selection_halted)
        self.assertIn(self.name, self.app._auto_team_selection_halt_reason)

    def test_native_teams_respect_the_same_exclusions(self):
        e = self.engine
        e.team_marker_confirmed.add(self.name)
        e.team_seen_roles = {str(i): SimpleNamespace(name=str(i), score=1) for i in self.ids[:20]}
        e.api_marked_role_names.add(str(self.ids[1]))
        teams = App._native_boss_targets(e, list(e.team_seen_roles)[:5])
        self.assertEqual(len(set(sum(teams, []))), 15)
        self.assertIn(self.name, sum(teams, []))
        self.assertNotIn(str(self.ids[1]), sum(teams, []))

    def test_same_battle_polls_reuse_validated_options(self):
        self.engine.cfg.data['monitor']['lanly_endpoint'] = 'http://127.0.0.1:9000'
        with patch.object(integration, 'runtime_options', wraps=integration.runtime_options) as options:
            for _ in range(100):
                self.assertEqual(self.plan()['action'], 'team')
            self.assertEqual(options.call_count, 1)
            with patch.dict(self.engine.current_api_team_roster, runToken='next'):
                self.plan()
            self.assertEqual(options.call_count, 2)
