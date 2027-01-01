"""Excluded cards stay on the physical grid even with the final avatar check off."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from liming_maze_assistant import App, normalize_name
from team_grid_view import prepare_grid, team_positions
from tests import test_team_preposition_39 as fixture


TOP = fixture.TOP
LOW = fixture.LOW


class ExcludedPositionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.PrepositionTests.setUpClass()

    def setUp(self):
        self.h = h = fixture.PrepositionTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        h.engine.cfg.team_portrait_check_enabled = False
        self.profile = h.engine.cfg._managed_play_profile = dict(disabled_role_ids=[])
        self.units = {u['unitId']: u for u in h.roster['ownedUnits']}

    def name(self, uid):
        return normalize_name(self.h.configs[uid]['name'])

    def test_disabled_first_and_npc_second_do_not_move_eighth_or_ninth_card(self):
        h = self.h
        h.parties = [h.names(TOP[2:5] + TOP[7:9])]
        original = h.observe()[1]['team_grid']['positions']
        self.profile['disabled_role_ids'] = [TOP[0]]
        self.assertEqual(h.observe()[1]['team_grid']['positions'], original)
        self.units[TOP[1]]['unitType'] = 2
        original_roster = deepcopy(h.roster)
        h.observe()
        frame, result = h.observe()
        grid = result['team_grid']
        self.assertEqual(result['team_api_total_role_count'], 24)
        self.assertEqual(result['team_accumulated_selectable_count'], 22)
        self.assertEqual(grid['positions'], original)
        self.assertEqual(grid['positions'][self.name(TOP[7])], ((1, 8),))
        self.assertEqual(grid['positions'][self.name(TOP[8])], ((2, 1),))
        self.assertIn('同屏5个', h.act(frame, result)[1])
        clicks = [c.args[2:4] for c in h.app._auto_tap_base.call_args_list]
        self.assertEqual(len(clicks), 5)
        self.assertEqual(set(clicks), set(grid['points'].values()))
        self.assertTrue(any(x > 730 and y < 170 for x, y in clicks))
        self.assertTrue(any(x < 100 and y > 230 for x, y in clicks))
        self.assertFalse(any(x < 200 and y < 170 for x, y in clicks))
        self.assertEqual(h.roster, original_roster)

    def test_exclusions_on_both_sides_of_row_break_keep_later_cells_and_row_count(self):
        h = self.h
        h.roster['ownedUnits'] = [self.units[uid] for uid in reversed(TOP + LOW[:1])]
        self.profile['disabled_role_ids'] = [TOP[7]]
        self.units[TOP[8]]['unitType'] = 2
        h.parties = [h.names(TOP[2:6] + LOW[:1])]
        result = h.observe()[1]
        self.assertEqual(result['team_api_expected_rows'], 3)
        self.assertEqual(result['team_accumulated_selectable_count'], 15)
        roster = prepare_grid(h.roster)
        plan = team_positions(roster, h.configs, h.parties, normalize_name)
        for uid, cell in ((TOP[7], (1, 8)), (TOP[8], (2, 1)), (TOP[9], (2, 2)), (LOW[0], (3, 1))):
            self.assertEqual(plan['positions'][self.name(uid)], (cell,))
        self.assertEqual(result['team_grid']['positions'][self.name(LOW[0])], ((3, 1),))
        self.assertIsNone(team_positions(roster, h.configs, [h.names([TOP[8]])], normalize_name))

    def test_boss_second_party_keeps_all_rows_and_taps_only_eligible_cards(self):
        h = self.h
        h.boss(LOW[2:7])
        self.profile['disabled_role_ids'] = [TOP[10], LOW[0]]
        self.units[TOP[11]]['unitType'] = 2
        self.units[LOW[1]]['unitType'] = 2
        h.observe()
        frame, result = h.observe()
        grid = result['team_grid']
        self.assertEqual(result['team_accumulated_selectable_count'], 20)
        self.assertEqual(grid['tab'], 2)
        self.assertEqual(len(grid['pool']), 24)
        self.assertEqual(grid['positions'][self.name(LOW[2])], ((3, 3),))
        self.assertIn('同屏5个', h.act(frame, result)[1])
        clicks = [c.args[2:4] for c in h.app._auto_tap_base.call_args_list]
        self.assertEqual(len(clicks), 5)
        self.assertEqual(set(clicks), set(grid['points'].values()))
        self.assertTrue(all(x > 250 for x, _ in clicks))

    def test_disabled_target_in_previously_verified_view_is_blocked_before_click(self):
        h = self.h
        h.observe()
        frame, result = h.observe()
        self.assertTrue(result['team_grid']['confirmed'])
        self.profile['disabled_role_ids'] = [TOP[0]]
        names = tuple(map(normalize_name, h.parties[0]))
        handled, _ = App._auto_team_batch_selection_step(h.app, 'offline', frame, result, names, True)
        self.assertTrue(handled)
        self.assertIn('禁用', result['operation'])
        h.app._auto_tap_base.assert_not_called()
        h.app._auto_team_api_scroll_page.assert_not_called()

    def test_planner_cannot_target_npc_or_disabled_member_in_any_party(self):
        h = self.h
        h.boss(LOW[:5])
        for uid in (TOP[0], LOW[0], TOP[5]):
            for kind in ('npc', 'disabled'):
                with self.subTest(uid=uid, kind=kind):
                    self.profile['disabled_role_ids'] = [uid] if kind == 'disabled' else []
                    self.units[uid]['unitType'] = 2 if kind == 'npc' else 1
                    result = h.engine.analyze_api_team_setup(h.frames['boss_team2_selected.png'])
                    self.assertTrue(result['team_decision_blocked'])
                    self.assertFalse(result['team_target_names'])
                    self.units[uid]['unitType'] = 1
        h.app._auto_tap_base.assert_not_called()

    def test_native_planner_rejects_both_without_reordering_the_inventory(self):
        h = self.h
        h.kind = 'boss'
        h.engine.get_route_region = lambda: 5
        self.profile['disabled_role_ids'] = [TOP[0], TOP[7]]
        self.units[TOP[1]]['unitType'] = 2
        self.units[TOP[8]]['unitType'] = 2
        original = deepcopy(h.roster['ownedUnits'])
        with patch('liming_maze_assistant.lanly_enabled', return_value=False):
            result = h.engine.analyze_api_team_setup(h.frames['boss_team2_selected.png'])
            parties = App._auto_team_build_multi_boss_targets(h.app, result['team_target_names'])
        targets = {normalize_name(n) for party in parties for n in party}
        self.assertEqual(len(targets), 15)
        self.assertTrue(targets.isdisjoint(self.name(i) for i in (TOP[0], TOP[1], TOP[7], TOP[8])))
        self.assertEqual(original, h.roster['ownedUnits'])
