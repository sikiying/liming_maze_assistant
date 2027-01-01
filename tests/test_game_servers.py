import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from game_servers import GAME_SERVERS, configured_game_server, game_server, normalize_credentials, require_installed_client
from labyrinth_protocol import decode_pcr_api_body
from labyrinth_certificate import AdbTransportError
from liming_maze_assistant import App
from native_credentials import _protect, load_credentials, save_credentials
from native_game_session import NativeGameError, NativeGameSession, device_profile


class ChannelProtocolTests(unittest.TestCase):
    def session(self, server_id, *, risk=False, reject=False):
        calls = []
        def transport(url, body, headers):
            path = urlsplit(url).path.strip('/')
            calls.append((url, body, dict(headers)))
            if path == 'source_ini/index':
                data = {'server': ['https://test-uo.bilibiligame.net/']}
            elif path == 'tool/sdk_login':
                data = {'is_risk': risk}
                if reject:
                    data = {'server_error': {'message': 'invalid private-channel-token for private-channel-uid'}}
            elif path == 'check/game_start':
                data = {'now_tutorial': True}
            elif path == 'load/index':
                data = {'user_info': {'viewer_id': 123, 'user_name': 'test'}}
            else:
                data = {}
            return json.dumps({'data': data, 'data_headers': {'result_code': 1}}).encode()
        profile = dict(server_id=server_id, package_name=game_server(server_id).package, android='12',
                       version='11.7.2', brand='test', model='model', android_id='android-device')
        return NativeGameSession(profile, transport=transport), calls

    @patch.dict('os.environ', LIMING_CHANNEL_RES_KEY='fixture-channel-key')
    def test_all_eight_channels_use_uo_gateway_and_skip_bilibili_sdk(self):
        self.assertEqual(len(GAME_SERVERS), 9)
        for server in GAME_SERVERS[1:]:
            with self.subTest(server=server.id):
                session, calls = self.session(server.id)
                session.login(' private-channel-uid ', ' private-channel-token ')
                self.assertTrue(session.logged_in)
                self.assertEqual(calls[0][0], 'https://l1-prod-uo-gs-gzlj.bilibiligame.net/source_ini/index?format=json')
                self.assertFalse(any('/api/client/' in call[0] for call in calls))
                for url, body, headers in calls:
                    self.assertEqual(headers['PLATFORM-ID'], '4')
                    self.assertEqual(headers['RES-KEY'], 'fixture-channel-key')
                    self.assertEqual(headers['APP-VER'], '11.7.2')
                    self.assertEqual(headers['DEVICE-ID'], hashlib.md5(b'private-channel-uid').hexdigest())
                    if url.endswith('tool/sdk_login'):
                        fields = decode_pcr_api_body(body)
                        self.assertEqual((fields['uid'], fields['access_key']), ('private-channel-uid', 'private-channel-token'))
                        self.assertEqual((fields['platform'], fields['channel_id']), ('2', '1'))
                        self.assertNotIn(b'private-channel-token', body)
                before = len(calls)
                session.release_to_game()
                session.reconnect()
                self.assertTrue(session.logged_in)
                self.assertEqual(calls[before][0], calls[0][0])

    def test_channel_risk_requires_game_verification_and_never_bilibili_captcha(self):
        session, calls = self.session('cn-xiaomi', risk=True)
        session.captcha_solver = Mock()
        with self.assertRaisesRegex(NativeGameError, '游戏内完成验证'):
            session.login('private-channel-uid', 'private-channel-token')
        session.captcha_solver.assert_not_called()
        self.assertFalse(session.logged_in)
        self.assertIsNone(session._sdk_session)
        self.assertFalse(any('check/game_start' in c[0] for c in calls))
        self.assertEqual(session.headers, {})

    def test_rejected_channel_login_does_not_expose_or_keep_credentials(self):
        session, _ = self.session('cn-vivo', reject=True)
        with self.assertRaises(NativeGameError) as error:
            session.login('private-channel-uid', 'private-channel-token')
        self.assertNotIn('private-channel-token', str(error.exception))
        self.assertNotIn('private-channel-uid', str(error.exception))
        self.assertIsNone(session._sdk_session)
        self.assertFalse(session.logged_in)

    def test_unknown_server_or_wrong_package_is_rejected(self):
        with self.assertRaises(ValueError):
            NativeGameSession({'server_id': 'unknown'})
        with self.assertRaises(NativeGameError):
            NativeGameSession({'server_id': 'cn-xiaomi', 'package_name': 'com.bilibili.priconne'})

    def test_channel_device_profile_reads_selected_apk_without_bilibili_signature(self):
        for server in GAME_SERVERS[1:]:
            with self.subTest(server=server.id):
                commands = []
                def run(args, **kwargs):
                    command = args[-1]
                    commands.append(command)
                    text = ('versionName=11.7.2\nversionCode=352' if 'dumpsys' in command
                            else 'brand\nmodel\n12\nx86_64\ndevice\n')
                    return SimpleNamespace(returncode=0, stdout=text)
                profile = device_profile(SimpleNamespace(run=run), 'device-1', server.id)
                self.assertIn(server.package, commands[0])
                self.assertEqual(profile['device_serial'], 'device-1')
                self.assertEqual(profile['server_id'], server.id)
                self.assertEqual(profile['apk_sign'], '')
                self.assertFalse(any('unzip' in c or 'pm path' in c for c in commands))

    def test_missing_channel_does_not_fall_back_to_installed_official_game(self):
        adb = SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0, stdout='')))
        with self.assertRaisesRegex(ValueError, '小米'):
            require_installed_client(adb, 'device-1', game_server('cn-xiaomi'))
        self.assertEqual(adb.run.call_args.args[0][-1], 'com.bilibili.priconne.mi')
        with self.assertRaisesRegex(NativeGameError, '小米'):
            device_profile(adb, 'device-1', 'cn-xiaomi')

    def test_offline_package_query_preserves_transport_failure_instead_of_reporting_missing_game(self):
        import subprocess
        offline = SimpleNamespace(returncode=1, stdout='', stderr='error: device offline')
        failures = (offline, RuntimeError('error: device offline'),
                    subprocess.CalledProcessError(1, ['adb', 'shell', 'pm', 'path'],
                                                  stderr=b'error: device offline'))
        for failure in failures:
            with self.subTest(failure=failure):
                adb = Mock()
                if isinstance(failure, Exception):
                    adb.run.side_effect = failure
                else:
                    adb.run.return_value = failure
                with self.assertRaisesRegex(AdbTransportError, 'device offline') as caught:
                    require_installed_client(adb, 'device-1', game_server('cn-xiaomi'))
                self.assertNotIn('未安装', str(caught.exception))
                adb.run.assert_called_once_with(
                    ['-s', 'device-1', 'shell', 'pm', 'path', 'com.bilibili.priconne.mi'], timeout=10)


