"""A route task cannot keep clicking or publish an error into a newer page."""
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App, RouteOperationCancelled


SERIAL = 'fixture-route-device'


class RouteWorkerOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((469, 833, 3), dtype=np.uint8)
        snapshot = SimpleNamespace(observed_at=100, area=1, column=1, current_block_id=10101,
                                   enter_id=42, source='fixture')
        provider = SimpleNamespace(read=Mock(return_value=snapshot), file_path=Path('fixture.json'),
                                   file_source_exists=lambda: True)
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {'team_decision_source': 'native'},
                                      'route_plan': {'text': 'fixture'}}, device_serial=SERIAL),
            stop_event=threading.Event(), _auto_input_lock=threading.RLock(), _active_serial=SERIAL,
            _auto_route_runtime_busy=True, _auto_route_cycle_phase='verifying',
            _auto_route_hold_reason='current context', _auto_route_last_verified={'current': True},
            engine=SimpleNamespace(route_progress_pending=False, route_progress_paused=False,
                detect_route_map_by_retreat=Mock(return_value=(True, 'fixture map')),
                detect_region_from_top=lambda *_: 1,
                route_plan=lambda: {1: [{'step': 1}, {'step': 2, 'direction': '中', 'type': '普通'}]},
                _route_step_index=lambda *_: 0, set_route_player_step=Mock(), set_route_step_number=Mock(),
                detect_move_target_confirm_popup=Mock(return_value={'visible': False})),
            capture=SimpleNamespace(screenshot=Mock(return_value=(self.frame, 'fixture'))),
            _runtime_recenter_map_for_position_check=Mock(return_value=(self.frame, 'fixture')),
            _get_route_progress_provider=Mock(return_value=provider), _check_final_shop_score=Mock(return_value=True),
            _test_select_next_route_from_centered_map=Mock(return_value=dict(kind='selected', x=1, y=2)),
            _tap_move_target_confirm_without_validation=Mock(return_value={'confirmed': True}),
            _auto_tap_base=Mock(return_value=True), _configured_click_point=lambda *_: (525, 270),
            _queue_operation_status=Mock(), log=Mock())
        self.app.stop_event.wait = Mock(return_value=False)
        self.enterContext(patch('liming_maze_assistant.time.time', return_value=100))
        self.enterContext(patch('liming_maze_assistant.confirm_handoff', return_value=(True, '无待交接会话')))

    def test_old_map_wait_timeout_after_team_page_cannot_override_new_phase_or_pending_flags(self):
        app = self.app
        def obsolete_wait(*_args, **_kwargs):
            App._cancel_runtime_route_worker(app)
            app._auto_route_cycle_phase = 'team_active'
            app._auto_route_hold_reason = 'new team context'
            raise RuntimeError('old route map wait timed out')
        app._runtime_recenter_map_for_position_check.side_effect = obsolete_wait
        App._runtime_verify_route_position_worker(app, SERIAL)
        self.assertEqual(app._auto_route_cycle_phase, 'team_active')
        self.assertEqual(app._auto_route_hold_reason, 'new team context')
        self.assertFalse(app.engine.route_progress_pending)
        app._test_select_next_route_from_centered_map.assert_not_called()
        self.assertFalse(any('old route map wait timed out' in str(call) for call in app.log.call_args_list))

    def test_old_finally_cannot_release_a_new_route_workers_busy_owner(self):
        app = self.app
        owners = []
        def replacement(*_args, **_kwargs):
            owners.append(App._runtime_route_token(app, SERIAL)['owner'])
            app._auto_route_runtime_busy = True
            app.engine.route_progress_pending = True
            raise RuntimeError('old task exception')
        app._runtime_recenter_map_for_position_check.side_effect = replacement
        App._runtime_verify_route_position_worker(app, SERIAL)
        self.assertIs(app._auto_route_runtime_owner, owners[0])
        self.assertTrue(app._auto_route_runtime_busy)
        self.assertTrue(app.engine.route_progress_pending)
        self.assertEqual(app._auto_route_cycle_phase, 'verifying')

    def test_failure_classification_finishing_after_page_change_cannot_publish_old_hold(self):
        app = self.app
        provider = app._get_route_progress_provider.return_value
        provider.read.side_effect = RuntimeError('fixture read failure')
        def file_exists():
            App._cancel_runtime_route_worker(app)
            app._auto_route_cycle_phase = 'team_active'
            app._auto_route_hold_reason = 'new context'
            return True
        provider.file_source_exists = file_exists
        App._runtime_verify_route_position_worker(app, SERIAL)
        self.assertEqual(app._auto_route_cycle_phase, 'team_active')
        self.assertEqual(app._auto_route_hold_reason, 'new context')
        self.assertFalse(app.engine.route_progress_pending)

    def test_pause_stop_source_pending_or_foreign_device_cancel_before_capture_or_click(self):
        for condition in ('pause', 'stop', 'source', 'device'):
            with self.subTest(condition=condition):
                app = self.app
                app._recognition_paused = condition == 'pause'
                app.stop_event.clear()
                if condition == 'stop':
                    app.stop_event.set()
                app._team_source_change_pending = condition == 'source'
                app._active_serial = 'foreign-device' if condition == 'device' else SERIAL
                App._runtime_verify_route_position_worker(app, SERIAL)
                app.capture.screenshot.assert_not_called()
                app._runtime_recenter_map_for_position_check.assert_not_called()
                app._auto_tap_base.assert_not_called()
                self.assertFalse(app._auto_route_runtime_busy)
                self.assertFalse(app.engine.route_progress_pending)

    def test_capture_from_before_fast_pause_resume_is_discarded_before_route_detection(self):
        app = self.app
        def screenshot(_serial):
            app._recognition_pause_generation = 2
            return self.frame, 'fixture'
        app.capture.screenshot.side_effect = screenshot
        App._runtime_verify_route_position_worker(app, SERIAL)
        app.engine.detect_route_map_by_retreat.assert_not_called()
        app._runtime_recenter_map_for_position_check.assert_not_called()

    def test_progress_read_finishing_after_owner_was_cancelled_cannot_select_next_node(self):
        app = self.app
        provider = app._get_route_progress_provider.return_value
        result = provider.read.return_value
        def read():
            App._cancel_runtime_route_worker(app)
            app._auto_route_cycle_phase = 'team_active'
            return result
        provider.read.side_effect = read
        App._runtime_verify_route_position_worker(app, SERIAL)
        app._test_select_next_route_from_centered_map.assert_not_called()
        app._tap_move_target_confirm_without_validation.assert_not_called()
        self.assertEqual(app._auto_route_cycle_phase, 'team_active')

    def test_recenter_rejected_back_never_waits_or_clicks_depart(self):
        app = self.app
        app._auto_tap_base.return_value = False
        with self.assertRaises(RouteOperationCancelled):
            App._runtime_recenter_map_for_position_check(app, SERIAL)
        self.assertEqual(app._auto_tap_base.call_count, 1)
        self.assertEqual(app.capture.screenshot.call_count, 1)

    def test_generation_change_after_back_cancels_before_depart_or_next_screenshot(self):
        app = self.app
        def back(*_args):
            app._team_decision_generation = 1
            return True
        app._auto_tap_base.side_effect = back
        with self.assertRaises(RouteOperationCancelled):
            App._runtime_recenter_map_for_position_check(app, SERIAL)
        self.assertEqual(app._auto_tap_base.call_count, 1)
        self.assertEqual(app.capture.screenshot.call_count, 1)

    def test_move_confirmation_does_not_tap_when_current_page_has_no_confirmation_popup(self):
        app = self.app
        token = App._runtime_route_token(app, SERIAL)
        with self.assertRaises(RouteOperationCancelled):
            App._tap_move_target_confirm_without_validation(app, SERIAL, _route_token=token)
        app._auto_tap_base.assert_not_called()

    def test_route_owner_excludes_monitor_inputs_until_worker_releases_control(self):
        app = self.app
        app._auto_route_runtime_thread = object()
        self.assertFalse(App._runtime_route_input_owned(app))
        app._auto_route_runtime_thread = threading.current_thread()
        self.assertTrue(App._runtime_route_input_owned(app))

    def test_shared_sender_blocks_a_monitors_duplicate_depart_while_route_worker_owns_device(self):
        app = self.app
        app.adb = Mock()
        app._auto_route_runtime_thread = object()
        self.assertFalse(App._send_automatic_input(app, 'tap', SERIAL, 525, 270))
        app.adb.tap.assert_not_called()
        app._auto_route_runtime_thread = threading.current_thread()
        self.assertTrue(App._send_automatic_input(app, 'tap', SERIAL, 525, 270))
        app.adb.tap.assert_called_once_with(SERIAL, 525, 270)
        app._auto_route_runtime_busy = False
        self.assertTrue(App._runtime_route_input_owned(app))

    def test_old_worker_cannot_dispatch_even_after_cancel_has_cleared_busy(self):
        app = self.app
        token = App._runtime_route_token(app, SERIAL)
        App._cancel_runtime_route_worker(app)
        self.assertFalse(app._auto_route_runtime_busy)
        with self.assertRaises(RouteOperationCancelled):
            App._runtime_route_tap(app, SERIAL, token, self.frame, 525, 270, 'old depart')
        app._auto_tap_base.assert_not_called()

    def test_team_page_cancels_route_before_waiting_for_lanly_decision(self):
        app = self.app
        token = App._runtime_route_token(app, SERIAL)
        app.cfg.data['monitor']['team_decision_source'] = 'lanly109'
        app.engine._lanly_team_plan = Mock(return_value={'action': 'pending', 'message': 'fixture inference'})
        App._auto_control(app, SERIAL, self.frame, {'state': 'team_setup'})
        self.assertFalse(app._auto_route_runtime_busy)
        with self.assertRaises(RouteOperationCancelled):
            App._runtime_route_guard(app, SERIAL, token)

    def test_fixed_direction_strategy_and_visible_confirmation_are_preserved_on_valid_current_worker(self):
        app = self.app
        app.engine.detect_move_target_confirm_popup.return_value = {'visible': True}
        app._normalize_route_direction = lambda direction: '中'
        app._route_direction_coord_key = lambda direction: 'route_next_center'
        app._configured_click_point = lambda key: (710, 200) if key == 'route_next_center' else (490, 307)
        app._test_select_next_route_from_centered_map = lambda *args, **kwargs: App._test_select_next_route_from_centered_map(app, *args, **kwargs)
        app._tap_move_target_confirm_without_validation = lambda *args, **kwargs: App._tap_move_target_confirm_without_validation(app, *args, **kwargs)
        App._runtime_verify_route_position_worker(app, SERIAL)
        self.assertEqual(app._auto_tap_base.call_count, 2)
        self.assertEqual([call.args[2:4] for call in app._auto_tap_base.call_args_list], [(710.0, 200.0), (490, 307)])
        self.assertEqual(app._auto_route_cycle_phase, 'selected_wait_leave')
        self.assertEqual(app._auto_route_last_verified['current_block_id'], 10101)
        self.assertFalse(app._auto_route_runtime_busy)

    def test_manual_route_test_cannot_take_over_an_existing_automatic_route_worker(self):
        app = self.app
        app.after = Mock()
        owner = App._runtime_route_token(app, SERIAL)['owner']
        App._test_auto_select_next_route_worker(app, SERIAL)
        app.capture.screenshot.assert_not_called()
        self.assertIs(app._auto_route_runtime_owner, owner)
        self.assertTrue(app._auto_route_runtime_busy)

    def test_wait_timeout_retains_last_backend_and_page_details(self):
        app = self.app
        token = App._runtime_route_token(app, SERIAL)
        app.capture.screenshot.return_value = self.frame, 'fixture backend'
        app.engine.detect_route_map_by_retreat.return_value = False, 'fixture non-map page'
        with patch('liming_maze_assistant.time.monotonic', side_effect=[0, 0, 2]), \
                self.assertRaisesRegex(RuntimeError, 'fixture backend.*fixture non-map page'):
            App._runtime_route_wait_screen(app, SERIAL, token, 'map', 1)


if __name__ == '__main__':
    unittest.main()
