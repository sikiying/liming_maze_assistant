"""Root integration keeps channel imports bound to one reserved device."""
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from game_servers import GAME_SERVERS, game_server
from liming_maze_assistant import App
from native_game_session import NativeGameError
from native_huawei_login import METHOD as QR_HUAWEI
from native_opening_page import NativeOpeningPage


class ChannelImportRootIntegrationTests(unittest.TestCase):
    def model(self, server='cn-xiaomi'):
        order = []
        old_session = SimpleNamespace(close=Mock(side_effect=lambda: order.append('close-old-session')))
        page = SimpleNamespace(_busy=False, can_login=lambda: True, selected_server=game_server(server),
            client=SimpleNamespace(session=old_session), refresh_btn=Mock(), status_var=Mock(),
            _notify_sync_listeners=Mock(), reload_local_accounts=Mock(), alias_var=Mock(),
            _account_selected=Mock())
        page._login_fields_changed = MethodType(NativeOpeningPage._login_fields_changed, page)
        app = SimpleNamespace(serial_var=SimpleNamespace(get=lambda: 'device-a'), adb=Mock(),
            _device_session_lease=None, _labyrinth_proxy_serial='', _labyrinth_proxy=None,
            monitor_thread=None, _labyrinth_proxy_lock=threading.RLock(), stop_event=threading.Event(),
            _prepare_login_import_proxy=Mock(), _stop_labyrinth_proxy_locked=Mock())
        app._reserve_login_device = MethodType(App._reserve_login_device, app)
        app._stop_labyrinth_proxy = MethodType(App._stop_labyrinth_proxy, app)
        lease = SimpleNamespace(serial='device-a', close=Mock())
        def reserve(_serial):
            order.append('reserve-device')
            return lease
        dialog = Mock()
        def create(*_args, **_kwargs):
            order.append('create-dialog')
            return dialog
        return app, page, lease, reserve, dialog, create, order, old_session

    def test_game_and_huawei_qr_close_the_old_session_before_reserving_and_opening(self):
        for server, method in (('cn-xiaomi', 'game'), ('cn-huawei', QR_HUAWEI)):
            with self.subTest(server=server, method=method):
                app, page, lease, reserve, dialog, create, order, old_session = self.model(server)
                with patch('liming_maze_assistant.DeviceSessionLease', side_effect=reserve) as reservation, \
                     patch('liming_maze_assistant.NativeLoginImportDialog', side_effect=create) as factory:
                    App._open_native_login_import(app, page, method=method)
                self.assertEqual(order, ['close-old-session', 'reserve-device', 'create-dialog'])
                old_session.close.assert_called_once()
                self.assertIsNone(page.client)
                reservation.assert_called_once_with('device-a')
                self.assertIs(app._native_login_import, dialog)
                self.assertIs(app._device_session_lease, lease)
                lease.close.assert_not_called()
                self.assertEqual(factory.call_args.kwargs['method'], method)
                self.assertEqual(factory.call_args.kwargs['server_id'], server)
                factory.call_args.kwargs['on_closed']()
                self.assertIsNone(app._native_login_import)
                self.assertIsNone(app._device_session_lease)
                lease.close.assert_called_once()

    def test_non_huawei_qr_and_unimplemented_methods_do_not_touch_the_existing_session(self):
        for server, method in (('cn-xiaomi', QR_HUAWEI), ('cn-huawei', 'password'), ('cn-bilibili', 'game')):
            with self.subTest(server=server, method=method):
                app, page, *_rest = self.model(server)
                with patch('liming_maze_assistant.DeviceSessionLease') as reserve, \
                     patch('liming_maze_assistant.NativeLoginImportDialog') as dialog:
                    App._open_native_login_import(app, page, method=method)
                reserve.assert_not_called()
                dialog.assert_not_called()
                page.client.session.close.assert_not_called()

    def test_an_existing_dialog_is_only_lifted_without_new_reservations(self):
        app, page, *_rest = self.model()
        current = app._native_login_import = Mock()
        with patch('liming_maze_assistant.DeviceSessionLease') as reserve, \
             patch('liming_maze_assistant.NativeLoginImportDialog') as dialog:
            App._open_native_login_import(app, page, method='game')
        current.lift.assert_called_once()
        reserve.assert_not_called()
        dialog.assert_not_called()
        page.client.session.close.assert_not_called()

    def test_dialog_creation_failure_releases_its_reservation(self):
        app, page, lease, reserve, *_rest = self.model()
        with patch('liming_maze_assistant.DeviceSessionLease', side_effect=reserve), \
             patch('liming_maze_assistant.NativeLoginImportDialog', side_effect=RuntimeError('fixture failure')):
            with self.assertRaisesRegex(RuntimeError, 'fixture failure'):
                App._open_native_login_import(app, page)
        self.assertIsNone(app._native_login_import)
        self.assertIsNone(app._device_session_lease)
        lease.close.assert_called_once()

    def test_dialog_close_does_not_release_a_replacement_lease_or_another_running_owner(self):
        for owner in ('replacement-lease', 'proxy', 'monitor'):
            with self.subTest(owner=owner):
                app, page, lease, reserve, *_rest = self.model()
                with patch('liming_maze_assistant.DeviceSessionLease', side_effect=reserve), \
                     patch('liming_maze_assistant.NativeLoginImportDialog') as dialog:
                    App._open_native_login_import(app, page)
                if owner == 'replacement-lease':
                    app._device_session_lease = SimpleNamespace(close=Mock())
                elif owner == 'proxy':
                    app._labyrinth_proxy = object()
                else:
                    app.monitor_thread = SimpleNamespace(is_alive=lambda: True)
                dialog.call_args.kwargs['on_closed']()
                lease.close.assert_not_called()
                self.assertIsNone(app._native_login_import)
                self.assertIsNotNone(app._device_session_lease)

    def test_proxy_shutdown_retains_the_import_reservation_until_the_dialog_is_gone(self):
        app, _page, lease, *_rest = self.model()
        app._native_login_import = object()
        app._device_session_lease = lease
        app.stop_event.set()
        App._stop_labyrinth_proxy(app)
        app._stop_labyrinth_proxy_locked.assert_called_once()
        lease.close.assert_not_called()
        self.assertIs(app._device_session_lease, lease)
        app._native_login_import = None
        App._stop_labyrinth_proxy(app)
        lease.close.assert_called_once()
        self.assertIsNone(app._device_session_lease)

    def test_qr_import_without_a_proxy_still_blocks_switching_the_bound_device(self):
        serial_var = Mock()
        serial_var.get.return_value = 'device-b'
        app = SimpleNamespace(serial_var=serial_var,
            cfg=SimpleNamespace(device_serial='device-a', bind_device=Mock()),
            autopcr_page=SimpleNamespace(_busy=False), _auto_login_pending=None,
            _native_login_import=object(), _labyrinth_proxy_serial='', log=Mock())
        App._on_device_selected(app)
        serial_var.set.assert_called_once_with('device-a')
        app.cfg.bind_device.assert_not_called()
        self.assertFalse(app._device_selection_busy)
        self.assertIn('保留设备绑定', app.log.call_args.args[0])


