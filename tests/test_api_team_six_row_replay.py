"""Six physical rows from a 40-owned + 2/3-marked API roster.

The real formation analyzer and controller consume public unit IDs, precise
portrait geometry and translated pixel viewports. Recognition and ADB are
mocked; this is an offline replay, not a recording from the user's device.
"""
import copy
import json
import math
from pathlib import Path
from types import MethodType
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App, RoleMatch, normalize_name
import tests.test_api_team_roster as base
import tests.test_boss_team_tabs as tab_harness


class SixRowReplay:
    viewport = (100, 325)
    pitch = 96

    def __init__(self, test, *, total=43, scrollbar="missing", ignore_early_drag=False, boss=False):
        self.test = test
        self.boss = boss
        self.viewport = (156 if boss else 100, 325)
        self.first_center = 200 if boss else 150
        self.max_offset = self.first_center + 5 * self.pitch + 41 - self.viewport[1]
        self.h = base.ApiFormationTests()
        test.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.app, self.engine, self.cfg = self.h.app, self.h.engine, self.h.cfg
        source = json.loads((Path(__file__).resolve().parents[1] / "config/role_weights.json")
                            .read_text(encoding="utf-8"))["roles"]
        self.roles = copy.deepcopy(source[:43])
        # Keep the actually reported conflict available as a non-target owned
        # character, so coverage progress cannot hide a genuine identity veto.
        santa = next(role for role in source if normalize_name(role["name"]) == "咲恋(圣诞节)")
        self.roles[25] = copy.deepcopy(santa)
        self.marked_ids = {self.roles[index]["db_unit_id"] for index in (5, 18, 31)}
        self.target_ids = [self.roles[index]["db_unit_id"] for index in (0, 8, 16, 40, 42)]
        if total == 42:
            removed = self.roles.pop(18)
            self.marked_ids.remove(removed["db_unit_id"])
        self.h.roles[:] = self.roles
        self.by_name = {normalize_name(role["name"]): role for role in self.roles}
        self.positions = {role["db_unit_id"]: index for index, role in enumerate(self.roles)}
        self.targets = [normalize_name(role["name"]) for role in self.roles
                        if role["db_unit_id"] in self.target_ids]
        self.cfg.data["monitor"].update(team_decision_source="lanly109", auto_special_equipment=False,
                                       team_scroll_first_drag_distance=44, team_scroll_row_drag_distance=44)
        self.cfg.data.setdefault("autopcr", {})["difficulty"] = 5
        self.engine.current_api_progress_context["area"] = 3
        self.engine.current_api_battle_quest.update(
            kind="boss" if boss else "normal", questId=770330101 if boss else 770311601)
        test.enterContext(patch.object(self.engine, "route_current_target",
                                      return_value={"type": "boss" if boss else "普通怪物"}))
        state = self.engine.current_api_team_roster
        # Protocol order is deliberately unrelated to the physical grid.
        state["ownedUnits"] = [dict(unitId=role["db_unit_id"],
                                   unitType=2 if role["db_unit_id"] in self.marked_ids else 1)
                               for role in reversed(self.roles)]
        state["decisionContext"] = dict(relicsComplete=True, difficulty=5, gold=0, ownedRelicIds=[])
        planner = Mock()
        planner.poll.return_value = dict(action="team", parties=[self.target_ids])
        for name, value in (("_lanly_planner", planner), ("_lanly_current_plan", None),
                            ("_lanly_battle_settings", None), ("_lanly_settings_battle_identity", None)):
            test.enterContext(patch.object(self.engine, name, value, create=True))
        self.h.ready_to_pick()
        self.app._auto_team_is_boss_room = lambda *_: boss
        self.app._auto_team_is_multi_boss_room = lambda *_: False
        self.active_tab = 1
        if boss:
            self.app._boss_team_tab_observation = App._boss_team_tab_observation
            self.app._detect_boss_active_team = App._detect_boss_active_team
            self.app._confirmed_boss_active_team = MethodType(App._confirmed_boss_active_team, self.app)
            self.app._boss_team_tab_point = MethodType(App._boss_team_tab_point, self.app)
        self.app._auto_team_boss_layout = boss
        self.app._auto_team_page11_scan_summary = {"source": "api", "boss_mode": boss}
        self.app._auto_team_multi_boss_mode = False
        self.h.matches = self.matches
        self.engine.detect_selected_team_members.side_effect = lambda _frame: self.selected_matches()
        # Single-party Boss starts on a different, empty page. Retain the
        # first party for later assertions without displaying it on tab 3.
        self.engine.detect_selected_team_slot_occupancy.side_effect = (
            lambda _: list(range(1, len(self.h.selected)+1)) if self.active_tab == 1 else [])
        self.offset = 0
        self.clock = 100.0
        self.scrollbar = scrollbar
        self.ignore_early_drag = ignore_early_drag
        self.ignored = False
        self.drag_events = []
        self.trace = []
        self.original_result = self.h.result
        self.h.result = self.result
        self.h.frame = self.h.frame.copy()
        if boss:
            # The replay begins in an already open editor with preclear
            # complete. The first tick is the next capture of the same tab.
            self.h.frame[62:92] = tab_harness.BossTeamTabTests.frame(1)[62:92]
            App._apply_boss_team_tab_guard(self.app, self.h.frame, {'state': 'team_setup'})
        self.app._auto_team_api_scroll_page = Mock(side_effect=self.scroll)
        test.enterContext(patch.object(self.engine, "_team_reset_button_visible",
                                       side_effect=lambda *_a, **_k: self.offset == 0))
        test.enterContext(patch("liming_maze_assistant.DecisionEngine._team_scrollbar_metrics",
                               side_effect=lambda *_a, **_k: self.metrics()))
        test.enterContext(patch("liming_maze_assistant.time.monotonic", side_effect=lambda: self.clock))
        test.enterContext(patch("liming_maze_assistant.time.sleep"))
        self.canvas = np.full((750, 730, 3), 237, dtype=np.uint8)
        for index, role in enumerate(self.roles):
            row, column = divmod(index, 8)
            center_x, center_y = 94 + 91 * column, self.first_center + self.pitch * row
            left, top = center_x - 50 - 41, center_y - 41
            # A fixed texture for each physical portrait gives the actual
            # overlap matcher evidence of translation after a drag.
            texture = np.random.default_rng(role["db_unit_id"]).integers(
                0, 255, size=(82, 82, 3), dtype=np.uint8)
            self.canvas[top:top + 82, left:left + 82] = texture
        self.render()

    def rows(self):
        rows = []
        for row in range(math.ceil(len(self.roles) / 8)):
            top = self.first_center + row * self.pitch - self.offset - 41
            bottom = top + 82
            if bottom > self.viewport[0] and top < self.viewport[1]:
                rows.append(dict(top=top, bottom=bottom,
                                 count=min(8, len(self.roles) - row * 8),
                                 complete=top >= self.viewport[0] and bottom <= self.viewport[1]))
        return rows

    def render(self):
        top, bottom = self.viewport
        self.h.frame[top:bottom, 50:780] = self.canvas[top + self.offset:bottom + self.offset]
        visible_rows = {row for row in range(6)
                        if self.first_center + row * self.pitch - self.offset - 41 >= top
                        and self.first_center + row * self.pitch - self.offset + 41 <= bottom}
        self.h.visible = [role["name"] for index, role in enumerate(self.roles)
                          if index // 8 in visible_rows]

    def matches(self, names):
        matches = []
        for name in names:
            role = self.by_name[normalize_name(name)]
            row, column = divmod(self.positions[role["db_unit_id"]], 8)
            matches.append(RoleMatch(name=role["name"], attr=role.get("attr", ""),
                profession=role.get("profession", ""), weight=100, score=100,
                match_score=.99, match_gap=.10,
                center=(94 + 91 * column, self.first_center + row * self.pitch - self.offset)))
        return matches

    def metrics(self):
        detected = self.scrollbar != "missing"
        ratio = .01 if self.offset == 0 else .20
        top = 164 if self.boss else 108
        return dict(detected=detected, at_top=detected and self.offset == 0,
                    at_bottom=detected and self.offset > 0, ratio=ratio,
                    thumb_y=top if self.offset == 0 else top + 25, thumb_h=79,
                    thumb_cy=top + (39 if self.offset == 0 else 64),
                    thumb_bottom=top + (79 if self.offset == 0 else 104),
                    track_x1=780, track_x2=816, track_y1=top, track_y2=316)

    def selected_matches(self):
        if self.active_tab != 1:
            return []
        matches = self.matches(self.h.selected)
        for index, role in enumerate(matches):
            role.center = ((82, 177, 271, 366, 461)[index], 396)
        return matches

    def scroll(self, serial, _frame, *, toward_top=False, distance=44, **_kwargs):
        self.test.assertEqual(serial, "mock-device")
        self.test.assertFalse(toward_top, "Must preserve selected members and make one downward pass")
        self.test.assertEqual(bool(_kwargs.get("boss_mode")), self.boss)
        old = self.offset
        if self.ignore_early_drag and self.offset == 44 and not self.ignored:
            self.ignored = True
        else:
            self.offset = min(self.max_offset, self.offset + int(distance))
        self.drag_events.append((old, self.offset))
        self.render()
        return True

    def result(self):
        result = self.original_result()
        if self.boss:
            App._apply_boss_team_tab_guard(self.app, self.h.frame, result)
        self.test.assertEqual(result.get("team_api_total_role_count"), len(self.roles))
        self.test.assertEqual(result.get("team_api_expected_rows"), 6)
        result.update(team_api_visible_rows=self.rows(), team_api_row_pitch=self.pitch)
        return result

    def tick(self):
        self.clock += .25
        # Each capture returns a fresh array even if the screen pixels have
        # stopped changing. Reusing one mutable array is not a new observation.
        self.h.frame = self.h.frame.copy()
        if self.boss:
            self.h.frame[62:92] = tab_harness.BossTeamTabTests.frame(self.active_tab)[62:92]
        tap_count = self.app._auto_tap_base.call_count
        action, result = self.h.control()
        if self.boss and self.app._auto_tap_base.call_count > tap_count:
            if self.app._auto_tap_base.call_args.args[2:4] == (289, 77):
                self.active_tab = 3
        for pending in self.app._auto_team_api_pending_names:
            if pending not in {normalize_name(name) for name in self.h.selected}:
                self.h.selected.append(pending)
        self.trace.append(dict(offset=self.offset, action=action, confirmedTab=result.get('boss_active_team_confirmed'),
            operation=result.get("operation"), coveredRows=result.get("team_api_covered_rows"),
            coverageComplete=result.get("team_api_coverage_complete")))
        if self.offset < self.max_offset:
            self.test.assertFalse(result.get("team_api_coverage_complete", False))
        return action, result

    def finish(self):
        for _ in range(180):
            action, result = self.tick()
            self.test.assertFalse(self.app._auto_team_selection_halted,
                f"offset={self.offset}: {result.get('operation')}")
            if action and "开始战斗" in action:
                self.test.assertEqual(self.app._auto_team_committed_names, set(self.targets))
                self.test.assertEqual(self.offset, self.max_offset)
                self.test.assertEqual(len(self.h.selected), 5)
                self.app._start_team_preclear_burst.assert_not_called()
                self.app._drag_team_page_toward_true_top.assert_not_called()
                self.app._drag_team_scrollbar.assert_not_called()
                return result
        self.test.fail(f"Sixth-row targets not reached; offset={self.offset}, trace={self.trace[-8:]}")


class ApiTeamSixRowReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.ApiFormationTests.setUpClass()

    def test_43_real_api_characters_reach_sixth_row_without_a_scrollbar(self):
        replay = SixRowReplay(self, total=43, scrollbar="missing")
        result = replay.finish()
        self.assertEqual(result.get("team_api_covered_rows"), [1, 2, 3, 4, 5, 6])
        self.assertTrue(result.get("team_api_coverage_complete"))

    def test_false_bottom_at_twenty_percent_and_one_unmoved_drag_do_not_end_a_six_row_search(self):
        replay = SixRowReplay(self, total=43, scrollbar="false-bottom", ignore_early_drag=True)
        replay.finish()
        self.assertTrue(replay.ignored)
        self.assertIn((44, 44), replay.drag_events)

    def test_single_party_boss_without_a_scrollbar_reaches_the_sixth_row(self):
        replay = SixRowReplay(self, boss=True, scrollbar="missing")
        replay.finish()
        self.assertTrue(any(frame['coverageComplete'] for frame in replay.trace))
        self.assertEqual(replay.active_tab, 3)
        self.assertEqual(replay.app._auto_team_api_coverage.status()["covered_rows"], [1, 2, 3, 4, 5, 6])

    def test_single_party_boss_ignores_false_bottom_and_one_unmoved_early_drag(self):
        replay = SixRowReplay(self, boss=True, scrollbar="false-bottom", ignore_early_drag=True)
        replay.finish()
        self.assertTrue(replay.ignored)
        self.assertIn((44, 44), replay.drag_events)

    def test_42_real_api_characters_still_require_six_rows(self):
        replay = SixRowReplay(self, total=42, scrollbar="missing")
        result = replay.finish()
        self.assertEqual(result.get("team_api_covered_rows"), [1, 2, 3, 4, 5, 6])

    def test_unmapped_marked_card_remains_in_the_raw_total_and_six_row_search(self):
        replay = SixRowReplay(self, total=43, scrollbar="missing")
        self.assertNotIn(999901, replay.engine._role_configs_by_id())
        npc = next(unit for unit in replay.engine.current_api_team_roster["ownedUnits"]
                   if unit["unitType"] == 2)
        npc["unitId"] = 999901
        first = replay.result()
        self.assertEqual(first["team_api_total_role_count"], 43)
        self.assertEqual(first["team_accumulated_role_count"], 42)
        self.assertEqual(first["team_api_expected_rows"], 6)
        self.assertTrue(replay.finish()["team_api_coverage_complete"])

    def test_actual_known_wrong_member_still_stops_before_sixth_row(self):
        replay = SixRowReplay(self, total=43, scrollbar="false-bottom")
        for _ in range(30):
            replay.tick()
            if replay.offset >= 44:
                break
        else:
            self.fail("Did not reach early twenty-percent replay position")
        replay.h.selected.append("咲恋(圣诞节)")
        before = replay.app._auto_tap_base.call_count
        before_scroll = len(replay.drag_events)
        for _ in range(6):
            _action, result = replay.tick()
            self.assertEqual(replay.app._auto_tap_base.call_count, before)
            self.assertEqual(len(replay.drag_events), before_scroll)
            if replay.app._auto_team_selection_halted:
                break
        self.assertTrue(replay.app._auto_team_selection_halted)
        self.assertIn("底部已选角色与目标不符", replay.app._auto_team_selection_halt_reason)
        self.assertNotIn("到底", replay.app._auto_team_selection_halt_reason)
        self.assertEqual(replay.app._auto_tap_base.call_count, before)
        self.assertFalse(result.get("team_api_at_bottom_confirmed", False))

    def test_confirmed_wrong_member_can_rebuild_then_start_with_five_correct_members(self):
        replay = SixRowReplay(self)
        replay.h.selected = ["咲恋(圣诞节)"]
        replay.app._start_team_preclear_burst.side_effect = lambda *_args, **_kw: replay.h.selected.clear()
        for _ in range(6):
            replay.tick()
            if replay.app._auto_team_selection_halted:
                break
        self.assertTrue(replay.app._auto_team_selection_halted)
        replay.app._auto_tap_base.assert_not_called()
        self.assertFalse(replay.drag_events)
        for _ in range(5):
            replay.tick()
            if replay.app._start_team_preclear_burst.called:
                break
        replay.app._start_team_preclear_burst.assert_called_once()
        self.assertFalse(replay.app._auto_team_preclear_done)
        for hits in (1, 2):
            replay.tick()
            self.assertEqual(replay.app._auto_team_preclear_done, hits == 2)
            self.assertFalse(replay.h.selected)
        for _ in range(180):
            action, result = replay.tick()
            if action and '开始战斗' in action:
                break
        else:
            self.fail(f'未能在重编后开战：{replay.trace[-6:]}')
        self.assertEqual(replay.app._auto_team_committed_names, set(replay.targets))
        self.assertEqual({normalize_name(name) for name in replay.h.selected}, set(replay.targets))
        self.assertTrue(result['team_api_coverage_complete'])
        self.assertEqual(replay.app._auto_team_full_retry_count, 1)


if __name__ == "__main__":
    unittest.main()
