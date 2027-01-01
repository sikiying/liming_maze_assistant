"""An interrupted login can only be retried by its owner and only as a read."""
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import liming_maze_assistant as assistant
from liming_maze_assistant import App
from multi_instance import MultiInstanceManager, ProfileStore
from native_opening import NativeOpeningClient, NativeGameError
from native_opening_page import NativeOpeningPage
from tests import test_multi_account_manager as manager_tests
from tests.test_native_opening import full_map


class ManagedVerificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(patch.object(assistant, 'USER_DIR', root))
        self.store = ProfileStore(root)
        self.profile = self.store.save(name='a', serial='device-a', account_alias='account-a')
        self.other = self.store.save(name='b', serial='device-b', account_alias='account-b')
        self.harness = manager_tests.AutomaticLoginTests()
        app = self.app = self.harness.app()
        app.autopcr_page.selected_server = SimpleNamespace(id='cn-bilibili')
        app._managed_profile = self.profile
        app._managed_connection_queue = queue.Queue()
        app._managed_run_token = 'run-a'
        app._managed_start_generation = 0
        app._managed_log_buffer = assistant.RecentLogBuffer()
        app.latest_analysis = {}
        app._autopcr_reroll_result_pending = True
        app._autopcr_reroll_handled = True
        app._autopcr_handoff_serial = 'device-a'
        app._autopcr_handoff_account_alias = 'account-a'
        app._autopcr_handoff_game_server_id = 'cn-bilibili'
        app._autopcr_recovery_phase = 'handoff_error'
        app.stop_event = threading.Event()
        app.stop_monitor = Mock()
        self.manager = SimpleNamespace(_closed=False, _closing=False, current_id=self.profile['id'],
            _proxy_clear_pending=set(), _has_unsaved_changes=lambda: False, store=self.store,
            _statuses={}, launcher=Mock(), detail_var=Mock(), processes={})

    def poll(self):
        App._poll_managed_instance_once(self.app)
        status = self.store.status(self.profile['id'])
        self.manager._statuses[self.profile['id']] = status
        return status

    def interrupt_login(self):
        app = self.app
        self.assertTrue(app._request_automatic_login('check', action='reconcile', refresh=True))
        app._poll_automatic_login()
        app.autopcr_page._last_login_error = '手动登录验证已取消或超时 sensitive-test-value'
        app._managed_log_buffer.append('sensitive-test-value')
        app._poll_automatic_login()
        return self.poll()

    def manual_request(self):
        MultiInstanceManager.operate(self.manager, 'start')
        MultiInstanceManager.operate(self.manager, 'start')
        self.assertEqual(self.poll()['label'], '核对中')
        self.app._poll_automatic_login()
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)

    def read(self, enter=42):
        self.harness.complete(self.app)
        client = self.app.autopcr_page.client
        client.session.game_server = SimpleNamespace(id='cn-bilibili')
        client.last_current_opening = dict(observed_at=time.time(), top=dict(enter_id=enter, difficulty=5),
            resume=dict(enter_id=enter, map_list=full_map()) if enter else None)
        return client.last_current_opening

    def test_challenge_stops_worker_persists_per_binding_and_blocks_batch(self):
        status = self.interrupt_login()
        self.assertEqual(status['label'], '需人工验证')
        self.assertIn('验证核对', status['currentOperation'])
        self.assertNotIn('sensitive-test-value', json.dumps(status))
        self.assertTrue(self.app.stop_event.is_set())
        self.app.stop_monitor.assert_called_once()
        self.assertTrue(self.app._autopcr_reroll_result_pending)
        for _ in range(3):
            self.assertFalse(self.app._request_automatic_login('auto', action='reconcile', refresh=True))
            self.assertFalse(self.app._request_automatic_login('auto', action='start', refresh=True))
            MultiInstanceManager.operate(self.manager, 'start', self.profile)
            self.poll()
        self.app.autopcr_page.login.assert_called_once()
        self.manager.launcher.assert_not_called()
        self.assertFalse(list(self.store.directory(self.other['id']).glob('*')))
        self.assertIsNone(self.store.display_status(self.other))
        marker = self.store.verification_path(self.profile)
        self.assertEqual(json.loads(marker.read_text('utf-8')), {'server': 'cn-bilibili'})
        (marker.parent / 'status.json').unlink()
        self.assertTrue(self.store.display_status(self.profile)['offline'])
        self.assertIsNone(self.store.display_status(dict(self.profile, account_alias='other')))
        self.assertIsNone(self.store.display_status(dict(self.profile, serial='other')))
        self.app._managed_verification = None
        App._restore_login_verification(self.app, self.profile)
        self.assertEqual(self.poll()['label'], '需人工验证')
        self.assertFalse(self.store.command(self.profile['id'], 'verify_opening',
                                          verification_revision=status['verificationRevision']))

    def test_stop_then_late_captcha_cancellation_keeps_reminder_without_continuation(self):
        app = self.app
        app._request_automatic_login('check', action='reconcile', refresh=True)
        app._poll_automatic_login()
        app.autopcr_page._busy = True
        app._cancel_automatic_login()
        app._poll_automatic_login()
        app.autopcr_page._busy = False
        app.autopcr_page._last_login_error = '4399 图形验证码已取消'
        app._poll_automatic_login()
        self.assertEqual(self.poll()['label'], '需人工验证')
        app.autopcr_page.login.assert_called_once()
        app._start_autopcr_reroll.assert_not_called()
        app.start_monitor.assert_not_called()

    def test_existing_game_is_read_only_even_with_duplicate_commands(self):
        self.interrupt_login()
        self.manual_request()
        self.read()
        self.assert_success('已有进行中的对局')

    def test_no_game_after_restart_does_not_submit_enter(self):
        self.interrupt_login()
        self.app._autopcr_reroll_result_pending = False
        self.manual_request()
        self.read(0)
        self.assert_success('没有进行中的对局')

    def verify_idle_top(self, top):
        self.interrupt_login()
        self.app._managed_verification = None
        self.app._autopcr_reroll_result_pending = False
        App._restore_login_verification(self.app, self.profile)
        self.poll()
        self.manual_request()
        session = SimpleNamespace(logged_in=True, _sdk_session=object(),
            profile={'device_serial': 'device-a'}, game_server=SimpleNamespace(id='cn-bilibili'),
            request=Mock(return_value=top))
        page = self.app.autopcr_page
        page.client = NativeOpeningClient(session, 'account-a')
        page._busy = False
        page._write_log = Mock()
        page.status_var = Mock()
        current = page.client.current_opening()
        NativeOpeningPage._show_current(page, current)
        self.assertIn('当前无开局', page.status_var.set.call_args.args[0])
        self.assert_success('没有进行中的对局')
        session.request.assert_called_once_with('labyrinth/top')
        self.app._managed_verification = None
        App._restore_login_verification(self.app, self.profile)
        self.assertIsNone(self.app._managed_verification)

    def test_verified_idle_top_can_omit_enter_id(self):
        self.verify_idle_top({'labyrinth_point': 0, 'guild_cleared_difficulty_list': []})

    def test_verified_idle_top_can_have_null_enter_id(self):
        self.verify_idle_top({'enter_id': None, 'labyrinth_enhance_point': 30})

    def test_incomplete_or_malformed_top_never_releases_verification(self):
        self.interrupt_login()
        for top in ({}, None, {'unrelated': 1}, {'enter_id': None}, {'enter_id': -1},
                    {'enter_id': False}, {'enter_id': []}, {'enter_id': ''},
                    {'enter_id': 0.5}, {'labyrinth_point': 'bad'}):
            with self.subTest(top=top):
                client = NativeOpeningClient(SimpleNamespace(logged_in=True, request=Mock(return_value=top)), 'a')
                with self.assertRaises(NativeGameError):
                    client.current_opening()
                self.assertIsNone(client.last_current_opening)
                client.session.request.assert_called_once_with('labyrinth/top')
        self.assertTrue(self.store.verification_path(self.profile).exists())

    def test_idle_top_with_resume_data_keeps_verification(self):
        self.interrupt_login()
        self.manual_request()
        self.read()['top'] = {'enter_id': 0, 'labyrinth_point': 10}
        self.app._poll_automatic_login()
        self.assertEqual(self.poll()['label'], '需人工验证')
        self.assertTrue(self.store.verification_path(self.profile).exists())
        self.assertTrue(self.app._autopcr_reroll_result_pending)
        self.app.start_monitor.assert_not_called()
        self.app._start_autopcr_reroll.assert_not_called()

    def test_idle_top_does_not_override_server_mismatch(self):
        self.interrupt_login()
        self.manual_request()
        self.read(0)['top'] = {'labyrinth_point': 0}
        self.app.autopcr_page.client.session.game_server.id = 'cn-4399'
        self.app._poll_automatic_login()
        self.assertTrue(self.store.verification_path(self.profile).exists())
        self.assertIn('服务器', self.poll()['detail'])
        self.app.start_monitor.assert_not_called()
        self.app._start_autopcr_reroll.assert_not_called()

    def assert_success(self, text):
        for _ in range(4):
            self.app._poll_automatic_login()
            status = self.poll()
        self.assertEqual(status['label'], '已核对')
        self.assertIn(text, status['detail'])
        self.assertNotIn('sensitive-test-value', json.dumps(status))
        self.assertFalse(self.store.verification_path(self.profile).exists())
        self.assertFalse(self.app._autopcr_reroll_result_pending)
        self.app._start_autopcr_reroll.assert_not_called()
        self.app.start_monitor.assert_not_called()
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)

    def test_failed_read_keeps_latch_and_old_retry_cannot_replay(self):
        old = self.interrupt_login()
        self.manual_request()
        self.read()['observed_at'] -= 3
        self.app._poll_automatic_login()
        self.assertEqual(self.poll()['label'], '需人工验证')
        self.assertTrue(self.app._autopcr_reroll_result_pending)
        App._verify_managed_opening(self.app, self.profile, old['verificationRevision'])
        self.app._poll_automatic_login()
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)
        self.app._start_autopcr_reroll.assert_not_called()
        self.app.start_monitor.assert_not_called()

    def test_changed_profile_or_consent_cannot_authorize_retry(self):
        status = self.interrupt_login()
        for change in (dict(auto_login=False), dict(serial='other'), dict(account_alias='new')):
            App._verify_managed_opening(self.app, dict(self.profile, **change), status['verificationRevision'])
            self.app._poll_automatic_login()
        self.app.autopcr_page.selected_server.id = 'cn-4399'
        App._verify_managed_opening(self.app, self.profile, status['verificationRevision'])
        self.app._poll_automatic_login()
        self.app.autopcr_page.login.assert_called_once()
        self.assertTrue(self.app._autopcr_reroll_result_pending)


