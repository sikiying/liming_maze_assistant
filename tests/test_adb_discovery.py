"""Device arrival, stale snapshots, recovery and non-blocking refresh regressions."""
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import adb_discovery as discovery
from liming_maze_assistant import AdbClient, App
from multi_account_manager_app import ManagerAdbClient


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.roots = self.enterContext(patch.object(discovery, 'mumu_roots', return_value=[]))
        self.endpoints = self.enterContext(patch.object(discovery, 'mumu_endpoints', return_value=[]))
        self.open_port = self.enterContext(patch.object(discovery, '_port_open', return_value=False))

    def scan(self, adb, **kwargs):
        return discovery.scan_devices(adb, retry_delay=0, **kwargs)

    def test_new_dynamic_port_is_connected_even_with_an_existing_online_device(self):
        new = '127.0.0.1:20891'
        self.endpoints.return_value = [new]
        self.open_port.side_effect = lambda address: address == new
        adb = Mock()
        connected = []
        adb.connect.side_effect = lambda address, **_kwargs: connected.append(address) or f'connected to {address}'
        queries = []
        def devices():
            queries.append(True)
            return [('old-usb', 'device')] + ([(new, 'device')] if connected and len(queries) > 3 else [])
        adb.devices.side_effect = devices
        self.assertEqual(self.scan(adb), [('old-usb', 'device'), (new, 'device')])
        self.assertTrue(connected)
        self.assertEqual(set(connected), {new})
        adb.run.assert_not_called()

    def test_instance_and_listening_port_can_appear_during_refresh(self):
        new = '127.0.0.1:22837'
        self.endpoints.side_effect = [[], [new], [new]]
        self.open_port.side_effect = lambda address: address == new
        adb = Mock()
        adb.devices.side_effect = lambda: [(new, 'device')] if adb.connect.called else []
        adb.connect.return_value = f'connected to {new}'
        self.assertEqual(self.scan(adb), [(new, 'device')])
        adb.connect.assert_called_once_with(new, timeout=2)

    def test_previously_offline_saved_address_is_reconnected(self):
        address = '192.0.2.8:5555'
        self.open_port.side_effect = lambda value: value == address
        adb = Mock()
        adb.devices.side_effect = lambda: [(address, 'device' if adb.connect.called else 'offline')]
        adb.connect.return_value = f'connected to {address}'
        self.assertEqual(self.scan(adb, addresses=[address]), [(address, 'device')])
        adb.connect.assert_called_once_with(address, timeout=2)

    def test_disappeared_devices_are_removed_from_the_final_snapshot(self):
        adb = Mock(devices=Mock(side_effect=[[('old', 'device')]] * 5 + [[('new', 'device')]]))
        self.assertEqual(self.scan(adb), [('new', 'device')])

    def test_one_broken_connection_does_not_hide_other_new_devices(self):
        first, second = '127.0.0.1:20891', '127.0.0.1:20892'
        self.endpoints.return_value = [first, second]
        self.open_port.side_effect = lambda value: value in (first, second)
        online = set()
        def connect(address, **_kwargs):
            if address == first:
                raise TimeoutError('starting')
            online.add(address)
            return f'connected to {address}'
        adb = Mock(devices=Mock(side_effect=lambda: [(value, 'device') for value in online]),
                   connect=Mock(side_effect=connect))
        self.assertEqual(self.scan(adb), [(second, 'device')])

    def test_healthy_emulator_alias_is_not_reconnected(self):
        self.open_port.return_value = True
        self.endpoints.return_value = ['localhost:5555']
        adb = Mock(devices=Mock(return_value=[('emulator-5554', 'device')]))
        self.scan(adb, attempts=1)
        self.assertNotIn('localhost:5555', [call.args[0] for call in adb.connect.call_args_list])
        self.assertNotIn('127.0.0.1:5555', [call.args[0] for call in adb.connect.call_args_list])

    def test_primary_mumu_port_does_not_create_two_legacy_aliases(self):
        self.open_port.side_effect = lambda value: value in ('127.0.0.1:16384', '127.0.0.1:5555', '127.0.0.1:7555')
        adb = Mock(devices=Mock(return_value=[]), connect=Mock(return_value='connected to device'))
        self.scan(adb, attempts=1)
        adb.connect.assert_called_once_with('127.0.0.1:16384', timeout=2)

    def test_only_offline_transport_is_reconnected_once(self):
        adb = Mock(devices=Mock(return_value=[('healthy', 'device'), ('stale', 'offline'), ('unapproved', 'unauthorized')]))
        self.scan(adb)
        adb.run.assert_called_once_with(['-s', 'stale', 'reconnect'], timeout=2)

    def test_transient_query_failure_recovers_but_final_query_error_is_reported(self):
        adb = Mock(devices=Mock(side_effect=[RuntimeError('server starting'), [], [], [], [], [('usb', 'device')]]))
        self.assertEqual(self.scan(adb), [('usb', 'device')])
        adb.devices.side_effect = RuntimeError('server unavailable')
        with self.assertRaisesRegex(RuntimeError, 'server unavailable'):
            self.scan(adb)


