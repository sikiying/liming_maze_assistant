"""Per-account source switches persist and target only the selected worker."""
import json
import os
from pathlib import Path
import queue
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import liming_maze_assistant as app_module
from liming_maze_assistant import App, ConfigManager
from multi_instance import MultiInstanceManager, ProfileStore
from runtime_support import atomic_json
from decision_source import decision_source_label, next_decision_source, normalize_decision_source


class DecisionSourcePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = ProfileStore(self.root)

    def test_source_is_independent_per_device_and_survives_restart(self):
        first = ConfigManager(self.root / 'config.json')
        first.bind_device('device-a')
        self.assertEqual(first.data['monitor']['team_decision_source'], 'lanly109')
        self.assertFalse(first.data['monitor']['lanly_use_gpu'])
        first.data['monitor']['team_decision_source'] = 'native'
        first.save()
        second = ConfigManager(self.root / 'config.json')
        second.bind_device('device-b')
        self.assertEqual(second.data['monitor']['team_decision_source'], 'lanly109')
        second.save()
        restored = ConfigManager(self.root / 'config.json')
        restored.bind_device('device-a')
        self.assertEqual(restored.data['monitor']['team_decision_source'], 'native')
        restored.bind_device('device-b')
        self.assertEqual(restored.data['monitor']['team_decision_source'], 'lanly109')

    def test_missing_sources_default_to_lanly_but_explicit_choices_are_preserved(self):
        for value in (None, '', 'unknown'):
            with self.subTest(value=value):
                self.assertEqual(normalize_decision_source(value), 'lanly109')
                self.assertEqual(decision_source_label(value), '决策：Lanly109')
                self.assertEqual(next_decision_source(value), 'native')
        self.assertEqual(normalize_decision_source(' native '), 'native')
        self.assertEqual(decision_source_label('native'), '决策：内置')
        self.assertEqual(next_decision_source('native'), 'lanly109')

    def test_old_missing_source_and_new_profiles_use_lanly_while_saved_native_survives_restart_and_edit(self):
        saved_native = self.store.save(name='native', serial='device-a')
        saved_native = self.store.set_decision_source(saved_native['id'], 'native')
        saved_lanly = self.store.save(name='lanly', serial='device-b')
        missing = self.store.save(name='legacy', serial='device-c')
        self.assertEqual(saved_lanly['team_decision_source'], 'lanly109')
        payload = json.loads(self.store.path.read_text(encoding='utf-8'))
        next(row for row in payload['profiles'] if row['id'] == missing['id']).pop('team_decision_source')
        atomic_json(self.store.path, payload)
        original = self.store.path.read_bytes()
        restarted = ProfileStore(self.root)
        self.assertEqual(restarted.get(missing['id'])['team_decision_source'], 'lanly109')
        self.assertEqual(restarted.get(saved_lanly['id'])['team_decision_source'], 'lanly109')
        self.assertEqual(restarted.get(saved_native['id'])['team_decision_source'], 'native')
        self.assertEqual(self.store.path.read_bytes(), original)
        restarted.save(identity=missing['id'], name='legacy renamed', serial='device-c')
        restarted.save(identity=saved_native['id'], name='native renamed', serial='device-a')
        self.assertEqual(ProfileStore(self.root).get(missing['id'])['team_decision_source'], 'lanly109')
        self.assertEqual(ProfileStore(self.root).get(saved_native['id'])['team_decision_source'], 'native')

    def test_profile_edit_does_not_revert_source_changed_in_another_window(self):
        first = self.store.save(name='A', serial='device-a')
        second = self.store.save(name='B', serial='device-b')
        self.store.set_decision_source(first['id'], 'native')
        self.store.save(identity=first['id'], name='renamed', serial='device-a', baseline=first)
        self.assertEqual(self.store.get(first['id'])['team_decision_source'], 'native')
        self.assertEqual(self.store.get(second['id'])['team_decision_source'], 'lanly109')
        with self.assertRaises(ValueError):
            self.store.set_decision_source(first['id'], 'unknown')

    def test_worker_applies_only_its_current_generation_and_reports_source(self):
        first = self.store.save(name='A', serial='device-a')
        first = self.store.set_decision_source(first['id'], 'native')
        second = self.store.save(name='B', serial='device-b')
        app = SimpleNamespace(
            _managed_profile=first, _managed_run_token='active-run',
            _managed_connection_queue=queue.Queue(), _managed_start_generation=0,
            _auto_login_pending=None, _auto_login_last_error='', _recognition_paused=False,
            monitor_thread=None, latest_analysis={}, log=Mock(),
            cfg=SimpleNamespace(data={'autopcr': {}, 'monitor': {'team_decision_source': 'native'}}, save=Mock()),
            serial_var=SimpleNamespace(get=lambda: 'device-a'),
            _on_team_decision_source_changed=Mock(), team_decision_source_button=Mock())
        app.set_team_decision_source = lambda source, **kwargs: App.set_team_decision_source(app, source, **kwargs)
        with patch.object(app_module, 'USER_DIR', self.root):
            App._poll_managed_instance_once(app)
            self.assertTrue(self.store.command(first['id'], 'decision_source', decision_source='lanly109'))
            self.assertEqual(list(self.store.directory(second['id']).glob('command.*.json')), [])
            # An old assistant's command cannot switch this process back.
            atomic_json(self.store.directory(first['id']) / 'command.99999999999999999999.old.json',
                        {'runToken': 'previous-run', 'operation': 'decision_source', 'decisionSource': 'native'})
            App._poll_managed_instance_once(app)
        self.assertEqual(app.cfg.data['monitor']['team_decision_source'], 'lanly109')
        app._on_team_decision_source_changed.assert_called_once_with('native', 'lanly109')
        app.team_decision_source_button.configure.assert_called_with(text='决策：Lanly109')
        self.assertEqual(self.store.status(first['id'])['teamDecisionSource'], 'lanly109')

    def test_assistant_switch_updates_its_profile_and_saved_runtime(self):
        row = self.store.save(name='A', serial='device-a')
        row = self.store.set_decision_source(row['id'], 'native')
        cfg = ConfigManager(self.root / 'config.json')
        cfg.bind_device('device-a')
        cfg.data['monitor']['team_decision_source'] = 'native'
        app = SimpleNamespace(cfg=cfg, _managed_profile=row, log=Mock(),
                              _on_team_decision_source_changed=Mock(), team_decision_source_button=Mock())
        with patch.object(app_module, 'USER_DIR', self.root):
            App.set_team_decision_source(app, 'lanly109')
        self.assertEqual(self.store.get(row['id'])['team_decision_source'], 'lanly109')
        restored = ConfigManager(self.root / 'config.json')
        restored.bind_device('device-a')
        self.assertEqual(restored.data['monitor']['team_decision_source'], 'lanly109')
        with self.assertRaises(ValueError):
            App.set_team_decision_source(app, 'invalid')
        self.assertEqual(cfg.data['monitor']['team_decision_source'], 'lanly109')


class DecisionSourceManagerUiTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        root = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root / '.build_tcl/tk8.6')
        self.tk = tk.Tk()
        self.tk.withdraw()
        self.addCleanup(self.tk.destroy)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = ProfileStore(self.temporary.name)
        self.enterContext(patch('multi_instance.load_credentials', return_value={}))

    def test_switch_follows_open_assistant_and_only_changes_selected_account(self):
        first = self.store.save(name='A', serial='device-a')
        second = self.store.save(name='B', serial='device-b')
        atomic_json(self.store.directory(first['id']) / 'status.json', dict(
            profileId=first['id'], runToken='run-a', heartbeat=time.time(), state='running', windowHidden=True))
        launcher = Mock()
        window = MultiInstanceManager(self.tk, self.temporary.name, launcher=launcher, check_updates=False)
        window.withdraw()
        self.addCleanup(window._dispose)
        window.tabs.selection_set(first['id'])
        window._selected()
        controls = window._account_controls[0]
        self.assertEqual(list(controls)[-3:], ['clear_proxy', 'toggle_window', 'toggle_decision_source'])
        self.assertEqual(controls['toggle_decision_source'].cget('text'), '决策：Lanly109')
        controls['toggle_decision_source'].invoke()
        self.assertEqual(self.store.get(first['id'])['team_decision_source'], 'native')
        commands = list(self.store.directory(first['id']).glob('command.*.json'))
        self.assertEqual(len(commands), 1)
        self.assertEqual(json.loads(commands[0].read_text(encoding='utf-8')),
                         {'runToken': 'run-a', 'operation': 'decision_source', 'decisionSource': 'native'})
        self.assertEqual(self.store.get(second['id'])['team_decision_source'], 'lanly109')
        self.assertTrue(all(group['toggle_decision_source'].cget('text') == '决策：内置'
                            for group in window._account_controls))
        window.tabs.selection_set(second['id'])
        window._selected()
        controls['toggle_decision_source'].invoke()
        self.assertEqual(self.store.get(second['id'])['team_decision_source'], 'native')
        self.assertEqual(list(self.store.directory(second['id']).glob('command.*.json')), [])
        window.operate('show')
        self.assertEqual(launcher.call_args.args[0]['team_decision_source'], 'native')


if __name__ == '__main__':
    unittest.main()
