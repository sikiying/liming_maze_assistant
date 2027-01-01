"""Exercise real team selection and start guards with local fixtures and mock input."""
from pathlib import Path
import json
import tempfile
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from battle_role_rules import disabled_role_ids, role_unit_id
from liming_maze_assistant import App, ConfigManager
from multi_instance import ProfileStore
import tests.test_api_team_roster as api
import tests.test_boss_team_tabs as tabs
import tests.test_lanly_integration as lanly
import tests.test_lanly_two_party_boss as boss
import tests.test_selected_team_owned_identity as portraits


def bottom_members(names):
    return [SimpleNamespace(name=name, center=(x, 396), match_score=.99, match_gap=.2)
            for name, x in zip(names, (82, 177, 271, 366, 461))]


class BattleRoleProfileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = ProfileStore(self.root)

    def test_variant_ids_do_not_merge(self):
        self.assertEqual(role_unit_id(dict(unit_id='1002')), 100201)
        self.assertEqual(role_unit_id(dict(template='unit/icon_unit_100261.png')), 100201)
        self.assertEqual(role_unit_id(dict(db_unit_id=136401, original_unit_id=100201)), 136401)
        self.assertIsNone(role_unit_id(dict(name='优衣')))

    def test_persistence_isolated_from_shared_config_and_other_devices(self):
        row = self.store.save(name='A', serial='d1', account_alias='a', disabled_role_ids=[100201, 100201])
        other = self.store.save(name='B', serial='d2', account_alias='b')
        cfg = ConfigManager(self.root / 'config.json')
        cfg.bind_device('d1')
        cfg.apply_managed_profile(ProfileStore(self.root).get(row['id']))
        self.assertEqual(disabled_role_ids(cfg), {100201})
        cfg.save()
        cfg.bind_device('d2')
        self.assertFalse(disabled_role_ids(cfg))
        cfg.apply_managed_profile(other)
        self.assertFalse(disabled_role_ids(cfg))
        self.assertNotIn('disabled_role_ids', cfg.data['monitor'])
        self.assertEqual(self.store.get(row['id'])['disabled_role_ids'], [100201])

    def test_older_editor_does_not_overwrite_another_windows_edits(self):
        row = self.store.save(name='A', serial='d1')
        self.store.save(identity=row['id'], name='A', serial='d1', disabled_role_ids=[100101])
        saved = self.store.save(identity=row['id'], name='A', serial='d1', baseline=row,
                                target_score=123, disabled_role_ids=[])
        self.assertEqual(saved['disabled_role_ids'], [100101])
        with self.assertRaisesRegex(ValueError, '另一个窗口'):
            self.store.save(identity=row['id'], name='A', serial='d1', baseline=row, disabled_role_ids=[100201])
        with self.assertRaises(ValueError):
            self.store.save(identity=row['id'], name='A', serial='d1', disabled_role_ids=[True])
        self.assertEqual(self.store.get(row['id'])['disabled_role_ids'], [100101])

    def test_explicit_copy_respects_conflicts_and_snapshots_empty_source(self):
        source = self.store.save(name='A', account_alias='a', serial='d1', disabled_role_ids=[])
        target = self.store.save(name='B', account_alias='b', serial='d2', disabled_role_ids=[])
        fields = dict(identity=target['id'], name='B', account_alias='b', serial='d2')
        current = self.store.save(**fields, disabled_role_ids=[100101])
        with self.assertRaisesRegex(ValueError, '另一个窗口'):
            self.store.save(**fields, baseline=target, copy_from=source['id'], copy_disabled_roles=True)
        self.assertEqual(self.store.get(target['id']), current)
        copied = self.store.save(**fields, baseline=current, copy_from=source['id'], copy_disabled_roles=True)
        self.assertEqual(copied['disabled_role_ids'], [])
        self.assertNotIn('disabled_role_ids', copied['copied_settings']['settings']['monitor'])
        self.store.save(identity=source['id'], name='A', account_alias='a', serial='d1', disabled_role_ids=[100301])
        self.assertEqual(self.store.get(target['id'])['disabled_role_ids'], [])

    def test_legacy_profile_defaults_to_empty_and_copy_preserves_target_exclusions(self):
        source = self.store.save(name='A', account_alias='a', serial='d1')
        payload = json.loads(self.store.path.read_text(encoding='utf-8'))
        del payload['profiles'][0]['disabled_role_ids']
        self.store.path.write_text(json.dumps(payload), encoding='utf-8')
        self.assertEqual(self.store.get(source['id'])['disabled_role_ids'], [])
        target = self.store.save(name='B', account_alias='b', serial='d2', disabled_role_ids=[100101])
        copied = self.store.save(identity=target['id'], name='B', account_alias='b', serial='d2',
                                 copy_from=source['id'])
        self.assertEqual(copied['disabled_role_ids'], [100101])
        self.assertNotIn('disabled_role_ids', copied['copied_settings']['settings']['monitor'])


class BattleRoleFormationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        api.ApiFormationTests.setUpClass()

    def setUp(self):
        self.flow = api.ApiFormationTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.app, self.engine, self.cfg = self.flow.app, self.flow.engine, self.flow.cfg
        self.names = [role['name'] for role in self.flow.roles]
        self.ids = [role['db_unit_id'] for role in self.flow.roles]
        self.cfg._managed_play_profile = dict(disabled_role_ids=self.ids[:1])
        self.engine.detect_selected_team_members.side_effect = lambda _: bottom_members(self.flow.selected)

    def test_highest_ranked_and_required_preset_member_is_replaced_without_changing_inventory(self):
        self.cfg.data.update(preset_teams=[dict(id='p', required_roles=self.names[:1])],
                             preset_team_runtime=dict(manual_team_id='p'))
        result = self.flow.result()
        self.assertEqual(result['team_target_names'], self.names[1:])
        self.assertFalse(result['team_api_lineup_unchanged'])
        self.assertEqual(result['team_accumulated_selectable_count'], 5)
        self.assertEqual(result['team_accumulated_role_count'], 6)
        self.assertEqual(set(self.engine.team_seen_roles), set(self.names))
        self.assertEqual(self.cfg.data['profession_owned_counts']['输出'], 6)
        self.assertEqual(self.app._auto_team_rebuild_targets_from_scanned_pool(), self.names[1:])
        self.assertEqual(self.cfg.data['preset_teams'][0]['required_roles'], self.names[:1])

    def test_excluding_everyone_does_not_start_or_clear_the_existing_team(self):
        self.cfg._managed_play_profile['disabled_role_ids'] = self.ids
        for selected in ([], self.names[:5]):
            self.flow.selected = selected
            action, result = self.flow.control()
            self.assertIsNone(action)
            self.assertIn('禁用', result['operation'])
            self.assertFalse(result['team_api_lineup_unchanged'])
        self.app._auto_tap_base.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()

    def test_visual_scan_filters_only_after_ownership_is_counted(self):
        self.engine.reset_team_role_scan()
        self.engine.team_scan_active = self.engine.team_scan_completed = True
        self.engine.team_seen_roles = {r.name: r for r in self.flow.matches(self.names)}
        with patch.object(self.engine, 'current_api_team_roster', None), \
                patch.object(self.engine, 'update_owned_roles', return_value=False) as owned:
            result = self.engine.analyze(self.flow.frame)
        self.assertEqual(result['state'], 'team_setup')
        self.assertEqual([r['name'] for r in owned.call_args.args[0]], self.names)
        self.assertEqual(result['team_target_names'], self.names[1:])
        self.assertEqual(result['team_accumulated_selectable_count'], 5)
        self.assertEqual(result['team_accumulated_role_count'], 6)

    def test_complete_allowed_short_party_can_start_but_stale_deck_cannot_hide_an_unknown(self):
        self.cfg._managed_play_profile['disabled_role_ids'] = self.ids[:2]
        self.flow.selected = self.names[2:]
        self.engine.current_api_team_roster['decks'] = [dict(deckNumber=131, unitIds=self.ids[2:])]
        with patch.object(self.engine, 'detect_selected_team_members', return_value=self.flow.matches(self.names[2:4])):
            self.assertFalse(self.flow.result()['team_api_lineup_unchanged'])
        action, result = self.flow.control()
        self.assertIn('开始战斗', action)
        self.assertEqual(result['team_required_member_count'], 4)
        self.app._auto_tap_base.assert_called_once()

    def test_equipment_return_requires_current_members_even_when_slot_count_matches(self):
        self.app._auto_team_target_signature = tuple(self.names[1:])
        self.engine.special_equipment_done = True
        self.assertIsNone(self.app._auto_team_start_battle('d', self.flow.frame, '特别装备完成'))
        self.app._auto_tap_base.assert_not_called()
        self.flow.selected = self.names[1:]
        self.assertIn('开始战斗', self.app._auto_team_start_battle('d', self.flow.frame, '特别装备完成'))
        self.app._auto_tap_base.assert_called_once()

    def test_identity_must_be_at_the_occupied_slot(self):
        self.flow.selected = self.names[1:3]
        self.app._auto_team_target_signature = tuple(self.flow.selected)
        with patch.object(self.engine, 'detect_selected_team_slot_occupancy', return_value=[1, 3]):
            self.assertIsNone(self.app._auto_team_start_battle('d', self.flow.frame, '开始战斗'))
        self.app._auto_tap_base.assert_not_called()

    def test_saved_change_after_analysis_blocks_start_and_invalidates_inflight_plan(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cfg.path = Path(directory.name) / 'config.json'
        store = ProfileStore(self.cfg.path.parent)
        profile = store.save(name='A', serial='d1')
        self.cfg._managed_play_profile = profile
        self.app._auto_team_target_signature = tuple(self.flow.selected)
        self.engine.special_equipment_done = True
        planner = self.enterContext(patch.object(self.engine, '_lanly_planner', Mock(), create=True))
        self.assertFalse(App._sync_disabled_roles(self.app))
        store.save(identity=profile['id'], name='A', serial='d1', disabled_role_ids=self.ids[:1])
        self.assertIsNone(self.app._auto_team_start_battle('d1', self.flow.frame, '开始战斗'))
        self.assertFalse(self.engine.special_equipment_done)
        self.assertFalse(self.app._auto_team_target_signature)
        self.assertEqual(disabled_role_ids(self.cfg), {self.ids[0]})
        self.assertEqual(self.flow.result()['team_target_names'], self.names[1:])
        planner.invalidate.assert_called_once()
        self.app._auto_tap_base.assert_not_called()
        store.save(identity=profile['id'], name='B', serial='d2', disabled_role_ids=[])
        self.assertFalse(App._sync_disabled_roles(self.app, before_start=True))
        self.assertEqual(disabled_role_ids(self.cfg), {self.ids[0]})

    def test_failure_and_ex_without_counter_must_not_replay_the_old_team(self):
        self.cfg.data['monitor']['battle_failure_allow_reteam'] = False
        self.app._battle_failure_allow_reteam = MethodType(App._battle_failure_allow_reteam, self.app)
        self.app._auto_retry_preserve_team = True
        self.app._auto_ex_direct_start_without_counter = True
        self.engine.special_equipment_done = True
        self.assertTrue(self.app._prepare_retry_reteam())
        self.assertFalse(self.app._auto_ex_direct_start_without_counter)
        self.assertFalse(self.engine.special_equipment_done)
        self.app._auto_ex_direct_start_without_counter = True
        result = self.flow.result()
        result['team_api_roster'] = False
        App._auto_control(self.app, 'mock-device', self.flow.frame, result)
        self.app._find_team_start_battle_button.assert_not_called()
        self.app._start_team_preclear_burst.assert_called_once()

    def test_native_boss_never_backfills_with_a_disabled_member(self):
        names = [f'角色{i}' for i in range(17)]
        self.cfg.data['roles'] = [dict(name=name, db_unit_id=100101+i*100) for i, name in enumerate(names)]
        self.cfg._managed_play_profile['disabled_role_ids'] = [100101, 101401]
        self.engine.team_seen_roles = {n: SimpleNamespace(name=n, score=100-i) for i, n in enumerate(names)}
        groups = App._native_boss_targets(self.engine, names[:5])
        self.assertEqual(list(map(len, groups)), [5, 5, 5])
        self.assertEqual(sum(groups, []), names[1:13]+names[14:])

    def test_three_boss_tabs_require_proof_of_all_prior_teams(self):
        self.app._auto_team_multi_boss_mode = True
        self.app._auto_team_boss_preclear_all_completed = True
        groups = [list('ABCDE'), list('FGHIJ'), self.names[1:]]
        self.app._auto_team_multi_boss_targets = groups
        self.flow.selected = self.names[1:]
        frame = tabs.BossTeamTabTests.frame(3)
        self.app._auto_boss_tab_team, self.app._auto_boss_tab_hits = 3, 2
        self.app._verified_boss_parties = {1: tuple(groups[0])}
        self.assertIsNone(self.app._auto_team_start_battle('d', frame, '开始战斗'))
        self.app._verified_boss_parties[2] = tuple(groups[1])
        self.flow.selected = self.names[:5]
        self.assertIsNone(self.app._auto_team_start_battle('d', frame, '开始战斗'))
        self.app._auto_tap_base.assert_not_called()
        self.flow.selected = self.names[1:]
        self.assertIn('开始战斗', self.app._auto_team_start_battle('d', frame, '开始战斗'))

    def test_boss_pause_drops_earlier_tab_checks_and_restarts_formation(self):
        self.app._auto_team_boss_layout = True
        self.app._auto_team_multi_boss_mode = True
        self.app._auto_team_multi_boss_formation_complete = True
        self.app._verified_boss_parties = {1: tuple(self.names[1:])}
        self.app._recognition_pause_generation = 2
        action, result = self.flow.control()
        self.assertIsNone(action)
        self.assertIn('重新核对', result['operation'])
        self.assertFalse(self.app._verified_boss_parties)
        self.assertFalse(self.app._auto_team_multi_boss_formation_complete)
        self.app._auto_tap_base.assert_not_called()


class DisabledBossPartyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        boss.TwoPartyBossNavigationTests.setUpClass()

    def test_two_parties_must_match_when_leaving_each_tab_and_third_page_must_stay_empty(self):
        flow = boss.TwoPartyBossNavigationTests()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        app = flow.app
        app.log = Mock()
        app.cfg.data['roles'] = [dict(name='X', db_unit_id=100101)]
        app.cfg._managed_play_profile = dict(disabled_role_ids=[100101])
        app._auto_team_boss_preclear_all_completed = True
        app._verified_boss_parties = {}
        app.engine.detect_selected_team_members = lambda _: bottom_members(selected)
        app.engine.detect_selected_team_slot_occupancy = lambda _: list(range(1, len(selected)+1))
        for tab, group in enumerate(flow.groups, 1):
            app._auto_team_batch_plan_ready = True
            app._auto_team_confirmed_slot_count = 5
            app._auto_team_multi_boss_pending_team = 0
            frame, result = flow.observation(tab)
            flow.clock += 1
            selected = group[:-1] + ['X']
            before = app._auto_tap_base.call_count
            App._auto_team_batch_selection_step(app, 'd', frame, result, group, True)
            self.assertEqual(app._auto_tap_base.call_count, before)
            selected = group
            App._auto_team_batch_selection_step(app, 'd', frame, result, group, True)
            self.assertEqual(app._verified_boss_parties[tab], tuple(group))
        app.engine.special_equipment_done = True
        selected = list('ABCDX')
        before = app._auto_tap_base.call_count
        flow.finish(1, auto_equip=True)
        self.assertEqual(app._auto_tap_base.call_count, before)
        selected = flow.groups[0]
        flow.finish(1, auto_equip=True)
        self.assertEqual(app._auto_tap_base.call_args.args[2:4], (289, 77))
        # Earlier tabs use the same button locator to advance to the next team.
        app._find_team_start_battle_button.reset_mock()
        selected = ['X']
        flow.finish(3, auto_equip=True, slots=1)
        app._find_team_start_battle_button.assert_not_called()
        selected = []
        action, _ = flow.finish(3, auto_equip=True, slots=0)
        self.assertIn('开始战斗', action)


class RealPortraitBattleRuleTests(unittest.TestCase):
    def test_real_five_member_frame_detects_disabled_variant_without_hiding_its_portrait(self):
        fixtures = portraits.SelectedTeamRealFixtureTests
        fixtures.setUpClass()
        engine = fixtures.engine
        frame = fixtures.frames['team_setup_selected_dark']
        app = SimpleNamespace(engine=engine, cfg=engine.cfg)
        expected = ['千歌（礼服）', '咲恋（夏日）', '深月', '克萝茜', '忍']
        by_name = {r['name']: r['db_unit_id'] for r in app.cfg.data['roles']}
        app.cfg._managed_play_profile = dict(disabled_role_ids=[by_name['咲恋']])
        self.assertTrue(App._battle_party_matches(app, frame, expected))
        app.cfg._managed_play_profile['disabled_role_ids'] = [by_name['咲恋（夏日）']]
        self.assertFalse(App._battle_party_matches(app, frame, expected))
        self.assertEqual([m.name for m in engine.detect_selected_team_members(frame)], expected)


class LanlyBattleRuleChangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lanly.LanlyFormationIntegrationTests.setUpClass()

    def test_new_exclusion_changes_retry_but_does_not_rewrite_the_failed_attempt(self):
        flow = lanly.LanlyFormationIntegrationTests()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        failed = flow.started()
        first = flow.flow.roles[0]['db_unit_id']
        flow.cfg._managed_play_profile = dict(disabled_role_ids=[first])
        flow.choose([[1, 2, 3, 4, 5]])
        self.assertEqual(App._lanly_failure_decision(flow.app)['action'], 'team')
        self.assertNotIn(first, flow.planner.poll.call_args.args[1]['owned_unit_ids'])
        self.assertEqual(flow.planner.record_attempt.call_args.args[1], failed['state'])
        self.assertIn(first, failed['state']['owned_unit_ids'])
