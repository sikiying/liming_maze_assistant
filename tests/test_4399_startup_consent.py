"""Replay the supplied SDK modal without an emulator or account access."""
from pathlib import Path
from types import MethodType
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from game_servers import GAME_SERVERS, game_server
from liming_maze_assistant import App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode, normalize_frame
import tests.test_monitor_startup as startup_harness


class M4399StartupConsentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = DecisionEngine(ConfigManager(CONFIG_PATH))
        fixtures = Path(__file__).parent / 'fixtures'
        cls.original = cv_imread_unicode(fixtures / '4399_startup_consent.png')
        cls.frame = normalize_frame(cls.original)
        cls.home = normalize_frame(cv_imread_unicode(fixtures / 'game_home_blue_background.png'))
        cls.adventure = normalize_frame(cv_imread_unicode(fixtures / 'adventure_menu_blue_tab.png'))
        cls.notice = normalize_frame(cv_imread_unicode(fixtures / 'startup_notice.png'))
        cls.chest = normalize_frame(cv_imread_unicode(fixtures / 'chest_open_rewards_20261019.png'))

    def setUp(self):
        self.app = startup_harness.MonitorStartupTests.app(self)
        self.app.engine = self.engine
        self.app._game_server_for_run = lambda: game_server('cn-4399')
        self.app._auto_ready = lambda: True
        self.app._auto_tap_base = Mock(return_value=True)
        self.app._send_automatic_input = Mock(return_value=True)
        self.app._base_to_device = App._base_to_device
        self.app._autopcr_recovery_interval_seconds = lambda: .18
        self.app._configured_click_point = lambda key: {
            'home_adventure_tab': (467, 448), 'adventure_liming_icon': (755, 346),
            'autopcr_return_title': (431, 436)}[key]
        for name in ('_startup_navigation_result', '_startup_4399_consent_result', '_auto_home_to_adventure'):
            setattr(self.app, name, MethodType(getattr(App, name), self.app))
        self.app._arm_monitor_startup_recovery()
        self.app._startup_game_restart_done = True
        self.app._startup_restart_pending = False
        self.enterContext(patch.object(self.engine, '_ocr_recovery_roi', return_value=''))

    def navigate(self, frame=None):
        return self.app._startup_navigation_result('offline', self.frame if frame is None else frame)

    def test_reported_image_matches_and_target_is_inside_agree_button(self):
        result = self.engine.detect_4399_consent(self.original)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['agree_center'], (495, 334))
        dx, dy = App._base_to_device(self.original, *result['agree_center'])
        self.assertTrue(463 < dx < 638 and 348 < dy < 391, (dx, dy))

    def test_compression_resizing_and_animated_background_keep_detection(self):
        for size in ((833, 469), (926, 521), (1600, 900), (1920, 1080)):
            with self.subTest(size=size):
                frame = cv2.resize(self.original, size)
                frame = cv2.imdecode(cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)
                self.assertTrue(self.engine.detect_4399_consent(frame)['confirmed'])
        for value in (0, 255):
            frame = self.frame.copy()
            frame[:110] = value
            frame[360:] = value
            frame[165:305, 268:565] = value
            self.assertTrue(self.engine.detect_4399_consent(frame)['confirmed'])

    def test_missing_labels_disabled_button_and_other_pages_never_confirm(self):
        for box in ((268, 130, 433, 164), (315, 317, 363, 350), (447, 317, 545, 350)):
            frame = self.frame.copy()
            x1, y1, x2, y2 = box
            frame[y1:y2, x1:x2] = 255
            self.assertFalse(self.engine.detect_4399_consent(frame)['confirmed'], box)
        gray = cv2.cvtColor(cv2.cvtColor(self.frame, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
        for frame in (gray, (self.frame * .5).astype(np.uint8), self.home, self.adventure,
                      self.notice, self.chest, np.zeros_like(self.frame)):
            self.assertFalse(self.engine.detect_4399_consent(frame)['confirmed'])

    def test_startup_protection_clicks_only_after_two_current_confirmations(self):
        self.app._startup_click_spam_active = True
        with patch.object(self.engine, 'detect_startup_notice', side_effect=AssertionError('Modal must go first')):
            first = self.navigate()
            self.app._auto_tap_base.assert_not_called()
            self.assertFalse(first['auto_state_confirmed'])
            second = self.navigate()
        self.assertTrue(second['auto_state_confirmed'])
        self.assertIn('已点击4399协议', second['operation'])
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (495, 334))
        self.assertFalse(self.app._startup_click_spam_active)
        self.assertTrue(self.app._monitor_startup_required)
        self.assertFalse(self.app._monitor_liming_main_seen)
        self.assertFalse(self.app._startup_recovery_taps_allowed())

    def test_partial_modal_stops_old_recovery_worker_and_waits_for_button(self):
        self.app._start_startup_click_spam('offline', self.frame)
        old_worker = self.app._startup_click_spam_thread
        frame = self.frame.copy()
        frame[317:350, 447:545] = 255
        for _ in range(3):
            result = self.navigate(frame)
            self.assertEqual(result['state'], '4399_consent')
        old_worker.run()
        self.app._send_automatic_input.assert_not_called()
        self.app._auto_tap_base.assert_not_called()
        self.navigate()
        self.app._auto_tap_base.assert_not_called()
        self.navigate()
        self.app._auto_tap_base.assert_called_once()

    def test_pause_stop_and_frame_invalidated_during_detection_cannot_click(self):
        for kind in ('pause', 'stop'):
            self.app._recognition_paused = kind == 'pause'
            if kind == 'stop':
                self.app.stop_event.set()
            self.assertIsNone(self.navigate())
        self.app.stop_event.clear()
        self.app._recognition_paused = False
        self.navigate()
        detection = self.engine.detect_4399_consent(self.frame)
        def stale_frame(_):
            self.app._recognition_pause_generation += 2
            return detection
        with patch.object(self.engine, 'detect_4399_consent', side_effect=stale_frame):
            self.assertIsNone(self.navigate())
        self.app._auto_tap_base.assert_not_called()

    def test_retry_interval_limit_and_new_start_reset(self):
        with patch('liming_maze_assistant.time.monotonic', return_value=100):
            self.navigate()
            self.navigate()
            self.navigate()
        with patch('liming_maze_assistant.time.monotonic', return_value=104.99):
            self.navigate()
        self.assertEqual(self.app._auto_tap_base.call_count, 1)
        with patch('liming_maze_assistant.time.monotonic', return_value=105):
            self.navigate()
        self.assertEqual(self.app._auto_tap_base.call_count, 2)
        self.app._startup_4399_consent_attempts = 10
        with patch('liming_maze_assistant.time.monotonic', return_value=200):
            result = self.navigate()
        self.assertIn('重试10次', result['operation'])
        self.assertEqual(self.app._auto_tap_base.call_count, 2)
        self.app._arm_monitor_startup_recovery()
        self.assertEqual(self.app._startup_4399_consent_hits, 0)
        self.assertEqual(self.app._startup_4399_consent_attempts, 0)
        self.assertEqual(self.app._startup_4399_consent_last_at, 0)

    def test_failed_input_does_not_report_agreement_as_clicked(self):
        self.app._auto_tap_base.return_value = False
        self.navigate()
        result = self.navigate()
        self.assertNotIn('已执行自动操作', result['operation'])
        self.assertEqual(self.app._startup_4399_consent_attempts, 0)

    def test_other_servers_skip_the_4399_handler(self):
        self.app._startup_4399_consent_result = Mock(side_effect=AssertionError('4399 only'))
        self.app._auto_home_to_adventure = Mock(return_value=None)
        with (patch.object(self.engine, 'detect_startup_notice', return_value=(False, '')),
              patch.object(self.engine, 'detect_adventure_main', return_value=(False, ''))):
            for server in GAME_SERVERS:
                if server.id == 'cn-4399':
                    continue
                self.app._game_server_for_run = lambda: server
                self.assertIsNone(self.navigate())
        self.app._startup_4399_consent_result.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def test_dialog_disappearing_resumes_login_and_home_navigation(self):
        self.navigate()
        self.navigate()
        blank = np.zeros_like(self.frame)
        self.assertIsNone(self.navigate(blank))
        self.assertEqual(self.app._startup_recovery_stage, 'login')
        self.assertTrue(self.app._startup_recovery_taps_allowed())
        self.navigate(self.home)
        self.navigate(self.home)
        self.navigate(self.adventure)
        self.assertEqual([call.args[2:4] for call in self.app._auto_tap_base.call_args_list],
                         [(495, 334), (467, 448), (755, 346)])

    def test_monitor_worker_keeps_protection_until_three_main_frames_after_consent(self):
        blank = np.zeros_like(self.frame)
        frames = [self.frame, self.frame, self.home, self.home, self.adventure, blank, blank, blank]
        self.app.capture.screenshot.side_effect = [(frame, 'mock') for frame in frames]
        self.app.stop_event.wait = lambda _: self.app.stop_event.is_set()
        def analyze(*args, **kwargs):
            self.app.stop_event.set()
            return {'state': 'liming_main'}, False
        self.app._analyze_with_team_stability = Mock(side_effect=analyze)
        with (patch.object(self.engine, 'detect_limimg_main_screen', return_value=(True, .9, 'main')) as main,
              patch.object(self.engine, 'detect_shop_purchase_confirm', return_value={})):
            App._monitor_worker(self.app, 'offline', 1)
        self.assertEqual(self.app.capture.screenshot.call_count, 8)
        self.assertEqual(main.call_count, 3)
        self.app._analyze_with_team_stability.assert_called_once()
        self.assertTrue(self.app._monitor_liming_main_seen)
        self.assertFalse(self.app._monitor_startup_required)
        self.assertEqual([call.args[2:4] for call in self.app._auto_tap_base.call_args_list],
                         [(495, 334), (467, 448), (755, 346)])
        self.assertEqual([call.args[1]['state'] for call in self.app._queue_result.call_args_list[:2]],
                         ['4399_consent', '4399_consent'])


if __name__ == '__main__':
    unittest.main()
