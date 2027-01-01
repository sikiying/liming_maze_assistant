import base64
import copy
from dataclasses import replace
import hashlib
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import unpad

from native_credentials import load_credentials, save_credentials
from account_tickets import AccountTicketStore
from native_game_session import NativeGameError, NativeGameSession, NativeNetworkError, encrypt_packet
from native_opening import AREA_TYPES, NativeOpeningClient, OpeningConfig, OpeningLimitReached, TicketReserveStop, find_routes, route_text, validate_map
from labyrinth_handoff import begin_handoff, record_opening
from labyrinth_protocol import PCR_API_IV, decode_pcr_api_body
from liming_maze_assistant import App


def full_map(difficulty=5):
    nodes = []
    for area, kinds in AREA_TYPES.items():
        if difficulty == 1 and area > 3:
            continue
        for column, kind in enumerate(kinds, 1):
            block = area * 10000 + column * 100 + 1
            nodes.append(dict(block_id=block, area=area, column=column, row=1, block_type=kind,
                              quest_id=(7700 + area) * 100000 + 101 if kind == 8 else 0,
                              next_block_id_list=[block + 100] if column < len(kinds) else []))
    return nodes


class ProtocolTests(unittest.TestCase):
    def test_each_login_and_pre_reroll_login_publishes_a_fresh_ticket_count_before_enter(self):
        account = dict(username='account-a')
        profile = dict(android_id='device', android='12', brand='test', version='11.7.2', model='model')
        with tempfile.TemporaryDirectory() as directory:
            store = AccountTicketStore(directory)
            updates, operations = [], []
            loads = iter([(87, 3), (82, 2), (0, 0)])
            def publish(count):
                store.save(account, count)
                updates.append(count)
            session = NativeGameSession(profile, on_ticket_update=publish)
            self.addCleanup(session.close)
            session._sdk_session = ('uid', 'key')
            def request(path, _fields, **_kwargs):
                operations.append(path)
                if path == 'source_ini/index?format=json':
                    return dict(server=['https://test.bilibiligame.net/'])
                if path == 'check/game_start':
                    return dict(now_tutorial=True)
                if path == 'load/index':
                    stock, received = next(loads)
                    return dict(user_info=dict(viewer_id=123),
                                item_list=[dict(type=2, id=99013, stock=stock)],
                                receive_labyrinth_passport_count=received)
                if path == 'labyrinth/enter':
                    self.assertEqual(store.count(account), 84)
                    return dict(enter_id=99, map_list=full_map())
                return {}
            with patch.object(session, '_request', side_effect=request):
                session.reconnect()
                self.assertEqual(store.count(account), 90)
                client = NativeOpeningClient(session, 'account-a')
                client.reroll(OpeningConfig(3, 5, 1),
                              on_submitted=lambda: self.assertEqual(store.count(account), 84))
                self.assertEqual(updates, [90, 84])
                self.assertLess(operations.index('load/index'), operations.index('labyrinth/enter'))
                session.reconnect()
                self.assertEqual(store.count(account), 0)
                session.release_to_game()
                self.assertEqual(AccountTicketStore(directory).count(account), 0)

    @patch.dict(os.environ, LIMING_BILI_RES_KEY='fixture-bili-key')
    def test_reconnect_discards_idle_socket_and_recovers_bootstrap_disconnect(self):
        profile = dict(android_id='device', android='12', brand='test', version='11.7.2', model='model')
        session = NativeGameSession(profile)
        session._sdk_session = ('test-uid', 'test-key')
        stale = Mock()
        session._connections[urlsplit(session.server).hostname] = stale
        calls, connections = [], []
        def connect(*args, **kwargs):
            connection = Mock()
            connections.append(connection)
            def response():
                path = connection.request.call_args.args[1].split('?')[0].strip('/')
                calls.append(path)
                if len(calls) == 1:
                    raise http.client.RemoteDisconnected('remote closed idle connection')
                data = {
                    'source_ini/index': {'server': ['https://test.bilibiligame.net/']},
                    'check/game_start': {'now_tutorial': True},
                    'load/index': {'user_info': {'viewer_id': 123}},
                }.get(path, {})
                result = Mock(status=200)
                result.read.return_value = json.dumps({'data': data, 'data_headers': {'result_code': 1}}).encode()
                result.getheader.return_value = ''
                return result
            connection.getresponse.side_effect = response
            return connection
        with patch('native_game_session.http.client.HTTPSConnection', side_effect=connect), \
             patch('native_game_session.time.sleep') as sleep:
            session.reconnect()
        stale.close.assert_called_once()
        stale.request.assert_not_called()
        connections[0].close.assert_called_once()
        self.assertEqual(calls[:2], ['source_ini/index', 'source_ini/index'])
        self.assertEqual(calls.count('tool/sdk_login'), 1)
        sleep.assert_called_once_with(0.5)
        self.assertTrue(session.logged_in)
        self.assertEqual(session.viewer_id, 123)
        self.assertEqual(session._sdk_session, ('test-uid', 'test-key'))
        session.release_to_game()

    def test_bootstrap_reads_have_bounded_retries(self):
        for path in ('source_ini/index?format=json', 'source_ini/get_maintenance_status?format=json'):
            with self.subTest(path=path):
                transport = Mock(side_effect=NativeNetworkError('RemoteDisconnected'))
                session = NativeGameSession({}, transport=transport)
                with patch('native_game_session.time.sleep') as sleep:
                    with self.assertRaisesRegex(NativeNetworkError, path.split('?')[0]):
                        session._read_request(path, {}, plain=True)
                self.assertEqual(transport.call_count, 3)
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.5, 1.0])

    def test_stop_during_bootstrap_retry_sends_no_second_request(self):
        stop = threading.Event()
        def cancel(_delay):
            stop.set()
            return True
        transport = Mock(side_effect=NativeNetworkError('RemoteDisconnected'))
        session = NativeGameSession({}, transport=transport, stop_event=stop)
        with patch.object(stop, 'wait', side_effect=cancel):
            with self.assertRaisesRegex(NativeGameError, '已停止'):
                session._read_request('source_ini/index?format=json', {}, plain=True)
        transport.assert_called_once()

    def test_mutations_cannot_use_read_retry_helper(self):
        transport = Mock()
        session = NativeGameSession({}, transport=transport)
        for path in ('labyrinth/enter', 'labyrinth/retire', 'tool/sdk_login'):
            with self.assertRaisesRegex(NativeGameError, '不允许自动重放'):
                session._read_request(path, {})
        transport.assert_not_called()

    def test_http_rejections_are_not_treated_as_retryable_disconnects(self):
        for status, transient in ((401, False), (403, False), (408, True), (429, True), (502, True)):
            with self.subTest(status=status):
                response = Mock(status=status)
                response.read.return_value = b'{}'
                connection = Mock()
                connection.getresponse.return_value = response
                with patch('native_game_session.http.client.HTTPSConnection', return_value=connection):
                    session = NativeGameSession({})
                    with self.assertRaises(NativeGameError) as error:
                        session._http('https://test.bilibiligame.net/source_ini/index', b'{}', {})
                self.assertEqual(isinstance(error.exception, NativeNetworkError), transient)
                connection.close.assert_called_once()

    def test_https_connection_is_reused_and_closed_on_handoff(self):
        response = Mock(status=200)
        response.read.return_value=b'{}'
        response.getheader.return_value=''
        connection=Mock()
        connection.getresponse.return_value=response
        with patch('native_game_session.http.client.HTTPSConnection',return_value=connection) as factory:
            session=NativeGameSession({})
            for _ in range(2):
                session._http('https://test.bilibiligame.net/labyrinth/top',b'{}',{})
            factory.assert_called_once()
            self.assertEqual(connection.request.call_count,2)
            session.release_to_game()
            connection.close.assert_called_once()

    def test_read_retries_once_but_enter_is_never_replayed(self):
        for endpoint, expected_calls in (('labyrinth/top',2),('labyrinth/resume',2),('labyrinth/enter',1),('labyrinth/retire',1)):
            transport=Mock(side_effect=[NativeNetworkError('temporary network loss'),
                           b'{"data":{},"data_headers":{"result_code":1}}'])
            session=NativeGameSession({},transport=transport)
            session.logged_in=True
            with patch('native_game_session.time.sleep'):
                if endpoint in ('labyrinth/top', 'labyrinth/resume'):
                    self.assertEqual(session.request(endpoint),{})
                else:
                    with self.assertRaises(NativeNetworkError):
                        session.request(endpoint)
            self.assertEqual(transport.call_count,expected_calls)

    def test_cancelled_session_sends_no_request(self):
        stop=threading.Event(); stop.set()
        transport=Mock()
        session=NativeGameSession({},transport=transport,stop_event=stop)
        session.logged_in=True
        with self.assertRaises(NativeGameError):
            session.request('labyrinth/enter')
        transport.assert_not_called()

    def test_packet_roundtrip_and_separately_encrypted_viewer(self):
        key = b'1234567890abcdef1234567890abcdef'
        decoded = decode_pcr_api_body(encrypt_packet({'enter_id': 42}, 12345, key))
        self.assertEqual(decoded['enter_id'], 42)
        viewer = base64.b64decode(decoded['viewer_id'])
        self.assertEqual(unpad(AES.new(viewer[-32:], AES.MODE_CBC, PCR_API_IV).decrypt(viewer[:-32]), 16), b'12345')

    def test_login_rsa_signature_sid_and_game_session_release(self):
        key = RSA.generate(1024)
        paths = []
        def transport(url, body, headers):
            path = urlsplit(url).path.strip('/')
            paths.append(path)
            if 'api/client/' in path:
                fields = {k: v[0] for k,v in parse_qs(body.decode(), keep_blank_values=True).items()}
                sig = fields.pop('sign')
                self.assertEqual(sig, hashlib.md5((''.join(fields[k] for k in sorted(fields)) + NativeGameSession.SDK_SIGN_SECRET).encode()).hexdigest())
                if path.endswith('/rsa'):
                    return json.dumps({'code':0,'hash':'salt','rsa_key':key.publickey().export_key().decode()}).encode()
                self.assertEqual(PKCS1_v1_5.new(key).decrypt(base64.b64decode(fields['pwd']), b'bad'), b'saltprivate-password')
                self.assertNotIn(b'private-password', body)
                return b'{"code":0,"uid":"uid-secret","access_key":"access-secret"}'
            data = {}
            if path == 'source_ini/index':
                data = {'server':['https://test.bilibiligame.net/']}
            elif path == 'tool/sdk_login':
                self.assertEqual(decode_pcr_api_body(body)['access_key'], 'access-secret')
            elif path == 'check/game_start':
                self.assertEqual(headers['SID'], hashlib.md5(b'sid-secretc!SID!n').hexdigest())
                data = {'now_tutorial':True}
            elif path == 'load/index':
                data = {'user_info':{'viewer_id':12345}}
            return json.dumps({'data':data,'data_headers':{'sid':'sid-secret','viewer_id':12345,'result_code':1}}).encode()
        p = dict(android_id='device', apk_sign='sign', abis='x86_64', version_code='352', android='12',
                 brand='brand', version='11.7.2', model='model')
        session = NativeGameSession(p, transport=transport)
        session.login('test-user', 'private-password')
        self.assertTrue(session.logged_in)
        self.assertEqual(paths[-1], 'load/index')
        session.release_to_game()
        self.assertFalse(session.logged_in)
        self.assertEqual(session.headers, {})
        with self.assertRaises(NativeGameError):
            session.request('labyrinth/top')

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI')
    def test_saved_credentials_are_encrypted_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'credentials.dpapi'
            save_credentials('test', 'test-user', 'private-password', path=path)
            self.assertNotIn(b'private-password', path.read_bytes())
            self.assertEqual(load_credentials(path)['test']['password'], 'private-password')


