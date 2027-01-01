"""Offline image-only checks. The user's annotated screenshots are not distributed."""
from pathlib import Path
import unittest

import cv2
import numpy as np

import team_sort_controls as controls


FIXTURES = Path(__file__).parent / 'fixtures'


def sample(name):
    img = cv2.imdecode(np.fromfile(str(FIXTURES / name), np.uint8), cv2.IMREAD_COLOR)
    return cv2.resize(img, (833, 469), interpolation=cv2.INTER_AREA)


def dialog(*, descending=True, formation=True, confirm=True):
    """Draw control states from the small label masks and independent radio geometry."""
    canvas = np.full((469, 833, 3), 249, np.uint8)
    def caption(ref, x, y, bg, ink):
        h, w = ref.shape
        crop = canvas[y:y+h, x:x+w]
        crop[:] = bg
        crop[ref.astype(bool)] = ink

    def radio(x, y, checked):
        cv2.circle(canvas, (x, y), 18, (203, 163, 151), 1, cv2.LINE_AA)
        if checked:
            cv2.circle(canvas, (x, y), 11, (240, 145, 81), -1, cv2.LINE_AA)

    blue = (251, 150, 71)
    canvas[23:51, 30:804] = (221, 132, 74)
    caption(controls._SORT_TITLE, 402, 27, (204, 95, 41), 255)
    caption(controls._SORT_HIGH_LOW, 89, 105, 48, 250)
    caption(controls._SORT_FORMATION, 665, 343, 48, 250)
    radio(67, 114, descending)
    radio(259, 114, not descending)
    for x in (67, 259, 451, 643):
        for y in (198, 249, 301, 352):
            radio(x, y, (x, y) == ((643, 352) if formation else (67, 198)))
    canvas[399:434, 428:601] = blue if confirm else 159
    caption(controls._SORT_CONFIRM, 494, 405, blue if confirm else 159, 254)
    return canvas


class SortControlsTests(unittest.TestCase):
    def test_normal_editor_real_images_and_offset_thumbnail(self):
        for name in ('team_setup_retry_live.png', 'team_setup_selected_dark.png'):
            img = sample(name)
            shifted = img.copy()
            shifted[58:94, 609:811] = img[58:94, 604:806]
            cv2.rectangle(shifted, (599, 58), (725, 98), (80, 80, 255), 4)
            for frame in (img, shifted, np.roll(img, (2, -2), axis=(0, 1))):
                self.assertTrue(controls.team_sort_entry(frame))
                self.assertTrue(controls.team_formation_descending(frame))
                self.assertIsNone(controls.team_sort_dialog(frame))

    def test_entry_independent_of_caption_filters_and_direction(self):
        frame = sample('team_setup_retry_live.png')
        frame[66:84, 35:89] = 235
        frame[66:84, 714:761] = 235
        self.assertTrue(controls.team_formation_descending(frame))
        ascending = frame.copy()
        ascending[68:85, 677:697] = cv2.flip(frame[68:85, 677:697], 0)
        self.assertTrue(controls.team_sort_entry(ascending))
        self.assertFalse(controls.team_formation_descending(ascending))
        frame[69:84, 614:662] = 235
        self.assertTrue(controls.team_sort_entry(frame))
        self.assertFalse(controls.team_formation_descending(frame))

    def test_entry_needs_both_icons_undimmed_and_correct_header(self):
        frame = sample('team_setup_retry_live.png')
        for x1, x2, y1, y2 in ((677, 697, 68, 85), (777, 798, 68, 85), (376, 456, 25, 48)):
            obscured = frame.copy()
            obscured[y1:y2, x1:x2] = 249
            self.assertFalse(controls.team_sort_entry(obscured))
        self.assertFalse(controls.team_sort_entry(frame // 2))

    def test_classification_dialog_reports_each_independent_state(self):
        for descending in (True, False):
            for formation in (True, False):
                for confirm in (True, False):
                    img = dialog(descending=descending, formation=formation, confirm=confirm)
                    cv2.rectangle(img, (616, 326), (734, 377), (80, 80, 255), 4)
                    cv2.rectangle(img, (418, 388), (611, 443), (80, 80, 255), 4)
                    expected = dict(descending=descending, formation=formation, confirm=confirm)
                    for frame in (img, np.roll(img, (2, -5), axis=(0, 1))):
                        self.assertEqual(controls.team_sort_dialog(frame), expected)
                        self.assertFalse(controls.team_sort_entry(frame))

    def test_bad_radio_state_missing_text_or_dimmed_dialog_never_grants_confirmation(self):
        for x1, x2, y1, y2 in ((402, 442, 27, 47), (89, 149, 105, 123),
                               (665, 725, 343, 361), (622, 664, 331, 374)):
            bad = dialog()
            bad[y1:y2, x1:x2] = 240
            self.assertIsNone(controls.team_sort_dialog(bad))
        both = dialog()
        cv2.circle(both, (259, 114), 11, (245, 151, 78), -1)
        self.assertIsNone(controls.team_sort_dialog(both))
        self.assertIsNone(controls.team_sort_dialog(dialog() // 2))
        blue_only = dialog()
        blue_only[399:434, 428:601] = (251, 150, 71)
        self.assertFalse(controls.team_sort_dialog(blue_only)['confirm'])

    def test_title_only_blocks_other_pages_and_does_not_allow_clicks(self):
        covered = dialog()
        covered[55:] = 0
        self.assertTrue(controls.team_sort_title(covered))
        self.assertIsNone(controls.team_sort_dialog(covered))
        self.assertFalse(controls.team_sort_entry(covered))
        covered[31:42, 454:482] = 255
        self.assertFalse(controls.team_sort_title(covered))

    def test_native_size_radio_outlines_before_1600_by_900_downsampling(self):
        # Render outlines at device resolution instead of enlarging a 469p border.
        for radius in (32, 33, 34, 35, 36):
            for thickness in (1, 2, 3):
                image = cv2.resize(dialog(), (1600, 900))
                for x in (67, 259, 451, 643):
                    for y in (114, 198, 249, 301, 352):
                        if y == 114 and x > 259:
                            continue
                        cx, cy = round(x*1600/833), round(y*900/469)
                        image[cy-40:cy+41, cx-40:cx+41] = 248
                        cv2.circle(image, (cx, cy), radius, (198, 150, 136), thickness, cv2.LINE_AA)
                        if (x, y) in ((67, 114), (643, 352)):
                            cv2.circle(image, (cx, cy), 21, (240, 145, 81), -1, cv2.LINE_AA)
                frame = cv2.resize(image, (833, 469), interpolation=cv2.INTER_AREA)
                self.assertEqual(controls.team_sort_dialog(frame),
                                 dict(descending=True, formation=True, confirm=True))

    def test_boss_other_pages_and_bad_inputs_are_not_sort_controls(self):
        for frame in (None, np.zeros((469, 833), np.uint8), np.zeros((10, 10, 3), np.uint8),
                      np.ones((469, 833, 3), np.float32), sample('boss_team2_selected.png'),
                      sample('boss_detail_ice_wolf_group.png'), sample('battle_role_choice.png'),
                      sample('guild_selection_unstarted.png'), sample('shop_hidden_second_row.png')):
            self.assertFalse(controls.team_sort_entry(frame))
            self.assertFalse(controls.team_formation_descending(frame))
            self.assertFalse(controls.team_sort_title(frame))
            self.assertIsNone(controls.team_sort_dialog(frame))
