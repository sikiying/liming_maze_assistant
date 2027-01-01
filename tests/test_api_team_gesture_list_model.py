"""Dispatch real API gestures; only the ADB transport and game response are fake.

Touch slop and response gain below are explicit stress-model parameters, not
measurements of the user's emulator. Coverage must follow rendered pixels.
"""
from types import MethodType, SimpleNamespace
import threading
import unittest
from unittest.mock import Mock

import numpy as np

from liming_maze_assistant import App
import tests.test_api_team_six_row_replay as six_row


class AdbListModel:
    def __init__(self, *, scale=1, touch_slop=0, gain=1, replay=None):
        self.scale, self.touch_slop, self.gain = scale, touch_slop, gain
        self.replay = replay
        self.events = []
        self.offset = 0.

    def swipe(self, serial, x1, y1, x2, y2, duration):
        finger_distance = (y1 - y2) / self.scale
        requested_motion = max(0., abs(finger_distance) - self.touch_slop) * self.gain
        requested_motion *= 1 if finger_distance > 0 else -1
        maximum = self.replay.max_offset if self.replay is not None else 10000
        before = self.replay.offset if self.replay is not None else self.offset
        after = min(maximum, max(0., before + requested_motion))
        if self.replay is not None:
            after = int(round(after))
            self.replay.offset = after
            self.replay.drag_events.append((before, after))
            self.replay.render()
        self.offset = after
        self.events.append(dict(serial=serial, device_points=(x1, y1, x2, y2),
            duration=duration, finger_base_distance=finger_distance,
            modeled_list_distance=after-before, offset=after))


def bind_real_gesture_path(app, model):
    app._auto_input_lock = threading.RLock()
    app.stop_event = threading.Event()
    app._recognition_paused = False
    app._team_source_change_pending = False
    app._proxy_cleanup_active = False
    app._auto_end_dialog_input_blocked = False
    app._auto_login_pending = None
    app._active_serial = 'mock-device'
    app.adb = SimpleNamespace(swipe=Mock(side_effect=model.swipe), tap=Mock())
    app._base_to_device = App._base_to_device
    for name in ('_auto_team_api_scroll_page', '_auto_swipe_base', '_send_automatic_input'):
        setattr(app, name, MethodType(getattr(App, name), app))


class ApiGestureDistanceTests(unittest.TestCase):
    def app(self, *, scale=1, slop=0, gain=1):
        model = AdbListModel(scale=scale, touch_slop=slop, gain=gain)
        app = SimpleNamespace(cfg=SimpleNamespace(data={'monitor': {
            'team_scroll_first_drag_distance': 30, 'team_scroll_row_drag_distance': 80,
            'click_points': {'team_scroll_drag_start': {'x': 692, 'y': 235}}}}),
            log=Mock(), _invalidate_fast_reuse=Mock(), _reset_team_frame_stability=Mock(),
            _reset_auto_action_guard=Mock())
        bind_real_gesture_path(app, model)
        frame = np.full((469*scale, 833*scale, 3), 235, dtype=np.uint8)
        return app, model, frame

    def test_api_boss_dispatch_preserves_the_ui_distance_range_in_actual_adb_endpoints(self):
        app, model, frame = self.app()
        for distance in (3, 8, 20, 24, 30, 44, 64, 80, 96, 120):
            with self.subTest(distance=distance):
                self.assertTrue(app._auto_team_api_scroll_page(
                    'mock-device', frame, boss_mode=True, distance=distance))
                event = model.events[-1]
                self.assertEqual(event['finger_base_distance'], distance)
                self.assertEqual(event['serial'], 'mock-device')
                x1, y1, x2, y2 = event['device_points']
                self.assertEqual((x1, x2), (692, 692))
                self.assertTrue(172 <= y2 < y1 <= 308)

    def test_boss_translates_whole_eighty_pixel_segment_instead_of_shortening_it(self):
        app, model, frame = self.app()
        self.assertTrue(app._auto_team_api_scroll_page('mock-device', frame, boss_mode=True, distance=80))
        self.assertEqual(model.events[-1]['device_points'], (692, 252, 692, 172))

    def test_real_frame_transform_scales_eighty_base_pixels_to_160_device_pixels(self):
        app, model, frame = self.app(scale=2)
        self.assertTrue(app._auto_team_api_scroll_page('mock-device', frame, boss_mode=True, distance=80))
        self.assertEqual(model.events[-1]['device_points'], (1384, 504, 1384, 344))
        self.assertEqual(model.events[-1]['finger_base_distance'], 80)

    def test_a_dispatched_finger_distance_is_not_a_promised_list_displacement(self):
        app, model, frame = self.app(slop=12, gain=.8)
        self.assertTrue(app._auto_team_api_scroll_page('mock-device', frame, boss_mode=True, distance=30))
        event = model.events[-1]
        self.assertEqual(event['finger_base_distance'], 30)
        self.assertAlmostEqual(event['modeled_list_distance'], 14.4)
        self.assertNotEqual(event['finger_base_distance'], event['modeled_list_distance'])

    def test_paused_real_dispatch_does_not_send_or_move_the_list(self):
        app, model, frame = self.app()
        app._recognition_paused = True
        self.assertFalse(app._auto_team_api_scroll_page('mock-device', frame, boss_mode=True, distance=30))
        app.adb.swipe.assert_not_called()
        self.assertEqual(model.events, [])
        self.assertEqual(model.offset, 0)


