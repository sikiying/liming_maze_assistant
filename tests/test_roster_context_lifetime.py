"""An idle run keeps proven inventory without refreshing stale battle inputs."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from labyrinth_roster import LabyrinthRosterStore, usable_roster
from lanly_integration import build_team_state, current_roster, engine_plan


class RosterContextLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.now = 100000.
        self.enterContext(patch('labyrinth_roster.time.time', side_effect=lambda: self.now))
        self.snapshot = dict(complete=True, runToken='fixture-run', enterId=42,
            observedAt=self.now - 10800, maxAgeSeconds=300,
            ownedUnits=[dict(unitId=100101, unitType=1)], decks=[],
            decisionContext=dict(difficulty=5, relicsComplete=True, ownedRelicIds=[], gold=1000))
        self.proof = dict(enter_id=42, run_token='fixture-run', scope_matches=True,
                          allow_stale_same_run=True)

    def test_three_hour_old_complete_inventory_needs_explicit_same_owner_and_run_proof(self):
        before = deepcopy(self.snapshot)
        self.assertIsNone(usable_roster(self.snapshot, enter_id=42))
        self.assertIs(usable_roster(self.snapshot, **self.proof), self.snapshot)
        self.assertEqual(self.snapshot, before)
        self.assertEqual(self.snapshot['observedAt'], self.now - 10800)

    def test_each_missing_or_changed_identity_boundary_revokes_stale_inventory(self):
        for change in (dict(allow_stale_same_run=False), dict(scope_matches=False),
                       dict(run_token=None), dict(run_token='different-run'),
                       dict(enter_id=None), dict(enter_id=0), dict(enter_id=43)):
            with self.subTest(change=change):
                self.assertIsNone(usable_roster(self.snapshot, **dict(self.proof, **change)))

    def test_future_or_invalid_stamps_and_invalid_completeness_are_never_retained(self):
        for change in (dict(observedAt=self.now + 1), dict(observedAt=float('nan')),
                       dict(observedAt=float('inf')), dict(observedAt=True),
                       dict(complete=False), dict(ownedUnits=[dict(unitId=True, unitType=1)]),
                       dict(runToken=''), dict(enterId=None)):
            with self.subTest(change=change):
                self.assertIsNone(usable_roster(dict(self.snapshot, **change), **self.proof))
        for age in (float('nan'), float('inf'), -1, 'invalid'):
            with self.subTest(max_age_seconds=age):
                self.assertIsNone(usable_roster(self.snapshot, max_age_seconds=age, **self.proof))

    def test_an_expected_run_token_also_protects_fresh_snapshots(self):
        fresh = dict(self.snapshot, observedAt=self.now)
        self.assertIsNone(usable_roster(fresh, enter_id=42, run_token='other-run'))

    def test_recruit_invalidation_new_enter_and_proxy_restart_override_retention(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'progress.json'
            store = LabyrinthRosterStore(path)
            complete = store.observe('/labyrinth/resume', {'data': {'enter_id': 42,
                'unit_list': [{'unit_id': 100101, 'unit_type': 1}], 'relic_list': [], 'difficulty': 5}})
            proof = dict(self.proof, run_token=complete['runToken'])
            self.now += 10800
            self.assertIs(usable_roster(complete, **proof), complete)
            invalidated = store.observe('/labyrinth/summon_unit', {'data': {}})
            self.assertIsNone(usable_roster(invalidated, **proof))
            next_run = store.observe('/labyrinth/enter', {'data': {'enter_id': 43,
                'unit_list': [{'unit_id': 100201, 'unit_type': 1}], 'relic_list': []}})
            self.assertIsNone(usable_roster(next_run, **proof))
            LabyrinthRosterStore(path)
            restarted = json.loads(store.path.read_text(encoding='utf-8'))
            self.assertIsNone(usable_roster(restarted, **proof))


class LanlyContextReadinessTests(unittest.TestCase):
    # Do not inherit/rerun the lifetime assertions; only share setup below.
    def setUp(self):
        RosterContextLifetimeTests.setUp(self)
        self.progress = dict(enterId=42, blockId=10101, area=1)
        self.quest = dict(questId=7001, kind='normal')
        self.engine = SimpleNamespace(cfg=SimpleNamespace(device_serial='device-a', data={
            'monitor': {}, 'autopcr': dict(account_alias='account-a', native_server_id='cn-xiaomi', difficulty=5)}),
            current_api_team_roster=self.snapshot,
            _api_progress_snapshot=Mock(side_effect=lambda: self.progress),
            _api_battle_quest_snapshot=Mock(side_effect=lambda: self.quest))
        self.lease = dict(scope=('device-a', 'account-a', 'scoped/progress.json', 'cn-xiaomi'),
                          run_token='fixture-run', enter_id=42)
        self.planner = Mock()
        self.planner.poll.return_value = dict(action='pending', message='fixture model pending')
        self.enterContext(patch('lanly_integration.planner_for', return_value=self.planner))

    def plan(self):
        return engine_plan(self.engine, Path('unused-program'), Path('unused-state'))

    def test_model_can_use_same_run_idle_inventory_only_with_a_trusted_scope_lease(self):
        self.assertIsNone(current_roster(self.engine, self.progress))
        self.engine._api_roster_lease = self.lease
        before = deepcopy(self.snapshot)
        self.assertIs(current_roster(self.engine, self.progress), self.snapshot)
        result = self.plan()
        self.assertEqual(result['action'], 'pending')
        self.assertEqual(self.planner.poll.call_args.args[1]['owned_unit_ids'], [100101])
        self.assertEqual(self.snapshot, before)

    def test_owner_run_enter_and_server_changes_block_before_model_poll(self):
        for change in (dict(scope=('device-b', 'account-a', 'scoped/progress.json', 'cn-xiaomi')),
                       dict(scope=('device-a', 'account-b', 'scoped/progress.json', 'cn-xiaomi')),
                       dict(scope=('device-a', 'account-a', '', 'cn-xiaomi')),
                       dict(scope=('device-a', 'account-a', 'scoped/progress.json', 'cn-vivo')),
                       dict(run_token='different-run'), dict(enter_id=43)):
            with self.subTest(change=change):
                self.engine._api_roster_lease = dict(self.lease, **change)
                self.planner.poll.reset_mock()
                result = self.plan()
                self.assertEqual(result.get('reason'), 'missing_roster_inventory')
                self.assertEqual(result.get('recovery'), 'resume_context')
                self.planner.poll.assert_not_called()

    def test_missing_roster_progress_and_battle_all_request_resume_without_empty_teams(self):
        self.snapshot['observedAt'] = self.now
        for missing, reason in (('roster', 'missing_roster_inventory'),
                                ('progress', 'missing_progress_context'), ('quest', 'missing_battle_context')):
            with self.subTest(missing=missing):
                self.engine.current_api_team_roster = None if missing == 'roster' else self.snapshot
                self.progress = {} if missing == 'progress' else dict(enterId=42, blockId=10101, area=1)
                self.quest = {} if missing == 'quest' else dict(questId=7001, kind='normal')
                result = self.plan()
                self.assertEqual(result['action'], 'error')
                self.assertEqual(result.get('reason'), reason)
                self.assertEqual(result.get('recovery'), 'resume_context')
                self.assertNotIn('parties', result)
                self.planner.poll.assert_not_called()

    def test_no_progress_or_new_enter_cannot_renew_a_stale_pool(self):
        self.engine._api_roster_lease = self.lease
        for progress in ({}, dict(enterId=43, blockId=10101, area=1)):
            with self.subTest(progress=progress):
                self.assertIsNone(current_roster(self.engine, progress))
                self.assertEqual(self.snapshot['observedAt'], self.now - 10800)

    def test_fresh_snapshot_with_old_owner_lease_is_also_rejected(self):
        self.snapshot['observedAt'] = self.now
        self.engine._api_roster_lease = dict(self.lease,
            scope=('device-a', 'old-account', 'scoped/progress.json', 'cn-xiaomi'))
        self.assertIsNone(current_roster(self.engine, self.progress))

    def test_direct_builder_rejects_cross_enter_ownership_and_missing_ids(self):
        cfg = self.engine.cfg
        for roster in (dict(self.snapshot, enterId=43), dict(self.snapshot, enterId=None)):
            with self.subTest(roster_enter=roster['enterId']):
                with self.assertRaisesRegex(ValueError, '角色池'):
                    build_team_state(cfg, roster, self.progress, self.quest)
        with self.assertRaisesRegex(ValueError, '关卡ID'):
            build_team_state(cfg, self.snapshot, self.progress, {'kind': 'normal'})

    def test_relic_recovery_keeps_its_existing_specific_contract(self):
        self.snapshot['observedAt'] = self.now
        self.snapshot['decisionContext']['relicsComplete'] = False
        result = self.plan()
        self.assertEqual(result.get('reason'), 'missing_relic_inventory')
        self.assertEqual(result.get('recovery'), 'resume_relics')
        self.planner.poll.assert_not_called()

    def test_malformed_relic_context_requests_recovery_before_model_poll(self):
        self.snapshot['observedAt'] = self.now
        for malformed in (None, [], 'invalid'):
            with self.subTest(malformed=malformed):
                self.snapshot['decisionContext'] = malformed
                result = self.plan()
                self.assertEqual(result.get('reason'), 'missing_relic_inventory')
                self.assertEqual(result.get('recovery'), 'resume_relics')
                self.planner.poll.assert_not_called()


if __name__ == '__main__':
    unittest.main()
