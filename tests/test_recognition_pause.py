"""Pause must win over an in-flight screenshot/analysis and queued inputs."""
from types import MethodType, SimpleNamespace
import threading
import unittest
from unittest.mock import Mock

import numpy as np

from liming_maze_assistant import App


class RecognitionPauseTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((469, 833, 3), dtype=np.uint8)
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {'team_decision_source': 'native'}}),
            adb=Mock(), stop_event=threading.Event(),
            _auto_input_lock=threading.RLock(), _recognition_paused=False,
            _recognition_pause_generation=0, _auto_last_action_at=0,
            _auto_guard_signature=lambda _: np.zeros((3, 3)),
            _base_to_device=lambda frame, x, y: (int(x), int(y)),
            _invalidate_fast_reuse=Mock(), _reset_team_frame_stability=Mock(),
            _reset_auto_action_guard=Mock(), _update_recognition_pause_button_text=Mock(),
            _queue_operation_status=Mock(), log=Mock(),
        )
        for method in ('_send_automatic_input', '_recognition_frame_current', 'toggle_recognition_pause'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))

    def test_paused_tap_and_swipe_never_reach_adb_or_record_action(self):
        self.app.toggle_recognition_pause()
        self.assertFalse(App._auto_tap_base(self.app, 'fake', self.frame, 710, 397, 'challenge'))
        self.assertFalse(App._auto_swipe_base(self.app, 'fake', self.frame, 700, 350, 700, 150, 'scroll'))
        self.app.adb.tap.assert_not_called()
        self.app.adb.swipe.assert_not_called()
        self.assertEqual(self.app._auto_last_action_at, 0)
        self.app._reset_auto_action_guard.assert_not_called()

    def test_pause_arriving_during_click_preparation_blocks_dispatch(self):
        def coordinates(frame, x, y):
            self.app.toggle_recognition_pause()
            return int(x), int(y)
        self.app._base_to_device = coordinates
        self.assertFalse(App._auto_tap_base(self.app, 'fake', self.frame, 710, 397, 'challenge'))
        self.app.adb.tap.assert_not_called()

    def test_stop_also_blocks_automatic_input(self):
        self.app.stop_event.set()
        self.assertFalse(self.app._send_automatic_input('tap', 'fake', 10, 20))
        self.app.adb.tap.assert_not_called()

    def test_previous_device_input_cannot_reach_adb_after_device_switch(self):
        self.app._active_serial = 'current-device'
        self.assertFalse(self.app._send_automatic_input('tap', 'previous-device', 10, 20))
        self.app.adb.tap.assert_not_called()
        self.assertTrue(self.app._send_automatic_input('tap', 'current-device', 10, 20))
        self.app.adb.tap.assert_called_once_with('current-device', 10, 20)

    def test_frame_from_before_pause_is_discarded_even_after_fast_resume(self):
        generation = self.app._recognition_pause_generation
        self.assertTrue(self.app._recognition_frame_current(generation))
        self.app.toggle_recognition_pause()
        self.assertFalse(self.app._recognition_frame_current(generation))
        self.app.toggle_recognition_pause()
        self.assertFalse(self.app._recognition_frame_current(generation))
        self.assertTrue(self.app._recognition_frame_current(self.app._recognition_pause_generation))

    def test_fresh_input_after_resume_runs_and_records_the_actual_click(self):
        self.app.toggle_recognition_pause()
        self.app.toggle_recognition_pause()
        self.assertTrue(App._auto_tap_base(self.app, 'fake', self.frame, 720, 429, 'retry'))
        self.app.adb.tap.assert_called_once_with('fake', 720, 429)
        self.assertEqual(self.app._auto_pending_click['label'], 'retry')
        self.assertGreater(self.app._auto_last_action_at, 0)


if __name__ == '__main__':
    unittest.main()