class NativePreparationRecoveryTests(unittest.TestCase):
    def app(self, session, stop, progress_path):
        client = NativeOpeningClient(session, 'test')
        def reroll(**kwargs):
            kwargs.pop('account_alias')
            return client.reroll(OpeningConfig(3, 5, 3), **kwargs)
        return SimpleNamespace(
            autopcr_page=SimpleNamespace(is_native=True, run_configured_reroll=Mock(side_effect=reroll)),
            _opening_backend_label=lambda page: '内置直连',
            _native_reroll_stop_event=stop, _autopcr_handoff_progress_path=progress_path,
            _autopcr_handoff_account_alias='test', _queue_log_line=Mock(), _queue_operation_status=Mock(),
        )

    def session(self, responses):
        return SimpleNamespace(request=Mock(side_effect=responses), reconnect=Mock(), release_to_game=Mock(),
                               viewer_id=123, logged_in=True, _sdk_session=('uid', 'key'))

    def test_prepare_disconnects_recover_and_submit_only_one_opening(self):
        session = self.session([{}, {'enter_id': 42, 'map_list': full_map()}])
        session.reconnect.side_effect = [NativeNetworkError('source_ini/index：RemoteDisconnected'),
                                         NativeNetworkError('tool/sdk_login：RemoteDisconnected'), None]
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        with tempfile.TemporaryDirectory() as directory:
            app = self.app(session, stop, Path(directory) / 'progress.json')
            App._autopcr_reroll_worker(app)
        self.assertTrue(app._autopcr_reroll_done)
        self.assertEqual(app._autopcr_recovery_phase, 'wait_route')
        self.assertFalse(app._autopcr_reroll_in_progress)
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [5, 15])
        self.assertEqual([c.args[0] for c in session.request.call_args_list], ['labyrinth/top', 'labyrinth/enter'])
        self.assertEqual(session.release_to_game.call_count, 3)
        self.assertTrue(any('尚未提交开局请求' in c.args[0] for c in app._queue_log_line.call_args_list))

    def test_continuous_prepare_disconnects_back_off_and_stop_without_submit(self):
        session = self.session([])
        session.reconnect.side_effect = NativeNetworkError('source_ini/index：RemoteDisconnected')
        stop = threading.Event()
        waits = []
        def wait(delay):
            waits.append(delay)
            if len(waits) == 5:
                stop.set()
            return stop.is_set()
        app = self.app(session, stop, Path('unused-progress.json'))
        with patch.object(stop, 'wait', side_effect=wait):
            App._autopcr_reroll_worker(app)
        self.assertEqual(waits, [5, 15, 30, 60, 60])
        self.assertEqual(app._autopcr_recovery_phase, 'none')
        self.assertFalse(app._autopcr_reroll_handled)
        self.assertFalse(app._autopcr_reroll_in_progress)
        self.assertIn('已停止', app._autopcr_reroll_error)
        session.request.assert_not_called()
        self.assertEqual(app._native_reroll_network_wait_status, '')

    def test_disconnect_after_enter_never_restarts_whole_reroll(self):
        session = self.session([{}, NativeNetworkError('enter response lost'),
                                NativeNetworkError('top unavailable'),
                                {'enter_id': 42, 'guild_id': 3, 'difficulty': 5},
                                {'block_id': 10101, 'map_list': full_map()}])
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        with tempfile.TemporaryDirectory() as directory:
            app = self.app(session, stop, Path(directory) / 'progress.json')
            def wait(delay):
                if delay == 5:
                    self.assertIn('不重复提交进入', app._native_reroll_network_wait_status)
                    self.assertFalse(getattr(app, '_autopcr_reroll_done', False))
                return False
            stop.wait.side_effect = wait
            App._autopcr_reroll_worker(app)
        app.autopcr_page.run_configured_reroll.assert_called_once()
        self.assertTrue(app._autopcr_reroll_done)
        self.assertEqual(app._autopcr_recovery_phase, 'wait_route')
        self.assertEqual([c.args[0] for c in session.request.call_args_list],
                         ['labyrinth/top', 'labyrinth/enter', 'labyrinth/top', 'labyrinth/top', 'labyrinth/resume'])
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [0.5, 5, 0.5])
        self.assertNotIn('结果未能确认', str(app._queue_log_line.call_args_list))
        session.reconnect.assert_called_once()

    def test_permanent_preparation_error_requires_correction_and_is_not_handoff_error(self):
        session = self.session([])
        session.reconnect.side_effect = NativeGameError('登录凭据已失效')
        stop = Mock(is_set=Mock(return_value=False))
        app = self.app(session, stop, Path('unused-progress.json'))
        App._autopcr_reroll_worker(app)
        stop.wait.assert_not_called()
        session.request.assert_not_called()
        self.assertFalse(app._autopcr_reroll_handled)
        self.assertEqual(app._autopcr_recovery_phase, 'preparation_error')
        handled, status = App._handle_autopcr_recovery(app, 'device-a', None, {})
        self.assertTrue(handled)
        self.assertIn('登录凭据已失效', status)
        self.assertIn('尚未提交', status)
        self.assertNotIn('交接失败', status)

    def test_confirmed_limit_is_reported_without_unknown_result_or_handoff_failure(self):
        stop = threading.Event()
        app = self.app(self.session([]), stop, Path('unused-progress.json'))
        def limit(**kwargs):
            kwargs['on_submitted']()
            raise OpeningLimitReached(2000, 2000, 42)
        app.autopcr_page.run_configured_reroll.side_effect = limit
        App._autopcr_reroll_worker(app)
        self.assertTrue(app._autopcr_reroll_handled)
        self.assertFalse(app._autopcr_reroll_done)
        self.assertFalse(app._autopcr_reroll_in_progress)
        self.assertEqual(app._autopcr_recovery_phase, 'reroll_limit')
        self.assertEqual(app._autopcr_pending_route_text, '')
        handled, status = App._handle_autopcr_recovery(app, 'device-a', None, {})
        self.assertTrue(handled)
        self.assertIn('2000', status)
        self.assertIn('已保留', status)
        self.assertNotIn('交接失败', status)
        self.assertNotIn('结果未能确认', str(app._queue_log_line.call_args_list))

    def test_enabling_continuous_mode_after_limit_resumes_monitor_once(self):
        stop = threading.Event()
        app = self.app(self.session([]), stop, Path('unused-progress.json'))
        app.stop_event = stop
        app._autopcr_recovery_phase = 'reroll_limit'
        app._autopcr_reroll_handled = True
        app.autopcr_page._native_snapshot = {'native_reroll_until_found': False}
        def start(reason):
            self.assertFalse(app._autopcr_reroll_handled)
            app._autopcr_recovery_phase = 'none'
            return True
        app._start_autopcr_reroll = Mock(side_effect=start)
        App._handle_autopcr_recovery(app, 'device-a', None, {})
        app._start_autopcr_reroll.assert_not_called()
        app.autopcr_page._native_snapshot['native_reroll_until_found'] = True
        handled, status = App._handle_autopcr_recovery(app, 'device-a', None, {})
        self.assertTrue(handled)
        self.assertIn('继续刷开局', status)
        App._handle_autopcr_recovery(app, 'device-a', None, {})
        app._start_autopcr_reroll.assert_called_once()

    def test_stopped_monitor_does_not_resume_after_limit(self):
        stop = threading.Event(); stop.set()
        app = SimpleNamespace(_autopcr_recovery_phase='reroll_limit', stop_event=stop,
            autopcr_page=SimpleNamespace(is_native=True, _native_snapshot={'native_reroll_until_found': True}),
            _start_autopcr_reroll=Mock())
        App._handle_autopcr_recovery(app, 'device-a', None, {})
        app._start_autopcr_reroll.assert_not_called()

    def test_ticket_stop_ends_monitor_and_reports_status_without_retry_or_handoff(self):
        session = self.session([{}])
        session.labyrinth_ticket_count = 0
        app = self.app(session, threading.Event(), Path('unused-progress.json'))
        app._active_serial = 'device-a'
        app.monitor_thread = Mock(is_alive=Mock(return_value=True))
        app.stop_event = threading.Event()
        app.stop_monitor = Mock()
        app.autopcr_page.status_var = Mock()
        App._autopcr_reroll_worker(app)
        self.assertTrue(app.stop_event.is_set())
        self.assertFalse(app._autopcr_reroll_result_pending)
        self.assertEqual(app._autopcr_recovery_phase, 'none')
        self.assertFalse(app._autopcr_reroll_in_progress)
        self.assertTrue(app._autopcr_reroll_handled)
        App._consume_ticket_stop_ui(app)
        App._consume_ticket_stop_ui(app)
        app.stop_monitor.assert_called_once()
        self.assertEqual(app._ticket_stop_notice[0], '已保留票数')
        self.assertIn('当前票数 0 张', app.autopcr_page.status_var.set.call_args.args[0])

    def test_monitor_limit_wait_does_not_depend_on_screenshots_or_page_recognition(self):
        stop = threading.Event()
        app = SimpleNamespace(stop_event=stop, _labyrinth_capture_mode=lambda: 'proxy',
            _check_labyrinth_proxy_health=Mock(), _autopcr_recovery_phase='reroll_limit',
            autopcr_page=SimpleNamespace(is_native=True, _native_snapshot={'native_reroll_until_found': False}),
            _queue_operation_status=Mock(side_effect=lambda status: stop.set()),
            capture=SimpleNamespace(screenshot=Mock(side_effect=AssertionError('must not scan while waiting'))))
        app._handle_autopcr_recovery = lambda *args: App._handle_autopcr_recovery(app, *args)
        app._ensure_monitor_startup_restart = lambda *args: App._ensure_monitor_startup_restart(app, *args)
        with patch('liming_maze_assistant.time.monotonic', return_value=100):
            App._monitor_worker(app, 'device-a', 500)
        app.capture.screenshot.assert_not_called()
        app._queue_operation_status.assert_called_once()
        self.assertIn('次数上限', app._queue_operation_status.call_args.args[0])


