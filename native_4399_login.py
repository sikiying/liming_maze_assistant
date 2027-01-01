"""Experimental, fresh-session 4399 password authentication for PCR 11.7.2.

Protocol fields were checked against the official OAuth form and installed
client. A user reported live password -> UO -> game success on 2026-10-19
at 13:37:20 UTC+08:00 with client 11.7.2.
No browser cookies, app account cache, refresh tokens or saved accounts are read.
"""
from __future__ import annotations

import base64
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from native_game_session import NativeGameError


METHOD = '4399-password'
OAUTH = 'https://m.4399api.com/openapiv2/oauth.html'
AUTHORIZE = 'https://ptlogin.4399.com/oauth2/authorize.do'
PASSWORD_LOGIN = 'https://ptlogin.4399.com/oauth2/loginAndAuthorize.do'
CALLBACK = 'https://m.4399api.com/openapi/oauth-callback.html'
BIND = 'https://uosdk.biligame.com/api/client/bind.session'
GAME_KEY = '124757'
UO_APP_KEY = os.environ.get('LIMING_UO_APP_KEY', '')
HOSTS = {'ptlogin.4399.com', 'm.4399api.com', 'uosdk.biligame.com'}
AGENT = 'Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36'
MAX_RESPONSE = 2_000_000


def normalize_password_input(username, password):
    username = str(username).strip()
    password = str(password)
    if not username or not password:
        raise ValueError('请填写 4399 平台账号和密码')
    if len(username) > 128 or len(password) > 128 or any(c in username + password for c in '\r\n\0'):
        raise ValueError('4399 账号或密码格式无效')
    return username, password


def checked_url(url):
    if not isinstance(url, str):
        raise NativeGameError('登录地址格式无效，已停止发送凭据')
    try:
        p = urllib.parse.urlsplit(url)
        valid = (p.scheme == 'https' and p.hostname in HOSTS and not p.username and
                 not p.password and p.port in (None, 443) and not p.fragment and
                 not any(c in url for c in '\r\n\0\\'))
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise NativeGameError('登录地址未通过校验，已停止发送凭据')
    return p


def encrypted_password(password, *, salt=None):
    """CryptoJS.AES passphrase format used by official oauthValidation.js."""
    salt = secrets.token_bytes(8) if salt is None else salt
    if len(salt) != 8:
        raise ValueError('Invalid salt')
    material = previous = b''
    while len(material) < 48:
        previous = hashlib.md5(previous + b'lzYW5qaXVqa' + salt).digest()
        material += previous
    cipher = AES.new(material[:32], AES.MODE_CBC, material[32:48])
    return base64.b64encode(b'Salted__' + salt + cipher.encrypt(pad(password.encode('utf-8'), 16))).decode('ascii')


def signed_bind_fields(channel_user, *, timestamp=None):
    fields = dict(cp_id='1', app_id='4058', channel_id='21', channel_sdk_type='0',
                  sdk_version='3.5.6', channel_sdk_version='1.9.0',
                  oaid='', udid='', bd_id='', oldBuvid='', curBuvid='',
                  auth_info_type='', auth_info='', auth_stats='0', age='0',
                  timestamp=str(int(time.time() * 1000) if timestamp is None else timestamp),
                  channel_user_id=channel_user['uid'], channel_token=channel_user['state'],
                  channel_username=channel_user.get('name', ''), extra='')
    # Unknown device SDK identifiers are left empty, as the client does when unavailable.
    # Zero age/auth_stats are the channel User model's unverified defaults;
    # only the official server can determine identity, age and login eligibility.
    fields['sign'] = hashlib.md5((''.join(fields[k] for k in sorted(fields)) + UO_APP_KEY).encode()).hexdigest()
    return fields


