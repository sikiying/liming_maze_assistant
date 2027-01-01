"""Clipped Boss targets, measured overscroll and untrusted scroll rails."""
import unittest
import numpy as np

from boss_edge_portrait import boss_edge_hint
from liming_maze_assistant import App
from team_scroll_coverage import TeamScrollCoverage
from tests import test_boss_edge_portrait_504 as edge
from tests import test_api_team_gesture_list_model as gestures


class ClippedTargetsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        edge.EdgeHintTests.setUpClass()

    def setUp(self):
        self.base = edge.EdgeHintTests()
        self.base.setUp()
        self.names = self.base.result['team_target_names']

    def hint(self, missing=3, disabled=(), **changes):
        c = self.base
        data = dict(c.result, team_selected_names=self.names[missing:], team_selected_slot_count=5-missing)
        data.update(changes)
        return boss_edge_hint(c.frame, c.engine, data, self.names[:missing], normalize=edge.norm,
                              disabled=set(disabled), metrics=c.metrics)

    def test_one_clipped_match_can_reveal_multiple_missing_without_identifying_the_others(self):
        for count in range(2, 6):
            with self.subTest(count=count):
                self.assertEqual(self.hint(count), self.base.name)

    def test_three_members_on_same_clipped_row_only_supply_names(self):
        for index, x in [(1, 95), (2, 187)]:
            uid = next(uid for uid, role in self.base.roles.items() if role['name'] == self.names[index])
            self.base.place(uid, x)
        self.assertEqual(self.hint(), '、'.join(map(edge.norm, self.names[:3])))

    def test_mismatched_bottom_slots_or_tab_stale_pool_or_disabled_member_block_return(self):
        self.assertIsNone(self.hint(team_selected_names=self.names[:2]))
        self.assertIsNone(self.hint(team_selected_names=self.names[-1:]*2))
        self.assertIsNone(self.hint(team_selected_slot_count=1))
        self.assertIsNone(self.hint(disabled=[edge.norm(self.names[1])]))
        self.assertIsNone(self.hint(boss_active_team_confirmed=1))
        self.assertIsNone(self.hint(team_api_run_token='previous'))
        self.assertIsNone(self.hint(reused=True))
        self.assertIsNone(self.hint(team_frame_stable=False))
        self.base.engine.current_api_team_roster['complete'] = False
        self.assertIsNone(self.hint())

    def test_ambiguous_duplicate_or_npc_is_not_a_reveal_candidate(self):
        self.base.place(109101, 95)
        self.assertIsNone(self.hint())
        self.base.frame[156:219, 54:136] = 240
        self.assertTrue(self.hint())
        next(row for row in self.base.units if row['unitId'] == 109101)['unitType'] = 2
        self.assertIsNone(self.hint())

    def test_revealed_clicks_must_be_unique_and_on_fully_measured_columns(self):
        row = dict(top=179, bottom=265, complete=True, count=2, columns=(1, 2))
        data = dict(team_api_visible_rows=[row])
        self.assertTrue(App._team_revealed_cards(data, {'a': (95, 222), 'b': (187, 222)}, True))
        for points in ({'a': (95, 180)}, {'a': (278, 222)}, {'a': (95, 222), 'b': (96, 223)}):
            self.assertFalse(App._team_revealed_cards(data, points, True))
        row.update(top=137, bottom=223)
        self.assertFalse(App._team_revealed_cards(data, {'a': (95, 180)}, True))
        self.assertTrue(App._team_revealed_cards(data, {'a': (95, 180)}, False))


class MeasuredSkipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gestures.ApiRealGestureSixRowTests.setUpClass()

    def run_fast_list(self, gain):
        replay = gestures.RealGestureSixRowReplay(self, boss=True)
        replay.gesture_model.touch_slop = 0
        replay.gesture_model.gain = gain
        replay.finish()
        moves = replay.gesture_model.events
        self.assertEqual(moves[0]['finger_base_distance'], 80)
        self.assertGreater(moves[0]['modeled_list_distance'], 96)
        self.assertEqual(moves[1]['finger_base_distance'], -44)
        self.assertTrue(all(0 < move['finger_base_distance'] < 80 for move in moves[2:]))
        status = replay.app._auto_team_api_coverage.status()
        self.assertEqual(status['covered_rows'], [1, 2, 3, 4, 5, 6])
        self.assertTrue(status['can_confirm_bottom'])
        self.assertLessEqual(len(moves), 10)
        self.assertEqual(replay.cfg.data['monitor']['team_scroll_row_drag_distance'], 80)

    def test_no_rail_116_pixels_travel_preserves_members_and_backtracks_once(self):
        self.run_fast_list(1.45)

    def test_no_rail_132_pixels_travel_still_finds_all_six_rows(self):
        self.run_fast_list(1.65)

    def test_rail_can_shorten_a_step_but_cannot_prove_a_row_or_a_move(self):
        rng = np.random.default_rng(9811)
        tracker = TeamScrollCoverage(47)
        def observe(ratio):
            return tracker.observe(rows=[dict(top=162, bottom=248, count=8)], viewport=(156, 325),
                row_pitch=96, at_top=not ratio, frame=rng.integers(0, 256, (169, 240), dtype=np.uint8),
                scrollbar=dict(detected=True, ratio=ratio, travel=106, thumb_h=45))
        observe(0)
        self.assertTrue(tracker.record_drag(True, scan_distance=80))
        status = observe(.26)
        self.assertEqual(status['covered_rows'], [1])
        self.assertEqual(status['actual_moves'], 0)
        self.assertFalse(status['position_confirmed'])
        self.assertFalse(status['can_confirm_bottom'])
        self.assertLess(tracker.scan_distance(80, boss_mode=True, rescan=False), 80)

    def test_rescan_is_conservative_without_increasing_small_configured_distances(self):
        tracker = TeamScrollCoverage(47)
        self.assertEqual(tracker.scan_distance(80, boss_mode=True, rescan=False), 80)
        self.assertEqual(tracker.scan_distance(80, boss_mode=True, rescan=True), 44)
        self.assertEqual(tracker.scan_distance(80, boss_mode=False, rescan=True), 64)
        self.assertEqual(tracker.scan_distance(3, boss_mode=False, rescan=True), 3)
