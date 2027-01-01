"""Offline checks for the roster and the visible candidate-list controls."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import unittest

import cv2
import numpy as np

import team_grid_plan as grid


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures'
CN_DB = ROOT / 'database' / f'priconne_cn_{grid.DATABASE_VERSION}.db'


def card(uid, kind=1):
    return {'unitId': uid, 'unitType': kind}


class TeamGridPlanTests(unittest.TestCase):
    def test_digest_of_all_shipped_rows_without_master_database(self):
        self.assertEqual(grid.GRID_COLUMNS, 8)
        self.assertEqual(len(grid._CATALOG), 312)
        self.assertEqual(len(grid.SEARCH_AREA_WIDTH), 312)
        self.assertEqual(len(grid.MAX_RARITY), 312)
        self.assertEqual(len(set(grid.SEARCH_AREA_WIDTH.values())), 275)
        data = ''.join(f'{uid},{width},{stars}\n' for uid, width, stars in grid._CATALOG)
        self.assertEqual(hashlib.sha256(data.encode('ascii')).hexdigest(),
                         '2a761466d279892df68d4213bf0a4ea085862f1bc78ca60c76701ce76a014718')

    @unittest.skipUnless(CN_DB.is_file(), 'No local CN master database')
    def test_all_catalog_rows_reproduced_by_read_only_cn_query(self):
        self.assertEqual(hashlib.sha256(CN_DB.read_bytes()).hexdigest(), grid.DATABASE_SHA256)
        roles = json.loads((ROOT / 'config' / 'role_weights.json').read_text('utf-8'))['roles']
        ids = {int(r['db_unit_id']) for r in roles}
        with closing(sqlite3.connect(CN_DB.as_uri() + '?mode=ro', uri=True)) as db:
            rows = db.execute("""
                SELECT u.unit_id, u.search_area_width, max(r.rarity)
                FROM unit_data AS u JOIN unit_rarity AS r ON u.unit_id = r.unit_id
                GROUP BY u.unit_id, u.search_area_width ORDER BY u.unit_id
            """)
            expected = tuple(row for row in rows if row[0] in ids)
        self.assertEqual(set(grid.SEARCH_AREA_WIDTH), ids)
        self.assertEqual(grid._CATALOG, expected)

    def test_real_response_includes_all_npcs_and_marks_both_ties(self):
        data = json.loads((FIXTURES / 'final_shop_inventory_20261019.json').read_text('utf-8'))
        roster = [card(row['unit_id'], row['unit_type']) for row in data['data']['unit_list']]
        self.assertEqual(sum(row['unitType'] == 2 for row in roster), 12)
        cells = grid.predict_team_grid(roster)
        self.assertEqual(len(cells), 45)
        self.assertEqual(cells[100601], ((3, 6),))
        for uid in (108201, 121501, 124701):
            self.assertEqual(cells[uid], ((3, 2), (3, 3), (3, 4)))
        for uid in (114501, 130001):
            self.assertEqual(cells[uid], ((6, 2), (6, 3)))
        self.assertEqual(cells, grid.predict_team_grid(roster[::-1]))
        self.assertEqual(set(cells), set(grid.predict_star_grid(roster)))

    def test_tie_crossing_row_boundary_keeps_both_rows_and_npc_positions(self):
        roster = [card(uid) for uid in (108301, 129001, 101001, 134401, 111401, 180601, 133501)]
        roster += [card(108201), card(121501, 2), card(124701), card(114501)]
        cells = grid.predict_team_grid(roster[::-1])
        self.assertEqual(cells[108301], ((1, 1),))
        self.assertEqual(cells[133501], ((1, 7),))
        for uid in (108201, 121501, 124701):
            self.assertEqual(cells[uid], ((1, 8), (2, 1), (2, 2)))
        self.assertEqual(cells[114501], ((2, 3),))

    def test_alternative_rarity_sort_includes_npcs_and_breaks_ties_by_id(self):
        roster = [card(100101), card(181201), card(100201, 2), card(180601)]
        self.assertEqual(grid.predict_star_grid(roster), {
            100201: ((1, 1),), 100101: ((1, 2),), 181201: ((1, 3),), 180601: ((1, 4),),
        })

    def test_invalid_member_or_unknown_npc_disables_entire_prediction(self):
        invalid = [None, True, (), {}, [], '100101', [card(100101)] * 311]
        for bad in [None, 1, [], {}, {'unitId': 100201}, {'unitType': 2}, card(100101),
                    card(100101, 2), card(True), card([]), card(100201.0), card('100201'),
                    card(999901), card(999901, 2), card(100201, True), card(100201, 1.0),
                    card(100201, '1'), card(100201, 0), card(100201, 3)]:
            invalid.append([card(100101), bad])
        for roster in invalid:
            with self.subTest(roster=repr(roster)[:90]):
                self.assertEqual(grid.predict_team_grid(roster), {})
                self.assertEqual(grid.predict_star_grid(roster), {})


@unittest.skipUnless(any(FIXTURES.glob('team_setup_*.png')), 'Team setup screenshots are not distributed')
class TeamGridOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from liming_maze_assistant import cv_imread_unicode, normalize_frame
        cls.samples = [
            (normalize_frame(cv_imread_unicode(str(FIXTURES / name))), boss)
            for name, boss in [('team_setup_selected_dark.png', False),
                               ('team_setup_retry_live.png', False),
                               ('boss_team2_selected.png', True)]
        ]
        cls.other = normalize_frame(cv_imread_unicode(str(FIXTURES / 'boss_detail_ice_wolf_group.png')))

    def test_binary_templates_reproduce_the_real_controls(self):
        for ref, x, y, threshold in [
            (grid._TITLE, 376, 25, 195), (grid._ALL_TAB, 46, 67, 180),
            (grid._ORDER, 614, 69, 184), (grid._DESC, 677, 68, 195),
            (grid._ALL_FILTER, 714, 69, 185),
        ]:
            patches = []
            h, w = ref.shape
            for frame, boss in self.samples:
                top = y + (59 if boss and ref is not grid._TITLE else 0)
                patches.append(cv2.cvtColor(frame[top:top+h, x:x+w], cv2.COLOR_BGR2GRAY))
            expected = (np.mean(patches, axis=0) >= threshold).astype(np.uint8)
            np.testing.assert_array_equal(ref, expected)

    def test_normal_and_boss_layouts_require_the_correct_toolbar(self):
        for frame, boss in self.samples:
            for image in [frame, np.roll(frame, (2, -2), axis=(0, 1)),
                          cv2.GaussianBlur(frame, (3, 3), .6)]:
                self.assertTrue(grid.team_grid_all_filters(image, boss_mode=boss))
                self.assertTrue(grid.team_grid_order_matches(image, boss_mode=boss))
                self.assertFalse(grid.team_grid_order_matches(image, boss_mode=not boss))
                self.assertFalse(grid.team_grid_all_filters(image, boss_mode=not boss))

    def test_visible_sorted_glyphs_without_the_expected_direction_are_insufficient(self):
        for frame, boss in self.samples:
            y = 68 + (59 if boss else 0)
            for axis in (0, 1, -1):
                image = frame.copy()
                image[y:y+17, 677:697] = cv2.flip(image[y:y+17, 677:697], axis)
                self.assertTrue(grid.team_grid_all_filters(image, boss_mode=boss))
                self.assertFalse(grid.team_grid_order_matches(image, boss_mode=boss))

    def test_other_sort_caption_does_not_disable_independent_filter_check(self):
        for frame, boss in self.samples:
            y = 69 + (59 if boss else 0)
            for start in (614, 626, 638, 650):
                image = frame.copy()
                image[y:y+15, start:start+12] = frame[y:y+15, 714:726]
                self.assertTrue(grid.team_grid_all_filters(image, boss_mode=boss))
                self.assertFalse(grid.team_grid_order_matches(image, boss_mode=boss))

    def test_wrong_filter_title_new_selection_and_dimmed_dialog(self):
        for frame, boss in self.samples:
            dy = 59 if boss else 0
            for x, y, w, h in [(376, 25, 80, 23), (35, 66+dy, 60, 21),
                               (714, 69+dy, 26, 15), (748, 69+dy, 12, 15)]:
                image = frame.copy()
                image[y:y+h, x:x+w] = 128
                self.assertFalse(grid.team_grid_all_filters(image, boss_mode=boss))
                self.assertFalse(grid.team_grid_order_matches(image, boss_mode=boss))
            for image in [frame // 2, cv2.cvtColor(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY),
                                                    cv2.COLOR_GRAY2BGR), self.other]:
                self.assertFalse(grid.team_grid_all_filters(image, boss_mode=boss))
                self.assertFalse(grid.team_grid_order_matches(image, boss_mode=boss))

    def test_uncertain_frame_or_layout_never_enables_prediction(self):
        frame = self.samples[0][0]
        for bad in (None, 0, [], frame[:, :, 1], frame[:, :-1], frame.astype(np.float32),
                    np.zeros_like(frame), np.full_like(frame, 255)):
            self.assertFalse(grid.team_grid_order_matches(bad))
            self.assertFalse(grid.team_grid_all_filters(bad))
        for invalid in (0, 1, None, 'False'):
            self.assertFalse(grid.team_grid_order_matches(frame, boss_mode=invalid))


if __name__ == '__main__':
    unittest.main()
