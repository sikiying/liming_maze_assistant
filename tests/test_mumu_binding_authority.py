"""ADB screen identity is authoritative over MuMu port hints and old handles."""
import ctypes
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import cv2
import numpy as np

from liming_maze_assistant import MuMuIpcCapture, ScreenCaptureManager, mumu_instance_id_from_serial


class MumuBindingAuthorityTests(unittest.TestCase):
    serial='127.0.0.1:16384'  # A plausible port convention alone suggests 0.

    def setUp(self):
        rng=np.random.default_rng(614)
        small=rng.integers(25,225,(90,160,3),dtype=np.uint8)
        self.target=cv2.resize(small,(833,469),interpolation=cv2.INTER_NEAREST)
        self.wrong=255-self.target
        self.adb=Mock()
        self.adb.screenshot.return_value=self.target
        self.manager=ScreenCaptureManager(self.adb,lambda:'自动（MuMu IPC优先）',lambda:'synthetic-root',force_mumu_ipc=False)
        self.addCleanup(self.manager.release)

    def captures(self,images):
        opened=[]
        def create(root,index):
            if index>=len(images):
                raise RuntimeError('synthetic unavailable instance')
            cap=SimpleNamespace(instance_id=index,dll_path=Path('synthetic.dll'),
                screenshot=Mock(return_value=images[index]),disconnect=Mock())
            opened.append(cap)
            return cap
        return create,opened

    def test_inferred_port_zero_with_foreign_screen_scans_and_binds_actual_instance_one(self):
        self.assertEqual(mumu_instance_id_from_serial(self.serial),0)
        create,opened=self.captures([self.wrong,self.target])
        with patch('liming_maze_assistant.discover_mumu_root',return_value=Path('synthetic-root')), \
             patch('liming_maze_assistant.MuMuIpcCapture',side_effect=create):
            frame,backend=self.manager.screenshot(self.serial)
        self.assertEqual(backend,'MuMu IPC')
        self.assertTrue(np.array_equal(frame,self.target))
        self.assertEqual(self.manager.mumu.instance_id,1)
        self.assertEqual(self.adb.screenshot.call_args_list,[call(self.serial),call(self.serial)])
        opened[0].disconnect.assert_called_once()
        opened[1].disconnect.assert_not_called()

    def test_identical_instance_screens_are_ambiguous_and_fall_back_to_explicit_serial_adb(self):
        create,opened=self.captures([self.target,self.target.copy()])
        with patch('liming_maze_assistant.discover_mumu_root',return_value=Path('synthetic-root')), \
             patch('liming_maze_assistant.MuMuIpcCapture',side_effect=create) as factory:
            frame,backend=self.manager.screenshot(self.serial)
            calls=factory.call_count
            again,again_backend=self.manager.screenshot(self.serial)
            self.assertEqual(factory.call_count,calls)
        self.assertEqual((backend,again_backend),('ADB(回退)','ADB(回退)'))
        self.assertIs(frame,self.target)
        self.assertIs(again,self.target)
        self.assertEqual([call.args for call in self.adb.screenshot.call_args_list],[(self.serial,)]*3)
        self.assertIsNone(self.manager.mumu)
        for cap in opened:
            cap.disconnect.assert_called_once()

    def test_old_cached_instance_is_only_a_hint_and_reconnect_rechecks_screen_identity(self):
        self.manager._serial_instance_cache[self.serial]=0
        create,opened=self.captures([self.wrong,self.target])
        with patch('liming_maze_assistant.discover_mumu_root',return_value=Path('synthetic-root')), \
             patch('liming_maze_assistant.MuMuIpcCapture',side_effect=create):
            cap=self.manager._get_mumu(self.serial)
        self.assertEqual(cap.instance_id,1)
        self.assertIs(cap,opened[1])
        self.assertEqual(self.manager._serial_instance_cache[self.serial],1)
        self.assertEqual(self.adb.screenshot.call_args_list,[call(self.serial),call(self.serial)])
        opened[0].disconnect.assert_called_once()

    def test_verified_same_serial_hot_path_reuses_connection_without_reprobing_or_trusting_port_hint(self):
        create,opened=self.captures([self.wrong,self.target])
        with patch('liming_maze_assistant.discover_mumu_root',return_value=Path('synthetic-root')) as discovery, \
             patch('liming_maze_assistant.MuMuIpcCapture',side_effect=create) as factory:
            first=self.manager._get_mumu(self.serial)
            calls=factory.call_count
            self.assertEqual(self.adb.screenshot.call_args_list,[call(self.serial),call(self.serial)])
            for _ in range(4):
                self.assertIs(self.manager._get_mumu(self.serial),first)
                self.assertEqual(self.adb.screenshot.call_args_list,[call(self.serial),call(self.serial)])
            self.assertEqual(factory.call_count,calls)
            discovery.assert_called_once()
        self.assertIs(first,opened[1])
        self.assertEqual(self.adb.screenshot.call_args_list,[call(self.serial),call(self.serial)])
        first.disconnect.assert_not_called()

    def test_target_page_changes_during_scan_reject_old_neighbor_match_and_use_serial_adb(self):
        # The old target page matches stationary neighbor 0. The actual target
        # has already changed by the time the scan ends; that stale match must
        # not authorize binding the neighbor's native handle.
        self.adb.screenshot.side_effect=[self.target,self.wrong,self.wrong]
        create,opened=self.captures([self.target,self.wrong])
        with patch('liming_maze_assistant.discover_mumu_root',return_value=Path('synthetic-root')), \
             patch('liming_maze_assistant.MuMuIpcCapture',side_effect=create):
            frame,backend=self.manager.screenshot(self.serial)
        self.assertEqual(backend,'ADB(回退)')
        self.assertIs(frame,self.wrong)
        self.assertEqual(self.adb.screenshot.call_args_list,[call(self.serial)]*3)
        self.assertIsNone(self.manager.mumu)
        for cap in opened:
            cap.disconnect.assert_called_once()

    def test_native_handle_failure_or_disconnect_never_blindly_reconnects_old_instance(self):
        for disconnected in (False,True):
            with self.subTest(disconnected=disconnected):
                cap=MuMuIpcCapture.__new__(MuMuIpcCapture)
                cap.connect_id=0 if disconnected else 123
                cap.instance_id=0
                cap.display_id=0
                cap.width,cap.height=8,8
                cap._buffer=(ctypes.c_ubyte*(8*8*4))(*([71]*(8*8*4)))
                cap.lib=SimpleNamespace(nemu_capture_display=Mock(side_effect=[0] if disconnected else [1,0]))
                def connect():
                    cap.connect_id=456
                    cap._buffer=(ctypes.c_ubyte*(8*8*4))(*([193]*(8*8*4)))
                def disconnect():
                    cap.connect_id=0
                    cap._buffer=None
                cap.connect=Mock(side_effect=connect)
                cap.disconnect=Mock(side_effect=disconnect)
                # A replacement native handle can point to an entirely new
                # emulator. Surface failure so the manager must revalidate or
                # use its explicitly addressed ADB fallback.
                with self.assertRaises(RuntimeError):
                    cap.screenshot()
                cap.connect.assert_not_called()


if __name__=='__main__':
    unittest.main()
