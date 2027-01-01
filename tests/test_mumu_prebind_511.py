"""Restart prebinding with simulated Android commands, Manager output and IPC frames."""
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, call, patch

import adb_discovery
from labyrinth_certificate import AdbTransportError
from liming_maze_assistant import App, MuMuIpcPending
from tests import test_force_mumu_ipc_505 as forced
from tests import test_monitor_device_offline as offline
from tests import test_monitor_startup as startup
from tests import test_startup_transport_recovery as transport


SERIAL = '127.0.0.1:16512'
ACTIVE = dict(index='1', adb_host_ip='127.0.0.1', adb_port=16512, is_process_started=True)


class ManagerLookupTests(unittest.TestCase):
    def test_only_active_local_instance_with_the_right_port_is_a_candidate(self):
        root = Path('mock-install')
        rows = {'inactive': dict(ACTIVE, index=0, is_process_started=False),
                'remote': dict(ACTIVE, index=2, adb_host_ip='192.0.2.4'),
                'other': dict(ACTIVE, index=3, adb_port=16480), 'current': ACTIVE}
        result = transport.completed(output='\ufeff' + json.dumps(rows))
        with patch.object(Path, 'is_file', return_value=True), \
                patch('adb_discovery.subprocess.run', return_value=result) as run:
            self.assertEqual(adb_discovery.mumu_instance_for_serial(root, SERIAL), 1)
        self.assertEqual(run.call_args.args[0], [str(root / 'nx_main/MuMuManager.exe'), 'info', '-v', 'all'])
        self.assertEqual(run.call_args.kwargs['timeout'], 1.0)

    def test_conflicts_stopped_instances_and_invalid_indices_are_not_authoritative(self):
        with patch('adb_discovery._mumu_manager_info') as info:
            for rows in ([ACTIVE, dict(ACTIVE, index=2)], [dict(ACTIVE, is_process_started=False)],
                         [dict(ACTIVE, is_process_started='false')], [dict(ACTIVE, index='bad')], None):
                with self.subTest(rows=rows):
                    info.return_value = rows
                    self.assertIsNone(adb_discovery.mumu_instance_for_serial(Path('synthetic'), SERIAL))
            info.reset_mock()
            for serial in ('192.0.2.1:16512', 'emulator-5554', '127.0.0.1:0'):
                self.assertIsNone(adb_discovery.mumu_instance_for_serial(Path('synthetic'), serial))
            info.assert_not_called()