class ChannelAccountTests(unittest.TestCase):
    def test_old_credentials_keep_official_default_and_new_channels_encrypt(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.dpapi'
            path.write_bytes(_protect(json.dumps({'version': 1, 'accounts': {
                'old': dict(username='user', password=' password with spaces ')}}).encode()))
            save_credentials('mi', ' 12345 ', ' secret-channel-key ', path=path, server_id='cn-xiaomi')
            values = load_credentials(path)
            self.assertEqual(values['old']['password'], ' password with spaces ')
            self.assertEqual(values['old'].get('server_id', 'cn-bilibili'), 'cn-bilibili')
            self.assertEqual(values['mi'], dict(username='12345', password='secret-channel-key', server_id='cn-xiaomi',
                                               login_method='credentials'))
            self.assertNotIn(b'secret-channel-key', path.read_bytes())

    def test_only_channel_token_whitespace_is_trimmed(self):
        self.assertEqual(normalize_credentials('cn-bilibili', ' user ', ' pass '), ('user', ' pass '))
        self.assertEqual(normalize_credentials('cn-xiaomi', ' uid ', ' key '), ('uid', 'key'))
        with self.assertRaises(ValueError):
            normalize_credentials('cn-xiaomi', 'uid', '  ')

    def test_4399_password_and_token_modes_survive_encrypted_storage(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.dpapi'
            save_credentials('password', ' platform-user ', ' platform-password ', path=path,
                             server_id='cn-4399', login_method='password')
            save_credentials('token', ' channel-uid ', ' channel-key ', path=path, server_id='cn-4399')
            values = load_credentials(path)
            self.assertEqual(values['password']['login_method'], 'password')
            self.assertEqual(values['password']['password'], ' platform-password ')
            self.assertEqual(values['password']['username'], 'platform-user')
            self.assertEqual(values['token']['login_method'], 'credentials')
            self.assertEqual(values['token']['password'], 'channel-key')
            self.assertNotIn(b'platform-password', path.read_bytes())
            self.assertNotIn(b'channel-key', path.read_bytes())

    def test_imported_token_cannot_replace_platform_password_with_same_name_and_id(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.dpapi'
            save_credentials('4399', '123', 'platform-password', path=path, server_id='cn-4399', login_method='password')
            with self.assertRaisesRegex(ValueError, '登录方式'):
                save_credentials('4399', '123', 'imported-key', path=path, server_id='cn-4399', require_same_identity=True)
            self.assertEqual(load_credentials(path)['4399']['password'], 'platform-password')

    def test_unimplemented_password_modes_cannot_be_saved_or_normalized(self):
        for server in GAME_SERVERS[1:]:
            if server.id == 'cn-4399':
                continue
            with self.subTest(server=server.id), self.assertRaises(ValueError):
                normalize_credentials(server.id, 'user', 'password', login_method='password')

    def test_old_external_server_choice_does_not_override_native_login(self):
        server = configured_game_server(dict(backend='autopcr', autopcr_server_id='cn-vivo',
                                            native_server_id='cn-xiaomi'))
        self.assertEqual(server.id, 'cn-xiaomi')


class RunHarness(SimpleNamespace):
    _game_server_for_run = App._game_server_for_run
    _opening_backend_label = App._opening_backend_label


class ChannelHandoffTests(unittest.TestCase):
    def app(self, server='cn-xiaomi'):
        return RunHarness(cfg=SimpleNamespace(data={'autopcr': dict(backend='native', native_server_id=server)}),
            adb=SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0, stdout='package:/data/app/base.apk', stderr=''))),
            stop_event=SimpleNamespace(is_set=lambda: False, wait=lambda _: False), _stop_startup_click_spam=Mock(),
            _queue_log_line=Mock(), _queue_operation_status=Mock())

    def test_restart_keeps_selected_channel_when_configuration_changes_in_worker(self):
        app = self.app()
        def thread(*, target, **_kwargs):
            def run():
                app.cfg.data['autopcr']['native_server_id'] = 'cn-bilibili'
                target()
            return SimpleNamespace(start=run)
        with patch('liming_maze_assistant.threading.Thread', side_effect=thread):
            App._request_game_restart_on_monitor_start(app, 'device-1')
        commands = [call.args[0] for call in app.adb.run.call_args_list]
        self.assertEqual(len(commands), 3)
        self.assertTrue(all('com.bilibili.priconne.mi' in command for command in commands))
        self.assertTrue(app._startup_game_restart_done)

    def test_missing_selected_game_prevents_force_stop_and_launch(self):
        app = self.app()
        app.adb.run.return_value.stdout = ''
        with patch('liming_maze_assistant.threading.Thread', side_effect=lambda *, target, **kwargs: SimpleNamespace(start=target)):
            App._request_game_restart_on_monitor_start(app, 'device-1')
        self.assertEqual(app.adb.run.call_count, 1)
        self.assertFalse(app._startup_game_restart_done)
        self.assertIn('小米', app._startup_game_restart_error)

    def test_monitor_and_pending_handoff_keep_frozen_server(self):
        app = self.app('cn-bilibili')
        app.monitor_thread = SimpleNamespace(is_alive=lambda: True)
        app._monitor_game_server_id = 'cn-vivo'
        self.assertEqual(app._game_server_for_run().id, 'cn-vivo')
        app._autopcr_recovery_phase = 'login_navigation'
        app._autopcr_handoff_game_server_id = 'cn-huawei'
        self.assertEqual(app._game_server_for_run().id, 'cn-huawei')

    def test_native_reroll_refuses_session_from_different_device_or_channel(self):
        for actual_server, actual_device in (('cn-xiaomi', 'device-other'), ('cn-bilibili', 'device-1')):
            app = self.app()
            app.cfg.data['autopcr']['account_alias'] = 'account'
            app.serial_var = SimpleNamespace(get=lambda: 'device-1')
            app.log = Mock()
            app.autopcr_page = SimpleNamespace(is_native=True, _busy=False, accounts=['account'],
                client=SimpleNamespace(logged_in=True, alias='account', session=SimpleNamespace(
                    game_server=game_server(actual_server), profile=dict(device_serial=actual_device))))
            with patch('liming_maze_assistant.threading.Thread') as worker:
                self.assertFalse(App._start_autopcr_reroll(app))
            worker.assert_not_called()
            app.adb.run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
