"""An unmeasurable Boss scroll must preserve members and search finitely.

The analyzer and controller are real. Role recognition, rail observations and
accepted device input are controlled. The motion estimator consumes actual
translated pixel canvases, including a deliberately incompatible old view.
"""
import copy
import json
from pathlib import Path
import unittest

import numpy as np

from liming_maze_assistant import App, normalize_name
from team_scroll_coverage import TeamScrollCoverage
from tests import test_api_team_roster as base
from tests.test_api_team_six_row_replay import SixRowReplay


class UnknownBossRecoveryReplay(SixRowReplay):
    def __init__(self, test, *, missing_visible=True, initial_count=3,
                 target_indices=(0, 1, 2, 16, 17), gap_start=80, rail=True,
                 boss=True, first_distance=80):
        self.hide_missing = not missing_visible
        self.gap_start = gap_start
        self.rail = rail
        super().__init__(test, total=43, boss=boss, scrollbar='unreliable')
        source = json.loads((Path(__file__).resolve().parents[1] / 'config/role_weights.json')
                            .read_text(encoding='utf-8'))['roles']
        self.roles = copy.deepcopy(source[:48])
        self.h.roles[:] = self.roles
        self.marked_ids = {self.roles[index]['db_unit_id'] for index in (5, 18, 31)}
        self.target_ids = [self.roles[index]['db_unit_id'] for index in target_indices]
        self.targets = [normalize_name(self.roles[index]['name']) for index in target_indices]
        self.initial_count = initial_count
        self.allowed_coverage = set()
        self.by_name = {normalize_name(role['name']): role for role in self.roles}
        self.positions = {role['db_unit_id']: index for index, role in enumerate(self.roles)}
        self.engine.current_api_team_roster['ownedUnits'] = [
            dict(unitId=role['db_unit_id'], unitType=2 if role['db_unit_id'] in self.marked_ids else 1)
            for role in reversed(self.roles)]
        self.engine._lanly_planner.poll.return_value = dict(action='team', parties=[self.target_ids])
        self.cfg.data['monitor'].update(team_scroll_first_drag_distance=first_distance,
                                       team_scroll_row_drag_distance=80)
        self.h.selected = [self.roles[index]['name'] for index in target_indices[:initial_count]]
        self.initial_selected = set(self.targets[:initial_count])
        self.app._auto_team_committed_names = set(self.initial_selected)
        self.app._auto_team_selected_names = set(self.initial_selected)
        self.app._auto_team_confirmed_slot_count = initial_count
        self.gestures = []
        self.trace = []
        self.canvas = self.make_canvas(0)
        self.changed_canvas = self.make_canvas(10000)
        self.offset = 0
        self.render()

    def make_canvas(self, salt):
        canvas = np.full((750, 730, 3), 237, dtype=np.uint8)
        for index, role in enumerate(self.roles):
            row, column = divmod(index, 8)
            left, top = 94 + 91*column - 50 - 41, self.first_center + self.pitch*row - 41
            texture = np.random.default_rng(role['db_unit_id']+salt).integers(
                0, 255, size=(82, 82, 3), dtype=np.uint8)
            canvas[top:top+82, left:left+82] = texture
        return canvas

    def render(self):
        if not hasattr(self, 'changed_canvas'):
            return super().render()
        canvas = self.canvas if self.offset < self.gap_start else self.changed_canvas
        top, bottom = self.viewport
        self.h.frame[top:bottom, 50:780] = canvas[top+self.offset:bottom+self.offset]
        visible_rows = {row for row in range(6)
                        if self.first_center+self.pitch*row-self.offset-41 >= top
                        and self.first_center+self.pitch*row-self.offset+41 <= bottom}
        missing = set(self.targets[self.initial_count:]) if self.hide_missing else set()
        self.h.visible = [role['name'] for index, role in enumerate(self.roles)
                          if index//8 in visible_rows and normalize_name(role['name']) not in missing]

    def metrics(self):
        ratio = min(.88, self.offset/80*.22)
        top = 164 if self.boss else 108
        return dict(detected=self.rail, at_top=self.rail and self.offset == 0, at_bottom=False, ratio=ratio,
                    thumb_y=top+round(70*ratio), thumb_h=65, thumb_bottom=top+65+round(70*ratio),
                    thumb_cy=top+32+round(70*ratio), track_x1=780, track_x2=816,
                    track_y1=top, track_y2=316)

    def scroll(self, serial, _frame, *, toward_top=False, distance=80, **kwargs):
        self.test.assertEqual(serial, 'mock-device')
        self.test.assertEqual(bool(kwargs.get('boss_mode')), self.boss)
        old = self.offset
        self.offset = max(0, self.offset-int(distance)) if toward_top else min(
            self.max_offset, self.offset+int(distance))
        self.gestures.append(dict(before=old, after=self.offset, toward_top=toward_top,
                                  requested=distance, recovery=bool(kwargs.get('recovery'))))
        self.render()
        return True

    def tick(self):
        # Only complete cards captured on the original texture can prove a
        # global row index. A short second pass may expose row 2 before the
        # texture break, whereas the initial 80 px step crosses it outright.
        if self.offset < self.gap_start:
            top, bottom = self.viewport
            for row in range(6):
                center = self.first_center + self.pitch * row - self.offset
                if top <= center - 41 and center + 41 <= bottom:
                    self.allowed_coverage.add(row+1)
        action, result = super().tick()
        self.test.assertTrue(self.initial_selected <= self.app._auto_team_committed_names)
        self.test.assertFalse(result.get('team_api_coverage_complete', False))
        self.test.assertFalse(result.get('team_api_at_bottom_confirmed', False))
        self.test.assertTrue(set(result.get('team_api_covered_rows', [])) <= self.allowed_coverage,
                             'Unknown motion and rail changes cannot establish later row indices')
        return action, result


class ApiUnknownMotionRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.ApiFormationTests.setUpClass()

    def test_48_member_boss_continues_down_from_22_to_44_percent_and_picks_next_row(self):
        replay = UnknownBossRecoveryReplay(self)
        # Verify this replay actually tests an unknown motion. A trustworthy
        # texture translation would exercise a different controller branch.
        before = App._auto_team_api_scroll_observation(replay.h.frame, replay.metrics(), True)['view']
        replay.offset = 80
        replay.render()
        after = App._auto_team_api_scroll_observation(replay.h.frame, replay.metrics(), True)['view']
        self.assertEqual(TeamScrollCoverage._motion(before.astype(float), after.astype(float),
                                                  'down', 169, 96)[0], 'unknown')
        replay.offset = 0
        replay.render()
        actions = []
        for _ in range(70):
            action, result = replay.tick()
            actions.append(action or result.get('operation', ''))
            self.assertFalse(replay.app._auto_team_selection_halted,
                             f'No premature halt: {actions[-5:]}')
            self.assertFalse(any(item['toward_top'] for item in replay.gestures),
                             'Selected members and the next visible target should survive a bounded downward recovery')
            if action and '开始战斗' in action:
                break
        else:
            self.fail(f'Next-row targets were never selected: {actions[-8:]}')
        self.assertEqual(len(replay.roles), 48)
        self.assertEqual(result['team_api_expected_rows'], 6)
        self.assertEqual(replay.offset, 160)
        self.assertEqual(replay.metrics()['ratio'], .44)
        self.assertEqual(replay.app._auto_team_committed_names, set(replay.targets))
        self.assertEqual(len(replay.h.selected), 5)
        self.assertEqual(len(replay.gestures), 2)
        replay.app._start_team_preclear_burst.assert_not_called()
        replay.app._drag_team_scrollbar.assert_not_called()

    def test_repeated_unknown_motion_stops_with_unfinished_coverage_after_bounded_inputs(self):
        # Change the texture on the first movement of *both* passes, including
        # a shorter recovery pass, so neither can measure a translation from top.
        replay = UnknownBossRecoveryReplay(self, missing_visible=False, gap_start=1)
        for _ in range(420):
            _action, result = replay.tick()
            if replay.app._auto_team_selection_halted:
                break
        else:
            self.fail(f'Unmeasurable search did not stop: {replay.trace[-8:]}')
        self.assertLessEqual(len(replay.gestures), 60, 'Recovery is finite for a six-row API pool')
        # A relocation can take several accepted gestures; it is one upward
        # pass, and cannot restart upward after downward searching resumes.
        phases = [item['toward_top'] for item in replay.gestures]
        upward_passes = sum(value and (index == 0 or not phases[index-1])
                            for index, value in enumerate(phases))
        self.assertEqual(upward_passes, 1, 'Missing targets get one finite return-to-top recheck')
        self.assertEqual(replay.app._auto_team_committed_names, replay.initial_selected)
        self.assertEqual(len(replay.h.selected), 3)
        self.assertIn('未', replay.app._auto_team_selection_halt_reason)
        replay.app._start_team_preclear_burst.assert_not_called()
        replay.app._find_team_start_battle_button.assert_not_called()

    def test_short_second_pass_can_measure_row_two_before_the_unmeasurable_gap(self):
        replay = UnknownBossRecoveryReplay(self, missing_visible=False, gap_start=80)
        for _ in range(420):
            _action, result = replay.tick()
            if 2 in result.get('team_api_covered_rows', []):
                self.assertEqual(result['team_api_covered_rows'], [1, 2])
                self.assertTrue(any(item['toward_top'] for item in replay.gestures))
                self.assertTrue(any(item['requested'] == 44 and item['before'] == 0
                                    and item['after'] == 44 for item in replay.gestures))
                self.assertGreater(result['team_api_actual_scroll_moves'], 0)
                self.assertFalse(result['team_api_coverage_complete'])
                return
        self.fail('The measured short step should reveal the second row')

    def assert_one_selected_log_sequence(self, rail):
        replay = UnknownBossRecoveryReplay(self, initial_count=1,
            target_indices=(0, 8, 24, 32, 40), gap_start=160, rail=rail)
        frames = []
        selected_counts = []
        last_names = set(replay.initial_selected)
        saw_unknown_at_44 = False
        for _ in range(110):
            action, result = replay.tick()
            status = replay.app._auto_team_api_coverage.status()
            frames.append((replay.offset, status['motion'], result.get('operation', '')))
            names = set(replay.app._auto_team_committed_names)
            if names != last_names:
                selected_counts.append(len(names))
                if len(names) == 5:
                    self.assertEqual(result['team_api_covered_rows'], [1, 2])
                last_names = names
            if replay.offset == 160 and status['motion'] == 'unknown':
                saw_unknown_at_44 = True
                self.assertEqual(replay.metrics()['ratio'], .44)
                self.assertEqual(status['covered_rows'], [1, 2])
                self.assertEqual(len(names), 2)
                visible = {normalize_name(item['name']) for item in result['team_visible_targets']}
                self.assertFalse((set(replay.targets)-names) & visible)
            self.assertFalse(replay.app._auto_team_selection_halted, frames[-6:])
            self.assertFalse(any(item['toward_top'] for item in replay.gestures))
            if action and '开始战斗' in action:
                break
        else:
            self.fail(f'One-member log sequence did not finish: {frames[-8:]}')
        self.assertTrue(saw_unknown_at_44)
        self.assertEqual(selected_counts, [2, 3, 4, 5])
        self.assertEqual(replay.app._auto_team_committed_names, set(replay.targets))
        # The final frame confirms the start button on tab 3. Scanning
        # belongs to the tab on which the five members were selected.
        self.assertEqual(replay.active_tab, 3)
        self.assertEqual(status['covered_rows'], [1, 2])
        self.assertEqual(len(replay.gestures), 5)
        self.assertEqual(replay.offset, replay.max_offset)
        replay.app._start_team_preclear_burst.assert_not_called()
        return replay

    def test_one_initial_member_22_to_44_unknown_keeps_searching_later_rows_until_five(self):
        self.assert_one_selected_log_sequence(rail=True)

    def test_unknown_motion_without_rail_uses_complete_portrait_rows_to_keep_searching(self):
        self.assert_one_selected_log_sequence(rail=False)

    def test_normal_page_after_unknown_first_drag_continues_with_saved_row_distance(self):
        replay = UnknownBossRecoveryReplay(self, boss=False, first_distance=30,
            gap_start=30, target_indices=(0, 1, 2, 24, 40))
        saw_visual_search = False
        for _ in range(110):
            action, _result = replay.tick()
            status = replay.app._auto_team_api_coverage.status()
            saw_visual_search |= status['visual_search']
            self.assertFalse(replay.app._auto_team_selection_halted)
            if action and '开始战斗' in action:
                break
        else:
            self.fail('Normal-page targets in later rows were missed')
        self.assertTrue(saw_visual_search)
        self.assertEqual(replay.app._auto_team_committed_names, set(replay.targets))
        self.assertEqual(replay.gestures[0]['requested'], 30)
        self.assertTrue(all(item['requested'] == 80 and not item['toward_top']
                            for item in replay.gestures[1:]))

    def test_small_boss_row_distance_can_reach_sixth_row_after_gap(self):
        replay = UnknownBossRecoveryReplay(self, gap_start=3, first_distance=3,
            target_indices=(0, 1, 2, 24, 40), rail=False)
        replay.cfg.data['monitor']['team_scroll_row_drag_distance'] = 3
        for _ in range(850):
            action, result = replay.tick()
            self.assertFalse(replay.app._auto_team_selection_halted, result['operation'])
            if action and '开始战斗' in action:
                break
        else:
            self.fail('Small accepted movements never brought the sixth row into view')
        self.assertEqual(replay.app._auto_team_committed_names, set(replay.targets))
        self.assertTrue(all(item['requested'] == 3 and not item['toward_top']
                            for item in replay.gestures))


if __name__ == '__main__':
    unittest.main()