class ManagerVerificationUiTests(unittest.TestCase):
    setUp = manager_tests.ManagerUiTests.setUp

    def offline_window(self):
        store = ProfileStore(self.directory.name)
        a = store.save(name='a', serial='device-a', account_alias='account-a')
        b = store.save(name='b', serial='device-b', account_alias='account-b')
        manager_tests.atomic_json(store.verification_path(a), {'server': 'cn-bilibili'})
        launcher = Mock(return_value=SimpleNamespace(pid=1234, poll=Mock(return_value=None)))
        window = MultiInstanceManager(self.root, self.directory.name, launcher=launcher)
        window.withdraw()
        self.addCleanup(window._dispose)
        window.refresh_profiles(select=a['id'])
        return window, store, launcher, a, b

    @staticmethod
    def heartbeat(store, row, **overrides):
        status = dict(profileId=row['id'], runToken='worker', heartbeat=time.time(), pid=1234,
                      state='error', label='需人工验证', accountAlias=row['account_alias'],
                      deviceSerial=row['serial'], verificationRequired=True, verificationRevision=85)
        status.update(overrides)
        manager_tests.atomic_json(store.directory(row['id']) / 'status.json', status)

    @staticmethod
    def commands(store, row):
        return [json.loads(p.read_text('utf-8')) for p in store.directory(row['id']).glob('command.*.json')]

    def test_offline_verify_click_waits_for_own_worker_and_only_verifies_once(self):
        window, store, launcher, a, b = self.offline_window()
        controls = window._account_controls[0]
        self.assertTrue(controls['start'].instate(['!disabled']))
        self.assertEqual(controls['start'].cget('text'), '验证核对')
        window.operate('start', a)
        launcher.assert_not_called()
        controls['start'].invoke()
        controls['start'].invoke()
        window.operate('start')
        launcher.assert_called_once_with(a, False)
        self.assertTrue(controls['start'].instate(['disabled']))
        self.assertTrue(controls['stop'].instate(['!disabled']))
        self.assertEqual(self.commands(store, a), [])
        window.refresh_profiles(select=b['id'])
        self.heartbeat(store, a)
        window.after_cancel(window._timer)
        window._poll()
        manager_tests.ManagerUiTests.finish_refresh(self, window)
        self.assertEqual(len(self.commands(store, a)), 1)
        window.refresh_profiles()
        self.assertEqual(self.commands(store, a),
                         [dict(runToken='worker', operation='verify_opening', verificationRevision=85)])
        self.assertEqual(self.commands(store, b), [])
        self.assertTrue(store.verification_path(a).exists())
        launcher.assert_called_once_with(a, False)

    def test_stop_cancels_launch_before_first_heartbeat_and_manual_retry_still_works(self):
        window, store, launcher, a, _ = self.offline_window()
        controls = window._account_controls[0]
        controls['start'].invoke()
        controls['stop'].invoke()
        self.heartbeat(store, a)
        window.refresh_profiles()
        self.assertEqual(self.commands(store, a), [])
        controls['start'].invoke()
        self.assertEqual(self.commands(store, a),
                         [dict(runToken='worker', operation='verify_opening', verificationRevision=85)])

    def test_launch_never_follows_stale_or_changed_state(self):
        for case in ('pid', 'exit', 'alias', 'rebind', 'reminder', 'timeout', 'stop_all', 'clear_proxy', 'close'):
            with self.subTest(case=case):
                window, store, launcher, a, _ = self.offline_window()
                window._account_controls[0]['start'].invoke()
                launcher.assert_called_once_with(a, False)
                changes = {}
                if case == 'pid':
                    changes['pid'] = 9876
                elif case == 'exit':
                    launcher.return_value.poll.return_value = 1
                elif case == 'alias':
                    changes['accountAlias'] = 'other'
                elif case == 'rebind':
                    store.save(identity=a['id'], name='a', serial='another', account_alias='account-a')
                elif case == 'reminder':
                    manager_tests.atomic_json(store.verification_path(a), {'server': 'cn-4399'})
                elif case == 'timeout':
                    with patch('multi_instance.time.monotonic', return_value=time.monotonic() + 300):
                        window.refresh_profiles()
                    self.assertTrue(window._account_controls[0]['start'].instate(['!disabled']))
                elif case == 'stop_all':
                    window.operate_all('stop')
                elif case == 'clear_proxy':
                    with patch.object(window, 'clear_profile_proxy'):
                        window.operate('clear_proxy')
                elif case == 'close':
                    window._cancel_timers()
                self.heartbeat(store, a, **changes)
                window.refresh_profiles()
                self.assertEqual(self.commands(store, a), [])
                window._dispose()

    def test_online_verification_does_not_follow_a_replacement_worker(self):
        window, store, launcher, a, _ = self.offline_window()
        self.heartbeat(store, a)
        window.refresh_profiles()
        self.heartbeat(store, a, runToken='different')
        window._account_controls[0]['start'].invoke()
        self.assertEqual(self.commands(store, a), [])
        launcher.assert_not_called()

    def test_button_follows_account_and_batch_only_starts_unblocked_profile(self):
        window, store, launcher, a, b = self.offline_window()
        self.assertEqual(window.tabs.set(a['id'], 'status'), '需人工验证')
        button = window._account_controls[0]['start']
        self.assertEqual(button.cget('text'), '验证核对')
        self.assertTrue(button.instate(['!disabled']))
        window._account_controls[0]['toggle_window'].invoke()
        launcher.assert_called_once_with(a, False)
        launcher.reset_mock()
        self.heartbeat(store, a)
        window.refresh_profiles(select=a['id'])
        button.invoke()
        window.operate('start', a)
        window.operate('start', b)
        launcher.assert_called_once_with(b, True)
        self.assertEqual(self.commands(store, a),
                         [dict(runToken='worker', operation='verify_opening', verificationRevision=85)])
        window.tabs.selection_set(b['id'])
        window._selected()
        self.assertEqual(button.cget('text'), '启动当前')
