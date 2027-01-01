"""Graceful all-account exit, including startup and cleanup without heartbeats."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import liming_maze_assistant as app_module
from liming_maze_assistant import App
from multi_instance import MultiInstanceManager, ProfileStore, atomic_json
from runtime_support import ProcessExitWatch


class FakeWatch:
    def __init__(self, pid):
        self.pid = pid
        self.finished = False
        self.closed = False

    def exited(self):
        return self.finished

    def close(self):
        self.closed = True


class ManagerShutdownTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('update_page.latest_release_version', return_value='4.46.4'))
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.owner = tk.Tk()
        self.owner.withdraw()
        def close_owner():
            self.owner.update_idletasks()
            self.owner.destroy()
        self.addCleanup(close_owner)
        self.enterContext(patch('multi_instance.load_credentials', return_value={}))
        self.launcher = Mock()
        self.manager = MultiInstanceManager(self.owner, self.root, launcher=self.launcher)
        self.manager.withdraw()
        self.addCleanup(self.manager._dispose)
        self.store = self.manager.store

    def profile(self, name):
        return self.store.save(name=name, serial=name, account_alias=name)

    def heartbeat(self, row, pid, **extra):
        status = dict(profileId=row['id'], runToken=row['id'], pid=pid, heartbeat=time.time(),
                      state='running', windowHidden=True)
        status.update(extra)
        atomic_json(self.store.directory(row['id']) / 'status.json', status)

    def step(self):
        if self.manager._close_timer is not None:
            self.manager.after_cancel(self.manager._close_timer)
            self.manager._close_timer = None
        self.manager._poll_close()

    def close_commands(self, row):
        return [json.loads(path.read_text(encoding='utf-8')) for path in self.store.directory(row['id']).glob('command.*.json')]

    def test_waits_for_hidden_and_stale_workers_to_exit_and_cancels_batch_launch(self):
        first, second = self.profile('first'), self.profile('second')
        self.manager.refresh_profiles()
        self.heartbeat(first, 100001, state='paused')
        self.heartbeat(second, 100002, heartbeat=time.time() - 40)
        # A saved profile removed externally still has an active control directory.
        self.store.delete(second['id'])
        watches = {}
        def watch(pid, **_kwargs):
            watches[pid] = FakeWatch(pid)
            return watches[pid]
        self.manager._batch_timers.append(self.manager.after(0, lambda: self.manager.operate('start', first)))
        with patch('multi_instance.ProcessExitWatch', side_effect=watch):
            self.manager.close()
            self.assertFalse(self.manager._closed)
            self.assertEqual(self.manager._batch_timers, [])
            for row in (first, second):
                self.assertEqual(self.close_commands(row), [dict(runToken=row['id'], operation='close')])
            self.manager.close()
            self.manager.operate('start', first)
            self.manager.operate_all('start')
            self.owner.update()
            self.launcher.assert_not_called()
            self.heartbeat(first, 100001, state='closed')
            self.step()
            self.assertFalse(self.manager._closed, 'A closed heartbeat is not proof the process has exited')
            watches[100001].finished = True
            self.step()
            self.assertFalse(self.manager._closed)
            watches[100002].finished = True
            self.step()
        self.assertTrue(self.manager._closed)
        self.assertTrue(all(watch.closed for watch in watches.values()))

    def test_waits_for_a_starting_worker_then_requests_exit_when_it_registers(self):
        row = self.profile('starting')
        self.manager.refresh_profiles()
        process = SimpleNamespace(pid=100003, returncode=None)
        process.poll = lambda: process.returncode
        self.launcher.return_value = process
        self.manager.operate('start', row)
        watch = FakeWatch(process.pid)
        with patch('multi_instance.ProcessExitWatch', return_value=watch):
            self.manager.close()
            self.assertFalse(self.manager._closed)
            self.assertEqual(self.close_commands(row), [])
            self.heartbeat(row, process.pid)
            self.step()
            self.assertEqual(self.close_commands(row), [dict(runToken=row['id'], operation='close')])
            watch.finished = True
            self.step()
            self.assertFalse(self.manager._closed, 'Wait for the owned Popen handle as well')
            process.returncode = 0
            self.step()
        self.assertTrue(self.manager._closed)
        self.launcher.assert_called_once()

    def test_a_temporary_exit_request_failure_does_not_skip_other_accounts(self):
        rows = [self.profile('one'), self.profile('two')]
        for pid, row in enumerate(rows, 100004):
            self.heartbeat(row, pid)
        watches = {100004: FakeWatch(100004), 100005: FakeWatch(100005)}
        actual = self.store.request_close
        def send(identity, token):
            if identity == rows[0]['id'] and not getattr(send, 'retried', False):
                send.retried = True
                raise PermissionError('brief test file lock')
            return actual(identity, token)
        with patch('multi_instance.ProcessExitWatch', side_effect=lambda pid, **kwargs: watches[pid]), \
             patch.object(self.store, 'request_close', side_effect=send):
            self.manager.close()
            self.assertEqual(len(self.close_commands(rows[1])), 1)
            self.assertFalse(self.manager._closed)
            self.step()
            self.assertEqual(len(self.close_commands(rows[0])), 1)
            for watch in watches.values():
                watch.finished = True
            self.step()
        self.assertTrue(self.manager._closed)

    def test_priority_close_prevents_pending_connect_result_from_starting_a_task(self):
        row = self.profile('queued')
        self.heartbeat(row, 100006)
        self.assertFalse(self.store.request_close(row['id'], 'obsolete-generation'))
        self.assertTrue(self.store.request_close(row['id'], row['id']))
        app = SimpleNamespace(_managed_profile=row, _managed_run_token=row['id'],
            _managed_start_generation=1, _managed_connection_queue=queue.Queue(),
            on_close=Mock(), start_monitor=Mock())
        app._managed_connection_queue.put((1, [('queued', 'device')], ''))
        with patch.object(app_module, 'USER_DIR', self.root):
            App._poll_managed_instance_once(app)
        app.on_close.assert_called_once()
        app.start_monitor.assert_not_called()

    def test_actual_process_exit_is_required_and_unmanaged_process_is_preserved(self):
        row = self.profile('real-test-worker')
        script = self.root / 'worker.py'
        script.write_text('''import json, os, pathlib, sys, time
directory = pathlib.Path(sys.argv[1]); token = sys.argv[2]
status = dict(profileId=token, runToken=token, pid=os.getpid(), heartbeat=time.time(), state='running', windowHidden=True)
directory.mkdir(parents=True, exist_ok=True)
(directory / 'status.json').write_text(json.dumps(status), encoding='utf-8')
deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    for path in directory.glob('command.*.json'):
        command = json.loads(path.read_text(encoding='utf-8'))
        if command.get('operation') == 'close' and command.get('runToken') == token:
            (directory / 'exit-requested').touch()
            status['state'] = 'closed'
            (directory / 'status.json').write_text(json.dumps(status), encoding='utf-8')
            while not (directory / 'finish-exit').exists() and time.monotonic() < deadline:
                time.sleep(.01)
            raise SystemExit(0)
    time.sleep(.01)
raise SystemExit(2)
''', encoding='utf-8')
        flags = 0x08000000 if os.name == 'nt' else 0
        worker = subprocess.Popen([sys.executable, str(script), str(self.store.directory(row['id'])), row['id']], creationflags=flags)
        independent = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], creationflags=flags)
        def cleanup(process):
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
        self.addCleanup(cleanup, independent)
        self.addCleanup(cleanup, worker)
        deadline = time.monotonic() + 5
        while not self.store.status(row['id']) and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertIsNotNone(self.store.status(row['id']))
        watched = ProcessExitWatch(worker.pid)
        self.addCleanup(watched.close)
        self.assertFalse(watched.exited())
        self.manager.close()
        deadline = time.monotonic() + 5
        while not (self.store.directory(row['id']) / 'exit-requested').exists() and time.monotonic() < deadline:
            self.owner.update()
            time.sleep(.01)
        self.assertTrue((self.store.directory(row['id']) / 'exit-requested').exists())
        self.step()
        self.assertFalse(self.manager._closed)
        self.assertIsNone(independent.poll())
        if os.name == 'nt':
            obsolete = ProcessExitWatch(independent.pid, started_before=time.time() - 60)
            self.addCleanup(obsolete.close)
            self.assertTrue(obsolete.exited(), 'A later process must not be treated as an old helper')
            self.assertIsNone(independent.poll())
        (self.store.directory(row['id']) / 'finish-exit').touch()
        worker.wait(timeout=5)
        self.assertTrue(watched.exited())
        self.step()
        self.assertTrue(self.manager._closed)
        self.assertIsNone(independent.poll())

    def test_previous_closed_status_does_not_watch_a_reused_process_id(self):
        row = self.profile('previous-session')
        self.heartbeat(row, 100008, state='closed')
        with patch('multi_instance.ProcessExitWatch') as watch:
            self.manager.close()
        watch.assert_not_called()
        self.assertTrue(self.manager._closed)

    def test_managed_host_also_exits_without_waiting_for_its_own_process(self):
        row = self.profile('embedded-host')
        self.heartbeat(row, os.getpid())
        self.owner._managed_profile = row
        self.owner.on_close = Mock()
        self.manager.close()
        self.owner.update_idletasks()
        self.assertTrue(self.manager._closed)
        self.owner.on_close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