class OpeningTests(unittest.TestCase):
    def config(self):
        return OpeningConfig(3, 5, 3, perfect_start=True, third_type='遗物')

    def session(self, request):
        return SimpleNamespace(request=Mock(side_effect=request), reconnect=Mock(), release_to_game=Mock(),
                               viewer_id=123, logged_in=True, _sdk_session=('uid','key'))

    def test_new_opening_checks_the_balance_from_this_reconnect_before_submitting(self):
        for balance, reserve, expected in ((5, 5, '已保留票数'), (2, 5, '已保留票数'),
                                           (0, 0, '已保留票数'), (None, 3, '票数待确认'),
                                           (7, 'bad', '保留票数无效')):
            with self.subTest(balance=balance, reserve=reserve):
                session = self.session([{}])
                session.labyrinth_ticket_count = 100
                session.reconnect.side_effect = lambda: setattr(session, 'labyrinth_ticket_count', balance)
                submitted = Mock()
                with self.assertRaises(TicketReserveStop) as stopped:
                    NativeOpeningClient(session, 'test').reroll(self.config(), on_submitted=submitted,
                                                                reserved_tickets=lambda: reserve)
                self.assertEqual(stopped.exception.label, expected)
                submitted.assert_not_called()
                session.request.assert_called_once_with('labyrinth/top')
                session.release_to_game.assert_called_once()

    def test_last_spendable_ticket_can_reroll_and_next_run_stops_at_reserve(self):
        bad = full_map()
        bad[1]['block_type'] = 5
        session = self.session([{}, dict(enter_id=1, map_list=bad), {}, dict(enter_id=2, map_list=full_map()), {}])
        balance = iter((4, 3))
        session.reconnect.side_effect = lambda: setattr(session, 'labyrinth_ticket_count', next(balance))
        client = NativeOpeningClient(session, 'test')
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        self.assertEqual(client.reroll(self.config(), reserved_tickets=lambda: 3, stop_event=stop)['enter_id'], 2)
        with self.assertRaises(TicketReserveStop):
            client.reroll(self.config(), reserved_tickets=lambda: 3)
        self.assertEqual([call.args[0] for call in session.request.call_args_list],
                         ['labyrinth/top', 'labyrinth/enter', 'labyrinth/retire', 'labyrinth/enter', 'labyrinth/top'])

    def test_reusing_an_already_paid_opening_does_not_spend_another_ticket(self):
        session = self.session([dict(enter_id=42, guild_id=3, difficulty=5),
                                dict(block_id=10101, map_list=full_map())])
        session.labyrinth_ticket_count = 3
        result = NativeOpeningClient(session, 'test').reroll(self.config(), reserved_tickets=lambda: 3)
        self.assertEqual(result['enter_id'], 42)
        self.assertEqual([call.args[0] for call in session.request.call_args_list],
                         ['labyrinth/top', 'labyrinth/resume'])

    def test_replacing_an_existing_opening_at_reserve_checks_the_actual_refund(self):
        bad = full_map()
        bad[1]['block_type'] = 5
        for refunded_balance in (3, 4):
            with self.subTest(refunded_balance=refunded_balance):
                session = self.session([dict(enter_id=10, guild_id=3, difficulty=5),
                                        dict(block_id=10101, map_list=bad), {}, dict(enter_id=11, map_list=full_map())])
                counts = iter((3, refunded_balance))
                session.reconnect.side_effect = lambda: setattr(session, 'labyrinth_ticket_count', next(counts))
                client = NativeOpeningClient(session, 'test')
                config = replace(self.config(), until_found=True)
                if refunded_balance == 4:
                    self.assertEqual(client.reroll(config, reserved_tickets=lambda: 3)['enter_id'], 11)
                else:
                    with self.assertRaises(TicketReserveStop):
                        client.reroll(config, reserved_tickets=lambda: 3)
                requests = [call.args[0] for call in session.request.call_args_list]
                self.assertEqual(requests.count('labyrinth/retire'), 1)
                self.assertEqual(requests.count('labyrinth/enter'), int(refunded_balance > 3))

    def test_continuous_mode_is_opt_in_in_saved_settings(self):
        settings = dict(guild_id='3', difficulty='5', max_count='2000')
        self.assertFalse(OpeningConfig.from_settings(settings).until_found)
        for value, expected in ((True, True), (False, False), ('false', False), ('true', True)):
            settings['native_reroll_until_found'] = value
            self.assertEqual(OpeningConfig.from_settings(settings).until_found, expected)

    def test_continuous_mode_can_succeed_on_2001st_opening(self):
        bad = full_map(); bad[1]['block_type'] = 5
        entered = 0
        def request(path, fields=None):
            nonlocal entered
            if path == 'labyrinth/enter':
                entered += 1
                return {'enter_id': entered, 'map_list': full_map() if entered == 2001 else bad}
            return {}
        session = self.session(request)
        progress, submitted = Mock(), Mock()
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        result = NativeOpeningClient(session, 'test').reroll(
            replace(self.config(), max_count=2000, until_found=True), stop_event=stop,
            progress=progress, on_submitted=submitted)
        self.assertEqual(result['attempt'], 2001)
        self.assertEqual(result['enter_id'], 2001)
        self.assertEqual([c.args[0] for c in session.request.call_args_list].count('labyrinth/retire'), 2000)
        self.assertEqual(session.request.call_args.args[0], 'labyrinth/enter')
        self.assertIn('2001 次（持续刷取）', progress.call_args.args[0])
        submitted.assert_called_once()
        session.release_to_game.assert_called_once()

    def test_finite_limit_preserves_last_opening_and_records_confirmed_outcome(self):
        bad = full_map(); bad[1]['block_type'] = 5
        entered = 0
        def request(path, fields=None):
            nonlocal entered
            if path == 'labyrinth/enter':
                entered += 1
                return {'enter_id': entered, 'map_list': bad}
            return {}
        session = self.session(request)
        client = NativeOpeningClient(session, 'test')
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        with self.assertRaises(OpeningLimitReached) as error:
            client.reroll(self.config(), stop_event=stop)
        self.assertEqual((error.exception.attempts, error.exception.limit, error.exception.enter_id), (3, 3, 3))
        self.assertEqual([c.args[0] for c in session.request.call_args_list].count('labyrinth/retire'), 2)
        self.assertEqual(session.request.call_args.args[0], 'labyrinth/enter')
        self.assertEqual(client.last_result['status'], '达到次数上限')
        session.release_to_game.assert_called_once()

    def test_continuous_switch_can_change_in_a_running_task(self):
        for enable in (True, False):
            with self.subTest(enable=enable):
                mode = not enable
                bad = full_map(); bad[1]['block_type'] = 5
                entered = 0
                def request(path, fields=None):
                    nonlocal entered, mode
                    if path == 'labyrinth/enter':
                        entered += 1
                        if entered == (2 if enable else 3):
                            mode = enable
                        return {'enter_id': entered, 'map_list': full_map() if enable and entered == 3 else bad}
                    return {}
                session = self.session(request)
                stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
                client = NativeOpeningClient(session, 'test')
                kwargs = dict(stop_event=stop, until_found=lambda: mode)
                if enable:
                    result = client.reroll(replace(self.config(), max_count=2), **kwargs)
                    self.assertEqual(result['attempt'], 3)
                else:
                    with self.assertRaises(OpeningLimitReached) as error:
                        client.reroll(replace(self.config(), max_count=2, until_found=True), **kwargs)
                    self.assertEqual(error.exception.attempts, 3)
                self.assertEqual(session.request.call_args.args[0], 'labyrinth/enter')

    def test_continuous_mode_continues_retained_unstarted_bad_opening(self):
        bad = full_map(); bad[1]['block_type'] = 5
        events = []
        responses = iter([{'enter_id': 42, 'guild_id': 3, 'difficulty': 5},
                          {'block_id': 10101, 'map_list': bad}, {},
                          {'enter_id': 43, 'map_list': full_map()}])
        def request(path, fields=None):
            events.append(path)
            return next(responses)
        session = self.session(request)
        result = NativeOpeningClient(session, 'test').reroll(replace(self.config(), until_found=True),
            on_submitted=lambda: events.append('submitted'))
        self.assertEqual(result['enter_id'], 43)
        self.assertEqual(events, ['labyrinth/top', 'labyrinth/resume', 'submitted', 'labyrinth/retire', 'labyrinth/enter'])
        self.assertEqual(session.request.call_args_list[2].args[1], {'enter_id': 42})

    def test_continuous_mode_preserves_progressed_or_different_config_opening(self):
        bad = full_map(); bad[1]['block_type'] = 5
        for block, guild, difficulty in ((10201, 3, 5), (10101, 2, 5), (10101, 3, 4)):
            with self.subTest(block=block, guild=guild, difficulty=difficulty):
                session = self.session([{'enter_id': 42, 'guild_id': guild, 'difficulty': difficulty},
                                        {'block_id': block, 'map_list': bad}])
                submitted = Mock()
                with self.assertRaisesRegex(NativeGameError, '已保留'):
                    NativeOpeningClient(session, 'test').reroll(replace(self.config(), until_found=True),
                                                               on_submitted=submitted)
                self.assertEqual(session.request.call_count, 2)
                submitted.assert_not_called()

    def test_continuous_mode_keeps_current_opening_when_stopped(self):
        stop = threading.Event()
        bad = full_map(); bad[1]['block_type'] = 5
        def request(path, fields=None):
            if path == 'labyrinth/enter':
                stop.set()
                return {'enter_id': 42, 'map_list': bad}
            return {}
        session = self.session(request)
        with self.assertRaisesRegex(NativeGameError, '已停止'):
            NativeOpeningClient(session, 'test').reroll(replace(self.config(), until_found=True), stop_event=stop)
        self.assertEqual([c.args[0] for c in session.request.call_args_list], ['labyrinth/top', 'labyrinth/enter'])
        session.release_to_game.assert_called_once()

    def test_preparation_failure_never_marks_opening_submitted(self):
        for failed_stage in ('reconnect', 'top', 'resume'):
            with self.subTest(stage=failed_stage):
                session = self.session([{'enter_id': 42}, NativeNetworkError('read disconnected')])
                if failed_stage == 'reconnect':
                    session.reconnect.side_effect = NativeNetworkError('source_ini/index：RemoteDisconnected')
                elif failed_stage == 'top':
                    session.request.side_effect = NativeNetworkError('top disconnected')
                submitted = Mock()
                with self.assertRaises(NativeNetworkError):
                    NativeOpeningClient(session, 'test').reroll(self.config(), on_submitted=submitted)
                submitted.assert_not_called()
                session.release_to_game.assert_called_once()
                self.assertFalse(any(c.args[0] in ('labyrinth/enter', 'labyrinth/retire') for c in session.request.call_args_list))

    def test_submission_marker_precedes_first_enter_and_fires_once(self):
        events = []
        bad = full_map(); bad[1]['block_type'] = 5
        openings = iter([{'enter_id': 1, 'map_list': bad}, {'enter_id': 2, 'map_list': full_map()}])
        def request(path, fields=None):
            events.append(path)
            return next(openings) if path == 'labyrinth/enter' else {}
        session = self.session(request)
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop,
                                                  on_submitted=lambda: events.append('submitted'))
        self.assertEqual(events, ['labyrinth/top', 'submitted', 'labyrinth/enter', 'labyrinth/retire', 'labyrinth/enter'])

    def test_stop_before_enter_does_not_mark_submitted(self):
        stop = threading.Event()
        session = self.session([{}])
        submitted = Mock()
        with self.assertRaisesRegex(NativeGameError, '已停止'):
            NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop,
                progress=lambda text: stop.set(), on_submitted=submitted)
        submitted.assert_not_called()
        self.assertEqual([c.args[0] for c in session.request.call_args_list], ['labyrinth/top'])

    def test_full_map_and_difficulty_one(self):
        nodes = full_map(1)
        routes = find_routes(nodes, OpeningConfig(1,1,1))
        self.assertEqual(set(routes), {1,2,3})
        self.assertEqual(len(route_text(routes,nodes).splitlines()), 3)

    def test_broken_topology_rejected(self):
        nodes = full_map()
        nodes[0]['next_block_id_list'] = [999]
        with self.assertRaises(NativeGameError):
            validate_map(nodes,5)

    def test_route_labels_follow_bottom_to_top_protocol_numbering(self):
        nodes = full_map()
        first = dict(nodes[1])
        second = dict(first,block_id=10202,row=2)
        nodes.append(second)
        self.assertIn('2下',route_text({1:[first]},nodes))
        self.assertIn('2上',route_text({1:[second]},nodes))
        third = dict(first,block_id=10203,row=3)
        nodes.append(third)
        self.assertIn('2中',route_text({1:[second]},nodes))
        self.assertIn('2上',route_text({1:[third]},nodes))

    def test_real_edges_and_selected_boss_conditions(self):
        nodes = full_map()
        self.assertTrue(find_routes(nodes, self.config()))
        cfg = OpeningConfig(3,5,1,area3_bosses=(319604,))
        self.assertIsNone(find_routes(nodes,cfg))
        nodes[0]['next_block_id_list'] = []
        self.assertIsNone(find_routes(nodes,self.config()))

    def test_rejected_created_opening_retires_before_next_enter(self):
        bad = full_map(); bad[1]['block_type'] = 5
        entered = iter([{'enter_id':1,'map_list':bad}, {'enter_id':2,'map_list':full_map()}])
        def request(path, fields=None):
            return next(entered) if path == 'labyrinth/enter' else {}
        session = self.session(request)
        result = NativeOpeningClient(session,'test').reroll(self.config())
        self.assertEqual(result['enter_id'],2)
        self.assertEqual([c.args[0] for c in session.request.call_args_list],
                         ['labyrinth/top','labyrinth/enter','labyrinth/retire','labyrinth/enter'])
        session.release_to_game.assert_called_once()

    def test_existing_progressed_opening_preserved(self):
        session = self.session(lambda path,fields=None: {'enter_id':42} if path.endswith('top') else {'block_id':10201,'map_list':full_map()})
        with self.assertRaisesRegex(NativeGameError,'推进中'):
            NativeOpeningClient(session,'test').reroll(self.config())
        self.assertEqual([c.args[0] for c in session.request.call_args_list], ['labyrinth/top','labyrinth/resume'])

    def test_matching_unstarted_opening_reused(self):
        session = self.session(lambda path,fields=None: {'enter_id':42,'guild_id':3,'difficulty':5}
                               if path.endswith('top') else {'block_id':10101,'map_list':full_map()})
        submitted = Mock()
        result = NativeOpeningClient(session,'test').reroll(self.config(), on_submitted=submitted)
        submitted.assert_not_called()
        self.assertEqual(result['attempt'],0)
        self.assertEqual(result['enter_id'],42)
        self.assertEqual(session.request.call_count,2)

    def test_lost_enter_response_not_replayed(self):
        def request(path,fields=None):
            if path.endswith('enter'):
                raise TimeoutError('lost response')
            return {}
        session = self.session(request)
        with self.assertRaises(TimeoutError):
            NativeOpeningClient(session,'test').reroll(self.config())
        self.assertEqual(session.request.call_count,2)
        session.release_to_game.assert_called_once()

    def test_lost_enter_response_recovers_created_opening_without_replay(self):
        session = self.session([{}, NativeNetworkError('HTTP 502'),
                                {'enter_id':42,'guild_id':3,'difficulty':5},
                                {'block_id':10101,'map_list':full_map()}])
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        result = NativeOpeningClient(session,'test').reroll(self.config(),stop_event=stop)
        self.assertEqual(result['enter_id'],42)
        self.assertEqual([c.args[0] for c in session.request.call_args_list],
                         ['labyrinth/top','labyrinth/enter','labyrinth/top','labyrinth/resume'])
        session.release_to_game.assert_called_once()

    def test_failed_enter_retries_only_after_empty_reads_wait_and_fresh_check(self):
        session = self.session([{}, NativeNetworkError('HTTP 502'), {}, {}, {}, {},
                                {'enter_id':42,'map_list':full_map()}])
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        result = NativeOpeningClient(session,'test').reroll(self.config(),stop_event=stop)
        self.assertEqual(result['enter_id'],42)
        self.assertEqual([c.args[0] for c in session.request.call_args_list],
                         ['labyrinth/top','labyrinth/enter','labyrinth/top','labyrinth/top',
                          'labyrinth/top','labyrinth/top','labyrinth/enter'])
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [0.5, 1, 2, 5])

    def test_repeated_failed_enters_back_off_and_do_not_use_opening_limit(self):
        session = self.session([{}] + [NativeNetworkError('HTTP 502'), {}, {}, {}, {}] * 5
                               + [{'enter_id': 42, 'map_list': full_map()}])
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        result = NativeOpeningClient(session,'test').reroll(replace(self.config(), max_count=1),stop_event=stop)
        self.assertEqual((result['enter_id'], result['attempt']), (42, 1))
        paths = [c.args[0] for c in session.request.call_args_list]
        self.assertEqual(paths.count('labyrinth/enter'), 6)
        self.assertNotIn('labyrinth/retire', paths)
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list if c.args[0] >= 5], [5, 15, 30, 60, 60])
        session.reconnect.assert_called_once()
        session.release_to_game.assert_called_once()

    def test_enter_completed_during_backoff_is_reused_without_resubmit(self):
        session = self.session([{}, NativeNetworkError('HTTP 502'), {}, {}, {},
                                {'enter_id': 42, 'guild_id': 3, 'difficulty': 5},
                                {'block_id': 10101, 'map_list': full_map()}])
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        result = NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop)
        self.assertEqual(result['enter_id'], 42)
        paths = [c.args[0] for c in session.request.call_args_list]
        self.assertEqual(paths.count('labyrinth/enter'), 1)
        self.assertEqual(paths[-2:], ['labyrinth/top', 'labyrinth/resume'])
        self.assertNotIn('labyrinth/retire', paths)

    def test_failed_fresh_check_requires_new_empty_confirmations_before_enter(self):
        session = self.session([{}, NativeNetworkError('HTTP 502'), {}, {}, {},
                                NativeNetworkError('top unavailable'), {}, {}, {}, {},
                                {'enter_id': 42, 'map_list': full_map()}])
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        result = NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop)
        self.assertEqual(result['enter_id'], 42)
        self.assertEqual([c.args[0] for c in session.request.call_args_list],
                         ['labyrinth/top', 'labyrinth/enter'] + ['labyrinth/top'] * 8 + ['labyrinth/enter'])
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [0.5, 1, 2, 5, 5, 0.5, 1, 2, 5])

    def test_confirmed_enter_id_is_retained_while_resume_read_retries(self):
        session = self.session([{}, NativeNetworkError('HTTP 502'),
                                {'enter_id': 42, 'guild_id': 3, 'difficulty': 5},
                                NativeNetworkError('resume unavailable'), NativeNetworkError('resume unavailable'),
                                {'block_id': 10101, 'map_list': full_map()}])
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        result = NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop)
        self.assertEqual(result['enter_id'], 42)
        calls = session.request.call_args_list
        self.assertEqual([c.args[0] for c in calls],
                         ['labyrinth/top', 'labyrinth/enter', 'labyrinth/top'] + ['labyrinth/resume'] * 3)
        self.assertTrue(all(c.args[1] == {'enter_id': 42} for c in calls[-3:]))

    def test_continuous_read_failures_only_poll_and_stop_cancels_backoff(self):
        top_reads = 0
        def request(path, fields=None):
            nonlocal top_reads
            if path == 'labyrinth/top':
                top_reads += 1
                if top_reads == 1:
                    return {}
            raise NativeNetworkError('HTTP 502')
        session = self.session(request)
        stop = threading.Event()
        waits = []
        def wait(delay):
            if delay >= 5:
                waits.append(delay)
                if len(waits) == 5:
                    stop.set()
            return stop.is_set()
        with patch.object(stop, 'wait', side_effect=wait):
            with self.assertRaisesRegex(NativeGameError, '已停止'):
                NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop)
        self.assertEqual(waits, [5, 15, 30, 60, 60])
        paths = [c.args[0] for c in session.request.call_args_list]
        self.assertEqual(paths.count('labyrinth/enter'), 1)
        self.assertNotIn('labyrinth/retire', paths)
        session.release_to_game.assert_called_once()

    def test_stop_after_empty_confirmation_or_fresh_check_sends_no_more_enter(self):
        for stage in ('backoff', 'fresh_check'):
            with self.subTest(stage=stage):
                stop = threading.Event()
                session = self.session([{}, NativeNetworkError('HTTP 502'), {}, {}, {}, {}])
                def wait(delay):
                    if stage == 'backoff' and delay == 5:
                        stop.set()
                    return stop.is_set()
                def progress(text):
                    if stage == 'fresh_check' and '等待后已再次确认' in text:
                        stop.set()
                with patch.object(stop, 'wait', side_effect=wait):
                    with self.assertRaisesRegex(NativeGameError, '已停止'):
                        NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop, progress=progress)
                paths = [c.args[0] for c in session.request.call_args_list]
                self.assertEqual(paths.count('labyrinth/enter'), 1)
                self.assertEqual(paths.count('labyrinth/top'), 4 if stage == 'backoff' else 5)

    def test_enter_recovery_preserves_wrong_guild_or_difficulty_and_invalid_map(self):
        for guild, difficulty, nodes in ((2, 5, full_map()), (3, 4, full_map()), (3, 5, [])):
            with self.subTest(guild=guild, difficulty=difficulty, valid_map=bool(nodes)):
                session = self.session([{}, NativeNetworkError('HTTP 502'),
                                        {'enter_id': 42, 'guild_id': guild, 'difficulty': difficulty},
                                        {'block_id': 10101, 'map_list': nodes}])
                stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
                with self.assertRaises(NativeGameError):
                    NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop)
                paths = [c.args[0] for c in session.request.call_args_list]
                self.assertEqual(paths.count('labyrinth/enter'), 1)
                self.assertNotIn('labyrinth/retire', paths)

    def test_permanent_enter_or_state_errors_stop_without_replay(self):
        for responses in ([{}, NativeGameError('HTTP 403')],
                          [{}, NativeNetworkError('HTTP 502'), NativeGameError('session expired')]):
            with self.subTest(responses=responses):
                session = self.session(responses)
                stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
                with self.assertRaises(NativeGameError):
                    NativeOpeningClient(session, 'test').reroll(self.config(), stop_event=stop)
                self.assertEqual(session.request.call_args_list.count(unittest.mock.call(
                    'labyrinth/enter', {'guild_id': 3, 'difficulty': 5})), 1)

    def test_lost_enter_response_preserves_progressed_opening(self):
        session = self.session([{}, NativeNetworkError('HTTP 502'),
                                {'enter_id':42,'guild_id':3,'difficulty':5},
                                {'block_id':10201,'map_list':full_map()}])
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        with self.assertRaisesRegex(NativeGameError,'已保留'):
            NativeOpeningClient(session,'test').reroll(self.config(),stop_event=stop)
        self.assertNotIn('labyrinth/retire',[c.args[0] for c in session.request.call_args_list])

    def test_lost_retire_response_already_completed_is_not_replayed(self):
        session = self.session([NativeNetworkError('HTTP 502'), {}])
        NativeOpeningClient(session,'test')._retire(42,full_map(),self.config(),threading.Event(),None)
        self.assertEqual([c.args[0] for c in session.request.call_args_list],
                         ['labyrinth/retire','labyrinth/top'])

    def test_failed_retire_retries_only_after_same_unadvanced_map_confirmation(self):
        session = self.session([NativeNetworkError('HTTP 502'), {'enter_id':42},
                                {'block_id':10101,'map_list':full_map()}, {}])
        stop = Mock(wait=Mock(return_value=False))
        NativeOpeningClient(session,'test')._retire(42,full_map(),self.config(),stop,None)
        self.assertEqual([c.args[0] for c in session.request.call_args_list],
                         ['labyrinth/retire','labyrinth/top','labyrinth/resume','labyrinth/retire'])
        self.assertEqual(session.request.call_args_list[-1].args[1],{'enter_id':42})

    def test_failed_retire_preserves_other_or_progressed_or_changed_opening(self):
        changed = full_map(); changed[1]['block_type'] = 5
        cases = [({'enter_id':43}, None),
                 ({'enter_id':42}, {'block_id':10201,'map_list':full_map()}),
                 ({'enter_id':42}, {'block_id':10101,'map_list':changed})]
        for top, resume in cases:
            with self.subTest(top=top, block=resume and resume['block_id']):
                responses = [NativeNetworkError('HTTP 502'),top] + ([resume] if resume else [])
                session = self.session(responses)
                with self.assertRaises(NativeGameError):
                    NativeOpeningClient(session,'test')._retire(42,full_map(),self.config(),threading.Event(),None)
                self.assertEqual([c.args[0] for c in session.request.call_args_list].count('labyrinth/retire'),1)

    def test_failed_retire_has_bounded_retries(self):
        responses = [NativeNetworkError('HTTP 502'), {'enter_id':42},
                     {'block_id':10101,'map_list':full_map()}] * 3
        session = self.session(responses)
        with self.assertRaisesRegex(NativeGameError,'连续失败'):
            NativeOpeningClient(session,'test')._retire(42,full_map(),self.config(),Mock(wait=Mock(return_value=False)),None)
        self.assertEqual([c.args[0] for c in session.request.call_args_list].count('labyrinth/retire'),3)

    def test_cancel_after_enter_keeps_new_opening(self):
        stop = threading.Event()
        bad = full_map(); bad[1]['block_type'] = 5
        def request(path,fields=None):
            if path.endswith('enter'):
                stop.set()
                return {'enter_id':42,'map_list':bad}
            return {}
        session = self.session(request)
        with self.assertRaisesRegex(NativeGameError,'已停止'):
            NativeOpeningClient(session,'test').reroll(self.config(),stop_event=stop)
        self.assertEqual(session.request.call_count,2)


