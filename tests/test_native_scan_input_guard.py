"""Native automatic roster scans obey cancellation without changing manual tools."""
from types import MethodType, SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

import liming_maze_assistant as app_module
from liming_maze_assistant import App
import tests.test_boss_team_flow as controller_harness


SERIAL = 'fixture-device-a'


class NativeScanInputGuardTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((469, 833, 3), dtype=np.uint8)
        roles = [SimpleNamespace(name=name) for name in ('fixture-A', 'fixture-B')]
        engine = SimpleNamespace(team_scan_completed=False, reset_team_role_scan=Mock(),
                                 _team_accept_row=Mock())
        self.app = app = SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': dict(team_decision_source='native',
                team_scroll_entry_top_swipe_count=2, team_scroll_bottom_top_swipe_count=2,
                team_scroll_row_drag_distance=44)}, device_serial=SERIAL),
            engine=engine, adb=Mock(), capture=SimpleNamespace(screenshot=Mock(return_value=(self.frame, 'fixture'))),
            stop_event=threading.Event(), _auto_input_lock=threading.RLock(),
            _active_serial=SERIAL, _selected_serial=SERIAL,
            _recognition_paused=False, _recognition_pause_generation=0, _team_decision_generation=0,
            _team_source_change_pending=False, _auto_last_action_at=0,
            _save_monitor_config=Mock(), _team_dynamic_top_swipe_count=lambda *_args: (2, 'fixture'),
            _base_to_device=lambda _frame, x, y: (int(x), int(y)),
            _team_test_wait_stable=Mock(return_value=(self.frame, 'fixture', 0, 2)),
            _auto_team_is_boss_room=Mock(return_value=False),
            _team_test_recognize_row=Mock(return_value=dict(count=2, ready=True, roles=roles)),
            _invalidate_fast_reuse=Mock(), _reset_team_frame_stability=Mock(), _reset_auto_action_guard=Mock(),
            log=Mock())
        app.serial_var = SimpleNamespace(get=lambda: app._selected_serial)
        for name in ('_recognition_frame_current', '_automatic_team_input_guard', '_team_test_pull_to_top'):
            setattr(app, name, MethodType(getattr(App, name), app))
        app._send_automatic_input = Mock(wraps=MethodType(App._send_automatic_input, app))
        self.enterContext(patch('liming_maze_assistant.time.sleep'))
        self.enterContext(patch.object(app_module.DecisionEngine, '_team_scrollbar_metrics',
                                      return_value={'detected': False, 'ratio': 0.0}))
        self.enterContext(patch.object(app_module.DecisionEngine, '_team_reset_button_visible', return_value=False))

    def cancel(self, kind):
        app = self.app
        if kind == 'pause':
            app._recognition_paused = True
        elif kind == 'stop':
            app.stop_event.set()
        elif kind == 'source':
            app._team_source_change_pending = True
        elif kind == 'foreign_serial':
            app._active_serial = 'fixture-other-device'
        elif kind == 'pause_generation':
            app._recognition_pause_generation += 1
        elif kind == 'source_generation':
            app._team_decision_generation += 1
        elif kind == 'device_change':
            app._active_serial = app._selected_serial = 'fixture-other-device'
        else:
            raise AssertionError(kind)

    def run_scan(self):
        return App._auto_team_run_page11_sequence_scan(self.app, SERIAL)

    def test_four_cancelled_automatic_entry_conditions_never_swipe_or_publish_completed_scan(self):
        for condition in ('pause', 'stop', 'source', 'foreign_serial'):
            with self.subTest(condition=condition):
                self.app._recognition_paused = False
                self.app.stop_event.clear()
                self.app._team_source_change_pending = False
                self.app._active_serial = SERIAL
                self.cancel(condition)
                with self.assertRaises(app_module.AutomaticTeamInputCancelled):
                    self.run_scan()
                self.app.adb.swipe.assert_not_called()
                self.app.engine._team_accept_row.assert_not_called()
                self.assertFalse(self.app.engine.team_scan_completed)
                self.assertEqual(self.app._auto_last_action_at, 0)

    def test_generation_or_device_change_after_first_swipe_stops_remaining_swipes_and_completion(self):
        for condition in ('pause_generation', 'source_generation', 'device_change'):
            with self.subTest(condition=condition):
                self.app._active_serial = self.app._selected_serial = SERIAL
                self.app.adb.swipe.reset_mock()
                self.app.adb.swipe.side_effect = lambda *_args, kind=condition: self.cancel(kind)
                with self.assertRaises(app_module.AutomaticTeamInputCancelled):
                    self.run_scan()
                self.assertEqual(self.app.adb.swipe.call_count, 1)
                self.app.engine._team_accept_row.assert_not_called()
                self.assertFalse(self.app.engine.team_scan_completed)

    def test_cancel_arriving_during_recognition_cannot_commit_a_short_row_or_report_bottom(self):
        row = self.app._team_test_recognize_row.return_value
        def recognize(*_args, **_kwargs):
            self.cancel('source_generation')
            return row
        self.app._team_test_recognize_row.side_effect = recognize
        with self.assertRaises(app_module.AutomaticTeamInputCancelled):
            self.run_scan()
        self.app.engine._team_accept_row.assert_not_called()
        self.assertFalse(self.app.engine.team_scan_completed)

    def test_generation_change_during_coordinate_preparation_blocks_the_prepared_swipe(self):
        def coordinates(_frame, x, y):
            self.cancel('pause_generation')
            return int(x), int(y)
        self.app._base_to_device = coordinates
        with self.assertRaises(app_module.AutomaticTeamInputCancelled):
            self.run_scan()
        self.app.adb.swipe.assert_not_called()
        self.app.engine._team_accept_row.assert_not_called()
        self.assertFalse(self.app.engine.team_scan_completed)

    def test_manual_calibration_still_swipes_from_idle_even_with_old_monitor_cancellation_flags(self):
        self.app.stop_event.set()
        self.app._recognition_paused = True
        self.app._team_source_change_pending = True
        self.app._active_serial = 'previous-monitor-device'
        frame, backend, _ratio, _reset = App._team_test_pull_to_top(self.app, SERIAL)
        self.assertIs(frame, self.frame)
        self.assertEqual(backend, 'fixture')
        self.assertEqual(self.app.adb.swipe.call_count, 2)
        self.app._send_automatic_input.assert_not_called()

    def test_automatic_row_drag_rejection_is_cancellation_and_never_false_bottom(self):
        self.app._recognition_paused = True
        with self.assertRaises(app_module.AutomaticTeamInputCancelled):
            App._drag_team_scrollbar(self.app, SERIAL, self.frame, automatic=True)
        self.app.adb.swipe.assert_not_called()
        self.assertFalse(self.app.engine.team_scan_completed)

    def test_fresh_scan_after_cancellation_resumes_and_can_confirm_real_short_final_row(self):
        self.app._recognition_paused = True
        with self.assertRaises(app_module.AutomaticTeamInputCancelled):
            self.run_scan()
        self.app._recognition_paused = False
        self.app._recognition_pause_generation += 1
        summary = self.run_scan()
        self.assertEqual(summary['total'], 2)
        self.assertTrue(self.app.engine.team_scan_completed)
        self.assertEqual(self.app.adb.swipe.call_count, 2)
        self.app.engine._team_accept_row.assert_called_once()

    def test_fast_pause_resume_generation_change_mid_batch_only_reports_first_sent_character(self):
        row_plan = {'global_row': 1, 'items': [
            {'name': name, 'col': col, 'center': (80+col*90, 145)}
            for col, name in enumerate(('fixture-A', 'fixture-B', 'fixture-C'), 1)]}
        def pause_then_resume(*_args):
            self.app._recognition_paused = True
            self.app._recognition_pause_generation += 1
            self.app._recognition_paused = False
            self.app._recognition_pause_generation += 1
        self.app.adb.tap.side_effect = pause_then_resume
        sent = App._auto_team_batch_tap_row(self.app, SERIAL, self.frame, row_plan)
        self.assertEqual(sent, ['fixture-A'])
        self.assertEqual(self.app.adb.tap.call_count, 1)
        self.assertFalse(self.app._recognition_paused)
        self.assertEqual(self.app._recognition_pause_generation, 2)
        self.assertIsNone(self.app._auto_pending_click)


class NativeScanCancellationControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        controller_harness.BossTeamFlowTests.setUpClass()

    def test_controller_cancel_does_not_mark_done_halt_or_spend_retry_and_next_frame_can_resume(self):
        flow = controller_harness.BossTeamFlowTests()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow.ready_for_selection()
        app = flow.app
        app.engine.reset_team_role_scan()
        app._auto_team_page11_scan_done = False
        app._auto_team_page11_scan_summary = {}
        app._auto_team_full_retry_count = 1
        app._auto_team_run_page11_sequence_scan = Mock(side_effect=app_module.AutomaticTeamInputCancelled('fixture pause'))
        result = flow.control(1)
        self.assertFalse(app._auto_team_page11_scan_done)
        self.assertFalse(app.engine.team_scan_completed)
        self.assertFalse(app._auto_team_selection_halted)
        self.assertEqual(app._auto_team_full_retry_count, 1)
        self.assertNotIn('安全停止', result['operation'])
        app._auto_team_run_page11_sequence_scan.side_effect = flow.scan
        flow.control(1)
        self.assertTrue(app._auto_team_page11_scan_done)
        self.assertTrue(app.engine.team_scan_completed)
        self.assertEqual(app._auto_team_full_retry_count, 1)

    def test_cancelled_batch_return_to_top_preserves_members_and_retries_position_before_clicking(self):
        helper_fixture = NativeScanInputGuardTests()
        helper_fixture.setUp()
        self.addCleanup(helper_fixture.doCleanups)
        app = helper_fixture.app
        vars(app).update(
            _auto_team_batch_plan_ready=False, _auto_team_multi_boss_mode=False,
            _auto_team_full_retry_count=1, _auto_team_selected_names={'fixture-A'},
            _auto_team_committed_names={'fixture-A'}, _auto_team_selection_halted=False,
            _auto_team_build_batch_plan=Mock(return_value=([
                {'global_row': 1, 'items': [{'col': 1, 'name': 'fixture-B'}]}], [])),
            _team_test_pull_to_top=Mock(side_effect=app_module.AutomaticTeamInputCancelled('fixture pause')),
            _auto_team_schedule_full_rescan=Mock(), _reset_team_frame_stability=Mock(), log=Mock())
        result = {'team_selected_names': ['fixture-A']}
        App._auto_team_batch_selection_step(app, SERIAL, None, result, ['fixture-A', 'fixture-B'], False)
        self.assertEqual(app._auto_team_selected_names, {'fixture-A'})
        self.assertEqual(app._auto_team_committed_names, {'fixture-A'})
        self.assertFalse(app._auto_team_selection_halted)
        self.assertEqual(app._auto_team_full_retry_count, 1)
        app._auto_team_schedule_full_rescan.assert_not_called()
        self.assertFalse(app._auto_team_batch_plan_ready)
        app._team_test_pull_to_top.side_effect = None
        App._auto_team_batch_selection_step(app, SERIAL, None, {}, ['fixture-A', 'fixture-B'], False)
        self.assertEqual(app._team_test_pull_to_top.call_count, 2)
        self.assertEqual(app._auto_team_batch_current_row, 1)


if __name__ == '__main__':
    unittest.main()
