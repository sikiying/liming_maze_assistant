"""Display skipped-controller frames without inventing zero coverage or owners."""
from copy import deepcopy
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App
from team_scroll_coverage import TeamScrollCoverage
import tests.test_api_coverage_session as coverage_fixture


class CoverageDiagnosticSnapshotTests(unittest.TestCase):
    def setUp(self):
        fixture = coverage_fixture.ApiCoverageSessionTests()
        self.app, self.tracker = fixture.app()
        self.app.cfg = SimpleNamespace(device_serial=fixture.serial, data={'monitor': {}})
        self.app._active_serial = fixture.serial
        self.app._auto_team_api_search_swipes = 8
        self.app.ui_queue = queue.Queue()
        self.app.log = Mock()
        self.app._last_diag_state = 'team_setup'
        self.app._last_diag_operation = ''
        self.app._last_team_diag_signature = None
        self.frame = np.zeros((469, 833, 3), dtype=np.uint8)
        self.result = dict(state='team_setup', team_api_roster=True,
            team_api_run_token='same-run', team_api_battle_key=(42,111,770110101),
            team_target_names=list(fixture.targets), team_frame_stable=True,
            team_api_total_role_count=43, team_api_expected_rows=6,
            team_api_covered_rows=[], team_api_coverage_complete=False,
            team_api_roster_complete=True, team_scrollbar_detected=False,
            team_scroll_ratio=0.)
        self.metrics = self.enterContext(patch('liming_maze_assistant.DecisionEngine._team_scrollbar_metrics',
            return_value=dict(detected=True, ratio=.75, at_bottom=False, thumb_cy=260, thumb_h=35)))

    def publish(self, result=None):
        App._queue_result(self.app, self.frame, self.result if result is None else result)
        kind, frame, result = self.app.ui_queue.get_nowait()
        self.assertEqual(kind, 'result')
        self.assertIs(frame, self.frame)
        return result

    def log(self, result):
        App._log_result_diagnostics(self.app, result)
        return '\n'.join(call.args[0] for call in self.app.log.call_args_list)

    def test_analyzer_defaults_on_skipped_controller_frames_keep_matching_six_row_proof(self):
        original = deepcopy(self.result)
        before = self.tracker.status()
        with patch.object(self.tracker, 'observe', side_effect=AssertionError('display cannot advance tracker')):
            for _ in range(3):
                display = self.publish(dict(self.result))
                self.assertTrue(display['team_api_coverage_observed'])
                self.assertEqual(display['team_api_covered_rows'], [1,2,3,4,5,6])
                self.log(display)
        self.assertEqual(self.result, original)
        self.assertEqual(self.tracker.status(), before)
        self.assertEqual(self.app.log.call_count, 1)
        text = self.app.log.call_args.args[0]
        self.assertIn('（6/6）', text)
        self.assertNotIn('（0/6）', text)
        self.assertIn('位置=75%', text)

    def test_every_owner_dimension_blocks_old_progress(self):
        for field in ('serial', 'bound', 'run', 'battle', 'targets', 'boss', 'pause', 'decision'):
            with self.subTest(field=field):
                self.setUpCaseOwner()
                result = dict(self.result)
                if field == 'serial': self.app._active_serial = 'other-device'
                elif field == 'bound': self.app.cfg.device_serial = 'other-device'
                elif field == 'run': result['team_api_run_token'] = 'other-run'
                elif field == 'battle': result['team_api_battle_key'] = (42,112,770110102)
                elif field == 'targets': result['team_target_names'] = ['other-target']
                elif field == 'boss': self.app._auto_team_boss_layout = True
                elif field == 'pause': self.app._recognition_pause_generation = 1
                elif field == 'decision': self.app._team_decision_generation = 1
                display = self.publish(result)
                self.assertFalse(display['team_api_coverage_observed'])
                self.assertFalse(display['team_api_scrollbar_observed'])
                self.assertEqual(display['team_api_covered_rows'], [])

    def setUpCaseOwner(self):
        self.app._active_serial = self.app.cfg.device_serial = 'synthetic-device'
        self.app._auto_team_boss_layout = False
        self.app._recognition_pause_generation = self.app._team_decision_generation = 0

    def test_missing_observation_is_unknown_not_measured_zero_or_no_scrollbar(self):
        self.app._auto_team_api_coverage = None
        display = self.publish()
        text = self.log(display)
        self.assertIn('实际覆盖行=尚未观测', text)
        self.assertIn('滚动条=尚未观测，位置=尚未观测', text)
        self.assertIn('列表扫描完成=尚未观测', text)
        self.assertNotIn('（0/6）', text)
        self.assertNotIn('位置=0%', text)
        self.metrics.assert_not_called()

    def test_real_unanchored_tracker_still_reports_zero_and_reason(self):
        self.app._auto_team_api_coverage = TeamScrollCoverage(43)
        display = self.publish()
        text = self.log(display)
        self.assertTrue(display['team_api_coverage_observed'])
        self.assertIn('（0/6）', text)
        self.assertIn('顶部行定位未确认', text)

    def test_snapshot_is_immutable_after_tracker_changes_and_old_owner_is_not_logged(self):
        display = self.publish()
        self.tracker._seen.clear()
        self.assertEqual(display['team_api_covered_rows'], [1,2,3,4,5,6])
        self.app._auto_team_api_coverage_context = ('other-device', 'other-run', (1,2,3),
                                                  ('other-target',), False, 0, 0)
        self.app._active_serial = self.app.cfg.device_serial = 'other-device'
        self.log(display)
        self.app.log.assert_not_called()

    def test_no_scrollbar_measurement_does_not_print_a_fake_zero_percent_position(self):
        self.metrics.return_value = dict(detected=False, ratio=0)
        text = self.log(self.publish())
        self.assertIn('滚动条=无，位置=未检出滑块', text)
        self.assertNotIn('位置=0%', text)

    def test_fresh_thumb_alone_cannot_promote_controller_bottom_confirmation(self):
        self.metrics.return_value = dict(detected=True, at_bottom=True, ratio=1)
        display = self.publish()
        self.assertTrue(display['team_scrollbar_at_bottom'])
        self.assertFalse(display['team_api_at_bottom_confirmed'])

    def test_controller_confirmed_bottom_without_a_scrollbar_is_preserved(self):
        self.metrics.return_value = dict(detected=False, at_bottom=False, ratio=0)
        display = self.publish(dict(self.result, team_api_at_bottom_confirmed=True))
        self.assertTrue(display['team_api_at_bottom_confirmed'])
        self.assertFalse(display['team_scrollbar_at_bottom'])

    def test_current_frame_proof_with_missing_quest_is_kept_but_cannot_be_borrowed(self):
        self.metrics.return_value.update(at_top=True, ratio=0.)
        result = dict(self.result, team_api_battle_key=(42,111,None),
                      team_api_visible_rows=[dict(top=110,bottom=192,count=8,complete=True),
                                             dict(top=206,bottom=288,count=8,complete=True)],
                      team_api_row_pitch=96)
        App._auto_team_api_observe_coverage(self.app, 'synthetic-device', self.frame, result,
                                          tuple(result['team_target_names']))
        current = self.publish(result)
        self.assertTrue(current['team_api_coverage_observed'])
        self.assertEqual(current['team_api_covered_rows'], [1,2])
        reused = self.publish(dict(result))
        self.assertFalse(reused['team_api_coverage_observed'])

    def drain(self):
        self.app._consume_pending_autopcr_route_ui = Mock()
        self.app.update_result_ui = Mock()
        self.app.after = Mock()
        with patch.object(App, '_poll_shared_lanly_gpu'), patch.object(App, '_poll_device_refresh'), \
                patch.object(App, '_poll_automatic_login'):
            App.poll_queue(self.app)

    def test_queue_drain_rejects_old_device_before_overwriting_latest_frame(self):
        old = self.publish()
        self.app.ui_queue.put(('result', self.frame, old))
        sentinel = object()
        self.app.latest_frame = self.app.latest_analysis = sentinel
        self.app._active_serial = self.app.cfg.device_serial = 'other-device'
        self.drain()
        self.assertIs(self.app.latest_frame, sentinel)
        self.assertIs(self.app.latest_analysis, sentinel)
        self.app.update_result_ui.assert_not_called()

    def test_new_same_device_pending_owner_is_not_discarded_because_old_tracker_exists(self):
        pending = self.publish(dict(self.result, team_api_run_token='new-run'))
        self.app.ui_queue.put(('result', self.frame, pending))
        self.drain()
        self.assertIs(self.app.latest_analysis, pending)
        self.app.update_result_ui.assert_called_once_with(self.frame, pending)

    def test_diagnostic_failure_does_not_block_the_result_queue(self):
        self.metrics.side_effect = RuntimeError('fixture CV unavailable')
        display = self.publish()
        self.assertFalse(display['team_api_coverage_observed'])
        self.assertIn('暂不可用', display['team_api_coverage_reason'])
        self.app.ui_queue.put(('result', self.frame, display))
        sentinel = object()
        self.app.latest_frame = self.app.latest_analysis = sentinel
        self.app._active_serial = self.app.cfg.device_serial = 'other-device'
        self.drain()
        self.assertIs(self.app.latest_frame, sentinel)
        self.app.update_result_ui.assert_not_called()


if __name__ == '__main__':
    unittest.main()
