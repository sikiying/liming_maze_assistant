"""Boss sorting controls must not authorize taps on an ordinary editor, tab or dialog."""
import unittest

import cv2
import numpy as np

from team_sort_controls import (boss_formation_descending, boss_sort_entry,
                                team_formation_descending, team_sort_entry)
from tests.test_team_sort_controls_41 import dialog, sample


class BossSortControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = sample('boss_team2_selected.png')

    def assert_closed(self, frame):
        self.assertFalse(boss_sort_entry(frame))
        self.assertFalse(boss_formation_descending(frame))

    def test_boss_toolbar_is_below_all_three_team_tabs(self):
        for cx in (83, 185, 289):
            image = self.reference.copy()
            for x, src in ((185, cx), (cx, 185)):
                image[63:90, x-39:x+40] = self.reference[63:90, src-39:src+40]
            for frame in (image, np.roll(image, (2, -2), axis=(0, 1)),
                          cv2.GaussianBlur(image, (3, 3), .6)):
                self.assertTrue(boss_sort_entry(frame))
                self.assertTrue(boss_formation_descending(frame))
                self.assertFalse(team_sort_entry(frame))
                self.assertFalse(team_formation_descending(frame))

    def test_nonformation_or_ascending_sort_only_allows_opening_the_dialog(self):
        for x in range(614, 662, 12):
            frame = self.reference.copy()
            frame[128:143, x:x+12] = 250
            self.assertTrue(boss_sort_entry(frame))
            self.assertFalse(boss_formation_descending(frame))
        for axis in (0, -1):
            frame = self.reference.copy()
            frame[127:144, 677:697] = cv2.flip(frame[127:144, 677:697], axis)
            self.assertTrue(boss_sort_entry(frame))
            self.assertFalse(boss_formation_descending(frame))

    def test_filters_both_icons_and_single_active_tab_are_required(self):
        for x, y, w, h in [(376, 25, 80, 23), (36, 125, 58, 20), (714, 126, 53, 19),
                           (677, 127, 20, 17), (777, 127, 21, 17), (146, 63, 79, 27)]:
            frame = self.reference.copy()
            frame[y:y+h, x:x+w] = 249
            self.assert_closed(frame)
        two_active = self.reference.copy()
        two_active[63:90, 44:123] = self.reference[63:90, 146:225]
        self.assert_closed(two_active)
        self.assert_closed(self.reference // 2)

    def test_other_screens_and_bad_frames_are_not_targets(self):
        for name in ('team_setup_retry_live.png', 'team_setup_selected_dark.png',
                     'boss_detail_ice_wolf_group.png', 'shop_hidden_second_row.png',
                     'battle_role_choice.png', 'route_map_10202.png'):
            self.assert_closed(sample(name))
        for frame in (None, dialog(), self.reference[:, :, 0], self.reference[:-1],
                      self.reference.astype(np.float32), np.full_like(self.reference, 255)):
            self.assert_closed(frame)
