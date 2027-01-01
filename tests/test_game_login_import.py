import contextlib
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from game_login_import import (GameLoginImportCapture, begin_login_import, end_login_import,
    read_login_import, require_foreground_client, require_single_game_client)
from game_servers import GAME_SERVERS, game_server
from labyrinth_mitm_addon import LabyrinthMitmAddon
from native_credentials import load_credentials, save_credentials
from native_game_session import encrypt_packet
from native_login_import_ui import NativeLoginImportDialog, collect_game_login


def flow(*, uid='test-channel-uid', key='test-private-access-key', risk=False, error=False):
    data = {'is_risk': risk}
    if error:
        data['server_error'] = {'message': key}
    return SimpleNamespace(request=SimpleNamespace(scheme='https', method='POST',
        pretty_host='l1-prod-uo-gs-gzlj.bilibiligame.net', path='/tool/sdk_login',
        timestamp_start=time.time(), headers={'PLATFORM-ID': '4'},
        content=encrypt_packet({'uid': uid, 'access_key': key}, 0)),
        response=SimpleNamespace(status_code=200, content=encrypt_packet(
            {'data_headers': {'result_code': 1}, 'data': data}, 0)))


class ImportCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.progress = Path(self.temp.name) / 'progress.json'
        self.capture = GameLoginImportCapture(self.progress, 'device-1')

    def arm(self, server='cn-xiaomi'):
        return begin_login_import(self.progress, server, 'device-1')

    def test_no_capture_without_explicit_import(self):
        with patch.object(self.capture, '_decode', side_effect=AssertionError('must not decode')):
            self.capture.response(flow())
        self.assertEqual(list(self.progress.parent.iterdir()), [])

    def test_all_eight_channels_use_scoped_encrypted_one_time_results(self):
        for server in GAME_SERVERS[1:]:
            with self.subTest(server=server.id):
                request = self.arm(server.id)
                output = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    self.capture.response(flow())
                    self.capture.response(flow(uid='other-uid', key='other-key'))
                result = read_login_import(self.progress, request)
                self.assertEqual(result['server_id'], server.id)
                self.assertEqual(result['serial'], 'device-1')
                self.assertEqual(result['uid'], 'test-channel-uid')
                self.assertEqual(result['access_key'], 'test-private-access-key')
                for path in self.progress.parent.iterdir():
                    self.assertNotIn(b'test-private-access-key', path.read_bytes())
                self.assertNotIn('test-private-access-key', output.getvalue())
                end_login_import(self.progress, request)
                self.assertFalse((self.progress.parent / 'login_import_request.json').exists())
                self.assertFalse(list(self.progress.parent.glob('*.dpapi')))

    def test_wrong_host_scheme_platform_path_device_and_old_request_are_ignored(self):
        request = self.arm()
        cases = [('pretty_host', 'attacker.example'), ('pretty_host', 'l1-prod-uo-gs-gzlj.bilibiligame.net.attacker.example'),
                 ('scheme', 'http'), ('method', 'GET'), ('path', '/labyrinth/resume'),
                 ('headers', {'PLATFORM-ID': '2'}), ('timestamp_start', request['started_at'] - 1)]
        for field, value in cases:
            item = flow()
            setattr(item.request, field, value)
            self.capture.response(item)
            self.assertIsNone(read_login_import(self.progress, request))
        GameLoginImportCapture(self.progress, 'other-device').response(flow())
        self.assertIsNone(read_login_import(self.progress, request))

    def test_json_looking_ciphertext_still_captures_first_login_once(self):
        request = self.arm()
        item = flow()
        item.request.content = encrypt_packet(
            {'uid': 'test-channel-uid', 'access_key': 'test-private-access-key'},
            0, key=f'{158:032x}'.encode('ascii'))
        self.assertTrue(item.request.content.startswith(b'{'))
        self.capture.response(item)
        self.capture.response(flow(uid='other-uid', key='other-key'))
        result = read_login_import(self.progress, request)
        self.assertEqual(result['uid'], 'test-channel-uid')
        self.assertEqual(result['access_key'], 'test-private-access-key')
        end_login_import(self.progress, request)

    def test_risk_and_login_rejection_keep_waiting_without_storing_key(self):
        request = self.arm()
        for item in (flow(risk=True), flow(error=True)):
            self.capture.response(item)
            result = read_login_import(self.progress, request)
            self.assertEqual(result['status'], 'waiting')
            self.assertNotIn('access_key', result)
            self.assertNotIn('test-private-access-key', str(result))
        self.capture.response(flow())
        self.assertEqual(read_login_import(self.progress, request)['status'], 'success')

    def test_expired_cancelled_or_replaced_scope_never_returns_old_key(self):
        request = self.arm()
        with patch('game_login_import.time.time', return_value=request['expires_at'] + 1):
            self.capture.response(flow())
            self.assertIsNone(read_login_import(self.progress, request))
        end_login_import(self.progress, request)
        self.capture.response(flow())
        self.assertFalse(list(self.progress.parent.glob('*.dpapi')))
        next_request = self.arm()
        self.capture.response(flow())
        end_login_import(self.progress, request)
        self.assertEqual(read_login_import(self.progress, next_request)['status'], 'success')
        self.assertIsNone(read_login_import(self.progress, request))

    def test_malformed_null_and_oversized_packets_are_not_saved(self):
        request = self.arm()
        for item in (flow(uid=None), flow(key=None), flow(uid=True), flow(key='x' * 8193)):
            self.capture.response(item)
            self.assertIsNone(read_login_import(self.progress, request))
        item = flow()
        item.request.content = b'invalid test-private-access-key'
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            self.capture.response(item)
        self.assertEqual(output.getvalue(), '')
        self.assertIsNone(read_login_import(self.progress, request))

    def test_import_addon_does_not_publish_labyrinth_or_battle_files(self):
        request = self.arm()
        with patch.dict(os.environ, {'LIMING_MAZE_LOGIN_IMPORT_ONLY': '1', 'LIMING_MAZE_DEVICE_ID': 'device-1'}):
            addon = LabyrinthMitmAddon(progress_path=self.progress)
        item = flow()
        item.request.path = '/labyrinth/resume'
        addon.response(item)
        self.assertIsNone(read_login_import(self.progress, request))
        self.assertFalse(self.progress.exists())
        self.assertFalse((self.progress.parent / 'labyrinth_shop.json').exists())
        addon.response(flow())
        self.assertEqual(read_login_import(self.progress, request)['status'], 'success')

    def test_external_addon_in_separate_process_uses_encrypted_exchange(self):
        # Exercise the external addon with its dependencies in a separate
        # Python process. Frozen desktop dependencies are supplied as source.
        root = Path(__file__).resolve().parents[1]
        bundle = self.progress.parent / 'bundle'
        bundle.mkdir()
        files = ('labyrinth_mitm_addon.py', 'labyrinth_handoff.py', 'labyrinth_battle_records.py',
            'labyrinth_progress.py', 'labyrinth_protocol.py', 'labyrinth_roster.py', 'labyrinth_shop.py', 'labyrinth_api_test.py',
            'game_login_import.py', 'game_servers.py', 'native_credentials.py', 'runtime_support.py', 'user_storage.py',
            'config_sections.py', 'guild_initial_roles.py', 'settlement_history.py', 'account_tickets.py',
            'labyrinth_guilds.py', 'labyrinth_events.py')
        for name in files:
            shutil.copy2(root / name, bundle / name)
        request = self.arm()
        script = '''import json, runpy, time
from types import SimpleNamespace
addon = runpy.run_path('labyrinth_mitm_addon.py', run_name='__mitmproxy_script__')['addons'][0]
request = SimpleNamespace(scheme='https', method='POST', pretty_host='l1-prod-uo-gs-gzlj.bilibiligame.net',
 path='/tool/sdk_login', timestamp_start=time.time(), headers={'PLATFORM-ID':'4'},
 content=json.dumps({'uid':'child-uid','access_key':'child-secret-key'}).encode())
response = SimpleNamespace(status_code=200, content=b'{"data_headers":{"result_code":1},"data":{"is_risk":false}}')
addon.response(SimpleNamespace(request=request,response=response))
'''
        env = dict(os.environ, LIMING_MAZE_LOGIN_IMPORT_ONLY='1', LIMING_MAZE_DEVICE_ID='device-1',
                   LIMING_MAZE_PROGRESS_PATH=str(self.progress))
        env.pop('PYTHONPATH', None)
        completed = subprocess.run([sys.executable, '-c', script], cwd=bundle, env=env,
            capture_output=True, text=True, timeout=20)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, '')
        self.assertNotIn('child-secret-key', completed.stderr)
        self.assertEqual(read_login_import(self.progress, request)['access_key'], 'child-secret-key')


