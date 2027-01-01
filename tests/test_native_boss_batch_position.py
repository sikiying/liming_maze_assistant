"""Native Boss batch taps require the current planned portrait row."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from liming_maze_assistant import App, AutomaticTeamInputCancelled, normalize_name
from tests import test_team_test_boss_continuity as canvas
from tests.test_boss_real_fixture_api import real_app


class NativeBossBatchPositionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        canvas.BossSingleRowContinuityTests.setUpClass()

    def make_case(self, target_index=8, distance=80, actual_move=True, total=19):
        helper = canvas.BossSingleRowContinuityTests()
        original, state, render = helper.make_app(total=total, distance=distance)
        cfg, engine = original.cfg, original.engine
        cfg.data['monitor']['team_decision_source'] = 'native'
        cfg.data['monitor']['team_scroll_row_drag_distance'] = distance
        app = real_app(cfg, engine)
        desired = normalize_name(cfg.data['roles'][target_index]['name'])
        rows = []
        offsets = (0, 80, 109) if total == 19 else (0, 80, 160, 240, 320, 397)
        for global_row, offset in enumerate(offsets, 1):
            state['offset'] = offset
            frame = render()
            centers = [center for center, _patch, _rect in App._team_test_single_row_candidates(engine, frame)]
            row_id = min(engine.team_grid_position(center)[0] for center in centers)
            rows.append(app._team_test_recognize_row(frame, row_id, global_row, complete_centers=centers))
        state['offset'] = 0
        app._auto_team_page11_scan_summary = {'boss_mode': True, 'rows': rows}
        plan, missing = app._auto_team_build_batch_plan([desired])
        self.assertEqual(missing, [])
        vars(app).update(_auto_team_batch_plan_ready=True, _auto_team_batch_plan=plan,
            _auto_team_batch_cursor=0, _auto_team_batch_current_row=1,
            _auto_team_batch_pending_names=[], _auto_team_multi_boss_mode=False,
            _auto_team_committed_names=set(), _auto_team_selected_names=set(),
            _auto_team_confirmed_slot_count=0, _auto_team_selection_halted=False,
            _auto_team_selection_halt_reason='')
        app._base_to_device = lambda _frame, x, y: (int(x), int(y))
        app._reset_team_frame_stability = Mock()
        app._invalidate_fast_reuse = Mock()
        app._reset_auto_action_guard = Mock()
        app._auto_team_schedule_full_rescan = Mock(return_value=False)
        app._auto_team_batch_row_visual_ok = Mock(side_effect=AssertionError('Boss must not check a previous row'))
        state['selected'] = []

        def drag(*_args, **_kwargs):
            if actual_move:
                state['offset'] = min(state['max_offset'], state['offset']+distance)
            return True, {}, 250, 250-distance

        def tap(_serial, x, y):
            row = int((y+state['offset']-157)//96)
            column = min(range(8), key=lambda c: abs(x-(95+round(91.7*c))))
            index = row*8+column
            if 0 <= index < total and 157+96*row <= y+state['offset'] < 242+96*row:
                state['selected'].append(normalize_name(cfg.data['roles'][index]['name']))

        app._drag_team_scrollbar = Mock(side_effect=drag)
        app.adb.tap.side_effect = tap
        app._find_team_start_battle_button = Mock(return_value=((733, 397), 1., 'fixture'))
        app._auto_tap_base = Mock(return_value=False)
        return SimpleNamespace(app=app, state=state, render=render, target=desired)

    def tick(self, case):
        result = {'team_selected_names': list(case.state['selected']),
                  'team_selected_slot_count': len(case.state['selected']), 'team_frame_stable': True}
        return App._auto_team_batch_selection_step(case.app, 'offline-fixture', case.render().copy(),
                                                   result, [case.target], False)

    def assert_selected(self, case, max_ticks=30):
        for _ in range(max_ticks):
            self.tick(case)
            self.assertTrue(set(case.state['selected']) <= {case.target}, 'A different physical card was tapped')
            self.assertFalse(case.app._auto_team_selection_halted, case.app._auto_team_selection_halt_reason)
            if case.state['selected']:
                break
        else:
            self.fail('The actual target row was never selected')
        self.assertEqual(case.state['selected'], [case.target])

    def test_first_row_is_checked_and_clicked_without_a_scroll(self):
        case = self.make_case(target_index=0)
        self.assert_selected(case)
        case.app._drag_team_scrollbar.assert_not_called()

    def test_custom_small_and_80px_steps_use_current_card_centers(self):
        for distance in (3, 12, 30, 80):
            with self.subTest(distance=distance):
                case = self.make_case(distance=distance)
                self.assert_selected(case)
                self.assertLessEqual(case.app._drag_team_scrollbar.call_count, 8)

    def test_120px_step_can_select_the_actual_last_row_without_requiring_previous_identity(self):
        case = self.make_case(target_index=16, distance=120)
        self.assert_selected(case)
        self.assertEqual(case.state['offset'], 109)

    def test_accepted_but_unmoved_gestures_stop_without_tapping_the_old_row(self):
        case = self.make_case(actual_move=False)
        for _ in range(8):
            self.tick(case)
            if case.app._auto_team_selection_halted:
                break
        self.assertTrue(case.app._auto_team_selection_halted)
        self.assertEqual(case.app._auto_team_batch_current_row, 1)
        self.assertLessEqual(case.app._drag_team_scrollbar.call_count, 3)
        case.app.adb.tap.assert_not_called()
        case.app._auto_team_schedule_full_rescan.assert_not_called()

    def test_wrong_initial_row_cannot_be_tapped_as_saved_first_row(self):
        case = self.make_case(target_index=0, actual_move=False)
        case.state['offset'] = 80
        for _ in range(8):
            self.tick(case)
            if case.app._auto_team_selection_halted:
                break
        self.assertTrue(case.app._auto_team_selection_halted)
        case.app.adb.tap.assert_not_called()

    def test_three_pixel_steps_reach_the_sixth_row_without_exhausting_a_row_count_budget(self):
        case = self.make_case(target_index=40, distance=3, total=43)
        self.assert_selected(case, max_ticks=180)
        self.assertEqual(case.state['offset'], 397)
        self.assertEqual(case.app._drag_team_scrollbar.call_count, 133)

    def test_one_wrong_target_column_cannot_hide_inside_an_otherwise_matching_row(self):
        case = self.make_case(target_index=0, actual_move=False)
        original_render = case.render
        def changed_target_card():
            frame = original_render()
            frame[157:242, 53:138] = canvas.BossSingleRowContinuityTests.cards[8][1]
            return frame
        case.render = changed_target_card
        row_plan = case.app._auto_team_batch_plan[0]
        centers = [center for center, _patch, _rect in
                   App._team_test_single_row_candidates(case.app.engine, case.render())]
        current = case.app._team_test_visual_row_signature(case.render(), 2,
            eng=case.app.engine, complete_centers=centers)
        similarity, count = case.app.engine._team_row_signature_similarity(current, row_plan['signature'])
        self.assertEqual(count, 8)
        self.assertGreaterEqual(similarity, .88, 'The average row check alone accepts this near match')
        for _ in range(8):
            self.tick(case)
            if case.app._auto_team_selection_halted:
                break
        self.assertTrue(case.app._auto_team_selection_halted)
        case.app.adb.tap.assert_not_called()

    def test_cancelled_search_input_keeps_the_budget_and_can_resume(self):
        case = self.make_case()
        accepted = case.app._drag_team_scrollbar.side_effect
        case.app._drag_team_scrollbar.side_effect = AutomaticTeamInputCancelled('fixture pause')
        self.tick(case)
        self.assertEqual(case.app._auto_team_batch_boss_probe['swipes'], 0)
        self.assertFalse(case.app._auto_team_selection_halted)
        case.app.adb.tap.assert_not_called()
        case.app._drag_team_scrollbar.side_effect = accepted
        self.assert_selected(case)


if __name__ == '__main__':
    unittest.main()
