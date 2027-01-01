"""Exercise the real route state machine with isolated API snapshots and map screenshots."""
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from labyrinth_progress import (LabyrinthMapNode, LabyrinthProgressProvider, LabyrinthProgressSnapshot,
                                ProgressUnavailable, write_progress_snapshot)
from labyrinth_route_return import linked_route_block
from liming_maze_assistant import (App, ConfigManager, DecisionEngine, RouteOperationCancelled,
                                   cv_imread_unicode, normalize_frame, parse_route_plan)


SERIAL = "route-replay"


def fixture(filename):
    return cv_imread_unicode(str(Path(__file__).parent / "fixtures" / filename), cv2.IMREAD_COLOR)


class RouteReturnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.middle = fixture("route_map_return_event_role.png")
        cls.right = fixture("route_map_10202.png")
        cls.extreme = fixture("route_map_false_battle_lock_20261113.png")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.reset_replay()

    def reset_replay(self):
        self.provider = LabyrinthProgressProvider(file_path=self.directory / "progress.json")
        self.nodes = (
            LabyrinthMapNode(91, 1, 1, 1, 1, next_block_id_list=(2, 73)),
            LabyrinthMapNode(2, 1, 2, 1, 2, next_block_id_list=(16, 35)),
            LabyrinthMapNode(73, 1, 2, 2, 2, next_block_id_list=(35, 11)),
            LabyrinthMapNode(16, 1, 3, 1, 5, next_block_id_list=(8,)),
            LabyrinthMapNode(35, 1, 3, 2, 4, next_block_id_list=(8,)),
            LabyrinthMapNode(11, 1, 3, 3, 5, next_block_id_list=(8,)),
            LabyrinthMapNode(8, 1, 4, 1, 6),
        )
        self.cfg = SimpleNamespace(data={
            "route_plan": {"text": "区域1：1合流【起点】-2上【普通怪物】-3中【角色】-4合流【遗物】"},
            "monitor": {"team_decision_source": "native", "click_points": {
                "route_return_target_middle": {"x": 421, "y": 248},
                "route_target_middle": {"x": 643, "y": 250},
            }},
        })
        self.engine = SimpleNamespace(
            route_plan=lambda: parse_route_plan(self.cfg.data["route_plan"]["text"]),
            _route_step_index=DecisionEngine._route_step_index,
            detect_route_map_by_retreat=Mock(return_value=(True, "map")),
            detect_region_from_top=lambda *_: 1, reset_shop_session=Mock(),
            set_route_player_step=Mock(), set_route_step_number=Mock(),
            detect_move_target_confirm_popup=Mock(return_value={"visible": True}),
            route_current_target=lambda: {"type": "普通怪物"},
            waiting_for_role_join_popup=False, current_api_shop_state=None,
        )
        self.app = app = SimpleNamespace(
            cfg=self.cfg, engine=self.engine, stop_event=threading.Event(),
            _active_serial=SERIAL, _auto_input_lock=threading.RLock(),
            _auto_route_cycle_phase="need_verify", _auto_route_verify_needed=True,
            _auto_tap_base=Mock(return_value=True), _auto_ready=lambda: True,
            _handle_autopcr_recovery=lambda *_: (False, None), _auto_click_retry_seconds=lambda: .5,
            _queue_operation_status=Mock(), log=Mock(), _stop_final_boss_result_next_spam=Mock(),
            _runtime_recenter_map_for_position_check=Mock(return_value=(self.right, "centered")),
            _get_route_progress_provider=lambda _: self.provider, capture=SimpleNamespace(screenshot=Mock()),
            _route_direction_coord_key=App._route_direction_coord_key,
            _normalize_route_direction=App._normalize_route_direction,
        )
        app.stop_event.wait = Mock(return_value=False)
        for name in ("_configured_click_point", "_runtime_verify_route_position_worker",
                     "_check_final_shop_score", "_test_select_next_route_from_centered_map",
                     "_tap_move_target_confirm_without_validation"):
            setattr(app, name, MethodType(getattr(App, name), app))
        self.frame = self.middle
        app.capture.screenshot.return_value = (self.frame, "fixture")

    def publish(self, block_id, **changes):
        node = next(n for n in self.nodes if n.block_id == block_id)
        snapshot = LabyrinthProgressSnapshot(block_id, 41, node.area, node.column, node.row,
                                              time.time(), "fixture", self.nodes)
        write_progress_snapshot(self.provider.file_path, replace(snapshot, **changes))

    def control(self, state="route_map", ready=True):
        result = dict(state=state, auto_wait_ready=ready, auto_state_confirmed=ready,
                      auto_page_stable=False, auto_click_retry_ready=True)
        with patch("liming_maze_assistant.threading.Thread") as thread:
            App._auto_control(self.app, SERIAL, self.frame, result)
            if thread.called:
                call = thread.call_args.kwargs
                call["target"](*call["args"], **call["kwargs"])

    def taps(self):
        return [call.args[2:4] for call in self.app._auto_tap_base.call_args_list]

    def battle(self):
        self.publish(91)
        self.control()
        self.assertEqual(self.taps(), [(647, 126), (490, 307)])
        self.app._runtime_recenter_map_for_position_check.assert_called_once()
        self.assertEqual(self.app._auto_route_last_verified["next_block_id"], 73)
        self.app._auto_tap_base.reset_mock()
        self.app._runtime_recenter_map_for_position_check.reset_mock()
        self.engine.set_route_step_number.reset_mock()
        self.control("battle_success", ready=False)
        self.control("reward_pending", ready=False)
        self.control(ready=False)
        self.assertEqual(self.app._auto_route_cycle_phase, "verify_return")
        self.control("role_joined_popup", ready=False)
        self.assertFalse(self.taps())
        self.publish(73, current_status_type=1)

    def test_battle_then_reward_then_rightmost_merge_skips_both_round_trips(self):
        self.battle()
        self.control()
        self.assertEqual(self.taps(), [(421, 248), (490, 307)])
        self.assertEqual(self.app._auto_route_last_verified["next_block_id"], 35)
        self.assertEqual(self.app._auto_route_cycle_phase, "selected_wait_leave")
        self.control()
        self.assertEqual(len(self.taps()), 2)
        self.control("role_joined_popup", ready=False)
        self.publish(35)
        self.app.capture.screenshot.return_value = self.right, "fixture"
        self.control()
        self.assertEqual(self.taps()[2:], [(643, 250), (490, 307)])
        self.assertEqual(self.app._auto_route_last_verified["next_block_id"], 8)
        self.app._runtime_recenter_map_for_position_check.assert_not_called()

    def test_preview_or_loss_without_victory_cannot_direct_select(self):
        for state in ("reward_pending", "battle_failure", "battle_success"):
            with self.subTest(state=state):
                self.reset_replay()
                self.publish(91)
                self.control()
                self.app._runtime_recenter_map_for_position_check.reset_mock()
                self.control(state, ready=False)
                self.publish(73, current_status_type=5)
                self.control()
                self.assertEqual(self.app._runtime_recenter_map_for_position_check.called,
                                 state != "battle_success")

    def test_final_merge_can_also_be_in_middle_column(self):
        self.battle()
        self.control()
        self.control("item_reward_popup", ready=False)
        self.publish(35)
        self.control()
        self.assertEqual(self.taps()[2:], [(421, 248), (490, 307)])
        self.app._runtime_recenter_map_for_position_check.assert_not_called()
        self.control("item_reward_popup", ready=False)
        self.publish(8)
        self.control()
        self.assertEqual(self.app._auto_route_cycle_phase, "hold_main")
        self.assertEqual(len(self.taps()), 4)

    def test_missing_popup_never_confirms_or_advances_and_next_attempt_recenters(self):
        self.battle()
        self.engine.detect_move_target_confirm_popup.return_value = {"visible": False}
        self.control()
        self.assertEqual(self.taps(), [(421, 248)])
        self.engine.set_route_step_number.assert_not_called()
        self.assertEqual(self.app._auto_route_cycle_phase, "need_verify")
        self.engine.detect_move_target_confirm_popup.return_value = {"visible": True}
        self.publish(73)
        self.control()
        self.app._runtime_recenter_map_for_position_check.assert_called_once()
        self.assertEqual(self.taps()[1:], [(643, 250), (490, 307)])

    def test_changed_map_between_captures_never_clicks_either_column(self):
        self.battle()
        self.app.capture.screenshot.side_effect = [(self.middle, "first"), (self.right, "second")]
        self.control()
        self.assertFalse(self.taps())
        self.assertEqual(self.app._auto_route_cycle_phase, "need_verify")

    def test_changed_progress_before_tap_blocks_fast_input(self):
        self.battle()
        def change_after_read():
            snapshot = original()
            self.publish(35)
            return snapshot
        original = self.provider.read
        with patch.object(self.provider, "read", side_effect=change_after_read):
            self.control()
        self.assertFalse(self.taps())

    def test_expired_second_read_does_not_wait_for_resume_without_reentering(self):
        self.battle()
        with patch.object(self.provider, "read", side_effect=[
                self.provider.read(), ProgressUnavailable("接口进度已过期")]):
            self.control()
        self.assertEqual(self.app._auto_route_cycle_phase, "need_verify")
        self.assertFalse(self.taps())
        self.publish(73)
        self.control()
        self.app._runtime_recenter_map_for_position_check.assert_called_once()

    def test_end_dialog_is_never_confirmed_as_a_move(self):
        cfg = ConfigManager(self.directory / "liming_maze_config.json")
        cfg.data["monitor"]["use_ocr"] = False
        self.app.engine = DecisionEngine(cfg)
        token = App._runtime_route_token(self.app, SERIAL)
        for name in ("refund_map", "retreat", "reward_exit_map", "ticket"):
            with self.subTest(dialog=name):
                self.app.capture.screenshot.return_value = fixture(f"battle_end_{name}.png"), "popup"
                with self.assertRaisesRegex(RouteOperationCancelled, "结束确认"):
                    self.app._tap_move_target_confirm_without_validation(SERIAL, _route_token=token)
        self.assertFalse(self.taps())

    def test_unverified_return_uses_original_recenter(self):
        for case in ("stale", "different_run", "different_map", "wrong_row", "pause",
                     "missing", "dark", "changed_route", "main"):
            with self.subTest(case=case):
                self.battle()
                if case == "stale":
                    self.publish(73, observed_at=time.time() - 60)
                elif case == "different_run":
                    self.publish(73, enter_id=42)
                elif case == "different_map":
                    self.publish(73, map_nodes=(*self.nodes[:-1], replace(self.nodes[-1], block_type=7)))
                elif case == "wrong_row":
                    self.publish(2)
                elif case == "pause":
                    self.app._recognition_pause_generation = 2
                elif case == "missing":
                    self.provider.file_path.unlink()
                elif case == "dark":
                    self.app.capture.screenshot.return_value = np.zeros_like(self.middle), "dark"
                elif case == "changed_route":
                    self.cfg.data["route_plan"]["text"] += " "
                elif case == "main":
                    self.control("liming_main", ready=False)
                def recenter(*_, **kw):
                    self.publish(73)
                    return self.right, "centered"
                self.app._runtime_recenter_map_for_position_check.side_effect = recenter
                self.control()
                self.app._runtime_recenter_map_for_position_check.assert_called_once()
                self.assertEqual(self.taps(), [(643, 250), (490, 307)])
                self.reset_replay()

    def test_refresh_shop_or_lanly_inputs_only_if_needed(self):
        for kind in (2, 7):
            for complete in (True, False):
                with self.subTest(kind=kind, complete=complete):
                    self.reset_replay()
                    self.nodes = tuple(replace(n, block_type=kind) if n.block_id == 35 else n for n in self.nodes)
                    self.cfg.data["monitor"]["team_decision_source"] = "lanly109"
                    self.engine.current_api_team_roster = dict(complete=True, enterId=41,
                        decisionContext=dict(relicsComplete=complete, goldObserved=complete))
                    self.battle()
                    self.control()
                    self.assertEqual(self.app._runtime_recenter_map_for_position_check.called, not complete)
                    self.assertEqual(self.taps()[0], (421, 248) if complete else (643, 250))

    def test_final_shop_requires_new_inventory_before_boss(self):
        self.nodes = (LabyrinthMapNode(91, 5, 1, 1, 1, next_block_id_list=(73,)),
                      LabyrinthMapNode(73, 5, 2, 1, 7, next_block_id_list=(8,)),
                      LabyrinthMapNode(8, 5, 3, 1, 8))
        self.cfg.data["route_plan"]["text"] = "区域5：1合流【起点】-2合流【商店】-3合流【Boss】"
        self.cfg.data["monitor"].update(target_score_enabled=True, target_score=50000)
        self.publish(91)
        self.control()
        self.app._auto_tap_base.reset_mock()
        self.control("shop", ready=False)
        self.publish(73, current_status_type=0)
        self.control()
        self.assertEqual(self.app._runtime_recenter_map_for_position_check.call_count, 2)
        self.assertFalse(self.taps())
        self.assertEqual(self.app._auto_route_cycle_phase, "hold_main")

    def test_only_reachable_api_rows_are_eligible(self):
        self.publish(73)
        current = self.provider.read()
        self.assertEqual(linked_route_block(current, 3, "上").block_id, 11)
        self.assertEqual(linked_route_block(current, 3, "中").block_id, 35)
        self.assertIsNone(linked_route_block(current, 3, "下"))
        self.assertIsNone(linked_route_block(current, 4, "中"))

    def test_actual_light_edges_distinguish_columns_and_exclude_inactive_row(self):
        for frame in (self.middle, self.extreme, self.right):
            for image in (frame, cv2.resize(frame, (1280, 720))):
                if frame is self.right:
                    expected = [("right", (647, 126)), ("right", (643, 250)), ("right", (647, 370))]
                else:
                    expected = [("middle", (416, 126)), ("middle", (421, 248)), None]
                self.assertEqual([App._route_return_point(self.app, image, d) for d in "上中下"], expected)
        both = normalize_frame(self.middle)
        both[:, 550:] = normalize_frame(self.right)[:, 550:]
        self.assertIsNone(App._route_return_point(self.app, both, "上"))
        self.assertIsNone(App._route_return_point(self.app, np.zeros_like(both), "中"))

    def test_down_uses_its_own_calibration_when_lower_platform_is_lit(self):
        # Replay the three lit platforms from the right-hand sample one column to the left.
        image = normalize_frame(self.right)
        shifted = np.zeros_like(image)
        shifted[:, :-228] = image[:, 228:]
        self.cfg.data["monitor"]["click_points"]["route_return_target_down"] = {"x": 413, "y": 357}
        self.assertEqual(App._route_return_point(self.app, shifted, "下"), ("middle", (413, 357)))


if __name__ == "__main__":
    unittest.main()
