"""Native scans need physical progress/bottom proof, never just a failed drag."""
from types import MethodType
import threading
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App, AutomaticTeamInputCancelled, DecisionEngine
import tests.test_team_test_boss_continuity as canvas_fixture


class NativeScanBottomEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        canvas_fixture.BossSingleRowContinuityTests.setUpClass()

    def native(self, *, total=19, distance=80, origin=157):
        fixture = canvas_fixture.BossSingleRowContinuityTests()
        app, state, render = fixture.make_app(total=total, distance=distance, origin=origin)
        app.cfg.data['monitor']['team_decision_source'] = 'native'
        app._active_serial = 'offline-boss-device'
        app.stop_event = threading.Event()
        app._auto_input_lock = threading.RLock()
        app._recognition_paused = app._team_source_change_pending = False
        app._recognition_pause_generation = app._team_decision_generation = 0
        app.engine.reset_team_role_scan()
        app._get_team_test_engine = Mock(side_effect=AssertionError('formal scan must not use manual engine'))
        return app, state, render

    def scan(self, app, render):
        return App._auto_team_scan_boss_simple(app, 'offline-boss-device', app.engine, render())

    def test_real_nineteen_card_canvas_scans_all_rows_without_mutating_manual_session(self):
        app, state, render = self.native()
        manual_rows = list(app._team_test_seq_rows)
        result = self.scan(app, render)
        self.assertEqual(result['total'], 19)
        self.assertEqual(len(result['rows']), 3)
        self.assertEqual(state['requests'], [80,80])
        self.assertTrue(app.engine.team_scan_completed)
        self.assertEqual(app._team_test_seq_rows, manual_rows)
        app._get_team_test_engine.assert_not_called()

    def test_real_fortythree_card_canvas_scans_six_rows(self):
        app, _state, render = self.native(total=43)
        result = self.scan(app, render)
        self.assertEqual((result['total'], len(result['rows'])), (43,6))
        self.assertTrue(app.engine.team_scan_completed)

    def test_120_request_cannot_skip_middle_eight_and_complete_last_three(self):
        app, state, render = self.native(distance=120)
        with self.assertRaisesRegex(RuntimeError, '跳过.*第2行'):
            self.scan(app, render)
        self.assertEqual(state['requests'], [120])
        self.assertEqual(len(app.engine.team_seen_roles), 8)
        self.assertFalse(app.engine.team_scan_completed)

    def test_not_sent_drag_is_not_bottom_even_if_last_frame_has_a_bottom_thumb(self):
        app, _state, render = self.native()
        app._drag_team_scrollbar = Mock(return_value=(False, {}, 0, 0))
        with self.assertRaisesRegex(RuntimeError, '未形成有效输入'):
            self.scan(app, render)
        self.assertFalse(app.engine.team_scan_completed)

    def test_two_accepted_but_ineffective_drags_at_top_stop_unfinished(self):
        app, _state, render = self.native()
        app._drag_team_scrollbar = Mock(return_value=(True, {}, 235, 155))
        with self.assertRaisesRegex(RuntimeError, '未确认真实底部'):
            self.scan(app, render)
        self.assertEqual(app._drag_team_scrollbar.call_count, 2)
        self.assertFalse(app.engine.team_scan_completed)

    def test_exact_full_last_row_at_real_bottom_still_finishes_after_two_static_probes(self):
        app, _state, render = self.native(total=16)
        result = self.scan(app, render)
        self.assertEqual(result['total'], 16)
        self.assertTrue(app.engine.team_scan_completed)
        self.assertEqual(app._drag_team_scrollbar.call_count, 3)

    def test_unstable_after_drag_never_publishes_completion(self):
        app, _state, render = self.native()
        app._team_test_wait_stable = Mock(side_effect=lambda *_args, **_kw: (render(), 'fixture', 10., 0))
        with self.assertRaisesRegex(RuntimeError, '尚未稳定'):
            self.scan(app, render)
        self.assertFalse(app.engine.team_scan_completed)

    def short_frame(self, app, render, *, rail):
        frame = render()
        frame[156:243,328:780] = 237
        frame[243:325,40:780] = 237
        if not rail:
            frame[148:326,780:816] = 237
        return frame

    def test_short_row_with_detected_rail_not_at_bottom_cannot_complete(self):
        app, _state, render = self.native()
        short = self.short_frame(app, render, rail=True)
        with self.assertRaisesRegex(RuntimeError, '滚动条仍未到底'):
            self.scan(app, lambda: short)
        self.assertFalse(app.engine.team_scan_completed)

    def test_true_short_list_without_a_scrollbar_can_still_finish(self):
        app, _state, render = self.native()
        short = self.short_frame(app, render, rail=False)
        result = self.scan(app, lambda: short)
        self.assertEqual(result['total'], 3)
        self.assertTrue(app.engine.team_scan_completed)
        app._drag_team_scrollbar.assert_not_called()

    def test_pause_after_first_input_cancels_before_next_row_commit(self):
        app, _state, render = self.native()
        original = app._drag_team_scrollbar.side_effect
        def pause(*args, **kwargs):
            result = original(*args, **kwargs)
            app._recognition_paused = True
            return result
        app._drag_team_scrollbar.side_effect = pause
        with self.assertRaises(AutomaticTeamInputCancelled):
            self.scan(app, render)
        self.assertEqual(len(app.engine.team_seen_roles), 8)
        self.assertFalse(app.engine.team_scan_completed)

    def normal(self):
        fixture = canvas_fixture.fixtures.TeamTestRealFixtureTests()
        fixture.setUp()
        app = fixture.app
        app._team_test_single_row_layout = False
        frame = fixture.frames['team_setup_selected_dark.png'].copy()
        first = App._team_test_first_complete_row(app, frame)
        app._team_test_seq_rows = [first]
        app._team_test_seq_completed = False
        for name in ('_team_test_overlap_identity_check', '_team_test_accept_seq_row', '_team_test_seq_summary'):
            setattr(app, name, MethodType(getattr(App,name), app))
        app._team_test_row_identity_sequence = App._team_test_row_identity_sequence
        app.capture = Mock(screenshot=Mock(return_value=(frame,'fixture')))
        app._drag_team_scrollbar = Mock(return_value=(True, {}, 235, 155))
        app._team_test_wait_stable = Mock(return_value=(frame,'fixture',0.,2))
        return app

    def test_normal_manual_failed_input_never_completes(self):
        app = self.normal()
        app._drag_team_scrollbar.return_value = False, {}, 0, 0
        with self.assertRaisesRegex(RuntimeError, '未形成有效输入'):
            App._team_test_scan_next_row_worker(app, 'offline')
        self.assertFalse(app._team_test_seq_completed)

    def test_normal_manual_unchanged_mid_rail_is_unfinished(self):
        app = self.normal()
        with patch.object(DecisionEngine, '_team_reset_button_visible', return_value=False), \
                patch.object(DecisionEngine, '_team_scrollbar_metrics', return_value={'detected':True,'at_bottom':False}):
            with self.assertRaisesRegex(RuntimeError, '未确认到底'):
                App._team_test_scan_next_row_worker(app, 'offline')
        self.assertFalse(app._team_test_seq_completed)

    def test_normal_manual_bottom_cannot_drop_unaccepted_second_row(self):
        app = self.normal()
        with patch.object(DecisionEngine, '_team_reset_button_visible', return_value=False), \
                patch.object(DecisionEngine, '_team_scrollbar_metrics', return_value={'detected':True,'at_bottom':True}):
            _frame, first = App._team_test_scan_next_row_worker(app, 'offline')
            self.assertEqual(first['total_count'], 16)
            self.assertFalse(first['scan_completed'])
            _frame, final = App._team_test_scan_next_row_worker(app, 'offline')
        self.assertEqual(final['total_count'],16)
        self.assertTrue(final['scan_completed'])


if __name__ == '__main__':
    unittest.main()
