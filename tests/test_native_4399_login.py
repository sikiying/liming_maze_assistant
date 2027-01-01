"""Protocol fixtures only: no account credentials or live login requests."""
import io
import json
import threading
import unittest
import urllib.error
from html import escape
from unittest.mock import Mock
from urllib.parse import parse_qs

from native_4399_login import (AUTHORIZE, BIND, CALLBACK, GAME_KEY, OAUTH, PASSWORD_LOGIN,
                               LoginForm, M4399PasswordLogin, checked_url, encrypted_password,
                               normalize_password_input, signed_bind_fields)
from native_game_session import NativeGameError


PROFILE = dict(server_id='cn-4399', package_name='com.bilibili.priconne.m4399',
               version='11.7.2', version_code='352')
CALLBACK_URL = CALLBACK + '?game_key=' + GAME_KEY
CHANNEL = dict(uid='123456', state='private-channel-state', name='fixture-user')


def form_html(*, password=True, captcha=False, error='', redirect=CALLBACK_URL):
    fields = dict(response_type='TOKEN', client_id='public-client-id', state='fresh-flow-state',
                  redirect_uri=redirect, auth_action='ORILOGIN' if password else 'LOGIN',
                  sec='1', username='', password='')
    action = PASSWORD_LOGIN if password else '/oauth2/phoneLoginAndAuthorize.do'
    inputs = ''.join(f'<input name="{k}" value="{escape(v, quote=True)}">' for k, v in fields.items())
    return (f'<form id="authorizeForm" action="{action}">{inputs}'
            + '<input name="password" value="">'
            + (f'<p id="login_err_msg">{escape(error)}</p>' if error else '')
            + ('<input name="captcha" id="captcha"><img id="captcha_img" src="/ptlogin/captcha.do">' if captcha else '')
            + '</form>')


class Response(io.BytesIO):
    def __init__(self, value, code=200, **headers):
        if isinstance(value, dict):
            value = json.dumps(value)
        super().__init__(value.encode() if isinstance(value, str) else value)
        self.code, self.headers = code, headers


class FakeOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request.full_url, request.data, request.headers))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def bootstrap():
    return [Response({'code': 607, 'result': {'login_url': AUTHORIZE + '?state=fresh-flow-state'}}),
            Response(form_html(password=False)), Response(form_html())]


def success_tail(bind=None):
    return [Response('', 302, Location=CALLBACK_URL),
            Response({'code': 100, 'result': CHANNEL}),
            Response(bind if bind is not None else dict(code=0, user_id='987654', session_id='private-game-token',
                                                        channel_id='21', channel_user_id=CHANNEL['uid']))]


