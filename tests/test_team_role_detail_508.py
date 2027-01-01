"""Character details opened by an unintended hold while entering a party."""
from pathlib import Path
from types import MethodType
import threading
import unittest
from unittest.mock import Mock

import cv2

import tests.test_battle_retreat_flow as battle
import tests.test_native_scan_input_guard as scan
from liming_maze_assistant import (
    App, AutomaticTeamInputCancelled, cv_imread_unicode, normalize_frame
)
from team_sort_controls import team_role_detail


FIXTURES = Path(__file__).parent / 'fixtures'
SAMPLE = FIXTURES / 'team_role_detail_508.png'


class CharacterDetailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        battle.BattleRetreatFlowTests.setUpClass()
        cls.frame = cv_imread_unicode(SAMPLE)

    def setUp(self):
        case = battle.BattleRetreatFlowTests()
        case.setUp()
        app = self.app = case.app
        app._auto_input_lock = threading.RLock()
        app._active_serial = 'mock-device'
        app.cfg.data['monitor'].update(auto_team_operation=True, auto_state_confirm_frames=2)
        app._auto_team_session_active = True
        app._auto_team_pending_name = 'queued'
        app._auto_team_committed_names = {'first'}
        app._auto_team_multi_boss_active_team = 2
        app._auto_team_preclear_burst_active = True
        app._base_to_device = App._base_to_device
        for name in ('_sync_api_event_context', '_sync_api_shop_context', '_sync_api_selection_context'):
            setattr(app, name, Mock())
        for name in ('_invalidate_fast_reuse', '_reset_team_frame_stability'):
            setattr(app, name, MethodType(getattr(App, name), app))

    def observe(self, frame):
        result, reused = App._analyze_with_team_stability(self.app, frame, self.app._active_serial)
        self.assertEqual(result['state'], 'team_role_detail')
        self.assertFalse(reused)
        self.app._apply_auto_action_guard(frame, result)
        return self.app._apply_auto_click_retry_guard(frame, result)

    def run_frame(self, frame):
        return App._auto_control(self.app, self.app._active_serial, frame, self.observe(frame))

    def test_popup_closes_at_bottom_and_preserves_the_current_team(self):
        self.assertIsNone(self.run_frame(self.frame.copy()))
        self.assertFalse(self.app._auto_team_preclear_burst_active)
        second = self.frame.copy()
        second[52:240, 22:254] = 0  # illustration and animation are irrelevant
        self.assertIn('角色详情', self.run_frame(second))
        self.app._send_automatic_input.assert_called_once_with('tap', 'mock-device', 279, 279)
        self.assertEqual(self.app._auto_team_committed_names, {'first'})
        self.assertEqual(self.app._auto_team_pending_name, 'queued')
        self.assertEqual(self.app._auto_team_multi_boss_active_team, 2)
        self.app._reset_auto_team_session.assert_not_called()
        self.assertIsNone(self.app._team_api_last_view)
        self.assertIsNone(self.app._last_fast_result)
        self.assertEqual(self.app._auto_pending_click['state'], 'team_role_detail')
        self.run_frame(self.frame.copy())
        self.run_frame(self.frame.copy())
        self.app._send_automatic_input.assert_called_once()

    def test_resolutions_and_letterbox_map_to_the_button(self):
        for w, h in [(558, 314), (833, 469), (1280, 720), (1600, 900), (1920, 1080)]:
            for dx, dy in [(0, 0), (0, 50), (70, 0)]:
                with self.subTest(size=(w,h), borders=(dx,dy)):
                    frame = cv2.copyMakeBorder(cv2.resize(self.frame, (w,h)), dy, dy, dx, dx, cv2.BORDER_CONSTANT)
                    normalized = normalize_frame(frame)
                    self.assertTrue(team_role_detail(normalized))
                    point = App._team_detail_button(normalized)
                    self.assertIsNotNone(point)
                    x,y = App._base_to_device(frame, *point)
                    self.assertLessEqual(abs(x-dx-w*.5), 3)
                    self.assertLessEqual(abs(y-dy-h*279/314), 3)

    def test_no_confusion_with_other_screens_or_ordinary_confirmations(self):
        negatives = [f for f in FIXTURES.rglob('*.png') if f != SAMPLE]
        self.assertGreaterEqual(len(negatives), 40)
        for path in negatives:
            with self.subTest(path=path.name):
                self.assertFalse(team_role_detail(normalize_frame(cv_imread_unicode(path))))

    def test_title_tabs_label_and_button_outline_are_independent(self):
        for x1,y1,x2,y2 in ((377,24,456,49), (418,113,797,151)):
            frame = normalize_frame(self.frame)
            frame[y1:y2,x1:x2] = 255
            self.assertFalse(team_role_detail(frame))
        for x1,y1,x2,y2 in ((389,404,445,426), (310,391,519,404)):
            frame = normalize_frame(self.frame)
            frame[y1:y2,x1:x2] = 255
            self.assertIsNone(App._team_detail_button(frame))
            self.run_frame(frame)
            self.run_frame(frame.copy())
        self.app._send_automatic_input.assert_not_called()

    def test_old_frame_and_obsolete_target_never_tap(self):
        self.run_frame(self.frame)
        self.run_frame(self.frame)
        self.app._send_automatic_input.assert_not_called()
        result = self.observe(self.frame.copy())
        self.assertTrue(result['detail_verified'])
        for name in ('chest_open_rewards.png', 'team_setup_retry_live.png', 'battle_end_ticket.png'):
            App._auto_control(self.app, 'mock-device', cv_imread_unicode(FIXTURES/name), result)
        self.app._send_automatic_input.assert_not_called()

    def test_device_or_pause_change_requires_new_observations(self):
        self.run_frame(self.frame.copy())
        self.app._active_serial = 'other-device'
        self.run_frame(self.frame.copy())
        self.app._recognition_pause_generation = 1
        self.run_frame(self.frame.copy())
        self.app._send_automatic_input.assert_not_called()
        self.assertIn('确认', self.run_frame(self.frame.copy()))
        self.app._send_automatic_input.assert_called_once_with('tap', 'other-device', 279, 279)

    def test_action_cooldown_and_retry_lock_still_apply(self):
        self.run_frame(self.frame.copy())
        result = self.observe(self.frame.copy())
        for flag in ('auto_click_retry_ready', 'auto_wait_ready', 'auto_state_confirmed'):
            App._auto_control(self.app, 'mock-device', self.frame, dict(result, **{flag:False}))
        self.app._auto_battle_running_lock = True
        self.run_frame(self.frame.copy())
        self.app._send_automatic_input.assert_not_called()

    def test_paused_stopped_or_manual_team_never_closes_detail(self):
        self.run_frame(self.frame.copy())
        self.app._recognition_paused = True
        self.run_frame(self.frame.copy())
        self.app._recognition_paused = False
        self.app.cfg.data['monitor']['auto_team_operation'] = False
        self.run_frame(self.frame.copy())
        self.app.cfg.data['monitor']['auto_team_operation'] = True
        self.app._auto_team_session_active = False
        self.run_frame(self.frame.copy())
        self.app._auto_team_session_active = True
        self.app.stop_event.set()
        self.run_frame(self.frame.copy())
        self.app._send_automatic_input.assert_not_called()

    def test_detail_blocks_swipe_during_automatic_row_scan(self):
        case = scan.NativeScanInputGuardTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.app.capture.screenshot.return_value = self.frame, 'sample'
        with self.assertRaises(AutomaticTeamInputCancelled):
            case.run_scan()
        with self.assertRaises(AutomaticTeamInputCancelled):
            App._team_test_wait_stable(case.app, scan.SERIAL, automatic=True)
        case.app.adb.swipe.assert_not_called()
        case.app.adb.tap.assert_not_called()
        self.assertFalse(case.app.engine.team_scan_completed)
