import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from labyrinth_handoff import begin_handoff, confirm_handoff, handoff_path, opening_path, record_opening


ROUTE = "\n".join(f"区域{i}：1合流【起点】-2中【普通怪物】" for i in range(1, 6))
MAP = [{"block_id": 100 + i, "area": i, "column": 2, "row": 2,
        "block_type": 5, "quest_id": 9000 + i} for i in range(1, 6)]


def snapshot(enter_id=42, nodes=MAP):
    return SimpleNamespace(observed_at=201, enter_id=enter_id, current_block_id=101,
                           map_nodes=[SimpleNamespace(**node) for node in nodes])


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.progress = Path(self.temp.name) / "labyrinth_progress.json"

    def test_initial_map_retains_api_node_metadata_without_credentials(self):
        response = {"data": {"map_list": MAP, "block_id": 101, "sid": "must-not-save"}}
        opening = record_opening(self.progress, response, endpoint="/labyrinth/resume",
                                 request={"enter_id": 42, "viewer_id": "secret"}, observed_at=200)
        self.assertEqual(opening["enterId"], 42)
        self.assertEqual(opening["mapList"][0]["quest_id"], 9001)
        saved = opening_path(self.progress).read_text(encoding="utf-8")
        self.assertNotIn("must-not-save", saved)
        self.assertNotIn("viewer_id", saved)

    def test_old_map_and_wrong_enter_id_cannot_complete_handoff(self):
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", request={"enter_id": 42}, observed_at=100)
        begin_handoff(self.progress, ROUTE, expected_enter_id=42, started_at=200)
        progress = snapshot()
        self.assertFalse(confirm_handoff(self.progress, ROUTE, progress)[0])
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", request={"enter_id": 43}, observed_at=201)
        progress.enter_id = 43
        self.assertFalse(confirm_handoff(self.progress, ROUTE, progress)[0])

    def test_new_resume_map_confirms_handoff(self):
        begin_handoff(self.progress, ROUTE, expected_enter_id=42, started_at=200)
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", request={"enter_id": 42}, observed_at=201)
        progress = snapshot()
        self.assertTrue(confirm_handoff(self.progress, ROUTE, progress)[0])
        self.assertEqual(json.loads(handoff_path(self.progress).read_text(encoding="utf-8"))["state"], "active")

    def test_changed_route_is_rejected(self):
        begin_handoff(self.progress, ROUTE, started_at=200)
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", request={"enter_id": 42}, observed_at=201)
        progress = snapshot()
        self.assertFalse(confirm_handoff(self.progress, ROUTE + "extra", progress)[0])

    def test_route_with_spaces_uses_same_handoff_format_as_autopcr(self):
        spaced = "\n".join(f"区域 {i}：1合流【起点】" for i in range(1, 6))
        state = begin_handoff(self.progress, spaced, started_at=200)
        self.assertEqual(state["state"], "waiting_for_game_resume")

    def test_opaque_resume_request_uses_complete_map_signature(self):
        begin_handoff(self.progress, ROUTE, started_at=200)
        opening = record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                                 endpoint="/labyrinth/resume", observed_at=201)
        self.assertIsNone(opening["enterId"])
        nodes = [SimpleNamespace(**node) for node in MAP]
        progress = SimpleNamespace(observed_at=201, enter_id=None, current_block_id=101,
                                   map_nodes=nodes)
        self.assertTrue(confirm_handoff(self.progress, ROUTE, progress)[0])

    def test_opaque_resume_request_rejects_different_map(self):
        begin_handoff(self.progress, ROUTE, started_at=200)
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", observed_at=201)
        nodes = [SimpleNamespace(**node) for node in MAP]
        nodes[-1].block_id = 999
        progress = SimpleNamespace(observed_at=201, enter_id=None, current_block_id=101,
                                   map_nodes=nodes)
        self.assertFalse(confirm_handoff(self.progress, ROUTE, progress)[0])

    def test_active_handoff_rejects_new_run_and_route_change(self):
        begin_handoff(self.progress, ROUTE, started_at=200)
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", request={"enter_id": 42}, observed_at=201)
        self.assertTrue(confirm_handoff(self.progress, ROUTE, snapshot())[0])
        self.assertFalse(confirm_handoff(self.progress, ROUTE + " changed", snapshot())[0])
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", request={"enter_id": 43}, observed_at=202)
        self.assertFalse(confirm_handoff(self.progress, ROUTE, snapshot(43))[0])

    def test_same_coordinates_with_different_monsters_are_different_maps(self):
        begin_handoff(self.progress, ROUTE, started_at=200)
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", observed_at=201)
        self.assertTrue(confirm_handoff(self.progress, ROUTE, snapshot(None))[0])
        changed = [dict(node) for node in MAP]
        changed[-1]["quest_id"] = 9900
        record_opening(self.progress, {"data": {"map_list": changed, "block_id": 101}},
                       endpoint="/labyrinth/resume", observed_at=202)
        self.assertFalse(confirm_handoff(self.progress, ROUTE, snapshot(None, changed))[0])

    def test_active_handoff_allows_same_map_next_position(self):
        begin_handoff(self.progress, ROUTE, started_at=200)
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", request={"enter_id": 42}, observed_at=201)
        self.assertTrue(confirm_handoff(self.progress, ROUTE, snapshot())[0])
        current = snapshot()
        current.current_block_id = 102
        current.observed_at = 202
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 102}},
                       endpoint="/labyrinth/resume", request={"enter_id": 42}, observed_at=202)
        self.assertTrue(confirm_handoff(self.progress, ROUTE, current)[0])

    def test_corrupt_handoff_state_fails_without_crashing(self):
        handoff_path(self.progress).write_text("[]", encoding="utf-8")
        self.assertFalse(confirm_handoff(self.progress, ROUTE, snapshot())[0])

    def test_native_selected_map_must_match_game_map(self):
        begin_handoff(self.progress, ROUTE, expected_enter_id=42, expected_map_nodes=MAP, started_at=200)
        changed = [dict(n) for n in MAP]
        changed[-1]['quest_id'] = 9999
        record_opening(self.progress, {'data':{'map_list':changed}}, endpoint='/labyrinth/resume',
                       request={'enter_id':42}, observed_at=201)
        self.assertFalse(confirm_handoff(self.progress, ROUTE, None)[0])

    def test_native_fresh_map_allows_initial_selection_before_current_block(self):
        begin_handoff(self.progress, ROUTE, expected_enter_id=42, expected_map_nodes=MAP, started_at=200)
        record_opening(self.progress, {'data':{'map_list':MAP,'block_id':0}}, endpoint='/labyrinth/resume',
                       request={'enter_id':42}, observed_at=201)
        self.assertTrue(confirm_handoff(self.progress, ROUTE, None)[0])

    def test_native_map_still_rejects_explicit_wrong_enter_id(self):
        begin_handoff(self.progress, ROUTE, expected_enter_id=42, expected_map_nodes=MAP, started_at=200)
        record_opening(self.progress, {'data':{'map_list':MAP}}, endpoint='/labyrinth/resume',
                       request={'enter_id':43}, observed_at=201)
        self.assertFalse(confirm_handoff(self.progress, ROUTE, None)[0])

    def test_incomplete_map_does_not_replace_previous_map(self):
        record_opening(self.progress, {"data": {"map_list": MAP, "block_id": 101}},
                       endpoint="/labyrinth/resume", request={"enter_id": 42}, observed_at=201)
        previous = opening_path(self.progress).read_bytes()
        bad = [{**node, "block_id": 101} for node in MAP]
        self.assertIsNone(record_opening(self.progress, {"data": {"map_list": bad}},
                                         endpoint="/labyrinth/resume", request={"enter_id": 43}))
        self.assertEqual(opening_path(self.progress).read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