class PasswordProtocolTests(unittest.TestCase):
    def client(self, responses, **kwargs):
        opener = FakeOpener(responses)
        return M4399PasswordLogin(PROFILE, opener=opener, **kwargs), opener

    def test_password_cipher_matches_official_cryptojs_vector(self):
        # Generated independently with the official cryptojs-aes.js, fixed test salt.
        self.assertEqual(encrypted_password('test-password-123', salt=bytes(range(8))),
                         'U2FsdGVkX18AAQIDBAUGB8lhRx0kmDzofmaBx1Vz+5uk09pJCi9uIgBANHloaqkF')
        self.assertNotEqual(encrypted_password('same'), encrypted_password('same'))

    def test_only_fresh_password_then_exchange_can_return_game_credentials(self):
        events = []
        client, opener = self.client(bootstrap() + success_tail(), progress=lambda *e: events.append(e))
        self.assertEqual(client.login('entered-account', 'entered-password'),
                         dict(uid='987654', access_key='private-game-token'))
        self.assertEqual([c[0].split('?')[0] for c in opener.calls],
                         [OAUTH, AUTHORIZE, AUTHORIZE, PASSWORD_LOGIN, CALLBACK, BIND])
        payload = parse_qs(opener.calls[3][1].decode())
        self.assertEqual(payload['username'], ['entered-account'])
        self.assertNotIn(b'entered-password', opener.calls[3][1])
        self.assertNotIn(b'entered-account', opener.calls[-1][1])
        self.assertIsNone(opener.calls[4][1])  # callback redirect never replays password body
        self.assertEqual(len(client.cookies), 0)
        self.assertEqual([e[:2] for e in events], [('platform', 'running'), ('platform', 'passed'),
                                                  ('exchange', 'running'), ('exchange', 'passed')])
        self.assertNotIn('private-', json.dumps(events))
        with self.assertRaisesRegex(NativeGameError, '全新'):
            client.login('entered-account', 'entered-password')

    def test_bootstrap_success_from_cached_session_is_not_password_success(self):
        client, opener = self.client([Response({'code': 100, 'result': CHANNEL})])
        with self.assertRaisesRegex(NativeGameError, '全新'):
            client.login('user', 'password')
        self.assertEqual(len(opener.calls), 1)

    def test_game_or_post_destination_mismatch_stops_before_password(self):
        cases = [form_html(redirect='https://evil.invalid/callback'),
                 form_html(redirect=CALLBACK + '?game_key=other-game'),
                 form_html().replace(PASSWORD_LOGIN, 'https://evil.invalid/login'),
                 form_html().replace('value="1"', 'value="2"')]
        for html in cases:
            with self.subTest(html=html[:80]):
                client, opener = self.client(bootstrap()[:2] + [Response(html)])
                with self.assertRaises(NativeGameError):
                    client.login('user', 'password')
                self.assertEqual(len(opener.calls), 3)

    def test_wrong_password_is_not_retried_or_echoed(self):
        client, opener = self.client(bootstrap() + [Response(form_html(error='账号或密码错误 private-secret'))])
        with self.assertRaisesRegex(NativeGameError, '未自动重试') as caught:
            client.login('user', 'private-secret')
        self.assertNotIn('private-secret', str(caught.exception))
        self.assertEqual(len(opener.calls), 4)

    def test_human_captcha_is_required_before_one_followup_submission(self):
        solver = Mock(return_value='human-code')
        client, opener = self.client(bootstrap() + [Response(form_html(captcha=True)), Response(b'image')]
                                     + success_tail(), image_captcha_solver=solver)
        self.assertEqual(client.login('user', 'password')['uid'], '987654')
        solver.assert_called_once_with(b'image')
        password_calls = [c for c in opener.calls if c[0] == PASSWORD_LOGIN]
        self.assertEqual(len(password_calls), 2)
        self.assertEqual(parse_qs(password_calls[-1][1].decode())['captcha'], ['human-code'])

    def test_captcha_cancelled_or_unavailable_stops_without_exchange(self):
        for solver in (None, Mock(return_value=None)):
            client, opener = self.client(bootstrap() + [Response(form_html(captcha=True)), Response(b'image')],
                                         image_captcha_solver=solver)
            with self.assertRaisesRegex(NativeGameError, '验证码'):
                client.login('user', 'password')
            self.assertNotIn(BIND, [c[0] for c in opener.calls])

    def test_unhandled_web_verification_is_not_success(self):
        client, opener = self.client(bootstrap() + [Response('<html>SMS verification required</html>')])
        with self.assertRaisesRegex(NativeGameError, '未完成授权'):
            client.login('user', 'password')
        self.assertEqual(len(opener.calls), 4)

    def test_callback_requires_correct_game_and_complete_authentication(self):
        for url, data in [(CALLBACK + '?game_key=other', {'code': 100, 'result': CHANNEL}),
                          (CALLBACK_URL, {'code': 100, 'result': {'uid': '1'}}),
                          (CALLBACK_URL, {'code': 10205, 'result': CHANNEL})]:
            client, opener = self.client(bootstrap() + [Response('', 302, Location=url), Response(data)])
            with self.assertRaises(NativeGameError):
                client.login('user', 'password')
            self.assertEqual(len(opener.calls), 5)

    def test_exchange_rejects_wrong_accounts_missing_tokens_or_additional_verification(self):
        for result in ({'code': 500}, {'code': 0}, {'code': 0, 'verify_url': 'sensitive-url'},
                       {'code': 0, 'data': {'verify_url': 'sensitive-url'}},
                       {'code': 0, 'user_id': '88', 'session_id': 'token', 'channel_id': '1'},
                       {'code': 0, 'user_id': '88', 'session_id': 'token', 'channel_user_id': 'other'},
                       {'code': 0, 'user_id': '88', 'session_id': 'bad\ntoken'}):
            client, _ = self.client(bootstrap() + success_tail(result))
            with self.assertRaises(NativeGameError):
                client.login('user', 'password')
            self.assertEqual(len(client.cookies), 0)

    def test_redirects_cannot_send_password_to_other_hosts_or_replay_post(self):
        for status, location in ((302, 'https://evil.invalid/'), (302, 'http://ptlogin.4399.com/'),
                                 (307, CALLBACK_URL), (308, PASSWORD_LOGIN), (302, BIND)):
            client, opener = self.client(bootstrap() + [Response('', status, Location=location)])
            with self.assertRaises(NativeGameError):
                client.login('user', 'password')
            self.assertEqual(len(opener.calls), 4)

    def test_bad_url_and_non_game_profile_fail_closed(self):
        for url in (None, {}, 'http://ptlogin.4399.com/', 'https://ptlogin.4399.com.evil.invalid/',
                    'https://user@ptlogin.4399.com/', 'https://ptlogin.4399.com:444/',
                    'https://ptlogin.4399.com/\n', 'https://ptlogin.4399.com/#token'):
            with self.assertRaises(NativeGameError):
                checked_url(url)
        with self.assertRaises(NativeGameError):
            M4399PasswordLogin(dict(PROFILE, server_id='cn-xiaomi'))

    def test_cancel_or_network_error_does_not_retry(self):
        cancel = threading.Event()
        cancel.set()
        client, opener = self.client([], stop_event=cancel)
        with self.assertRaisesRegex(NativeGameError, '取消'):
            client.login('user', 'password')
        self.assertEqual(opener.calls, [])
        client, opener = self.client([urllib.error.URLError('private-query-token')])
        with self.assertRaisesRegex(NativeGameError, '网络') as caught:
            client.login('user', 'password')
        self.assertNotIn('private-query-token', str(caught.exception))
        self.assertEqual(len(opener.calls), 1)

    def test_boundaries_preserve_password_spaces_and_discard_form_secrets(self):
        self.assertEqual(normalize_password_input(' user ', ' password '), ('user', ' password '))
        for username, password in (('', 'password'), ('user', ''), ('u\nser', 'password')):
            with self.assertRaises(ValueError):
                normalize_password_input(username, password)
        form = LoginForm(form_html())
        form.fields['password'] = 'private-secret'
        form.clear()
        self.assertEqual(form.fields, {})
        self.assertEqual(form.action, '')

    def test_bind_uses_channel_state_not_platform_password_and_millisecond_timestamp(self):
        fields = signed_bind_fields(CHANNEL, timestamp=1792381102000)
        self.assertEqual((fields['app_id'], fields['channel_id'], fields['timestamp']),
                         ('4058', '21', '1792381102000'))
        self.assertEqual(fields['channel_token'], CHANNEL['state'])
        self.assertNotIn('password', fields)
        self.assertEqual(len(fields['sign']), 32)


if __name__ == '__main__':
    unittest.main()
