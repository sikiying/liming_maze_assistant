"""Proxy clearing captures one profile/device and never targets its neighbors."""
import json
from pathlib import Path
import queue
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from multi_instance import MultiInstanceManager, ProfileStore
from runtime_support import atomic_json


class ManagerProxyIsolationReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = ProfileStore(self.temporary.name)
        self.first = self.store.save(name='A', serial='device-a')
        self.second = self.store.save(name='B', serial='device-b')
        self.app = SimpleNamespace(store=self.store, current_id=self.first['id'],
            _has_unsaved_changes=lambda: False, detail_var=SimpleNamespace(set=Mock()),
            _proxy_clear_pending=set(), _proxy_clear_results=queue.Queue(),
            _update_account_controls=Mock(), processes={}, adb=Mock())
        self.confirm = self.enterContext(patch('multi_instance.messagebox.askyesno', return_value=True))
        self.clear = self.enterContext(patch('multi_instance.clear_idle_device_proxy', return_value='cleared-A'))
        self.thread = self.enterContext(patch('multi_instance.threading.Thread'))

    def heartbeat(self, row, *, serial=None, token='this-worker', state='idle', stale=False):
        atomic_json(self.store.directory(row['id']) / 'status.json', dict(
            profileId=row['id'], runToken=token, deviceSerial=serial or row['serial'],
            state=state, heartbeat=time.time() - (20 if stale else 0)))

    def test_idle_worker_keeps_captured_target_after_selection_and_profile_change(self):
        MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        self.assertEqual(self.app._proxy_clear_pending, {self.first['id']})
        worker = self.thread.call_args.kwargs['target']
        self.app.current_id = self.second['id']
        self.store.save(identity=self.first['id'], name='A', serial='new-device-a')
        worker()
        self.clear.assert_called_once_with(self.app.adb, 'device-a')
        self.assertEqual(self.app._proxy_clear_results.get_nowait(),
                         (self.first['id'], 'device-a', 'cleared-A'))
        self.assertEqual(list(self.store.directory(self.second['id']).glob('command.*.json')), [])

    def test_live_idle_worker_receives_only_its_run_token_and_captured_serial(self):
        self.heartbeat(self.first, token='generation-A')
        self.heartbeat(self.second, token='generation-B', state='running')
        MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        commands = list(self.store.directory(self.first['id']).glob('command.*.json'))
        self.assertEqual(len(commands), 1)
        self.assertEqual(json.loads(commands[0].read_text(encoding='utf-8')),
                         dict(runToken='generation-A', operation='clear_proxy', deviceSerial='device-a'))
        self.assertEqual(list(self.store.directory(self.second['id']).glob('command.*.json')), [])
        self.clear.assert_not_called()
        self.thread.assert_not_called()

    def test_active_states_and_live_serial_mismatch_cannot_clear_or_confirm(self):
        for state in ('running', 'paused', 'connecting', 'login', 'opening', 'reroll'):
            with self.subTest(state=state):
                self.heartbeat(self.first, state=state)
                MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        self.heartbeat(self.first, serial='other-live-device')
        MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        self.confirm.assert_not_called()
        self.clear.assert_not_called()
        self.thread.assert_not_called()
        self.assertEqual(list(self.store.directory(self.first['id']).glob('command.*.json')), [])

    def test_other_profile_using_same_device_blocks_cleanup(self):
        self.store.save(identity=self.second['id'], name='B', serial='device-a')
        self.heartbeat(self.second, serial='device-a', state='running')
        MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        self.confirm.assert_not_called()
        self.thread.assert_not_called()
        self.clear.assert_not_called()

    def test_canceled_unsaved_pending_and_unregistered_live_worker_never_clear(self):
        self.confirm.return_value = False
        MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        self.confirm.assert_called_once()
        self.confirm.reset_mock()
        self.app._has_unsaved_changes = lambda: True
        MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        self.app._has_unsaved_changes = lambda: False
        self.app._proxy_clear_pending.add(self.first['id'])
        MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        self.app._proxy_clear_pending.clear()
        self.app.processes[self.first['id']] = SimpleNamespace(poll=lambda: None)
        MultiInstanceManager.clear_profile_proxy(self.app, self.first)
        self.confirm.assert_not_called()
        self.thread.assert_not_called()
        self.clear.assert_not_called()


if __name__ == '__main__':
    unittest.main()
