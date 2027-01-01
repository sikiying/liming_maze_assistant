"""Startup notices and self-contained software updates in the account manager."""
import gc
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import app_update
from multi_instance import MultiInstanceManager
from update_page import UpdateStatusBar


ROOT = Path(__file__).resolve().parents[1]
os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')


class LatestVersionTests(unittest.TestCase):
    def test_startup_reads_index_without_requesting_or_generating_a_delta(self):
        with patch('app_update.list_versions', return_value={'latest': '4.47.0', 'versions': [{'version': '4.47.0'}]}) as versions, \
                patch('app_update.check_update') as delta:
            self.assertEqual(app_update.latest_release_version('https://update.example/latest', '4.1'), '4.47.0')
        versions.assert_called_once()
        delta.assert_not_called()

    def test_manifest_only_sources_use_existing_update_endpoint(self):
        with patch('app_update.list_versions', side_effect=ValueError('no history')), \
                patch('app_update.check_update', return_value=({'version': '4.47.0'}, 'https://update.example/latest')) as delta:
            self.assertEqual(app_update.latest_release_version('https://update.example/latest', '4.46.4'), '4.47.0')
        delta.assert_called_once_with('https://update.example/latest', '4.46.4')


class ManagerUpdateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.program = Path(self.directory.name) / 'program'
        self.data = Path(self.directory.name) / 'user-data'
        self.program.mkdir()
        self.data.mkdir()
        app_update.write_version(self.program, '4.46.4')
        self.owner = tk.Tk()
        self.owner.withdraw()
        self.latest = self.enterContext(patch('update_page.latest_release_version', return_value='4.47.0'))
        self.enterContext(patch('multi_instance.load_credentials', return_value={}))
        self.manager = MultiInstanceManager(self.owner, self.data, program_dir=self.program, launcher=Mock())
        self.manager.withdraw()
        self.owner.update_idletasks()

    def tearDown(self):
        self.manager._dispose()
        worker = self.manager.update_notice.worker
        if worker is not None:
            worker.join(2)
        self.owner.update_idletasks()
        self.owner.destroy()
        self.manager = self.owner = None
        gc.collect()

    def finish_check(self, bar=None):
        bar = bar or self.manager.update_notice
        deadline = time.monotonic()+3
        while (bar._start_timer is not None or bar.busy) and time.monotonic() < deadline:
            self.owner.update()
            time.sleep(.01)
        self.assertFalse(bar.busy)
        self.assertIsNone(bar._start_timer)

    def test_launch_checks_once_and_puts_update_button_and_notice_at_top(self):
        self.finish_check()
        bar = self.manager.update_notice
        header = self.manager.start_all_button.master.master
        self.assertEqual(self.manager.pack_slaves()[:2], [header, bar])
        self.assertEqual(bar.update_button['text'], '更新软件')
        self.assertIn('当前不是最新版本', bar.status_var.get())
        self.assertIn('V4.46.4', bar.status_var.get())
        self.assertIn('V4.47.0', bar.status_var.get())
        for _ in range(4):
            self.owner.update()
        self.latest.assert_called_once()

    def test_each_new_manager_launch_checks_again(self):
        self.finish_check()
        second = MultiInstanceManager(self.owner, self.data, program_dir=self.program, launcher=Mock())
        second.withdraw()
        try:
            self.finish_check(second.update_notice)
            self.assertEqual(self.latest.call_count, 2)
        finally:
            second._dispose()

    def test_latest_equal_or_older_than_installed_version_has_no_outdated_warning(self):
        self.latest.return_value = '4.46.4'
        self.finish_check()
        bar = self.manager.update_notice
        self.assertIn('已是最新版', bar.status_var.get())
        self.latest.return_value = '4.45'
        bar.check()
        self.finish_check()
        self.assertIn('高于服务器发布版本', bar.status_var.get())
        self.assertNotIn('当前不是最新版本', bar.status_var.get())

    def test_offline_and_invalid_local_version_never_claim_latest_or_block_accounts(self):
        self.latest.side_effect = OSError('offline')
        self.finish_check()
        self.assertIn('版本检查失败', self.manager.update_notice.status_var.get())
        self.assertNotIn('已是最新版', self.manager.update_notice.status_var.get())
        self.manager.new_profile()
        self.assertFalse(self.manager._closing)
        checks = self.latest.call_count
        (self.program / app_update.VERSION_FILE).write_text('invalid', encoding='utf-8')
        self.manager.update_notice.check()
        self.finish_check()
        self.assertIn('版本检查失败', self.manager.update_notice.status_var.get())
        self.assertEqual(self.latest.call_count, checks)

    def test_source_uses_shared_user_settings_and_program_version(self):
        (self.data / 'config').mkdir(exist_ok=True)
        (self.data / 'config/update_settings.json').write_text(json.dumps({'url': 'https://example.test/user-updates'}), encoding='utf-8')
        (self.program / 'config').mkdir()
        (self.program / 'config/update_settings.json').write_text(json.dumps({'url': 'https://example.test/wrong'}), encoding='utf-8')
        self.finish_check()
        self.latest.assert_called_once_with('https://example.test/user-updates', '4.46.4')

    def test_update_entry_opens_single_update_page_without_starting_assistant(self):
        with patch('update_page.check_update', return_value=({'status': 'current', 'version': '4.46.4'}, 'https://example.test/latest')), \
                patch('multi_instance.subprocess.Popen') as launch:
            self.manager.update_notice.update_button.invoke()
            window = self.manager._update_window
            page = self.manager.update_page
            self.assertEqual(page.app_dir, self.program)
            self.assertEqual(page.data_dir, self.data)
            self.manager.open_updates()
            self.assertIs(self.manager._update_window, window)
            deadline = time.monotonic()+2
            while page.busy and time.monotonic() < deadline:
                self.owner.update()
                time.sleep(.01)
            self.assertFalse(page.busy)
            launch.assert_not_called()
            self.manager._close_updates()
            self.assertTrue(page._closed)

    def test_installer_targets_manager_and_uses_existing_all_account_shutdown(self):
        with patch('multi_instance.launch_installer') as install, patch.object(self.manager, 'close') as close:
            self.manager.install_update('verified-stage', True)
        install.assert_called_once_with(self.program, 'verified-stage', restart=True, restart_target='manager')
        close.assert_called_once()
        self.assertTrue(self.manager._exit_for_update)

    def test_failed_installer_launch_leaves_manager_and_tasks_open(self):
        with patch('multi_instance.launch_installer', side_effect=OSError('cannot launch')), \
                patch.object(self.manager, 'close') as close:
            with self.assertRaises(OSError):
                self.manager.install_update('verified-stage', False)
        close.assert_not_called()
        self.assertFalse(self.manager._exit_for_update)

    def test_network_check_does_not_block_tk_and_close_cancels_callbacks(self):
        started, release = threading.Event(), threading.Event()
        def wait_for_release(*_):
            started.set()
            release.wait(2)
            return '4.47.0'
        self.latest.side_effect = wait_for_release
        bar = self.manager.update_notice
        bar.check()
        self.assertTrue(started.wait(1))
        try:
            self.owner.update()
            self.assertTrue(bar.busy)
            self.assertEqual(str(bar.update_button['state']), 'normal')
            bar.close()
            self.assertIsNone(bar._start_timer)
            self.assertIsNone(bar._poll_timer)
        finally:
            release.set()
            bar.worker.join(2)

    def test_dispose_before_startup_timer_does_not_contact_server(self):
        bar = self.manager.update_notice
        self.manager._dispose()
        self.owner.update()
        self.assertTrue(bar._closed)
        self.assertIsNone(bar._start_timer)
        self.latest.assert_not_called()


if __name__ == '__main__':
    unittest.main()