class EndpointSourceTests(unittest.TestCase):
    def test_cli_uses_current_port_and_ignores_stopped_or_remote_instances(self):
        payload = {'0': dict(is_process_started=True, adb_host_ip='127.0.0.1', adb_port=20901),
                   '1': dict(is_process_started=False, adb_port=16384),
                   '2': dict(is_process_started=True, adb_host_ip='192.0.2.4', adb_port=20902)}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'nx_main').mkdir()
            (root / 'nx_main/MuMuManager.exe').touch()
            with patch.object(discovery.subprocess, 'run', return_value=SimpleNamespace(stdout=json.dumps(payload))) as run:
                self.assertEqual(discovery.mumu_endpoints([root]), ['127.0.0.1:20901'])
            self.assertEqual(run.call_args.args[0][1:], ['info', '-v', 'all'])

    def test_actual_configured_ports_work_without_cli_and_bad_vm_does_not_block_others(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, config in [('broken', '{'), ('json-vm', json.dumps({'vm': {'nat': {
                    'port_forward': {'adb': {'host_port': '24831'}}}}}))]:
                path = root / 'vms' / name / 'configs'
                path.mkdir(parents=True)
                (path / 'vm_config.json').write_text(config)
            xml = root / 'vms/xml-vm'
            xml.mkdir()
            (xml / 'sample.nemu').write_text('<Root><Forwarding name="ADB_PORT" hostip="127.0.0.1" '
                'hostport="30931" guestport="5555"/><Forwarding name="API" hostport="8765" guestport="8765"/></Root>')
            self.assertEqual(set(discovery.mumu_endpoints([root])), {'127.0.0.1:24831', '127.0.0.1:30931'})

    def test_both_clients_parse_daemon_banners_without_losing_the_first_device(self):
        output = '* daemon started successfully\nList of devices attached\nusb device model:sample\nother offline\n'
        result = SimpleNamespace(returncode=0, stdout=output, stderr='')
        expected = [('usb', 'device'), ('other', 'offline')]
        adb = AdbClient(lambda: 'adb')
        with patch.object(adb, 'run', return_value=result):
            self.assertEqual(adb.devices(), expected)
        with patch.object(ManagerAdbClient, 'run', return_value=output):
            self.assertEqual(ManagerAdbClient('.').devices(), expected)
        self.assertEqual(discovery.parse_devices('usb device\nother unauthorized'),
                         [('usb', 'device'), ('other', 'unauthorized')])


class BackgroundRefreshTests(unittest.TestCase):
    def app(self, selected='old'):
        owner = threading.get_ident()
        current = [selected]
        def get():
            self.assertEqual(threading.get_ident(), owner, 'worker accessed a Tk variable')
            return current[0]
        def set_value(value):
            self.assertEqual(threading.get_ident(), owner, 'worker changed a Tk variable')
            current[0] = value
        return SimpleNamespace(serial_var=SimpleNamespace(get=get, set=set_value), device_combo={'values': ['old']},
            cfg=SimpleNamespace(data={'monitor': {}}), adb=Mock(), log=Mock(),
            device_refresh_button=Mock(), _adb_refresh_results=queue.Queue())

    def drain(self, app):
        deadline = time.monotonic() + 2
        while app._adb_refresh_results.empty() and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertFalse(app._adb_refresh_results.empty(), 'discovery worker did not return')
        App._poll_device_refresh(app)

    def test_refresh_is_nonblocking_and_does_not_override_a_new_user_selection(self):
        app = self.app()
        entered, release = threading.Event(), threading.Event()
        def scan(*_args, **_kwargs):
            entered.set()
            release.wait(2)
            return [('old', 'device'), ('new', 'device')]
        with patch('liming_maze_assistant.scan_adb_devices', side_effect=scan):
            started = time.monotonic()
            App.refresh_devices_safe(app, connect_address='new')
            self.assertLess(time.monotonic() - started, .2)
            self.assertTrue(entered.wait(1))
            app.serial_var.set('user-choice')
            release.set()
            self.drain(app)
        self.assertEqual(app.device_combo['values'], ['old', 'new'])
        self.assertEqual(app.serial_var.get(), 'user-choice')

    def test_refresh_failure_preserves_last_good_list_and_binding(self):
        app = self.app()
        with patch('liming_maze_assistant.scan_adb_devices', side_effect=RuntimeError('temporary')):
            App.refresh_devices_safe(app)
            self.drain(app)
        self.assertEqual(app.device_combo['values'], ['old'])
        self.assertEqual(app.serial_var.get(), 'old')
        self.assertFalse(app._adb_refresh_busy)

    def test_request_while_busy_is_rerun_with_the_latest_address(self):
        app = self.app()
        app._adb_refresh_busy = True
        App.refresh_devices_safe(app, connect_address='new')
        app._adb_refresh_results.put(([('old', 'device')], '', '', 'old'))
        with patch('liming_maze_assistant.scan_adb_devices', return_value=[('new', 'device')]) as scan:
            App._poll_device_refresh(app)
            self.drain(app)
        self.assertIn('new', scan.call_args.kwargs['addresses'])
        self.assertEqual(app.serial_var.get(), 'new')

    def test_explicit_connection_never_switches_an_active_task(self):
        app = self.app()
        app._active_serial = 'old'
        App._apply_device_list(app, [('new', 'device')], 'new', 'old')
        self.assertEqual(app.serial_var.get(), 'old')

    def test_queued_connection_remembers_selection_when_requested(self):
        app = self.app()
        app._adb_refresh_busy = True
        App.refresh_devices_safe(app, connect_address='new')
        app.serial_var.set('later-choice')
        # A later ordinary refresh must preserve the queued connection's original
        # selection snapshot as well as its address.
        App.refresh_devices_safe(app)
        app._adb_refresh_results.put(([('old', 'device')], '', '', 'old'))
        with patch('liming_maze_assistant.scan_adb_devices', return_value=[('new', 'device')]):
            App._poll_device_refresh(app)
            self.drain(app)
        self.assertEqual(app.serial_var.get(), 'later-choice')


if __name__ == '__main__':
    unittest.main()
