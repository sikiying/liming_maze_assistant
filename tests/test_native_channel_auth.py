"""Credential acquisition is not success until a fresh game session is verified."""
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from game_servers import GAME_SERVERS, game_server
from labyrinth_certificate import AdbTransportError
from native_channel_auth import PASSWORD_4399, QR_HUAWEI, collect_channel_account
from native_game_session import NativeGameError


UID = 'private-channel-uid'
TOKEN = 'private-access-key'


class ChannelAccountCollectionTests(unittest.TestCase):
    def fixture(self, server_id='cn-xiaomi', **overrides):
        server = game_server(server_id)
        events, order, sessions = [], [], []
        captured = dict(status='success', server_id=server_id, serial='device-1', uid=UID, access_key=TOKEN)
        profile = dict(server_id=server_id, package_name=server.package)

        def read_profile(*args, **kwargs):
            order.append('profile')
            return profile

        def capture(**kwargs):
            order.append('collector')
            kwargs['report']('本次凭据已接收')
            return captured

        def run(args, **kwargs):
            pidof = args[2:4] == ['shell', 'pidof']
            order.append('pidof' if pidof else 'force-stop')
            return SimpleNamespace(returncode=1 if pidof else 0, stdout='', stderr='')

        def factory(profile, **kwargs):
            def login(uid, access_key):
                order.append('login')
                session.logged_in = True
                kwargs['login_progress']('game', 'passed', '游戏登录已确认')
            def close():
                order.append('close-session')
                session.basic_data.clear()
                session.logged_in = False
            session = SimpleNamespace(logged_in=False, viewer_id=12345,
                basic_data={'viewer_id': 12345, 'user_name': '玩家', 'team_level': 120,
                            'access_key': TOKEN, 'extra': {'token': TOKEN}},
                login=Mock(side_effect=login), close=Mock(side_effect=close))
            sessions.append(session)
            return session

        args = dict(adb=Mock(run=Mock(side_effect=run)), serial='device-1', server_id=server_id,
                    cancel=threading.Event(), report=events.append, prepare_proxy=Mock(), stop_proxy=Mock(),
                    game_collector=Mock(side_effect=capture), profile_reader=Mock(side_effect=read_profile),
                    session_factory=Mock(side_effect=factory))
        args.update(overrides)
        return SimpleNamespace(args=args, captured=captured, profile=profile, events=events,
                               order=order, sessions=sessions)

    def test_all_eight_channel_game_imports_verify_independently_before_returning_credentials(self):
        for server in GAME_SERVERS[1:]:
            with self.subTest(server=server.id):
                f = self.fixture(server.id)
                result = collect_channel_account(**f.args)
                self.assertEqual(result, dict(status='success', server_id=server.id,
                    serial='device-1', method='game', uid=UID, access_key=TOKEN,
                    data={'viewer_id': 12345, 'user_name': '玩家', 'team_level': 120}))
                self.assertEqual(f.order, ['profile', 'collector', 'force-stop', 'pidof', 'login', 'close-session'])
                f.sessions[0].login.assert_called_once_with(UID, TOKEN)
                f.sessions[0].close.assert_called_once()
                self.assertEqual(f.captured, {})
                self.assertNotIn(UID, json.dumps(f.events))
                self.assertNotIn(TOKEN, json.dumps(f.events))
                self.assertEqual([call.args[0] for call in f.args['adb'].run.call_args_list], [
                    ['-s', 'device-1', 'shell', 'am', 'force-stop', server.package],
                    ['-s', 'device-1', 'shell', 'pidof', server.package]])

    def test_wrong_channel_device_status_or_empty_credentials_never_start_api_verification(self):
        for field, value in (('server_id', 'cn-vivo'), ('serial', 'different-device'),
                             ('status', 'pending'), ('uid', ''), ('access_key', ''), ('access_key', None)):
            with self.subTest(field=field, value=value):
                f = self.fixture()
                f.captured[field] = value
                with self.assertRaises(NativeGameError):
                    collect_channel_account(**f.args)
                f.args['session_factory'].assert_not_called()
                f.args['adb'].run.assert_not_called()
                self.assertEqual(f.captured, {})

    def test_mismatched_profile_is_rejected_before_game_collection(self):
        f = self.fixture()
        f.profile['package_name'] = game_server('cn-vivo').package
        with self.assertRaisesRegex(NativeGameError, '不一致'):
            collect_channel_account(**f.args)
        f.args['game_collector'].assert_not_called()
        f.args['adb'].run.assert_not_called()

    def test_profile_device_binding_cannot_be_reused_for_another_serial(self):
        f = self.fixture()
        f.profile['device_serial'] = 'other-emulator'
        with self.assertRaisesRegex(NativeGameError, '目标渠道不一致'):
            collect_channel_account(**f.args)
        f.args['game_collector'].assert_not_called()
        f.args['session_factory'].assert_not_called()
        f.args['adb'].run.assert_not_called()

    def test_surviving_process_blocks_api_verification_even_when_force_stop_succeeds(self):
        for method, server in (('game', 'cn-xiaomi'), (QR_HUAWEI, 'cn-huawei')):
            with self.subTest(method=method):
                f = self.fixture(server, method=method)
                f.args['adb'].run.side_effect = None
                f.args['adb'].run.return_value = SimpleNamespace(returncode=0, stdout='1234', stderr='')
                with patch('native_channel_auth.HuaweiQrLogin') as auth:
                    with self.assertRaisesRegex(NativeGameError, '进程尚未确认关闭'):
                        collect_channel_account(**f.args)
                auth.assert_not_called()
                f.args['session_factory'].assert_not_called()
                self.assertEqual(f.args['adb'].run.call_count, 2)

    def test_cold_stop_cancelled_result_never_continues_to_authentication(self):
        for value in (False, None):
            with self.subTest(value=value):
                f = self.fixture()
                with patch('native_channel_auth.ChannelGameLoginAssistant') as factory:
                    factory.return_value.cold_stop.return_value = value
                    self.assertIsNone(collect_channel_account(**f.args))
                f.args['session_factory'].assert_not_called()
                self.assertEqual(f.captured, {})

    def test_expected_platform_account_is_only_a_collector_hint_not_a_game_uid(self):
        f = self.fixture('cn-aligames', expected_platform_account='fixture-platform-user', expected_uid=UID)
        result = collect_channel_account(**f.args)
        self.assertEqual(result['uid'], UID)
        self.assertEqual(f.args['game_collector'].call_args.kwargs['expected_platform_account'], 'fixture-platform-user')
        self.assertNotIn('expected_platform_account', f.args['session_factory'].call_args.kwargs)

    def test_expected_game_uid_mismatch_is_rejected_before_session_login(self):
        f = self.fixture(expected_uid='different-channel-uid')
        with self.assertRaisesRegex(NativeGameError, '指定账号不一致'):
            collect_channel_account(**f.args)
        f.args['session_factory'].assert_not_called()
        self.assertEqual(f.captured, {})

    def test_platform_success_alone_or_bad_player_data_never_returns_success(self):
        for state in ('not_logged_in', 'missing_viewer', 'different_viewer', 'boolean_viewer'):
            with self.subTest(state=state):
                f = self.fixture()
                original_factory = f.args['session_factory'].side_effect
                def factory(profile, **kwargs):
                    session = original_factory(profile, **kwargs)
                    def login(*args):
                        session.logged_in = state != 'not_logged_in'
                        if state == 'missing_viewer':
                            session.basic_data.pop('viewer_id')
                        elif state == 'different_viewer':
                            session.basic_data['viewer_id'] = 999
                        elif state == 'boolean_viewer':
                            session.basic_data['viewer_id'] = True
                    session.login.side_effect = login
                    return session
                f.args['session_factory'].side_effect = factory
                with self.assertRaisesRegex(NativeGameError, '有效玩家资料'):
                    collect_channel_account(**f.args)
                f.sessions[0].close.assert_called_once()
                self.assertEqual(f.captured, {})

    def test_failed_force_stop_prevents_independent_api_login_and_preserves_offline_type(self):
        for offline in (False, True):
            with self.subTest(offline=offline):
                f = self.fixture()
                f.args['adb'].run.side_effect = None
                f.args['adb'].run.return_value = SimpleNamespace(returncode=1, stdout='',
                    stderr='error: device offline' if offline else 'permission denied')
                with self.assertRaises(AdbTransportError if offline else NativeGameError):
                    collect_channel_account(**f.args)
                f.args['session_factory'].assert_not_called()
                self.assertEqual(f.captured, {})

    def test_cancellation_at_collection_and_after_api_login_discards_secret_results(self):
        for stage in ('before', 'collector', 'login'):
            with self.subTest(stage=stage):
                f = self.fixture()
                if stage == 'before':
                    f.args['cancel'].set()
                elif stage == 'collector':
                    def capture(**kwargs):
                        f.args['cancel'].set()
                        return f.captured
                    f.args['game_collector'].side_effect = capture
                else:
                    original = f.args['session_factory'].side_effect
                    def factory(profile, **kwargs):
                        session = original(profile, **kwargs)
                        def login(*args):
                            f.args['cancel'].set()
                            raise NativeGameError('已取消')
                        session.login.side_effect = login
                        return session
                    f.args['session_factory'].side_effect = factory
                self.assertIsNone(collect_channel_account(**f.args))
                if stage == 'before':
                    f.args['profile_reader'].assert_not_called()
                else:
                    self.assertEqual(f.captured, {})
                if stage == 'login':
                    f.sessions[0].close.assert_called_once()

    def test_api_failure_diagnostics_redact_collected_and_platform_secrets(self):
        f = self.fixture(username='private-platform-name', password='private-platform-password')
        original = f.args['session_factory'].side_effect
        def factory(profile, **kwargs):
            session = original(profile, **kwargs)
            def login(*args):
                kwargs['login_progress']('game', 'running', f'uid={UID} access_key={TOKEN}')
                raise NativeGameError(f'{UID} {TOKEN} private-platform-name private-platform-password')
            session.login.side_effect = login
            return session
        f.args['session_factory'].side_effect = factory
        with self.assertRaises(NativeGameError) as caught:
            collect_channel_account(**f.args)
        output = str(caught.exception) + json.dumps(f.events)
        for secret in (UID, TOKEN, 'private-platform-name', 'private-platform-password'):
            self.assertNotIn(secret, output)
        f.sessions[0].close.assert_called_once()

    def auth_factory(self, token, handles, *, complete=True, failing_close=False):
        def create(profile, *, progress, **kwargs):
            def login(*args):
                for stage in ('platform', 'authorization', 'exchange'):
                    if complete or stage != 'exchange':
                        progress(stage, 'passed', '测试夹具已确认')
                return token
            handle = Mock(login=Mock(side_effect=login), close=Mock(
                side_effect=RuntimeError('cleanup failed') if failing_close else None))
            handles.append(handle)
            return handle
        return create

    def test_huawei_qr_runs_platform_authorization_exchange_and_independent_game_validation(self):
        f = self.fixture('cn-huawei', method=QR_HUAWEI, qr_presenter=Mock())
        token = dict(uid=UID, access_key=TOKEN)
        handles = []
        with patch('native_channel_auth.HuaweiQrLogin', side_effect=self.auth_factory(token, handles)) as factory:
            result = collect_channel_account(**f.args)
        f.args['game_collector'].assert_not_called()
        self.assertIs(factory.call_args.kwargs['qr_presenter'], f.args['qr_presenter'])
        handles[0].login.assert_called_once_with()
        handles[0].close.assert_called_once()
        self.assertEqual(token, {})
        self.assertEqual(result['data']['viewer_id'], 12345)
        f.sessions[0].close.assert_called_once()

    def test_huawei_real_adapter_fixture_reaches_uo_before_independent_game_login(self):
        from native_huawei_login import HuaweiQrLogin
        from tests.test_native_huawei_login import PROFILE, ProtocolFixture
        fixture = ProtocolFixture()
        f = self.fixture('cn-huawei', method=QR_HUAWEI, qr_presenter=Mock())
        f.profile.update(PROFILE)
        def factory(profile, **kwargs):
            return HuaweiQrLogin(profile, opener=fixture, **kwargs)
        with patch('native_channel_auth.HuaweiQrLogin', side_effect=factory):
            result = collect_channel_account(**f.args)
        self.assertEqual(result['uid'], '12345')
        self.assertEqual(result['access_key'], 'private-game-access-key')
        f.sessions[0].login.assert_called_once_with('12345', 'private-game-access-key')
        self.assertEqual(len(fixture.requests), 6)
        self.assertNotIn('private-', json.dumps(f.events))
        self.assertEqual(f.args['qr_presenter'].call_args.args, (None, 0))

    def test_huawei_credentials_are_discarded_when_independent_session_rejects_them(self):
        f = self.fixture('cn-huawei', method=QR_HUAWEI)
        token = dict(uid=UID, access_key=TOKEN)
        handles = []
        original = f.args['session_factory'].side_effect
        def factory(profile, **kwargs):
            session = original(profile, **kwargs)
            session.login.side_effect = NativeGameError('独立游戏登录未通过')
            session.close.side_effect = RuntimeError('cleanup failed')
            return session
        f.args['session_factory'].side_effect = factory
        with patch('native_channel_auth.HuaweiQrLogin', side_effect=self.auth_factory(token, handles)):
            with self.assertRaisesRegex(NativeGameError, '独立游戏登录未通过'):
                collect_channel_account(**f.args)
        handles[0].close.assert_called_once()
        f.sessions[0].close.assert_called_once()
        self.assertEqual(token, {})

    def test_game_collector_diagnostics_hide_secret_fields_before_result_is_available(self):
        f = self.fixture()
        def capture(**kwargs):
            kwargs['report']("{'uid': 'unknown-private-user', 'access_key': 'unknown-private-key'}")
            raise RuntimeError('raw vendor failure with unknown-private-key')
        f.args['game_collector'].side_effect = capture
        with self.assertRaises(NativeGameError) as caught:
            collect_channel_account(**f.args)
        output = str(caught.exception) + json.dumps(f.events)
        self.assertNotIn('unknown-private-user', output)
        self.assertNotIn('unknown-private-key', output)

    def test_incomplete_huawei_exchange_is_not_treated_as_acquired_game_credentials(self):
        f = self.fixture('cn-huawei', method=QR_HUAWEI)
        token = dict(uid=UID, access_key=TOKEN)
        handles = []
        with patch('native_channel_auth.HuaweiQrLogin', side_effect=self.auth_factory(token, handles, complete=False)):
            with self.assertRaisesRegex(NativeGameError, '联运转换尚未完成'):
                collect_channel_account(**f.args)
        f.args['session_factory'].assert_not_called()
        handles[0].close.assert_called_once()
        self.assertEqual(token, {})

    def test_existing_4399_adapter_can_collect_but_cannot_skip_independent_verification(self):
        f = self.fixture('cn-4399', method=PASSWORD_4399, username='platform-user', password=' platform-password ')
        token = dict(uid=UID, access_key=TOKEN)
        handles = []
        with patch('native_channel_auth.M4399PasswordLogin', side_effect=self.auth_factory(token, handles, failing_close=True)):
            result = collect_channel_account(**f.args)
        handles[0].login.assert_called_once_with('platform-user', ' platform-password ')
        handles[0].close.assert_called_once()
        f.sessions[0].close.assert_called_once()
        self.assertEqual(result['status'], 'success')
        self.assertEqual(token, {})

    def test_unsupported_or_wrong_channel_methods_do_not_touch_device_or_network(self):
        for server, method in (('cn-xiaomi', 'password'), ('cn-vivo', QR_HUAWEI),
                               ('cn-huawei', PASSWORD_4399), ('cn-bilibili', 'game')):
            with self.subTest(server=server, method=method):
                f = self.fixture(server, method=method)
                with self.assertRaises(ValueError):
                    collect_channel_account(**f.args)
                f.args['profile_reader'].assert_not_called()
                f.args['adb'].run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
