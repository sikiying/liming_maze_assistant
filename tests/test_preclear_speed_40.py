"""Real preclear workers with virtual elapsed time and no device access."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

import liming_maze_assistant as assistant
from liming_maze_assistant import App


SERIAL = 'offline-preclear'
FRAME = np.full((469, 833, 3), 127, np.uint8)


class PreclearHarness:
    """Keep the real automatic-input gate and post-burst invalidations, without Tk."""
    _auto_team_preclear_interval_seconds = App._auto_team_preclear_interval_seconds
    _start_team_preclear_burst = App._start_team_preclear_burst
    _send_automatic_input = App._send_automatic_input
    _base_to_device = staticmethod(App._base_to_device)
    _invalidate_fast_reuse = App._invalidate_fast_reuse
    _reset_team_frame_stability = App._reset_team_frame_stability
    _reset_auto_action_guard = App._reset_auto_action_guard

    def __init__(self, *, fast=True, interval=.15, latency=.024, retry=False):
        self.cfg = SimpleNamespace(data={'monitor': {
            'fast_verified_actions': fast, 'team_preclear_click_interval_seconds': interval}})
        self._active_serial = SERIAL
        self._auto_input_lock = threading.RLock()
        self._recognition_pause_generation = 4
        self._team_decision_generation = 6
        self._auto_team_preclear_slow_retry = retry
        self._auto_pending_click = object()
        self._last_fast_result = object()
        self._team_grid_last_view = object()
        self._auto_guard_stable_count = 7
        self.stop_event = threading.Event()
        self.stop_event.wait = self.wait
        self.log = Mock()
        self.adb = Mock(spec=['tap'])
        self.adb.tap.side_effect = self.tap
        self.latency = latency
        self.now = 10.
        self.starts = []
        self.waits = []
        self.on_wait = None
        self.threads = []

    def tap(self, serial, x, y):
        self.starts.append(self.now)
        self.now += self.latency

    def wait(self, seconds):
        self.waits.append(seconds)
        self.now += seconds
        if self.on_wait:
            self.on_wait()
        return self.stop_event.is_set()

    def new_thread(self, *args, **kwargs):
        thread = threading.Thread(*args, **kwargs)
        self.threads.append(thread)
        return thread

    def start(self, count=5, slot=1):
        return self._start_team_preclear_burst(SERIAL, FRAME, 82, 390, count,
                                                'offline', start_slot=slot)


class PreclearSpeed40Tests(unittest.TestCase):
    def burst(self, app, count=5, slot=1, *, replaced=False, adb_failure=False):
        # Capture the real thread before it can finish and clear its own handle.
        # Keep the test runner's real clock and thread primitives untouched.
        clock = SimpleNamespace(monotonic=lambda: app.now, sleep=app.wait)
        workers = SimpleNamespace(Thread=app.new_thread, RLock=threading.RLock,
                                  current_thread=threading.current_thread)
        with patch.object(assistant, 'time', clock), patch.object(assistant, 'threading', workers):
            self.assertTrue(app.start(count, slot))
            app.threads[0].join(timeout=3)
            self.assertFalse(app.threads[0].is_alive())
        self.assertEqual(len(app.threads), 1)
        if not adb_failure:
            self.assertNotIn('失败', str(app.log.call_args_list))
        if not replaced:
            self.assertFalse(app._auto_team_preclear_burst_active)
            self.assertIsNone(app._auto_team_preclear_burst_thread)
            self.assertIsNone(app._auto_pending_click)
            self.assertIsNone(app._last_fast_result)
            self.assertIsNone(app._team_grid_last_view)
            self.assertEqual(app._auto_guard_stable_count, 0)
            self.assertAlmostEqual(app._auto_last_action_at, app.now)
        return app

    def assert_timing(self, app, step, sleep):
        self.assertEqual(len(app.starts), 5)
        for i, start in enumerate(app.starts):
            self.assertAlmostEqual(start, 10 + step * i)
        self.assertEqual(len(app.waits), 4 if sleep else 0)
        for actual in app.waits:
            self.assertAlmostEqual(actual, sleep)
        self.assertAlmostEqual(app.now, app.starts[-1] + app.latency)

    def test_interval_clamped_before_fast_halving_and_slow_retry(self):
        for raw, base in ((.15, .15), (.2, .2), (.1, .1), (-.2, .1), ('0.4', .2), (None, .15)):
            for fast, retry in ((True, False), (False, False), (True, True)):
                with self.subTest(interval=raw, fast=fast, retry=retry):
                    app = PreclearHarness(fast=fast, interval=raw, retry=retry)
                    expected = base / 2 if fast and not retry else base
                    self.assertAlmostEqual(app._auto_team_preclear_interval_seconds(), expected)
        app.cfg.data['monitor'].clear()
        app._auto_team_preclear_slow_retry = False
        self.assertAlmostEqual(app._auto_team_preclear_interval_seconds(), .075)

    def test_fast_click_starts_absorb_adb_latency_and_keep_left_to_right_order(self):
        for setting, desired in ((.15, .075), (.2, .1), (.1, .05)):
            with self.subTest(setting=setting):
                app = self.burst(PreclearHarness(interval=setting))
                self.assert_timing(app, desired, desired - app.latency)
                self.assertEqual(app.adb.tap.call_args_list,
                                 [call(SERIAL, x, 390) for x in (82, 177, 271, 366, 461)])

    def test_disabled_and_retry_sleep_the_full_interval_after_each_adb_return(self):
        for fast, retry in ((False, False), (True, True)):
            for setting in (.1, .15, .2):
                with self.subTest(fast=fast, retry=retry, setting=setting):
                    app = self.burst(PreclearHarness(fast=fast, retry=retry, interval=setting))
                    self.assert_timing(app, setting + app.latency, setting)

    def test_slow_adb_never_builds_a_backlog_or_sleeps_negative_time(self):
        app = self.burst(PreclearHarness(latency=.125), count=8)
        self.assert_timing(app, .125, 0.)

    def test_nonfirst_slot_and_no_extra_wait_after_last_tap(self):
        app = self.burst(PreclearHarness(), count=3, slot=3)
        self.assertEqual(app.adb.tap.call_args_list, [call(SERIAL, x, 390) for x in (271, 366, 461)])
        self.assertEqual(len(app.waits), 2)
        single = self.burst(PreclearHarness(), count=1, slot=4)
        single.adb.tap.assert_called_once_with(SERIAL, 366, 390)
        self.assertEqual(single.waits, [])

    def test_rejected_input_ends_burst_without_sending_any_adb(self):
        for attr, value in (('_monitor_transport_blocked', True), ('_active_serial', 'other'),
                            ('_team_source_change_pending', True), ('_auto_login_pending', {}),
                            ('_auto_end_dialog_input_blocked', True)):
            with self.subTest(attr=attr):
                app = PreclearHarness()
                setattr(app, attr, value)
                self.burst(app)
                app.adb.tap.assert_not_called()
                self.assertEqual(app.waits, [])

    def test_pause_and_resume_during_interval_invalidates_old_generation(self):
        app = PreclearHarness()

        def cycle():
            app._recognition_paused = True
            app._recognition_pause_generation += 1
            app._recognition_paused = False

        app.on_wait = cycle
        self.burst(app)
        app.adb.tap.assert_called_once_with(SERIAL, 82, 390)
        self.assertEqual(len(app.waits), 1)

    def test_stop_decision_change_or_rejection_prevents_the_next_click(self):
        for attr, value in (('_team_decision_generation', 7), ('_recognition_paused', True),
                            ('_team_source_change_pending', True), ('_active_serial', 'other'),
                            ('_monitor_transport_blocked', True), ('_auto_team_preclear_burst_active', False),
                            ('stop', True)):
            with self.subTest(attr=attr):
                app = PreclearHarness()
                app.on_wait = app.stop_event.set if attr == 'stop' else lambda: setattr(app, attr, value)
                self.burst(app)
                app.adb.tap.assert_called_once_with(SERIAL, 82, 390)
                self.assertEqual(len(app.waits), 1)

    def test_concurrent_start_rejected_and_replaced_worker_cannot_clear_new_state(self):
        app = PreclearHarness()
        starts = []
        replacement = object()
        pending = object()

        def replace():
            starts.append(app.start())
            app._auto_team_preclear_burst_thread = replacement
            app._auto_pending_click = pending

        app.on_wait = replace
        self.burst(app, replaced=True)
        self.assertEqual(starts, [False])
        app.adb.tap.assert_called_once_with(SERIAL, 82, 390)
        self.assertIs(app._auto_team_preclear_burst_thread, replacement)
        self.assertIs(app._auto_pending_click, pending)
        self.assertTrue(app._auto_team_preclear_burst_active)

    def test_adb_exception_releases_worker_and_invalidates_stale_observations(self):
        app = PreclearHarness()
        app.adb.tap.side_effect = RuntimeError('offline transport error')
        self.burst(app, adb_failure=True)
        app.adb.tap.assert_called_once_with(SERIAL, 82, 390)
        self.assertIn('offline transport error', str(app.log.call_args_list))


if __name__ == '__main__':
    unittest.main()
