"""Synthetic monitor frames. These tests never connect to a device."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

import liming_maze_assistant as client
from liming_maze_assistant import App
import stall_diagnostics as diagnostics


class StallDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.frame = np.zeros((20, 30, 3), np.uint8)
        self.enterContext(patch.object(client, 'LOG_DIR', self.root))
        self.clock = self.enterContext(patch('liming_maze_assistant.time.monotonic', return_value=0))
        self.foreground = self.enterContext(patch('game_login_import.require_foreground_client'))
        self.restart = self.enterContext(patch.object(App, '_restart_stalled_game_session', return_value=True))
        self.serial = 'fixture-device'
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(device_serial=self.serial, data={
                'monitor': {'auto_login_enabled': True}, 'autopcr': {'account_alias': 'private-alias'}}),
            _active_serial=self.serial, _recognition_pause_generation=0,
            stop_event=threading.Event(), adb=Mock(), _game_server_for_run=Mock(),
            _queue_log_line=Mock(), _auto_input_lock=threading.RLock())

    def observe(self, start=0, end=100, state='team_setup', **details):
        for t in range(start, end + 1, 10):
            self.clock.return_value = t
            result = dict(state=state, auto_page_stable=True, auto_wait_ready=True,
                          ocr='sensitive-text', **details)
            App._recover_stalled_navigation(self.app, self.serial, result, '状态仍在等待', self.frame)
        return result

    def test_unchanged_page_and_repeated_messages_save_one_local_pair(self):
        self.assertFalse(diagnostics.PLAY_PAGES.difference(client.STATE_LABELS))
        self.app._last_stall_input = self.serial, 'tap', (32, 64), 1
        self.observe(end=230)
        self.restart.assert_called_once()
        self.assertEqual(len(list(self.root.rglob('*.png'))), 2)  # incident + stuck after restart
        for path in self.root.rglob('*.json'):
            raw = path.read_text('utf-8')
            for private in ('private-alias', self.serial, 'sensitive-text'):
                self.assertNotIn(private, raw)
            saved = json.loads(raw)
            self.assertEqual(saved['last_input']['device_coordinates'], [32, 64])
            self.assertTrue((path.parent / saved['screenshot']).is_file())
            self.assertEqual(saved['stall_seconds'], 90)

    def test_no_capture_on_manual_battle_login_and_paused_paths(self):
        for state in ('battle_running', 'battle_success', 'battle_end_confirm', 'battle_end_ticket_confirm',
                      'battle_failure', 'event', 'liming_main', 'battle_not_started', 'date_change_dialog'):
            self.observe(state=state)
        self.app.cfg.data['monitor'].update(auto_team_operation=False, auto_special_equipment=False)
        for state in ('team_setup', 'special_equipment_setup', 'auto_special_equipment_dialog'):
            self.observe(state=state)
        for flag in ('_recognition_paused', '_auto_login_pending', '_monitor_transport_blocked',
                     '_monitor_startup_required', '_auto_battle_running_lock', '_auto_route_runtime_busy'):
            setattr(self.app, flag, True)
            self.observe(state='role_3_choice')
            setattr(self.app, flag, False)
        self.foreground.assert_not_called()
        self.restart.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_real_changes_restart_the_timer_but_not_visit_counters(self):
        self.observe(end=80, team_selected_slot_count=1)
        self.observe(90, 170, team_selected_slot_count=2)
        self.observe(180, 260, team_selected_slot_count=2, team_api_covered_rows=[1, 2])
        self.restart.assert_not_called()
        self.observe(270, 270, team_selected_slot_count=2, team_api_covered_rows=[1, 2], retry_count=41)
        self.restart.assert_called_once()

    def test_unknown_or_wrong_foreground_never_saves_screen(self):
        self.foreground.side_effect = ValueError('other app')
        self.assertTrue(self.observe(end=190)['needs_attention'])
        self.restart.assert_not_called()
        self.foreground.side_effect = None
        self.observe(start=200, end=300, state='unknown')
        self.restart.assert_called_once()
        self.assertFalse(list(self.root.rglob('*.png')))
        self.assertEqual(len(list(self.root.rglob('*.json'))), 2)

    def test_pause_during_capture_cancels_restart_and_file_write(self):
        self.foreground.side_effect = lambda *_: setattr(self.app, '_recognition_paused', True)
        self.observe()
        self.restart.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_account_change_while_writing_cannot_restart_new_account(self):
        def change_owner(*args):
            self.app.cfg.data['autopcr']['account_alias'] = 'other'
            return 'fixture'
        with patch.object(diagnostics, 'save_incident', side_effect=change_owner):
            self.observe()
        self.restart.assert_not_called()

    def test_stuck_pending_purchase_requires_explicit_failed_check(self):
        self.app._auto_shop_pending_purchase = {'stage': 'awaiting_order_confirm'}
        details = dict(state='shop_purchase_confirm', shop_purchase_dialog_kind='result')
        self.observe(**details)
        self.restart.assert_not_called()
        self.observe(110, 220, shop_stall_reason='unmatched', **details)
        self.restart.assert_called_once()

    def test_failure_to_write_does_not_disable_recovery(self):
        with patch.object(diagnostics, 'save_incident', side_effect=OSError()):
            self.observe()
        self.restart.assert_called_once()
        self.assertIn('OSError', self.app._queue_log_line.call_args.args[0])

    def test_bound_per_device_and_ignores_foreign_logs(self):
        def save(serial):
            return diagnostics.save_incident(self.root, serial, '1', 'shop', 'fixture', {},
                ('other', 'tap', (1, 2), 0), self.frame, 10)
        other = save('device-b')
        first = save(self.serial)
        foreign = first.parent / 'stall_keep.json'
        foreign.write_text('keep')
        for _ in range(13):
            save(self.serial)
        self.assertTrue(other.exists() and foreign.exists())
        self.assertIsNone(json.loads(other.read_text('utf-8'))['last_input'])
        self.assertFalse(first.exists() or first.with_suffix('.png').exists())
        self.assertEqual(len(list(first.parent.glob('*.png'))), 12)
        self.assertEqual(len(list(first.parent.glob('*.json'))), 13)