class PrebindCaptureTests(unittest.TestCase):
    def setUp(self):
        fixture = forced.ForcedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.case = fixture.case
        self.capture = fixture.manager
        self.info = self.enterContext(patch('adb_discovery._mumu_manager_info', return_value=[ACTIVE]))

    def test_live_index_is_first_but_still_requires_unique_two_sample_match(self):
        self.capture.prepare_game_restart(SERIAL)
        self.assertEqual(self.case.factory.call_args_list[0].args[1], 1)
        self.assertEqual(self.case.adb.screenshot.call_args_list, [call(SERIAL), call(SERIAL)])
        handle = self.capture.mumu
        self.assertEqual(handle.instance_id, 1)
        self.assertEqual(handle.screenshot.call_count, 3)
        self.capture.prepare_game_restart(SERIAL)
        self.assertEqual(handle.screenshot.call_count, 3)
        handle.screenshot.return_value = self.case.other
        self.assertIs(self.case.capture('MuMu IPC'), self.case.other)
        self.assertEqual(self.info.call_count, 2, 'verify the port at restart, never on each frame')
        self.assertEqual(self.case.adb.screenshot.call_count, 2)

    def test_remapped_port_cannot_keep_a_live_handle_at_restart_or_after_adb_loss(self):
        self.capture.prepare_game_restart(SERIAL)
        first = self.capture.mumu
        self.info.return_value = [dict(ACTIVE, index=0)]
        self.case.images = [self.case.target.copy(), self.case.other]
        self.capture.prepare_game_restart(SERIAL)
        first.disconnect.assert_called_once()
        second = self.capture.mumu
        self.assertEqual(second.instance_id, 0)
        self.capture.invalidate_device_binding()
        self.info.return_value = [ACTIVE]
        self.case.images.reverse()
        self.case.capture('MuMu IPC')
        self.assertEqual(self.capture.mumu.instance_id, 1)
        second.disconnect.assert_called_once()
        self.assertEqual(self.case.adb.screenshot.call_count, 6)

    def test_manager_disagreement_and_identical_images_never_authorize_a_handle(self):
        for images, reason in (([self.case.target, self.case.other], '拒绝绑定'),
                               ([self.case.target, self.case.target], '无法唯一匹配')):
            with self.subTest(reason=reason):
                self.case.images = images
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.capture.prepare_game_restart(SERIAL)
                self.assertIsNone(self.capture.mumu)
                for handle in self.case.handles:
                    handle.disconnect.assert_called_once()

    def test_busy_disabled_adb_and_closed_capture_do_not_probe(self):
        with self.capture._capture_lock:
            self.capture.prepare_game_restart(SERIAL)
        self.capture._mumu_guard_disabled = True
        self.capture.prepare_game_restart(SERIAL)
        self.capture._mumu_guard_disabled = False
        self.capture.force_mumu_ipc = False
        self.capture.prepare_game_restart(SERIAL)
        self.capture.force_mumu_ipc = True
        self.capture.release()
        self.capture.prepare_game_restart(SERIAL)
        self.case.adb.screenshot.assert_not_called()
        self.case.factory.assert_not_called()
        self.info.assert_not_called()

    def test_native_disconnect_revalidates_instead_of_reusing_old_instance(self):
        self.capture.prepare_game_restart(SERIAL)
        old = self.capture.mumu
        old.screenshot.side_effect = RuntimeError('MuMu IPC ret=1')
        with self.assertRaisesRegex(MuMuIpcPending, 'ret=1'):
            self.case.capture()
        self.capture.prepare_game_restart(SERIAL)
        self.info.assert_called_once()
        self.info.return_value = [dict(ACTIVE, index=0)]
        self.case.images = [self.case.target.copy(), self.case.other]
        self.case.now += 3
        self.assertIs(self.case.capture('MuMu IPC'), self.case.images[0])
        old.disconnect.assert_called_once()
        self.assertEqual(self.capture.mumu.instance_id, 0)
        self.assertEqual(self.case.adb.screenshot.call_count, 4)

    def test_release_during_probe_waits_for_native_owner_to_disconnect(self):
        entered, resume = threading.Event(), threading.Event()
        errors = []

        def probe(_serial):
            entered.set()
            resume.wait(5)
            return self.case.target

        def prepare():
            try:
                self.capture.prepare_game_restart(SERIAL)
            except RuntimeError as exc:
                errors.append(exc)

        self.case.adb.screenshot.side_effect = probe
        worker = threading.Thread(target=prepare, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            self.capture.release()
            self.capture.prepare_game_restart(SERIAL)
        finally:
            resume.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsNone(self.capture.mumu)
        self.case.factory.assert_not_called()

    def test_black_restart_and_recovery_probes_do_not_click_or_publish_old_frames(self):
        self.capture.prepare_game_restart(SERIAL)
        handle = self.capture.mumu
        valid = self.case.other.copy()
        handle.screenshot.side_effect = [self.case.blank, self.case.blank, self.case.target.copy(), valid]
        fixture = offline.MonitorDeviceOfflineTests()
        fixture.serial = SERIAL
        app = fixture.app(waits=3)
        app.capture = self.capture
        app._startup_game_restart_done = app._monitor_startup_required = True
        app._monitor_liming_main_seen = False
        app._startup_click_spam_active = app._auto_team_preclear_burst_active = True
        app._startup_navigation_result = Mock(return_value={'state': 'unknown'})
        fixture.run_monitor(app)
        self.assertFalse(app._monitor_transport_blocked)
        self.assertFalse(app._startup_click_spam_active or app._auto_team_preclear_burst_active)
        self.assertIn('画面仍接近空白', fixture.notices(app)[0][1])
        self.assertEqual(app._recognition_pause_generation, 1)
        app._startup_navigation_result.assert_called_once()
        self.assertIs(app._startup_navigation_result.call_args.args[1], valid)
        app._queue_result.assert_called_once()
        self.assertIs(app._queue_result.call_args.args[0], valid)
        app._auto_control.assert_not_called()
        app._analyze_with_team_stability.assert_not_called()
        self.assertTrue(all(c.args[0] == ['-s', SERIAL, 'get-state'] for c in app.adb.run.call_args_list))
        self.assertIs(self.capture.mumu, handle)
        handle.disconnect.assert_not_called()
        self.assertEqual(self.case.adb.screenshot.call_count, 2)


class RestartPrebindTests(unittest.TestCase):
    def app(self):
        app = transport.StartupTransportRecoveryTests().app()
        app._active_serial = SERIAL
        app._recognition_pause_generation = 0
        app._recognition_paused = False
        app._startup_notice_capture = object()
        app._startup_liming_confirm_hits = 2
        app.trace = []
        app.capture = Mock()
        app.capture.prepare_game_restart.side_effect = lambda serial: app.trace.append('prepare')

        def command(args, **kwargs):
            app.trace.append('force-stop' if 'force-stop' in args else args[3])
            return transport.completed(output='1234')
        app.adb.run.side_effect = command
        return app

    def restart(self, app, ssl):
        with patch('liming_maze_assistant.require_installed_client', return_value='test.game'):
            if ssl:
                app._startup_restart_pending = False
                return app._restart_game_after_ssl_error(SERIAL)
            # Defer only the restart worker, leaving the actual IPC guard thread available.
            with patch('liming_maze_assistant.threading.Thread', startup.DeferredThread):
                self.assertTrue(app._ensure_monitor_startup_restart(SERIAL)[0])
            app._startup_game_restart_thread.run()
            return app._startup_game_restart_done

    def test_regular_and_ssl_restart_order_and_reset_of_old_confirmation(self):
        for ssl in (False, True):
            with self.subTest(ssl=ssl):
                app = self.app()
                self.assertTrue(self.restart(app, ssl))
                self.assertEqual(app.trace, (['pidof'] if ssl else []) + ['prepare', 'force-stop', 'monkey'])
                app.capture.prepare_game_restart.assert_called_once_with(SERIAL)
                self.assertTrue(all(c.args[0][:2] == ['-s', SERIAL] for c in app.adb.run.call_args_list))
                self.assertIsNone(app._startup_notice_capture)
                self.assertEqual(app._startup_liming_confirm_hits, 0)
                self.assertFalse(app._monitor_liming_main_seen)
                if ssl:
                    self.assertFalse(app._restart_game_after_ssl_error(SERIAL))
                    app.capture.prepare_game_restart.assert_called_once_with(SERIAL)

    def test_prebind_failure_is_optional_but_adb_offline_defers_restart(self):
        for ssl in (False, True):
            with self.subTest(ssl=ssl):
                app = self.app()
                app.capture.prepare_game_restart.side_effect = RuntimeError('画面无法唯一匹配')
                self.assertTrue(self.restart(app, ssl))
                self.assertEqual(app.trace[-2:], ['force-stop', 'monkey'])
                self.assertIn('游戏启动后再核验', str(app._queue_log_line.call_args_list))
                app = self.app()
                app.capture.prepare_game_restart.side_effect = AdbTransportError('error: device offline')
                if ssl:
                    with self.assertRaises(AdbTransportError):
                        self.restart(app, ssl)
                    self.assertFalse(app._ssl_error_restart_attempted)
                else:
                    self.assertFalse(self.restart(app, ssl))
                    with self.assertRaises(AdbTransportError):
                        app._ensure_monitor_startup_restart(SERIAL)
                    self.assertTrue(app._startup_restart_pending)
                self.assertEqual(app.trace, ['pidof'] if ssl else [])
                app.capture.prepare_game_restart.side_effect = None
                self.assertTrue(self.restart(app, ssl))

    def test_reconnected_blank_screen_cannot_prevent_the_pending_startup(self):
        fixture = offline.MonitorDeviceOfflineTests()
        app = fixture.app(waits=5)
        app._monitor_startup_required = True
        app._startup_game_restart_done = app._startup_restart_pending = False
        app._startup_game_restart_error = 'error: device offline'
        app._ensure_monitor_startup_restart = lambda serial: App._ensure_monitor_startup_restart(app, serial)
        def ready(serial):
            self.assertTrue(app._monitor_transport_blocked)
            app.capture.screenshot.assert_not_called()
            app._startup_game_restart_done = True
        app._request_game_restart_on_monitor_start = Mock(side_effect=ready)
        app.capture.screenshot.side_effect = MuMuIpcPending('画面接近空白')
        fixture.run_monitor(app)
        app.capture.invalidate_device_binding.assert_called_once()
        app._request_game_restart_on_monitor_start.assert_called_once_with(fixture.serial)
        self.assertTrue(app._monitor_transport_blocked)
        app._auto_control.assert_not_called()

    def test_ssl_launch_outage_retries_without_needing_a_running_pid(self):
        app = self.app()
        app._monitor_startup_required = False
        app._startup_game_restart_done = True
        normal = app.adb.run.side_effect
        app.adb.run.side_effect = lambda args, **kw: (transport.completed(1, error='error: device offline')
            if 'monkey' in args else normal(args, **kw))
        with self.assertRaises(AdbTransportError):
            self.restart(app, True)
        self.assertTrue(app._startup_restart_pending and app._monitor_startup_required)
        self.assertFalse(app._startup_game_restart_done)
        app.adb.run.side_effect = normal
        self.assertTrue(self.restart(app, False))
        self.assertEqual(app.trace.count('pidof'), 1)
        self.assertEqual(app.trace[-1], 'monkey')

    def test_stop_pause_new_generation_or_device_switch_cancels_pending_commands(self):
        for ssl in (False, True):
            for stage in ('prebind', 'force-stop'):
                for reason in ('stop', 'pause', 'pause-resume', 'new-run', 'switch'):
                    with self.subTest(ssl=ssl, stage=stage, reason=reason):
                        app = self.app()

                        def invalidate(*args):
                            if reason == 'stop':
                                app.stop_event.set()
                            elif reason == 'pause':
                                app._recognition_paused = True
                            elif reason == 'pause-resume':
                                app._recognition_pause_generation += 2
                            elif reason == 'new-run':
                                app._startup_recovery_generation += 1
                            else:
                                app._active_serial = '127.0.0.1:16480'
                            return False

                        if stage == 'prebind':
                            app.capture.prepare_game_restart.side_effect = invalidate
                        else:
                            app.stop_event.wait.side_effect = invalidate
                        self.assertFalse(self.restart(app, ssl))
                        self.assertNotIn('monkey', app.trace)
                        self.assertEqual('force-stop' in app.trace, stage == 'force-stop')
                        self.assertEqual(app._startup_restart_pending, reason.startswith('pause'))
                        self.assertEqual(app._startup_liming_confirm_hits, 2)
                        if ssl:
                            self.assertFalse(app._ssl_error_restart_attempted)
