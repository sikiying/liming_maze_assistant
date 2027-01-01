"""Real invitation frames with a simulated capture backend and no device IO."""
import threading
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App, normalize_name
from tests import test_role_selection_counter as grid


class InitialSpeed40Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        grid.OpeningWithoutOcrTests.setUpClass()
        cls.addClassCleanup(grid.OpeningWithoutOcrTests.doClassCleanups)

    def setUp(self):
        self.case = case = grid.OpeningWithoutOcrTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.a = a = case.app
        self.e = case.engine
        self.e.cfg.data['monitor']['fast_verified_actions'] = True
        self.names = list(map(normalize_name, case.targets))
        self.clock = 100.
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.clock))
        self.taps = []
        self.queue = [1,1,2,2]
        self.a._active_serial = 'mock-device'
        self.a._recognition_pause_generation = 1
        self.a._auto_input_lock = threading.RLock()
        self.a._auto_click_retry_seconds = lambda: 5.
        self.a._auto_tap_base.side_effect = self.tap
        self.a.capture = Mock()
        self.a.capture.screenshot.side_effect = self.capture
        self.enterContext(patch.object(a.stop_event, 'wait', side_effect=self.wait))

    def wait(self, seconds):
        self.clock += seconds
        return self.a.stop_event.is_set()

    def capture(self, serial):
        self.assertEqual(serial, 'mock-device')
        self.clock += .008
        n = self.queue.pop(0)
        return (self.case.frames[n].copy() if isinstance(n,int) else n), 'offline'

    def tap(self, serial, frame, x, y, label):
        self.taps.append((self.clock, x, y, label))
        self.clock += .014
        return True

    def tick(self, n=0):
        self.clock += .25
        return self.case.step(self.case.frames[n].copy())

    def begin(self):
        self.tick()
        self.a._auto_tap_base.assert_not_called()
        return self.tick()

    def test_two_fresh_counters_per_tap_and_invite_only_after_full(self):
        self.begin()
        self.assertEqual(len(self.taps), 3)
        self.assertEqual(self.a.capture.screenshot.call_count, 4)
        for (at,x,y,label), expected, cx in zip(self.taps, self.names, [370,462,645]):
            self.assertIn(expected, label)
            self.assertLessEqual(abs(x-cx), 5)
            self.assertLessEqual(abs(y-256), 5)
        self.assertLess(self.taps[2][0] - self.taps[0][0], .25)
        session = self.a._auto_role_grid_session
        self.assertEqual(session['selected'], set(self.names[:2]))
        self.assertEqual(session['pending']['name'], self.names[2])
        self.assertEqual(session['submit_count'], 0)
        App._reset_auto_action_guard(self.a)
        self.a._auto_pending_click = dict(state='initial_role_select', at=self.clock,
                                          sig=self.a._auto_guard_signature(self.case.frames[3]))
        self.tick(3)
        self.assertEqual(len(self.taps), 3)
        self.tick(3)
        self.assertEqual(len(self.taps), 4)
        self.assertIn('去邀请', self.taps[-1][-1])
        self.assertEqual(session['selected'], set(self.names))

    def test_no_increment_no_second_tap_or_early_commit(self):
        self.queue = [0]*5
        self.begin()
        self.assertEqual(len(self.taps), 1)
        self.assertEqual(self.a._auto_role_grid_session['selected'], set())
        self.assertEqual(self.a.capture.screenshot.call_count, 5)
        self.assertEqual(self.a._auto_role_grid_session['pending']['name'], self.names[0])

    def test_only_second_tap_pending_when_third_would_be_premature(self):
        self.queue = [1,1] + [1]*5
        self.begin()
        session = self.a._auto_role_grid_session
        self.assertEqual(len(self.taps), 2)
        self.assertEqual(session['selected'], {self.names[0]})
        self.assertEqual(session['pending']['name'], self.names[1])
        self.assertEqual(session['pending']['before'], 1)
        self.assertFalse(session['halt'])

    def test_only_new_captures_count(self):
        frame = self.case.frames[1].copy()
        self.queue = [frame, frame, 2, 2]
        self.begin()
        self.assertEqual(len(self.taps), 1)

    def test_position_changed_no_tap(self):
        frame = self.case.frames[1].copy()
        frame[215:295,422:502] = frame[215:295,515:595]
        self.queue = [1,frame,2,2]
        self.begin()
        self.assertEqual(len(self.taps), 1)
        self.assertEqual(self.a._auto_role_grid_session['selected'], set())

    def test_unexpected_counter_cannot_submit(self):
        self.queue = [3,3]
        self.begin()
        self.assertEqual(len(self.taps), 1)
        self.assertEqual(self.a._auto_role_grid_session['submit_count'], 0)

    def test_pause_resume_during_capture_discards_previous_permission(self):
        def pause(serial):
            self.a._recognition_pause_generation += 2
            return self.capture(serial)
        self.a.capture.screenshot.side_effect = pause
        self.begin()
        self.assertEqual(len(self.taps), 1)
        self.assertEqual(self.a.capture.screenshot.call_count, 1)

    def test_replaced_offer_stops_without_using_old_points(self):
        def replace(serial):
            self.e.current_api_choice_selection['candidateUnits'].reverse()
            return self.capture(serial)
        self.a.capture.screenshot.side_effect = replace
        self.begin()
        self.assertEqual(len(self.taps), 1)
        self.assertEqual(self.a.capture.screenshot.call_count, 1)

    def test_no_fast_mode_no_extra_capture(self):
        self.e.cfg.data['monitor']['fast_verified_actions'] = False
        for _ in range(9):
            self.tick()
            if self.taps:
                break
        self.assertEqual(len(self.taps), 1)
        self.a.capture.screenshot.assert_not_called()

    def test_capture_failure_keeps_single_outstanding_action(self):
        self.a.capture.screenshot.side_effect = OSError('offline')
        self.begin()
        self.assertEqual(len(self.taps), 1)
        self.assertEqual(self.a._auto_role_grid_session['pending']['attempts'], 1)

    def test_rejected_send_never_creates_new_pending_selection(self):
        self.a._auto_tap_base.side_effect = [True, False]
        self.begin()
        self.assertEqual(self.a._auto_tap_base.call_count, 2)
        self.assertEqual(self.a._auto_role_grid_session['pending']['name'], self.names[0])
