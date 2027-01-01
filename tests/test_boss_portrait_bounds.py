"""Full Boss bottom-row cards belong to the pool; clipped/member cards do not."""
from pathlib import Path
import unittest

import numpy as np

from liming_maze_assistant import DecisionEngine, cv_imread_unicode, normalize_frame


class BossPortraitBoundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = normalize_frame(cv_imread_unicode(str(
            Path(__file__).parent / 'fixtures/boss_team2_selected.png')))
        # Keep the real card's borders, lettering and portrait texture. Only
        # placement changes, as when the actual list scrolls into its last row.
        cls.card = source[157:242, 53:138].copy()
        cls.engine = DecisionEngine.__new__(DecisionEngine)

    def frame(self, center_y, *, clip_bottom=None):
        image = np.full((469, 833, 3), 35, dtype=np.uint8)
        top = center_y - 42
        for column in range(8):
            center_x = round(95 + 91.7 * column)
            image[top:top+85, center_x-42:center_x+43] = self.card
        if clip_bottom is not None:
            image[clip_bottom:] = 35
        return image

    def test_complete_boss_bottom_rows_recover_from_card_edges_without_white_contours(self):
        for center_y in (280, 282):
            with self.subTest(center_y=center_y):
                image = self.frame(center_y)
                # The primary white-contour path missed the row. Recovery
                # must obtain its anchors from real card geometry in the image.
                recovered, added = DecisionEngine._team_complete_portrait_candidates(image, [])
                self.assertEqual(len(added), 8)
                self.assertEqual(len(recovered), 8)
                self.assertTrue(all(abs(center[1] - center_y) <= 2 for center, *_ in recovered))
                self.assertTrue(all(rect[1] + rect[3] <= 325 for _, _, rect in recovered))

    def test_clipped_half_row_cannot_supply_a_complete_card_anchor(self):
        image = self.frame(324, clip_bottom=325)
        recovered, added = DecisionEngine._team_complete_portrait_candidates(image, [])
        self.assertEqual(recovered, [])
        self.assertEqual(added, set())
        self.assertEqual(self.engine._hoshino_square_candidates(image, 'team'), [])

    def test_bottom_member_portraits_below_y350_are_never_pool_candidates(self):
        image = self.frame(392)
        recovered, added = DecisionEngine._team_complete_portrait_candidates(image, [])
        self.assertEqual(recovered, [])
        self.assertEqual(added, set())
        self.assertEqual(self.engine._hoshino_square_candidates(image, 'team'), [])

    def test_normal_full_rows_remain_recoverable_with_the_same_pool_boundary(self):
        for center_y in (150, 246):
            with self.subTest(center_y=center_y):
                recovered, added = DecisionEngine._team_complete_portrait_candidates(self.frame(center_y), [])
                self.assertEqual(len(added), 8)
                self.assertEqual(len(recovered), 8)
                self.assertTrue(all(abs(center[1] - center_y) <= 2 for center, *_ in recovered))

    def test_api_coverage_uses_card_panel_not_padded_scrollbar_track(self):
        for center_y in (200, 280, 282):
            with self.subTest(center_y=center_y):
                rows, pitch = self.engine._team_api_portrait_rows(self.frame(center_y), boss_mode=True)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['count'], 8)
                self.assertTrue(rows[0]['complete'])
                self.assertEqual(pitch, 96.)
                if center_y == 200:
                    self.assertLess(rows[0]['top'], 164)
                if center_y == 282:
                    self.assertGreater(rows[0]['bottom'], 319)

    def test_api_coverage_still_rejects_a_half_row_at_panel_bottom(self):
        rows, _pitch = self.engine._team_api_portrait_rows(self.frame(324, clip_bottom=325), boss_mode=True)
        self.assertEqual(rows, [])


if __name__ == '__main__':
    unittest.main()
