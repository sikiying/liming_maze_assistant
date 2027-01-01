"""Exercise startup retries using only synthetic ADB pictures and native handles."""
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import ScreenCaptureManager


class MuMuCaptureRecoveryTests(unittest.TestCase):
    serial = "127.0.0.1:16384"

    def setUp(self):
        self.now = 0.0
        self.method = "自动（MuMu IPC优先）"
        rng = np.random.default_rng(55)
        self.target = cv2.resize(rng.integers(20, 225, (90, 160, 3), dtype=np.uint8),
                                 (833, 469), interpolation=cv2.INTER_NEAREST)
        self.other = 255 - self.target
        self.blank = np.zeros_like(self.target)
        self.images = [self.other, self.target]
        self.handles = []
        self.adb = Mock()
        self.adb.screenshot.return_value = self.target
        self.manager = ScreenCaptureManager(self.adb, lambda: self.method, lambda: "synthetic", force_mumu_ipc=False)
        self.enterContext(patch("liming_maze_assistant.time.monotonic", side_effect=lambda: self.now))
        self.enterContext(patch("liming_maze_assistant.discover_mumu_root", return_value=Path("synthetic")))
        self.factory = self.enterContext(patch("liming_maze_assistant.MuMuIpcCapture", side_effect=self.open))
        self.addCleanup(self.manager.release)

    def open(self, root, index):
        if index >= len(self.images):
            raise RuntimeError("no such instance")
        handle = SimpleNamespace(instance_id=index, dll_path=Path("synthetic.dll"),
                                 screenshot=Mock(return_value=self.images[index]), disconnect=Mock())
        self.handles.append(handle)
        return handle

    def capture(self, backend="ADB(回退)", serial=None):
        frame, actual = self.manager.screenshot(serial or self.serial)
        self.assertEqual(actual, backend)
        return frame

    def test_blank_waits_for_recent_stable_frames_then_binds_unique_instance_and_reuses_it(self):
        self.adb.screenshot.return_value = self.blank
        self.capture()
        self.adb.screenshot.return_value = self.target
        self.now = 7
        self.capture()
        self.capture()
        self.now = 10
        self.adb.screenshot.return_value = self.blank
        self.capture()
        self.adb.screenshot.return_value = self.target
        self.capture()
        self.now = 15
        self.capture()  # stale predecessor
        self.adb.screenshot.return_value = self.other
        self.capture()  # moving
        self.adb.screenshot.return_value = self.target
        self.capture()
        self.factory.assert_not_called()
        self.adb.screenshot.reset_mock()
        self.assertIs(self.capture("MuMu IPC"), self.target)
        self.assertEqual(self.adb.screenshot.call_count, 2, "stable sample plus fresh final verification")
        self.assertEqual(self.manager.mumu.instance_id, 1)
        self.handles[0].disconnect.assert_called_once()
        self.adb.screenshot.reset_mock()
        self.assertIs(self.capture("MuMu IPC"), self.target)
        self.adb.screenshot.assert_not_called()

    def test_ambiguous_instances_exhaust_budget_then_require_manual_reset(self):
        self.images = [self.target, self.target]
        self.capture()
        for attempt, delay in enumerate((8, 20, 45), 1):
            self.now += delay - 1
            self.capture()
            self.capture()
            self.assertEqual(len(self.handles), attempt * 2)
            self.now += 1
            self.capture()
            self.capture()
            self.assertEqual(len(self.handles), (attempt + 1) * 2)
        for cap in self.handles:
            cap.disconnect.assert_called_once()
        self.images = [self.target]
        self.now += 100
        self.capture()
        self.capture()
        self.assertEqual(len(self.handles), 8)
        self.assertTrue(self.manager.reset_mumu())
        self.capture("MuMu IPC")

    def test_transition_during_retry_returns_fresh_adb_and_never_publishes_old_handle(self):
        self.adb.screenshot.return_value = self.blank
        self.capture()
        self.now = 10
        self.adb.screenshot.return_value = self.target
        self.capture()
        # Stable sample doubles as the initial ADB reference. Final reference changes during the scan.
        self.adb.screenshot.side_effect = [self.target, self.other, self.blank]
        self.assertIs(self.capture(), self.blank)
        self.assertIsNone(self.manager.mumu)
        for cap in self.handles:
            cap.disconnect.assert_called_once()
        self.adb.screenshot.side_effect = None
        self.now += 22
        self.capture()
        self.capture("MuMu IPC")

    def test_slow_worker_start_requires_new_reference_even_if_previous_frame_was_stable(self):
        self.adb.screenshot.return_value = self.blank
        self.capture()
        self.now = 10
        self.adb.screenshot.return_value = self.target
        self.capture()
        original = self.manager._get_mumu

        def delayed(serial, cancel):
            self.now += 1
            return original(serial, cancel)

        # The delayed probe must reread the screen and reject the new blank reference.
        self.adb.screenshot.side_effect = [self.target, self.blank, self.other]
        with patch.object(self.manager, "_get_mumu", side_effect=delayed):
            self.assertIs(self.capture(), self.other)
        self.factory.assert_not_called()

    def test_pending_retry_cannot_follow_another_device_or_override_adb_or_release(self):
        self.adb.screenshot.return_value = self.blank
        self.capture()
        self.now = 10
        self.adb.screenshot.return_value = self.target
        for _ in range(2):
            self.capture(serial="127.0.0.1:16416")
            self.adb.screenshot.assert_called_with("127.0.0.1:16416")
        self.method = "ADB"
        self.capture("ADB")
        self.capture("ADB")
        self.method = "MuMu IPC"
        self.manager.release()
        self.capture()
        self.capture()
        self.factory.assert_not_called()

    def test_initial_timeout_waits_for_cancelled_worker_to_exit_before_probing_again(self):
        self.manager._mumu_guard_timeout_s = 0.5
        unblock = threading.Event()
        started = threading.Event()

        def blocked_open(root, index):
            handle = self.open(root, index)
            started.set()
            unblock.wait(5)
            return handle

        self.factory.side_effect = blocked_open
        try:
            self.capture()
            self.assertTrue(started.is_set())
            self.now = 60
            for _ in range(3):
                self.capture()
            self.assertEqual(len(self.handles), 1)
            self.handles[0].disconnect.assert_not_called()
        finally:
            unblock.set()
            self.manager._mumu_guard_thread.join(2)
        self.handles[0].disconnect.assert_called_once()
        self.factory.side_effect = self.open
        self.capture()
        self.capture("MuMu IPC")
        self.assertIs(self.manager.mumu, self.handles[-1])

    def test_timeout_after_established_connection_stays_disabled(self):
        self.capture("MuMu IPC")
        self.manager._mumu_guard_timeout_s = 0.5
        unblock = threading.Event()
        handle = self.manager.mumu
        handle.screenshot.side_effect = lambda: unblock.wait(5)
        try:
            self.capture()
        finally:
            unblock.set()
            self.manager._mumu_guard_thread.join(2)
        handle.disconnect.assert_called_once()
        self.now = 100
        self.capture()
        self.capture()
        self.assertEqual(len(self.handles), 2)


if __name__ == "__main__":
    unittest.main()
