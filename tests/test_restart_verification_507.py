"""Only explicit verification may resume after a manager or worker restart."""
import time
import unittest
from unittest.mock import Mock

from liming_maze_assistant import App
from tests import test_managed_verification as verification


class RestartVerificationTests(unittest.TestCase):
    setUp = verification.ManagedVerificationTests.setUp
    poll = verification.ManagedVerificationTests.poll
    interrupt_login = verification.ManagedVerificationTests.interrupt_login
    manual_request = verification.ManagedVerificationTests.manual_request
    read = verification.ManagedVerificationTests.read
    assert_success = verification.ManagedVerificationTests.assert_success

    def restart(self):
        self.interrupt_login()
        app = self.app
        app._managed_verification = None
        app._autopcr_reroll_result_pending = False
        app._managed_run_token = 'fresh-worker'
        app.monitor_start_button = Mock()
        App._restore_login_verification(app, self.profile)
        self.poll()

    def verified(self, enter=0, tickets=7):
        self.restart()
        self.manual_request()
        snapshot = self.read(enter)
        session = self.app.autopcr_page.client.session
        session.logged_in = True
        session.labyrinth_ticket_count = tickets
        self.assert_success('已有进行中的对局' if enter else '没有进行中的对局')
        return snapshot

    def connected(self):
        app = self.app
        app.device_combo = {}
        app.serial_var.set = Mock()
        app._queue_log_line = Mock()
        app._managed_connection_queue.put((app._managed_start_generation, [('device-a', 'device')], ''))
        self.poll()
        app._poll_automatic_login()

    def test_restart_assistant_button_verifies_once_then_returns_to_start(self):
        self.restart()
        app = self.app
        app.monitor_start_button.configure.assert_called_with(text='验证核对')
        App._monitor_start_clicked(app)
        App._monitor_start_clicked(app)
        self.assertEqual(app._auto_login_pending['action'], 'verify_only')
        app._poll_automatic_login()
        self.read(0)
        app.autopcr_page.client.session.logged_in = True
        app.autopcr_page.client.session.labyrinth_ticket_count = 7
        self.assert_success('没有进行中的对局')
        app.monitor_start_button.configure.assert_called_with(text='开始实时识别')
        App._monitor_start_clicked(app)
        app.start_monitor.assert_called_once()
        self.assertEqual(app.autopcr_page.login.call_count, 2)

    def test_restart_assistant_button_does_not_override_changed_account_or_consent(self):
        self.restart()
        app = self.app
        app.autopcr_page.selected_server.id = 'cn-4399'
        App._monitor_start_clicked(app)
        self.assertIn('服务器', self.poll()['detail'])
        app.autopcr_page.selected_server.id = 'cn-bilibili'
        app.cfg.data['monitor']['auto_login_enabled'] = False
        App._monitor_start_clicked(app)
        self.assertIn('同意', self.poll()['detail'])
        app.start_monitor.assert_not_called()
        self.assertIsNone(app._auto_login_pending)
        self.assertTrue(self.store.verification_path(self.profile).is_file())

    def test_restart_assistant_cancel_then_explicit_retry(self):
        self.restart()
        app = self.app
        App._monitor_start_clicked(app)
        app._poll_automatic_login()
        app._cancel_automatic_login()
        self.assertTrue(self.poll()['verificationRevision'])
        app.start_monitor.assert_not_called()
        App._monitor_start_clicked(app)
        app._poll_automatic_login()
        self.assertEqual(app.autopcr_page.login.call_count, 3)
        self.assertEqual(app._auto_login_pending['action'], 'verify_only')

    def test_just_verified_manager_start_does_not_login_twice(self):
        self.verified()
        self.connected()
        self.app.start_monitor.assert_called_once()
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)
        self.connected()
        self.assertEqual(self.app.autopcr_page.login.call_count, 3)

    def test_verified_start_still_obeys_ticket_reserve(self):
        self.verified(tickets=3)
        self.app.cfg.data['monitor']['reserved_tickets'] = 3
        self.connected()
        self.app.start_monitor.assert_not_called()
        self.assertEqual(self.app._ticket_stop_notice[0], '已保留票数')
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)

    def test_verified_paid_game_does_not_need_another_ticket(self):
        self.verified(enter=42, tickets=0)
        self.connected()
        self.app.start_monitor.assert_called_once()
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)

    def test_verified_start_expiration_requires_normal_login(self):
        self.verified()['observed_at'] = time.time() - 91
        self.connected()
        self.app.start_monitor.assert_not_called()
        self.assertEqual(self.app.autopcr_page.login.call_count, 3)

    def test_verified_start_released_session_requires_normal_login(self):
        self.verified()
        self.app.autopcr_page.client.session.logged_in = False
        self.connected()
        self.app.start_monitor.assert_not_called()
        self.assertEqual(self.app.autopcr_page.login.call_count, 3)

    def test_replaced_snapshot_cannot_reuse_prior_verification(self):
        snapshot = self.verified()
        self.app.autopcr_page.client.last_current_opening = dict(snapshot)
        self.connected()
        self.app.start_monitor.assert_not_called()
        self.assertEqual(self.app.autopcr_page.login.call_count, 3)

    def test_changed_device_cannot_reuse_verified_session(self):
        self.verified()
        self.harness.serial = 'device-b'
        App._monitor_start_clicked(self.app)
        self.assertIn('已变更', self.app._managed_error)
        self.app.start_monitor.assert_not_called()
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)

    def test_changed_server_cannot_reuse_verified_session(self):
        self.verified()
        self.app.autopcr_page.selected_server.id = 'cn-4399'
        self.connected()
        self.app.start_monitor.assert_not_called()
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)

    def test_rebound_profile_is_checked_again_after_adb_connect(self):
        self.verified()
        self.store.save(identity=self.profile['id'], name='a', serial='device-a', account_alias='rebound')
        self.connected()
        self.app.start_monitor.assert_not_called()
        self.assertEqual(self.app.autopcr_page.login.call_count, 2)

    def test_busy_worker_does_not_queue_late_verification_or_start(self):
        self.restart()
        app = self.app
        app._stop_cleanup_thread = Mock()
        app._stop_cleanup_thread.is_alive.return_value = True
        self.assertIsNone(self.poll()['verificationRevision'])
        App._monitor_start_clicked(app)
        self.assertIn('上一次操作', app._queue_operation_status.call_args.args[0])
        app._stop_cleanup_thread.is_alive.return_value = False
        self.assertTrue(self.poll()['verificationRevision'])
        app.autopcr_page.login.assert_called_once()
        app.start_monitor.assert_not_called()
        App._monitor_start_clicked(app)
        self.assertEqual(app._auto_login_pending['action'], 'verify_only')
