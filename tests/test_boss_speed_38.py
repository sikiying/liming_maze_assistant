"""Offline checks of the bundled third-floor Lanly policy and its opt-out."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import lanly_integration as integration


ROOT = Path(__file__).resolve().parents[1]


def state(size=10, **updates):
    data = dict(region=3, party_count=3, difficulty=5, enter_id=11, block_id=30701,
                quest_id=770331601, gold=1, owned_unit_ids=[100101+100*i for i in range(size)],
                owned_relic_ids=[])
    return dict(data, **updates)


class BossSpeedTests(TestCase):
    def setUp(self):
        self.monitor = {'lanly_third_boss_party_count': 1, 'fast_verified_actions': True}
        self.engine = SimpleNamespace(cfg=SimpleNamespace(data={'monitor': self.monitor}),
                                      _lanly_planner=Mock(), _api_progress_snapshot=Mock(),
                                      _api_battle_quest_snapshot=Mock())

    def count(self, data, identity=1):
        p = integration.planner_for(self.engine, ROOT, ROOT, identity, battle_state=data)
        return p.options['third_boss_party_count']

    def test_require_ten_distinct_supported_units_and_exact_catalog_boss(self):
        self.assertTrue(integration._can_add_third_boss_party(ROOT, state()))
        for s in (state(9), state(9, owned_unit_ids=state(9)['owned_unit_ids']+[100101,99999999]),
                  state(difficulty=4), state(party_count=1), state(region=5), state(quest_id=770110101),
                  state(quest_id=9999)):
            self.assertFalse(integration._can_add_third_boss_party(ROOT, s))
        self.assertFalse(integration._can_add_third_boss_party(ROOT / 'missing', state()))

    def test_current_battle_is_pinned_and_next_battle_obeys_setting(self):
        self.assertEqual(self.count(state()), 2)
        self.assertEqual(self.monitor['lanly_third_boss_party_count'], 1)
        self.monitor['lanly_auto_third_boss'] = False
        self.assertEqual(self.count(state()), 2)
        self.assertEqual(self.count(state(), 2), 1)

    def test_no_changes_to_custom_endpoint_manual_count_or_disabled_fast_mode(self):
        for n, delta in enumerate([dict(lanly_third_boss_party_count=2), dict(lanly_third_boss_party_count=3),
                                    dict(lanly_endpoint='http://127.0.0.1:8123'), dict(fast_verified_actions=False),
                                    dict(lanly_auto_third_boss=False)]):
            with patch.dict(self.monitor, delta):
                self.assertEqual(self.count(state(),n),delta.get('lanly_third_boss_party_count',1))
                self.assertFalse(self.engine._lanly_added_party)

    def test_no_ephemeral_service_restart_for_non_boss_and_no_cross_run_override(self):
        self.assertEqual(self.count(state()), 2)
        self.assertEqual(self.count(state(region=4,party_count=1),2), 2)
        self.assertFalse(self.engine._lanly_added_party)
        self.assertEqual(self.count(state(9),3), 1)

    def test_noop_can_fall_back_once_without_changing_wire_request(self):
        planner = self.engine._lanly_planner
        options = []
        def poll(uid, data, **kwargs):
            self.assertEqual(data['party_count'], 3)
            options.append(planner.options['third_boss_party_count'])
            return {'action':'noop'}
        planner.poll.side_effect = poll
        with patch.object(integration, 'current_roster', return_value={'runToken':'test'}), \
             patch.object(integration,'input_status',return_value={}), \
             patch.object(integration,'build_team_state',return_value=state()):
            for _ in range(2):
                integration.engine_plan(self.engine, ROOT, ROOT)
        self.assertEqual(options, [2,1,1])

    def test_manual_retry_limit_and_errors_never_replaced_by_new_requests(self):
        with patch.object(integration,'current_roster',return_value={'runToken':'test'}), \
             patch.object(integration,'input_status',return_value={}), \
             patch.object(integration,'build_team_state',return_value=state()):
            for action in ('manual','retry_run','pending','error'):
                planner = self.engine._lanly_planner
                planner.poll.reset_mock()
                planner.poll.return_value = dict(action=action)
                self.assertEqual(integration.engine_plan(self.engine, ROOT, ROOT)['action'], action)
                planner.poll.assert_called_once()

