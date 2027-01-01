"""One-shot Huawei QR experiment for the mainland PCR channel.

The QR endpoints and ST transformation were cross-checked with the published
idv-login protocol (revision 5359586). PCR app/channel IDs and the UO mapping
were independently read from the installed 11.7.2 APK. The gameAuthSign to
legacy PlayerSign exchange still needs a live PCR account test; no step here
asserts that platform login alone proves game login. No account caches are read.
"""
from __future__ import annotations

import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from xml.etree import ElementTree as ET

import cv2

from native_game_session import NativeGameError


METHOD = 'huawei-qr'
PACKAGE = 'com.bilibili.priconne.huawei'
APP_ID = '101453865'
QR_HOST = 'https://id1.cloud.huawei.com'
ACCOUNT_HOST = 'https://setting1.hicloud.com'
TOKEN_URL = 'https://oauth-login.platform.hicloud.com/oauth2/v3/silent_token'
PLAYER_URL = 'https://jgw-drcn.jos.dbankcloud.cn/gameservice/api/gbClientApi'
BIND_URL = 'https://uosdk.biligame.com/api/client/bind.session'
UO_APP_KEY = os.environ.get('LIMING_UO_APP_KEY', '')
HOSTS = {urllib.parse.urlsplit(url).hostname for url in
         (QR_HOST, ACCOUNT_HOST, TOKEN_URL, PLAYER_URL, BIND_URL)}
QUERY = 'Version=53000&cVersion=HwID_5.3.0.312&blackScreen=0&appBrand=HUAWEI'
MAX_RESPONSE = 1_000_000


def checked_url(url, *, qr=False):
    try:
        p = urllib.parse.urlsplit(url)
        valid = (p.scheme == 'https' and p.hostname in HOSTS and p.port in (None, 443)
                 and not p.username and not p.password and not p.fragment
                 and not any(c in url for c in '\r\n\0\\'))
        if qr:
            valid = valid and p.hostname == 'id1.cloud.huawei.com' and p.path == '/qrcode/login.jsp'
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise NativeGameError('华为登录地址未通过校验，已停止本次测试')


def _value(data, key, *, required=True, max_length=8192):
    value = data.get(key, '')
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if (not isinstance(value, str) or len(value) > max_length or
            any(c in value for c in '\r\n\0') or (required and not value)):
        raise NativeGameError('华为接口未返回完整的登录信息；不能继续验证')
    return value


