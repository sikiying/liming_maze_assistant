"""Local, offline tests for an authorized startup and fresh ticket read."""
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from Crypto.PublicKey import RSA

from game_servers import DEFAULT_SERVER, game_server
from native_credentials import (LoginAuthorization, credential_revision, edit_credentials, forget_login_authorization,
                                load_credentials, load_login_authorization, save_credentials)
from native_game_session import NativeGameError, NativeGameSession, NativeNetworkError
from native_opening_page import NativeOpeningPage


PROFILE = dict(android_id='simulator-id', apk_sign='local', abis='x86_64', version_code='352',
               android='12', brand='test', version='11.7.2', model='test', server_id=DEFAULT_SERVER,
               device_serial='test-emulator', package_name=game_server().package)
ALIAS, USER, PASSWORD = 'test-account', 'test-login', 'test-password'
UID, KEY, PLAYER = 'sdk-name-test', 'sdk-access-test', 12345


def authorized(issued_at=None):
    return LoginAuthorization.for_device(PROFILE, UID, KEY, PLAYER, time.time() if issued_at is None else issued_at)


class LoginVaultTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'test.bin'
        self.enterContext(patch('native_credentials.credential_path', return_value=self.path))
        self.auth = authorized()
        save_credentials(ALIAS, USER, PASSWORD, authorization=self.auth)

    def load(self, profile=PROFILE):
        return load_login_authorization(ALIAS, USER, PASSWORD, profile)

    def test_windows_encryption_and_separate_ordinary_account_list(self):
        self.assertEqual(self.load(), self.auth)
        for value in (KEY, UID, PASSWORD):
            self.assertNotIn(value.encode(), self.path.read_bytes())
        self.assertNotIn(KEY, repr(self.auth))
        self.assertNotIn(KEY, repr(load_credentials()))
        self.assertEqual(list(load_credentials()), [ALIAS])
        self.assertEqual(set(load_credentials()[ALIAS]), {'server_id', 'username', 'password', 'login_method'})

    def test_same_alias_cannot_restore_a_different_identity_device_or_channel(self):
        for key, value in [('device_serial', 'other'), ('android_id', 'other'), ('android_id', ''),
                           ('package_name', 'other'), ('server_id', 'cn-xiaomi')]:
            self.assertIsNone(self.load(dict(PROFILE, **{key:value})))
        for args in [('other', USER, PASSWORD), (ALIAS, 'other', PASSWORD), (ALIAS, USER, 'other')]:
            self.assertIsNone(load_login_authorization(*args, PROFILE))

    def test_age_is_bounded_and_no_renewal_without_sdk_login(self):
        issued = self.auth.issued_at
        for delta, valid in [(-2, False), (86399, True), (86400, False)]:
            with patch('native_credentials.time.time', return_value=issued+delta):
                self.assertEqual(self.load() is not None, valid)

    def test_account_edit_rolls_back_together_and_real_rename_clears_authorization(self):
        rev = credential_revision(load_credentials()[ALIAS])
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with edit_credentials(ALIAS, 'new', USER, '', revision=rev, server_id=DEFAULT_SERVER):
                raise RuntimeError('rollback')
        self.assertEqual(self.load(), self.auth)
        with edit_credentials(ALIAS, 'new', USER, '', revision=rev, server_id=DEFAULT_SERVER):
            pass
        self.assertIsNone(load_login_authorization('new', USER, PASSWORD, PROFILE))

    def test_concurrent_password_edit_cannot_be_overwritten_by_old_worker(self):
        rev = credential_revision(load_credentials()[ALIAS])
        save_credentials(ALIAS, USER, 'changed')
        self.assertIsNone(self.load())
        with self.assertRaisesRegex(ValueError, '已变更'):
            save_credentials(ALIAS, USER, PASSWORD, authorization=self.auth, expected_revision=rev)
        self.assertEqual(load_credentials()[ALIAS]['password'], 'changed')

    def test_unrelated_save_and_stale_failure_do_not_erase_newer_authorization(self):
        save_credentials('other', 'other', 'other')
        self.assertEqual(self.load(), self.auth)
        forget_login_authorization(ALIAS, expected=authorized(self.auth.issued_at-1))
        self.assertEqual(self.load(), self.auth)
        forget_login_authorization(ALIAS, expected=self.auth)
        self.assertIsNone(self.load())
        self.assertEqual(load_credentials()[ALIAS]['username'], USER)