class ImportWorkflowTests(unittest.TestCase):
    def test_success_restarts_only_selected_package_and_always_restores_proxy(self):
        with tempfile.TemporaryDirectory() as folder:
            progress = Path(folder) / 'progress.json'
            capture = GameLoginImportCapture(progress, 'device-1')
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                if 'monkey' in args:
                    capture.response(flow())
                text = 'package:/data/app/base.apk' if 'path' in args else ''
                if 'activities' in args:
                    text = 'mResumedActivity: ActivityRecord{123 u0 com.bilibili.priconne.mi/.MainActivity}'
                return SimpleNamespace(returncode=0, stdout=text)
            stop, report = Mock(), Mock()
            result = collect_game_login(adb=SimpleNamespace(run=run), serial='device-1', server_id='cn-xiaomi',
                prepare_proxy=Mock(return_value=progress), stop_proxy=stop,
                cancel=threading.Event(), report=report)
            self.assertEqual(result['uid'], 'test-channel-uid')
            stop.assert_called_once()
            self.assertFalse(list(Path(folder).glob('*.dpapi')))
            launch = next(command for command in calls if 'monkey' in command)
            self.assertIn('com.bilibili.priconne.mi', launch)
            self.assertNotIn('test-private-access-key', str(report.call_args_list))

    def test_cancel_during_proxy_preparation_restores_without_restarting(self):
        cancel = threading.Event()
        def prepare(_serial):
            cancel.set()
            return Path('unused.json')
        adb = SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0, stdout='package:/data/app/base.apk')))
        stop = Mock()
        result = collect_game_login(adb=adb, serial='device-1', server_id='cn-xiaomi', prepare_proxy=prepare,
            stop_proxy=stop, cancel=cancel, report=Mock())
        self.assertIsNone(result)
        stop.assert_called_once()
        self.assertFalse(any('force-stop' in call.args[0] for call in adb.run.call_args_list))

    def test_prepare_failure_still_restores_proxy(self):
        adb = SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0, stdout='package:/data/app/base.apk')))
        stop = Mock()
        with self.assertRaises(ValueError):
            collect_game_login(adb=adb, serial='device-1', server_id='cn-xiaomi',
                prepare_proxy=Mock(side_effect=ValueError('failed')), stop_proxy=stop,
                cancel=threading.Event(), report=Mock())
        stop.assert_called_once()

    def test_timeout_deletes_temporary_scope_and_restores_proxy(self):
        with tempfile.TemporaryDirectory() as folder:
            progress = Path(folder) / 'progress.json'
            clock = [time.time()]
            def run(args, **kwargs):
                if 'monkey' in args:
                    clock[0] += 601
                return SimpleNamespace(returncode=0, stdout='package:/data/app/base.apk' if 'path' in args else '')
            stop = Mock()
            with patch('native_login_import_ui.time.time', side_effect=lambda: clock[0]):
                with self.assertRaisesRegex(ValueError, '5分钟'):
                    collect_game_login(adb=SimpleNamespace(run=run), serial='device-1', server_id='cn-xiaomi',
                        prepare_proxy=Mock(return_value=progress), stop_proxy=stop, cancel=threading.Event(), report=Mock())
            stop.assert_called_once()
            self.assertFalse((Path(folder) / 'login_import_request.json').exists())
            self.assertFalse(list(Path(folder).glob('*.dpapi')))

    def test_multiple_game_clients_and_wrong_foreground_fail_without_guessing(self):
        adb = SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0,
            stdout='u0_a100 123 1 ... com.bilibili.priconne.mi\nu0_a101 124 1 ... com.bilibili.priconne.vivo')))
        with self.assertRaisesRegex(ValueError, 'vivo'):
            require_single_game_client(adb, 'device', game_server('cn-xiaomi'))
        adb.run.return_value.stdout = 'mResumedActivity: ActivityRecord{123 u0 com.bilibili.priconne.vivo/.MainActivity}'
        with self.assertRaisesRegex(ValueError, '前台'):
            require_foreground_client(adb, 'device', game_server('cn-xiaomi'))

    def test_same_alias_refresh_requires_matching_channel_and_uid(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'accounts.dpapi'
            save_credentials('account', 'uid', 'key-old', path=path, server_id='cn-xiaomi')
            for server_id, uid in (('cn-vivo', 'uid'), ('cn-xiaomi', 'other-uid')):
                with self.assertRaises(ValueError):
                    save_credentials('account', uid, 'new-key', path=path, server_id=server_id, require_same_identity=True)
            self.assertEqual(load_credentials(path)['account']['password'], 'key-old')
            save_credentials('account', 'uid', 'new-key', path=path, server_id='cn-xiaomi', require_same_identity=True)
            self.assertEqual(load_credentials(path)['account']['password'], 'new-key')


class ImportDialogTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        root_path = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root_path / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root_path / '.build_tcl/tk8.6')
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.root.update_idletasks)
        self.closed, self.saved = Mock(), Mock()
        self.dialog = NativeLoginImportDialog(self.root, adb=Mock(), serial='device-1', server_id='cn-xiaomi',
            prepare_proxy=Mock(), stop_proxy=Mock(), on_closed=self.closed, on_saved=self.saved)
        self.dialog.withdraw()

    def test_received_credentials_save_only_when_user_clicks_save(self):
        result = dict(status='success', uid='test-uid', access_key='test-secret',
                      server_id='cn-xiaomi', serial='device-1')
        with patch('native_login_import_ui.load_credentials', return_value={}), \
             patch('native_login_import_ui.save_credentials') as save:
            self.dialog.events.put(('done', result))
            self.dialog._poll()
            save.assert_not_called()
            self.assertNotIn('test-secret', self.dialog.status.get())
            self.dialog.alias.set('my account')
            self.dialog.save()
        save.assert_called_once_with('my account', 'test-uid', 'test-secret', server_id='cn-xiaomi',
                                     login_method='credentials', require_same_identity=True)
        self.saved.assert_called_once_with('my account')
        self.closed.assert_called_once()
        self.assertIsNone(self.dialog.captured)

    def test_cancel_racing_success_does_not_save_or_retain_key(self):
        self.dialog.worker = SimpleNamespace(is_alive=lambda: True)
        self.dialog.cancel()
        self.dialog.events.put(('done', dict(uid='test', access_key='test-secret')))
        self.dialog.worker = SimpleNamespace(is_alive=lambda: False)
        self.dialog._poll()
        self.saved.assert_not_called()
        self.closed.assert_called_once()
        self.assertIsNone(self.dialog.captured)
        self.assertTrue(self.dialog.events.empty())


if __name__ == '__main__':
    unittest.main()
