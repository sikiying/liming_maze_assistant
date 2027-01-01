"""Transport outages must stop inputs, retry calmly, and discard stale notices."""
import queue
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

from liming_maze_assistant import App


class SimulatedEvent:
    """Advance the monitor clock at waits without sleeping or spawning threads."""
    def __init__(self, clock, limit):
        self.clock, self.limit = clock, limit
        self.stopped = False
        self.waits = []

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.waits.append(seconds)
        self.clock[0] += seconds
        if len(self.waits) >= self.limit:
            self.set()
        return self.stopped


class MonitorDeviceOfflineTests(unittest.TestCase):
    serial = '127.0.0.1:16384'

    def app(self, waits=1):
        clock = [0.0]
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        app = SimpleNamespace(
            _active_serial=self.serial, _recognition_paused=False,
            _recognition_pause_generation=0, _monitor_transport_blocked=False,
            _monitor_liming_main_seen=True, _auto_input_lock=threading.RLock(),
            stop_event=SimulatedEvent(clock, waits), ui_queue=queue.Queue(),
            capture=Mock(), adb=Mock(), engine=SimpleNamespace(),
            _ensure_monitor_startup_restart=Mock(return_value=(False, '')),
            _analyze_with_team_stability=Mock(return_value=({'state': 'team_setup'}, False)),
            _apply_auto_action_guard=lambda frame, result: result,
            _apply_auto_click_retry_guard=lambda frame, result: result,
            _auto_control=Mock(return_value=None),
        )
        app.capture.screenshot.return_value = (frame, 'ADB')
        app.adb.run.return_value = SimpleNamespace(returncode=0, stdout='device\n', stderr='')
        for name in ('_check_labyrinth_proxy_health', '_note_capture_geometry', '_queue_result',
                     '_queue_operation_status', '_queue_log_line', '_reset_team_frame_stability',
                     '_reset_auto_action_guard', '_update_recognition_pause_button_text', 'log'):
            setattr(app, name, Mock())
        for name in ('_recognition_frame_current', 'toggle_recognition_pause', '_send_automatic_input'):
            setattr(app, name, MethodType(getattr(App, name), app))
        app.clock = clock
        return app

    def run_monitor(self, app):
        with patch('liming_maze_assistant.time.monotonic', side_effect=lambda: app.clock[0]), \
                patch('liming_maze_assistant.time.perf_counter', side_effect=lambda: app.clock[0]):
            App._monitor_worker(app, self.serial, 250)

    def notices(self, app):
        return list(app.ui_queue.queue)

    def test_sustained_outage_probes_only_bound_device_and_merges_changing_errors(self):
        app = self.app(waits=13)
        app.capture.screenshot.side_effect = RuntimeError('error: device offline')
        reconnect_times = []

        def run(args, **kwargs):
            if args[-1] == 'reconnect':
                reconnect_times.append(app.clock[0])
                return SimpleNamespace(returncode=0, stdout='reconnecting', stderr='')
            return SimpleNamespace(returncode=1, stdout='', stderr=f'link unavailable {app.clock[0]}')

        app.adb.run.side_effect = run
        self.run_monitor(app)
        self.assertEqual(app.stop_event.waits[:5], [1, 1, 2, 4, 5])
        self.assertTrue(all(1 <= wait <= 5 for wait in app.stop_event.waits))
        self.assertEqual(app.capture.screenshot.call_count, 1, 'do not capture every frame while offline')
        self.assertTrue(app._monitor_transport_blocked)
        self.assertEqual(app._recognition_pause_generation, 1)
        self.assertEqual(len(self.notices(app)), 2, 'one initial notice and one after 30 seconds')
        self.assertTrue(all(item[0] == 'monitor_error' and item[2:] == (1, self.serial)
                            for item in self.notices(app)))
        self.assertGreater(len(reconnect_times), 1)
        self.assertTrue(all(b - a >= 10 for a, b in zip(reconnect_times, reconnect_times[1:])))
        self.assertTrue(all(c.args[0] in (['-s', self.serial, 'get-state'],
                                         ['-s', self.serial, 'reconnect'])
                            for c in app.adb.run.call_args_list))
        app._auto_control.assert_not_called()
        app._queue_result.assert_not_called()

    def test_recovery_requires_online_probe_and_fresh_capture_then_discards_old_action_proof(self):
        app = self.app(waits=2)
        frame = app.capture.screenshot.return_value[0]
        validation_frame = np.ones_like(frame)
        app.capture.screenshot.side_effect = [RuntimeError('error: device offline'),
                                            (validation_frame, 'MuMu IPC'), (frame, 'MuMu IPC')]
        app._home_nav_confirm_hits = app._startup_liming_confirm_hits = 2
        app._auto_pending_click = {'label': 'old click'}
        observations = []

        def analyze(*args, **kwargs):
            self.assertIs(args[0], frame, 'analyze the fresh page after recovery handlers')
            self.assertFalse(app._recognition_frame_current(0), 'pre-outage tokens stay invalid')
            observations.append((app._monitor_transport_blocked,
                                 app._reset_team_frame_stability.call_count,
                                 app._reset_auto_action_guard.call_count))
            return {'state': 'team_setup'}, False

        app._analyze_with_team_stability.side_effect = analyze
        self.run_monitor(app)
        self.assertEqual(app.stop_event.waits, [1, .25])
        self.assertEqual(observations, [(False, 1, 1)])
        self.assertEqual(app._home_nav_confirm_hits, 0)
        self.assertEqual(app._startup_liming_confirm_hits, 0)
        self.assertIsNone(app._auto_pending_click)
        self.assertIn(call(['-s', self.serial, 'get-state'], timeout=3), app.adb.run.call_args_list)
        app._queue_result.assert_called_once()
        self.assertIn('连接已恢复', app._queue_log_line.call_args.args[0])

    def test_recovery_unblocks_startup_actions_even_when_startup_waits_without_page_analysis(self):
        app = self.app(waits=2)
        frame = app.capture.screenshot.return_value[0]
        app.capture.screenshot.side_effect = [RuntimeError('error: device offline'), (frame, 'ADB')]
        startup_calls = []

        def startup(_):
            startup_calls.append(app._monitor_transport_blocked)
            return len(startup_calls) > 1, 'waiting for game restart'

        app._ensure_monitor_startup_restart.side_effect = startup
        self.run_monitor(app)
        self.assertEqual(startup_calls, [False, False])
        self.assertFalse(app._monitor_transport_blocked)
        app._reset_auto_action_guard.assert_called_once()
        app._analyze_with_team_stability.assert_not_called()

    def test_failed_fresh_capture_keeps_input_block_even_after_online_probe(self):
        app = self.app(waits=2)
        app.capture.screenshot.side_effect = RuntimeError('error: device offline')
        self.run_monitor(app)
        self.assertEqual(app.capture.screenshot.call_count, 2)
        self.assertTrue(app._monitor_transport_blocked)
        app._reset_auto_action_guard.assert_not_called()
        app._auto_control.assert_not_called()

    def test_tcp_reconnect_failure_falls_back_only_to_same_address(self):
        app = self.app()
        app.capture.screenshot.side_effect = RuntimeError('error: device offline')
        app.adb.run.return_value = SimpleNamespace(returncode=1, stdout='', stderr='unsupported')
        self.run_monitor(app)
        self.assertEqual(app.adb.run.call_args_list, [
            call(['-s', self.serial, 'reconnect'], timeout=2), call(['connect', self.serial], timeout=2)])

    def test_input_gate_rejects_both_tap_and_swipe_during_transport_outage(self):
        app = self.app()
        app._monitor_transport_blocked = True
        self.assertFalse(app._send_automatic_input('tap', self.serial, 1, 2))
        self.assertFalse(app._send_automatic_input('swipe', self.serial, 1, 2, 3, 4, 450))
        app.adb.tap.assert_not_called()
        app.adb.swipe.assert_not_called()
        app._monitor_transport_blocked = False
        self.assertTrue(app._send_automatic_input('tap', self.serial, 1, 2))
        app.adb.tap.assert_called_once_with(self.serial, 1, 2)

    def test_pause_during_failed_capture_suppresses_error_and_reconnect(self):
        app = self.app()

        def capture(_):
            app.toggle_recognition_pause()
            raise RuntimeError('error: device offline')

        app.capture.screenshot.side_effect = capture
        self.run_monitor(app)
        self.assertEqual(app.capture.screenshot.call_count, 1)
        self.assertEqual(self.notices(app), [])
        app.adb.run.assert_not_called()
        self.assertFalse(app._monitor_transport_blocked)

    def test_fast_pause_resume_cannot_publish_an_old_capture_failure(self):
        app = self.app()

        def capture(_):
            if app.capture.screenshot.call_count == 1:
                app.toggle_recognition_pause()
                app.toggle_recognition_pause()
            else:
                app.stop_event.set()
            raise RuntimeError('error: device offline')

        app.capture.screenshot.side_effect = capture
        self.run_monitor(app)
        self.assertEqual(app.capture.screenshot.call_count, 2)
        self.assertEqual(self.notices(app), [])
        app.adb.run.assert_not_called()

    def test_ordinary_analysis_failures_remain_visible_and_back_off_without_reconnect(self):
        app = self.app(waits=5)
        app._analyze_with_team_stability.side_effect = ValueError('invalid portrait data')
        self.run_monitor(app)
        self.assertEqual(app.stop_event.waits, [.5, 1, 2, 4, 5])
        self.assertEqual(self.notices(app), [('monitor_error', 'invalid portrait data', 0, self.serial)])
        self.assertFalse(app._monitor_transport_blocked)
        app.adb.run.assert_not_called()

    def test_successful_analysis_resets_error_backoff_and_allows_new_error_notice(self):
        app = self.app(waits=3)
        app._analyze_with_team_stability.side_effect = [ValueError('bad data'),
            ({'state': 'team_setup'}, False), ValueError('bad data')]
        self.run_monitor(app)
        self.assertEqual(app.stop_event.waits, [.5, .25, .5])
        self.assertEqual(len(self.notices(app)), 2)
        app._queue_result.assert_called_once()

    def test_poll_discards_notices_after_pause_resume_stop_or_device_switch(self):
        for invalidation in ('pause', 'resume', 'stop', 'device'):
            with self.subTest(invalidation=invalidation):
                app = self.app()
                app.ui_queue.put(('monitor_error', 'stale offline', 0, self.serial))
                if invalidation == 'pause':
                    app._recognition_paused = True
                elif invalidation == 'resume':
                    app._recognition_pause_generation += 2
                elif invalidation == 'stop':
                    app.stop_event.set()
                else:
                    app._active_serial = 'other-device'
                self.poll(app)
                app.log.assert_not_called()
                app.operation_label.config.assert_not_called()

    def test_poll_shows_current_error_and_keeps_manual_errors(self):
        app = self.app()
        app.ui_queue.put(('monitor_error', 'offline', 0, self.serial))
        app.ui_queue.put(('error', 'manual capture failed'))
        self.poll(app)
        self.assertEqual(app.log.call_args_list, [call('识别错误：offline'), call('识别错误：manual capture failed')])
        app.operation_label.config.assert_called_once_with(text='offline')

    def poll(self, app):
        app.operation_label = Mock()
        app.after = Mock()
        app.poll_queue = Mock()
        app._consume_pending_autopcr_route_ui = Mock()
        with patch.object(App, '_poll_shared_lanly_gpu'), patch.object(App, '_poll_device_refresh'), \
                patch.object(App, '_poll_automatic_login'):
            App.poll_queue(app)


if __name__ == '__main__':
    unittest.main()
