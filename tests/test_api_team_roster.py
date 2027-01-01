"""Owned API inventory -> live target calculation -> formation controller."""
import copy
import json
from pathlib import Path
import tempfile
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from labyrinth_mitm_addon import LabyrinthMitmAddon
from labyrinth_roster import LabyrinthRosterStore, roster_path, usable_roster
from liming_maze_assistant import App, RoleMatch
from tests.test_labyrinth_proxy_binary import flow
import tests.test_battle_detail_handoff as detail_harness
import tests.test_boss_team_tabs as tab_harness


def unit(number, kind=1):
    return {"unit_id": number, "unit_type": kind}


def deck(ids, number=131):
    return dict(deck_number=number, **{f"unit_id_{slot}": ids[slot-1] if slot <= len(ids) else 0
                                     for slot in range(1, 6)})


class ApiRosterPublicationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "progress.json"

    def test_real_resume_is_compact_and_excludes_unit_data(self):
        payload = json.loads((Path(__file__).parent / "fixtures/final_shop_inventory_20261019.json").read_text(encoding="utf-8"))
        store = LabyrinthRosterStore(self.path)
        state = store.observe("/labyrinth/resume", payload, {"enter_id": 42})
        self.assertEqual(len(state["ownedUnits"]), 45)
        self.assertTrue(state["complete"])
        text = roster_path(self.path).read_text(encoding="utf-8")
        self.assertNotIn("unit_data", text)
        self.assertLess(len(text), 5000)
        self.assertIsNotNone(usable_roster(state, enter_id=42))
        self.assertIsNone(usable_roster(state, enter_id=43))

    def test_acquisitions_merge_but_candidate_and_battle_lists_do_not(self):
        store = LabyrinthRosterStore(self.path)
        store.observe("/labyrinth/resume", {"data": {"unit_list": [unit(100101)]}}, {"enter_id": 42})
        store.observe("/labyrinth/summon_unit", {"data": {"unit_info_list": [unit(100201), unit(100301, 2)]}})
        state = store.observe("/labyrinth/move", {"data": {"status": {
            "candidate_unit_list": [unit(199901)]}}}, {"unit_id_list": [188801]})
        self.assertEqual({row["unitId"] for row in state["ownedUnits"]}, {100101, 100201, 100301})
        self.assertTrue(state["complete"])

    def test_restart_new_opening_and_unknown_acquisition_revoke_old_inventory(self):
        store = LabyrinthRosterStore(self.path)
        body = {"data": {"unit_list": [unit(100101)], "deck_list": [deck([100101])]}}
        original = store.observe("/labyrinth/resume", body, {"enter_id": 42})
        self.assertFalse(store.observe("/labyrinth/summon_unit", {"data": {}})["complete"])
        state = store.observe("/labyrinth/resume", body, {"enter_id": 43})
        self.assertNotEqual(original["runToken"], state["runToken"])
        state = store.observe("/labyrinth/enter", {"data": {}})
        self.assertFalse(state["complete"])
        self.assertFalse(state["ownedUnits"])
        self.assertFalse(state["decks"])
        LabyrinthRosterStore(self.path)
        self.assertFalse(json.loads(roster_path(self.path).read_text(encoding="utf-8"))["complete"])

    def test_resume_replaces_inventory_and_update_deck_uses_real_131_number(self):
        store = LabyrinthRosterStore(self.path)
        store.observe("/labyrinth/resume", {"data": {"unit_list": [unit(100101), unit(100201)],
                                                       "deck_list": [deck([100101])]}})
        state = store.observe("/labyrinth/update_deck", {}, deck([100201]))
        self.assertEqual(state["decks"], [{"deckNumber": 131, "unitIds": [100201]}])
        state = store.observe("/labyrinth/resume", {"data": {"unit_list": [unit(100201)]}})
        self.assertEqual(state["ownedUnits"], [{"unitId": 100201, "unitType": 1}])
        self.assertFalse(state["decks"])

    def test_invalid_ids_expiry_and_future_stamps_are_rejected(self):
        store = LabyrinthRosterStore(self.path)
        for bad in (True, 100101.5, "bad"):
            state = store.observe("/labyrinth/resume", {"data": {"unit_list": [unit(bad)]}})
            self.assertIsNone(usable_roster(state))
        state = store.observe("/labyrinth/resume", {"data": {"unit_list": []}})
        for stamp in (time.time()-400, time.time()+30, float("nan")):
            self.assertIsNone(usable_roster(dict(state, observedAt=stamp)))

    def test_normal_proxy_publishes_summon_and_deck_without_test_lease(self):
        addon = LabyrinthMitmAddon(progress_path=self.path)
        self.addCleanup(addon.done)
        # Inventory publication does not require a decodable route map.
        addon.response(flow("/labyrinth/resume", {"enter_id": 42},
                            {"data": {"unit_list": [unit(100101)]}}))
        addon.response(flow("/labyrinth/summon_unit", {},
                            {"data": {"unit_info_list": [unit(100201)]}}))
        addon.response(flow("/labyrinth/update_deck", deck([100101, 100201]), {}))
        state = json.loads(roster_path(self.path).read_text(encoding="utf-8"))
        self.assertTrue(state["complete"])
        self.assertEqual(len(state["ownedUnits"]), 2)
        self.assertEqual(state["decks"][0]["unitIds"], [100101, 100201])
        before = roster_path(self.path).read_text(encoding="utf-8")
        addon.response(flow("/labyrinth/summon_unit", {},
                            {"data": {"unit_info_list": [unit(199901)]},
                             "data_headers": {"result_code": 2}}))
        self.assertEqual(roster_path(self.path).read_text(encoding="utf-8"), before)

    def test_new_guild_enter_publishes_initial_candidates_before_any_resume(self):
        addon = LabyrinthMitmAddon(progress_path=self.path)
        self.addCleanup(addon.done)
        from guild_initial_roles import guild_initial_roles
        for guild, ticket in ((6, 13000004), (7, 13000007), (8, 13000011), (9, 13000012), (10, 13000013)):
            with self.subTest(guild=guild):
                candidates = [unit(role['db_unit_id']) for role in guild_initial_roles(guild)]
                addon.response(flow('/labyrinth/enter', {'guild_id': guild, 'difficulty': 5},
                    {'data': {'block_id': 10101, 'guild_id': guild,
                              'status': {'type': 1, 'item_id': ticket, 'candidate_unit_list': candidates}}}))
                state = json.loads(self.path.with_name('labyrinth_role_selection.json').read_text())
                self.assertTrue(state['active'])
                self.assertEqual((state['selectionKind'], state['roleSelectionMode'], state['requiredCount']),
                                 ('role_selection', 'grid', 3))
                self.assertEqual([c['unitId'] for c in state['candidateUnits']], [c['unit_id'] for c in candidates])


class ApiFormationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        detail_harness.BattleDetailHandoffTests.setUpClass()

    def setUp(self):
        self.flow = detail_harness.BattleDetailHandoffTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.app, self.engine = self.flow.app, self.flow.engine
        self.cfg = self.app.cfg
        self.enterContext(patch.object(self.engine, "cfg", self.cfg))
        self.roles = [dict(name=f"接口角色{index}", db_unit_id=100001+100*index,
                           attr="火", profession="输出", weight=100-10*index)
                      for index in range(6)]
        self.cfg.data.update(roles=self.roles, preset_teams=[], profession_rules={})
        self.cfg.data["preset_team_runtime"] = {}
        self.cfg.data["monitor"].update(auto_team_operation=True, auto_special_equipment=True)
        self.engine.current_api_battle_quest.update(kind="normal", observedAt=time.time())
        self.enterContext(patch.object(self.engine, "route_current_target", return_value={"type": "普通怪物"}))
        state = dict(complete=True, runToken="test-run", enterId=54826, observedAt=time.time(), maxAgeSeconds=300,
                     ownedUnits=[dict(unitId=role["db_unit_id"], unitType=1) for role in self.roles], decks=[])
        self.enterContext(patch.object(self.engine, "current_api_team_roster", state))
        self.selected = [role["name"] for role in self.roles[:5]]
        self.visible = [role["name"] for role in self.roles]
        self.enterContext(patch.object(self.engine, "detect_selected_team_members", side_effect=self.selected_matches))
        self.enterContext(patch.object(self.engine, "detect_selected_team_slot_occupancy", side_effect=lambda _: list(range(1, len(self.selected)+1))))
        self.enterContext(patch.object(self.engine, "detect_roles_on_fixed_grid", side_effect=lambda *_: self.matches(self.visible)))
        self.app._auto_team_run_page11_sequence_scan = Mock(side_effect=AssertionError("No complete roster traversal"))
        self.app._team_test_pull_to_top = Mock(side_effect=AssertionError("No return-to-top pass"))
        self.app._auto_team_build_batch_plan = Mock(side_effect=AssertionError("No global row coordinates from API order"))
        self.app._find_special_equipment_button = Mock(return_value=((530, 397), .99))
        self.app._drag_team_scrollbar = Mock(return_value=(True, {}, 0, 0))
        self.app._auto_team_api_scroll_page = Mock(return_value=True)
        self.app._drag_team_page_one_row_toward_top = Mock(return_value=True)
        self.app._drag_team_page_toward_true_top = Mock(return_value=True)
        self.scroll_metrics = {"detected": True, "at_top": True, "at_bottom": False, "ratio": 0.0}
        self.enterContext(patch("liming_maze_assistant.DecisionEngine._team_scrollbar_metrics",
                                side_effect=lambda *_args, **_kwargs: dict(self.scroll_metrics)))
        for method in ("_auto_team_start_battle", "_auto_team_api_selection_step", "_auto_team_batch_selection_step",
                       "_auto_team_schedule_full_rescan", "_auto_team_rebuild_targets_from_scanned_pool"):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.frame = self.flow.frames["team_setup_retry_live"]
        self.engine.special_equipment_done = False
        self.engine.special_equipment_flow_active = False

    def selected_matches(self, _frame):
        matches = self.matches(self.selected)
        for role, x in zip(matches, (82, 177, 271, 366, 461)):
            role.center = (x, 396)
        return matches

    def matches(self, names):
        configs = {role["name"]: role for role in self.roles}
        return [RoleMatch(name=name, attr="火", profession="输出", weight=configs[name]["weight"],
                          score=configs[name]["weight"], match_score=.99, center=(94+91*index, 150))
                for index, name in enumerate(names)]

    def result(self):
        result = self.engine.analyze_api_team_setup(self.frame, include_visible=self.app._auto_team_preclear_done)
        self.assertIsNotNone(result)
        result.update(team_frame_stable=True, auto_page_stable=True, auto_state_confirmed=True,
                      auto_wait_ready=True, auto_click_retry_ready=True)
        return result

    def control(self):
        result = self.result()
        return App._auto_control(self.app, "mock-device", self.frame, result), result

    def ready_to_pick(self):
        self.app._auto_team_session_active = True
        self.app._auto_team_preclear_done = True
        self.app._auto_team_boss_preclear_all_completed = True
        self.selected = []

    def test_identical_normal_lineup_starts_without_clearing_or_scanning(self):
        action, _ = self.control()
        self.assertIn("最优编队未变", action)
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._auto_team_run_page11_sequence_scan.assert_not_called()
        self.app._team_test_pull_to_top.assert_not_called()
        self.assertTrue(self.app._auto_battle_running_lock)

    def test_saved_api_deck_can_confirm_names_obscured_by_selected_effect(self):
        self.engine.current_api_team_roster["decks"] = [dict(deckNumber=131, unitIds=[r["db_unit_id"] for r in self.roles[:5]])]
        with patch.object(self.engine, "detect_selected_team_members", return_value=self.matches(self.selected[:2])):
            self.assertTrue(self.result()["team_api_lineup_unchanged"])
        with patch.object(self.engine, "detect_selected_team_members", return_value=self.matches([self.roles[5]["name"]])):
            self.assertFalse(self.result()["team_api_lineup_unchanged"])

    def test_new_high_priority_role_changes_lineup_before_preclear(self):
        self.roles[5]["weight"] = 200
        action, result = self.control()
        self.assertIn(self.roles[5]["name"], result["team_target_names"])
        self.assertIn("清空", action)
        self.app._start_team_preclear_burst.assert_called_once()
        self.app._find_team_start_battle_button.assert_not_called()

    def test_same_lineup_ex_and_forced_failure_reteam_still_clear(self):
        self.engine.current_api_battle_quest["kind"] = "ex"
        self.app._auto_ex_direct_start_without_counter = True
        action, _ = self.control()
        self.assertIn("清空", action)
        self.app._find_team_start_battle_button.assert_not_called()
        self.app._reset_auto_team_session()
        self.engine.current_api_battle_quest["kind"] = "normal"
        self.app._auto_retry_preserve_team = True
        self.app._battle_failure_allow_reteam = lambda: True
        self.app._start_team_preclear_burst.reset_mock()
        action, _ = self.control()
        self.assertIn("清空", action)
        self.assertTrue(self.app._auto_team_force_reteam)

    def test_api_choices_start_when_automatic_equipment_is_disabled(self):
        self.ready_to_pick()
        self.cfg.data["monitor"]["auto_special_equipment"] = False
        self.selected = [role["name"] for role in self.roles[:5]]
        self.app._auto_team_committed_names = set(self.selected)
        self.app._auto_team_confirmed_slot_count = 5
        action, _ = self.control()
        self.assertIn("开始战斗", action)
        self.app._find_special_equipment_button.assert_not_called()

    def test_return_from_equipment_completes_handoff_without_rebuilding_api_team(self):
        self.ready_to_pick()
        self.engine.special_equipment_flow_active = True
        self.engine.special_equipment_phase = "post_auto"
        for _ in range(8):
            result, _ = self.app._analyze_with_team_stability(self.frame, "mock-device")
            if self.engine.special_equipment_done:
                break
        self.assertTrue(self.engine.special_equipment_done)
        result.update(auto_page_stable=True, auto_state_confirmed=True,
                      auto_wait_ready=True, auto_click_retry_ready=True)
        action = App._auto_control(self.app, "mock-device", self.frame, result)
        self.assertIn("开始战斗", action)
        self.app._start_team_preclear_burst.assert_not_called()

    def test_api_targets_changing_mid_selection_reclear_instead_of_mixing_teams(self):
        self.ready_to_pick()
        self.control()
        self.control()
        self.selected.extend(self.app._auto_team_api_pending_names)
        self.control()
        self.roles[5]["weight"] = 200
        self.control()
        self.assertFalse(self.app._auto_team_preclear_done)
        self.assertFalse(self.app._auto_team_committed_names)

    def test_boss_all_three_teams_use_api_and_keep_equipment_handoff(self):
        # The tab fixture draws controls, not portrait cards. Supply its
        # measured first-row geometry explicitly; physical six-row movement
        # is covered by test_api_team_six_row_replay.
        self.enterContext(patch.object(self.engine, '_team_api_portrait_rows',
            return_value=([dict(top=164, bottom=246, count=8, complete=True)], 96.0)))
        self.roles.extend(dict(name=f"接口角色{index}", db_unit_id=100001+100*index,
                               attr="火", profession="输出", weight=100-10*index)
                          for index in range(6, 17))
        self.engine.current_api_team_roster["ownedUnits"] = [dict(unitId=role["db_unit_id"], unitType=1)
                                                             for role in self.roles]
        self.engine.current_api_battle_quest["kind"] = "boss"
        self.app._auto_team_is_boss_room = lambda *_: True
        self.app._auto_team_is_multi_boss_room = lambda *_: True
        self.app._boss_team_tab_observation = App._boss_team_tab_observation
        self.app._detect_boss_active_team = App._detect_boss_active_team
        for method in ("_confirmed_boss_active_team", "_boss_team_tab_point",
                       "_auto_team_build_multi_boss_targets", "_auto_multi_boss_finish_formation"):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.app._configured_click_point = lambda _: (83, 77)
        members = {1: [], 2: [], 3: []}
        team = 1
        self.boss_time = 100.0
        with patch.object(self.engine, "route_current_target", return_value={"type": "boss"}), \
                patch("liming_maze_assistant.time.monotonic", side_effect=lambda: self.boss_time):
            for _ in range(110):
                self.boss_time += 1.0
                self.frame = tab_harness.BossTeamTabTests.frame(team)
                self.selected = members[team]
                self.visible = [role["name"] for role in self.roles[(team-1)*5:team*5]]
                result = self.result()
                for _ in range(2):
                    self.app._apply_boss_team_tab_guard(self.frame, result)
                count = self.app._auto_tap_base.call_count
                App._auto_control(self.app, "mock-device", self.frame, result)
                for pending in self.app._auto_team_api_pending_names:
                    if pending not in members[team]:
                        members[team].append(pending)
                if self.app._auto_tap_base.call_count > count:
                    point = self.app._auto_tap_base.call_args.args[2:4]
                    if point in ((83, 77), (185, 77), (289, 77)):
                        team = {(83, 77): 1, (185, 77): 2, (289, 77): 3}[point]
                    elif point == (530, 397):
                        self.engine.special_equipment_done = True
                next_team = self.app._auto_team_multi_boss_pending_team
                if next_team:
                    team = next_team
                if getattr(self.app, "_auto_battle_running_lock", False):
                    break
            else:
                self.fail("Boss API flow did not finish")
        self.assertEqual(team, 3)
        self.assertEqual([len(group) for group in members.values()], [5, 5, 5])
        self.assertEqual(len(set().union(*map(set, members.values()))), 15)
        self.app._auto_team_run_page11_sequence_scan.assert_not_called()
        self.app._team_test_pull_to_top.assert_not_called()
        self.app._auto_team_build_batch_plan.assert_not_called()

    def test_api_pick_confirms_each_member_and_finishes_without_roster_traversal(self):
        self.ready_to_pick()
        for _ in range(30):
            action, _ = self.control()
            for pending in self.app._auto_team_api_pending_names:
                if pending not in self.selected:
                    self.selected.append(pending)
            if action and "特别装备" in action:
                break
        else:
            self.fail("Did not finish five verified API choices")
        self.assertEqual(len(self.app._auto_team_committed_names), 5)
        self.assertEqual(self.app._auto_team_confirmed_slot_count, 5)
        self.app._auto_team_run_page11_sequence_scan.assert_not_called()
        self.app._team_test_pull_to_top.assert_not_called()
        self.app._auto_team_build_batch_plan.assert_not_called()
        self.app._drag_team_scrollbar.assert_not_called()

    def test_no_second_tap_before_count_confirmation_and_timeout_preserves_team(self):
        self.ready_to_pick()
        self.control()
        self.control()
        self.assertTrue(self.app._auto_team_pending_name)
        count = self.app._auto_tap_base.call_count
        self.control()
        self.assertEqual(self.app._auto_tap_base.call_count, count)
        self.app._auto_team_pending_started = time.monotonic()-4
        self.control()
        self.assertTrue(self.app._auto_team_preclear_done)
        self.assertFalse(self.app._auto_team_pending_name)
        self.app._find_special_equipment_button.assert_not_called()

    def test_api_order_never_becomes_click_coordinates(self):
        self.ready_to_pick()
        self.engine.current_api_team_roster["ownedUnits"].reverse()
        self.visible = [self.roles[3]["name"]]
        self.control()
        self.control()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (94, 150))
        self.assertEqual(self.app._auto_team_pending_name, self.roles[3]["name"])

    def test_five_visible_targets_use_one_batch_and_one_count_acknowledgement(self):
        self.ready_to_pick()
        self.cfg.data['monitor']['auto_special_equipment'] = False
        with patch('liming_maze_assistant.time.sleep'):
            self.control()
            self.control()
        self.assertEqual(self.app._auto_tap_base.call_count, 5)
        self.assertEqual(len(self.app._auto_team_api_pending_names), 5)
        self.control()
        self.assertEqual(self.app._auto_tap_base.call_count, 5)
        self.selected = list(self.app._auto_team_api_pending_names)
        self.control()
        action, _ = self.control()
        self.assertIn('开始战斗', action)
        self.assertEqual(len(self.app._auto_team_committed_names), 5)

    def test_partial_batch_keeps_three_confirmed_members_and_only_retries_the_other_two(self):
        self.ready_to_pick()
        with patch('liming_maze_assistant.time.sleep'):
            self.control()
            self.control()
            batch = self.app._auto_team_api_pending_names
            self.selected = list(batch[:3])
            self.app._auto_team_pending_started = time.monotonic()-3
            self.control()
            self.assertEqual(self.app._auto_team_committed_names, set(batch[:3]))
            self.assertTrue(self.app._auto_team_preclear_done)
            self.control()
        self.assertEqual(set(self.app._auto_team_api_pending_names), set(batch[3:]))
        self.assertEqual(self.app._auto_tap_base.call_count, 7)
        self.app._start_team_preclear_burst.assert_not_called()

    def test_search_only_moves_when_missing_targets_are_offscreen(self):
        self.ready_to_pick()
        self.visible = [self.roles[5]["name"]]
        with patch("liming_maze_assistant.DecisionEngine._team_scrollbar_metrics", return_value={
                "detected": True, "at_top": True, "at_bottom": False, "ratio": 0.0}):
            self.control()
            action, _ = self.control()
        self.assertIn("仅滚动寻找", action)
        self.app._auto_team_api_scroll_page.assert_called_once()
        self.app._auto_team_run_page11_sequence_scan.assert_not_called()
        self.app._team_test_pull_to_top.assert_not_called()

    def test_one_downward_pass_selects_all_five_with_pixel_jitter_then_starts(self):
        self.ready_to_pick()
        self.cfg.data["monitor"]["auto_special_equipment"] = False
        self.cfg.data["monitor"]["team_scroll_first_drag_distance"] = 30
        self.cfg.data["monitor"]["team_scroll_row_drag_distance"] = 80
        page = [0]
        groups = [[r["name"] for r in self.roles[:2]], [r["name"] for r in self.roles[2:4]], [self.roles[4]["name"]]]
        def scroll(*_args, **kwargs):
            self.assertEqual(kwargs["distance"], 30 if page[0] == 0 else 80)
            page[0] = min(2, page[0]+1)
            return True
        self.app._auto_team_api_scroll_page.side_effect = scroll
        original = self.matches
        tick = [0]
        def jitter(names):
            matches = original(names)
            for match in matches:
                match.center = (match.center[0] + tick[0] % 3, match.center[1] + tick[0] % 2)
            return matches
        self.matches = jitter
        for tick[0] in range(50):
            self.visible = groups[page[0]]
            self.scroll_metrics.update(at_top=page[0] == 0, at_bottom=page[0] == 2, ratio=page[0]/2)
            action, _ = self.control()
            for pending in self.app._auto_team_api_pending_names:
                if pending not in self.selected:
                    self.selected.append(pending)
            if action and "开始战斗" in action:
                break
        else:
            self.fail("Did not select five targets in a single downward pass")
        self.assertEqual(len(self.selected), 5)
        self.assertEqual(self.app._auto_team_api_scroll_page.call_count, 2)
        self.app._drag_team_page_one_row_toward_top.assert_not_called()
        self.app._drag_team_page_toward_true_top.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()

    def test_missing_at_bottom_preserves_four_members_without_upward_or_clear_loop(self):
        self.ready_to_pick()
        self.selected = [r["name"] for r in self.roles[:4]]
        self.app._auto_team_committed_names = set(self.selected)
        self.app._auto_team_confirmed_slot_count = 4
        self.visible = []
        self.scroll_metrics.update(at_top=False, at_bottom=True, ratio=1.0)
        for _ in range(8):
            self.control()
        self.assertTrue(self.app._auto_team_selection_halted)
        self.assertEqual(self.app._auto_team_committed_names, set(self.selected))
        self.app._drag_team_page_one_row_toward_top.assert_not_called()
        self.app._drag_team_page_toward_true_top.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._find_team_start_battle_button.assert_not_called()

    def test_initial_top_position_is_confirmed_before_the_first_choice(self):
        self.ready_to_pick()
        self.scroll_metrics.update(at_top=False, ratio=.5)
        self.control()
        self.app._auto_team_api_scroll_page.assert_called_once()
        self.assertTrue(self.app._auto_team_api_scroll_page.call_args.kwargs['toward_top'])
        self.app._auto_tap_base.assert_not_called()
        self.scroll_metrics.update(at_top=True, ratio=0)
        self.control()
        self.control()
        self.assertTrue(self.app._auto_team_pending_name)
        self.assertEqual(self.app._auto_team_api_scroll_page.call_count, 1)

    def test_unowned_lookalike_is_not_an_identity_competitor(self):
        owned = self.roles[0]
        unowned = dict(name="未持有的相似角色")
        matrix = np.zeros((2, 100), dtype=np.uint8)
        matrix[0, :6] = 1
        with patch.object(self.engine, '_ensure_fast_role_index'), \
                patch.object(self.engine, 'fast_role_matrix', matrix), \
                patch.object(self.engine, 'fast_role_meta', [(owned, '3', ''), (unowned, '3', '')]), \
                patch.object(self.engine, '_hoshino_hash_feature', return_value=np.zeros(100, dtype=np.uint8)):
            self.assertEqual(self.engine._match_fast_patch(np.zeros((85, 85, 3), dtype=np.uint8))[0]['name'], unowned['name'])
            hit = self.engine._match_fast_patch(np.zeros((85, 85, 3), dtype=np.uint8), {owned['name']})
        self.assertEqual(hit[0]['name'], owned['name'])
        self.assertGreater(hit[2], .9)

    def test_npc_is_excluded_and_profession_counts_replace_previous_run(self):
        self.engine.current_api_team_roster["ownedUnits"][0]["unitType"] = 2
        self.cfg.data["profession_owned_counts"]["输出"] = 99
        result = self.result()
        self.assertNotIn(self.roles[0]["name"], result["team_target_names"])
        self.assertEqual(self.cfg.data["profession_owned_counts"]["输出"], 5)
        self.assertEqual(result["team_accumulated_excluded_count"], 1)

    def test_stale_or_unmapped_pool_uses_visual_fallback(self):
        self.engine.current_api_team_roster["observedAt"] = time.time()-400
        self.assertIsNone(self.engine.analyze_api_team_setup(self.frame))
        self.engine.current_api_team_roster["observedAt"] = time.time()
        self.engine.current_api_team_roster["ownedUnits"].append(dict(unitId=999901, unitType=1))
        self.assertIsNone(self.engine.analyze_api_team_setup(self.frame))

    def test_real_formation_stability_guard_uses_api_before_preclear_analysis(self):
        for _ in range(8):
            result, _ = self.app._analyze_with_team_stability(self.frame, "mock-device")
            if result.get("team_api_roster"):
                break
        self.assertTrue(result.get("team_api_roster"))
        self.assertTrue(result["team_frame_stable"])
        self.assertNotIn("team_preclear_only", result)

    def test_live_reader_is_per_device_and_rejects_old_or_other_run_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "a/progress.json"
            path.parent.mkdir()
            state = copy.deepcopy(self.engine.current_api_team_roster)
            roster_path(path).write_text(json.dumps(state), encoding="utf-8")
            provider = SimpleNamespace(file_path=path, max_age_seconds=300)
            self.app._get_route_progress_provider = lambda _: provider
            self.app._api_test_resolve_battle_quest = lambda *_: None
            App._sync_api_selection_context(self.app, "a")
            self.assertIsNotNone(self.engine.current_api_team_roster)
            provider.file_path = Path(directory) / "b/progress.json"
            App._sync_api_selection_context(self.app, "b")
            self.assertIsNone(self.engine.current_api_team_roster)
            provider.file_path = path
            path.write_text(json.dumps(dict(enterId=999, observedAt=time.time())), encoding="utf-8")
            App._sync_api_selection_context(self.app, "a")
            self.assertIsNone(self.engine.current_api_team_roster)


if __name__ == "__main__":
    unittest.main()
