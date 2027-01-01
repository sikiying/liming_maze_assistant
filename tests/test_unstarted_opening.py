"""A previous successful opening cannot authorize Depart on an empty run."""
from pathlib import Path
from types import MethodType, SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import (App, CONFIG_PATH, LIMING_MAIN_DEPART_TEXT_PATH,
                                   ConfigManager, DecisionEngine, cv_imread_unicode, normalize_frame)


class UnstartedOpeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        cfg.save = Mock(side_effect=AssertionError('No user configuration changes'))
        cls.engine = DecisionEngine(cfg)
        cls.guild_frame = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/guild_selection_unstarted.png'))
        cls.main_frames = {
            name: cv_imread_unicode(Path(__file__).parent / 'fixtures' / f'liming_main_no_challenge_{name}.png')
            for name in ('live', 'reported')
        }

    def setUp(self):
        # Exercise the actual submission dispatch without starting a network
        # worker, querying ADB or using a real account.
        self.threads = self.enterContext(patch('liming_maze_assistant.threading.Thread'))
        self.require_client = self.enterContext(patch('liming_maze_assistant.require_installed_client'))
        self.app = self.make_app()

    def make_app(self, backend='内置直连'):
        server = SimpleNamespace(id='test-server')
        client = SimpleNamespace(logged_in=True, alias='test', session=SimpleNamespace(
            game_server=server, profile={'device_serial': 'fake-device'}))
        app = SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {}, 'autopcr': {'account_alias': 'test'}}),
            engine=SimpleNamespace(
                reset_shop_session=Mock(),
                detect_limimg_main_screen=Mock(return_value=(True, .9, 'confirmed main')),
                detect_limimg_challenge_active=Mock(return_value=(False, 0, 'no challenge')),
                _battle_not_started_banner=Mock(return_value=(False, .619)),
                _chest_rewards_anchor=Mock(return_value={}),
                find_limimg_main_start_button=Mock(return_value=((525, 270), .81, 'test-button'))),
            stop_event=threading.Event(),
            autopcr_page=SimpleNamespace(client=client, accounts=['test'], _busy=False,
                                         is_native=backend == '内置直连'),
            _active_serial='fake-device', adb=Mock(),
            _game_server_for_run=lambda: server,
            _opening_backend_label=lambda *args: backend,
            _get_route_progress_provider=Mock(return_value=SimpleNamespace(file_path=Path('fake-progress.json'))),
            _queue_operation_status=Mock(), _queue_log_line=Mock(), log=Mock(),
            _stop_final_boss_result_next_spam=Mock(),
            _invalidate_fast_reuse=Mock(),
            _auto_ready=lambda: True, _auto_tap_base=Mock(),
            _autopcr_reroll_worker=Mock(),
            _autopcr_reroll_done=True, _autopcr_reroll_handled=True,
            _autopcr_recovery_phase='none', _autopcr_reroll_error='',
        )
        for method in ('_handle_autopcr_recovery', '_auto_reroll_unstarted_maze', '_start_autopcr_reroll'):
            setattr(app, method, MethodType(getattr(App, method), app))
        return app

    @staticmethod
    def result(state='liming_main', **extra):
        return dict(state=state, state_score=.99, liming_challenge_active=False,
                    auto_wait_ready=True, auto_state_confirmed=True, auto_page_stable=True,
                    **extra)

    def control(self, result):
        return App._auto_control(self.app, 'fake-device', self.guild_frame, result)

    def test_completed_previous_native_run_starts_new_task_without_depart(self):
        status = self.control(self.result())
        self.assertIn('已启动 内置直连', status)
        self.assertTrue(self.app._autopcr_reroll_in_progress)
        self.assertFalse(self.app._autopcr_reroll_done)
        self.threads.return_value.start.assert_called_once()
        self.app.engine.find_limimg_main_start_button.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_autopcr_choice_also_restarts_after_previous_success(self):
        self.app = self.make_app('AutoPCR')
        self.assertIn('已启动 AutoPCR', self.control(self.result()))
        self.assertIs(self.app._autopcr_reroll_page, self.app.autopcr_page)
        self.threads.return_value.start.assert_called_once()
        self.app._auto_tap_base.assert_not_called()

    def test_manual_return_to_main_clears_same_old_success_lock(self):
        self.app._auto_route_last_state = 'battle_not_started'
        self.app._auto_route_cycle_phase = 'hold_main'
        self.app._auto_route_no_next_hold_main = True
        self.assertIn('已启动', self.control(self.result()))
        self.threads.return_value.start.assert_called_once()
        self.app._auto_tap_base.assert_not_called()

    def assert_route_frame_does_not_reroll(self, state, **extra):
        # The Depart text is visible, but the challenge badge may still be loading.
        result = self.result(state, **extra)
        frame = self.main_frames['reported']
        self.assertIsNone(App._auto_control(self.app, 'fake-device', frame, result))
        self.assertTrue(self.app._autopcr_reroll_done)
        self.assertTrue(self.app._autopcr_reroll_handled)
        self.threads.return_value.start.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_route_worker_keeps_control_when_challenge_badge_disappears(self):
        for state in ('liming_main', 'battle_not_started'):
            with self.subTest(state=state):
                self.app = self.make_app()
                self.app._auto_route_runtime_busy = True
                self.app._auto_route_runtime_owner = owner = object()
                self.app._auto_route_cycle_phase = 'verifying'
                self.assert_route_frame_does_not_reroll(state)
                self.assertIs(self.app._auto_route_runtime_owner, owner)
                self.assertTrue(self.app._auto_route_runtime_busy)

    def test_route_worker_finishing_during_analysis_cannot_release_its_old_frame(self):
        for state in ('liming_main', 'battle_not_started'):
            with self.subTest(state=state):
                self.app = self.make_app()
                self.app._auto_route_runtime_busy = False
                self.app._auto_route_cycle_phase = 'need_verify'
                self.assert_route_frame_does_not_reroll(state, route_verifying_at_capture=True)

    def test_failed_recenter_waits_through_repeated_frames_without_badge(self):
        for phase in ('verify_failed_hold', 'progress_source_missing'):
            for state in ('liming_main', 'battle_not_started'):
                with self.subTest(phase=phase, state=state):
                    self.app = self.make_app()
                    self.app._auto_route_cycle_phase = phase
                    self.app._auto_route_recenter_pending = True
                    for _ in range(2):
                        self.assert_route_frame_does_not_reroll(state)

    def test_cached_challenge_cannot_release_failed_recenter_when_current_badge_is_missing(self):
        for phase in ('verify_failed_hold', 'progress_source_missing'):
            for state in ('liming_main', 'battle_not_started'):
                with self.subTest(phase=phase, state=state):
                    self.app = self.make_app()
                    self.app._auto_route_cycle_phase = phase
                    self.app._auto_route_recenter_pending = True
                    result = self.result(state, reused=True)
                    result['liming_challenge_active'] = True
                    frame = self.main_frames['reported']
                    self.assertIsNone(App._auto_control(self.app, 'fake-device', frame, result))
                    self.assertTrue(self.app._autopcr_reroll_done)
                    self.threads.return_value.start.assert_not_called()
                    self.app._auto_tap_base.assert_not_called()

    def test_fresh_challenge_allows_reentry_after_failed_recenter_despite_cached_empty_main(self):
        self.app._auto_route_cycle_phase = 'verify_failed_hold'
        self.app._auto_route_recenter_pending = True
        self.app.engine.detect_limimg_challenge_active.return_value = (True, .99, 'fresh challenge')
        result = self.result('liming_main', reused=True)
        self.assertIn('已自动点击', self.control(result) or '')
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (525, 270))
        self.threads.return_value.start.assert_not_called()

    def test_route_worker_does_not_accept_a_cached_guild_banner_over_main(self):
        self.app._auto_route_runtime_busy = True
        self.app._auto_route_cycle_phase = 'verifying'
        self.app.engine._battle_not_started_banner.side_effect = self.engine._battle_not_started_banner
        self.assert_route_frame_does_not_reroll('battle_not_started', guild_selection_confirmed=True)
        self.assertTrue(self.app._auto_route_runtime_busy)

    def test_real_guild_selection_can_end_route_verification_and_reopen(self):
        self.app._auto_route_runtime_busy = True
        self.app._auto_route_cycle_phase = 'verifying'
        self.app._auto_route_recenter_pending = True
        self.app.engine._battle_not_started_banner.side_effect = self.engine._battle_not_started_banner
        result = self.result('battle_not_started', guild_selection_confirmed=True, route_verifying_at_capture=True)
        self.assertIn('已启动', self.control(result))
        self.assertFalse(self.app._auto_route_runtime_busy)
        self.threads.return_value.start.assert_called_once()
        self.app._auto_tap_base.assert_not_called()

    def test_real_guild_screenshot_recovers_directly_to_selected_provider(self):
        result = self.engine.analyze(self.guild_frame)
        self.assertEqual(result['state'], 'battle_not_started')
        self.assertTrue(result['guild_selection_confirmed'])
        result.update(auto_wait_ready=True, auto_state_confirmed=True, auto_page_stable=True)
        self.app.engine._battle_not_started_banner.side_effect = self.engine._battle_not_started_banner
        self.assertIn('已启动', self.control(result))
        self.app.engine.detect_limimg_main_screen.assert_not_called()
        self.app._auto_tap_base.assert_not_called()
        self.app._stop_final_boss_result_next_spam.assert_called()

    def test_weak_transition_match_does_not_discard_success_or_battle_lock(self):
        self.app._auto_battle_running_lock = True
        self.app.engine.detect_limimg_main_screen.return_value = (False, .21, 'departure text not confirmed')
        result = self.result('battle_not_started', guild_selection_confirmed=False)
        result['state_score'] = .697
        self.assertIsNone(self.control(result))
        self.assertTrue(self.app._autopcr_reroll_done)
        self.assertTrue(self.app._auto_battle_running_lock)
        self.assertIn('尚未确认', result['operation'])
        self.threads.assert_not_called()
        self.app._auto_tap_base.assert_not_called()
        self.app.engine.detect_limimg_main_screen.assert_called_once_with(self.guild_frame, require_depart_text=True)

    def test_cached_main_cannot_start_without_fresh_departure_text(self):
        self.app.engine.detect_limimg_main_screen.return_value = (False, .21, 'departure text not confirmed')
        result = self.result()
        self.assertIsNone(self.control(result))
        self.assertTrue(self.app._autopcr_reroll_done)
        self.assertIn('出发文字尚未确认', result['operation'])
        self.threads.assert_not_called()

    def test_reported_main_recovers_without_relaxing_departure_text_requirement(self):
        legacy = cv_imread_unicode(LIMING_MAIN_DEPART_TEXT_PATH, cv2.IMREAD_GRAYSCALE)
        for name, frame in self.main_frames.items():
            with self.subTest(frame=name):
                with patch.object(self.engine, 'liming_main_depart_text_template', legacy):
                    point, score, _ = self.engine.find_limimg_main_start_button(frame, require_text=True)
                    self.assertIsNone(point)
                    self.assertLess(score, .35)
                confirmed, _, detail = self.engine.detect_limimg_main_screen(frame, require_depart_text=True)
                self.assertTrue(confirmed, detail)
                self.assertIn('出发文字模板=', detail)
                self.assertNotIn('几何兜底', detail)
                self.assertFalse(self.engine.detect_limimg_challenge_active(frame)[0])

    def test_departure_label_survives_resize_compression_and_portrait_changes(self):
        for source in self.main_frames.values():
            for size in ((833, 469), (926, 521), (1280, 720), (1600, 900), (1920, 1080)):
                with self.subTest(size=size, original=source.shape):
                    frame = cv2.resize(source, size)
                    frame = cv2.imdecode(cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)
                    self.assertTrue(self.engine.detect_limimg_main_screen(frame, require_depart_text=True)[0])
            for value in (0, 255):
                frame = normalize_frame(source)
                frame[100:410, :405] = value
                self.assertTrue(self.engine.detect_limimg_main_screen(frame, require_depart_text=True)[0])

    def test_real_main_screens_start_selected_provider_without_manual_intervention(self):
        for name, frame in self.main_frames.items():
            for state in ('liming_main', 'battle_not_started'):
                with self.subTest(frame=name, state=state):
                    self.app = self.make_app()
                    self.app.engine = self.engine
                    result = self.engine.analyze(frame)
                    self.assertEqual(result['state'], 'liming_main')
                    result.update(self.result(state))
                    self.threads.reset_mock()
                    status = App._auto_control(self.app, 'fake-device', frame, result)
                    self.assertIn('已启动 内置直连', status)
                    self.assertTrue(self.app._autopcr_reroll_in_progress)
                    self.threads.return_value.start.assert_called_once()
                    self.app._auto_tap_base.assert_not_called()

    def test_missing_departure_label_cannot_use_card_colors_to_start(self):
        frame = normalize_frame(self.main_frames['live'])
        frame[247:278, 485:535] = 255
        # The surrounding card and ticket bar still pass the geometric fallback.
        self.assertIsNotNone(self.engine.find_limimg_main_start_button(frame)[0])
        self.assertIsNone(self.engine.find_limimg_main_start_button(frame, require_text=True)[0])
        self.app.engine = self.engine
        result = self.result()
        self.assertIsNone(App._auto_control(self.app, 'fake-device', frame, result))
        self.assertTrue(self.app._autopcr_reroll_done)
        self.threads.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_cached_guild_confirmation_is_rechecked_before_clearing_locks(self):
        self.app._auto_battle_running_lock = True
        self.app.engine.detect_limimg_main_screen.return_value = (False, .21, 'not main')
        self.assertIsNone(self.control(self.result('battle_not_started', guild_selection_confirmed=True)))
        self.assertTrue(self.app._auto_battle_running_lock)
        self.assertTrue(self.app._autopcr_reroll_done)
        self.threads.assert_not_called()

    def test_blank_image_does_not_confirm_guild_picker(self):
        confirmed, _score = self.engine._battle_not_started_banner(np.zeros((469, 833, 3), dtype=np.uint8))
        self.assertFalse(confirmed)

    def test_unstarted_banner_over_main_uses_same_new_opening_flow(self):
        self.app.engine.detect_limimg_main_screen.return_value = (True, .81, 'main')
        self.assertIn('已启动', self.control(self.result('battle_not_started')))
        self.app._auto_tap_base.assert_not_called()

    def test_guild_confirmation_releases_old_battle_and_return_locks(self):
        self.app.engine._battle_not_started_banner.return_value = (True, .96)
        self.app._auto_battle_running_lock = True
        self.app._auto_mismatch_recovery_active = True
        self.control(self.result('battle_not_started', guild_selection_confirmed=True))
        self.assertFalse(self.app._auto_battle_running_lock)
        self.assertFalse(self.app._auto_mismatch_recovery_active)
        self.assertTrue(self.app._autopcr_reroll_in_progress)

    def test_existing_challenge_still_departs_without_another_reroll(self):
        result = self.result()
        # Even a cached "empty" result must defer to the fresh challenge badge.
        self.app.engine.detect_limimg_challenge_active.return_value = (True, .99, 'active challenge')
        self.assertIn('已自动点击', self.control(result))
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (525, 270))
        self.threads.assert_not_called()

    def test_reentry_discards_previous_editor_after_a_confirmed_depart(self):
        app = self.app
        app.engine.detect_limimg_challenge_active.return_value = (True, .99, 'active challenge')
        app.engine.reset_team_role_scan = Mock()
        app._reset_auto_team_session = MethodType(App._reset_auto_team_session, app)
        app._enter_team_after_challenge = MethodType(App._enter_team_after_challenge, app)
        app._auto_team_session_active = app._auto_team_selection_halted = app._auto_team_preclear_done = True
        app._auto_team_selected_names = {'old member'}
        app._auto_team_committed_names = {'old member'}
        app._auto_team_click_failures = {}
        app._auto_team_confirmed_slot_count = 5
        app._auto_ex_direct_start_without_counter = True
        app._auto_team_api_coverage = 'previous list'
        app._auto_battle_failure_count = 2
        app._auto_tap_base.return_value = False
        self.assertIsNone(self.control(self.result()))
        self.assertTrue(app._auto_team_selection_halted)
        app._auto_tap_base.return_value = True
        self.assertIn('已自动点击', self.control(self.result()))
        self.assertFalse(app._auto_team_session_active)
        self.assertFalse(app._auto_team_selection_halted)
        self.assertFalse(app._auto_team_preclear_done)
        self.assertEqual(app._auto_team_confirmed_slot_count, 0)
        self.assertFalse(app._auto_team_committed_names)
        self.assertIsNone(app._auto_team_api_coverage)
        self.assertTrue(app._auto_team_force_reteam)
        self.assertFalse(app._auto_ex_direct_start_without_counter)
        self.assertEqual(app._auto_battle_failure_count, 2)
        app.engine.reset_team_role_scan.assert_called_once()

    def test_missing_login_keeps_page_and_explains_instead_of_depart(self):
        self.app.autopcr_page.client.logged_in = False
        result = self.result()
        self.assertIsNone(self.control(result))
        self.assertIn('尚未登录', result['operation'])
        self.threads.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_waits_for_consecutive_confirmation_and_interval(self):
        self.app.engine._battle_not_started_banner.return_value = (True, .96)
        for gate in ('auto_state_confirmed', 'auto_wait_ready', 'auto_click_retry_ready'):
            with self.subTest(gate=gate):
                result = self.result('battle_not_started', guild_selection_confirmed=True)
                result[gate] = False
                self.assertIsNone(self.control(result))
                self.assertTrue(self.app._autopcr_reroll_done)
                self.assertIn('等待未开局页面', result['operation'])
        self.threads.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_multiple_frames_do_not_submit_duplicate_jobs(self):
        self.assertIn('已启动', self.control(self.result()))
        for _ in range(3):
            result = self.result()
            self.assertIsNone(self.control(result))
            self.assertIn('正在刷开局', result['operation'])
        self.threads.return_value.start.assert_called_once()

    def test_pending_handoff_and_unknown_outcome_are_preserved(self):
        for phase in ('wait_route', 'handoff_error', 'preparation_error'):
            with self.subTest(phase=phase):
                self.app._autopcr_recovery_phase = phase
                self.assertIsNone(self.control(self.result()))
                self.assertTrue(self.app._autopcr_reroll_done)
                self.assertTrue(self.app._autopcr_reroll_handled)
        self.threads.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_unknown_submission_without_success_never_resets_submission_lock(self):
        self.app._autopcr_reroll_done = False
        result = self.result()
        self.assertIsNone(self.control(result))
        self.assertTrue(self.app._autopcr_reroll_handled)
        self.assertIn('结果尚待确认', result['operation'])
        self.threads.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_stop_cannot_start_an_opening(self):
        self.app.stop_event.set()
        self.assertIsNone(self.control(self.result()))
        self.threads.assert_not_called()
        self.app._auto_tap_base.assert_not_called()


if __name__ == '__main__':
    unittest.main()
