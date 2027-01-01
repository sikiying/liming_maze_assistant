from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from device_proxy_cleanup import ANDROID_PROXY_KEYS, clear_idle_device_proxy
from multi_instance import MultiInstanceManager, ProfileStore
from liming_maze_assistant import App


class DeviceProxyCleanupTests(unittest.TestCase):
    def adb(self):
        adb = Mock()
        adb.devices.return_value = [('device-a', 'device'), ('device-b', 'device')]
        adb.run.return_value = 'null'
        return adb

    def test_all_writes_and_reboot_target_only_captured_serial(self):
        adb = self.adb()
        lease = Mock()
        with patch('device_proxy_cleanup.DeviceSessionLease', return_value=lease) as reserve:
            self.assertIn('device-a', clear_idle_device_proxy(adb, 'device-a'))
        reserve.assert_called_once_with('device-a')
        commands = [call.args[0] for call in adb.run.call_args_list]
        self.assertTrue(all(command[:2] == ['-s', 'device-a'] for command in commands))
        self.assertEqual(commands[-1], ['-s', 'device-a', 'reboot'])
        self.assertEqual([cmd[-1] for cmd in commands if cmd[2:5] == ['shell', 'settings', 'delete']], list(ANDROID_PROXY_KEYS))
        self.assertNotIn('device-b', repr(commands))
        lease.close.assert_called_once()

    def test_offline_or_unverifiable_device_is_never_rebooted(self):
        for mode in ('offline', 'verification-failed'):
            with self.subTest(mode=mode):
                adb = self.adb()
                if mode == 'offline':
                    adb.devices.return_value = [('device-b', 'device')]
                else:
                    adb.run.return_value = '10.0.2.2:3128'
                lease = Mock()
                with patch('device_proxy_cleanup.DeviceSessionLease', return_value=lease), self.assertRaises(RuntimeError):
                    clear_idle_device_proxy(adb, 'device-a')
                self.assertFalse(any(c.args[0][-1] == 'reboot' for c in adb.run.call_args_list))
                lease.close.assert_called_once()

    def test_device_lease_conflict_prevents_all_adb_commands(self):
        adb = self.adb()
        with patch('device_proxy_cleanup.DeviceSessionLease', side_effect=RuntimeError('busy')), self.assertRaises(RuntimeError):
            clear_idle_device_proxy(adb, 'device-a')
        adb.devices.assert_not_called()
        adb.run.assert_not_called()

    def test_assistant_command_rejects_changed_selected_device_before_adb(self):
        app = SimpleNamespace(serial_var=Mock(), log=Mock(), adb=Mock())
        app.serial_var.get.return_value = 'device-b'
        App.clear_selected_device_proxy_ui(app, confirm=False, expected_serial='device-a')
        app.adb.devices.assert_not_called()
        app.adb.run.assert_not_called()


class ManagerProxyDispatchTests(unittest.TestCase):
    def app(self, directory):
        store = ProfileStore(directory)
        a = store.save(name='a', serial='device-a')
        b = store.save(name='b', serial='device-b')
        app = SimpleNamespace(store=store, current_id=a['id'], processes={}, adb=Mock(),
            _has_unsaved_changes=lambda: False, detail_var=Mock(),
            _proxy_clear_pending=set(), _proxy_clear_results=__import__('queue').Queue(),
            _update_account_controls=Mock())
        return app, a, b

    def test_running_assistant_cannot_be_cleared_or_rebooted(self):
        with tempfile.TemporaryDirectory() as directory:
            app, a, _ = self.app(directory)
            with patch.object(app.store, 'status', return_value={'state': 'running', 'deviceSerial': 'device-a'}), \
                    patch('multi_instance.messagebox.askyesno') as confirm, patch('multi_instance.clear_idle_device_proxy') as clear:
                MultiInstanceManager.clear_profile_proxy(app, a)
            confirm.assert_not_called()
            clear.assert_not_called()
            app.adb.run.assert_not_called()

    def test_live_idle_assistant_receives_only_its_own_generation_and_serial(self):
        with tempfile.TemporaryDirectory() as directory:
            app, a, b = self.app(directory)
            app.store.status = Mock(side_effect=lambda identity: {'state': 'idle', 'deviceSerial': 'device-a'} if identity == a['id'] else None)
            app.store.command = Mock(return_value=True)
            with patch('multi_instance.messagebox.askyesno', return_value=True), patch('multi_instance.clear_idle_device_proxy') as clear:
                MultiInstanceManager.clear_profile_proxy(app, a)
            app.store.command.assert_called_once_with(a['id'], 'clear_proxy', device_serial='device-a')
            clear.assert_not_called()
            self.assertNotIn(b['id'], repr(app.store.command.call_args))

    def test_idle_cleanup_captures_device_even_if_selection_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            app, a, b = self.app(directory)
            app.store.status = Mock(return_value=None)
            started, release = threading.Event(), threading.Event()
            def clear(adb, serial):
                started.set()
                release.wait(2)
                self.assertEqual(serial, 'device-a')
                return 'done'
            with patch('multi_instance.messagebox.askyesno', return_value=True), patch('multi_instance.clear_idle_device_proxy', side_effect=clear):
                MultiInstanceManager.clear_profile_proxy(app, a)
                self.assertTrue(started.wait(1))
                app.current_id = b['id']
                release.set()
                identity, serial, _ = app._proxy_clear_results.get(timeout=2)
            self.assertEqual((identity, serial), (a['id'], 'device-a'))


if __name__ == '__main__':
    unittest.main()
