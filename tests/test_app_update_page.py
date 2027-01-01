import json
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from test_app_update import UpdateFixture
from update_page import UpdatePage
from app_update import default_update_url
from build_incremental_update import build_update


class UpdatePageTests(UpdateFixture):
    def setUp(self):
        super().setUp()
        self.window = tk.Tk()
        self.window.withdraw()
        self.install = Mock()
        self.page = UpdatePage(self.window, app_dir=self.base, on_install=self.install)
        self.page.pack(fill='both', expand=True)
        self.window.update_idletasks()

    def tearDown(self):
        self.page.close()
        if self.page.worker:
            self.page.worker.join(3)
        self.window.update_idletasks()
        self.window.destroy()
        self.page = self.window = None
        import gc
        gc.collect()

    def finish_worker(self):
        deadline = time.monotonic() + 5
        while self.page.busy and time.monotonic() < deadline:
            self.window.update()
            time.sleep(.01)
        self.assertFalse(self.page.busy)

    def test_check_shows_changes_download_then_install_uses_prepared_stage(self):
        self.page.url_var.set('https://updates.example/latest.json')
        with patch('update_page.check_update', return_value=(self.manifest, self.page.url_var.get())):
            self.page.check()
            self.finish_worker()
        self.assertEqual(str(self.page.download_button['state']), 'normal')
        self.assertEqual(str(self.page.install_button['state']), 'disabled')
        self.assertEqual(len(self.page.file_tree.get_children()), self.result['changed'] + self.result['deleted'])
        with patch('update_page.filedialog.askopenfilename', return_value=str(self.package)):
            self.page.import_package()
            self.finish_worker()
        self.assertEqual(str(self.page.install_button['state']), 'normal')
        self.page.install()
        self.install.assert_called_once_with(self.page.staged, True)

    def test_unknown_source_or_network_error_never_claims_latest(self):
        self.assertEqual(self.page.url_var.get(), default_update_url(self.base))
        with patch('update_page.check_update', side_effect=ValueError('尚无更新源')):
            self.page.check()
            self.finish_worker()
        self.assertIn('尚无更新源', self.page.status_var.get())
        self.assertNotIn('已是最新', self.page.status_var.get())
        self.assertEqual(str(self.page.install_button['state']), 'disabled')

    def test_current_and_wrong_base_versions_cannot_enable_download(self):
        self.page.url_var.set('https://updates.example/latest.json')
        for version, base in (('4.35', '4.34'), ('4.37', '4.36')):
            manifest = dict(self.manifest, version=version, base_version=base)
            with patch('update_page.check_update', return_value=(manifest, self.page.url_var.get())):
                self.page.check()
                self.finish_worker()
            self.assertEqual(str(self.page.download_button['state']), 'disabled')
            self.assertEqual(str(self.page.install_button['state']), 'disabled')

    def test_current_version_shows_edited_release_notes(self):
        self.page.url_var.set('https://updates.example/latest.json')
        current = dict(schema=1, app='liming_maze_assistant', status='current', version='4.35', notes='已保存的版本日志')
        with patch('update_page.check_update', return_value=(current, self.page.url_var.get())):
            self.page.check()
            self.finish_worker()
        self.assertIn('已保存的版本日志', self.page.notes.get('1.0', 'end'))
        self.assertEqual(str(self.page.download_button['state']), 'disabled')

    def test_network_work_does_not_block_tk_and_close_cancels_polling(self):
        started, release = threading.Event(), threading.Event()
        def check(*_):
            started.set()
            release.wait(3)
            return self.manifest, 'https://updates.example/latest.json'
        with patch('update_page.check_update', side_effect=check):
            self.page.check()
            self.assertTrue(started.wait(1))
            self.window.update()
            self.assertTrue(self.page.busy)
            self.assertEqual(str(self.page.check_button['state']), 'disabled')
            self.page.close()
            self.assertIsNone(self.page._timer)
            self.assertTrue(self.page._cancel.is_set())
            release.set()
            self.page.worker.join(3)

    def test_source_is_saved_separately_and_install_guard_reports_without_exiting(self):
        self.page.url_var.set('https://updates.example/latest.json')
        self.assertTrue(self.page.save_source())
        settings = json.loads((self.base / 'config/update_settings.json').read_text(encoding='utf-8'))
        self.assertEqual(settings['url'], self.page.url_var.get())
        self.assertEqual((self.base / 'config/system.json').read_bytes(), b'{"private_setting":true}')
        self.page.staged = self.root / 'dummy'
        self.install.side_effect = ValueError('请先停止运行任务')
        self.page.install()
        self.assertIn('请先停止运行任务', self.page.status_var.get())

    def test_settings_follow_user_directory_while_version_follows_program_directory(self):
        data = self.root / 'documents/LmjAutoManage'
        separate = UpdatePage(self.window, app_dir=self.base, data_dir=data, on_install=self.install)
        try:
            self.assertEqual(separate.current_version, '4.35')
            separate.url_var.set('https://updates.example/user-choice')
            self.assertTrue(separate.save_source())
            self.assertEqual(json.loads((data / 'config/update_settings.json').read_text(encoding='utf-8'))['url'],
                             'https://updates.example/user-choice')
            self.assertFalse((self.base / 'config/update_settings.json').exists())
        finally:
            separate.close()

    def test_history_selection_previews_explicit_rollback_and_current_version(self):
        history = {'latest': '4.36', 'versions': [{'version': '4.36'}, {'version': '4.35'}]}
        with patch('update_page.list_versions', return_value=history):
            self.page.load_history()
            self.finish_worker()
        self.assertEqual(tuple(self.page.version_combo['values']), ('4.36', '4.35'))
        self.page.version_var.set('4.35')
        with patch('update_page.check_update', return_value=({'status':'current','version':'4.35'}, 'http://test')) as check:
            self.page.select_version()
            self.finish_worker()
        self.assertEqual(check.call_args.args[1:], ('4.35', '4.35'))
        self.assertEqual(str(self.page.download_button['state']), 'disabled')
        rollback = build_update(self.target, self.base, self.root / 'rollback', allow_downgrade=True)
        manifest = json.loads((self.root / 'rollback/latest.json').read_text(encoding='utf-8'))
        # Simulate an installed 4.36 client selecting the archived 4.35 version.
        from app_update import write_version
        write_version(self.base, '4.36')
        with patch('update_page.check_update', return_value=(manifest, 'http://test')):
            self.page.select_version()
            self.finish_worker()
        self.assertEqual(self.page.download_button['text'], '下载回退包')
        self.assertEqual(self.page.install_button['text'], '退出并回退')
        self.assertEqual(str(self.page.download_button['state']), 'normal')


