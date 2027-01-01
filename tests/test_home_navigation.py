"""No emulator I/O: replay the reported blue-background home screenshot."""
from pathlib import Path
from types import MethodType, SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

import tests.test_battle_retreat_flow as harness
from liming_maze_assistant import App, cv_imread_unicode, normalize_frame
from tests.test_monitor_startup import DeferredThread


class HomeNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.BattleRetreatFlowTests.setUpClass()
        cls.frame = normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures/game_home_blue_background.png'))
        cls.adventure = normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures/adventure_menu_blue_tab.png'))
        cls.bright_adventure = normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures/adventure_menu_bright_background.png'))
        cls.notice = normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures/startup_notice.png'))

    def setUp(self):
        base = harness.BattleRetreatFlowTests()
        base.setUp()
        self.app, self.engine = base.app, base.engine
        self.engine.cfg.data['monitor']['use_ocr'] = False
        for name in ('_auto_home_to_adventure', '_startup_navigation_result', '_stop_startup_click_spam',
                     '_start_startup_click_spam', '_confirm_startup_liming_main',
                     '_startup_recovery_taps_allowed', '_recognition_frame_current'):
            setattr(self.app, name, MethodType(getattr(App, name), self.app))
        self.app._auto_input_lock = threading.RLock()
        self.app._recognition_pause_generation = 0
        self.app._configured_click_point = lambda key: {'home_adventure_tab': (467, 448), 'adventure_liming_icon': (755, 346),
                                                       'autopcr_return_title': (469, 460)}[key]
        self.app._autopcr_recovery_phase = 'none'
        self.app._autopcr_recovery_interval_seconds = lambda: .18
        self.app._game_server_for_run = lambda: SimpleNamespace(channel=False)
        self.app._queue_log_line = Mock()
        self.app._startup_game_restart_done = True
        self.app._monitor_liming_main_seen = False

    def test_actual_home_is_never_adventure_even_with_stale_api(self):
        self.assertTrue(self.engine.detect_game_home(self.frame)[0])
        self.assertFalse(self.engine.detect_adventure_main(self.frame, use_ocr=False)[0])
        self.assertFalse(self.engine.detect_limimg_main_screen(self.frame)[0])
        self.assertEqual(self.engine.analyze(self.frame)['state'], 'game_home')

    def test_portrait_animation_does_not_block_home_navigation(self):
        self.app._startup_click_spam_active = True
        for index in range(2):
            frame = self.frame.copy()
            frame[100:325, 160:610] = index * 200
            result = self.app._startup_navigation_result('offline', frame)
            self.assertEqual(result['state'], 'game_home')
            if index == 0:
                self.app._auto_tap_base.assert_not_called()
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (467, 448))
        self.assertFalse(self.app._startup_click_spam_active)
        self.assertTrue(self.app._startup_adventure_navigation)

    def test_home_to_adventure_transition_only_clicks_maze_after_confirmation(self):
        self.app._startup_navigation_result('offline', self.frame)
        self.app._startup_navigation_result('offline', self.frame)
        blank = np.zeros_like(self.frame)
        with patch.object(self.engine, '_ocr_recovery_roi', return_value=''):
            self.assertIsNone(self.app._startup_navigation_result('offline', blank))
        self.assertEqual(self.app._auto_tap_base.call_count, 1)
        with patch.object(self.engine, '_ocr_recovery_roi', side_effect=AssertionError('Visual menu must work without OCR')):
            result = self.app._startup_navigation_result('offline', self.adventure)
        self.assertEqual(result['state'], 'adventure_main')
        self.assertEqual([call.args[2:4] for call in self.app._auto_tap_base.call_args_list], [(467, 448), (755, 346)])

    def test_blue_blob_without_selected_adventure_tab_is_not_a_menu(self):
        frame = self.frame.copy()
        # Remove the Home-specific exclusion but preserve the old false portal.
        frame[440:469] = 0
        frame[300:430, 680:833] = 0
        frame[310:364, 724:775] = (230, 120, 30)  # meets the legacy portal geometry
        self.assertFalse(self.engine.detect_game_home(frame)[0])
        self.assertFalse(self.engine.detect_adventure_main(frame, use_ocr=False)[0])

    def test_portal_and_selected_color_cannot_replace_actual_labels(self):
        frame = self.frame.copy()
        frame[440:469] = 0
        frame[300:430, 680:833] = 0
        frame[310:364, 724:775] = (230, 120, 30)
        for color in ((180, 45, 245), (245, 180, 30)):
            frame[444:469, 440:496] = color
            self.assertFalse(self.engine.detect_adventure_main(frame, use_ocr=False)[0])
        frame[440:469] = 0
        with patch.object(self.engine, '_ocr_recovery_roi', side_effect=['冒险', '黎明界迷宫']):
            self.assertTrue(self.engine.detect_adventure_main(frame, use_ocr=True)[0])

    def test_actual_blue_tab_menu_recognizes_without_ocr_or_liming_confusion(self):
        with patch.object(self.engine, '_ocr_recovery_roi', side_effect=AssertionError('Unexpected OCR')):
            self.assertTrue(self.engine.detect_adventure_main(self.adventure, use_ocr=False)[0])
            self.assertFalse(self.engine.detect_game_home(self.adventure)[0])
            self.assertFalse(self.engine.detect_limimg_main_screen(self.adventure)[0])
            self.assertEqual(self.engine.analyze(self.adventure)['state'], 'adventure_main')

    def test_actual_adventure_survives_emulator_resize_and_compression(self):
        for size in ((1600, 900), (1920, 1080)):
            frame = cv2.resize(self.adventure, size)
            frame = cv2.imdecode(cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)
            self.assertTrue(self.engine.detect_adventure_main(frame, use_ocr=False)[0], size)

    def test_background_and_portal_animation_do_not_block_entrance(self):
        for value in (0, 240):
            frame = self.adventure.copy()
            frame[65:400, :400] = value
            frame[312:365, 705:807] = value
            frame[444:469, 440:496] = value
            self.assertTrue(self.engine.detect_adventure_main(frame, use_ocr=False)[0])

    def test_missing_labels_dimmed_menu_and_modal_block_entrance(self):
        for box in ((35, 0, 133, 54), (698, 355, 813, 397)):
            frame = self.adventure.copy()
            x1, y1, x2, y2 = box
            frame[y1:y2, x1:x2] = 0
            self.assertFalse(self.engine.detect_adventure_main(frame, use_ocr=False)[0])
        self.assertFalse(self.engine.detect_adventure_main((self.adventure * .45).astype(np.uint8), False)[0])
        with patch.object(self.engine, 'detect_shop_purchase_confirm', return_value={'centered_dialog_present': True}):
            self.assertIsNone(self.app._startup_navigation_result('offline', self.adventure))
            self.app._auto_tap_base.assert_not_called()

    def test_recovery_and_normal_monitor_use_actual_adventure_page(self):
        self.app._autopcr_recovery_phase = 'wait_adventure'
        handled, _ = App._handle_autopcr_recovery(self.app, 'offline', self.adventure, {'state': 'adventure_main'})
        self.assertTrue(handled)
        self.assertEqual(self.app._autopcr_recovery_phase, 'click_adventure')
        App._handle_autopcr_recovery(self.app, 'offline', self.adventure, {'state': 'adventure_main'})
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (755, 346))
        self.assertEqual(self.app._autopcr_recovery_phase, 'wait_liming_main')
        self.app._auto_tap_base.reset_mock()
        self.app._autopcr_recovery_phase = 'none'
        result = self.engine.analyze(self.adventure)
        result.update(auto_wait_ready=True, auto_state_confirmed=True)
        self.assertIn('黎明界', App._auto_control(self.app, 'offline', self.adventure, result))
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (755, 346))

    def test_compressed_home_and_missing_glyph_rejection(self):
        large = cv2.resize(self.frame, (1920, 1080))
        frame = cv2.imdecode(cv2.imencode('.jpg', large, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)
        self.assertTrue(self.engine.detect_game_home(frame)[0])
        for x1, x2 in ((28, 110), (442, 496)):
            frame = self.frame.copy()
            frame[440:469, x1:x2] = 0
            self.assertFalse(self.engine.detect_game_home(frame)[0])

    def test_modal_pause_or_stop_prevent_home_click(self):
        with patch.object(self.engine, 'detect_shop_purchase_confirm', return_value={'centered_dialog_present': True}):
            self.assertFalse(self.engine.detect_game_home(self.frame)[0])
            self.assertFalse(self.engine.detect_adventure_main(self.frame, False)[0])
        self.app._recognition_paused = True
        self.assertIsNone(self.app._startup_navigation_result('offline', self.frame))
        self.app._recognition_paused = False
        self.app.stop_event.set()
        self.assertIsNone(self.app._startup_navigation_result('offline', self.frame))
        self.app._auto_tap_base.assert_not_called()

    def test_recovery_waits_through_transition_after_home_without_title_spam(self):
        self.app._autopcr_recovery_phase = 'return_title'
        self.app._start_autopcr_return_title_spam = Mock(side_effect=AssertionError('Must not spam after Home'))
        for _ in range(2):
            handled, _ = App._handle_autopcr_recovery(self.app, 'offline', self.frame, {'state': 'game_home'})
            self.assertTrue(handled)
        self.assertEqual(self.app._autopcr_recovery_phase, 'wait_adventure')
        self.assertTrue(self.app._autopcr_return_spam_paused)
        with patch.object(self.engine, 'detect_adventure_main', return_value=(False, 'transition')):
            App._handle_autopcr_recovery(self.app, 'offline', np.zeros_like(self.frame), {'state': 'unknown'})
        self.assertEqual(self.app._autopcr_recovery_phase, 'wait_adventure')
        self.assertTrue(self.app._autopcr_return_spam_paused)
        self.app._auto_tap_base.assert_called_once()

    def test_retry_wait_and_limit_do_not_spam_inputs(self):
        for _ in range(8):
            self.app._auto_home_to_adventure('offline', self.frame)
        self.app._auto_tap_base.assert_called_once()
        self.app._home_nav_click_attempts = 10
        result = self.app._auto_home_to_adventure('offline', self.frame)
        self.assertIn('10次', result['operation'])
        self.app._auto_tap_base.assert_called_once()

    def test_returned_home_after_retreat_can_enter_adventure(self):
        self.app._auto_retreat_after_failures = True
        for _ in range(2):
            result = self.engine.analyze(self.frame)
            action = App._auto_control(self.app, 'offline', self.frame, result)
        self.assertIn('底部', action)
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (467, 448))

    def test_event_banner_interrupts_home_then_resumes_adventure_and_liming(self):
        event = cv_imread_unicode(Path(__file__).parent / 'fixtures/startup_event_notice.png')
        self.app._active_serial = 'offline'
        self.app._startup_restart_pending = False
        self.app._title_tap_attempts = 10
        self.app._startup_navigation_result('offline', self.frame)
        self.assertTrue(self.app._startup_adventure_navigation)
        with patch('liming_maze_assistant.time.monotonic', return_value=1000.) as clock:
            first = self.app._startup_navigation_result('offline', event.copy())
            self.assertEqual(first['state'], 'notification_dialog')
            self.assertFalse(self.app._startup_adventure_navigation)
            self.assertEqual(self.app._home_nav_confirm_hits, 0)
            clock.return_value += .2
            self.app._startup_navigation_result('offline', event.copy())
        self.app._auto_tap_base.assert_called_once()
        self.app._startup_navigation_result('offline', self.frame)
        self.app._auto_tap_base.assert_called_once()
        self.app._startup_navigation_result('offline', self.frame)
        self.app._startup_navigation_result('offline', self.bright_adventure)
        self.assertEqual([call.args[2:4] for call in self.app._auto_tap_base.call_args_list],
                         [(416, 416), (467, 448), (755, 346)])
        self.assertEqual([call.args for call in self.app._send_automatic_input.call_args_list],
                         [('tap', 'offline', 416, 416), ('tap', 'offline', 467, 448), ('tap', 'offline', 755, 346)])

    def test_one_home_frame_then_notice_resumes_configured_recovery_point(self):
        self.app._startup_navigation_result('offline', self.frame)
        self.app._auto_tap_base.assert_not_called()
        self.assertTrue(self.app._startup_adventure_navigation)
        with patch.object(self.engine, '_ocr_recovery_roi', return_value=''):
            self.assertIsNone(self.app._startup_navigation_result('offline', self.notice))
        self.assertFalse(self.app._startup_adventure_navigation)
        self.assertFalse(self.app._confirm_startup_liming_main(self.notice)[0])
        with patch('liming_maze_assistant.threading.Thread', DeferredThread):
            self.app._start_startup_click_spam('offline', self.notice)
        self.app.stop_event.wait = lambda _: self.app._stop_startup_click_spam()
        self.app._startup_click_spam_thread.run()
        self.app._send_automatic_input.assert_called_once_with('tap', 'offline', 469, 460)

        # Closing the notice returns to Home, then the actual Adventure menu.
        self.app._startup_navigation_result('offline', self.frame)
        self.app._startup_navigation_result('offline', self.frame)
        self.app._startup_navigation_result('offline', self.bright_adventure)
        self.assertEqual([c.args[2:4] for c in self.app._auto_tap_base.call_args_list],
                         [(467, 448), (755, 346)])
        self.assertFalse(self.app._startup_click_spam_active)

    def test_actual_notice_after_adventure_releases_transition_but_pause_stop_block_spam(self):
        self.app._startup_navigation_result('offline', self.adventure)
        with patch.object(self.engine, '_ocr_recovery_roi', return_value=''):
            self.app._startup_navigation_result('offline', self.notice)
        self.assertFalse(self.app._startup_adventure_navigation)
        self.assertEqual(self.app._startup_recovery_stage, 'notice')
        self.app._auto_tap_base.reset_mock()
        self.app._send_automatic_input.reset_mock()
        with patch('liming_maze_assistant.threading.Thread', DeferredThread):
            for kind in ('pause', 'stop', 'main'):
                with self.subTest(kind=kind):
                    self.app._recognition_paused = kind == 'pause'
                    self.app._monitor_liming_main_seen = kind == 'main'
                    if kind == 'stop':
                        self.app.stop_event.set()
                    else:
                        self.app.stop_event.clear()
                    self.app._start_startup_click_spam('offline', self.notice)
                    self.assertIsNone(getattr(self.app, '_startup_click_spam_thread', None))
        self.app._send_automatic_input.assert_not_called()

    def test_menu_loading_and_missed_main_frame_never_tap_adventure_tab_again(self):
        # The user's recovery point is on Adventure, so a single stray tap
        # recreates the reported Adventure -> Liming -> Adventure loop.
        blank = np.zeros_like(self.frame)
        self.app._startup_navigation_result('offline', self.frame)
        self.app._startup_navigation_result('offline', self.frame)
        with patch.object(self.engine, '_ocr_recovery_roi', return_value=''):
            self.app._startup_navigation_result('offline', blank)
            self.app._start_startup_click_spam('offline', blank)
        self.assertIsNone(getattr(self.app, '_startup_click_spam_thread', None))
        self.app._startup_navigation_result('offline', self.adventure)
        self.app._send_automatic_input.reset_mock()
        # Loading, one main frame, a missed frame, then three real main frames.
        expected = [False, False, False, False, False, True]
        detections = [False, True, False, True, True, True]
        with patch.object(self.engine, '_ocr_recovery_roi', return_value=''), patch.object(
                self.engine, 'detect_limimg_main_screen',
                side_effect=[(ok, .9 if ok else 0, 'offline replay') for ok in detections]):
            for done in expected:
                self.app._startup_navigation_result('offline', blank)
                self.assertEqual(self.app._confirm_startup_liming_main(blank)[0], done)
                self.app._start_startup_click_spam('offline', blank)
                self.assertIsNone(getattr(self.app, '_startup_click_spam_thread', None))
        self.app._send_automatic_input.assert_not_called()
        self.assertEqual([c.args[2:4] for c in self.app._auto_tap_base.call_args_list],
                         [(467, 448), (755, 346)])

    def test_first_main_frame_protects_recovery_even_without_previous_navigation(self):
        blank = np.zeros_like(self.frame)
        with patch.object(self.engine, 'detect_limimg_main_screen',
                          side_effect=[(True, .9, 'main'), (False, 0, 'missed')]):
            self.app._confirm_startup_liming_main(blank)
            self.app._confirm_startup_liming_main(blank)
        self.assertEqual(self.app._startup_liming_confirm_hits, 0)
        self.app._start_startup_click_spam('offline', blank)
        self.assertIsNone(getattr(self.app, '_startup_click_spam_thread', None))
        self.app._send_automatic_input.assert_not_called()

    def test_delayed_recovery_worker_cannot_click_after_menu_navigation(self):
        with patch('liming_maze_assistant.threading.Thread', DeferredThread):
            self.app._start_startup_click_spam('offline', np.zeros_like(self.frame))
        delayed = self.app._startup_click_spam_thread
        self.app._startup_navigation_result('offline', self.adventure)
        self.app._send_automatic_input.reset_mock()
        delayed.run()
        self.app._send_automatic_input.assert_not_called()

    def test_actual_notice_requires_all_static_labels_and_visible_close(self):
        for size in ((833, 469), (1600, 900), (1920, 1080)):
            frame = cv2.resize(self.notice, size)
            frame = cv2.imdecode(cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)
            self.assertTrue(self.engine.detect_startup_notice(frame)[0], size)
        frame = self.notice.copy()
        frame[105:384, 35:794] = 20  # animated banners/news must not matter
        self.assertTrue(self.engine.detect_startup_notice(frame)[0])
        for source in (self.frame, self.adventure, self.bright_adventure,
                       np.zeros_like(self.frame), (self.notice * .4).astype(np.uint8)):
            self.assertFalse(self.engine.detect_startup_notice(source)[0])
        for x1, y1, x2, y2 in ((380, 20, 455, 53), (181, 56, 272, 86), (380, 398, 453, 436)):
            frame = self.notice.copy()
            frame[y1:y2, x1:x2] = 0
            self.assertFalse(self.engine.detect_startup_notice(frame)[0])

    def test_pause_and_fast_resume_during_navigation_analysis_discard_stale_frame(self):
        for detector, frame in (('detect_game_home', self.frame), ('detect_adventure_main', self.adventure)):
            with self.subTest(detector=detector):
                self.app._home_nav_confirm_hits = 1
                self.app._auto_tap_base.reset_mock()
                def paused_during_analysis(*args, **kwargs):
                    self.app._recognition_paused = False
                    self.app._recognition_pause_generation += 2
                    return True, 'old image before pause/resume'
                with patch.object(self.engine, detector, side_effect=paused_during_analysis):
                    self.assertIsNone(self.app._startup_navigation_result('offline', frame))
                self.app._auto_tap_base.assert_not_called()

    def test_new_bright_adventure_remains_actionable_across_animated_backgrounds(self):
        for source in (self.bright_adventure, self.adventure, self.bright_adventure):
            with self.subTest(frame=int(source[100, 100, 0])):
                self.assertTrue(self.engine.detect_adventure_main(source, use_ocr=False)[0])
                self.assertEqual(self.engine.analyze(source)['state'], 'adventure_main')
                self.app._startup_adventure_last_click_at = 0
                self.app._startup_navigation_result('offline', source)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)
        self.assertTrue(all(c.args[2:4] == (755, 346) for c in self.app._auto_tap_base.call_args_list))


if __name__ == '__main__':
    unittest.main()
