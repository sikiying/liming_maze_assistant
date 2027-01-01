"""Offline replay of the false shop exit before a Boss and a late floor fade."""
import json
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App
from tests import test_floor_transfer_42 as fixture


class FloorEntrySpeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.FloorTransferTests.setUpClass()

    def setUp(self):
        self.f = fixture.FloorTransferTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.h = self.f.h

    def test_stale_shop_dialog_does_not_spend_the_boss_movement_receipt(self):
        # 16:17:43 and 16:46:54 in V4.46.43. The move popup matched the
        # geometry of a shop exit and a single map came before the Boss.
        self.f.reset(end_type=8)
        h = self.h
        h.app._auto_route_cycle_phase = 'selected_wait_leave'
        h.app._auto_route_verify_needed = False
        h.app._auto_route_selected_confirmed_at = time.monotonic()
        h.engine.detect_shop_close_confirm = Mock(return_value={'visible': True})
        entry = h.engine.current_api_progress_context
        # Begin the provider's monotonic progress at the Boss, not the
        # post-fight entry the shared fixture uses to construct its route.
        h.provider = fixture.route.LabyrinthProgressProvider(file_path=h.provider.file_path)
        h.app._route_progress_provider = h.provider
        h.publish(10601, observed_at=entry['observedAt'] - 1, current_status_type=6)
        h.engine.current_api_progress_context = dict(entry, area=1, blockId=10601, column=6,
            observedAt=entry['observedAt'] - 1, statusType=6)
        h.control('shop_close_confirm')
        h.control('route_map')
        self.assertFalse(h.taps())
        self.assertEqual(h.app._auto_route_cycle_phase, 'selected_wait_leave')
        self.assertIs(h.app._auto_route_last_verified, self.f.previous)
        h.app._observe_battle_detail = Mock()
        h.control('boss', ready=False)
        h.control('battle_success', ready=False)
        h.control('reward_pending', ready=False)
        h.control('route_map', ready=False)
        h.control('role_joined_popup', ready=False)
        h.publish(20101, observed_at=entry['observedAt'], current_status_type=0)
        h.engine.current_api_progress_context = entry
        self.assertTrue(self.f.previous['battle_won'])
        self.f.assert_direct()

    def test_requested_shop_close_still_counts_as_a_node(self):
        h = self.h
        h.app._auto_route_cycle_phase = 'selected_wait_leave'
        h.app._auto_shop_close_pending = True
        h.control('shop_close_confirm', ready=False)
        self.assertEqual(h.app._auto_route_cycle_phase, 'outside_after_select')
        self.assertFalse(h.taps())

    def simulate_arrival(self, *, invalidate=False, never=False):
        h = self.h
        stamp = h.engine.current_api_progress_context['observedAt']
        self.age = 1.0
        self.now = 110.

        def wait(seconds):
            self.age += seconds
            self.now += seconds
            return False

        moving = h.extreme.copy()
        moving[180:670] = np.roll(moving[180:670], 80, axis=1)

        def capture(_):
            if self.age < 3.9:
                return np.zeros_like(h.extreme), 'fixture'
            if invalidate and self.age > 6.55:
                h.app._recognition_pause_generation = 1
            if (self.age < 7.0 or never) and h.app.capture.screenshot.call_count % 2:
                return moving.copy(), 'fixture'
            return h.extreme.copy(), 'fixture'

        h.app.stop_event.wait = wait
        h.app.capture.screenshot.side_effect = capture
        h.engine.detect_route_map_by_retreat.side_effect = lambda f: (bool(f.any()), 'map')
        with patch.object(time, 'time', side_effect=lambda: stamp + self.age), \
                patch.object(time, 'monotonic', side_effect=lambda: self.now):
            if invalidate or never:
                h.control()
                self.assertFalse(h.taps())
                self.assertLessEqual(h.app.capture.screenshot.call_count, 29)
                self.assertGreaterEqual(self.age, 6.55)
                self.assertLess(self.age, 9.5)
            else:
                self.f.assert_direct()
                self.assertGreaterEqual(self.age, 7.)

    def test_late_arrival_uses_new_floor_without_returning_to_main(self):
        self.simulate_arrival()

    def test_pause_during_extra_frames_cancels(self):
        self.simulate_arrival(invalidate=True)

    def test_continuously_moving_camera_still_has_a_deadline(self):
        self.simulate_arrival(never=True)

    def test_missing_receipt_waits_out_move_animation_before_regular_recenter(self):
        h = self.h
        h.app._auto_route_cycle_phase = 'need_verify'
        h.app._auto_route_last_verified = {}
        progress = h.engine.current_api_progress_context
        progress.update(fromMove=True, observedAt=time.time()-5)
        h.control()
        h.app._runtime_recenter_map_for_position_check.assert_not_called()
        self.assertEqual(h.app._auto_route_cycle_phase, 'need_verify')
        progress['observedAt'] = time.time()-8
        h.control()
        h.app._runtime_recenter_map_for_position_check.assert_called_once()
        self.assertFalse(h.taps())

    def test_desktop_sync_distinguishes_a_floor_move_from_a_resume(self):
        path = self.h.provider.file_path
        for endpoint in ('move', 'resume', 'battle_finish'):
            row = json.loads(path.read_text(encoding='utf-8'))
            row.update(source='内置代理 labyrinth/' + endpoint, observedAt=time.time())
            path.write_text(json.dumps(row), encoding='utf-8')
            App._sync_api_selection_context(self.h.app, fixture.route.SERIAL)
            self.assertIs(self.h.engine.current_api_progress_context['fromMove'], endpoint == 'move')

    def test_resume_other_cells_and_opt_out_keep_the_original_path(self):
        for cause in ('resume', 'row', 'off'):
            with self.subTest(cause=cause):
                self.f.reset()
                h = self.h
                h.app._auto_route_cycle_phase = 'need_verify'
                h.engine.current_api_progress_context.update(fromMove=cause != 'resume',
                    row=2 if cause == 'row' else 1, observedAt=time.time()-5)
                h.cfg.data['monitor']['fast_verified_actions'] = cause != 'off'
                h.control()
                h.app._runtime_recenter_map_for_position_check.assert_called_once()
                self.assertFalse(h.taps())
