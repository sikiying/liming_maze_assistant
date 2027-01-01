"""Offline coverage of late login notices after the title tap budget is spent."""
from pathlib import Path
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import (
    App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode, normalize_frame,
)


class StartupNoticeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        cfg.save = Mock(side_effect=AssertionError('No config writes'))
        cls.engine = DecisionEngine(cfg)
        cls.notice = normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures/startup_notice.png'))
        cls.event = cv_imread_unicode(Path(__file__).parent / 'fixtures/startup_event_notice.png')

    def setUp(self):
        cfg = SimpleNamespace(device_serial='offline', data={
            'autopcr': dict(account_alias='fixture', native_server_id='cn-bilibili'),
            'monitor': dict(auto_action_wait_seconds=.2),
        })
        app = self.app = SimpleNamespace(
            cfg=cfg, engine=self.engine, stop_event=threading.Event(),
            _active_serial='offline', _monitor_game_server_id='cn-bilibili',
            _recognition_paused=False, _recognition_pause_generation=0,
            _auto_input_lock=threading.RLock(), _auto_last_action_at=0.,
            _autopcr_recovery_phase='login_navigation', _autopcr_handoff_serial='offline',
            _autopcr_handoff_account_alias='fixture', _autopcr_handoff_game_server_id='cn-bilibili',
            _auto_tap_base=Mock(return_value=True), _send_automatic_input=Mock(),
            _auto_home_to_adventure=Mock(return_value=None),
        )
        for method in ('_startup_navigation_result', '_startup_4399_consent_result',
                       '_game_server_for_run', '_recognition_frame_current', '_auto_ready',
                       '_stop_startup_click_spam', '_startup_recovery_taps_allowed',
                       '_arm_monitor_startup_recovery'):
            setattr(app, method, MethodType(getattr(App, method), app))
        app._arm_monitor_startup_recovery()
        app._startup_game_restart_done = True
        app._startup_restart_pending = False
        app._title_tap_attempts = 10
        app._title_tap_last_at = 8.
        self.clock = self.enterContext(patch('liming_maze_assistant.time.monotonic', return_value=10.))
        self.enterContext(patch.object(self.engine, '_ocr_recovery_roi', return_value=''))

    def show(self, when, frame=None, generation=None):
        self.clock.return_value = when
        return self.app._startup_navigation_result(
            'offline', self.notice.copy() if frame is None else frame, generation)

    def test_only_the_second_fresh_notice_taps_the_close_button(self):
        self.app._startup_click_spam_active = True
        first = self.show(10)
        self.assertEqual(first['state'], 'notification_dialog')
        self.assertFalse(first['auto_state_confirmed'])
        self.assertFalse(self.app._startup_click_spam_active)
        self.app._auto_tap_base.assert_not_called()
        frame = self.notice.copy()
        frame[115:370, 50:750] = 20
        second = self.show(10.2, frame)
        self.assertTrue(second['auto_wait_ready'])
        self.app._auto_tap_base.assert_called_once_with('offline', frame, 416, 416, '启动通知：关闭')
        self.assertEqual(self.app._title_tap_attempts, 10)
        self.assertEqual(self.app._startup_notice_closes, 1)
        self.app._send_automatic_input.assert_not_called()

    def test_before_title_limit_existing_navigation_owns_the_notice(self):
        self.app._title_tap_attempts = 9
        self.assertIsNone(self.show(10))
        self.assertIsNone(self.show(10.2))
        self.app._title_tap_attempts = 10
        self.show(10.4)
        self.app._auto_tap_base.assert_not_called()

    def test_event_uses_its_own_close_before_and_after_title_limit(self):
        for attempts in (0, 9, 10):
            with self.subTest(attempts=attempts):
                self.app._arm_monitor_startup_recovery()
                self.app._startup_game_restart_done = True
                self.app._startup_restart_pending = False
                self.app._title_tap_attempts = attempts
                self.app._startup_click_spam_active = True
                self.app._auto_tap_base.reset_mock()
                first = self.show(10, self.event.copy())
                self.assertEqual(first['state'], 'notification_dialog')
                self.assertIn('活动通知', first['operation'])
                self.assertFalse(self.app._startup_click_spam_active)
                self.app._auto_tap_base.assert_not_called()
                second = self.event.copy()
                second[85:450, 45:930] = 20
                self.assertTrue(self.show(10.2, second)['auto_wait_ready'])
                self.app._auto_tap_base.assert_called_once_with('offline', second, 416, 416, '活动通知：关闭')
                self.assertEqual(self.app._title_tap_attempts, attempts)
                self.app._send_automatic_input.assert_not_called()

    def test_event_matches_multiple_resolutions_without_ocr_or_checkbox_state(self):
        for size in ((640, 360), (833, 469), (960, 540), (1280, 720), (1600, 900), (1920, 1080)):
            frame = cv2.resize(self.event, size)
            frame = cv2.imdecode(cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)
            ok, detail = self.engine.detect_startup_notice(frame)
            self.assertTrue(ok, (size, detail))
            self.assertEqual(self.engine._action_button_rect(frame, (416, 416), 'white'), (331, 399, 501, 433))
        frame = normalize_frame(self.event)
        frame[414:429, 593:609] = (200, 70, 20)
        self.assertTrue(self.engine.detect_startup_notice(frame)[0])

    def test_event_needs_title_close_checkbox_and_label(self):
        frame = normalize_frame(self.event)
        for x1, y1, x2, y2 in ((380, 20, 455, 53), (380, 398, 453, 436),
                               (585, 405, 617, 439), (625, 413, 714, 430)):
            masked = frame.copy()
            masked[y1:y2, x1:x2] = 0
            self.assertFalse(self.engine.detect_startup_notice(masked)[0], (x1, y1))
        for other in ('4399_startup_consent', 'game_home_blue_background', 'adventure_menu_blue_tab',
                      'team_role_detail_508', 'team_setup_retry_live', 'battle_end_ticket'):
            source = cv_imread_unicode(Path(__file__).parent / 'fixtures' / (other + '.png'))
            self.assertFalse(self.engine.detect_startup_notice(source)[0], other)
        self.assertFalse(self.engine.detect_startup_notice(np.zeros_like(frame))[0])
        self.assertFalse(self.engine.detect_startup_notice((frame * .45).astype(np.uint8))[0])

    def test_distinct_notice_layouts_do_not_share_confirmation_or_attempts(self):
        self.show(10)
        self.show(10.2, self.event.copy())
        self.show(10.4)
        self.app._auto_tap_base.assert_not_called()
        self.show(10.6)
        self.show(14)
        self.show(14.2)
        self.assertEqual(self.app._startup_notice_closes, 2)
        self.show(18, self.event.copy())
        self.show(18.2, self.event.copy())
        self.assertEqual(self.app._startup_event_notice_closes, 1)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)

    def test_event_never_taps_on_replay_pause_or_overlay(self):
        self.app._title_tap_attempts = 0
        self.show(10, self.event)
        self.show(10.2, self.event)
        self.app._recognition_pause_generation += 2
        self.show(10.4, self.event.copy())
        with patch.object(self.engine, 'detect_shop_purchase_confirm', return_value={'centered_dialog_present': True}):
            self.show(10.6, self.event.copy())
        self.app._auto_tap_base.assert_not_called()
        self.show(11, self.event.copy())
        self.show(11.2, self.event.copy())
        self.show(12, self.event.copy())
        self.app._auto_tap_base.assert_called_once()
        for now in (14.2, 18, 18.2):
            self.show(now, self.event.copy())
        self.assertEqual(self.app._auto_tap_base.call_count, 2)
        self.assertEqual(self.app._startup_event_notice_closes, 2)
        self.app._arm_monitor_startup_recovery()
        self.assertEqual(self.app._startup_event_notice_closes, 0)

    def test_replayed_too_fast_and_expired_captures_do_not_count(self):
        self.show(10, self.notice)
        self.show(10.2, self.notice)
        self.show(10.24)
        self.show(13)
        self.app._auto_tap_base.assert_not_called()
        self.show(13.2)
        self.app._auto_tap_base.assert_called_once()

    def test_pause_resume_revokes_previous_confirmation(self):
        self.show(10)
        self.app._recognition_paused = True
        self.assertIsNone(self.show(10.1))
        self.app._recognition_pause_generation += 2
        self.app._recognition_paused = False
        self.assertIsNone(self.show(10.2, generation=0))
        self.show(10.3)
        self.app._auto_tap_base.assert_not_called()
        self.show(10.5)
        self.app._auto_tap_base.assert_called_once()

    def test_pause_during_last_modal_check_blocks_dispatch(self):
        self.show(10)

        def interrupt(frame):
            self.app._recognition_pause_generation += 2
            return {}

        with patch.object(self.engine, '_battle_end_dialog_safety', side_effect=interrupt):
            self.show(10.2)
        self.app._auto_tap_base.assert_not_called()
        self.assertEqual(self.app._startup_notice_closes, 0)

    def test_other_active_device_cannot_close(self):
        self.app._active_serial = 'elsewhere'
        self.show(10)
        self.show(10.2)
        self.app._auto_tap_base.assert_not_called()

    def test_mismatched_monitor_server_cannot_close(self):
        self.app._monitor_game_server_id = 'cn-4399'
        self.show(10)
        self.show(10.2)
        self.app._auto_tap_base.assert_not_called()

    def test_mismatched_handoff_server_cannot_close(self):
        self.app._autopcr_handoff_game_server_id = 'cn-4399'
        self.show(10)
        self.show(10.2)
        self.app._auto_tap_base.assert_not_called()

    def test_masked_notice_breaks_a_confirmation_pair(self):
        with patch.object(self.engine, 'detect_adventure_main', return_value=(False, '')):
            for index, box in enumerate(((380, 20, 455, 53), (181, 56, 272, 86), (331, 398, 501, 436))):
                with self.subTest(box=box):
                    now = 10 + index * 4
                    damaged = self.notice.copy()
                    x1, y1, x2, y2 = box
                    damaged[y1:y2, x1:x2] = 0
                    self.show(now)
                    self.assertIsNone(self.show(now + .2, damaged))
                    self.show(now + .4)
                    self.app._auto_tap_base.assert_not_called()

    def test_missing_or_displaced_button_is_never_tapped(self):
        for rect in (None, (350, 399, 520, 433)):
            with self.subTest(rect=rect), patch.object(DecisionEngine, '_action_button_rect', return_value=rect):
                self.show(10)
                self.show(10.2)
                self.app._auto_tap_base.assert_not_called()

    def test_shop_error_or_ticket_overlay_has_priority(self):
        for index, key in enumerate(('visible', 'centered_dialog_present', 'ssl_error', 'autopcr_error')):
            with self.subTest(key=key), patch.object(self.engine, 'detect_shop_purchase_confirm', return_value={key: True}):
                self.show(10 + index)
                self.show(10.2 + index)
                self.app._auto_tap_base.assert_not_called()
        with patch.object(self.engine, '_battle_end_dialog_safety', return_value={'visible': True}):
            self.show(14)
            self.show(14.2)
            self.app._auto_tap_base.assert_not_called()

    def test_stop_restart_or_rejection_prevents_close(self):
        for flag in ('_auto_end_dialog_input_blocked', '_startup_restart_pending',
                     '_session_rejection_hold', '_monitor_liming_main_seen'):
            with self.subTest(flag=flag), patch.object(self.app, flag, True, create=True):
                self.show(10)
                self.show(10.2)
                self.app._auto_tap_base.assert_not_called()
        self.app.stop_event.set()
        self.assertIsNone(self.show(11))
        self.app._auto_tap_base.assert_not_called()

    def test_title_cooldown_two_attempt_limit_and_new_start_reset(self):
        self.app._title_tap_last_at = 9.9
        self.show(10)
        self.show(10.6)
        self.app._auto_tap_base.assert_not_called()
        self.show(11)
        self.show(12)
        self.show(13.9)
        self.app._auto_tap_base.assert_called_once()
        self.show(14.1)
        self.show(18)
        last = self.show(18.2)
        self.assertEqual(self.app._auto_tap_base.call_count, 2)
        self.assertEqual(self.app._startup_notice_closes, 2)
        self.assertEqual(self.app._title_tap_attempts, 10)
        self.assertFalse(last['auto_wait_ready'])
        self.app._arm_monitor_startup_recovery()
        self.assertEqual(self.app._startup_notice_closes, 0)
        self.assertIsNone(self.app._startup_notice_capture)

    def test_rejected_tap_does_not_consume_the_close_budget(self):
        self.app._auto_tap_base.return_value = False
        self.show(10)
        self.assertFalse(self.show(10.2)['auto_wait_ready'])
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._startup_notice_closes, 0)


if __name__ == '__main__':
    unittest.main()
