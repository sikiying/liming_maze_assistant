"""A temporary ADB loss must not permanently consume startup/SSL recovery."""
import subprocess
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from game_servers import game_server
from labyrinth_certificate import AdbTransportError
from liming_maze_assistant import App
from tests.test_monitor_startup import DeferredThread


def completed(code=0, output='', error=''):
    return SimpleNamespace(returncode=code, stdout=output, stderr=error)


class StartupTransportRecoveryTests(unittest.TestCase):
    serial = 'mumu-test-device'

    def app(self):
        app = SimpleNamespace(
            stop_event=threading.Event(), _monitor_startup_required=True,
            _startup_restart_pending=True, _startup_game_restart_done=False,
            _startup_game_restart_in_progress=False, _startup_game_restart_error='',
            _startup_recovery_generation=1, _monitor_liming_main_seen=False,
            _game_server_for_run=lambda: game_server('cn-bilibili'),
            _stop_startup_click_spam=Mock(), _queue_log_line=Mock(),
            _queue_operation_status=Mock(), adb=Mock(run=Mock(return_value=completed(output='1234'))),
        )
        app.stop_event.wait = Mock(return_value=False)
        for name in ('_ensure_monitor_startup_restart', '_request_game_restart_on_monitor_start',
                     '_restart_game_after_ssl_error'):
            setattr(app, name, MethodType(getattr(App, name), app))
        return app

    def test_startup_retries_transport_failure_after_reconnect_and_keeps_main_menu_gate(self):
        for command in ('force-stop', 'monkey'):
            for raised in (False, True):
                with self.subTest(command=command, raised=raised):
                    app = self.app()

                    def unavailable(args, **kwargs):
                        if command in args:
                            if raised:
                                raise subprocess.CalledProcessError(1, args, stderr='error: device offline')
                            return completed(1, error='error: device offline')
                        return completed()

                    app.adb.run.side_effect = unavailable
                    with patch('liming_maze_assistant.threading.Thread', DeferredThread), \
                            patch('liming_maze_assistant.require_installed_client', return_value='test.game'):
                        self.assertTrue(app._ensure_monitor_startup_restart(self.serial)[0])
                        first = app._startup_game_restart_thread
                        first.run()
                        self.assertFalse(app._startup_game_restart_done)
                        with self.assertRaisesRegex(AdbTransportError, 'device offline'):
                            app._ensure_monitor_startup_restart(self.serial)
                        self.assertTrue(app._startup_restart_pending)
                        app.adb.run.side_effect = None
                        app.adb.run.return_value = completed()
                        self.assertTrue(app._ensure_monitor_startup_restart(self.serial)[0])
                        second = app._startup_game_restart_thread
                        self.assertIsNot(first, second)
                        second.run()
                        self.assertEqual(app._ensure_monitor_startup_restart(self.serial), (False, ''))
                    self.assertTrue(app._startup_game_restart_done)
                    self.assertFalse(app._monitor_liming_main_seen, 'online does not bypass menu confirmation')
                    self.assertTrue(app._monitor_startup_required)
                    self.assertTrue(all(c.args[0][:2] == ['-s', self.serial]
                                        for c in app.adb.run.call_args_list))

    def test_real_startup_failure_stays_protected_without_automatic_restart_loop(self):
        app = self.app()
        app.adb.run.return_value = completed(1, error='permission denied')
        with patch('liming_maze_assistant.threading.Thread', DeferredThread), \
                patch('liming_maze_assistant.require_installed_client', return_value='test.game'):
            self.assertTrue(app._ensure_monitor_startup_restart(self.serial)[0])
            first = app._startup_game_restart_thread
            first.run()
            for _ in range(3):
                waiting, status = app._ensure_monitor_startup_restart(self.serial)
                self.assertTrue(waiting)
                self.assertIn('permission denied', status)
                self.assertIs(first, app._startup_game_restart_thread)
        self.assertFalse(app._startup_game_restart_done)
        self.assertFalse(app._startup_restart_pending)
        app.adb.run.assert_called_once()

    def test_ssl_outage_at_any_restart_command_does_not_consume_one_shot_recovery(self):
        for command in ('pidof', 'force-stop', 'monkey'):
            for raised in (False, True):
                with self.subTest(command=command, raised=raised):
                    app = self.app()

                    def unavailable(args, **kwargs):
                        if command in args:
                            if raised:
                                raise subprocess.CalledProcessError(1, args, stderr=b'error: device offline')
                            return completed(1, error='error: device offline')
                        return completed(output='1234')

                    app.adb.run.side_effect = unavailable
                    with patch('liming_maze_assistant.require_installed_client', return_value='test.game'), \
                            patch('liming_maze_assistant.time.sleep'):
                        with self.assertRaisesRegex(AdbTransportError, 'device offline'):
                            app._restart_game_after_ssl_error(self.serial)
                        self.assertFalse(app._ssl_error_restart_attempted)
                        app.adb.run.side_effect = None
                        self.assertTrue(app._restart_game_after_ssl_error(self.serial))
                        self.assertTrue(app._ssl_error_restart_attempted)
                        before = app.adb.run.call_count
                        self.assertFalse(app._restart_game_after_ssl_error(self.serial))
                        self.assertEqual(app.adb.run.call_count, before)

    def test_ssl_offline_package_probe_is_retryable_but_real_failure_is_not_repeated(self):
        app = self.app()
        with patch('liming_maze_assistant.require_installed_client', side_effect=AdbTransportError('error: device offline')):
            with self.assertRaises(AdbTransportError):
                app._restart_game_after_ssl_error(self.serial)
        self.assertFalse(app._ssl_error_restart_attempted)
        app.adb.run.assert_not_called()
        with patch('liming_maze_assistant.require_installed_client', side_effect=ValueError('game not installed')) as check:
            self.assertFalse(app._restart_game_after_ssl_error(self.serial))
            self.assertTrue(app._ssl_error_restart_attempted)
            self.assertFalse(app._restart_game_after_ssl_error(self.serial))
            check.assert_called_once()


if __name__ == '__main__':
    unittest.main()
