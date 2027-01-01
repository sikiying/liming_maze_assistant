"""Fresh automatic login must release stale unknown-opening state safely."""
import time
from types import SimpleNamespace
import unittest

from liming_maze_assistant import App
from native_opening import NativeOpeningClient
from tests.test_multi_account_manager import AutomaticLoginTests
from tests.test_native_opening import full_map


class OpeningAutoReconcileTests(unittest.TestCase):
    def model(self):
        harness = AutomaticLoginTests()
        model = harness.app()
        model._autopcr_reroll_result_pending = True
        model._autopcr_reroll_handled = True
        model._autopcr_recovery_phase = 'handoff_error'
        model._autopcr_handoff_serial = 'device-a'
        model._autopcr_handoff_account_alias = 'account-a'
        model._autopcr_reroll_error = '刷开局已停止，当前服务端开局保持不变'
        model._opening_backend_label = lambda _: '内置直连'
        return model, harness

    def complete(self, model, harness, *, action='start', enter=71972):
        model._request_automatic_login('resume', action=action, serial='device-a', refresh=True)
        model._poll_automatic_login()
        harness.complete(model)
        model.autopcr_page.client.last_current_opening = dict(
            top=dict(enter_id=enter, difficulty=5, guild_id=3),
            resume=dict(enter_id=enter, block_id=10101, map_list=full_map()) if enter else None,
            observed_at=time.time())

    def test_successful_automatic_login_reads_then_releases_the_old_latch(self):
        model, harness = self.model()
        self.complete(model, harness)
        model._poll_automatic_login()
        self.assertFalse(model._autopcr_reroll_result_pending)
        self.assertFalse(model._autopcr_reroll_handled)
        self.assertEqual(model._autopcr_recovery_phase, 'none')
        model.start_monitor.assert_called_once()

    def test_pending_result_requests_automatic_reconciliation(self):
        model, _ = self.model()
        handled, status = App._handle_autopcr_recovery(model, 'device-a', None, {})
        self.assertTrue(handled)
        self.assertIn('自动登录并读取', status)
        self.assertEqual(model._auto_login_pending['action'], 'reconcile')
        self.assertTrue(model._auto_login_pending['refresh'])
        self.assertTrue(model._autopcr_reroll_result_pending)
        model._start_autopcr_reroll.assert_not_called()

    def test_reconcile_continues_once_after_fresh_read_not_before(self):
        model, harness = self.model()
        self.complete(model, harness, action='reconcile', enter=0)
        model._start_autopcr_reroll.assert_not_called()
        model._poll_automatic_login()
        model._poll_automatic_login()
        model._start_autopcr_reroll.assert_called_once()
        self.assertFalse(model._autopcr_reroll_result_pending)

    def test_wrong_account_stale_snapshot_or_incomplete_map_cannot_unlock(self):
        for failure in ('account', 'stale', 'before-request', 'map', 'enter', 'server'):
            with self.subTest(failure=failure):
                model, harness = self.model()
                self.complete(model, harness)
                snapshot = model.autopcr_page.client.last_current_opening
                if failure == 'account': model._autopcr_handoff_account_alias = 'other-account'
                elif failure == 'stale': snapshot['observed_at'] -= 200
                elif failure == 'before-request': model._autopcr_result_pending_since = time.time()+1
                elif failure == 'map': snapshot['resume']['map_list'] = []
                elif failure == 'enter': snapshot['resume']['enter_id'] = 9
                else: model._autopcr_handoff_game_server_id = 'other-server'
                model._poll_automatic_login()
                self.assertTrue(model._autopcr_reroll_result_pending)
                model.start_monitor.assert_not_called()
                model._start_autopcr_reroll.assert_not_called()

    def test_failed_read_invalidates_a_previously_saved_server_snapshot(self):
        class Session:
            logged_in = True
            def request(self, _path, *_args):
                raise OSError('offline')
        client = NativeOpeningClient(Session(), 'account-a')
        client.last_current_opening = {'top': {'enter_id': 0}, 'observed_at': time.time()}
        with self.assertRaises(OSError):
            client.current_opening()
        self.assertIsNone(client.last_current_opening)
