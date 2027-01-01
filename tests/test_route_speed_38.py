"""Virtual-clock replay of a dropped map Back tap during a floor change."""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

import liming_maze_assistant as assistant
from liming_maze_assistant import App, ConfigManager, DecisionEngine, RouteOperationCancelled, cv_imread_unicode


SERIAL = 'route-speed-replay'


class RouteBackRetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cfg = ConfigManager(cls.root / 'isolated.json')
        cfg.save = Mock()
        cfg.data['monitor']['use_ocr'] = False
        cls.engine = DecisionEngine(cfg)
        fixtures = Path(__file__).parent / 'fixtures'
        cls.maps = [cv_imread_unicode(str(fixtures / name), cv2.IMREAD_COLOR) for name in (
            'route_map_10202.png', 'route_map_return_event_role.png', 'route_map_false_battle_lock_20261113.png')]
        cls.main = cv_imread_unicode(str(fixtures / 'liming_main_no_challenge_live.png'), cv2.IMREAD_COLOR)

    def setUp(self):
        self.enterContext(patch.object(assistant.time, 'monotonic', side_effect=lambda: self.now))
        self.reset()

    def reset(self):
        self.now = 100.
        self.taps = []
        self.count = 0
        self.map = self.maps[0]
        self.path = self.root / 'progress.json'
        self.path.write_text('{}', encoding='utf-8')
        self.hook = None
        self.switch_at = 102.
        self.backend = 'MuMu IPC'
        self.app = app = SimpleNamespace(
            cfg=SimpleNamespace(device_serial=SERIAL, data={'monitor': {'auto_no_change_retry_seconds': 1.0}}),
            _active_serial=SERIAL, _auto_input_lock=threading.RLock(), stop_event=threading.Event(),
            _auto_route_cycle_phase='verifying', _auto_route_runtime_busy=True,
            _route_progress_provider=SimpleNamespace(file_path=self.path),
            _configured_click_point=lambda _: (31, 30), _auto_ready=lambda: True,
            capture=SimpleNamespace(screenshot=self.capture), _auto_tap_base=self.tap, log=Mock(),
            engine=SimpleNamespace(
                detect_route_map_by_retreat=lambda frame: (frame.shape == self.map.shape, 'map'),
                find_limimg_main_start_button=lambda frame: ((525, 270) if frame is self.main else None, .99, 'main'),
                find_route_retreat_button=lambda _: ((588, 422), .87, 'retreat'),
                _route_map_footer_confirmation=Mock(return_value=(True, 'both')),
                detect_shop_purchase_confirm=Mock(return_value={}),
                detect_move_target_confirm_popup=Mock(return_value={'visible': False})))
        app.stop_event.wait = self.wait

    def wait(self, seconds):
        self.now += seconds
        return self.app.stop_event.is_set()

    def capture(self, serial):
        self.assertEqual(serial, SERIAL)
        self.count += 1
        if self.count > 120:
            self.fail('the route wait lost its deadline')
        if self.hook and self.count == 3:
            override = self.hook()
            if isinstance(override, np.ndarray):
                return override, self.backend
        if self.now >= self.switch_at and not any(x == 525 for _, x, _ in self.taps):
            return self.main, self.backend
        return self.map.copy(), self.backend

    def tap(self, serial, frame, x, y, label):
        self.taps.append((self.now, x, y))
        self.app._last_stall_input = (serial, 'tap', App._base_to_device(frame, x, y), self.now)
        return True

    def recenter(self):
        return App._runtime_recenter_map_for_position_check(self.app, SERIAL)

    def test_real_map_and_main_controls(self):
        app = SimpleNamespace(engine=self.engine)
        for frame in self.maps:
            self.assertIsNotNone(App._route_back_retry_frame(app, frame))
        self.assertIsNone(App._route_back_retry_frame(app, self.main))
        self.assertIsNone(App._route_back_retry_frame(app, np.zeros_like(self.map)))

    def test_dropped_back_retries_once_before_timeout_then_departs_once(self):
        self.app.engine = self.engine
        self.recenter()
        self.assertEqual([x for _, x, _ in self.taps], [31, 31, 525])
        self.assertGreaterEqual(self.taps[1][0], 101.25)
        self.assertLess(self.taps[1][0], 102)
        self.assertLess(self.now, 104)

    def test_normal_transition_and_retry_opt_out(self):
        for mode in ('normal', 'disabled', 'long_cooldown', 'no_progress'):
            with self.subTest(mode=mode):
                self.reset()
                if mode == 'normal':
                    self.switch_at = 100.4
                if mode == 'disabled':
                    self.app.cfg.data['monitor']['fast_verified_actions'] = False
                if mode == 'long_cooldown':
                    self.app.cfg.data['monitor']['auto_no_change_retry_seconds'] = 3
                if mode == 'no_progress':
                    self.app._route_progress_provider = None
                self.recenter()
                self.assertEqual([x for _, x, _ in self.taps], [31, 525])

    def test_loading_popup_input_or_api_change_permanently_disarms_this_retry(self):
        scenarios = {
            'non-map': lambda: np.zeros((100, 100, 3), np.uint8),
            'camera': lambda: np.roll(self.map, 45, axis=1),
            'modal': lambda: setattr(self.app.engine.detect_shop_purchase_confirm, 'return_value',
                                     {'centered_dialog_present': True}),
            'move': lambda: setattr(self.app.engine.detect_move_target_confirm_popup, 'return_value', {'visible': True}),
            'progress': lambda: self.path.write_text('{"currentBlockId": 88}', encoding='utf-8'),
            'context': lambda: setattr(self.app.engine, 'current_api_progress_context', {'enterId': 7}),
            'input': lambda: setattr(self.app, '_last_stall_input', (SERIAL, 'tap', (31, 30), self.now)),
            'transport': lambda: setattr(self.app, '_monitor_transport_blocked', True),
            'backend': lambda: setattr(self, 'backend', 'ADB'),
            'frame_gap': lambda: self.wait(1.5),
            'session': lambda: setattr(self.app, '_session_rejection_hold', 'rejected'),
        }
        for mode, hook in scenarios.items():
            with self.subTest(mode=mode):
                self.reset()
                self.switch_at = 103.5
                self.hook = hook
                self.recenter()
                self.assertEqual([x for _, x, _ in self.taps], [31, 525])

    def test_pause_stop_owner_and_device_changes_cancel_before_more_input(self):
        for field, value in (('_recognition_paused', True), ('_recognition_pause_generation', 2),
                             ('_team_decision_generation', 1), ('_auto_route_runtime_owner', object()),
                             ('_active_serial', 'different'), ('_managed_start_generation', 1),
                             ('_startup_recovery_generation', 1), ('stop', True)):
            with self.subTest(field=field):
                self.reset()
                self.hook = self.app.stop_event.set if field == 'stop' else lambda: setattr(self.app, field, value)
                with self.assertRaises(RouteOperationCancelled):
                    self.recenter()
                self.assertEqual(len(self.taps), 1)

    def test_even_a_permanently_stuck_map_never_gets_a_third_back(self):
        self.switch_at = 200
        with self.assertRaisesRegex(RuntimeError, '主界面超时'):
            self.recenter()
        self.assertEqual([x for _, x, _ in self.taps], [31, 31])
        self.assertLess(self.now, 111)
