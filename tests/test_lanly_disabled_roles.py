"""Account-specific battle exclusions at the Lanly planner boundary."""
from copy import deepcopy
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from lanly_integration import engine_plan
from lanly_team_decision import LanlyTeamDecisionClient


class LanlyDisabledRolesTests(unittest.TestCase):
    def setUp(self):
        self.ids = [100101 + 100 * i for i in range(16)]
        self.profile = {'disabled_role_ids': []}
        self.roster = dict(complete=True, runToken='run', enterId=42, observedAt=time.time(),
                           decisionContext=dict(difficulty=5, relicsComplete=True, ownedRelicIds=[]))
        self.planner = Mock()
        self.engine = SimpleNamespace(
            cfg=SimpleNamespace(data={}, _managed_play_profile=self.profile),
            current_api_team_roster=self.roster, _lanly_planner=self.planner,
            _api_progress_snapshot=lambda: dict(enterId=42, blockId=10101, area=self.area),
            _api_battle_quest_snapshot=lambda: dict(questId=770110101, kind=self.kind),
            _role_configs_by_id=lambda: {unit: {'name': str(unit)} for unit in self.ids})

    def configure(self, size, disabled, *, area=1, kind='normal'):
        self.area, self.kind = area, kind
        self.profile['disabled_role_ids'] = disabled
        self.roster['ownedUnits'] = [dict(unitId=unit, unitType=1) for unit in self.ids[:size]]

    def plan(self):
        return engine_plan(self.engine, 'unused', 'unused')

    def test_short_ex_team_preserves_ownership_and_marker(self):
        self.configure(5, self.ids[:2], kind='ex')
        self.roster['ownedUnits'].append(dict(unitId=self.ids[5], unitType=2))
        before = deepcopy(self.roster)
        expected = self.ids[2:5]
        self.planner.poll.return_value = dict(action='team', parties=[expected])
        result = self.plan()
        self.assertEqual(result['groups'], [list(map(str, expected))])
        self.assertEqual(self.planner.poll.call_args.args[1]['owned_unit_ids'], expected)
        self.assertEqual(self.roster, before)

    def test_empty_pool_and_incomplete_boss_teams_stop_before_inference(self):
        for area, kind, size in ((1, 'normal', 1), (3, 'boss', 5), (5, 'boss', 15)):
            with self.subTest(area=area):
                self.configure(size, self.ids[:1], area=area, kind=kind)
                result = self.plan()
                self.assertEqual(result['action'], 'error')
                self.assertIn('禁用', result['message'])
                self.assertNotIn('recovery', result)
                self.planner.poll.assert_not_called()

    def test_denied_role_in_last_boss_party_blocks_the_whole_plan(self):
        self.configure(16, self.ids[14:15], area=5, kind='boss')
        parties = [self.ids[:5], self.ids[5:10], self.ids[10:15]]
        self.planner.poll.return_value = dict(action='team', parties=parties)
        result = self.plan()
        self.assertEqual(result['action'], 'error')
        self.assertIn('禁用', result['message'])
        self.assertIsNone(getattr(self.engine, '_lanly_current_plan', None))
        parties[-1][-1] = self.ids[15]
        self.assertEqual(self.plan()['parties'], parties)

    def test_current_exclusions_do_not_rewrite_previous_defeat(self):
        client = LanlyTeamDecisionClient()
        client._post = Mock(side_effect=lambda uid, body: dict(
            request_id=body['request_id'], action='team', parties=[body['owned_unit_ids'][:5]]))
        self.planner.poll.side_effect = lambda uid, state, **kwargs: client.decide(uid, state)
        self.configure(6, [])
        self.assertEqual(self.plan()['action'], 'team')
        attempt = self.engine._lanly_current_plan
        client.record_attempt(attempt['uid'], attempt['state'], attempt['parties'])
        self.profile['disabled_role_ids'] = self.ids[:1]
        self.assertEqual(self.plan()['parties'], [self.ids[1:6]])
        request = client._post.call_args.args[1]
        self.assertEqual(request['owned_unit_ids'], self.ids[1:6])
        self.assertEqual(request['past_attempts'], [dict(parties=[self.ids[:5]], outcome='defeat')])
        self.assertEqual(attempt['state']['owned_unit_ids'], self.ids[:6])
