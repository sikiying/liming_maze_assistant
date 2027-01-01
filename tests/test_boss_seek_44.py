"""Replay the 49% and 90% Boss list positions. No emulator input."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from liming_maze_assistant import normalize_name
from team_grid_plan import SEARCH_AREA_WIDTH
from team_grid_view import locate_grid, next_grid_move
from tests import test_team_preposition_39 as editor


class BossSeekTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        editor.PrepositionTests.setUpClass()

    def setUp(self):
        self.h = h = editor.PrepositionTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.app, self.engine = h.app, h.engine
        # Keep the fixture's physical third row; pad the roster to 47.
        ids = sorted((i for i in h.configs if i in SEARCH_AREA_WIDTH
                      and SEARCH_AREA_WIDTH[i] < SEARCH_AREA_WIDTH[editor.LOW[-1]]),
                     key=lambda i: (-SEARCH_AREA_WIDTH[i], i))[:23]
        self.assertEqual(len(ids), 23)
        h.roster['ownedUnits'].extend(dict(unitId=i, unitType=1) for i in ids)
        h.boss(editor.TOP[10:12] + [editor.LOW[5], editor.LOW[7], ids[13]])
        self.names = tuple(map(normalize_name, h.parties[1]))
        self.slots = [SimpleNamespace(name=n, center=(x, 396), match_score=.9, match_gap=.10)
                      for n, x in zip(self.names, (82, 177, 271, 366))]
        self.engine.detect_selected_team_members.return_value = self.slots
        self.engine.detect_selected_team_slot_occupancy.return_value = [1, 2, 3, 4]
        self.drag, self.tap = self.app._auto_team_api_scroll_page, self.app._auto_tap_base
        self.enterContext(patch.object(self.engine.__class__, '_team_scrollbar_metrics',
                                       return_value=dict(detected=True, ratio=.49, thumb_y=215)))

    def hide_columns(self, *columns):
        source = self.engine._team_portrait_candidates
        def masked(frame, *, include_inferred=False):
            squares, inferred = source(frame, include_inferred=True)
            squares = [s for s in squares if 1 + round((s[0][0] - 95) / 91.7) not in columns]
            return (squares, inferred) if include_inferred else squares
        self.enterContext(patch.object(self.engine, '_team_portrait_candidates', side_effect=masked))

    def test_four_selected_cards_missing_contours_do_not_restart_from_top(self):
        # In the 16:31:46 trace, row 3 cols 6 and 8 had just been selected.
        self.hide_columns(6, 8)
        frame, result = self.h.observe()
        grid = result['team_grid']
        self.assertEqual(grid['rows'], ((3, 200),))
        self.assertEqual(grid['positions'][self.names[-1]], ((5, 6),))
        self.assertEqual(len(grid['anchors']), 2)
        self.assertFalse(grid['points'])
        self.h.act(frame, result)
        self.drag.assert_not_called()
        frame, result = self.h.observe()
        self.assertIn('按预排定位第5行', self.h.act(frame, result)[1])
        self.assertEqual(self.drag.call_count, 1)
        self.assertFalse(self.drag.call_args.kwargs['toward_top'])
        self.assertEqual(self.drag.call_args.kwargs['distance'], 136)
        self.tap.assert_not_called()
        self.engine.detect_roles_on_fixed_grid.assert_not_called()
        self.assertEqual(self.app._auto_team_committed_names, set(self.names[:4]))
        self.assertFalse(self.app._auto_team_api_coverage.status()['coverage_complete'])

    def test_masked_badge_cannot_be_an_anchor_or_be_toggled_off(self):
        self.h.observe()
        frame, result = self.h.observe()
        grid = result['team_grid']
        self.assertEqual(len(grid['anchors']), 2)
        self.assertFalse(set(a[0] for a in grid['anchors']) & set(self.names[:4]))
        self.assertEqual(result['team_visible_targets'], [])
        self.assertIn('按预排定位第5行', self.h.act(frame, result)[1])
        self.tap.assert_not_called()

    def test_dark_selected_card_that_keeps_its_border_is_not_a_row_anchor(self):
        source = self.engine._team_portrait_candidates
        def dark(frame, *, include_inferred=False):
            squares, inferred = source(frame, include_inferred=True)
            squares = [(p, patch * 0 if p[0] > 700 else patch, rect) for p, patch, rect in squares]
            return (squares, inferred) if include_inferred else squares
        with patch.object(self.engine, '_team_portrait_candidates', side_effect=dark):
            _, result = self.h.observe()
            self.assertEqual(result['team_api_visible_rows'][0]['count'], 7)
            self.assertEqual(result['team_grid']['rows'], ((3, 200),))
            self.assertEqual(result['team_grid']['points'], {})

    def pending_pair(self):
        self.engine.detect_selected_team_members.return_value = self.slots[:2]
        self.engine.detect_selected_team_slot_occupancy.return_value = [1, 2]
        self.h.observe()
        frame, result = self.h.observe()
        self.assertIn('同屏2个', self.h.act(frame, result)[1])
        self.assertEqual(self.app._auto_team_api_pending_names, self.names[2:4])
        self.tap.reset_mock()
        self.engine.detect_selected_team_members.return_value = self.slots
        self.engine.detect_selected_team_slot_occupancy.return_value = [1, 2, 3, 4]
        self.hide_columns(6, 8)

    def test_verified_batch_advances_on_confirmation_without_another_idle_frame(self):
        self.pending_pair()
        self.h.observe()
        frame, result = self.h.observe()
        self.assertIn('按预排定位第5行', self.h.act(frame, result)[1])
        self.assertEqual(self.app._auto_team_confirmed_slot_count, 4)
        self.assertEqual(self.drag.call_count, 1)
        self.tap.assert_not_called()

    def test_single_post_click_frame_only_acknowledges_count(self):
        self.pending_pair()
        frame, result = self.h.observe()
        self.assertIn('当前4/5人', self.h.act(frame, result)[1])
        self.assertEqual(self.app._auto_team_confirmed_slot_count, 4)
        self.drag.assert_not_called()
        self.tap.assert_not_called()

    def test_no_relaxation_for_missing_other_cell_or_missing_anchors(self):
        self.hide_columns(4, 6, 8)
        self.assertIsNone(self.h.observe()[1]['team_grid'])
        self.engine.detect_roles_on_fixed_grid.assert_called_once()

    def test_unverified_bottom_or_unexpected_member_cannot_explain_a_gap(self):
        self.hide_columns(6, 8)
        for field, value in [('match_gap', .059), ('match_score', .59), ('center', (366, 380)),
                             ('name', self.h.parties[0][0]), ('name', self.names[0])]:
            with self.subTest(field=field), patch.object(self.slots[3], field, value):
                self.assertIsNone(self.h.observe()[1]['team_grid'])
        self.engine.detect_selected_team_slot_occupancy.return_value = [1, 2, 3]
        self.assertIsNone(self.h.observe()[1]['team_grid'])
        self.tap.assert_not_called()

    def test_actual_tab_change_blocks_seek_even_after_two_frames(self):
        self.hide_columns(6, 8)
        self.h.observe()
        frame, result = self.h.observe()
        result['boss_active_team_confirmed'] = 1
        self.h.act(frame, result)
        self.assertIn('页签', result['operation'])
        self.drag.assert_not_called()
        self.tap.assert_not_called()


class BossRowTests(unittest.TestCase):
    def setUp(self):
        # Second party at 16:32:17 had just selected row 5 column 3.
        self.names = ('summer', 'first', 'second', 'chosen', 'other')
        positions = dict(zip(self.names, [((6,4),), ((1,6),), ((2,2),), ((5,3),), ((2,5),)]))
        self.plan = dict(order='编组顺序', groups=(('another',), self.names),
                         positions=dict(positions, another=((1,2),)), pool=tuple(range(47)))
        self.hits = {}
        for col in range(1, 9):
            if col == 3:
                continue
            name = 'card%d' % col
            self.plan['positions'][name] = ((5, col),)
            self.hits[round(95+91.7*(col-1)),229] = (name, .92, .12)

    def locate(self, selected=('chosen',)):
        rows = [dict(top=187, bottom=271, count=len(self.hits), complete=True)]
        return locate_grid(self.plan, 2, rows, [(p,None,None) for p in self.hits],
                           self.hits.get, selected=selected)

    def test_90_percent_next_visit_is_the_last_row_before_sweeping_back(self):
        self.assertIsNone(self.locate(selected=()))
        grid = self.locate()
        self.assertEqual(grid['points'], {})
        missing = [n for n in self.names if n != 'chosen']
        self.assertEqual(next_grid_move(grid, missing, boss_mode=True), (6, False, 85))

    def test_wrong_sort_ambiguous_rank_wrong_group_and_single_anchor_fall_back(self):
        self.assertIsNone(self.locate(('another',)))
        self.plan['order'] = '星级候选'
        self.assertIsNone(self.locate())
        self.plan['order'] = '编组顺序'
        self.plan['positions']['chosen'] = ((5, 3), (5, 4))
        self.assertIsNone(self.locate())
        self.plan['positions']['chosen'] = ((5, 3),)
        for point in list(self.hits)[1:]:
            self.hits[point] = None
        self.assertIsNone(self.locate())
