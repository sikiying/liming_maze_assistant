"""Offline unit tests for row origins, sort hypotheses and scroll direction."""
import unittest
from unittest.mock import patch

import team_grid_view as view


# Unique descending positions. The second card is a visible, unselectable NPC.
BASE = (108301, 129001, 101001, 134401, 111401, 180601, 133501, 101801,
        119001, 110301, 123501, 181001, 113401, 105101, 122301, 130701,
        114501, 105201)
TIED = BASE[:7] + (108201, 121501, 124701) + BASE[-2:]


def roster(ids=BASE):
    return dict(complete=True, ownedUnits=[
        dict(unitId=uid, unitType=2 if i == 1 else 1) for i, uid in enumerate(ids)])


def plan(ids=BASE, parties=None, *, stars=False):
    configs = {uid: {'name': ' ' + str(uid)} for uid in ids}
    if parties is None:
        parties = [[str(ids[3])], [str(ids[-1])]]
    return view.team_positions(view.prepare_grid(roster(ids)), configs, parties,
                               str.strip, by_stars=stars)


def point(index):
    return round(95 + 91.7 * (index % 8)), 150 + 96 * (index // 8)


class GridViewTests(unittest.TestCase):
    def setUp(self):
        self.plan = plan()
        self.load(BASE[:16])

    def load(self, ids):
        self.rows = [dict(top=108+i*96, bottom=192+i*96, complete=True,
                          count=min(8, len(ids)-8*i)) for i in range((len(ids)+7)//8)]
        self.squares = [(point(i), None, None) for i in range(len(ids))]
        self.hits = {point(i): (str(uid), .92, .12) for i, uid in enumerate(ids)}

    def locate(self, tab=1):
        return view.locate_grid(self.plan, tab, self.rows, self.squares, self.hits.get)

    def test_complete_unique_pool_and_stable_layout_key(self):
        data = roster()
        first = view.prepare_grid(data)
        data['ownedUnits'].reverse()
        self.assertEqual(first, view.prepare_grid(data))
        for bad in [None, {}, dict(data, complete=1), dict(data, complete=False),
                    roster(()), roster(BASE + BASE[:1]), roster((999901,)),
                    roster((True,)), dict(data, ownedUnits=[dict(unitId=100101, unitType=True)])]:
            self.assertIsNone(view.prepare_grid(bad))

    def test_npc_is_an_anchor_only_and_party_names_must_be_known_and_unique(self):
        self.assertEqual(self.plan['positions']['129001'], ((1, 2),))
        for parties in ([], [[]], [['129001']], [['missing']], [['101001'], [' 101001']],
                        [[str(i) for i in BASE[2:8]]], [[str(i)] for i in BASE[2:6]]):
            self.assertIsNone(plan(parties=parties))
        duplicate = {uid: dict(name='same') for uid in BASE}
        self.assertIsNone(view.team_positions(view.prepare_grid(roster()), duplicate,
                                              [['same']], str.strip))
        self.hits[point(0)] = None
        self.assertIn(('129001', 1, 2), self.locate()['anchors'])

    def test_filter_rejection_and_alternative_order_are_distinct(self):
        for width, all_filters, expected in ((True, True, 'width'), (False, True, 'stars'),
                                              (False, False, None)):
            with patch.object(view, 'team_grid_order_matches', return_value=width), \
                    patch.object(view, 'team_grid_all_filters', return_value=all_filters):
                self.assertEqual(view.grid_sort(None, True), expected)

    def test_nonstandard_star_order_must_match_observed_anchor_and_target(self):
        self.plan = plan(stars=True)
        self.assertIsNone(self.locate())
        sorted_ids = sorted(BASE, key=lambda uid: self.plan['positions'][str(uid)])
        self.load(sorted_ids[:16])
        index = sorted_ids.index(BASE[3])
        self.assertEqual(self.locate()['points'], {str(BASE[3]): point(index)})
        self.hits[point(index)] = (str(BASE[5]), .94, .1)
        self.assertIsNone(self.locate())

    def test_party_selection_and_final_short_row(self):
        self.assertEqual(self.locate()['points'], {str(BASE[3]): point(3)})
        self.assertEqual(self.locate(2)['points'], {})
        self.assertIsNone(self.locate(0))
        self.assertIsNone(self.locate(3))
        self.load(BASE[8:])
        result = self.locate(2)
        self.assertEqual(result['rows'], ((2, 150), (3, 246)))
        self.assertEqual(result['points'], {str(BASE[-1]): point(9)})
        self.squares.pop()
        self.assertIsNone(self.locate(2))

    def test_ambiguous_range_spans_rows_and_each_identity_must_be_unique(self):
        self.plan = plan(TIED, [['108201']])
        self.load(TIED)
        self.hits[point(7)], self.hits[point(9)] = self.hits[point(9)], self.hits[point(7)]
        self.assertEqual(self.locate()['points'], {'108201': point(9)})
        self.hits[point(7)] = self.hits[point(8)]
        self.assertIsNone(self.locate())

    def test_tied_targets_on_same_row_only_probe_anchors_and_candidate_cells(self):
        ids = BASE[:3] + (108201, 121501, 124701) + BASE[-2:]
        self.plan = plan(ids, [['108201', '121501']])
        self.load(ids)
        self.hits[point(3)], self.hits[point(5)] = self.hits[point(5)], self.hits[point(3)]
        calls = []
        def probe(p):
            calls.append(p)
            return self.hits.get(p)
        grid = view.locate_grid(self.plan, 1, self.rows, self.squares, probe)
        self.assertEqual(grid['points'], {'108201': point(5), '121501': point(4)})
        self.assertCountEqual(calls, [point(i) for i in (0, 7, 3, 4, 5)])
        self.hits[point(4)] = None
        self.assertIsNone(self.locate())

    def test_no_anchor_from_ambiguous_names_or_bad_confidence(self):
        self.plan = plan(TIED)
        self.load(TIED[8:])
        self.hits[point(3)] = None
        self.assertIsNone(self.locate())
        self.plan = plan()
        for score, gap in ((.719, .2), (.9, .044), (float('nan'), .2), (.9, float('inf'))):
            self.load(BASE[:8])
            for i in range(1, 8):
                self.hits[point(i)] = (str(BASE[i]), score, gap)
            self.assertIsNone(self.locate())

    def test_duplicate_anchor_wrong_column_or_inconsistent_row(self):
        for uid in (BASE[0], BASE[12], BASE[7]):
            self.load(BASE[:16])
            self.hits[point(15)] = (str(uid), .95, .2)
            self.assertIsNone(self.locate())

    def test_weak_wrong_or_missing_target_falls_back(self):
        uid = str(BASE[3])
        for bad in (None, ('unlisted', .99, .2), (str(BASE[6]), .8, .1),
                    (uid, .59, .2), (uid, .9, .019), (uid, float('nan'), .2)):
            self.hits[point(3)] = bad
            self.assertIsNone(self.locate())
        self.hits[point(3)] = (uid, .60, .020)
        self.assertIsNotNone(self.locate())

    def test_clipped_misaligned_and_duplicate_cells(self):
        self.rows[0]['complete'] = False
        self.assertIsNone(self.locate())
        self.rows[0]['complete'] = True
        self.rows[0]['count'] = 7
        self.assertIsNone(self.locate())
        self.rows[0]['count'] = 8
        self.squares.append(self.squares[2])
        self.assertIsNone(self.locate())
        self.squares.pop()
        x, y = point(2)
        for center in ((x+12, y), (x, y-10)):
            self.squares[2] = (center, None, None)
            self.assertIsNone(self.locate())
        self.load(BASE[:16])
        self.rows[1].update(top=222, bottom=306)
        self.assertIsNone(self.locate())


class MovementTests(unittest.TestCase):
    def test_nearer_endpoint_direction_and_limits(self):
        grid = dict(order='编组顺序', rows=((4, 150), (5, 246)),
                    positions=dict(up=((3, 7),), down=((6, 1),), far=((9, 2),), high=((1, 2),)))
        self.assertEqual(view.next_grid_move(grid, ['up', 'down'], boss_mode=False), (6, False, 130))
        self.assertEqual(view.next_grid_move(grid, ['high'], boss_mode=False), (1, True, 192))
        self.assertEqual(view.next_grid_move(grid, ['up', 'far'], boss_mode=False), (3, True, 158))
        grid['rows'] = ((4, 220),)
        self.assertEqual(view.next_grid_move(grid, ['far'], boss_mode=True), (9, False, 136))
        self.assertEqual(view.next_grid_move(grid, ['up'], boss_mode=True), (3, True, 116))

    def test_no_move_on_visible_cross_row_tie_or_unknown(self):
        grid = dict(order='编组顺序', rows=((2, 150), (3, 246)),
                    positions=dict(on=((3, 1),), off=((5, 2),), tied=((4, 8), (5, 1))))
        for missing in ([], ['unknown'], ['on', 'off'], ['tied'], ['off', 'tied']):
            self.assertIsNone(view.next_grid_move(grid, missing, boss_mode=False))

    def test_only_descending_formation_order_can_seek_even_if_row_is_certain(self):
        grid = dict(rows=((2, 205),), positions=dict(tied=((3, 1), (3, 2))))
        for order in (None, '星级候选', '等级', '战斗力'):
            grid['order'] = order
            self.assertIsNone(view.next_grid_move(grid, ['tied'], boss_mode=True))
        grid['order'] = '编组顺序'
        self.assertEqual(view.next_grid_move(grid, ['tied'], boss_mode=True), (3, False, 61))

if __name__ == '__main__':
    unittest.main()