class RecoveryTests(unittest.TestCase):
    def waiting_app(self, progress_path='offline'):
        route = '\n'.join(f'区域{i}：1合流【起点】' for i in range(1, 6))
        return SimpleNamespace(
            _autopcr_recovery_phase='await_resume', _native_handoff_started_at=400,
            _monitor_liming_main_seen=True, _stop_startup_click_spam=Mock(),
            _get_route_progress_provider=lambda _: SimpleNamespace(file_path=progress_path),
            cfg=SimpleNamespace(data={'route_plan': {'text': route}}),
            _auto_ready=lambda: False, _configured_click_point=lambda _: (525, 270),
            _auto_tap_base=Mock(), _queue_log_line=Mock(),
            _opening_backend_label=App._opening_backend_label,
            _request_game_restart_on_monitor_start=Mock(),
            _autopcr_reroll_handled=True, _autopcr_reroll_done=True,
        )

    def test_old_wait_error_migrates_to_restart_without_clicking(self):
        app = SimpleNamespace(_autopcr_recovery_phase='wait_error', _request_game_restart_on_monitor_start=Mock())
        handled,status = App._handle_autopcr_recovery(app,'device',None,{})
        self.assertTrue(handled)
        self.assertEqual(app._autopcr_recovery_phase,'restarting_game')
        app._request_game_restart_on_monitor_start.assert_called_once_with('device')

    def test_login_notice_after_three_minutes_keeps_navigation(self):
        app = SimpleNamespace(_autopcr_recovery_phase='login_navigation',_native_handoff_started_at=1,
                              _stop_startup_click_spam=Mock())
        with patch('liming_maze_assistant.time.monotonic',return_value=200):
            handled,status = App._handle_autopcr_recovery(app,'device',None,{})
        self.assertTrue(handled)
        self.assertIn('继续点击用户配置点位', status)
        self.assertEqual(app._autopcr_recovery_phase, 'login_navigation')
        app._stop_startup_click_spam.assert_not_called()

    def test_restart_timeout_stops_actions_and_retains_the_reason(self):
        app = self.waiting_app()
        app._autopcr_recovery_phase = 'restarting_game'
        app._native_handoff_started_at = 1
        with patch('liming_maze_assistant.time.monotonic', return_value=200):
            _, status = App._handle_autopcr_recovery(app, 'device', None, {})
        self.assertIn('180秒', status)
        self.assertEqual(app._autopcr_recovery_phase, 'handoff_error')
        self.assertIn('180秒', app._autopcr_reroll_error)
        app._stop_startup_click_spam.assert_called_once()

    def test_completed_restart_is_not_rejected_by_an_expired_restart_timer(self):
        app = self.waiting_app()
        app._autopcr_recovery_phase = 'restarting_game'
        app._native_handoff_started_at = 1
        app._startup_game_restart_done = True
        with patch('liming_maze_assistant.time.monotonic', return_value=200):
            App._handle_autopcr_recovery(app, 'device', None, {})
        self.assertEqual(app._autopcr_recovery_phase, 'login_navigation')

    def test_fresh_map_is_checked_before_resume_timeout_on_every_page(self):
        for page in ('liming_main', 'initial_role_select', 'route_map'):
            with self.subTest(page=page), tempfile.TemporaryDirectory() as directory:
                progress_path = Path(directory) / 'progress.json'
                app = self.waiting_app(progress_path)
                route = app.cfg.data['route_plan']['text']
                begin_handoff(progress_path, route, expected_enter_id=42,
                              expected_map_nodes=full_map(), started_at=200)
                record_opening(progress_path, {'map_list': full_map(), 'block_id': 0},
                               endpoint='/labyrinth/resume', request={'enter_id': 42}, observed_at=201)
                with patch('liming_maze_assistant.time.monotonic', return_value=600):
                    handled, status = App._handle_autopcr_recovery(app, 'device', None, {'state': page})
                if page == 'liming_main':
                    self.assertTrue(handled)
                    self.assertIn('地图已核对', status)
                    self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
                else:
                    self.assertFalse(handled)
                    self.assertIsNone(status)
                    self.assertEqual(app._autopcr_recovery_phase, 'none')
                app._auto_tap_base.assert_not_called()
                app._request_game_restart_on_monitor_start.assert_not_called()

    def test_confirmed_map_owns_depart_until_main_menu_transition_finishes(self):
        app = self.waiting_app()
        app._auto_ready = lambda: True
        result = {'state': 'liming_main', 'liming_challenge_active': False}
        with patch('liming_maze_assistant.confirm_handoff', return_value=(True, '地图已核对')):
            for _ in range(2):
                handled, status = App._handle_autopcr_recovery(app, 'device', None, result)
                self.assertTrue(handled)
                self.assertIn('选定开局', status)
                self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
            handled, _ = App._handle_autopcr_recovery(app, 'device', None, {'state': 'initial_role_select'})
        self.assertFalse(handled)
        self.assertEqual(app._autopcr_recovery_phase, 'none')
        self.assertTrue(app._autopcr_reroll_done)
        self.assertTrue(app._autopcr_reroll_handled)
        self.assertEqual(app._auto_tap_base.call_count, 2)
        app._request_game_restart_on_monitor_start.assert_not_called()

    def test_resume_timeout_keeps_checking_and_accepts_a_late_matching_map(self):
        app = self.waiting_app()
        with patch('liming_maze_assistant.time.monotonic', return_value=600), \
                patch('liming_maze_assistant.confirm_handoff', return_value=(False, '等待新地图')):
            for _ in range(2):
                handled, status = App._handle_autopcr_recovery(app, 'device', None, {'state': 'route_map'})
        self.assertTrue(handled)
        self.assertIn('180秒', status)
        self.assertIn('等待新地图', status)
        self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
        self.assertTrue(app._autopcr_reroll_done)
        self.assertTrue(app._autopcr_reroll_handled)
        app._auto_tap_base.assert_not_called()
        app._request_game_restart_on_monitor_start.assert_not_called()
        app._stop_startup_click_spam.assert_called_once()
        with patch('liming_maze_assistant.time.monotonic', return_value=602), \
                patch('liming_maze_assistant.confirm_handoff', return_value=(True, '地图已核对')):
            handled, _ = App._handle_autopcr_recovery(app, 'device', None, {'state': 'initial_role_select'})
        self.assertFalse(handled)
        self.assertEqual(app._autopcr_recovery_phase, 'none')
        self.assertEqual(app._autopcr_reroll_error, '')

    def test_missing_resume_restarts_game_once_without_rerolling_selected_opening(self):
        for page in ('liming_main', 'initial_role_select', 'route_map'):
            with self.subTest(page=page):
                app = self.waiting_app()
                app._auto_ready = lambda: True
                route = app.cfg.data['route_plan']['text']
                with patch('liming_maze_assistant.time.monotonic', return_value=431), \
                        patch('liming_maze_assistant.confirm_handoff', return_value=(False, '等待新地图')):
                    handled, status = App._handle_autopcr_recovery(app, 'device', None, {'state': page})
                self.assertTrue(handled)
                self.assertIn('重新登录', status)
                self.assertEqual(app._autopcr_recovery_phase, 'restart_game')
                self.assertEqual(app._native_handoff_resume_retry_count, 1)
                app._auto_tap_base.assert_not_called()
                App._handle_autopcr_recovery(app, 'device', None, {})
                app._request_game_restart_on_monitor_start.assert_called_once_with('device')
                app._startup_game_restart_done = True
                App._handle_autopcr_recovery(app, 'device', None, {})
                app._monitor_liming_main_seen = True
                with patch('liming_maze_assistant.time.monotonic', return_value=500), \
                        patch('liming_maze_assistant.confirm_handoff', return_value=(False, '等待新地图')):
                    App._handle_autopcr_recovery(app, 'device', None, {'state': 'liming_main'})
                with patch('liming_maze_assistant.time.monotonic', return_value=531), \
                        patch('liming_maze_assistant.confirm_handoff', return_value=(False, '等待新地图')):
                    App._handle_autopcr_recovery(app, 'device', None, {'state': page})
                self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
                self.assertEqual(app._native_handoff_resume_retry_count, 1)
                self.assertTrue(app._autopcr_reroll_done)
                self.assertTrue(app._autopcr_reroll_handled)
                self.assertEqual(app.cfg.data['route_plan']['text'], route)
                app._request_game_restart_on_monitor_start.assert_called_once()

    def test_late_map_with_wrong_enter_id_never_releases_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            progress_path = Path(directory) / 'progress.json'
            app = self.waiting_app(progress_path)
            route = app.cfg.data['route_plan']['text']
            begin_handoff(progress_path, route, expected_enter_id=42,
                          expected_map_nodes=full_map(), started_at=200)
            record_opening(progress_path, {'map_list': full_map(), 'block_id': 0},
                           endpoint='/labyrinth/resume', request={'enter_id': 43}, observed_at=201)
            with patch('liming_maze_assistant.time.monotonic', return_value=600):
                handled, status = App._handle_autopcr_recovery(app, 'device', None, {'state': 'route_map'})
            self.assertTrue(handled)
            self.assertIn('Enter ID', status)
            self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
            app._auto_tap_base.assert_not_called()

    def test_resume_deadline_begins_when_main_menu_is_confirmed(self):
        app = SimpleNamespace(_autopcr_recovery_phase='login_navigation', _native_handoff_started_at=1,
                              _monitor_liming_main_seen=True, _stop_startup_click_spam=Mock(),
                              _get_route_progress_provider=lambda _: SimpleNamespace(file_path='offline'),
                              cfg=SimpleNamespace(data={}), _auto_ready=lambda: False)
        with patch('liming_maze_assistant.time.monotonic', return_value=400), \
                patch('liming_maze_assistant.confirm_handoff', return_value=(False, '等待新接口')):
            _, status = App._handle_autopcr_recovery(app, 'device', None, {'state': 'liming_main'})
        self.assertEqual(app._native_handoff_started_at, 400)
        self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
        self.assertIn('等待新接口', status)
        app._stop_startup_click_spam.assert_not_called()

    def test_selected_handoff_reads_resume_even_when_challenge_badge_is_missing(self):
        app = SimpleNamespace(
            _autopcr_recovery_phase='await_resume',
            _native_handoff_started_at=400,
            _monitor_liming_main_seen=True,
            _stop_startup_click_spam=Mock(),
            _get_route_progress_provider=lambda _: SimpleNamespace(file_path='offline'),
            cfg=SimpleNamespace(data={}),
            _auto_ready=lambda: True,
            _configured_click_point=lambda key: (525, 270),
            _auto_tap_base=Mock(),
            _opening_backend_label=App._opening_backend_label,
        )
        with patch('liming_maze_assistant.time.monotonic', return_value=400), \
                patch('liming_maze_assistant.confirm_handoff', return_value=(False, '等待新接口')):
            handled, status = App._handle_autopcr_recovery(
                app, 'device', None,
                {'state': 'liming_main', 'liming_challenge_active': False, 'auto_wait_ready': True},
            )
        self.assertTrue(handled)
        app._auto_tap_base.assert_called_once_with(
            'device', None, 525, 270, '会话交接：出发读取新开局接口'
        )
        self.assertIn('正在读取游戏 labyrinth/resume', status)

    def test_wait_status_does_not_claim_a_click_or_repeat_old_operation(self):
        app = SimpleNamespace(stop_event=threading.Event(), engine=SimpleNamespace(),
                              _handle_autopcr_recovery=lambda *_:(True,'等待新会话接口'))
        result = {'state':'unknown','operation':'准备旧刷取'}
        self.assertIsNone(App._auto_control(app,'device',None,result))
        self.assertEqual(result['operation'],'等待新会话接口')


