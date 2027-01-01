"""Manager shutdown waits for its own cleanup without joining the UI thread."""
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from multi_instance import MultiInstanceManager


class ManagerLifecycleHangTests(unittest.TestCase):
    def test_close_keeps_polling_until_inflight_proxy_cleanup_has_reported_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SimpleNamespace(
                _closed=False, _closing=True, _close_timer=None, _close_targets={},
                current_id='a'*32, processes={}, tabs=SimpleNamespace(get_children=lambda: ()),
                store=SimpleNamespace(root=Path(directory)),
                _proxy_clear_pending={'a'*32}, _proxy_clear_results=queue.Queue(),
                detail_var=SimpleNamespace(set=Mock()), close_status_var=SimpleNamespace(set=Mock()),
                _update_account_controls=Mock(), _dispose=Mock(), after=Mock(return_value='close-poll'))
            manager._drain_proxy_clear_results = lambda: MultiInstanceManager._drain_proxy_clear_results(manager)
            manager._poll_close = lambda: MultiInstanceManager._poll_close(manager)
            MultiInstanceManager._poll_close(manager)
            manager._dispose.assert_not_called()
            manager.after.assert_called_once()
            self.assertEqual(manager.after.call_args.args[0], 250)
            self.assertIn('代理清理', manager.close_status_var.set.call_args.args[0])
            manager._proxy_clear_results.put(('a'*32, 'fixture-device', 'fixture cleanup complete'))
            MultiInstanceManager._poll_close(manager)
            self.assertFalse(manager._proxy_clear_pending)
            manager._dispose.assert_called_once_with()
            manager.detail_var.set.assert_called_once_with('fixture cleanup complete')
            # Closing must never enable the ordinary account action buttons.
            manager._update_account_controls.assert_not_called()

    def test_failure_to_start_cleanup_thread_releases_pending_guard_so_device_is_not_locked_out(self):
        identity = 'a'*32
        row = {'id': identity, 'serial': 'fixture-device'}
        manager = SimpleNamespace(
            current_id=identity, _proxy_clear_pending=set(), _proxy_clear_results=queue.Queue(),
            _has_unsaved_changes=lambda: False, _update_account_controls=Mock(),
            detail_var=SimpleNamespace(set=Mock()), processes={}, adb=Mock(),
            store=SimpleNamespace(status=lambda _identity: None, load=lambda: [row]))
        with patch('multi_instance.messagebox.askyesno', return_value=True), \
                patch('multi_instance.threading.Thread') as worker:
            worker.return_value.start.side_effect = RuntimeError('fixture thread unavailable')
            MultiInstanceManager.clear_profile_proxy(manager, row)
        self.assertFalse(manager._proxy_clear_pending)
        self.assertTrue(manager._proxy_clear_results.empty())
        self.assertIn('无法启动', manager.detail_var.set.call_args.args[0])
        self.assertEqual(manager._update_account_controls.call_count, 2)
        manager.adb.assert_not_called()


if __name__ == '__main__':
    unittest.main()