class AppUpdateGuardTests(unittest.TestCase):
    def test_active_tasks_prevent_installer_launch(self):
        from liming_maze_assistant import App
        from types import SimpleNamespace
        app = SimpleNamespace(monitor_thread=Mock(is_alive=lambda: True))
        with patch('liming_maze_assistant.launch_installer') as launch:
            with self.assertRaisesRegex(ValueError, '请先停止'):
                App._install_client_update(app, 'unused', True)
            launch.assert_not_called()

    def test_idle_client_launches_installer_then_uses_normal_shutdown(self):
        from liming_maze_assistant import App, APP_DIR
        from types import SimpleNamespace
        app = SimpleNamespace(serial_var=Mock(get=lambda: 'emulator-5554'), on_close=Mock())
        with patch('liming_maze_assistant.launch_installer') as launch:
            App._install_client_update(app, 'stage', False)
        launch.assert_called_once_with(APP_DIR, 'stage', restart=False, serial='emulator-5554')
        app.on_close.assert_called_once()
        self.assertTrue(app._exit_for_update)

    def test_failed_installer_launch_does_not_close_the_client(self):
        from liming_maze_assistant import App
        from types import SimpleNamespace
        app = SimpleNamespace(serial_var=Mock(get=lambda: 'device-a'), on_close=Mock())
        with patch('liming_maze_assistant.launch_installer', side_effect=OSError('test launch failure')):
            with self.assertRaises(OSError):
                App._install_client_update(app, 'stage', True)
        app.on_close.assert_not_called()
        self.assertFalse(getattr(app, '_exit_for_update', False))

    def test_managed_window_close_exits_instead_of_hiding_during_installation(self):
        from liming_maze_assistant import App
        from types import SimpleNamespace
        app = SimpleNamespace(_managed_profile={'id': 'managed'}, withdraw=Mock(), on_close=Mock())
        with patch('liming_maze_assistant.is_update_installing', return_value=True):
            App.on_window_close(app)
        app.withdraw.assert_not_called()
        app.on_close.assert_called_once()
        self.assertTrue(app._exit_for_update)

    def test_exit_settings_are_saved_before_cleanup_can_block_or_fail(self):
        from liming_maze_assistant import App
        from types import SimpleNamespace
        save = Mock()
        def cleanup():
            save.assert_called_once()
            raise RuntimeError('simulated blocked cleanup')
        app = SimpleNamespace(_managed_profile=None, _save_monitor_config=Mock(),
                              save_attr_weights_silent=Mock(), save_profession_rules=Mock(),
                              cfg=SimpleNamespace(save=save), update_page=SimpleNamespace(close=cleanup), log=Mock())
        with patch.object(App, '_start_exit_cleanup_worker'), patch.object(App, '_poll_exit_cleanup'):
            App.on_close(app)
        save.assert_called_once()
        app.log.assert_called_once()
        self.assertIn('继续后台清理', app.log.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
