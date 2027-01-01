"""Replay the three Boss editor stalls with controlled visual observations.

The tab, coverage, grid confirmation and picking controller are real. Portrait
identities, measurements and input transport are synthetic, not account data.
"""
import unittest
from unittest.mock import patch

from liming_maze_assistant import App, normalize_name
from team_grid_plan import SEARCH_AREA_WIDTH
from team_grid_view import prepare_grid
from tests import test_boss_team_tabs as tabs
from tests import test_team_preposition_39 as editor


class BossGridRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        editor.PrepositionTests.setUpClass()

    def setUp(self):
        h = self.h = editor.PrepositionTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        h.boss(editor.TOP[10:15])
        self.app, self.engine = h.app, h.engine
        more = sorted(set(SEARCH_AREA_WIDTH).intersection(h.configs) - set(editor.TOP + editor.LOW))
        h.roster['ownedUnits'].extend(dict(unitId=i, unitType=1) for i in more[:23])
        self.pool = prepare_grid(h.roster)[0]
        self.assertEqual(len(self.pool), 47)
        self.groups = tuple(tuple(map(normalize_name, g)) for g in h.parties)
        self.app._auto_team_multi_boss_targets = self.groups
        self.app.cfg.data['monitor']['team_scroll_row_drag_distance'] = 80
        self.drag = self.app._auto_team_api_scroll_page
        self.metrics = self.enterContext(patch('liming_maze_assistant.DecisionEngine._team_scrollbar_metrics'))
        self.use_team(1, 1)

    def use_team(self, tab, selected):
        # Each incident started with its own independent attempt.
        self.app._auto_team_api_selection_started = False
        self.tab = self.app._auto_team_multi_boss_active_team = tab
        self.targets = self.groups[tab-1]
        self.selected = self.targets[:selected]
        self.app._auto_team_committed_names = set(self.selected)
        self.app._auto_team_confirmed_slot_count = selected
        self.app._auto_team_pending_name = ''
        self.goal = 5 if tab == 3 else 3
        self.context = ('run39', (42, 11, 777), 777, self.pool, self.groups, tab)

    def tick(self, percent, *, row=1, order='编组顺序', points=None, act=True):
        self.h.clock += .25
        frame = tabs.BossTeamTabTests.frame(self.tab)
        self.metrics.return_value = dict(detected=True, ratio=percent/100, at_top=percent == 0,
                                         at_bottom=percent == 100, thumb_y=164+percent)
        result = self.engine.analyze_api_team_setup(frame, include_visible=False)
        points = points or {}
        slots = [dict(slot=i, name=n, score=.95, gap=.10) for i, n in enumerate(self.selected, 1)]
        result.update(team_frame_stable=True, team_multi_boss_team=self.tab,
                      boss_active_team_confirmed=self.tab, team_selected_names=self.selected,
                      team_selected_observations=slots, team_selected_slot_count=len(slots),
                      team_selected_occupied_slots=[s['slot'] for s in slots],
                      team_api_visible_rows=[dict(top=163, bottom=245, count=8, complete=True)],
                      team_visible_targets=[dict(name=n, center=p) for n, p in points.items()])
        if row and getattr(self.engine, '_team_grid_disabled', None) != self.context:
            result['team_grid'] = dict(context=self.context, order=order, pool=self.pool,
                targets=self.targets, tab=self.tab, checked=3, available=8,
                anchors=(('left', row, 1), ('right', row, 8)), points=points, rows=((row, 204),),
                positions={n: ((self.goal, i),) for i, n in enumerate(self.targets, 1)})
        App._observe_team_grid(self.app, 'offline', frame, result)
        if act:
            _, message = self.h.act(frame, result)
            return message or result['operation']

    def confirmed(self, percent, **kwargs):
        self.tick(percent, act=False, **kwargs)
        return self.tick(percent, **kwargs)

    def test_level_or_star_guess_only_picks_actual_visible_identity(self):
        target = self.targets[1]
        action = self.confirmed(10, order='星级候选', points={target: (370, 204)})
        self.assertIn('同屏1个', action)
        self.assertEqual(self.app._auto_team_api_pending_names, (target,))
        self.drag.assert_not_called()

    def test_nonstandard_sort_cannot_hide_targets_outside_predicted_cells(self):
        # Even two matching anchors are not proof of the sort of the rest
        # of the page. Re-read the visible cards before leaving this view.
        with patch('liming_maze_assistant.grid_sort', return_value='stars'), \
                patch.object(self.engine, '_locate_team_grid', return_value=({'points': {}}, [])) as locate:
            result = self.engine.analyze_api_team_setup(self.h.frames['boss_team2_selected.png'])
        locate.assert_called_once()
        self.assertIsNone(result['team_grid'])
        self.engine.detect_roles_on_fixed_grid.assert_called_once()
        self.drag.assert_not_called()

    def test_three_logged_start_positions_never_jump_on_star_hypothesis(self):
        for tab, selected, percent in ((1, 1, 10), (2, 0, 17), (3, 3, 10)):
            with self.subTest(tab=tab):
                self.use_team(tab, selected)
                self.drag.reset_mock()
                self.assertIn('预排转常规', self.confirmed(percent, order='星级候选'))
                self.drag.assert_not_called()
                self.assertEqual(self.engine._team_grid_disabled, self.context)
                self.tick(percent)
                self.assertTrue(self.drag.call_args.kwargs['toward_top'])
                self.assertEqual(self.app._auto_team_committed_names, set(self.selected))
                self.assertFalse(getattr(self.app, '_auto_team_selection_halted', False))
        self.app._auto_tap_base.assert_not_called()

    def test_failed_landing_retains_members_and_reaches_top_before_row_scan(self):
        self.assertIn('按预排定位第3行', self.confirmed(10))
        self.assertIn('预排转常规', self.tick(48, row=None))
        self.assertEqual(self.engine._team_grid_disabled, self.context)
        self.tick(48, row=None)
        self.tick(12)
        self.tick(0)
        self.tick(0)
        self.assertEqual([(c.kwargs.get('toward_top', False), c.kwargs['distance'])
                          for c in self.drag.call_args_list],
                         [(False, 136), (True, 132), (True, 132), (False, 80)])
        self.assertEqual(self.app._auto_team_committed_names, set(self.selected))
        status = self.app._auto_team_api_coverage.status()
        self.assertEqual(status['accepted_drags'], 4)
        self.assertEqual(status['covered_rows'], [1])
        self.assertFalse(status['coverage_complete'])
        self.app._auto_tap_base.assert_not_called()

    def test_ordinary_return_cannot_restart_prediction_midway(self):
        self.use_team(2, 0)
        self.tick(88, row=None)
        self.tick(53, row=None)
        self.assertIn('预排转常规', self.confirmed(17))
        self.tick(17)
        self.assertTrue(all(c.kwargs['toward_top'] for c in self.drag.call_args_list))
        self.assertEqual(self.app._auto_team_api_top_attempts, 3)
        self.assertEqual(self.engine._team_grid_disabled, self.context)

    def test_overshoot_never_bounces_back_and_top_failure_stays_bounded(self):
        self.use_team(3, 3)
        self.assertIn('按预排定位第5行', self.confirmed(10))
        self.assertIn('方向反转', self.confirmed(95, row=6))
        for _ in range(9):
            action = self.tick(95)
        self.assertIn('无法确认列表顶部', action)
        self.assertTrue(self.app._auto_team_selection_halted)
        self.assertEqual(self.drag.call_count, 9)
        self.assertEqual(self.app._auto_team_committed_names, set(self.selected))
        self.app._auto_tap_base.assert_not_called()
