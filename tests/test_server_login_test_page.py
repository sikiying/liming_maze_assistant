import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock

from game_servers import GAME_SERVERS
from server_login_test import METHOD_LABELS, PASSWORD_4399, QR_HUAWEI
from server_login_test_page import ServerLoginTestPage


class LoginTestPageTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.acquire, self.release = Mock(), Mock()
        self.finished = threading.Event()
        self.started = threading.Event()
        self.calls = []
        def runner(**kwargs):
            self.calls.append(kwargs)
            self.started.set()
            self.finished.wait(2)
            return dict(server_id=kwargs['server_id'], method=kwargs['method'], success=True,
                        stages={}, data={'viewer_id': 123, 'user_name': '模拟测试玩家'}, message='模拟成功')
        self.page = ServerLoginTestPage(self.root, device_provider=lambda: (Mock(), 'device-1'),
            serial_var=tk.StringVar(master=self.root, value='device-1'), acquire=self.acquire,
            release=self.release, prepare_proxy=Mock(), stop_proxy=Mock(), runner=runner)
        self.page.pack(fill='both', expand=True)
        self.root.update()

    def tearDown(self):
        self.finished.set()
        if self.page.worker:
            self.page.worker.join(3)
        self.page.close()
        self.root.update_idletasks()
        self.root.destroy()
        # Dispose Tk cycles on their owner thread before later threaded suites.
        self.calls.clear()
        self.page = self.root = None
        import gc
        gc.collect()

    def drain(self):
        self.page.after_cancel(self.page._poll_timer)
        self.page._poll()

    def choose(self, server_id):
        self.page.server_tree.selection_set(server_id)
        self.page._select_server()

    def start_official(self):
        self.page.username_var.set('test-user')
        self.page.password_var.set('test-secret')
        self.page.start()
        self.assertTrue(self.started.wait(1))

    def test_every_server_is_visible_and_secrets_clear_on_server_or_method_change(self):
        self.assertEqual(len(self.page.server_tree.get_children()), 9)
        for server in GAME_SERVERS:
            self.assertEqual(self.page.server_tree.set(server.id, 'result'), '未测试')
        self.page.username_var.set('test-user')
        self.page.password_var.set('test-secret')
        self.choose('cn-xiaomi')
        self.assertEqual(self.page.password_var.get(), '')
        self.assertEqual(self.page.username_var.get(), '')
        self.assertEqual(self.page.method, 'game')
        self.assertEqual(str(self.page.password_entry['state']), 'disabled')
        self.assertNotIn(METHOD_LABELS['password'], self.page.method_combo['values'])
        self.page.method_var.set(METHOD_LABELS['credentials'])
        self.page._change_method()
        self.assertEqual(self.page.password_label['text'], 'access_key：')

    def test_running_test_locks_selection_and_holds_reservation_until_cleanup(self):
        self.start_official()
        self.assertTrue(self.page.busy)
        self.assertEqual(self.page.password_var.get(), '')
        self.assertEqual(self.page.username_var.get(), '')
        self.choose('cn-vivo')
        self.assertEqual(self.page.selected_id, 'cn-bilibili')
        self.page.cancel()
        self.assertTrue(self.page.cancel_event.is_set())
        self.release.assert_not_called()
        self.assertTrue(self.page.busy)
        self.finished.set()
        self.page.worker.join(2)
        self.drain()
        self.release.assert_called_once()
        self.assertFalse(self.page.busy)
        self.assertFalse(self.page.results['cn-bilibili']['success'])
        self.assertEqual(self.page.results['cn-bilibili']['data'], {})

    def test_retry_removes_prior_success_before_any_new_response(self):
        self.finished.set()
        self.start_official()
        self.page.worker.join(2)
        self.drain()
        self.assertTrue(self.page.results['cn-bilibili']['success'])
        self.finished.clear()
        self.started.clear()
        self.start_official()
        self.assertEqual(self.page.results['cn-bilibili']['data'], {})
        self.assertNotIn('success', self.page.results['cn-bilibili'])
        self.assertNotIn('模拟测试玩家', self.page.detail_text.get('1.0', 'end'))

    def test_missing_credentials_or_busy_app_does_not_spawn_worker(self):
        self.page.start()
        self.acquire.assert_not_called()
        self.assertIsNone(self.page.worker)
        self.page.username_var.set('test-user')
        self.page.password_var.set('test-secret')
        self.acquire.side_effect = ValueError('请先停止其他任务')
        self.page.start()
        self.assertIsNone(self.page.worker)
        self.assertIn('停止其他任务', self.page.status_var.get())
        self.release.assert_not_called()

    def test_close_requests_cancellation_and_erases_inputs(self):
        self.start_official()
        self.page.close()
        self.assertTrue(self.page.cancel_event.is_set())
        self.assertEqual(self.page.password_var.get(), '')
        self.assertTrue(self.page.closed)

    def test_4399_password_starts_without_manual_agreement_confirmation(self):
        self.choose('cn-4399')
        self.assertIn(METHOD_LABELS[PASSWORD_4399], self.page.method_combo['values'])
        self.page.method_var.set(METHOD_LABELS[PASSWORD_4399])
        self.page._change_method()
        self.assertEqual(self.page.username_label['text'], '4399 账号：')
        self.assertEqual(self.page.password_label['text'], '4399 密码：')
        self.assertEqual(str(self.page.password_entry['state']), 'normal')
        self.page.username_var.set('test-platform-account')
        self.page.password_var.set('test-platform-password')
        self.page.start()
        self.assertTrue(self.started.wait(1))
        self.assertEqual(self.calls[0]['method'], PASSWORD_4399)
        self.assertEqual(self.calls[0]['password'], 'test-platform-password')
        self.assertEqual(self.page.password_var.get(), '')
        self.assertEqual(self.page.server_tree.set('cn-4399', 'password'), '用户实测通过')

    def test_switching_mode_clears_platform_password(self):
        self.choose('cn-4399')
        self.page.method_var.set(METHOD_LABELS[PASSWORD_4399])
        self.page._change_method()
        self.page.password_var.set('secret')
        self.page.method_var.set(METHOD_LABELS['credentials'])
        self.page._change_method()
        self.assertEqual(self.page.password_var.get(), '')
        self.assertEqual(self.page.password_label['text'], 'access_key：')

    def test_cancel_dismisses_manual_captcha_and_unblocks_worker(self):
        import io
        from PIL import Image
        data = io.BytesIO()
        Image.new('RGB', (80, 30)).save(data, format='PNG')
        request = dict(image=data.getvalue(), answer=None, done=threading.Event())
        self.page._show_captcha(request)
        self.assertIsNotNone(self.page._captcha_window)
        self.page.busy = True
        self.page.cancel()
        self.assertTrue(request['done'].is_set())
        self.assertIsNone(request['answer'])
        self.assertIsNone(self.page._captcha_window)

    def test_huawei_starts_with_qr_without_password_and_shows_separate_stages(self):
        self.choose('cn-huawei')
        self.assertEqual(self.page.method, QR_HUAWEI)
        self.assertEqual(str(self.page.password_entry['state']), 'disabled')
        self.page.start()
        self.assertTrue(self.started.wait(1))
        self.assertEqual(self.calls[0]['username'], '')
        self.assertEqual(self.calls[0]['password'], '')
        self.assertTrue(callable(self.calls[0]['qr_presenter']))
        text = self.page.detail_text.get('1.0', 'end')
        for stage in ('华为扫码认证', '华为游戏授权', '联运凭据转换', '基础资料'):
            self.assertIn(stage, text)
        self.assertNotIn('4399 密码认证', text)
        self.assertEqual(self.page.server_tree.set('cn-huawei', 'password'), '未证实')

    def test_qr_shown_through_ui_queue_and_erased_on_cancel(self):
        from native_huawei_login import qr_png
        self.choose('cn-huawei')
        self.page.start()
        self.assertTrue(self.started.wait(1))
        self.calls[0]['qr_presenter'](qr_png('https://id1.cloud.huawei.com/qrcode/login.jsp?x=fixture'), time.monotonic()+180)
        self.drain()
        self.assertIsNotNone(self.page._qr_window)
        self.assertIsNotNone(self.page._qr_photo)
        self.assertNotIn('fixture', self.page.detail_text.get('1.0', 'end'))
        self.page.cancel()
        self.assertIsNone(self.page._qr_window)
        self.assertIsNone(self.page._qr_photo)
        self.assertIsNone(self.page._qr_timer)


if __name__ == '__main__':
    unittest.main()
