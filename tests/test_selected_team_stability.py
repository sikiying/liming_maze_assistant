"""A stationary roster cannot authorize actions while selected slots animate."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from liming_maze_assistant import App, cv_imread_unicode, normalize_frame


class SelectedTeamStabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frame = normalize_frame(cv_imread_unicode(str(
            Path(__file__).parent / "fixtures/team_setup_selected_dark.png")))

    def setUp(self):
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(data={"monitor": {
                "team_static_diff_threshold": 1.8,
                "team_static_frames_before_recognition": 2}}),
            engine=SimpleNamespace(reset_team_visible_confirmation=Mock()),
            _team_selection_region_signature=App._team_selection_region_signature)
        App._reset_team_frame_stability(self.app)

    def check(self, frame):
        return App._team_frame_stability(self.app, frame)

    def animated_bottom(self, value):
        frame = self.frame.copy()
        frame[350:437, 40:505] = value
        return frame

    def test_fixed_upper_list_does_not_hide_bottom_slot_animation(self):
        upper = App._team_selection_region_signature(self.frame)
        for index in range(8):
            frame = self.animated_bottom(25 if index % 2 else 225)
            np.testing.assert_array_equal(App._team_selection_region_signature(frame), upper)
            ready, _difference, count = self.check(frame)
            self.assertFalse(ready)
            self.assertEqual(count, 0)

    def test_selection_recovers_after_bottom_stops_for_required_fresh_frames(self):
        self.check(self.animated_bottom(25))
        last = self.animated_bottom(225)
        self.check(last)
        self.assertEqual(self.check(last)[::2], (False, 1))
        self.assertEqual(self.check(last)[::2], (True, 2))

    def test_new_bottom_animation_revokes_previously_stable_frame(self):
        self.check(self.frame)
        self.check(self.frame)
        self.assertTrue(self.check(self.frame)[0])
        before = self.app.engine.reset_team_visible_confirmation.call_count
        ready, difference, count = self.check(self.animated_bottom(25))
        self.assertFalse(ready)
        self.assertGreater(difference, 1.8)
        self.assertEqual(count, 0)
        self.assertGreater(self.app.engine.reset_team_visible_confirmation.call_count, before)

    def test_reset_requires_a_new_bottom_reference_before_becoming_ready(self):
        for _ in range(4):
            self.check(self.frame)
        App._reset_team_frame_stability(self.app)
        self.assertEqual(self.check(self.frame)[::2], (False, 0))
        self.assertEqual(self.check(self.frame)[::2], (False, 1))
        self.assertEqual(self.check(self.frame)[::2], (True, 2))

    def test_unrelated_footer_animation_does_not_block_a_stable_formation(self):
        observed = []
        for index in range(5):
            frame = self.frame.copy()
            frame[450:460, 20:800] = 25 if index % 2 else 225
            observed.append(self.check(frame)[0])
        self.assertEqual(observed[:2], [False, False])
        self.assertTrue(all(observed[2:]))

    def test_upper_list_motion_still_blocks_when_bottom_is_static(self):
        for index in range(5):
            frame = self.frame.copy()
            frame[108:311, 32:801] = 25 if index % 2 else 225
            ready, _difference, count = self.check(frame)
            self.assertFalse(ready)
            self.assertEqual(count, 0)

    def test_double_resolution_bottom_animation_is_normalized_before_guarding(self):
        for index in range(5):
            frame = cv2.resize(self.animated_bottom(25 if index % 2 else 225),
                               (1666, 938), interpolation=cv2.INTER_NEAREST)
            self.assertFalse(self.check(frame)[0])


if __name__ == "__main__":
    unittest.main()
