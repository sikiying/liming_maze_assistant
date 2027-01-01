"""A disconnected emulator must not trigger proxy replacement or CA repair."""
from pathlib import Path
import subprocess
import tempfile
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from labyrinth_certificate import AdbTransportError, CertificateError
from liming_maze_assistant import App, LABYRINTH_PROXY_PORT


def result(code=0, out='', error=''):
    return SimpleNamespace(returncode=code, stdout=out, stderr=error)


def offline():
    return result(1, error='error: device offline')


class ProxyOfflineRecoveryTests(unittest.TestCase):
    def proxy(self):
        return SimpleNamespace(is_running=True, is_healthy=True, port=12345,
            ca_certificate_path=Path('unused-public-ca.cer'), stop=Mock())

    def health_app(self):
        app = SimpleNamespace(stop_event=threading.Event(), _labyrinth_proxy=self.proxy(),
            _labyrinth_proxy_serial='device-a', _labyrinth_proxy_host_port=12345,
            _labyrinth_proxy_previous_setting='10.0.2.2:3128', log=Mock(),
            adb=SimpleNamespace(run=Mock()), _start_labyrinth_proxy=Mock(),
            _install_labyrinth_system_ca=Mock(), _stop_labyrinth_proxy=Mock(),
            _request_game_restart_on_monitor_start=Mock())
        app._labyrinth_proxy_android_mapping_healthy = MethodType(
            App._labyrinth_proxy_android_mapping_healthy, app)
        return app

    def cleanup_app(self, previous='10.0.2.2:3128'):
        app = SimpleNamespace(_labyrinth_proxy=self.proxy(), _labyrinth_proxy_host_port=12345,
            _labyrinth_proxy_serial='device-a', _labyrinth_proxy_previous_setting=previous,
            adb=SimpleNamespace(run=Mock(return_value=offline())), log=Mock(),
            _is_unset_android_proxy_setting=App._is_unset_android_proxy_setting,
            _android_global_proxy_setting_keys=App._android_global_proxy_setting_keys)
        app._delete_global_proxy_settings = MethodType(App._delete_global_proxy_settings, app)
        app._restore_labyrinth_proxy_setting = Mock(wraps=MethodType(
            App._restore_labyrinth_proxy_setting, app))
        return app

    def test_offline_health_keeps_listener_and_settings_without_root_or_restart(self):
        app = self.health_app()
        proxy = app._labyrinth_proxy
        app.adb.run.return_value = offline()
        with patch('liming_maze_assistant.time.monotonic', return_value=100), \
             patch('liming_maze_assistant.AndroidCertificateManager') as ca:
            with self.assertRaises(AdbTransportError):
                App._check_labyrinth_proxy_health_locked(app, 'device-a')
        app.adb.run.assert_called_once_with(['-s', 'device-a', 'get-state'], timeout=3)
        self.assertIs(app._labyrinth_proxy, proxy)
        self.assertEqual(app._labyrinth_proxy_previous_setting, '10.0.2.2:3128')
        proxy.stop.assert_not_called()
        app._start_labyrinth_proxy.assert_not_called()
        app._stop_labyrinth_proxy.assert_not_called()
        app._install_labyrinth_system_ca.assert_not_called()
        ca.assert_not_called()

    def test_health_transport_queries_are_throttled_to_five_seconds(self):
        app = self.health_app()
        app.adb.run.return_value = offline()
        for now, raises in ((100., True), (102., False), (104.99, False), (105., True)):
            with patch('liming_maze_assistant.time.monotonic', return_value=now):
                if raises:
                    with self.assertRaises(AdbTransportError):
                        App._check_labyrinth_proxy_health_locked(app, 'device-a')
                else:
                    App._check_labyrinth_proxy_health_locked(app, 'device-a')
        self.assertEqual(app.adb.run.call_count, 2)

    def test_health_never_queries_or_reconfigures_a_different_device(self):
        app = self.health_app()
        App._check_labyrinth_proxy_health_locked(app, 'device-b')
        app.adb.run.assert_not_called()
        app._start_labyrinth_proxy.assert_not_called()

    def test_online_health_still_repairs_a_lost_android_mapping(self):
        app = self.health_app()
        old = app._labyrinth_proxy
        app.adb.run.side_effect = [result(out='device'), result(out=':0')]
        replacement = self.proxy()
        app._start_labyrinth_proxy.side_effect = lambda _: setattr(app, '_labyrinth_proxy', replacement)
        with patch('liming_maze_assistant.time.monotonic', return_value=100):
            App._check_labyrinth_proxy_health_locked(app, 'device-a')
        old.stop.assert_called_once()
        app._start_labyrinth_proxy.assert_called_once_with('device-a')
        self.assertIs(app._labyrinth_proxy, replacement)
        self.assertFalse(app._labyrinth_proxy_recovery_running)
        self.assertEqual(app.adb.run.call_args_list, [
            call(['-s', 'device-a', 'get-state'], timeout=3),
            call(['-s', 'device-a', 'shell', 'settings', 'get', 'global', 'http_proxy'], timeout=3)])

    def test_disconnect_after_get_state_does_not_turn_mapping_failure_into_restart(self):
        app = self.health_app()
        old = app._labyrinth_proxy
        app.adb.run.side_effect = [result(out='device'), offline()]
        with patch('liming_maze_assistant.time.monotonic', return_value=100), \
             patch('liming_maze_assistant.AndroidCertificateManager') as ca:
            with self.assertRaises(AdbTransportError):
                App._check_labyrinth_proxy_health_locked(app, 'device-a')
        self.assertIs(app._labyrinth_proxy, old)
        old.stop.assert_not_called()
        app._start_labyrinth_proxy.assert_not_called()
        ca.assert_not_called()

    def test_disconnect_during_periodic_ca_verification_keeps_the_live_proxy(self):
        app = self.health_app()
        old = app._labyrinth_proxy
        app.adb.run.side_effect = [result(out='device'), result(out=f'127.0.0.1:{LABYRINTH_PROXY_PORT}'),
            result(out=f'device-a tcp:{LABYRINTH_PROXY_PORT} tcp:{old.port}')]
        with patch('liming_maze_assistant.time.monotonic', return_value=100), \
             patch('liming_maze_assistant.AndroidCertificateManager') as ca:
            ca.return_value.verify.side_effect = AdbTransportError('error: device offline')
            with self.assertRaises(AdbTransportError):
                App._check_labyrinth_proxy_health_locked(app, 'device-a')
            ca.return_value.verify.assert_called_once_with(old.ca_certificate_path)
        self.assertIs(app._labyrinth_proxy, old)
        old.stop.assert_not_called()
        app._install_labyrinth_system_ca.assert_not_called()
        app._start_labyrinth_proxy.assert_not_called()
        app._stop_labyrinth_proxy.assert_not_called()

    def test_offline_start_does_not_create_proxy_or_install_ca_or_restore_settings(self):
        app = self.health_app()
        old = app._labyrinth_proxy
        app.adb.run.return_value = offline()
        app._restore_labyrinth_proxy_setting = Mock()
        with patch('liming_maze_assistant.LabyrinthProxyProcess') as create, \
             patch('liming_maze_assistant.prepare_ca_directory') as prepare:
            with self.assertRaises(AdbTransportError):
                App._start_labyrinth_proxy_locked(app, 'device-a')
        create.assert_not_called()
        prepare.assert_not_called()
        app._install_labyrinth_system_ca.assert_not_called()
        app._restore_labyrinth_proxy_setting.assert_not_called()
        self.assertIs(app._labyrinth_proxy, old)
        old.stop.assert_not_called()

    def start_app(self, base, *, existing):
        certificate = base / 'public-ca.cer'
        certificate.write_bytes(b'public placeholder')
        provider = SimpleNamespace(file_path=base / 'progress.json', raw_capture_path=base / 'resume.body')
        proxy = self.proxy()
        proxy.ca_certificate_path = certificate
        proxy.progress_path = provider.file_path.resolve()
        proxy.raw_capture_path = provider.raw_capture_path.resolve()
        proxy.confdir = base.resolve()
        proxy.start = Mock()
        app = SimpleNamespace(_labyrinth_proxy=proxy if existing else None,
            _labyrinth_proxy_serial='device-a' if existing else '',
            _labyrinth_proxy_host_port=12345 if existing else 0,
            _labyrinth_proxy_previous_setting='10.0.2.2:3128' if existing else '',
            _get_route_progress_provider=Mock(return_value=provider),
            _install_labyrinth_system_ca=Mock(side_effect=AdbTransportError('error: device offline')),
            _restore_labyrinth_proxy_setting=Mock(), _stop_labyrinth_proxy_locked=Mock(),
            log=Mock(), adb=SimpleNamespace(run=Mock(return_value=result(out='device'))))
        return app, proxy

    def test_mid_start_disconnect_preserves_an_existing_owned_listener(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            app, proxy = self.start_app(base, existing=True)
            with patch('liming_maze_assistant.prepare_ca_directory', return_value=base), \
                 patch('liming_maze_assistant._labyrinth_instance_root', return_value=base), \
                 patch('liming_maze_assistant.LabyrinthProxyProcess') as create:
                with self.assertRaises(AdbTransportError):
                    App._start_labyrinth_proxy_locked(app, 'device-a')
            create.assert_not_called()
            proxy.stop.assert_not_called()
            app._restore_labyrinth_proxy_setting.assert_not_called()
            self.assertIs(app._labyrinth_proxy, proxy)
            self.assertEqual(app._labyrinth_proxy_previous_setting, '10.0.2.2:3128')

    def test_mid_start_disconnect_stops_only_the_new_unattached_child(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            app, proxy = self.start_app(base, existing=False)
            with patch('liming_maze_assistant.prepare_ca_directory', return_value=base), \
                 patch('liming_maze_assistant._labyrinth_instance_root', return_value=base), \
                 patch('liming_maze_assistant._free_loopback_port', return_value=12345), \
                 patch('liming_maze_assistant.LabyrinthProxyProcess', return_value=proxy):
                with self.assertRaises(AdbTransportError):
                    App._start_labyrinth_proxy_locked(app, 'device-a')
            proxy.start.assert_called_once()
            proxy.stop.assert_called_once()
            app._restore_labyrinth_proxy_setting.assert_not_called()
            self.assertIsNone(app._labyrinth_proxy)
            self.assertEqual(app._labyrinth_proxy_host_port, 0)
            self.assertEqual(app.adb.run.call_count, 1)

    def test_install_ca_propagates_transport_error_but_normal_certificate_errors_return_false(self):
        for error in (AdbTransportError('error: device offline'), CertificateError('root unavailable')):
            with self.subTest(error=type(error).__name__):
                app = SimpleNamespace(adb=object(), log=Mock(), _labyrinth_ca_newly_installed=True)
                with patch('liming_maze_assistant.AndroidCertificateManager') as manager:
                    manager.return_value.install.side_effect = error
                    if isinstance(error, AdbTransportError):
                        with self.assertRaises(AdbTransportError) as caught:
                            App._install_labyrinth_system_ca(app, 'device-a', Path('public-ca.cer'))
                        self.assertIs(caught.exception, error)
                        app.log.assert_not_called()
                    else:
                        self.assertFalse(App._install_labyrinth_system_ca(app, 'device-a', Path('public-ca.cer')))
                        app.log.assert_called_once()
                self.assertFalse(app._labyrinth_ca_newly_installed)

    def test_offline_cleanup_stops_after_the_first_failed_operation_and_preserves_identity(self):
        for previous in ('10.0.2.2:3128', ''):
            with self.subTest(previous=previous):
                app = self.cleanup_app(previous)
                App._restore_labyrinth_proxy_setting(app)
                self.assertEqual(app.adb.run.call_count, 1)
                self.assertEqual(app._labyrinth_proxy_serial, 'device-a')
                self.assertEqual(app._labyrinth_proxy_previous_setting, previous)
                self.assertTrue(app._labyrinth_proxy_cleanup_offline)
                command = app.adb.run.call_args.args[0]
                self.assertEqual(command[:3], ['-s', 'device-a', 'shell'])
                self.assertNotIn('reverse', command)

    def test_offline_cleanup_notice_is_limited_to_once_per_thirty_seconds(self):
        app = self.cleanup_app()
        for now in (100., 100.5, 129.99, 130.):
            with patch('liming_maze_assistant.time.monotonic', return_value=now):
                App._restore_labyrinth_proxy_setting(app)
        self.assertEqual(app.log.call_count, 2)
        self.assertEqual(app.adb.run.call_count, 4)
        self.assertEqual(app._labyrinth_proxy_previous_setting, '10.0.2.2:3128')

    def test_stop_attempts_offline_cleanup_once_without_sleeping_and_stops_child(self):
        app = self.cleanup_app()
        proxy = app._labyrinth_proxy
        with patch('liming_maze_assistant.time.sleep') as sleep:
            App._stop_labyrinth_proxy_locked(app)
        app._restore_labyrinth_proxy_setting.assert_called_once()
        app.adb.run.assert_called_once()
        sleep.assert_not_called()
        proxy.stop.assert_called_once()
        self.assertIsNone(app._labyrinth_proxy)
        self.assertEqual(app._labyrinth_proxy_host_port, 0)
        self.assertEqual(app._labyrinth_proxy_serial, 'device-a')
        self.assertEqual(app._labyrinth_proxy_previous_setting, '10.0.2.2:3128')

    def test_returned_and_raised_offline_errors_share_start_mapping_and_cleanup_boundaries(self):
        failures = [offline(), RuntimeError('error: device offline'),
            subprocess.CalledProcessError(1, ['adb'], stderr=b'error: device offline')]
        for failure in failures:
            with self.subTest(failure=type(failure).__name__), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                app, old = self.start_app(base, existing=True)
                app._install_labyrinth_system_ca = Mock(return_value=True)
                app.adb.run.side_effect = [result(out='device'), failure]
                with patch('liming_maze_assistant.prepare_ca_directory', return_value=base), \
                     patch('liming_maze_assistant._labyrinth_instance_root', return_value=base):
                    with self.assertRaises(AdbTransportError):
                        App._start_labyrinth_proxy_locked(app, 'device-a')
                self.assertIs(app._labyrinth_proxy, old)
                old.stop.assert_not_called()
                app._restore_labyrinth_proxy_setting.assert_not_called()
                self.assertEqual(app._labyrinth_proxy_serial, 'device-a')
                self.assertEqual(app._labyrinth_proxy_previous_setting, '10.0.2.2:3128')
                self.assertEqual(app.adb.run.call_count, 2)

                app = self.health_app()
                old = app._labyrinth_proxy
                app.adb.run.side_effect = [result(out='device'), failure]
                with patch('liming_maze_assistant.time.monotonic', return_value=100):
                    with self.assertRaises(AdbTransportError):
                        App._check_labyrinth_proxy_health_locked(app, 'device-a')
                self.assertIs(app._labyrinth_proxy, old)
                old.stop.assert_not_called()
                app._start_labyrinth_proxy.assert_not_called()

                for previous in ('10.0.2.2:3128', ''):
                    app = self.cleanup_app(previous)
                    old = app._labyrinth_proxy
                    app.adb.run.side_effect = [failure]
                    with patch('liming_maze_assistant.time.sleep') as sleep:
                        App._stop_labyrinth_proxy_locked(app)
                    sleep.assert_not_called()
                    app._restore_labyrinth_proxy_setting.assert_called_once()
                    app.adb.run.assert_called_once()
                    old.stop.assert_called_once()
                    self.assertTrue(app._labyrinth_proxy_cleanup_offline)
                    self.assertEqual(app._labyrinth_proxy_serial, 'device-a')
                    self.assertEqual(app._labyrinth_proxy_previous_setting, previous)


if __name__ == '__main__':
    unittest.main()
