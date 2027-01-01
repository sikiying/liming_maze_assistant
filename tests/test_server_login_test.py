import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from Crypto.PublicKey import RSA

from game_servers import GAME_SERVERS, game_server
from native_game_session import NativeGameSession, NativeNetworkError, basic_player_data
from server_login_test import CHANNEL_FINDINGS, PASSWORD_4399, QR_HUAWEI, available_methods, run_login_test


USER = 'private-login-name'
SECRET = 'private-login-secret'
LOAD = {'user_info': {'viewer_id': 12345, 'user_name': '测试玩家', 'team_level': 120, 'user_stamina': 83},
        'user_jewel': {'jewel': 12, 'free_jewel': 340},
        'user_gold': {'gold_id_pay': 0, 'gold_id_free': 700},
        'access_key': 'must-never-be-displayed', 'user_equip': [{'id': 1}]}


class LoginVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rsa = RSA.generate(1024).publickey().export_key().decode()

    def run_case(self, server_id='cn-xiaomi', method=None, responses=None, cancel=None,
                 collector=None, transport_hook=None, captcha_solver=None, channel_auth_factory=None,
                 huawei_auth_factory=None):
        calls, sessions, events = [], [], []
        server = game_server(server_id)
        profile = dict(server_id=server.id, package_name=server.package, version='11.7.2',
                       version_code='352', apk_sign='public-digest', android_id='device',
                       android='12', brand='test', model='emulator', abis='x86_64')
        responses = responses or {}
        def transport(url, body, headers):
            path = urlsplit(url).path.strip('/')
            calls.append(path)
            if transport_hook:
                transport_hook(path)
            if path in responses:
                value = responses[path]
                if callable(value):
                    value = value()
                if isinstance(value, Exception):
                    raise value
            elif path == 'api/client/rsa':
                value = {'code': 0, 'hash': 'salt', 'rsa_key': self.rsa}
            elif path == 'api/client/login':
                value = {'code': 0, 'uid': 'private-sdk-uid', 'access_key': 'private-sdk-token'}
            elif path == 'source_ini/index':
                value = {'server': ['https://test.bilibiligame.net/']}
            elif path == 'check/game_start':
                value = {'now_tutorial': True}
            elif path == 'load/index':
                value = LOAD
            else:
                value = {}
            return json.dumps(value if path.startswith('api/client/') else
                              {'data_headers': {'result_code': 1}, 'data': value}).encode()
        def factory(profile, **kwargs):
            session = NativeGameSession(profile, transport=transport, **kwargs)
            sessions.append(session)
            return session
        kwargs = dict(server_id=server_id, method=method or ('credentials' if server.channel else 'password'),
                      adb=Mock(run=Mock(return_value=SimpleNamespace(returncode=0))), serial='device-1', username=USER, password=SECRET,
                      cancel=cancel or threading.Event(), report=events.append,
                      profile_reader=Mock(return_value=profile), session_factory=factory,
                      prepare_proxy=Mock(), stop_proxy=Mock(), captcha_solver=captcha_solver)
        if collector is not None:
            kwargs['collector'] = collector
        if channel_auth_factory is not None:
            kwargs['channel_auth_factory'] = channel_auth_factory
        if huawei_auth_factory is not None:
            kwargs['huawei_auth_factory'] = huawei_auth_factory
        result = run_login_test(**kwargs)
        for session in sessions:
            self.assertFalse(session.logged_in)
            self.assertIsNone(session._sdk_session)
            self.assertEqual(session.basic_data, {})
            self.assertEqual(session.headers, {})
            self.assertEqual(session._redactions, [])
        return result, calls, events

    def test_all_servers_require_game_login_and_real_load_data(self):
        for server in GAME_SERVERS:
            with self.subTest(server=server.id):
                result, calls, events = self.run_case(server.id)
                self.assertTrue(result['success'])
                self.assertEqual(result['data'], dict(viewer_id=12345, user_name='测试玩家', team_level=120,
                                                    user_stamina=83, jewel=12, free_jewel=340, mana=700))
                self.assertEqual(calls[-5:], ['source_ini/index', 'source_ini/get_maintenance_status',
                                             'tool/sdk_login', 'check/game_start', 'load/index'])
                self.assertEqual(len(calls), 5 if server.channel else 7)
                self.assertEqual(result['stages']['credentials']['status'], 'provided' if server.channel else 'passed')
                self.assertEqual(result['stages']['game']['status'], 'passed')
                self.assertEqual(result['stages']['data']['status'], 'passed')
                output = json.dumps([result, events])
                for secret in (USER, SECRET, 'private-sdk-token', 'must-never-be-displayed'):
                    self.assertNotIn(secret, output)

    def test_unsupported_channel_password_never_attempts_network(self):
        profile_reader = Mock()
        for server in GAME_SERVERS[1:]:
            self.assertNotIn('password', available_methods(server.id))
            with self.assertRaisesRegex(ValueError, '密码'):
                run_login_test(server_id=server.id, method='password', adb=Mock(), serial='test',
                               cancel=threading.Event(), profile_reader=profile_reader)
        profile_reader.assert_not_called()
        self.assertEqual(set(CHANNEL_FINDINGS), {server.id for server in GAME_SERVERS})

    def test_4399_password_verification_still_requires_real_game_load(self):
        for bad_load in (False, True):
            handles, tokens = [], []
            def factory(profile, *, progress, **kwargs):
                def login(username, password):
                    self.assertEqual((username, password), (USER, SECRET))
                    progress('platform', 'passed', '平台认证通过（测试夹具）')
                    progress('exchange', 'passed', '凭据转换通过（测试夹具）')
                    token = dict(uid='123456', access_key='fixture-private-token')
                    tokens.append(token)
                    return token
                client = Mock(login=Mock(side_effect=login))
                handles.append(client)
                return client
            collector = Mock(side_effect=AssertionError('password must not import game credentials'))
            result, calls, events = self.run_case('cn-4399', PASSWORD_4399, collector=collector,
                channel_auth_factory=factory, responses={'load/index': {}} if bad_load else None)
            self.assertEqual(result['success'], not bad_load)
            self.assertEqual(result['stages']['platform']['status'], 'passed')
            self.assertEqual(result['stages']['exchange']['status'], 'passed')
            self.assertEqual(result['stages']['credentials']['status'], 'passed')
            self.assertEqual(result['stages']['data']['status'], 'failed' if bad_load else 'passed')
            self.assertEqual(calls[-1], 'load/index')
            collector.assert_not_called()
            handles[0].close.assert_called_once()
            self.assertEqual(tokens, [{}])
            self.assertNotIn('fixture-private-token', json.dumps([result, events]))

    def test_4399_password_stage_failure_never_attempts_game_requests(self):
        from native_game_session import NativeGameError
        for failed_stage in ('platform', 'exchange'):
            def factory(profile, *, progress, **kwargs):
                def login(*args):
                    if failed_stage == 'exchange':
                        progress('platform', 'passed', '平台认证通过（测试夹具）')
                    progress(failed_stage, 'running', '测试阶段')
                    raise NativeGameError('认证未通过')
                return Mock(login=Mock(side_effect=login))
            result, calls, _ = self.run_case('cn-4399', PASSWORD_4399, channel_auth_factory=factory)
            self.assertFalse(result['success'])
            self.assertEqual(calls, [])
            self.assertEqual(result['stages'][failed_stage]['status'], 'failed')
            self.assertEqual(result['data'], {})

    def test_experimental_password_is_only_exposed_for_4399(self):
        for server in GAME_SERVERS:
            self.assertEqual(PASSWORD_4399 in available_methods(server.id), server.id == 'cn-4399')

    def test_huawei_scan_requires_authorization_uo_and_real_game_data(self):
        from native_huawei_login import HuaweiQrLogin
        from tests.test_native_huawei_login import ProtocolFixture
        for scenario in ('success', 'missing_data', 'no_signature', 'uo_rejected'):
            overrides = {'/gameservice/api/gbClientApi': {}} if scenario == 'no_signature' else (
                         {'/api/client/bind.session': {'code': -1}} if scenario == 'uo_rejected' else {})
            fixture = ProtocolFixture(overrides)
            collector = Mock(side_effect=AssertionError('must not reuse game-login credentials'))
            def factory(profile, **kwargs):
                kwargs['qr_presenter'] = Mock()
                return HuaweiQrLogin(profile, opener=fixture, **kwargs)
            result, calls, events = self.run_case('cn-huawei', QR_HUAWEI, huawei_auth_factory=factory,
                collector=collector, responses={'load/index': {}} if scenario == 'missing_data' else None)
            self.assertEqual(result['success'], scenario == 'success')
            self.assertEqual(result['stages']['platform']['status'], 'passed')
            if scenario in ('no_signature', 'uo_rejected'):
                self.assertEqual(calls, [])
                stage = 'authorization' if scenario == 'no_signature' else 'exchange'
                self.assertEqual(result['stages'][stage]['status'], 'failed')
            else:
                self.assertEqual(calls[-1], 'load/index')
                self.assertEqual(result['stages']['data']['status'], 'passed' if scenario == 'success' else 'failed')
            collector.assert_not_called()
            self.assertNotIn('private-', json.dumps([result, events]))

    def test_huawei_qr_method_only_available_on_matching_channel(self):
        for server in GAME_SERVERS:
            self.assertEqual(QR_HUAWEI in available_methods(server.id), server.id == 'cn-huawei')

    def test_sdk_success_alone_never_counts_as_verified(self):
        for override in ({}, {'user_info': {}}, {'user_info': {'viewer_id': -1}},
                         {'user_info': {'viewer_id': True}}, {'server_error': {'message': 'load failed'}}):
            with self.subTest(override=override):
                result, calls, _ = self.run_case('cn-bilibili', responses={'load/index': override})
                self.assertFalse(result['success'])
                self.assertEqual(result['data'], {})
                self.assertEqual(result['stages']['game']['status'], 'passed')
                self.assertEqual(result['stages']['data']['status'], 'failed')

    def test_risk_maintenance_tutorial_and_expired_credentials_fail_honestly(self):
        for endpoint, response, stage in (
            ('tool/sdk_login', {'is_risk': True}, 'game'),
            ('tool/sdk_login', {'server_error': {'message': f'invalid {USER} {SECRET}'}}, 'game'),
            ('source_ini/get_maintenance_status', {'login_stop': 1}, 'game'),
            ('check/game_start', {'now_tutorial': False}, 'data'),
            ('load/index', NativeNetworkError('网络超时'), 'data')):
            with self.subTest(endpoint=endpoint):
                result, calls, _ = self.run_case(responses={endpoint: response})
                self.assertFalse(result['success'])
                self.assertEqual(result['stages'][stage]['status'], 'failed')
                self.assertEqual(result['data'], {})
                self.assertNotIn(SECRET, json.dumps(result))
                self.assertNotIn(USER, json.dumps(result))
                self.assertEqual(calls.count(endpoint), 1)

    def test_official_captcha_is_manual_and_still_requires_game_data(self):
        answers = iter([{'code': 200000}, {'code': 0, 'uid': 'private-sdk-uid', 'access_key': 'private-sdk-token'}])
        solver = Mock(return_value='manual-proof')
        result, calls, events = self.run_case('cn-bilibili', captcha_solver=solver, responses={
            'api/client/login': lambda: next(answers),
            'api/client/start_captcha': {'code': 0, 'gt': 'test-gt', 'challenge': 'test-challenge', 'gt_user_id': 'test-id'}})
        self.assertTrue(result['success'])
        solver.assert_called_once()
        self.assertEqual(calls.count('api/client/start_captcha'), 1)
        self.assertEqual(calls.count('load/index'), 1)
        self.assertTrue(any('手动' in event['message'] for event in events))
        self.assertNotIn('manual-proof', json.dumps([result, events]))

    def test_cancelled_before_or_during_login_never_returns_success(self):
        for endpoint in (None, 'tool/sdk_login', 'load/index'):
            cancel = threading.Event()
            if endpoint is None:
                cancel.set()
            result, calls, _ = self.run_case(cancel=cancel,
                transport_hook=lambda path: cancel.set() if path == endpoint else None)
            self.assertTrue(result['cancelled'])
            self.assertFalse(result['success'])
            self.assertEqual(result['data'], {})
            if endpoint is None:
                self.assertEqual(calls, [])

    def test_channel_import_verifies_game_then_discards_temporary_credentials(self):
        for server in GAME_SERVERS[1:]:
            imported = dict(status='success', server_id=server.id, serial='device-1', uid=USER, access_key=SECRET)
            collector = Mock(return_value=imported)
            result, calls, _ = self.run_case(server.id, 'game', collector=collector)
            self.assertTrue(result['success'])
            self.assertEqual(result['stages']['credentials']['status'], 'passed')
            self.assertIn('load/index', calls)
            self.assertEqual(imported, {})

    def test_wrong_import_scope_is_rejected_before_game_login(self):
        for scope in (dict(server_id='cn-vivo', serial='device-1'), dict(server_id='cn-xiaomi', serial='other-device')):
            imported = dict(status='success', uid=USER, access_key=SECRET, **scope)
            result, calls, _ = self.run_case(method='game', collector=Mock(return_value=imported))
            self.assertFalse(result['success'])
            self.assertEqual(calls, [])
            self.assertEqual(imported, {})

    def test_optional_fields_are_not_invented_or_coerced_from_boolean(self):
        data = basic_player_data({'user_info': {'viewer_id': '12', 'team_level': True, 'user_stamina': -1},
                                  'user_gold': {'gold_id_free': 5}})
        self.assertEqual(data, {'viewer_id': 12, 'user_name': ''})

    def test_close_drops_session_and_snapshot_even_after_failure(self):
        session = NativeGameSession({})
        session._sdk_session = (USER, SECRET)
        session.basic_data = {'viewer_id': 123}
        session._redactions = [SECRET]
        session.close()
        self.assertIsNone(session._sdk_session)
        self.assertEqual(session.basic_data, {})
        self.assertEqual(session._redactions, [])


class AppIntegrationTests(unittest.TestCase):
    def test_running_test_reserves_device_and_server(self):
        from liming_maze_assistant import App
        app = SimpleNamespace(_login_test_server_id='cn-4399', log=Mock())
        self.assertEqual(App._game_server_for_run(app).id, 'cn-4399')
        self.assertFalse(App._start_autopcr_reroll(app))
        with self.assertRaisesRegex(RuntimeError, '登录测试'):
            App._api_test_start_listener(app, 'device-1')
        App.start_monitor(app)
        app.log.assert_called_once()

    def test_test_refuses_running_jobs_and_does_not_release_their_proxy(self):
        from liming_maze_assistant import App
        for attr, value in (('monitor_thread', Mock(is_alive=Mock(return_value=True))),
                            ('_api_test_proxy_owned', True), ('_autopcr_reroll_in_progress', True),
                            ('_labyrinth_proxy', SimpleNamespace(is_running=True))):
            app = SimpleNamespace(**{attr: value})
            with self.assertRaises(ValueError):
                App._acquire_login_test(app, 'cn-xiaomi')
            self.assertFalse(hasattr(app, '_login_test_server_id'))


if __name__ == '__main__':
    unittest.main()