class RealGestureSixRowReplay(six_row.SixRowReplay):
    def __init__(self, test, *, boss):
        super().__init__(test, boss=boss, scrollbar='missing')
        self.cfg.data['monitor'].update(team_scroll_first_drag_distance=30,
                                       team_scroll_row_drag_distance=80)
        self.cfg.data['monitor'].setdefault('click_points', {})['team_scroll_drag_start'] = {'x':692,'y':235}
        self.gesture_model = AdbListModel(touch_slop=12, gain=.8, replay=self)
        bind_real_gesture_path(self.app, self.gesture_model)
        # Keep a call-count spy while executing the real click path too.
        self.app._auto_tap_base = Mock(wraps=MethodType(App._auto_tap_base, self.app))


class ApiRealGestureSixRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        six_row.ApiTeamSixRowReplayTests.setUpClass()

    def test_boss_uses_saved_row_eighty_from_the_first_drag_and_counts_actual_pixels(self):
        replay = RealGestureSixRowReplay(self, boss=True)
        result = replay.finish()
        gestures = replay.gesture_model.events
        self.assertGreater(len(gestures), 2)
        self.assertTrue(all(event['finger_base_distance'] == 80 for event in gestures))
        self.assertTrue(any(event['modeled_list_distance'] != event['finger_base_distance'] for event in gestures))
        full_team_one_frames = [frame for frame in replay.trace if frame['confirmedTab'] == 1
                                and frame['coverageComplete']]
        self.assertTrue(full_team_one_frames, 'The six-row selection must finish in team 1')
        self.assertEqual(full_team_one_frames[-1]['coveredRows'], [1, 2, 3, 4, 5, 6])
        self.assertEqual(result['boss_active_team_confirmed'], 3)
        self.assertEqual(replay.app._auto_team_api_coverage.status()['covered_rows'], [1, 2, 3, 4, 5, 6])
        for event in gestures:
            _x1,y1,_x2,y2 = event['device_points']
            self.assertTrue(172 <= y2 < y1 <= 308)

    def test_normal_configuration_keeps_first_and_subsequent_distance_meanings(self):
        replay = RealGestureSixRowReplay(self, boss=False)
        self.assertTrue(replay.finish()['team_api_coverage_complete'])
        distances = [event['finger_base_distance'] for event in replay.gesture_model.events]
        self.assertEqual(distances[0], 30)
        self.assertTrue(all(distance == 80 for distance in distances[1:]))


if __name__ == '__main__':
    unittest.main()
