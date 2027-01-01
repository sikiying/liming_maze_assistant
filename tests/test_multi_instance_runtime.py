"""Multi-window isolation: native capture, device binding and process ownership."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

import cv2
import numpy as np

from liming_maze_assistant import App, ScreenCaptureManager, mumu_instance_id_from_serial
from runtime_support import DeviceSessionBusy, DeviceSessionLease


ROOT = Path(__file__).resolve().parents[1]
FLAGS = 0x08000000 if os.name == "nt" else 0


class DeviceLeaseTests(unittest.TestCase):
    def test_same_device_excluded_other_devices_independent_and_close_reusable(self):
        serial = "lease-test-" + uuid.uuid4().hex
        first = DeviceSessionLease(serial)
        self.addCleanup(first.close)
        with self.assertRaises(DeviceSessionBusy):
            DeviceSessionLease(serial)
        other = DeviceSessionLease(serial + "-other")
        self.addCleanup(other.close)
        first.close()
        first.close()
        replacement = DeviceSessionLease(serial)
        replacement.close()

    def test_localhost_aliases_cannot_bypass_ownership(self):
        port = 40000 + int(uuid.uuid4().hex[:4], 16) % 20000
        lease = DeviceSessionLease(f"localhost:{port}")
        self.addCleanup(lease.close)
        for host in ("127.0.0.1", "[::1]"):
            with self.subTest(host=host), self.assertRaises(DeviceSessionBusy):
                DeviceSessionLease(f"{host}:{port}")

    def test_emulator_console_and_adb_serial_alias_share_one_lease(self):
        port = 30000 + 2 * (int(uuid.uuid4().hex[:4], 16) % 5000)
        lease = DeviceSessionLease(f"emulator-{port}")
        self.addCleanup(lease.close)
        with self.assertRaises(DeviceSessionBusy):
            DeviceSessionLease(f"127.0.0.1:{port + 1}")

    def test_process_crash_releases_lease_without_stale_lock(self):
        serial = "lease-child-" + uuid.uuid4().hex
        script = (
            "import os, sys; from runtime_support import DeviceSessionLease; "
            "lease = DeviceSessionLease(sys.argv[1]); print('ready', flush=True); "
            "sys.stdin.readline(); os._exit(23)"
        )
        child = subprocess.Popen([sys.executable, "-u", "-c", script, serial], cwd=ROOT,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, creationflags=FLAGS)
        ready = queue.Queue()
        threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True).start()
        try:
            self.assertEqual(ready.get(timeout=10).strip(), "ready")
            with self.assertRaises(DeviceSessionBusy):
                DeviceSessionLease(serial)
            child.communicate("exit\n", timeout=10)
            self.assertEqual(child.returncode, 23)
            replacement = DeviceSessionLease(serial)
            replacement.close()
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=10)


class CaptureIsolationTests(unittest.TestCase):
    def manager(self):
        manager = ScreenCaptureManager(Mock(), lambda: "自动（MuMu IPC优先）", lambda: "test-root", force_mumu_ipc=False)
        self.addCleanup(manager.release)
        return manager

    @staticmethod
    def patterned_frame():
        rng = np.random.default_rng(42)
        small = rng.integers(20, 220, (90, 160, 3), dtype=np.uint8)
        return cv2.resize(small, (833, 469), interpolation=cv2.INTER_NEAREST)

    def test_unknown_serial_switch_cannot_reuse_previous_emulator(self):
        manager = self.manager()
        first = SimpleNamespace(instance_id=0, dll_path=Path("test.dll"), disconnect=Mock())
        second = SimpleNamespace(instance_id=1, dll_path=Path("test.dll"), disconnect=Mock())
        with patch("liming_maze_assistant.discover_mumu_root", return_value=Path("root")), \
             patch.object(manager, "_probe_mumu_instance", side_effect=[(first, 0, 0), (second, 1, 0)]) as probe:
            self.assertIs(manager._get_mumu("emulator-5554"), first)
            self.assertIs(manager._get_mumu("emulator-5554"), first)
            self.assertIs(manager._get_mumu("emulator-5556"), second)
            self.assertEqual(probe.call_count, 2)
            first.disconnect.assert_called_once()
            self.assertEqual(manager._mumu_serial, "emulator-5556")

    def test_probe_requires_unique_close_match_and_closes_rejected_handles(self):
        for mode in ("unique", "ambiguous", "unrelated"):
            with self.subTest(mode=mode):
                manager = self.manager()
                frame = self.patterned_frame()
                manager.adb.screenshot.return_value = frame
                other = 255 - frame
                images = [other, frame if mode != "unrelated" else other]
                if mode == "ambiguous":
                    images[0] = frame.copy()
                captures = []

                def create(root, index):
                    if index >= len(images):
                        raise RuntimeError("instance not running")
                    cap = SimpleNamespace(instance_id=index, screenshot=lambda: images[index], disconnect=Mock())
                    captures.append(cap)
                    return cap

                with patch("liming_maze_assistant.MuMuIpcCapture", side_effect=create):
                    if mode == "unique":
                        cap, index, difference = manager._probe_mumu_instance("emulator-test", Path("root"))
                        self.assertEqual(index, 1)
                        self.assertEqual(difference, 0)
                        captures[0].disconnect.assert_called_once()
                        cap.disconnect.assert_not_called()
                        cap.disconnect()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "无法唯一匹配"):
                            manager._probe_mumu_instance("emulator-test", Path("root"))
                        for cap in captures:
                            cap.disconnect.assert_called_once()

    def test_blank_loading_screen_never_selects_arbitrary_instance(self):
        manager = self.manager()
        manager.adb.screenshot.return_value = np.zeros((469, 833, 3), np.uint8)
        with patch("liming_maze_assistant.MuMuIpcCapture") as factory:
            with self.assertRaisesRegex(RuntimeError, "接近空白"):
                manager._probe_mumu_instance("emulator-test", Path("root"))
            factory.assert_not_called()

    def test_remote_serial_never_uses_local_mumu_port_mapping(self):
        self.assertEqual(mumu_instance_id_from_serial("127.0.0.1:16416"), 1)
        self.assertEqual(mumu_instance_id_from_serial("localhost:16384"), 0)
        self.assertIsNone(mumu_instance_id_from_serial("192.0.2.1:16384"))
        manager = self.manager()
        with patch("liming_maze_assistant.MuMuIpcCapture") as factory:
            with self.assertRaisesRegex(RuntimeError, "网络 ADB"):
                manager._get_mumu("192.0.2.1:16384")
            factory.assert_not_called()

    def test_parallel_route_and_monitor_captures_serialize_native_buffer(self):
        manager = self.manager()
        lock = threading.Lock()
        active = 0
        peak = 0

        def get_capture(serial, cancel):
            def screenshot():
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(.03)
                frame = np.full((8, 8, 3), int(serial), np.uint8)
                with lock:
                    active -= 1
                return frame
            return SimpleNamespace(screenshot=screenshot)

        with patch.object(manager, "_get_mumu", side_effect=get_capture), ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(manager.screenshot, ["1", "2", "3", "4"]))
        self.assertEqual(peak, 1)
        for index, (frame, backend) in enumerate(results, 1):
            self.assertTrue(np.all(frame == index))
            self.assertEqual(backend, "MuMu IPC")
        manager.adb.screenshot.assert_not_called()

    def test_timeout_and_reset_never_disconnect_or_duplicate_running_native_call(self):
        manager = self.manager()
        manager._mumu_guard_timeout_s = .5
        native_started = threading.Event()
        unblock_native = threading.Event()
        fallback = np.full((8, 8, 3), 8, np.uint8)
        fresh = np.full((8, 8, 3), 2, np.uint8)
        manager.adb.screenshot.return_value = fallback

        def blocked_capture():
            native_started.set()
            unblock_native.wait(5)
            return np.zeros((8, 8, 3), np.uint8)

        old = SimpleNamespace(screenshot=blocked_capture, disconnect=Mock())
        new = SimpleNamespace(screenshot=lambda: fresh, disconnect=Mock())
        calls = []

        def connect(serial, cancel):
            cap = old if not calls else new
            calls.append(cap)
            manager.mumu = cap
            manager._mumu_serial = serial
            return cap

        with patch.object(manager, "_get_mumu", side_effect=connect):
            try:
                frame, backend = manager.screenshot("device")
                self.assertTrue(native_started.is_set())
                self.assertIs(frame, fallback)
                self.assertEqual(backend, "ADB(回退)")
                old.disconnect.assert_not_called()
                self.assertFalse(manager.reset_mumu())
                for _ in range(3):
                    self.assertIs(manager.screenshot("device")[0], fallback)
                self.assertEqual(len(calls), 1)
                old.disconnect.assert_not_called()
            finally:
                unblock_native.set()
                manager._mumu_guard_thread.join(timeout=3)
            old.disconnect.assert_called_once()
            self.assertIsNone(manager.mumu)
            self.assertTrue(manager.reset_mumu())
            self.assertIs(manager.screenshot("device")[0], fresh)
            self.assertEqual(len(calls), 2)

    def test_opencv_pool_does_not_scale_to_all_cpu_cores_per_window(self):
        self.assertLessEqual(cv2.getNumThreads(), 2)


class DeviceSelectionTests(unittest.TestCase):
    def refresh(self, app):
        with patch('liming_maze_assistant.scan_adb_devices', side_effect=lambda adb, **_kwargs: adb.devices()):
            App.refresh_devices_safe(app)
            deadline = time.monotonic() + 2
            while app._adb_refresh_results.empty() and time.monotonic() < deadline:
                time.sleep(.005)
            App._poll_device_refresh(app)

    def app(self, devices, **values):
        current = [values.pop("previous", "")]
        app = SimpleNamespace(
            serial_var=SimpleNamespace(get=lambda: current[0], set=lambda value: current.__setitem__(0, value)),
            cfg=SimpleNamespace(data={"monitor": {"serial": ""}}), device_combo={},
            adb=SimpleNamespace(devices=Mock(return_value=devices)), log=Mock(), **values)
        return app

    def test_running_or_explicitly_selected_offline_device_is_never_replaced(self):
        for values in ({"_active_serial": "old", "previous": "other"},
                       {"previous": "old"}, {"_launch_serial": "old"}):
            with self.subTest(values=values):
                app = self.app([("other", "device"), ("old", "offline")], **values)
                self.refresh(app)
                self.assertEqual(app.serial_var.get(), "old")

    def test_multiple_devices_without_explicit_binding_wait_for_selection(self):
        app = self.app([("one", "device"), ("two", "device")])
        app.cfg.data["monitor"]["serial"] = "one"
        self.refresh(app)
        self.assertEqual(app.serial_var.get(), "")

    def test_single_device_can_still_be_selected_automatically(self):
        app = self.app([("one", "device")])
        self.refresh(app)
        self.assertEqual(app.serial_var.get(), "one")

    def test_scan_error_does_not_erase_selected_device(self):
        app = self.app([], previous="one")
        app.adb.devices.side_effect = RuntimeError("offline")
        self.refresh(app)
        self.assertEqual(app.serial_var.get(), "one")


class ProxyOwnershipTests(unittest.TestCase):
    def app(self):
        app = SimpleNamespace(_labyrinth_proxy_lock=threading.RLock(), _labyrinth_proxy=None,
                              _start_labyrinth_proxy_locked=Mock(), _stop_labyrinth_proxy_locked=Mock(),
                              stop_event=threading.Event(), monitor_thread=None, log=Mock())
        return app

    def test_other_window_cannot_rewrite_owned_device_proxy(self):
        serial = "proxy-test-" + uuid.uuid4().hex
        owner = DeviceSessionLease(serial)
        self.addCleanup(owner.close)
        app = self.app()
        App._start_labyrinth_proxy(app, serial)
        app._start_labyrinth_proxy_locked.assert_not_called()
        app._stop_labyrinth_proxy_locked.assert_not_called()
        self.assertIn("占用", app.log.call_args.args[0])

    def test_proxy_restart_keeps_lease_and_final_stop_releases_it(self):
        serial = "proxy-test-" + uuid.uuid4().hex
        app = self.app()
        app._start_labyrinth_proxy_locked.side_effect = lambda _: setattr(app, "_labyrinth_proxy", object())
        App._start_labyrinth_proxy(app, serial)
        self.addCleanup(lambda: getattr(app, "_device_session_lease", None) and app._device_session_lease.close())
        lease = app._device_session_lease
        App._start_labyrinth_proxy(app, serial)
        self.assertIs(app._device_session_lease, lease)
        app.monitor_thread = SimpleNamespace(is_alive=lambda: True)
        App._stop_labyrinth_proxy(app)
        with self.assertRaises(DeviceSessionBusy):
            DeviceSessionLease(serial)
        app.stop_event.set()
        App._stop_labyrinth_proxy(app)
        replacement = DeviceSessionLease(serial)
        replacement.close()

    def test_start_failure_releases_lease_for_retry(self):
        serial = "proxy-test-" + uuid.uuid4().hex
        app = self.app()
        app._start_labyrinth_proxy_locked.side_effect = RuntimeError("failed")
        with self.assertRaisesRegex(RuntimeError, "failed"):
            App._start_labyrinth_proxy(app, serial)
        replacement = DeviceSessionLease(serial)
        replacement.close()


if __name__ == "__main__":
    unittest.main()
