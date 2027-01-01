"""API roster scrolling keeps the same final input gate as automatic clicks."""
from types import MethodType, SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App


class ApiTeamScrollInputTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((469, 833, 3), dtype=np.uint8)
        self.point = {'x': 700, 'y': 260}
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {'click_points': {
                'team_scroll_drag_start': self.point}}}),
            adb=SimpleNamespace(swipe=Mock()), stop_event=threading.Event(),
            _auto_input_lock=threading.RLock(), _recognition_paused=False,
            _team_source_change_pending=False, _proxy_cleanup_active=False,
            _auto_end_dialog_input_blocked=False, _auto_login_pending=None,
            _active_serial='device-a', _auto_last_action_at=-123.0,
            _auto_team_api_search_swipes=7, _auto_team_api_top_attempts=4,
            _auto_team_selection_halted=False,
            _invalidate_fast_reuse=Mock(), _reset_team_frame_stability=Mock(),
            _reset_auto_action_guard=Mock(), log=Mock(),
            _configured_click_point=lambda key: (self.point['x'], self.point['y']),
            _base_to_device=Mock(side_effect=lambda frame, x, y: (int(x), int(y))),
            _auto_ready=Mock(return_value=True),
        )
        for name in ('_send_automatic_input', '_auto_swipe_base', '_auto_team_api_scroll_page'):
            setattr(self.app, name, MethodType(getattr(App, name), self.app))

    def scroll(self, **kwargs):
        return self.app._auto_team_api_scroll_page('device-a', self.frame, boss_mode=True, **kwargs)

    def assert_cancelled_without_state_change(self, **kwargs):
        self.assertFalse(self.scroll(**kwargs))
        self.app.adb.swipe.assert_not_called()
        self.assertEqual(self.app._auto_last_action_at, -123.0)
        self.assertEqual(self.app._auto_team_api_search_swipes, 7)
        self.assertEqual(self.app._auto_team_api_top_attempts, 4)
        self.assertFalse(self.app._auto_team_selection_halted)
        self.app._invalidate_fast_reuse.assert_not_called()

    def test_pause_stop_and_changed_device_never_dispatch_or_consume_progress(self):
        for reason in ('paused', 'stopped', 'device-changed'):
            with self.subTest(reason=reason):
                self.app._recognition_paused = reason == 'paused'
                self.app.stop_event.clear()
                if reason == 'stopped':
                    self.app.stop_event.set()
                self.app._active_serial = 'device-b' if reason == 'device-changed' else 'device-a'
                self.assert_cancelled_without_state_change()

    def test_other_automatic_input_interlocks_are_preserved(self):
        for flag, value in (('_team_source_change_pending', True), ('_proxy_cleanup_active', True),
                            ('_auto_end_dialog_input_blocked', True), ('_auto_login_pending', object())):
            with self.subTest(flag=flag):
                setattr(self.app, flag, value)
                self.assert_cancelled_without_state_change()
                setattr(self.app, flag, None if flag == '_auto_login_pending' else False)

    def test_valid_boss_content_point_is_preserved_in_both_directions(self):
        for toward_top, expected_y in ((False, 216), (True, 304)):
            with self.subTest(toward_top=toward_top):
                self.app.adb.swipe.reset_mock()
                self.assertTrue(self.scroll(toward_top=toward_top, distance=44))
                args = self.app.adb.swipe.call_args.args
                self.assertEqual(args[0], 'device-a')
                self.assertEqual(args[1:5], (700, 260, 700, expected_y))

    def test_boss_endpoints_never_leave_the_content_band(self):
        for point in ({'x': 700, 'y': 170}, {'x': 700, 'y': 310},
                      {'x': 796, 'y': 178}, {'x': -20, 'y': 500},
                      {'x': 900, 'y': -10}, {'x': 700, 'y': 130}):
            for toward_top in (False, True):
                with self.subTest(point=point, toward_top=toward_top):
                    self.point.update(point)
                    self.app.adb.swipe.reset_mock()
                    self.assertTrue(self.scroll(toward_top=toward_top, distance=80))
                    _, x1, y1, x2, y2, *_ = self.app.adb.swipe.call_args.args
                    self.assertTrue(0 < x1 < 780 and 0 < x2 < 780)
                    self.assertTrue(164 <= y1 <= 316 and 164 <= y2 <= 316)
                    self.assertNotEqual(y1, y2)

    def test_normal_content_point_keeps_its_configured_position(self):
        self.point.update(x=700, y=178)
        self.assertTrue(self.app._auto_team_api_scroll_page(
            'device-a', self.frame, boss_mode=False, distance=44))
        self.assertEqual(self.app.adb.swipe.call_args.args[1:5], (700, 178, 700, 134))

    def test_both_endpoints_use_the_actual_frame_coordinate_transform(self):
        self.frame = np.zeros((938, 1666, 3), dtype=np.uint8)
        self.app._base_to_device.side_effect = lambda frame, x, y: (int(x) * 2 + 7, int(y) * 2 + 11)
        self.assertTrue(self.scroll(distance=44))
        self.assertEqual(self.app.adb.swipe.call_args.args[:5], ('device-a', 1407, 531, 1407, 443))
        calls = self.app._base_to_device.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call.args[0] is self.frame for call in calls))

    def test_pause_arriving_after_coordinate_preparation_still_blocks_the_swipe(self):
        def coordinates(frame, x, y):
            self.app._recognition_paused = True
            return int(x), int(y)
        self.app._base_to_device.side_effect = coordinates
        self.assert_cancelled_without_state_change()

    def test_device_switch_arriving_during_coordinate_preparation_is_rechecked(self):
        def coordinates(frame, x, y):
            self.app._active_serial = 'device-b'
            return int(x), int(y)
        self.app._base_to_device.side_effect = coordinates
        self.assert_cancelled_without_state_change()

    def controller_fixture(self, *, top_done):
        self.app.engine = SimpleNamespace(team_seen_roles={'target': object()},
                                          _team_reset_button_visible=Mock(return_value=False))
        values = dict(_auto_team_api_selection_started=True,
                      _auto_team_api_selection_targets=('target',), _auto_team_api_run_token='run',
                      _auto_team_pending_name='', _auto_team_committed_names=set(),
                      _auto_team_confirmed_slot_count=0, _auto_team_api_top_done=top_done,
                      _auto_team_api_top_attempts=1, _auto_team_api_empty_hits=1,
                      _auto_team_api_position_hits={}, _auto_team_api_search_stalls=0,
                      _auto_team_api_scroll_probe=None, _auto_team_api_bottom_probe=None,
                      _auto_team_api_bottom_hits=0, _auto_team_boss_layout=True)
        for name, value in values.items():
            setattr(self.app, name, value)
        self.app._auto_team_api_scroll_page = Mock(return_value=False)
        return dict(team_api_run_token='run', team_selected_slot_count=0,
                    team_selected_names=[], team_visible_targets=[])

    def test_cancelled_downward_dispatch_does_not_halt_or_count_as_a_scroll(self):
        result = self.controller_fixture(top_done=True)
        with patch('liming_maze_assistant.DecisionEngine._team_scrollbar_metrics', return_value={
                'detected': True, 'at_top': False, 'at_bottom': False,
                'thumb_y': 200, 'thumb_h': 24, 'ratio': .5}):
            handled, action = App._auto_team_api_selection_step(
                self.app, 'device-a', self.frame, result, ('target',), False)
        self.assertTrue(handled)
        self.assertIsNone(action)
        self.app._auto_team_api_scroll_page.assert_called_once()
        self.assertFalse(self.app._auto_team_selection_halted)
        self.assertEqual(self.app._auto_team_api_search_swipes, 7)
        self.assertEqual(self.app._auto_team_api_top_attempts, 1)
        self.assertIsNone(self.app._auto_team_api_scroll_probe)

    def test_cancelled_return_to_top_does_not_consume_an_attempt_or_halt(self):
        result = self.controller_fixture(top_done=False)
        with patch('liming_maze_assistant.DecisionEngine._team_scrollbar_metrics', return_value={
                'detected': True, 'at_top': False, 'at_bottom': False, 'ratio': .5}):
            handled, action = App._auto_team_api_selection_step(
                self.app, 'device-a', self.frame, result, ('target',), False)
        self.assertTrue(handled)
        self.assertIsNone(action)
        self.app._auto_team_api_scroll_page.assert_called_once()
        self.assertTrue(self.app._auto_team_api_scroll_page.call_args.kwargs['toward_top'])
        self.assertFalse(self.app._auto_team_selection_halted)
        self.assertEqual(self.app._auto_team_api_top_attempts, 1)
        self.assertEqual(self.app._auto_team_api_search_swipes, 7)


if __name__ == '__main__':
    unittest.main()