class LoginSessionTests(TestCase):
    def setUp(self):
        self.paths, self.stages, self.tickets = [], [], []
        self.login_data = {'is_risk': '0'}
        self.viewer = PLAYER
        self.stock = 7
        self.auth = authorized(time.time()-60)
        self.invalid = Mock()
        self.session = NativeGameSession(PROFILE, transport=self.transport, on_ticket_update=self.tickets.append,
                                         login_progress=lambda *args: self.stages.append(args))
        self.addCleanup(self.session.close)

    def transport(self, url, body, headers):
        path = urlsplit(url).path.strip('/')
        self.paths.append(path)
        data = {}
        if path == 'source_ini/index':
            data = {'server': ['https://test.bilibiligame.net/']}
        elif path == 'tool/sdk_login':
            if isinstance(self.login_data, Exception):
                raise self.login_data
            data = self.login_data
        elif path == 'check/game_start':
            data = {'now_tutorial': True}
        elif path == 'load/index':
            data = dict(user_info=dict(viewer_id=self.viewer), item_list=[dict(type=2, id=99013, stock=self.stock)],
                        receive_labyrinth_passport_count=1)
        elif path == 'labyrinth/top':
            data = dict(enter_id=0)
        elif path != 'source_ini/get_maintenance_status':
            raise AssertionError(path)
        return json.dumps(dict(data=data, data_headers={'result_code': 1})).encode()

    def login(self):
        return self.session.login(USER, PASSWORD, authorization=self.auth, on_invalid=self.invalid)

    def test_fresh_server_tickets_on_every_start_and_zero_risk_strings(self):
        with patch.object(self.session, '_sdk', side_effect=AssertionError('unexpected password login')):
            for value in ('0', 'false', 0, False):
                self.login_data = {'is_risk':value}
                self.login()
                self.assertEqual(self.session.login_authorization(), self.auth)
                self.session.release_to_game()
                self.assertIsNone(self.session.login_authorization())
                self.stock -= 1
        self.assertEqual(self.tickets, [8, 7, 6, 5])
        self.assertEqual(self.paths.count('load/index'), 4)
        self.invalid.assert_not_called()

    def test_explicit_expiry_drops_only_expired_login_and_falls_back_once(self):
        self.login_data = {'server_error': {'message':'登录凭据过期'}}
        with patch.object(self.session, '_login_credentials', return_value='fresh') as normal:
            self.assertEqual(self.login(), 'fresh')
        self.invalid.assert_called_once_with()
        normal.assert_called_once_with(USER, PASSWORD)
        self.assertFalse(self.tickets)

    def test_game_verification_or_cancellation_never_triggers_a_second_login(self):
        self.login_data = {'is_risk': '1'}
        with patch.object(self.session, '_solve_captcha', side_effect=NativeGameError('登录验证已取消')) as prompt, \
                patch.object(self.session, '_login_credentials') as password:
            with self.assertRaisesRegex(NativeGameError, '已取消'):
                self.login()
        self.assertTrue(any(stage == 'game' and '浏览器' in msg for stage, _, msg in self.stages))
        prompt.assert_called_once_with()
        password.assert_not_called()
        self.invalid.assert_not_called()
        self.assertIsNone(self.session._sdk_session)

    def test_network_maintenance_and_unrelated_errors_do_not_retry_or_expose_login_details(self):
        for problem in (NativeNetworkError('network'), {'server_error': {'message': '维护'}},
                        {'server_error': {'message': 'denied ' + KEY}},
                        {'is_risk': True, 'server_error': {'message': '登录失效'}}):
            self.login_data = problem
            with patch.object(self.session, '_login_credentials') as password:
                with self.assertRaises(NativeGameError) as error:
                    self.login()
                self.assertNotIn(KEY, str(error.exception))
                password.assert_not_called()
        self.invalid.assert_not_called()
        self.assertFalse(self.tickets)

    def test_wrong_player_is_rejected_before_ticket_callback_and_releases_account(self):
        self.viewer += 1
        with self.assertRaisesRegex(NativeGameError, '原授权账号不一致'):
            self.login()
        self.assertFalse(self.tickets)
        self.assertIsNone(self.session._account_lease)
        self.assertIsNone(self.session._sdk_identity_lease)
        self.invalid.assert_called_once_with()

    def test_page_start_uses_valid_authorization_only_with_consent_and_explicit_start(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'test.bin'
        self.enterContext(patch('native_credentials.credential_path', return_value=vault))
        self.enterContext(patch('native_opening_page.device_profile', return_value=PROFILE))
        def variable(value):
            return SimpleNamespace(get=lambda: value)
        for consent, action, use in [(True, 'start', True), (True, 'verify_only', False),
                                     (True, 'reconcile', False), (True, '', False), (False, '', False)]:
            save_credentials(ALIAS, USER, PASSWORD, authorization=self.auth)
            tasks = {}
            page = SimpleNamespace(_busy=False, can_login=lambda: True, _automatic_login=bool(action),
                _automatic_login_action=action, _operation_error=Mock(side_effect=AssertionError('unexpected error')),
                selected_server=game_server(), selected_login_method='password', auto_login_var=variable(consent),
                alias_var=variable(ALIAS), username_var=variable(USER), game_password_var=variable(PASSWORD),
                device_provider=lambda: (None, PROFILE['device_serial']), _login_cancel=threading.Event(),
                _login_fields_changed=Mock(), ticket_store=Mock(), after=Mock(), _write_log=Mock(),
                _worker=lambda work, done, **kw: tasks.update(work=work))
            NativeOpeningPage.login(page)
            with patch('native_opening_page.NativeGameSession') as constructor, \
                    patch('native_opening_page.NativeOpeningClient'):
                tasks['work']()
                login = constructor.return_value.login
                login.assert_called_once()
                self.assertEqual(login.call_args.kwargs.get('authorization'), self.auth if use else None)

    def test_cold_start_then_reopen_vault_and_read_changed_stock(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'test.bin'
        key = RSA.generate(1024).publickey().export_key().decode()
        with patch.object(self.session, '_sdk', side_effect=[{'code':0, 'hash':'salt', 'rsa_key':key},
                                                             {'code':0, 'uid':UID, 'access_key':KEY}]):
            self.session.login(USER, PASSWORD)
            save_credentials(ALIAS, USER, PASSWORD, path=vault, authorization=self.session.login_authorization())
        self.session.close()
        auth = load_login_authorization(ALIAS, USER, PASSWORD, PROFILE, path=vault)
        self.assertIsNotNone(auth)
        self.stock = 0
        new = NativeGameSession(PROFILE, transport=self.transport, on_ticket_update=self.tickets.append)
        self.addCleanup(new.close)
        new.login(USER, PASSWORD, authorization=auth)
        self.assertEqual(self.tickets, [8, 1])
        self.assertEqual(new.login_authorization(), auth)
        self.assertNotIn(KEY, repr(self.stages))
