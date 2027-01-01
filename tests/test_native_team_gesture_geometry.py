"""Automatic native gestures preserve calibrated distance inside each layout.

These tests inspect the production helper's final input arguments. No simulator
is contacted; live list motion remains a separate verification requirement.
"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

import liming_maze_assistant as module
from liming_maze_assistant import App


class NativeTeamGestureGeometryTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((469, 833, 3), dtype=np.uint8)
        self.monitor = {
            "click_points": {"team_scroll_drag_start": {"x": 692, "y": 235}},
            "team_scroll_first_drag_distance": 30,
            "team_scroll_row_drag_distance": 80,
        }
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(data={"monitor": self.monitor}),
            capture=SimpleNamespace(screenshot=Mock(return_value=(self.frame, "fixture"))),
            adb=Mock(), _save_monitor_config=Mock(), log=Mock(),
            _base_to_device=lambda frame, x, y: (int(x), int(y)),
            _team_dynamic_top_swipe_count=Mock(return_value=(1, "fixture")),
            _team_test_wait_stable=Mock(return_value=(self.frame, "fixture", 0, True)),
        )
        self.guard = self.enterContext(patch.object(App, "_automatic_team_input_guard", return_value="fixture-token"))
        self.send = self.enterContext(patch.object(App, "_team_drag_input"))
        self.enterContext(patch.object(module.DecisionEngine, "_team_scrollbar_metrics",
                                      return_value={"detected": False, "ratio": 0.0}))
        self.enterContext(patch.object(module.DecisionEngine, "_team_reset_button_visible", return_value=False))
        self.enterContext(patch.object(module.time, "sleep"))

    def sent(self):
        self.send.assert_called_once()
        call = self.send.call_args
        self.app.adb.swipe.assert_not_called()
        return call.args[2], call.args[3], call.kwargs

    def drag(self, *, automatic=True, boss_mode=True, first_step=False):
        return App._drag_team_scrollbar(self.app, "fixture-device", self.frame,
                                       automatic=automatic, boss_mode=boss_mode,
                                       first_step=first_step)

    def test_boss_native_row_preserves_saved_eighty_pixels_by_moving_whole_segment(self):
        self.drag()
        start, end, kw = self.sent()
        self.assertEqual((start, end), ((692, 252), (692, 172)))
        self.assertEqual(start[1] - end[1], 80)
        self.assertTrue(kw["automatic"])
        self.assertEqual(kw["_automatic_token"], "fixture-token")
        self.app._save_monitor_config.assert_not_called()

    def test_boss_native_default_point_moves_off_rail_and_keeps_full_row_distance(self):
        self.monitor["click_points"]["team_scroll_drag_start"] = {"x": 796, "y": 178}
        self.drag()
        start, end, _ = self.sent()
        self.assertEqual(start[0], 748)
        self.assertEqual(end[0], 748)
        self.assertEqual(start[1] - end[1], 80)
        self.assertTrue(all(172 <= point[1] <= 308 for point in (start, end)))

    def test_boss_native_scan_uses_row_distance_even_when_first_distance_is_different(self):
        self.monitor["team_scroll_first_drag_distance"] = 3
        self.drag(first_step=False)
        start, end, _ = self.sent()
        self.assertEqual(start[1] - end[1], 80)

    def test_automatic_explicit_first_transition_uses_full_saved_thirty_pixels(self):
        self.drag(first_step=True)
        start, end, _ = self.sent()
        self.assertEqual((start, end), ((692, 235), (692, 205)))

    def test_normal_native_segment_already_in_viewport_keeps_user_origin(self):
        self.drag(boss_mode=False)
        start, end, _ = self.sent()
        self.assertEqual((start, end), ((692, 235), (692, 155)))

    def test_automatic_boss_top_uses_same_planner_and_full_saved_row_distance(self):
        App._team_test_pull_to_top(self.app, "fixture-device", boss_mode=True, automatic=True)
        start, end, kw = self.sent()
        self.assertEqual((start, end), ((692, 228), (692, 308)))
        self.assertEqual(end[1] - start[1], 80)
        self.assertTrue(kw["automatic"])
        self.assertEqual(kw["_automatic_token"], "fixture-token")
        self.app._save_monitor_config.assert_not_called()

    def test_manual_row_keeps_explicit_user_point_and_original_distance(self):
        self.drag(automatic=False)
        start, end, kw = self.sent()
        self.assertEqual((start, end), ((692, 235), (692, 155)))
        self.assertFalse(kw["automatic"])
        self.guard.assert_not_called()
        self.app._save_monitor_config.assert_called_once_with()

    def test_manual_top_keeps_explicit_user_point_without_automatic_layout_translation(self):
        App._team_test_pull_to_top(self.app, "fixture-device", boss_mode=True, automatic=False)
        start, end, kw = self.sent()
        self.assertEqual((start, end), ((692, 235), (692, 315)))
        self.assertFalse(kw["automatic"])
        self.guard.assert_not_called()
        self.app._save_monitor_config.assert_called_once_with()

    def test_automatic_top_translates_near_canvas_bottom_point_before_manual_only_rejection(self):
        self.monitor["click_points"]["team_scroll_drag_start"]["y"] = 468
        App._team_test_pull_to_top(self.app, "fixture-device", boss_mode=True, automatic=True)
        start, end, kw = self.sent()
        self.assertEqual((start, end), ((692, 228), (692, 308)))
        self.assertEqual(end[1] - start[1], 80)
        self.assertTrue(kw["automatic"])

    def test_manual_top_near_canvas_bottom_keeps_existing_rejection_and_never_sends(self):
        self.monitor["click_points"]["team_scroll_drag_start"]["y"] = 468
        with self.assertRaisesRegex(RuntimeError, "过于靠近底部"):
            App._team_test_pull_to_top(self.app, "fixture-device", boss_mode=True, automatic=False)
        self.send.assert_not_called()
        self.app.adb.swipe.assert_not_called()
        self.guard.assert_not_called()


if __name__ == "__main__":
    unittest.main()