class NativePageTests(unittest.TestCase):
    def test_native_controls_persist_and_login_success_enables_refresh(self):
        import tkinter as tk
        from native_opening_page import NativeOpeningPage
        root_path=Path(__file__).resolve().parents[1]
        if (root_path/'.build_tcl/tcl8.6/init.tcl').exists():
            os.environ['TCL_LIBRARY']=str(root_path/'.build_tcl/tcl8.6')
            os.environ['TK_LIBRARY']=str(root_path/'.build_tcl/tk8.6')
        root=tk.Tk(); root.withdraw()
        self.addCleanup(root.destroy)
        saved=[]
        with patch('native_opening_page.load_credentials',return_value={}):
            page=NativeOpeningPage(root,device_provider=lambda:(None,'test'),on_run=Mock(),
                                   settings={'guild_id':'3'},on_settings_change=saved.append)
        self.assertEqual(page.run_btn.cget('text'),'开始直连刷开局')
        page.difficulty_var.set('2')
        self.assertEqual(saved[-1]['difficulty'],'2')
        self.assertEqual(saved[-1]['backend'],'native')
        self.assertNotIn('password',saved[-1])
        page.client=SimpleNamespace(logged_in=True,alias='test')
        page._set_busy(False)
        self.assertEqual(str(page.refresh_btn.cget('state')),'normal')
        page.game_password_var.set('changed')
        self.assertIsNone(page.client)
        self.assertEqual(str(page.refresh_btn.cget('state')),'disabled')


if __name__ == '__main__':
    unittest.main()
