import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from labyrinth_mitm_addon import LabyrinthMitmAddon
from labyrinth_proxy import LabyrinthProxyProcess
from liming_maze_assistant import App
from tests.test_labyrinth_proxy_binary import flow


class SessionRejectionRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'progress.json'
        self.proxy = LabyrinthProxyProcess(
            progress_path=self.path, raw_capture_path=self.path.with_name('raw'),
            addon_path=self.path.with_name('addon.py'), confdir=self.path.with_name('ca'),
            device_id='device-1',
        )
        self.app = SimpleNamespace(
            _labyrinth_proxy=self.proxy, _active_serial='device-1', _auto_input_lock=threading.RLock(),
            stop_event=threading.Event(), cfg=SimpleNamespace(data={'monitor': {'auto_login_enabled': True}}),
            engine=Mock(), adb=Mock(), _queue_log_line=Mock(), _queue_operation_status=Mock(),
            _recognition_pause_generation=7, _reset_auto_team_session=Mock(), _reset_team_frame_stability=Mock(),
            _reset_auto_action_guard=Mock(), _arm_monitor_startup_recovery=Mock(),
        )

    def test_wire_refusal_prevents_old_reward_tap_and_restarts_bound_game_once(self):
        addon = LabyrinthMitmAddon(progress_path=self.path)
        self.addCleanup(addon.done)
        out = io.StringIO()
        with patch('sys.stdout', out):
            addon.response(flow('/labyrinth/choice_reward', {}, {'data_headers': {'result_code': 6002}}))
        process = self.proxy.process = SimpleNamespace(stdout=io.StringIO(out.getvalue()), poll=lambda: None)
        self.proxy._read_output(process)
        self.assertEqual(self.proxy.session_rejection[0], '/labyrinth/choice_reward')
        self.assertIsNone(App._pending_session_rejection(self.app, 'device-2'))
        self.assertFalse(App._send_automatic_input(self.app, 'tap', 'device-1', 10, 20))
        result = {'state': 'relic_3_choice'}
        self.assertIsNone(App._auto_control(self.app, 'device-1', None, result))
        self.app.adb.tap.assert_not_called()
        self.assertTrue(App._handle_monitor_session_rejection(self.app, 'device-1'))
        self.assertEqual(self.app._recognition_pause_generation, 8)
        self.assertFalse(App._handle_monitor_session_rejection(self.app, 'device-1'))
        self.app._arm_monitor_startup_recovery.assert_called_once()
        self.app._reset_auto_team_session.assert_called_once()
        self.assertIsNone(self.app._auto_reward_choice_session)
        self.assertTrue(self.app._auto_route_verify_needed)
        self.assertGreater(self.app._game_session_fresh_after, 0)

        def receive(line, owned=True):
            child = process if owned else SimpleNamespace(poll=lambda: None)
            child.stdout = io.StringIO(line + '\n')
            self.proxy._read_output(child)

        receive('LIMING_PROXY_SESSION_REJECTED /labyrinth/resume')
        self.assertTrue(App._handle_monitor_session_rejection(self.app, 'device-1'))
        self.assertTrue(App._handle_monitor_session_rejection(self.app, 'device-1'))
        self.app._arm_monitor_startup_recovery.assert_called_once()
        self.assertIn('6002', self.app._session_rejection_hold)
        receive('LIMING_PROXY_PROGRESS source=move match=fixture', owned=False)
        self.assertTrue(App._handle_monitor_session_rejection(self.app, 'device-1'))
        self.proxy.session_rejection = None  # A replacement listener alone is not proof of a new game.
        self.assertTrue(App._handle_monitor_session_rejection(self.app, 'device-1'))
        receive('LIMING_PROXY_PROGRESS source=resume match=fixture')
        self.assertFalse(App._handle_monitor_session_rejection(self.app, 'device-1'))
        self.assertEqual(self.app._session_rejection_hold, '')

    def test_manual_login_mode_holds_and_startup_coalesces_owned_refusal(self):
        self.proxy.session_rejection = ('/labyrinth/shop_buy', 123)
        self.app.cfg.data['monitor']['auto_login_enabled'] = False
        self.assertTrue(App._handle_monitor_session_rejection(self.app, 'device-1'))
        self.app._arm_monitor_startup_recovery.assert_not_called()
        self.app._startup_restart_pending = True
        self.assertFalse(App._handle_monitor_session_rejection(self.app, 'device-1'))
        self.assertIsNone(App._pending_session_rejection(self.app, 'device-1'))

    def test_restart_invalidates_pre_restart_sidecars(self):
        now = time.time()
        self.app._get_route_progress_provider = lambda serial: SimpleNamespace(file_path=self.path, max_age_seconds=600)
        self.app.cfg.device_serial = 'device-1'
        self.app._game_session_fresh_after = now - 5
        def write(at):
            self.path.write_text(json.dumps({'currentEventId': 1105, 'observedAt': at}))
            self.path.with_name('labyrinth_shop.json').write_text(json.dumps({'active': True, 'observedAt': at}))
            self.path.with_name('labyrinth_role_selection.json').write_text(json.dumps(
                {'active': True, 'selectionKind': 'relic', 'observedAt': at}))
        write(now - 8)
        self.assertEqual(App._sync_api_event_context(self.app, 'device-1'), '')
        self.assertIsNone(App._sync_api_shop_context(self.app, 'device-1'))
        App._sync_api_selection_context(self.app, 'device-1')
        self.assertIsNone(self.app.engine.current_api_choice_selection)
        self.assertIsNone(self.app.engine.current_api_progress_context)
        write(now - 1)
        self.app._api_shop_file_signature = None
        self.assertEqual(App._sync_api_event_context(self.app, 'device-1'), '1105')
        self.assertTrue(App._sync_api_shop_context(self.app, 'device-1')['active'])

    def test_background_or_suspended_devices_never_restart(self):
        self.assertFalse(App._restart_stalled_game_session(self.app, 'device-2', 'unknown'))
        for field in ('_recognition_paused', '_proxy_cleanup_active', '_monitor_transport_blocked',
                      '_autopcr_reroll_in_progress', '_startup_game_restart_in_progress'):
            with self.subTest(field=field):
                setattr(self.app, field, True)
                self.assertFalse(App._restart_stalled_game_session(self.app, 'device-1', 'unknown'))
                setattr(self.app, field, False)
        self.app._arm_monitor_startup_recovery.assert_not_called()

    def test_startup_title_taps_require_new_frames_and_share_a_ten_attempt_ceiling(self):
        from tests.test_monitor_startup import DeferredThread
        app = self.app
        app._recognition_frame_current = lambda gen: gen == app._recognition_pause_generation
        app._startup_recovery_taps_allowed = lambda: True
        app._base_to_device = lambda frame, x, y: (x, y)
        app._configured_click_point = lambda key: (416, 322)
        app._autopcr_recovery_interval_seconds = lambda: .18
        app._game_server_for_run = lambda: SimpleNamespace(channel=False)
        app._send_automatic_input = Mock(return_value=True)
        with patch('liming_maze_assistant.threading.Thread', DeferredThread), \
                patch('liming_maze_assistant.time.monotonic') as clock:
            for frame_number in range(40):
                clock.return_value = frame_number * 10
                previous = getattr(app, '_startup_click_spam_thread', None)
                App._start_startup_click_spam(app, 'device-1', None)
                worker = app._startup_click_spam_thread
                if worker is not previous:
                    worker.run()
                self.assertEqual(app._send_automatic_input.call_count, min(frame_number + 1, 10))
            self.assertFalse(App._bounded_title_tap(app, Mock(side_effect=AssertionError('budget recycled'))))
            app._queue_log_line.assert_called_once()