class NativeOpeningLoginWorkerIntegrationTests(unittest.TestCase):
    def model(self, server):
        value = lambda text: SimpleNamespace(get=lambda: text)
        return SimpleNamespace(_busy=False, can_login=lambda: True,
            selected_server=game_server(server), selected_login_method='password' if server == 'cn-bilibili' else 'credentials',
            username_var=value('fixture-user'), game_password_var=value('fixture-key'), alias_var=value('fixture-alias'),
            _login_cancel=threading.Event(), _last_login_error='', auto_login_var=value(False),
            device_provider=lambda: (Mock(), 'device-a'), reserve_device=Mock(),
            _login_fields_changed=Mock(), ticket_store=Mock(), _image_captcha=SimpleNamespace(request=Mock()),
            after=Mock(), _write_log=Mock(), _operation_error=Mock(), _worker=Mock(), status_var=Mock())

    def worker(self, page):
        NativeOpeningPage.login(page)
        page._worker.assert_called_once()
        return page._worker.call_args.args[0]

    def test_every_channel_is_cold_stopped_before_constructing_or_logging_in_the_game_session(self):
        for server in GAME_SERVERS[1:]:
            with self.subTest(server=server.id):
                page, order = self.model(server.id), []
                session = Mock()
                session.login.side_effect = lambda *_: order.append('game-login')
                client = Mock()
                def build_session(*_args, **_kwargs):
                    order.append('create-session')
                    return session
                with patch('native_opening_page.load_credentials', return_value={}), \
                     patch('native_opening_page.save_credentials') as save, \
                     patch('native_opening_page.device_profile', return_value={'server_id': server.id}), \
                     patch('native_opening_page.ChannelGameLoginAssistant') as helper, \
                     patch('native_opening_page.NativeGameSession', side_effect=build_session), \
                     patch('native_opening_page.NativeOpeningClient', return_value=client):
                    helper.return_value.cold_stop.side_effect = lambda: order.append('cold-stop') or True
                    result = self.worker(page)()
                self.assertEqual(order, ['cold-stop', 'create-session', 'game-login'])
                self.assertIs(result[0], client)
                helper.return_value.cold_stop.assert_called_once()
                session.login.assert_called_once_with('fixture-user', 'fixture-key')
                save.assert_called_once()

    def test_official_bilibili_login_does_not_run_channel_game_stop(self):
        page = self.model('cn-bilibili')
        session = Mock()
        with patch('native_opening_page.load_credentials', return_value={}), \
             patch('native_opening_page.save_credentials'), \
             patch('native_opening_page.device_profile', return_value={'server_id': 'cn-bilibili'}), \
             patch('native_opening_page.ChannelGameLoginAssistant') as helper, \
             patch('native_opening_page.NativeGameSession', return_value=session), \
             patch('native_opening_page.NativeOpeningClient'):
            self.worker(page)()
        helper.assert_not_called()
        session.login.assert_called_once_with('fixture-user', 'fixture-key')
        session.login_authorization.assert_not_called()

    def test_cancelled_or_failed_cold_stop_never_creates_a_session_or_saves_credentials(self):
        for outcome in ('cancelled', 'failed'):
            with self.subTest(outcome=outcome):
                page = self.model('cn-xiaomi')
                with patch('native_opening_page.load_credentials', return_value={}), \
                     patch('native_opening_page.save_credentials') as save, \
                     patch('native_opening_page.device_profile', return_value={'server_id': 'cn-xiaomi'}), \
                     patch('native_opening_page.ChannelGameLoginAssistant') as helper, \
                     patch('native_opening_page.NativeGameSession') as session:
                    if outcome == 'cancelled':
                        def cancel():
                            page._login_cancel.set()
                            return False
                        helper.return_value.cold_stop.side_effect = cancel
                    else:
                        helper.return_value.cold_stop.side_effect = NativeGameError('fixture stop failure')
                    with self.assertRaises(NativeGameError):
                        self.worker(page)()
                session.assert_not_called()
                save.assert_not_called()


if __name__ == '__main__':
    unittest.main()
