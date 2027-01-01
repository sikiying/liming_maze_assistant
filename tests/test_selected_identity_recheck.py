"""Check selected identities and bound recovery after a confirmed wrong selection."""
import queue
import tempfile
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
import threading
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App
from multi_instance import ProfileStore
import tests.test_team_identity_commit as identity_harness


class SelectedIdentityRecheckTests(unittest.TestCase):
    def setUp(self):
        self.app, self.targets = identity_harness.TeamIdentityCommitTests().app(pending=True)
        self.app._auto_team_api_scroll_page = Mock()
        self.app._auto_tap_base = Mock()
        self.now = 100.
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.now))

    def frame(self):
        return np.zeros((469, 833, 3), dtype=np.uint8)

    def result(self, wrong='X', slot=5):
        names = ['A', 'B', 'C', 'D', wrong]
        return dict(team_api_run_token='run-a', team_selected_slot_count=5, team_selected_names=names,
                    team_frame_stable=True, team_selected_observations=[
                        dict(name=name, slot=slot if index == 5 else index, score=.86, gap=.07)
                        for index, name in enumerate(names, 1)])

    def step(self, result=None, frame=None):
        result = self.result() if result is None else result
        self.now += .2
        App._auto_team_api_selection_step(self.app, 'device-a', self.frame() if frame is None else frame,
                                          result, self.targets, False)
        return result

    def observe(self, result=None, frame=None, *, serial='device-a', targets=None):
        result = self.result() if result is None else result
        confirmed = App._team_identity_conflict_confirmed(
            self.app, serial, self.frame() if frame is None else frame, result,
            self.targets if targets is None else targets, {'X'})
        return confirmed, result

    def test_one_wrong_observation_cannot_commit_pending_role_scroll_or_permanently_halt(self):
        result = self.step()
        self.assertTrue(result['team_identity_conflict_pending'])
        self.assertEqual(result['team_identity_conflict_hits'], 1)
        self.assertFalse(self.app._auto_team_selection_halted)
        self.assertNotIn('E', self.app._auto_team_committed_names)
        self.assertEqual(self.app._auto_team_confirmed_slot_count, 4)
        self.assertEqual(self.app._auto_team_api_pending_names, ('E',))
        self.app._auto_team_start_battle.assert_not_called()
        self.app._auto_team_schedule_full_rescan.assert_not_called()
        self.app._auto_team_api_scroll_page.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_three_independent_stable_observations_confirm_wrong_member_without_starting(self):
        for expected in (1, 2):
            result = self.step()
            self.assertEqual(result['team_identity_conflict_hits'], expected)
            self.assertFalse(self.app._auto_team_selection_halted)
        result = self.step()
        self.assertEqual(result['team_identity_conflict_hits'], 3)
        self.assertTrue(self.app._auto_team_selection_halted)
        self.assertNotIn('E', self.app._auto_team_committed_names)
        self.app._auto_team_start_battle.assert_not_called()
        self.app._auto_team_api_scroll_page.assert_not_called()

    def confirm_for_recovery(self):
        app = self.app
        app.cfg = SimpleNamespace(data={'monitor': {}})
        app.stop_event = threading.Event()
        app.engine = SimpleNamespace(_shop_page_visual_dual_anchor=Mock(return_value=(False, 0, 0, '')),
                                     reset_team_visible_confirmation=Mock(), reset_team_role_scan=Mock(),
                                     special_equipment_done=True)
        app._auto_team_click_failures = {}
        app._auto_team_preclear_done = True
        app._auto_ex_direct_start_without_counter = True
        app._auto_team_start_tab_pending = True
        app._reset_team_frame_stability = MethodType(App._reset_team_frame_stability, app)
        app._prepare_retry_reteam = MethodType(App._prepare_retry_reteam, app)
        app._auto_team_schedule_full_rescan = Mock(wraps=MethodType(App._auto_team_schedule_full_rescan, app))
        for _ in range(3):
            self.step()

    def recover(self, *, frame=None, **fields):
        result = dict(self.result(), state='team_setup', team_api_roster=True, auto_page_stable=True,
                      auto_state_confirmed=True, auto_wait_ready=True, auto_click_retry_ready=True)
        result.update(fields)
        App._auto_control(self.app, 'device-a', self.frame() if frame is None else frame, result)
        return result

    def test_fresh_authorized_editor_rebuilds_once_then_repeated_wrong_team_stops_monitor(self):
        self.confirm_for_recovery()
        app = self.app
        self.recover(frame=app._team_identity_recovery_pending['frame'])
        self.recover(team_frame_stable=False)
        self.recover(auto_click_retry_ready=False)
        app._auto_team_schedule_full_rescan.assert_not_called()
        self.assertIn('清空到0/5', self.recover()['operation'])
        app.engine.reset_team_role_scan.assert_called_once()
        self.assertFalse(app._auto_team_preclear_done)
        self.assertIsNone(app._auto_team_api_coverage)
        self.assertFalse(app._auto_team_committed_names)
        self.assertFalse(app._auto_team_confirmed_slot_count)
        self.assertFalse(app.engine.special_equipment_done)
        self.assertFalse(app._auto_ex_direct_start_without_counter)
        self.assertFalse(app._auto_team_start_tab_pending)
        self.assertFalse(app.stop_event.is_set())
        for _ in range(3):
            self.step()
        notice = self.recover()['operation']
        self.assertTrue(app.stop_event.is_set())
        self.assertIn('重新编队一次后仍然选错角色', notice)
        self.assertIn('X', notice)
        for _ in range(6):
            self.recover()
        app._auto_team_schedule_full_rescan.assert_called_once()
        self.assertEqual([call.args[0] for call in app.log.call_args_list].count(notice), 1)
        app._auto_team_start_battle.assert_not_called()
        app._auto_team_api_scroll_page.assert_not_called()
        app._auto_tap_base.assert_not_called()
        app.stop_monitor = Mock()
        app._active_serial = 'device-a'
        app._queue_operation_status = Mock()
        for _ in range(2):
            App._consume_manual_review_stop_ui(app)
        app.stop_monitor.assert_called_once()
        app._queue_operation_status.assert_called_once_with(notice)
        App._reset_auto_team_session(app)
        self.assertFalse(app._team_identity_rebuild_attempted)
        self.assertEqual(app._manual_review_notice, notice)
        with tempfile.TemporaryDirectory() as directory:
            store = ProfileStore(directory)
            row = store.save(name='test', serial='device-a', account_alias='test')
            app._managed_profile, app._managed_run_token = row, 'test-run'
            app._auto_login_pending, app._auto_login_last_error = None, ''
            app._managed_connection_queue = queue.Queue()
            app.serial_var = SimpleNamespace(get=lambda: 'device-a')
            with patch('liming_maze_assistant.USER_DIR', Path(directory)):
                App._poll_managed_instance_once(app)
            status = store.status(row['id'])
            self.assertEqual((status['state'], status['label']), ('error', '需处理'))
            self.assertEqual(status['currentOperation'], notice)

    def test_failed_preclear_after_identity_retry_also_requires_manual_review(self):
        self.confirm_for_recovery()
        app = self.app
        self.recover()
        app._auto_team_selection_halted = True
        app._auto_team_selection_halt_reason = '预清空达到上限，仍有角色占位'
        notice = self.recover()['operation']
        self.assertIn('预清空达到上限', notice)
        self.assertTrue(app.stop_event.is_set())
        self.assertEqual(app._manual_review_notice, notice)
        app._auto_team_schedule_full_rescan.assert_called_once()

    def test_disabled_team_or_preserve_policy_or_changed_run_cannot_clear_members(self):
        for mode in ('disabled', 'preserve', 'run', 'unstable'):
            with self.subTest(mode=mode):
                self.confirm_for_recovery()
                app = self.app
                fields = {}
                if mode == 'disabled':
                    app.cfg.data['monitor']['auto_team_operation'] = False
                elif mode == 'preserve':
                    app._auto_retry_preserve_team = True
                    app._battle_failure_allow_reteam = lambda: False
                elif mode == 'run':
                    fields['team_api_run_token'] = 'different-run'
                else:
                    fields['team_frame_stable'] = False
                    self.now += 31
                self.assertIn('编队需处理', self.recover(**fields)['operation'])
                self.assertTrue(app.stop_event.is_set())
                app._auto_team_schedule_full_rescan.assert_not_called()
                app._auto_team_start_battle.assert_not_called()
                app._auto_tap_base.assert_not_called()
                app._auto_retry_preserve_team = False
                app._manual_review_notice = ''
                App._reset_team_frame_stability(app)

    def test_transient_false_identity_then_correct_names_can_acknowledge_and_resume(self):
        self.step()
        corrected = self.result(wrong='E')
        self.step(corrected)
        self.assertFalse(self.app._auto_team_selection_halted)
        self.assertIsNone(self.app._team_identity_conflict)
        self.assertIn('E', self.app._auto_team_committed_names)
        self.app._auto_team_start_battle.assert_not_called()
        self.step(self.result(wrong='E'))
        self.app._auto_team_start_battle.assert_called_once()

    def test_same_frame_repeated_after_time_passes_still_counts_only_once(self):
        frame = self.frame()
        for _ in range(5):
            result = self.step(frame=frame)
            self.assertEqual(result['team_identity_conflict_hits'], 1)
        self.assertFalse(self.app._auto_team_selection_halted)

    def test_fast_fresh_frame_cannot_later_be_reused_as_another_sample(self):
        first, second = self.frame(), self.frame()
        self.assertFalse(self.observe(frame=first)[0])
        self.now += .05
        self.assertEqual(self.observe(frame=second)[1]['team_identity_conflict_hits'], 1)
        self.now += .3
        self.assertEqual(self.observe(frame=second)[1]['team_identity_conflict_hits'], 1)
        self.now += .2
        self.assertEqual(self.observe()[1]['team_identity_conflict_hits'], 2)
        self.now += .2
        self.assertTrue(self.observe()[0])

    def test_changed_slot_resets_conflict_instead_of_merging_different_observations(self):
        self.step()
        self.step()
        moved = self.step(self.result(slot=4))
        self.assertEqual(moved['team_identity_conflict_hits'], 1)
        self.assertFalse(self.app._auto_team_selection_halted)

    def test_context_changes_start_a_new_confirmation_sequence(self):
        for context in ('serial', 'run', 'targets', 'pause', 'decision'):
            with self.subTest(context=context):
                self.app._team_identity_conflict = None
                self.now += .2
                self.observe()
                self.now += .2
                self.observe()
                result, serial, targets = self.result(), 'device-a', self.targets
                if context == 'serial':
                    serial = 'device-b'
                elif context == 'run':
                    result['team_api_run_token'] = 'run-b'
                elif context == 'targets':
                    targets = (*self.targets[:-1], 'F')
                else:
                    key = {'pause': '_recognition_pause_generation',
                           'decision': '_team_decision_generation'}[context]
                    setattr(self.app, key, int(getattr(self.app, key, 0))+1)
                self.now += .2
                confirmed, result = self.observe(result, serial=serial, targets=targets)
                self.assertFalse(confirmed)
                self.assertEqual(result['team_identity_conflict_hits'], 1)

    def test_explicit_input_or_page_reset_discards_previous_conflict_samples(self):
        self.step()
        self.step()
        self.assertIsNotNone(self.app._team_identity_conflict)
        App._reset_team_frame_stability(self.app)
        self.assertIsNone(self.app._team_identity_conflict)
        self.assertEqual(self.step()['team_identity_conflict_hits'], 1)
        self.assertFalse(self.app._auto_team_selection_halted)

    def test_periodic_motion_cannot_keep_same_strong_conflict_at_one_of_three_forever(self):
        # Reproduce the reported alternating motion/static-frame loop through
        # the real stability gate. Animation never authorizes input, but it
        # must not erase the matching independent static samples either.
        self.app.cfg = SimpleNamespace(data={'monitor': {}})
        self.app.engine = SimpleNamespace(reset_team_visible_confirmation=Mock())
        self.app._team_selection_region_signature = App._team_selection_region_signature
        for region in ('upper', 'bottom'):
            with self.subTest(region=region):
                App._reset_team_frame_stability(self.app)
                self.app._auto_team_selection_halted = False
                base = self.frame()
                self.assertFalse(App._team_frame_stability(self.app, base)[0])
                for sample in range(3):
                    moving = base.copy()
                    if region == 'upper':
                        moving[108:311, 32:801] = 100 + sample * 30
                    else:
                        moving[350:437, 40:505] = 100 + sample * 30
                    ready, _, count = App._team_frame_stability(self.app, moving)
                    self.assertFalse(ready)
                    self.assertEqual(count, 0)
                    # Two quiet transitions after the moving frame are still
                    # required before the next independent sample is allowed.
                    self.assertFalse(App._team_frame_stability(self.app, moving.copy())[0])
                    self.assertTrue(App._team_frame_stability(self.app, moving.copy())[0])
                    result = self.step(frame=moving.copy())
                    self.assertEqual(result['team_identity_conflict_hits'], sample + 1)
                self.assertTrue(self.app._auto_team_selection_halted)
                self.assertIn('X', result['operation'])
        self.app._auto_team_start_battle.assert_not_called()
        self.app._auto_team_api_scroll_page.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_unknown_or_correct_observation_clears_the_previous_conflict_chain(self):
        for names in ([], list(self.targets)):
            with self.subTest(names=names):
                self.step()
                self.step()
                result = self.result()
                result['team_selected_names'] = names
                App._team_identity_conflict_confirmed(self.app, 'device-a', self.frame(), result, self.targets, set())
                self.assertIsNone(self.app._team_identity_conflict)
                self.assertEqual(result['team_identity_conflict_hits'], 0)
                self.assertEqual(self.step()['team_identity_conflict_hits'], 1)
                self.app._team_identity_conflict = None

    def test_monitor_pipeline_skips_motion_frames_without_resetting_conflict_progress(self):
        # Exercise the production analysis/guards/controller sequence, rather
        # than deciding in the test which frames should reach selection.
        app = self.app
        app.cfg = SimpleNamespace(data={'monitor': {
            'auto_special_equipment': False, 'team_decision_source': 'native'}})
        app.stop_event = threading.Event()
        app.engine = SimpleNamespace(
            detect_state=Mock(return_value=('team_setup', .99, '', None)),
            _shop_page_visual_dual_anchor=Mock(return_value=(False, 0., 0., '')),
            special_equipment_done=False, special_equipment_flow_active=False,
            route_current_target=Mock(return_value=None), reset_shop_session=Mock(),
            reset_team_visible_confirmation=Mock(), team_scan_completed=True,
            team_seen_roles=dict.fromkeys(self.targets), team_seen_excluded_roles={},
            waiting_for_role_join_popup=False, _api_battle_quest_snapshot=Mock(return_value=None))
        app.engine.analyze_api_team_setup = Mock(side_effect=lambda *_args, **_kwargs: dict(
            self.result(), state='team_setup', state_score=.99, team_api_roster=True,
            team_target_names=list(self.targets)))
        app._auto_ready = lambda: True
        app._auto_initial_session_active = False
        app._auto_team_session_active = True
        app._auto_team_preclear_done = True
        app._auto_team_target_signature = self.targets
        app._auto_team_selection_phase_started = True
        app._handle_autopcr_recovery = lambda *_: (False, None)
        app._invalidate_fast_reuse = Mock()
        for name in ('_sync_api_event_context', '_sync_api_shop_context', '_sync_api_selection_context',
                     '_apply_api_event_button_guard', '_apply_boss_team_tab_guard',
                     '_apply_battle_failure_button_guard'):
            setattr(app, name, Mock())
        for name in ('_analyze_with_team_stability', '_team_frame_stability', '_reset_team_frame_stability',
                     '_prepare_retry_reteam', '_apply_auto_action_guard', '_apply_auto_click_retry_guard',
                     '_auto_team_batch_selection_step', '_auto_team_api_selection_step'):
            setattr(app, name, MethodType(getattr(App, name), app))
        app._team_selection_region_signature = App._team_selection_region_signature
        app._auto_guard_signature = App._auto_guard_signature

        def drive(frame):
            self.now += .2
            result, _ = app._analyze_with_team_stability(frame, 'device-a')
            app._apply_auto_action_guard(frame, result)
            app._apply_auto_click_retry_guard(frame, result)
            App._auto_control(app, 'device-a', frame, result)
            return result

        with patch.object(App, '_team_identity_conflict_confirmed',
                          wraps=App._team_identity_conflict_confirmed) as observe:
            for region in ('upper', 'bottom'):
                with self.subTest(region=region):
                    app._reset_team_frame_stability()
                    App._reset_auto_action_guard(app)
                    app._auto_team_selection_halted = False
                    drive(self.frame())
                    for sample in range(3):
                        moving = self.frame()
                        if region == 'upper':
                            moving[108:311, 32:801] = 100 + sample * 30
                        else:
                            moving[350:437, 40:505] = 100 + sample * 30
                        before = observe.call_count
                        for _ in range(2):
                            result = drive(moving.copy())
                            self.assertFalse(result['team_frame_stable'])
                            self.assertFalse(result['auto_page_stable'])
                            self.assertEqual(observe.call_count, before)
                        result = drive(moving.copy())
                        self.assertTrue(result['team_frame_stable'])
                        self.assertEqual(result['team_identity_conflict_hits'], sample + 1)
                    self.assertTrue(app._auto_team_selection_halted)
        app._auto_team_start_battle.assert_not_called()
        app._auto_team_api_scroll_page.assert_not_called()
        app._auto_tap_base.assert_not_called()

    def test_missing_weak_or_unstable_slot_evidence_blocks_input_without_confirming_a_wrong_identity(self):
        for condition in ('missing', 'weak', 'unstable'):
            with self.subTest(condition=condition):
                for _ in range(4):
                    result = self.result()
                    if condition == 'missing':
                        result.pop('team_selected_observations')
                    elif condition == 'weak':
                        result['team_selected_observations'][-1]['gap'] = .01
                    else:
                        result['team_frame_stable'] = False
                    result = self.step(result)
                    self.assertEqual(result['team_identity_conflict_hits'], 0)
                self.assertFalse(self.app._auto_team_selection_halted)
                self.app._auto_team_start_battle.assert_not_called()


if __name__ == '__main__':
    unittest.main()
