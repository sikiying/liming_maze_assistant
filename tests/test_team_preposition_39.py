"""Real team frames, controlled roster/order and simulated input only."""
import time
from threading import Event
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App, normalize_name
import tests.test_team_test_real_fixtures as fixtures


TOP = [108301, 129001, 101001, 134401, 111401, 180601, 133501, 101801,
       119001, 110301, 123501, 181001, 113401, 105101, 122301, 130701]
LOW = [104401, 124801, 135301, 109101, 133201, 122401, 133001, 104601]


class PrepositionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.TeamTestRealFixtureTests.setUpClass()

    def setUp(self):
        case = fixtures.TeamTestRealFixtureTests()
        case.setUp()
        self.frames = case.frames
        self.engine = eng = case.engine
        self.configs = eng._role_configs_by_id()
        self.kind = 'normal'
        self.parties = [self.names(TOP[:5])]
        self.roster = dict(complete=True, observedAt=time.time(), runToken='run39', enterId=42,
                           ownedUnits=[dict(unitId=i, unitType=1) for i in reversed(TOP + LOW)])
        eng.current_api_team_roster = self.roster
        eng._api_progress_snapshot = lambda: dict(enterId=42, blockId=11, questId=777)
        eng._api_battle_quest_snapshot = lambda: dict(kind=self.kind, questId=777)
        eng._lanly_team_plan = lambda: dict(action='team', groups=self.parties)
        eng.detect_selected_team_slot_occupancy = Mock(return_value=[])
        eng.detect_selected_team_members = Mock(return_value=[])
        eng.detect_roles_on_fixed_grid = Mock(wraps=eng.detect_roles_on_fixed_grid)
        self.clock = 10.
        self.enterContext(patch('liming_maze_assistant.time.sleep'))
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.clock))
        self.app = a = SimpleNamespace(
            engine=eng, cfg=eng.cfg, log=Mock(), _auto_team_committed_names=set(),
            _auto_team_preclear_done=True, _auto_team_boss_preclear_all_completed=True,
            _auto_ready=lambda: True, _auto_tap_base=Mock(return_value=True),
            _auto_team_api_scroll_page=Mock(return_value=True))
        a.stop_event = Event()
        a._auto_team_confirmed_slot_count = 0
        a._reset_team_frame_stability = MethodType(App._reset_team_frame_stability, a)

    def names(self, ids):
        return [self.configs[i]['name'] for i in ids]

    def boss(self, group2):
        self.kind = 'boss'
        self.parties = [self.names(TOP[:5]), self.names(group2), self.names(TOP[5:10])]
        self.app._auto_team_boss_layout = self.app._auto_team_multi_boss_mode = True
        self.app._auto_team_multi_boss_active_team = 2

    def observe(self, frame=None):
        tab = 2 if self.kind == 'boss' else 1
        self.clock += .25
        if frame is None:
            frame = self.frames['boss_team2_selected.png' if tab == 2 else 'team_setup_selected_dark.png'].copy()
        result = self.engine.analyze_api_team_setup(frame)
        result['team_frame_stable'] = True
        if tab == 2:
            result.update(team_multi_boss_team=2, boss_active_team_confirmed=2)
            self.app._auto_team_multi_boss_targets = [list(map(normalize_name, g)) for g in self.parties]
        App._observe_team_api_view(self.app, 'offline', frame, result)
        return frame, result

    def act(self, frame, result):
        targets = tuple(map(normalize_name, self.parties[result.get('team_multi_boss_team', 1)-1]))
        return App._auto_team_api_selection_step(self.app, 'offline', frame, result, targets, True)

    def test_before_clear_all_parties_planned_without_list_scan(self):
        self.boss(LOW[:5])
        with patch.object(self.engine, '_team_portrait_candidates', side_effect=AssertionError('early scan')):
            r = self.engine.analyze_api_team_setup(self.frames['boss_team2_selected.png'], include_visible=False)
        self.assertTrue(any('第2队预排' in d and '3行1列' in d for d in r['details']))
        self.assertTrue(any('第3队预排' in d and '1行6列' in d for d in r['details']))
        self.engine.detect_roles_on_fixed_grid.assert_not_called()

    def test_normal_real_grid_five_verified_targets_six_probes_no_full_scan(self):
        with patch.object(self.engine, '_match_fast_patch', wraps=self.engine._match_fast_patch) as probe:
            f, r = self.observe()
            self.assertEqual(probe.call_count, 6)
        self.assertEqual(r['team_grid']['available'], 16)
        self.act(f, r)
        self.app._auto_tap_base.assert_not_called()
        f, r = self.observe()
        self.assertTrue(r['team_grid']['confirmed'])
        self.assertIn('同屏5个', self.act(f, r)[1])
        points = {call.args[2:4] for call in self.app._auto_tap_base.call_args_list}
        self.assertEqual(points, {(95,147), (187,147), (279,147), (371,148), (462,148)})
        self.assertEqual(self.app._auto_team_confirmed_slot_count, 0)
        self.assertEqual(len(self.app._auto_team_api_pending_names), 5)
        self.engine.detect_roles_on_fixed_grid.assert_not_called()
        self.app._auto_team_api_scroll_page.assert_not_called()

    def test_boss_second_tab_targets_only_without_returning_to_top(self):
        self.boss(LOW[:5])
        self.observe()
        f, r = self.observe()
        self.assertEqual(r['team_grid']['rows'], ((3, 200),))
        self.assertEqual(set(r['team_grid']['points']), set(map(normalize_name, self.parties[1])))
        self.assertIn('同屏5个', self.act(f, r)[1])
        self.app._auto_team_api_scroll_page.assert_not_called()
        self.engine.detect_roles_on_fixed_grid.assert_not_called()

    def test_identical_patches_skip_reclassification_but_each_new_target_is_checked(self):
        self.observe()
        with patch.object(self.engine, '_match_fast_patch', wraps=self.engine._match_fast_patch) as match:
            f, r = self.observe()
            self.assertEqual(r['team_grid']['reused_patches'], 6)
            match.assert_not_called()
            f[147, 187, 1] ^= 1
            self.assertEqual(self.observe(f)[1]['team_grid']['reused_patches'], 5)
            self.assertEqual(match.call_count, 1)
            self.roster['runToken'] = 'new-run'
            self.assertEqual(self.observe(f)[1]['team_grid']['reused_patches'], 0)
            self.assertEqual(match.call_count, 7)

    def test_pause_after_confirmation_invalidates_action(self):
        self.observe()
        f, r = self.observe()
        self.app._recognition_pause_generation = 5
        self.act(f, r)
        self.assertIn('过期', r['operation'])
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_team_api_scroll_page.assert_not_called()

    def test_native_boss_uses_same_three_precomputed_groups_as_controller(self):
        self.kind = 'boss'
        self.engine.get_route_region = lambda: 5
        with patch('liming_maze_assistant.lanly_enabled', return_value=False):
            result = self.engine.analyze_api_team_setup(self.frames['boss_team2_selected.png'])
            parties = App._auto_team_build_multi_boss_targets(self.app, result['team_target_names'])
        self.assertEqual(result['team_grid']['groups'], tuple(map(tuple, parties)))
        self.assertEqual(len(result['team_grid']['positions']), 15)

    def test_empty_view_uses_two_anchors_and_seeks_lower_row_only_once(self):
        self.parties = [self.names(LOW[:5])]
        self.observe()
        f, r = self.observe()
        self.assertEqual(r['team_grid']['checked'], 2)
        self.assertIn('第3行', self.act(f, r)[1])
        drag = self.app._auto_team_api_scroll_page
        self.assertFalse(drag.call_args.kwargs['toward_top'])
        self.assertGreater(drag.call_args.kwargs['distance'], 96)
        self.assertFalse(self.app._auto_team_api_coverage.status()['can_confirm_bottom'])
        self.observe()
        f, r = self.observe()
        self.act(f, r)
        self.assertEqual(drag.call_count, 1)
        self.assertIn('滑动未生效', r['operation'])
        self.assertIsNone(self.observe()[1]['team_grid'])
        self.engine.detect_roles_on_fixed_grid.assert_called_once()
        self.app._auto_tap_base.assert_not_called()

    def test_boss_seeks_previous_row_without_blind_taps(self):
        self.boss(TOP[10:15])
        self.observe()
        f, r = self.observe()
        self.assertIn('第2行', self.act(f, r)[1])
        self.assertTrue(self.app._auto_team_api_scroll_page.call_args.kwargs['toward_top'])
        self.app._auto_tap_base.assert_not_called()

    def test_freshness_tab_and_changed_inventory(self):
        self.boss(LOW[:5])
        frame, r = self.observe()
        self.assertFalse(self.observe(frame)[1]['team_grid'].get('confirmed'))
        self.app._recognition_pause_generation = 1
        self.assertFalse(self.observe()[1]['team_grid'].get('confirmed'))
        f, r = self.observe()
        self.assertTrue(r['team_grid']['confirmed'])
        r['boss_active_team_confirmed'] = 3
        self.act(f, r)
        self.assertIn('页签', r['operation'])
        self.engine._team_grid_disabled = None
        f, r = self.observe()
        self.roster['ownedUnits'].pop()
        self.act(f, r)
        self.assertIn('场次已变化', r['operation'])
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_team_api_scroll_page.assert_not_called()

    def test_npc_occupies_cell_and_wrong_position_uses_regular_matcher(self):
        self.parties = [self.names(TOP[2:7])]
        self.roster['ownedUnits'][-2]['unitType'] = 2
        f, r = self.observe()
        self.assertEqual(r['team_grid']['positions'][normalize_name(self.parties[0][0])], ((1,3),))
        # Swap two real patches while preserving both reference cards.
        f[105:191, 236:322], f[105:191, 419:505] = f[105:191, 419:505].copy(), f[105:191, 236:322].copy()
        self.assertIsNone(self.observe(f)[1]['team_grid'])
        self.engine.detect_roles_on_fixed_grid.assert_called_once()

    def test_filters_unknown_npc_and_disabled_speed_always_fall_back(self):
        f = self.frames['team_setup_selected_dark.png'].copy()
        f[65:89, 37:95] = 0
        self.assertIsNone(self.observe(f)[1]['team_grid'])
        self.engine.cfg.data['monitor']['fast_verified_actions'] = False
        self.assertIsNone(self.observe()[1]['team_grid'])
        self.engine.cfg.data['monitor']['fast_verified_actions'] = True
        self.roster['ownedUnits'].append(dict(unitId=9999901, unitType=2))
        self.assertIsNone(self.observe()[1]['team_grid'])
        self.assertEqual(self.engine.detect_roles_on_fixed_grid.call_count, 3)
