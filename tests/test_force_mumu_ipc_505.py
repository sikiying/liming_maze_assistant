"""Regression cases for the 16512 restart and the live shared screenshot policy."""
import queue
import threading
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import MuMuIpcPending, ScreenCaptureManager
from mumu_ipc_toggle import MuMuIpcToggle
from shared_toggle_settings import SharedMuMuIpcSettings
from tests import test_mumu_capture_recovery as binding
from tests import test_monitor_device_offline as offline
from tests import test_team_portrait_toggle_ui as ui


class ForcedCaptureTests(unittest.TestCase):
    def setUp(self):
        case = binding.MuMuCaptureRecoveryTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        case.serial = '127.0.0.1:16512'
        case.method = 'ADB'
        self.manager = case.manager = ScreenCaptureManager(case.adb, lambda: case.method, lambda: 'synthetic')
        self.addCleanup(self.manager.release)

    def test_default_overrides_adb_and_revalidates_new_instance_after_ret_one(self):
        case = self.case
        case.capture('MuMu IPC')
        old = self.manager.mumu
        old.screenshot.side_effect = RuntimeError('MuMu IPC 截图失败，ret=1')
        with self.assertRaisesRegex(MuMuIpcPending, 'ret=1'):
            case.capture()
        case.images = [case.target.copy(), case.other]
        with self.assertRaises(MuMuIpcPending):
            case.capture()
        self.assertEqual(case.adb.screenshot.call_count, 2)
        case.now += 3
        self.assertIs(case.capture('MuMu IPC'), case.images[0])
        old.disconnect.assert_called_once()
        self.assertEqual(self.manager.mumu.instance_id, 0)
        self.assertEqual(case.adb.screenshot.call_count, 4)
        self.assertTrue(all(x.args == (case.serial,) for x in case.adb.screenshot.call_args_list))
        for _ in range(4):
            case.capture('MuMu IPC')
        self.assertEqual(case.adb.screenshot.call_count, 4)
        self.manager.force_mumu_ipc = False
        self.assertIs(case.capture('ADB'), case.target)

    def test_ambiguous_screens_retry_past_normal_budget_never_emit_adb(self):
        case = self.case
        case.images = [case.target, case.target.copy()]
        for _ in range(6):
            with self.assertRaisesRegex(MuMuIpcPending, '无法唯一匹配'):
                case.capture()
            self.assertIsNone(self.manager.mumu)
            case.now += 6
        case.images[0] = case.other
        self.assertIs(case.capture('MuMu IPC'), case.images[1])
        self.manager.release()
        with self.assertRaisesRegex(MuMuIpcPending, '已关闭'):
            case.capture()

    def test_no_reentry_or_disconnect_during_timeout_then_new_binding(self):
        case = self.case
        case.capture('MuMu IPC')
        old = self.manager.mumu
        unblock = threading.Event()
        old.screenshot.side_effect = lambda: unblock.wait(10)
        self.manager._mumu_guard_timeout_s = .5
        try:
            with self.assertRaises(MuMuIpcPending):
                case.capture()
            case.now += 12
            with self.assertRaises(MuMuIpcPending):
                case.capture()
            self.assertEqual(len(case.handles), 2)
            old.disconnect.assert_not_called()
        finally:
            unblock.set()
            self.manager._mumu_guard_thread.join(3)
        old.disconnect.assert_called_once()
        case.capture('MuMu IPC')
        self.assertIsNot(self.manager.mumu, old)

    def test_enabling_after_permanent_adb_fallback_works_without_process_restart(self):
        case = self.case
        case.method = '自动（MuMu IPC优先）'
        self.manager.force_mumu_ipc = False
        case.capture('MuMu IPC')
        self.manager.mumu.screenshot.side_effect = RuntimeError('ret=1')
        case.capture()
        self.assertTrue(self.manager._mumu_guard_disabled)
        self.manager.force_mumu_ipc = True
        case.capture('MuMu IPC')
        self.assertFalse(self.manager._mumu_guard_disabled)

    def test_network_adb_cannot_use_local_instance(self):
        with self.assertRaisesRegex(MuMuIpcPending, '网络 ADB'):
            self.case.capture(serial='192.0.2.1:16512')
        self.case.factory.assert_not_called()

    def test_force_ignores_previous_automatic_retry_deadline(self):
        case = self.case
        case.method = '自动（MuMu IPC优先）'
        self.manager.force_mumu_ipc = False
        case.adb.screenshot.return_value = case.blank
        case.capture()
        case.adb.screenshot.return_value = case.target
        self.manager.force_mumu_ipc = True
        case.capture('MuMu IPC')

    def test_slow_binding_gets_time_for_both_references_hot_capture_keeps_normal_timeout(self):
        deadlines = []
        original = queue.Queue.get
        def observe(q, block=True, timeout=None):
            deadlines.append(timeout)
            return original(q, block=block, timeout=timeout)
        with patch.object(queue.Queue, 'get', observe):
            self.case.capture('MuMu IPC')
            self.case.capture('MuMu IPC')
        self.assertEqual(deadlines, [7.5, 2.5])

    def test_ui_full_does_not_hide_next_notice_and_recovered_warning_is_ignored(self):
        fixture = offline.MonitorDeviceOfflineTests()
        app = fixture.app(waits=2)
        app.capture.screenshot.side_effect = MuMuIpcPending('ret=1')
        app.ui_queue = queue.Queue(maxsize=1)
        app.ui_queue.put(('error', 'earlier'))
        first_wait = app.stop_event.wait
        def wait(duration):
            if not app.stop_event.waits:
                app.ui_queue.get_nowait()
            first_wait(duration)
        app.stop_event.wait = wait
        fixture.run_monitor(app)
        self.assertEqual(fixture.notices(app)[0][-1], 'ipc_wait')
        app.stop_event.stopped = False
        app._monitor_transport_blocked = False
        fixture.poll(app)
        app.operation_label.config.assert_not_called()

    def test_monitor_waits_for_verified_capture_before_allowing_input(self):
        fixture = offline.MonitorDeviceOfflineTests()
        app = fixture.app(waits=3)
        app._startup_click_spam_active = app._auto_team_preclear_burst_active = True
        frame = app.capture.screenshot.return_value[0]
        app.capture.screenshot.side_effect = [MuMuIpcPending('ret=1'), MuMuIpcPending('重试'),
                                              (frame, 'MuMu IPC'), (frame, 'MuMu IPC')]
        fixture.run_monitor(app)
        self.assertEqual(app._recognition_pause_generation, 1)
        self.assertFalse(app._monitor_transport_blocked)
        self.assertFalse(app._startup_click_spam_active or app._auto_team_preclear_burst_active)
        self.assertTrue(all(c.args[0][-1] == 'get-state' for c in app.adb.run.call_args_list))
        app._analyze_with_team_stability.assert_called_once()
        app._reset_team_frame_stability.assert_called_once()
        self.assertIn('强制启用 MuMu IPC', fixture.notices(app)[0][1])


