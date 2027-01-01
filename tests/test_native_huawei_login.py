"""QR protocol fixtures are synthetic; these do not prove live game login."""
import hashlib
import io
import json
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import cv2
import numpy as np

from native_game_session import NativeGameError
from native_huawei_login import (APP_ID, PACKAGE, BIND_URL, UO_APP_KEY, HuaweiQrLogin,
                                 checked_url, qr_png, signed_bind_fields)


PROFILE = dict(server_id='cn-huawei', package_name=PACKAGE, version='11.7.2',
               android='12', brand='fixture', model='fixture-model')
QR_CONTENT = 'https://id1.cloud.huawei.com/qrcode/login.jsp?ticket=private-qr-content'
ST = 'private-service-token-0123456789'
PLAYER = dict(playerId='private-player-id', gameAuthSign='private-player-signature', ts='1792390000000')


class Response(io.BytesIO):
    code = 200


class ProtocolFixture:
    def __init__(self, overrides=None):
        self.requests = []
        self.overrides = overrides or {}

    def open(self, request, timeout):
        path = urlsplit(request.full_url).path
        self.requests.append(request)
        result = {
            '/DimensionalCode/getqrInfo': dict(content=QR_CONTENT, qrCode='private-qr-code',
                qrToken='private-qr-token', expiredTime=int((time.time()+180)*1000)),
            '/DimensionalCode/async': dict(userID='private-user-id', userAccount='private-user-name',
                code='private-scan-code', siteID='1'),
            '/AccountServer/IDM/loginByQrCode': f'<R><serviceToken>{ST}</serviceToken></R>'.encode(),
            '/oauth2/v3/silent_token': dict(access_token='private-access-token'),
            '/gameservice/api/gbClientApi': PLAYER,
            '/api/client/bind.session': dict(code=0, channel_id=25, channel_user_id=PLAYER['playerId'],
                user_id=12345, session_id='private-game-access-key'),
        }[path]
        if path in self.overrides:
            result = self.overrides[path]
            if callable(result):
                result = result(request)
            if isinstance(result, Exception):
                raise result
        return Response(result if isinstance(result, bytes) else json.dumps(result).encode())