class LoginForm(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.fields = {}
        self.action = ''
        self.captcha_image = ''
        self.captcha_field = ''
        self.error_text = ''
        self._active = self._error = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'form':
            self._active = a.get('id') == 'authorizeForm'
            if self._active:
                self.action = a.get('action', '')
        if self._active and tag == 'input' and a.get('name') and 'disabled' not in a:
            name = a['name']
            self.fields.setdefault(name, a.get('value', ''))
            if name == 'captcha' or a.get('id') == 'captcha':
                self.captcha_field = name
        if self._active and tag == 'img' and a.get('id') == 'captcha_img':
            self.captcha_image = a.get('src', '')
        if a.get('id') == 'login_err_msg':
            self._error = True

    def handle_endtag(self, tag):
        if tag == 'form':
            self._active = False
        if tag == 'p':
            self._error = False

    def handle_data(self, value):
        if self._error:
            self.error_text += value

    def clear(self):
        self.fields.clear()
        self.error_text = self.action = self.captcha_image = ''


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class M4399PasswordLogin:
    def __init__(self, profile, *, stop_event=None, progress=lambda *args: None,
                 image_captcha_solver=None, opener=None):
        if profile.get('server_id') != 'cn-4399' or profile.get('package_name') != 'com.bilibili.priconne.m4399':
            raise NativeGameError('4399 密码测试需要选择对应的游戏客户端')
        self.profile = profile
        self.stop_event, self.progress = stop_event, progress
        self.image_captcha_solver = image_captcha_solver
        if opener is None and not UO_APP_KEY:
            raise NativeGameError('请先在本机设置 LIMING_UO_APP_KEY')
        self.cookies = http.cookiejar.CookieJar()
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            urllib.request.HTTPCookieProcessor(self.cookies))
        self._used = False

    def check_cancelled(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise NativeGameError('测试已取消')

    def fetch(self, url, fields=None, *, redirects=False):
        """Bounded HTTPS requests. No POST replay, cross-origin body forwarding or logs."""
        body = urllib.parse.urlencode(fields).encode() if fields is not None else None
        for _ in range(8):
            self.check_cancelled()
            parsed = checked_url(url)
            headers = {'User-Agent': 'Mozilla/5.0 UO-SDK-Client' if url == BIND else AGENT,
                       'Accept-Encoding': 'identity', 'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'}
            if body is not None and parsed.hostname == 'ptlogin.4399.com':
                headers.update(Origin='https://ptlogin.4399.com', Referer=AUTHORIZE)
            request = urllib.request.Request(url, data=body, headers=headers)
            try:
                response = self.opener.open(request, timeout=20)
            except urllib.error.HTTPError as exc:
                response = exc
            except (OSError, urllib.error.URLError):
                raise NativeGameError('4399 登录网络请求失败；本次请求未自动重试') from None
            with response:
                code = response.code
                if 300 <= code < 400:
                    if not redirects or code not in (301, 302, 303):
                        raise NativeGameError('登录接口返回了未支持的重定向，已停止本次测试')
                    next_url = urllib.parse.urljoin(url, response.headers.get('Location', ''))
                    next_parsed = checked_url(next_url)
                    if (next_parsed.hostname not in {'ptlogin.4399.com', 'm.4399api.com'} or
                            (next_parsed.hostname == 'm.4399api.com' and next_parsed.path != '/openapi/oauth-callback.html')):
                        raise NativeGameError('授权跳转离开了已核对的登录流程，已停止本次测试')
                    url, body = next_url, None
                    continue
                if code != 200:
                    raise NativeGameError(f'登录接口请求失败（HTTP {code}），未自动重试')
                raw = response.read(MAX_RESPONSE + 1)
            self.check_cancelled()
            if len(raw) > MAX_RESPONSE:
                raise NativeGameError('登录响应超过大小限制')
            return url, raw
        raise NativeGameError('登录跳转次数异常，已停止本次测试')

    @staticmethod
    def json_object(raw):
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            raise NativeGameError('认证接口未返回有效 JSON，无法确认登录') from None
        if not isinstance(value, dict):
            raise NativeGameError('认证接口返回格式无效')
        return value

    def prepare_password_form(self):
        p = self.profile
        device = dict(PLATFORM_TYPE='android', SDK_VERSION='3.18.0.682', GAME_KEY=GAME_KEY,
                      GAME_VERSION=p['version'], GAME_VERSION_CODE=p['version_code'],
                      BID=p['package_name'], RUNTIME='android', DEBUG='false', UID='', TEAM=0)
        _, raw = self.fetch(OAUTH, {'device': json.dumps(device), 'top_bar': '1'})
        data = self.json_object(raw)
        result = data.get('result')
        if str(data.get('code')) != '607' or not isinstance(result, dict):
            raise NativeGameError('4399 未返回全新的登录入口，密码认证未执行')
        url = result.get('login_url', '')
        parsed = checked_url(url)
        if parsed.hostname != 'ptlogin.4399.com' or parsed.path != '/oauth2/authorize.do':
            raise NativeGameError('4399 登录入口与已核对的接口不一致')
        _, raw = self.fetch(url)
        form = LoginForm(raw.decode('utf-8', errors='replace'))
        try:
            self.validate_form(form, password_form=False)
            form.fields['auth_action'] = 'ORILOGIN'
            _, raw = self.fetch(AUTHORIZE, form.fields)
        finally:
            form.clear()
        form = LoginForm(raw.decode('utf-8', errors='replace'))
        self.validate_form(form)
        return form

    @staticmethod
    def validate_form(form, *, password_form=True):
        f = form.fields
        callback = f.get('redirect_uri', '')
        p = checked_url(callback)
        query = urllib.parse.parse_qs(p.query)
        if (p.hostname != 'm.4399api.com' or p.path != '/openapi/oauth-callback.html' or
                query.get('game_key') != [GAME_KEY] or not f.get('state') or
                f.get('response_type') != 'TOKEN' or not f.get('client_id') or
                (password_form and urllib.parse.urljoin(AUTHORIZE, form.action) != PASSWORD_LOGIN)):
            raise NativeGameError('4399 登录表单或游戏标识发生变化，密码尚未提交')
        if password_form and (f.get('auth_action') != 'ORILOGIN' or f.get('sec') not in ('0', '1')):
            raise NativeGameError('4399 密码表单协议发生变化，已停止提交')

    def authenticate(self, username, password):
        form = self.prepare_password_form()
        try:
            for attempt in range(2):
                self.check_cancelled()
                self.validate_form(form)
                if form.captcha_field:
                    if not form.captcha_image or self.image_captcha_solver is None:
                        raise NativeGameError('4399 要求验证码；本次密码认证未完成')
                    url = urllib.parse.urljoin(AUTHORIZE, form.captcha_image)
                    if checked_url(url).hostname != 'ptlogin.4399.com':
                        raise NativeGameError('验证码来源发生变化，已停止本次测试')
                    _, image = self.fetch(url)
                    self.progress('platform', 'running', '4399 要求图形验证码，请在弹窗中手动填写')
                    answer = self.image_captcha_solver(image)
                    self.check_cancelled()
                    if not isinstance(answer, str) or not 1 <= len(answer.strip()) <= 32:
                        raise NativeGameError('验证码已取消或输入无效')
                    form.fields[form.captcha_field] = answer.strip()
                form.fields['username'] = username
                form.fields['password'] = encrypted_password(password) if form.fields['sec'] == '1' else password
                # Agreement acceptance is automatic for this login flow. The
                # official #protocol checkbox is a browser-only check with no
                # name attribute, so no separate agreement field is submitted.
                final_url, raw = self.fetch(PASSWORD_LOGIN, form.fields, redirects=True)
                form.clear()
                parsed = checked_url(final_url)
                if parsed.hostname == 'm.4399api.com' and parsed.path == '/openapi/oauth-callback.html':
                    if urllib.parse.parse_qs(parsed.query).get('game_key') != [GAME_KEY]:
                        raise NativeGameError('4399 授权回调的游戏标识不一致，已停止测试')
                    data = self.json_object(raw)
                    result = data.get('result')
                    if str(data.get('code')) in ('100', '200') and isinstance(result, dict):
                        uid, state = result.get('uid'), result.get('state')
                        if (isinstance(uid, (str, int)) and not isinstance(uid, bool) and
                                re.fullmatch(r'[0-9]{1,20}', str(uid)) and isinstance(state, str) and
                                1 <= len(state) <= 8192 and not any(c in state for c in '\r\n\0')):
                            name = result.get('name') or result.get('username') or ''
                            return dict(uid=str(uid), state=state, name=name if isinstance(name, str) else '')
                    raise NativeGameError('4399 授权回调未返回有效渠道凭据，不能确认密码认证成功')
                form = LoginForm(raw.decode('utf-8', errors='replace'))
                if any(s in form.error_text for s in ('密码错误', '密码不正确', '账号或密码', '帐号或密码', '账号不存在', '帐号不存在')):
                    raise NativeGameError('4399 拒绝了账号或密码，请检查输入；未自动重试')
                if attempt == 0 and form.captcha_field:
                    continue
                raise NativeGameError('4399 未完成授权；可能要求网页安全验证或账号处理。本次未登录成功，请勿反复重试')
        finally:
            form.clear()
            username = password = ''
        raise NativeGameError('验证码验证未通过，本次密码登录已停止')

    def exchange(self, channel_user):
        fields = signed_bind_fields(channel_user)
        try:
            _, raw = self.fetch(BIND, fields)
            data = self.json_object(raw)
            code = str(data.get('code'))
            extra = data.get('data')
            verify_url = data.get('verify_url') or (extra.get('verify_url') if isinstance(extra, dict) else None)
            if code != '0' or verify_url:
                safe_code = code if re.fullmatch(r'-?[0-9]{1,10}', code) else '未知'
                raise NativeGameError(f'B 站联运凭据转换未通过（代码 {safe_code}）；需要额外验证时请在游戏内处理')
            if data.get('channel_user_id') is not None and str(data['channel_user_id']) != channel_user['uid']:
                raise NativeGameError('联运返回的渠道账号不一致，已停止测试')
            if data.get('channel_id') is not None and str(data['channel_id']) != '21':
                raise NativeGameError('联运返回的渠道不一致，已停止测试')
            uid, token = data.get('user_id'), data.get('session_id')
            if (not isinstance(uid, (str, int)) or isinstance(uid, bool) or
                    not re.fullmatch(r'[0-9]{1,64}', str(uid)) or
                    not isinstance(token, str) or not token or len(token) > 8192 or
                    any(c in token for c in '\r\n\0')):
                raise NativeGameError('联运接口未返回完整游戏凭据，不能确认登录')
            return dict(uid=str(uid), access_key=token)
        finally:
            fields.clear()

    def login(self, username, password):
        if self._used:
            raise NativeGameError('每次密码测试必须使用全新会话')
        self._used = True
        channel_user = None
        try:
            username, password = normalize_password_input(username, password)
            self.progress('platform', 'running', '正在使用全新会话进行 4399 账号密码认证')
            channel_user = self.authenticate(username, password)
            self.check_cancelled()
            self.progress('platform', 'passed', '4399 已接受本次密码认证，返回新的渠道凭据')
            self.progress('exchange', 'running', '正在将 4399 渠道凭据转换为公主连结游戏凭据')
            result = self.exchange(channel_user)
            self.check_cancelled()
            self.progress('exchange', 'passed', 'B 站联运接口已返回游戏凭据，尚待游戏服务器验证')
            return result
        finally:
            if channel_user is not None:
                channel_user.clear()
            username = password = ''
            self.close()

    def close(self):
        self.cookies.clear()
