"""Verified channel imports reach explicit encrypted Save without worker Tk access."""
import gc
import io
import os
from pathlib import Path
import threading
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')

import native_login_import_ui as imports
from game_servers import GAME_SERVERS, LOGIN_METHOD_LABELS
from native_huawei_login import METHOD as QR_HUAWEI
from native_opening_page import NativeOpeningPage
from labyrinth_certificate import AdbTransportError


def verified(server='cn-xiaomi'):
    return dict(status='success', server_id=server, serial='device-1', uid='fixture-uid',
                access_key='fixture-private-key', data={'viewer_id': 123, 'user_name': 'fixture'})


class ChannelImportDialogUiTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.finished = threading.Event()
        self.dialogs = []
        self.enterContext(patch('native_login_import_ui.load_credentials', return_value={}))
        self.save = self.enterContext(patch('native_login_import_ui.save_credentials'))

    def tearDown(self):
        self.finished.set()
        for dialog in self.dialogs:
            if dialog.worker is not None and hasattr(dialog.worker, 'join'):
                dialog.worker.join(3)
            if not dialog.closed:
                dialog.cancel()
                if not dialog.closed:
                    self.drain(dialog)
        self.root.update_idletasks()
        self.root.destroy()
        self.dialogs.clear()
        self.root = None
        gc.collect()

    def create(self, server='cn-xiaomi', method='game'):
        dialog = imports.NativeLoginImportDialog(self.root, adb=Mock(), serial='device-1', server_id=server,
            prepare_proxy=Mock(), stop_proxy=Mock(), on_closed=Mock(), on_saved=Mock(), method=method)
        dialog.withdraw()
        self.dialogs.append(dialog)
        return dialog

    def drain(self, dialog):
        dialog.after_cancel(dialog._poll_timer)
        dialog._poll()

    def test_game_import_passes_through_the_verification_broker_and_saves_only_on_click(self):
        dialog = self.create()
        result = verified()
        owner = threading.get_ident()
        workers = []
        def collect(**kwargs):
            workers.append(threading.get_ident())
            kwargs['report']('正在验证游戏资料')
            return result
        with patch('native_channel_auth.collect_channel_account', side_effect=collect) as broker:
            dialog.start()
            dialog.worker.join(2)
        self.drain(dialog)
        self.assertNotEqual(workers, [owner])
        self.assertIs(broker.call_args.kwargs['game_collector'], imports.collect_game_login)
        self.assertEqual(broker.call_args.kwargs['method'], 'game')
        self.assertEqual(broker.call_args.kwargs['server_id'], 'cn-xiaomi')
        self.assertIs(broker.call_args.kwargs['cancel'], dialog.cancel_event)
        self.assertNotIn('fixture-private-key', dialog.status.get())
        self.save.assert_not_called()
        self.assertIs(dialog.captured, result)
        dialog.alias.set('local fixture')
        dialog.save()
        self.save.assert_called_once_with('local fixture', 'fixture-uid', 'fixture-private-key',
            server_id='cn-xiaomi', login_method='credentials', require_same_identity=True)
        self.assertEqual(result, {})
        dialog.on_saved.assert_called_once_with('local fixture')
        dialog.on_closed.assert_called_once()

    def test_only_jiuyou_shows_and_passes_optional_platform_account(self):
        for server in ('cn-aligames', 'cn-xiaomi', 'cn-vivo'):
            with self.subTest(server=server):
                dialog = self.create(server)
                self.assertEqual(dialog.platform_account_entry is not None, server == 'cn-aligames')
                dialog.platform_account_var.set('platform-fixture')
                with patch('native_channel_auth.collect_channel_account', return_value=verified(server)) as broker:
                    dialog.start()
                    dialog.worker.join(2)
                self.drain(dialog)
                self.assertEqual(broker.call_args.kwargs['expected_platform_account'],
                                 'platform-fixture' if server == 'cn-aligames' else '')
                self.assertNotIn('expected_uid', broker.call_args.kwargs)
                dialog.cancel()

    def test_unverified_or_wrong_device_results_are_discarded_without_save(self):
        for fields in ({'status': 'failed'}, {'server_id': 'cn-vivo'}, {'serial': 'device-other'},
                       {'uid': ''}, {'access_key': ''}):
            with self.subTest(fields=fields):
                dialog = self.create()
                result = dict(verified(), **fields)
                with patch('native_channel_auth.collect_channel_account', return_value=result):
                    dialog.start()
                    dialog.worker.join(2)
                self.drain(dialog)
                self.assertIsNone(dialog.captured)
                self.assertEqual(str(dialog.save_btn.cget('state')), 'disabled')
                self.assertEqual(result, {})
                self.save.assert_not_called()
                dialog.cancel()

    def test_huawei_qr_is_displayed_from_the_ui_queue_and_cleared_on_cancellation(self):
        dialog = self.create('cn-huawei', QR_HUAWEI)
        self.assertIn('实验', dialog.title())
        ready = threading.Event()
        image = io.BytesIO()
        Image.new('RGB', (64, 64), 'white').save(image, format='PNG')
        result = verified('cn-huawei')
        def collect(**kwargs):
            kwargs['qr_presenter'](image.getvalue(), time.monotonic() + 180)
            ready.set()
            self.finished.wait(2)
            return result
        with patch('native_channel_auth.collect_channel_account', side_effect=collect) as broker:
            dialog.start()
            self.assertTrue(ready.wait(1))
            self.drain(dialog)
            self.assertIsNotNone(dialog._qr_window)
            self.assertIsNotNone(dialog._qr_photo)
            self.assertEqual(broker.call_args.kwargs['method'], QR_HUAWEI)
            dialog.cancel()
            self.assertIsNone(dialog._qr_window)
            self.assertIsNone(dialog._qr_photo)
            self.assertIsNone(dialog._qr_timer)
            self.assertFalse(dialog.closed)
            self.finished.set()
            dialog.worker.join(2)
        self.drain(dialog)
        self.assertTrue(dialog.closed)
        self.assertEqual(result, {})
        self.save.assert_not_called()
        dialog.on_saved.assert_not_called()

    def test_unknown_worker_errors_do_not_display_raw_credentials(self):
        dialog = self.create()
        with patch('native_channel_auth.collect_channel_account', side_effect=RuntimeError('fixture-private-key')):
            dialog.start()
            dialog.worker.join(2)
        self.drain(dialog)
        self.assertNotIn('fixture-private-key', dialog.status.get())
        self.assertIsNone(dialog.captured)
        self.save.assert_not_called()

    def test_offline_failure_has_a_specific_safe_status_and_does_not_enable_save(self):
        dialog = self.create()
        with patch('native_channel_auth.collect_channel_account', side_effect=AdbTransportError('error: device offline')):
            dialog.start()
            dialog.worker.join(2)
        self.drain(dialog)
        self.assertIn('连接已中断', dialog.status.get())
        self.assertEqual(str(dialog.save_btn.cget('state')), 'disabled')
        self.assertIsNone(dialog.captured)
        self.save.assert_not_called()

    def test_cancel_clears_captured_and_queued_credentials(self):
        dialog = self.create()
        captured, queued = verified(), verified()
        dialog.captured = captured
        dialog.events.put(('done', queued))
        dialog.cancel()
        self.assertEqual(captured, {})
        self.assertEqual(queued, {})
        self.assertTrue(dialog.events.empty())
        self.save.assert_not_called()

    def test_cancel_holds_device_reservation_until_the_import_worker_has_exited(self):
        dialog = self.create()
        result = verified()
        dialog.worker = SimpleNamespace(is_alive=lambda: True)
        dialog.cancel()
        dialog.events.put(('done', result))
        self.drain(dialog)
        dialog.on_closed.assert_not_called()
        self.assertFalse(dialog.closed)
        dialog.worker = SimpleNamespace(is_alive=lambda: False)
        self.drain(dialog)
        dialog.on_closed.assert_called_once()
        self.assertEqual(result, {})


class NativeOpeningChannelButtonsTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.callback, self.allowed = Mock(), Mock(return_value=True)
        self.enterContext(patch('native_opening_page.load_credentials', return_value={}))
        self.enterContext(patch('native_opening_page.AccountTicketStore'))
        self.page = NativeOpeningPage(self.root, device_provider=lambda: (Mock(), 'device-1'),
            on_run=Mock(), can_login=self.allowed, on_import_login=self.callback)

    def tearDown(self):
        self.page.destroy()
        self.root.update_idletasks()
        self.root.destroy()
        self.page = self.root = None
        gc.collect()

    def test_huawei_scan_import_is_experimental_and_separate_from_saved_token_login(self):
        self.page._set_server('cn-huawei')
        self.assertEqual(str(self.page.import_huawei_qr_btn.cget('state')), 'normal')
        self.assertIn('实验', self.page.import_huawei_qr_btn.cget('text'))
        self.assertEqual(self.page.selected_login_method, 'credentials')
        self.page.import_huawei_qr_btn.invoke()
        self.callback.assert_called_once_with(self.page, method=QR_HUAWEI)
        self.page._set_server('cn-xiaomi')
        self.assertEqual(self.page.import_huawei_qr_btn.winfo_manager(), '')

    def test_game_import_is_available_for_all_channels_without_exposing_unimplemented_password_modes(self):
        for server in GAME_SERVERS[1:]:
            with self.subTest(server=server.id):
                self.callback.reset_mock()
                self.page._set_server(server.id)
                self.page.import_game_login()
                self.callback.assert_called_once_with(self.page, method='game')
                if server.id != 'cn-4399':
                    self.assertNotIn(LOGIN_METHOD_LABELS['password'], self.page.login_method_options)

    def test_import_buttons_respect_busy_state_and_disallow_huawei_qr_for_other_channels(self):
        self.page._set_server('cn-huawei')
        self.page._set_busy(True)
        self.page.import_game_login(method=QR_HUAWEI)
        self.callback.assert_not_called()
        self.assertEqual(str(self.page.import_huawei_qr_btn.cget('state')), 'disabled')
        self.page._set_busy(False)
        self.page._set_server('cn-xiaomi')
        self.page.import_game_login(method=QR_HUAWEI)
        self.callback.assert_not_called()
        self.assertIn('不支持', self.page.status_var.get())


if __name__ == '__main__':
    unittest.main()