class SharedPolicyTests(unittest.TestCase):
    def test_manager_and_assistant_follow_same_file_and_keep_explicit_off(self):
        case = ui.TeamPortraitToggleTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        win = case.window()
        manager = win.force_mumu_ipc_toggle
        capture = Mock()
        assistant = MuMuIpcToggle(win.update_notice, Mock(), capture)
        setting = SharedMuMuIpcSettings(case.root)
        self.assertTrue(setting.read())
        self.assertIs(capture.force_mumu_ipc, True)
        manager.invoke()
        assistant.poll(initial=True)
        self.assertIs(capture.force_mumu_ipc, False)
        self.assertFalse(case.window().force_mumu_ipc_toggle.instate(['selected']))
        assistant.invoke()
        manager.poll(initial=True)
        self.assertTrue(manager.instate(['selected']))
        self.assertTrue(setting.poll())
        self.assertFalse(win.team_portrait_var.get())
        with patch('shared_toggle_settings.atomic_json', side_effect=PermissionError), \
                patch('mumu_ipc_toggle.messagebox.showerror') as error:
            assistant.invoke()
        error.assert_called_once()
        self.assertTrue(assistant.instate(['selected']))
        self.assertIs(capture.force_mumu_ipc, True)
        case.launcher.assert_not_called()