def qr_png(content):
    checked_url(content, qr=True)
    if len(content) > 4096:
        raise NativeGameError('华为二维码内容过长，已停止测试')
    # OpenCV is already bundled; no external QR image service sees the login URL.
    params = cv2.QRCodeEncoder_Params()
    params.correction_level = cv2.QRCodeEncoder_CORRECT_LEVEL_M
    matrix = cv2.QRCodeEncoder_create(params).encode(content)
    # Encoder includes two quiet modules; extend to the standard four.
    matrix = cv2.copyMakeBorder(matrix, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=255)
    scale = max(2, min(8, 360 // matrix.shape[0]))
    matrix = cv2.resize(matrix, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
    ok, encoded = cv2.imencode('.png', matrix)
    if not ok:
        raise NativeGameError('无法生成华为登录二维码')
    return encoded.tobytes()


def signed_bind_fields(player, *, timestamp=None):
    fields = dict(cp_id='1', app_id='4058', channel_id='25', channel_sdk_type='0',
                  sdk_version='3.5.6', channel_sdk_version='12.6.8',
                  oaid='', udid='', bd_id='', oldBuvid='', curBuvid='',
                  channel_user_id=_value(player, 'playerId'),
                  channel_token=_value(player, 'gameAuthSign'),
                  channel_username=_value(player, 'displayName', required=False),
                  huawei_timestamp=_value(player, 'ts'),
                  auth_info_type='3', auth_info='', auth_stats='0', age='0', extra='',
                  timestamp=str(int(time.time() * 1000) if timestamp is None else timestamp))
    # No invented real-name/age assertions. The official service decides whether
    # the account is eligible and whether additional in-game verification is needed.
    fields['sign'] = hashlib.md5((''.join(fields[key] for key in sorted(fields)) + UO_APP_KEY).encode()).hexdigest()
    return fields


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HuaweiQrLogin:
    def __init__(self, profile, *, stop_event=None, progress=lambda *args: None,
                 qr_presenter=None, opener=None):
        if profile.get('server_id') != 'cn-huawei' or profile.get('package_name') != PACKAGE:
            raise NativeGameError('华为扫码测试需要选择华为渠道客户端')
        self.profile = profile
        self.stop_event = stop_event if stop_event is not None else threading.Event()
        self.progress, self.qr_presenter = progress, qr_presenter
        if opener is None and not UO_APP_KEY:
            raise NativeGameError('请先在本机设置 LIMING_UO_APP_KEY')
        self.cookies = http.cookiejar.CookieJar()
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            urllib.request.HTTPCookieProcessor(self.cookies))
        self.device_uuid = str(uuid.uuid4())
        self._used = self._closed = False

    def check_cancelled(self):
        if self.stop_event.is_set() or self._closed:
            raise NativeGameError('华为扫码测试已取消')

    def fetch(self, url, fields, *, xml=False, polling=False):
        self.check_cancelled()
        checked_url(url)
        if url != BIND_URL:
            url += ('&' if '?' in url else '?') + 'ctrID=' + str(int(time.time()*1000)) + ''.join(
                secrets.choice('0123456789') for _ in range(19))
        body = fields if xml else urllib.parse.urlencode(fields).encode()
        request = urllib.request.Request(url, data=body, headers={
            'Content-Type': 'text/html; charset=UTF-8' if xml else 'application/x-www-form-urlencoded; charset=UTF-8',
            'User-Agent': 'Mozilla/5.0 UO-SDK-Client' if url == BIND_URL else
                          'com.huawei.hms.game/6.14.0.300 (Linux; Android 12) RestClient/7.0.6.300'
                          if url.startswith(PLAYER_URL + '?') else
                          'com.huawei.hwid/5.3.0.312 (Linux; Android 12) RestClient/5.3.0.312',
            'Authorization': str(int(time.time()*1000)), 'Accept-Encoding': 'identity'})
        try:
            with self.opener.open(request, timeout=15) as response:
                if response.code != 200:
                    raise NativeGameError('华为登录接口返回异常状态，已停止测试')
                raw = response.read(MAX_RESPONSE + 1)
        except (OSError, urllib.error.URLError) as exc:
            self.check_cancelled()
            reason = getattr(exc, 'reason', exc)
            if polling and isinstance(reason, (TimeoutError, socket.timeout)):
                return b'{}'
            raise NativeGameError('华为登录网络请求失败；请检查网络后重新测试') from None
        self.check_cancelled()
        if len(raw) > MAX_RESPONSE:
            raise NativeGameError('华为登录响应过大，已停止测试')
        return raw

    def json(self, url, fields, **kwargs):
        try:
            data = json.loads(self.fetch(url, fields, **kwargs))
        except (ValueError, UnicodeError):
            raise NativeGameError('登录接口返回格式异常，未取得有效凭据') from None
        if not isinstance(data, dict):
            raise NativeGameError('登录接口未返回有效对象')
        return data

    def create_qr(self):
        qr = self.json(QR_HOST + '/DimensionalCode/getqrInfo?' + QUERY,
                       dict(version='53000', appID='com.huawei.hwid', loginChannel='7000700',
                            reqClientType='701', confirmFlag='1', lang='zh_CN'))
        for key in ('content', 'qrCode', 'qrToken'):
            _value(qr, key)
        checked_url(qr['content'], qr=True)
        try:
            ttl = float(qr['expiredTime']) / 1000 - time.time()
        except (KeyError, ValueError, TypeError):
            raise NativeGameError('华为二维码缺少有效期，请重新测试') from None
        if ttl <= 0:
            raise NativeGameError('华为二维码已过期，请重新测试')
        return qr, time.monotonic() + min(ttl, 180)

    def wait_for_scan(self, qr, deadline):
        while time.monotonic() < deadline:
            self.check_cancelled()
            scanned = self.json(QR_HOST + '/DimensionalCode/async?' + QUERY,
                                dict(qrToken=qr['qrToken']), polling=True)
            if time.monotonic() >= deadline:
                break
            if all(scanned.get(key) for key in ('userID', 'userAccount', 'code')):
                if str(scanned.get('siteID', '1')) != '1':
                    raise NativeGameError('本次扫码返回的帐号区域尚未适配，请使用游戏内登录验证')
                return scanned
            # Stop on explicit errors; unknown pending statuses never become success.
            code = str(scanned.get('resultCode', scanned.get('errorCode', '0')))
            # 103000200 is the unscanned response observed from the official
            # endpoint on 2026-10-19. Other errors must not silently loop forever.
            if code not in ('', '0', '103000200'):
                code = code if re.fullmatch(r'-?[0-9]{1,12}', code) else '未知'
                raise NativeGameError(f'华为扫码未完成（代码 {code}），请重新生成二维码')
            self.stop_event.wait(min(1.5, max(0, deadline - time.monotonic())))
        raise NativeGameError('华为二维码已过期；请重新点击测试并在手机上确认登录')

    def service_token(self, qr, scanned):
        root = ET.Element('LoginByQrCodeReq')
        fields = dict(version='53000', accountType=str(scanned.get('accountType', '0')),
                      userAccount=_value(scanned, 'userAccount'), userID=_value(scanned, 'userID'),
                      qrCode=qr['qrCode'], qrSiteID='1', code=_value(scanned, 'code'),
                      appID='com.huawei.hwid', reqClientType='7', loginChannel='7000000',
                      osVersion=str(self.profile.get('android', '12')), plmn='', uuid=self.device_uuid,
                      languageCode='zh_CN', deviceSecure='0', mainAcctLogin='1', clientID='', riskToken='')
        for key, value in fields.items():
            ET.SubElement(root, key).text = value
        device = ET.SubElement(root, 'deviceInfo')
        for key, value in dict(deviceID=self.device_uuid, deviceType='6', terminalType='Android').items():
            ET.SubElement(device, key).text = value
        ET.SubElement(root, 'loginType').text = '1'
        raw = self.fetch(ACCOUNT_HOST + '/AccountServer/IDM/loginByQrCode?' + QUERY,
                         ET.tostring(root, encoding='utf-8', xml_declaration=True), xml=True)
        try:
            if b'<!DOCTYPE' in raw or b'<!ENTITY' in raw:
                raise ValueError('DTD is not supported')
            result = ET.fromstring(raw)
            token = result.findtext('.//serviceToken')
            return _value({'serviceToken': token}, 'serviceToken')
        except (ET.ParseError, ValueError):
            raise NativeGameError('华为未确认本次扫码登录；请在手机上完成验证后重试') from None

    def game_player(self, service_token):
        transformed = service_token[:20] + hashlib.sha256((service_token + ':' + PACKAGE).encode()).hexdigest()
        token = self.json(TOKEN_URL + '?' + urllib.parse.urlencode(dict(client_id=APP_ID, sdkVersion='61400300')),
                         dict(grant_type='service_token', service_token=transformed, scope='openid',
                              device_type='6', package_name=PACKAGE, siteId='1',
                              device_id=self.device_uuid.replace('-', '')[:16], need_code='true', client_id=APP_ID))
        access_token = _value(token, 'access_token')
        fields = dict(method='client.hms.gs.getGameAuthSign', accessToken=access_token,
                      extraBody='json=' + json.dumps({'appId': APP_ID}, separators=(',', ':')),
                      gamePopTime='0', idType='2', hmsSdkVersionCode='61400300', hmsSdkVersionName='6.14.0.300',
                      hmsApkVersionName='6.14.0.302', hmsApkVersionCode='61400302', kitver='61400300',
                      thirdAppVersion=str(self.profile.get('version', '11.7.2')), clientPackage='com.huawei.gamebox',
                      locale='zh_CN', timeZone='Asia/Shanghai', serviceType='47', odm='0', countryCode='CN',
                      deviceIdType='4', deviceId=hashlib.sha256(self.device_uuid.encode()).hexdigest(),
                      brand=str(self.profile.get('brand', '')), manufacturer=str(self.profile.get('brand', '')),
                      phoneType=str(self.profile.get('model', '')), androidVersion=str(self.profile.get('android', '12')))
        try:
            player = self.json(PLAYER_URL, fields)
            for key in ('playerId', 'gameAuthSign', 'ts'):
                _value(player, key)
            return player
        finally:
            token.clear()
            fields.clear()

    def exchange(self, player):
        fields = signed_bind_fields(player)
        try:
            data = self.json(BIND_URL, fields)
            nested = data.get('data')
            if str(data.get('code')) != '0' or data.get('verify_url') or (
                    isinstance(nested, dict) and nested.get('verify_url')):
                code = str(data.get('code', ''))
                code = code if re.fullmatch(r'-?[0-9]{1,10}', code) else '未知'
                raise NativeGameError(f'华为联运凭据转换未通过（代码 {code}）；可能需要在游戏内完成授权或实名验证')
            if ((data.get('channel_id') is not None and str(data['channel_id']) != '25') or
                    (data.get('channel_user_id') is not None and str(data['channel_user_id']) != str(player['playerId']))):
                raise NativeGameError('联运返回的渠道或帐号不一致，已停止测试')
            uid, key = _value(data, 'user_id'), _value(data, 'session_id')
            if not re.fullmatch(r'[0-9]{1,64}', uid):
                raise NativeGameError('联运接口未返回有效游戏 uid')
            return dict(uid=uid, access_key=key)
        finally:
            fields.clear()

    def login(self):
        if self._used or self._closed:
            raise NativeGameError('每次华为扫码测试必须使用全新会话')
        self._used = True
        qr, scanned, player = {}, {}, {}
        try:
            if self.qr_presenter is None:
                raise NativeGameError('当前页面没有配置二维码显示窗口')
            self.progress('platform', 'running', '正在向华为获取本次登录二维码')
            qr, deadline = self.create_qr()
            self.qr_presenter(qr_png(qr['content']), deadline)
            self.progress('platform', 'running', '请用已登录华为帐号的手机扫码，并在手机上确认登录')
            scanned = self.wait_for_scan(qr, deadline)
            token = self.service_token(qr, scanned)
            self.check_cancelled()
            self.progress('platform', 'passed', '华为已确认本次扫码登录；正在验证游戏授权')
            self.qr_presenter(None, 0)
            self.progress('authorization', 'running', '正在获取公主连结华为渠道的玩家签名')
            player = self.game_player(token)
            token = ''
            self.progress('authorization', 'passed', '华为已返回此游戏的玩家签名，尚待联运验证')
            self.progress('exchange', 'running', '正在验证华为玩家签名并换取公主连结凭据')
            result = self.exchange(player)
            self.check_cancelled()
            self.progress('exchange', 'passed', '联运接口已返回游戏凭据，尚待游戏服务器验证')
            return result
        finally:
            for data in (qr, scanned, player):
                data.clear()
            token = ''
            if self.qr_presenter is not None:
                self.qr_presenter(None, 0)
            self.close()

    def close(self):
        self.cookies.clear()
        self.device_uuid = ''
        self._closed = True
