"""Global portrait preference and final battle guards, without a live device."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from battle_role_rules import disabled_role_ids
from lanly_integration import current_roster
from liming_maze_assistant import App
from multi_instance import ProfileStore
from runtime_support import ConfigurationBusyError
from team_portrait_settings import SharedTeamPortraitSettings
import tests.test_boss_team_tabs as tabs
import tests.test_disabled_battle_roles as disabled


class PortraitSettingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = SharedTeamPortraitSettings(self.root)
        self.worker = SharedTeamPortraitSettings(self.root)

    def test_default_off_and_shared_changes_in_both_directions(self):
        self.assertFalse(self.worker.read())
        self.manager.set(True)
        self.assertTrue(self.worker.poll())
        self.assertFalse(SharedTeamPortraitSettings(self.root / 'other').read())
        self.manager.set(False)
        self.assertFalse(self.worker.poll())

    def test_explicit_values_from_504_survive_the_default_change(self):
        self.manager.path.parent.mkdir(parents=True, exist_ok=True)
        for enabled, raw in ((True, b'{"schemaVersion":1,"enabled":true}'),
                             (False, b'{"schemaVersion":1,"enabled":false}')):
            with self.subTest(enabled=enabled):
                self.manager.path.write_bytes(raw)
                self.assertIs(SharedTeamPortraitSettings(self.root).read(), enabled)
                self.assertIs(self.worker.poll(), enabled)
                self.assertEqual(self.manager.path.read_bytes(), raw)

    def test_corrupt_settings_are_never_replaced_on_save(self):
        self.manager.set(False)
        for raw in (b'{', b'{"schemaVersion":true,"enabled":false}',
                    b'{"schemaVersion":1,"enabled":0}', b'{"schemaVersion":2,"enabled":false}',
                    b'{"schemaVersion":1,"enabled":false}' + b' ' * 4096):
            with self.subTest(prefix=raw[:36]):
                self.manager.path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    self.worker.poll()
                with self.assertRaises(ValueError):
                    self.manager.set(True)
                self.assertEqual(self.manager.path.read_bytes(), raw)


class PortraitBattleGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        disabled.BattleRoleFormationTests.setUpClass()

    def setUp(self):
        case = disabled.BattleRoleFormationTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.app, self.engine, self.cfg = case.app, case.engine, case.cfg
        self.flow, self.names, self.ids = case.flow, case.names, case.ids
        self.cfg.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'config.json'
        self.manager = SharedTeamPortraitSettings(self.cfg.path.parent)
        self.cfg._managed_play_profile['disabled_role_ids'] = []
        self.app._auto_team_target_signature = tuple(self.names[1:])
        self.flow.selected = self.names[1:]

    def start(self, frame=None):
        return self.app._auto_team_start_battle(
            'd1', self.flow.frame if frame is None else frame, '特别装备完成')

    def enable_portraits(self):
        self.cfg.team_portrait_check_enabled = False
        self.manager.set(True)
        self.assertFalse(App._sync_team_portrait_check(self.app))
        self.assertTrue(self.cfg.team_portrait_check_enabled)

    def boss(self, count=3):
        groups = [list('ABCDE'), list('FGHIJ'), self.names[1:]][:count]
        self.app._auto_team_multi_boss_mode = True
        self.app._auto_team_boss_preclear_all_completed = True
        self.app._auto_team_multi_boss_targets = groups
        self.app._auto_boss_tab_team, self.app._auto_boss_tab_hits = 3, 2
        self.app._verified_boss_parties = {1: tuple(groups[0]), 2: tuple(groups[1])}
        return tabs.BossTeamTabTests.frame(3)

    def test_default_off_checks_slot_count_without_loading_portraits(self):
        self.flow.selected = self.names[2:]
        self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()
        self.flow.selected = self.names[1:]
        self.assertIn('开始战斗', self.start())
        self.engine.detect_selected_team_slot_occupancy.assert_called()
        self.engine.detect_selected_team_members.assert_not_called()
        self.assertFalse(self.manager.path.exists())

    def test_on_without_exclusions_checks_all_identities(self):
        self.enable_portraits()
        self.flow.selected = self.names[:5]
        self.assertIsNone(self.start())
        self.flow.selected = self.names[1:]
        with patch.object(self.engine, 'detect_selected_team_members',
                          return_value=disabled.bottom_members(self.names[1:5])):
            self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()
        self.assertIn('开始战斗', self.start())

    def test_turning_off_before_start_ignores_poll_interval_and_skips_portraits(self):
        self.enable_portraits()
        self.app._portrait_next_poll = float('inf')
        self.manager.set(False)
        self.flow.selected = self.names[:5]
        self.assertIn('开始战斗', self.start())
        self.assertFalse(self.cfg.team_portrait_check_enabled)
        self.engine.detect_selected_team_members.assert_not_called()
        self.engine.detect_selected_team_slot_occupancy.assert_called()
        self.app._auto_tap_base.assert_called_once()

    def test_turning_on_before_start_rejects_same_count_wrong_party(self):
        self.manager.set(False)
        self.assertFalse(App._sync_team_portrait_check(self.app))
        self.app._portrait_next_poll = float('inf')
        self.manager.set(True)
        self.flow.selected = self.names[:5]
        self.assertIsNone(self.start())
        self.assertTrue(self.cfg.team_portrait_check_enabled)
        self.app._auto_tap_base.assert_not_called()

    def test_off_keeps_slot_count_range_and_uniqueness_checks(self):
        self.manager.set(False)
        for slots in ([], [1, 2, 3, 4], [1, 2, 3, 4, 4], [0, 1, 2, 3, 4], [1, 2, 3, 4, 6]):
            with self.subTest(slots=slots), patch.object(
                    self.engine, 'detect_selected_team_slot_occupancy', return_value=slots):
                self.assertIsNone(self.start())
        self.engine.detect_selected_team_members.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_off_with_exclusions_rejects_disabled_target_even_when_actual_party_allowed(self):
        self.manager.set(False)
        self.cfg._managed_play_profile['disabled_role_ids'] = self.ids[:1]
        self.app._auto_team_target_signature = tuple(self.names[:5])
        self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()
        self.engine.detect_selected_team_members.assert_not_called()

    def test_current_roster_overrides_old_scan_and_confirmed_portrait_markers(self):
        self.manager.set(False)
        self.assertIs(current_roster(self.engine), self.engine.current_api_team_roster)
        with patch.object(self.engine, 'team_seen_excluded_roles', {self.names[1]: object()}), \
                patch.object(self.engine, 'team_marker_confirmed', {self.names[2]}):
            self.assertIn('开始战斗', self.start())
        self.engine.detect_selected_team_members.assert_not_called()
        self.app._auto_tap_base.assert_called_once()

    def test_current_roster_rejects_real_npc_api_marker_and_manual_exclusion(self):
        self.manager.set(False)
        roster = self.engine.current_api_team_roster
        target = next(unit for unit in roster['ownedUnits'] if unit['unitId'] == self.ids[1])
        with patch.object(self.engine, 'team_seen_excluded_roles', {}), \
                patch.object(self.engine, 'team_marker_confirmed', set()):
            with patch.dict(target, unitType=2):
                self.assertIs(current_roster(self.engine), roster)
                self.assertIsNone(self.start())
            with patch.object(self.engine, 'api_marked_role_names', {self.names[1]}):
                self.assertIsNone(self.start())
            self.cfg._managed_play_profile['disabled_role_ids'] = self.ids[1:2]
            self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()
        self.engine.detect_selected_team_members.assert_not_called()

    def test_missing_or_invalid_roster_keeps_visual_and_api_exclusions(self):
        self.manager.set(False)
        roster = self.engine.current_api_team_roster
        for invalid in (None, dict(roster, observedAt=0), dict(roster, complete=False)):
            with patch.object(self.engine, 'current_api_team_roster', invalid):
                self.assertIsNone(current_roster(self.engine))
                for source, value in (('team_seen_excluded_roles', {self.names[1]: object()}),
                                      ('team_marker_confirmed', {self.names[1]}),
                                      ('api_marked_role_names', {self.names[1]})):
                    with self.subTest(roster=invalid, source=source), patch.object(self.engine, source, value):
                        self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()

    def test_off_rejects_duplicate_or_blank_target_even_with_five_slots(self):
        self.manager.set(False)
        for invalid in ('', self.names[-1]):
            with self.subTest(invalid=invalid):
                self.app._auto_team_target_signature = (invalid, *self.names[2:])
                self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()

    def test_on_with_exclusions_rejects_disabled_unknown_or_misplaced_actual_member(self):
        self.enable_portraits()
        self.cfg._managed_play_profile['disabled_role_ids'] = self.ids[:1]
        self.flow.selected = self.names[:5]
        self.assertIsNone(self.start())
        self.flow.selected = self.names[1:]
        with patch.object(self.engine, 'detect_selected_team_members',
                          return_value=disabled.bottom_members(self.names[1:5])):
            self.assertIsNone(self.start())
        for slots in ([1, 2, 3, 5, 5], [1, 2, 3, 4, 0], [1, 2, 3, 4, 6]):
            with self.subTest(slots=slots), patch.object(
                    self.engine, 'detect_selected_team_slot_occupancy', return_value=slots):
                self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()
        self.assertIn('开始战斗', self.start())

    def test_off_with_exclusions_still_checks_count_without_reading_portraits(self):
        self.manager.set(False)
        self.cfg._managed_play_profile['disabled_role_ids'] = self.ids[:1]
        self.flow.selected = self.names[2:]
        self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()
        self.flow.selected = self.names[1:]
        self.assertIn('开始战斗', self.start())
        self.engine.detect_selected_team_members.assert_not_called()

    def test_off_refreshes_just_saved_exclusions_before_start(self):
        self.manager.set(False)
        store = ProfileStore(self.cfg.path.parent)
        profile = store.save(name='A', serial='d1')
        self.cfg._managed_play_profile = profile
        self.assertFalse(App._sync_disabled_roles(self.app))
        store.save(identity=profile['id'], name='A', serial='d1', disabled_role_ids=self.ids[1:2])
        self.assertIsNone(self.start())
        self.assertEqual(disabled_role_ids(self.cfg), {self.ids[1]})
        self.app._auto_tap_base.assert_not_called()

    def test_off_boss_checks_count_on_last_tab_without_reading_portraits(self):
        self.manager.set(False)
        frame = self.boss()
        self.flow.selected = self.names[2:]
        self.assertIsNone(self.start(frame))
        self.app._auto_tap_base.assert_not_called()
        self.flow.selected = self.names[1:]
        self.assertIn('开始战斗', self.start(frame))
        self.engine.detect_selected_team_members.assert_not_called()

    def advance_tab(self, tab, *, known=()):
        frame = tabs.BossTeamTabTests.frame(tab)
        self.app._auto_team_multi_boss_mode = True
        self.app._auto_team_boss_preclear_all_completed = True
        self.app._auto_team_multi_boss_targets = [self.names[1:], list('ABCDE'), list('FGHIJ')]
        self.app._auto_team_batch_plan_ready = True
        self.app._auto_team_batch_plan = []
        self.app._auto_team_batch_cursor = 0
        self.app._auto_team_confirmed_slot_count = 5
        self.app._auto_team_multi_boss_pending_team = 0
        self.app._confirmed_boss_active_team = lambda *_: tab
        if not hasattr(self.app, '_verified_boss_parties'):
            self.app._verified_boss_parties = {}
        result = dict(team_selected_slot_count=5, team_selected_names=list(known))
        group = self.app._auto_team_multi_boss_targets[tab - 1]
        self.app._auto_team_batch_selection_step('d1', frame, result, group, True)

    def test_on_boss_checks_first_and_second_tab_before_advancing(self):
        self.enable_portraits()
        for tab, group in enumerate((self.names[1:], list('ABCDE')), 1):
            with self.subTest(tab=tab):
                self.app._auto_tap_base.reset_mock()
                self.flow.selected = self.names[:5]
                self.advance_tab(tab)
                self.app._auto_tap_base.assert_not_called()
                self.assertNotIn(tab, self.app._verified_boss_parties)
                self.flow.selected = group
                self.advance_tab(tab)
                self.app._auto_tap_base.assert_called_once()
                self.assertEqual(self.app._verified_boss_parties[tab], tuple(group))
                self.assertEqual(self.app._auto_team_multi_boss_pending_team, tab + 1)

    def test_off_boss_before_advancing_uses_current_count_then_checks_exclusions(self):
        self.manager.set(False)
        self.assertFalse(App._sync_team_portrait_check(self.app))
        self.flow.selected = self.names[2:]
        self.advance_tab(1)
        self.app._auto_tap_base.assert_not_called()
        self.flow.selected = self.names[1:]
        self.advance_tab(1)
        self.app._auto_tap_base.assert_called_once()
        self.engine.detect_selected_team_members.assert_not_called()
        self.cfg._managed_play_profile['disabled_role_ids'] = self.ids[:1]
        self.flow.selected = self.names[:5]
        self.advance_tab(2, known=self.flow.selected)
        self.assertNotIn(2, self.app._verified_boss_parties)
        self.app._auto_tap_base.assert_called_once()
        self.engine.detect_selected_team_members.assert_not_called()

    def test_on_boss_rejects_wrong_members_even_without_exclusions(self):
        self.enable_portraits()
        frame = self.boss()
        self.flow.selected = self.names[:5]
        self.assertIsNone(self.start(frame))
        self.app._auto_tap_base.assert_not_called()
        self.flow.selected = self.names[1:]
        self.assertIn('开始战斗', self.start(frame))

    def test_off_boss_with_exclusions_requires_prior_tabs_and_safe_targets_without_portraits(self):
        self.manager.set(False)
        self.cfg._managed_play_profile['disabled_role_ids'] = self.ids[:1]
        frame = self.boss()
        previous = self.app._verified_boss_parties.pop(2)
        self.assertIsNone(self.start(frame))
        self.app._verified_boss_parties[2] = previous
        self.app._auto_team_multi_boss_targets[2] = self.names[:5]
        self.assertIsNone(self.start(frame))
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_team_multi_boss_targets[2] = self.names[1:]
        self.assertIn('开始战斗', self.start(frame))
        self.engine.detect_selected_team_members.assert_not_called()

    def test_off_two_party_boss_unused_third_tab_must_be_empty(self):
        self.manager.set(False)
        frame = self.boss(count=2)
        self.flow.selected = self.names[1:2]
        self.assertIsNone(self.start(frame))
        self.app._auto_tap_base.assert_not_called()
        self.flow.selected = []
        self.assertIn('开始战斗', self.start(frame))
        self.engine.detect_selected_team_members.assert_not_called()

    def test_enabling_during_boss_invalidates_checks_made_by_count(self):
        self.manager.set(False)
        self.assertFalse(App._sync_team_portrait_check(self.app))
        frame = self.boss()
        self.manager.set(True)
        self.assertIsNone(self.start(frame))
        self.assertTrue(self.cfg.team_portrait_check_enabled)
        self.assertFalse(self.app._verified_boss_parties)
        self.app._auto_tap_base.assert_not_called()

    def test_corrupt_preference_after_off_falls_back_to_enabled(self):
        self.manager.set(False)
        self.assertFalse(App._sync_team_portrait_check(self.app))
        self.manager.path.write_bytes(b'{')
        self.flow.selected = self.names[:5]
        self.assertIsNone(self.start())
        self.assertTrue(self.cfg.team_portrait_check_enabled)
        self.assertEqual(self.manager.path.read_bytes(), b'{')
        self.app._auto_tap_base.assert_not_called()

    def test_busy_settings_block_start_until_next_read(self):
        self.manager.set(False)
        self.assertFalse(App._sync_team_portrait_check(self.app))
        with patch.object(SharedTeamPortraitSettings, 'poll', side_effect=ConfigurationBusyError):
            self.assertIsNone(self.start())
        self.app._auto_tap_base.assert_not_called()
        self.assertIn('开始战斗', self.start())
