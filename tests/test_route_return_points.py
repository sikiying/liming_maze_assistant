"""The post-battle map column has its own calibration in monitor.click_points."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from liming_maze_assistant import App, CLICK_POINT_SPECS, ConfigManager


RETURN_DEFAULTS = {
    "route_return_target_up": (416, 126),
    "route_return_target_middle": (416, 247),
    "route_return_target_down": (416, 365),
}
RIGHT_CUSTOM = {
    "route_target_up": (636, 120),
    "route_target_middle": (642, 250),
    "route_target_down": (653, 351),
}


class RouteReturnPointTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "liming_maze_config.json"
        self.system = self.path.parent / "config" / "system.json"
        self.cfg = ConfigManager(self.path)

    def assert_points(self, cfg, expected):
        app = SimpleNamespace(cfg=cfg)
        for key, (x, y) in expected.items():
            with self.subTest(key=key):
                self.assertEqual(cfg.data["monitor"]["click_points"].get(key), {"x": x, "y": y})
                self.assertEqual(App._configured_click_point(app, key), (x, y))

    def test_new_configuration_uses_three_distinct_return_points(self):
        for key, point in RETURN_DEFAULTS.items():
            self.assertIn(key, CLICK_POINT_SPECS)
            self.assertEqual(CLICK_POINT_SPECS[key][1:], point)
        keys = [*RETURN_DEFAULTS, *RIGHT_CUSTOM]
        self.assertEqual(len({CLICK_POINT_SPECS[key][0] for key in keys}), len(keys))
        self.assert_points(self.cfg, RETURN_DEFAULTS)

    def test_older_configuration_keeps_right_column_and_saves_each_return_point(self):
        document = json.loads(self.system.read_text(encoding="utf-8-sig"))
        points = document["monitor"]["click_points"]
        for key in RETURN_DEFAULTS:
            points.pop(key, None)
        for key, (x, y) in RIGHT_CUSTOM.items():
            points[key] = {"x": x, "y": y}
        self.system.write_text(json.dumps(document), encoding="utf-8")

        cfg = ConfigManager(self.path)
        self.assert_points(cfg, {**RIGHT_CUSTOM, **RETURN_DEFAULTS})
        custom = {
            "route_return_target_up": (405, 117),
            "route_return_target_middle": (413, 252),
            "route_return_target_down": (422, 361),
        }
        for key, (x, y) in custom.items():
            cfg.data["monitor"]["click_points"][key] = {"x": x, "y": y}
        cfg.save()
        self.assert_points(ConfigManager(self.path), {**RIGHT_CUSTOM, **custom})

    def test_partial_calibration_only_fills_missing_points(self):
        points = self.cfg.data["monitor"]["click_points"]
        points.pop("route_return_target_up", None)
        points.pop("route_return_target_down", None)
        points["route_return_target_middle"] = {"x": 431, "y": 239}
        self.cfg.save()
        expected = {**RETURN_DEFAULTS, "route_return_target_middle": (431, 239)}
        cfg = ConfigManager(self.path)
        self.assert_points(cfg, expected)
        cfg.save()
        self.assert_points(ConfigManager(self.path), expected)


if __name__ == "__main__":
    unittest.main()
