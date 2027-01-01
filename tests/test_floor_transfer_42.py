"""Replay a floor transfer without an emulator, a live proxy, or input."""
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from labyrinth_progress import LabyrinthMapNode
from labyrinth_score import score_run_key
from liming_maze_assistant import RouteOperationCancelled
from tests import test_route_return as route


class FloorTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        route.RouteReturnTests.setUpClass()

    def setUp(self):
        self.h = route.RouteReturnTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.reset()

    def reset(self, *, end_type=6, next_type=4, broken=False):
        h = self.h
        h.reset_replay()
        h.cfg.device_serial = route.SERIAL
        h.cfg.data["route_plan"]["text"] = (
            "区域1：1合流【起点】-2上【普通怪物】-3中【角色】-4中【角色】-5中【角色】-6合流【遗物】\n"
            "区域2：1合流【起点】-2中【角色】")
        h.nodes = (
            LabyrinthMapNode(10501, 1, 5, 1, 4, next_block_id_list=(10601,)),
            LabyrinthMapNode(10601, 1, 6, 1, end_type, next_block_id_list=() if broken else (20101,)),
            LabyrinthMapNode(20101, 2, 1, 1, 1, next_block_id_list=(20201,)),
            LabyrinthMapNode(20201, 2, 2, 1, next_type),
        )
        h.publish(20101, observed_at=time.time()-4, current_status_type=0)
        progress = h.provider.read()
        h.engine.current_api_progress_context = dict(enterId=41, area=2, column=1, row=1,
            blockId=20101, statusType=0, observedAt=progress.observed_at, maxAgeSeconds=30)
        h.engine.detect_region_from_top = lambda *_: 2
        h.engine.find_route_retreat_button = lambda _: ((588, 422), .88, "map")
        h.engine._route_map_footer_confirmation = lambda *_: (True, "both")
        h.engine.detect_shop_purchase_confirm = Mock(return_value={})
        h.engine.detect_move_target_confirm_popup.side_effect = lambda *_: {"visible": bool(h.taps())}
        h.app._auto_route_cycle_phase = "verify_return"
        h.app._route_progress_provider = h.provider
        h.app._auto_route_last_verified = self.previous = dict(
            current_block_id=10501, enter_id=41, region=1, current_no=5, next_no=6, next_block_id=10601,
            selected=True, move_started_at=progress.observed_at-10, run_key=score_run_key(route.SERIAL, progress),
            pause_generation=0, route_text=h.cfg.data["route_plan"]["text"])
        h.app._runtime_recenter_map_for_position_check.side_effect = RouteOperationCancelled("fallback")
        h.app.capture.screenshot.side_effect = lambda _: (h.extreme.copy(), "fixture")

    def assert_direct(self):
        h = self.h
        h.control()
        self.assertEqual(h.taps(), [(421, 248), (490, 307)], h.app.log.call_args_list)
        h.app._runtime_recenter_map_for_position_check.assert_not_called()
        self.assertEqual(h.app._auto_route_last_verified["next_block_id"], 20201)
        self.assertEqual(h.app._auto_route_cycle_phase, "selected_wait_leave")

    def test_blackout_and_camera_motion_keep_move_proof_until_stable(self):
        h = self.h
        moving = h.extreme.copy()
        moving[180:670] = np.roll(moving[180:670], 68, axis=1)
        frames = [np.zeros_like(h.extreme), moving]
        h.engine.detect_route_map_by_retreat.side_effect = lambda f: (bool(f.any()), "map")
        h.app.capture.screenshot.side_effect = lambda _: (frames.pop(0) if frames else h.extreme.copy(), "fixture")
        self.assert_direct()
        self.assertGreaterEqual(h.app.capture.screenshot.call_count, 6)

    def test_new_api_can_precede_fade_out_of_old_map(self):
        h = self.h
        start = h.engine.current_api_progress_context["observedAt"]
        self.now = start + .1

        def wait(delay):
            self.now += delay
            return False

        def capture(_):
            age = self.now - start
            if age < 1:
                return h.right.copy(), "fixture"
            if age < 3.5:
                return np.zeros_like(h.extreme), "fixture"
            return h.extreme.copy(), "fixture"

        h.app.stop_event.wait = wait
        h.app.capture.screenshot.side_effect = capture
        h.engine.detect_route_map_by_retreat.side_effect = lambda f: (bool(f.any()), "map")
        with patch.object(time, "time", side_effect=lambda: self.now):
            self.assert_direct()

    def test_shop_and_victorious_boss_can_cross(self):
        for kind in (7, 8):
            with self.subTest(kind=kind):
                self.reset(end_type=kind)
                if kind == 8:
                    self.previous["battle_won"] = True
                self.assert_direct()

    def test_unknown_identity_or_unverified_edge_uses_normal_recenter(self):
        for reason in ("edge", "run", "origin", "terminal", "lost", "unwon", "enter", "stale",
                       "route", "status", "disabled", "gold", "timestamp"):
            with self.subTest(reason=reason):
                self.reset(end_type=8 if reason == "unwon" else 6,
                           next_type=7 if reason == "gold" else 4, broken=reason == "edge")
                h = self.h
                mutations = {"run": ("run_key", None), "origin": ("current_block_id", 999),
                             "terminal": ("next_no", 5), "lost": ("battle_won", False),
                             "enter": ("enter_id", 42), "route": ("route_text", ""),
                             "stale": ("move_started_at", time.time()+5)}
                if reason in mutations:
                    field, value = mutations[reason]
                    self.previous[field] = value
                if reason == "status":
                    h.engine.current_api_progress_context["statusType"] = 5
                if reason == "disabled":
                    h.cfg.data["monitor"]["fast_verified_actions"] = False
                if reason == "timestamp":
                    h.engine.current_api_progress_context["observedAt"] -= 1
                h.control()
                h.app._runtime_recenter_map_for_position_check.assert_called_once()
                self.assertFalse(h.taps())

    def test_never_click_on_stale_frame_wrong_floor_or_modal(self):
        for reason in ("frame", "region", "dialog", "dark", "popup", "motion"):
            with self.subTest(reason=reason):
                self.reset()
                h = self.h
                if reason == "frame":
                    h.app.capture.screenshot.side_effect = lambda _: (h.extreme, "fixture")
                if reason == "region":
                    h.engine.detect_region_from_top = lambda *_: 1
                if reason == "dialog":
                    h.engine.detect_shop_purchase_confirm.return_value = {"centered_dialog_present": True}
                if reason == "popup":
                    h.engine.detect_move_target_confirm_popup.side_effect = lambda *_: {"visible": True}
                if reason == "dark":
                    h.engine.detect_route_map_by_retreat.return_value = (False, "black")
                if reason == "motion":
                    h.app.capture.screenshot.side_effect = lambda _: (
                        (h.middle if h.app.capture.screenshot.call_count % 2 else h.extreme).copy(), "fixture")
                h.control()
                self.assertFalse(h.taps())
                h.app._runtime_recenter_map_for_position_check.assert_not_called()
                self.assertLessEqual(h.app.capture.screenshot.call_count, 29)

    def test_invalidation_while_waiting_or_on_last_capture_cancels(self):
        for reason in ("pause", "shop", "route", "serial", "backend", "progress", "modal", "last_input",
                       "final_input", "moving"):
            with self.subTest(reason=reason):
                self.reset()
                h = self.h

                def capture(_):
                    if h.app.capture.screenshot.call_count == (2 if reason == "last_input" else 3):
                        if reason == "pause":
                            h.app._recognition_pause_generation = 1
                        if reason == "shop":
                            h.engine.current_api_shop_state = {"active": True}
                        if reason == "route":
                            h.cfg.data["route_plan"]["text"] += " "
                        if reason == "serial":
                            h.app._active_serial = "other"
                        if reason == "backend":
                            return h.extreme.copy(), "other"
                        if reason == "progress":
                            h.publish(20201, current_status_type=0)
                        if reason == "modal":
                            h.engine.detect_shop_purchase_confirm.return_value = {"visible": True}
                        if reason == "moving":
                            return h.middle.copy(), "fixture"
                        if reason in ("last_input", "final_input"):
                            h.app._last_stall_input = object()
                    return h.extreme.copy(), "fixture"

                h.app.capture.screenshot.side_effect = capture
                h.control()
                self.assertFalse(h.taps())
                h.app._runtime_recenter_map_for_position_check.assert_not_called()