class HuaweiQrTests(unittest.TestCase):
    def client(self, fixture=None, cancel=None):
        self.fixture = fixture or ProtocolFixture()
        self.events, self.qrs = [], []
        self.cancel = cancel or threading.Event()
        return HuaweiQrLogin(PROFILE, opener=self.fixture, stop_event=self.cancel,
            progress=lambda *args: self.events.append(args),
            qr_presenter=lambda *args: self.qrs.append(args))

    def test_fresh_scan_is_bound_to_pcr_then_uo_and_never_persisted(self):
        client = self.client()
        with patch('native_credentials.load_credentials', side_effect=AssertionError('must not read stored accounts')):
            result = client.login()
        self.assertEqual(result, dict(uid='12345', access_key='private-game-access-key'))
        paths = [urlsplit(r.full_url).path for r in self.fixture.requests]
        self.assertEqual(paths, ['/DimensionalCode/getqrInfo', '/DimensionalCode/async',
            '/AccountServer/IDM/loginByQrCode', '/oauth2/v3/silent_token',
            '/gameservice/api/gbClientApi', '/api/client/bind.session'])
        fields = parse_qs(self.fixture.requests[3].data.decode())
        self.assertEqual(fields['package_name'], [PACKAGE])
        self.assertEqual(fields['client_id'], [APP_ID])
        self.assertEqual(fields['service_token'], [ST[:20] + hashlib.sha256((ST+':'+PACKAGE).encode()).hexdigest()])
        player_fields = parse_qs(self.fixture.requests[4].data.decode())
        self.assertEqual(json.loads(player_fields['extraBody'][0][5:]), {'appId': APP_ID})
        self.assertEqual(player_fields['thirdAppVersion'], ['11.7.2'])
        bind = parse_qs(self.fixture.requests[5].data.decode(), keep_blank_values=True)
        self.assertEqual(bind['channel_id'], ['25'])
        self.assertEqual(bind['channel_user_id'], [PLAYER['playerId']])
        self.assertEqual(bind['channel_token'], [PLAYER['gameAuthSign']])
        self.assertEqual(bind['huawei_timestamp'], [PLAYER['ts']])
        self.assertNotIn('private-', json.dumps(self.events))
        self.assertTrue(self.qrs[0][0].startswith(b'\x89PNG'))
        self.assertEqual(self.qrs[-1], (None, 0))
        self.assertEqual(client.device_uuid, '')
        self.assertEqual(len(client.cookies), 0)
        with self.assertRaisesRegex(NativeGameError, '全新'):
            client.login()

    def test_qr_image_roundtrips_without_sending_content_to_an_image_service(self):
        png = qr_png(QR_CONTENT)
        img = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        self.assertEqual(cv2.QRCodeDetector().detectAndDecode(img)[0], QR_CONTENT)

    def test_signing_uses_huawei_channel_and_timestamp_in_canonical_order(self):
        fields = signed_bind_fields(PLAYER, timestamp=123)
        signature = fields.pop('sign')
        expected = hashlib.md5((''.join(fields[k] for k in sorted(fields))+UO_APP_KEY).encode()).hexdigest()
        self.assertEqual(signature, expected)
        self.assertEqual(fields['channel_sdk_version'], '12.6.8')
        self.assertEqual(fields['auth_stats'], '0')
        self.assertEqual(fields['auth_info'], '')

    def test_wrong_package_and_non_official_urls_are_rejected(self):
        for profile in ({**PROFILE, 'server_id': 'cn-4399'}, {**PROFILE, 'package_name': 'other'}):
            with self.assertRaises(NativeGameError):
                HuaweiQrLogin(profile)
        for url in ('http://id1.cloud.huawei.com/qrcode/login.jsp',
                    'https://id1.cloud.huawei.com.evil.invalid/qrcode/login.jsp',
                    'https://user@id1.cloud.huawei.com/qrcode/login.jsp',
                    'https://id1.cloud.huawei.com:444/qrcode/login.jsp',
                    'https://uosdk.biligame.com/qrcode/login.jsp',
                    'https://id1.cloud.huawei.com/wrong'):
            with self.subTest(url=url), self.assertRaises(NativeGameError):
                checked_url(url, qr=True)

    def test_missing_or_wrong_channel_credentials_never_count_as_success(self):
        for path, result in (
            ('/AccountServer/IDM/loginByQrCode', b'<R/>'),
            ('/oauth2/v3/silent_token', {'error': 'not-authorized'}),
            ('/gameservice/api/gbClientApi', {'playerId': 'x'}),
            ('/api/client/bind.session', {'code': 1, 'message': ST}),
            ('/api/client/bind.session', {'code': 0, 'verify_url': 'https://example.com'}),
            ('/api/client/bind.session', {'code': 0, 'channel_id': 21}),
            ('/api/client/bind.session', {'code': 0, 'channel_user_id': 'different'}),
            ('/api/client/bind.session', {'code': 0, 'user_id': True, 'session_id': ST}),
        ):
            with self.subTest(path=path, result=result):
                client = self.client(ProtocolFixture({path: result}))
                with self.assertRaises(NativeGameError) as caught:
                    client.login()
                self.assertNotIn(ST, str(caught.exception))
                self.assertEqual(urlsplit(self.fixture.requests[-1].full_url).path, path)
                self.assertEqual(self.qrs[-1], (None, 0))
                self.assertFalse(any(e[:2] == ('exchange', 'passed') for e in self.events))

    def test_pending_scan_then_confirmed_scan_and_unknown_error(self):
        answers = iter([{'resultCode': '103000200'},
                        dict(userID='u', userAccount='a', code='c', siteID='1')])
        client = self.client(ProtocolFixture({'/DimensionalCode/async': lambda _r: next(answers)}))
        with patch.object(self.cancel, 'wait', return_value=False):
            self.assertEqual(client.wait_for_scan({'qrToken': 'q'}, time.monotonic()+10)['code'], 'c')
        client = self.client(ProtocolFixture({'/DimensionalCode/async': {'resultCode': '123456'}}))
        with self.assertRaisesRegex(NativeGameError, '123456'):
            client.wait_for_scan({'qrToken': 'q'}, time.monotonic()+10)

    def test_cancel_and_expiration_do_not_reach_token_exchange(self):
        cancel = threading.Event()
        cancel.set()
        client = self.client(cancel=cancel)
        with self.assertRaisesRegex(NativeGameError, '取消'):
            client.login()
        self.assertEqual(self.fixture.requests, [])
        client = self.client()
        with self.assertRaisesRegex(NativeGameError, '过期'):
            client.wait_for_scan({'qrToken': 'q'}, time.monotonic()-1)
        self.assertEqual(self.fixture.requests, [])

    def test_network_redirect_and_oversize_errors_do_not_expose_tokens(self):
        for value in (OSError(ST), HTTPError(BIND_URL, 302, ST, {}, None), b'x'*1_000_001):
            client = self.client(ProtocolFixture({'/DimensionalCode/getqrInfo': value}))
            with self.assertRaises(NativeGameError) as caught:
                client.login()
            self.assertNotIn(ST, str(caught.exception))
            self.assertEqual(len(self.fixture.requests), 1)

    def test_xml_escapes_scan_account_and_rejects_dtd(self):
        client = self.client()
        client.service_token({'qrCode': 'qr'}, {'userID': 'u', 'userAccount': 'a<&', 'code': 'c'})
        root = ET.fromstring(self.fixture.requests[0].data)
        self.assertEqual(root.findtext('userAccount'), 'a<&')
        client = self.client(ProtocolFixture({'/AccountServer/IDM/loginByQrCode':
            b'<!DOCTYPE R [<!ENTITY t "secret">]><R><serviceToken>&t;</serviceToken></R>'}))
        with self.assertRaises(NativeGameError):
            client.service_token({'qrCode': 'qr'}, {'userID': 'u', 'userAccount': 'a', 'code': 'c'})


if __name__ == '__main__':
    unittest.main()
