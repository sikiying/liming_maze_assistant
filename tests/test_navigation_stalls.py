"""Navigation recovery for the long silent and unowned-dialog sessions on Nov 21–22."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from liming_maze_assistant import App


class NavigationStallTests(unittest.TestCase):
    def setUp(self):
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(device_serial='device-a', data={'monitor': {'auto_login_enabled': True},
                                                                'autopcr': {'account_alias': 'a'}}),
            stop_event=threading.Event(), _active_serial='device-a')
        self.restart = self.enterContext(patch.object(App, '_restart_stalled_game_session', return_value=True))

    def observe(self, start, end, *, state='unknown', stable=True, action=None, **details):
        result = dict(state=state, auto_page_stable=stable, **details)
        for now in range(start, end + 1, 10):
            with patch('liming_maze_assistant.time.monotonic', return_value=now):
                App._recover_stalled_navigation(self.app, 'device-a', result, action)
        return result

    def test_ongoing_unknown_recovers_once_and_requires_progress_before_retry(self):
        self.observe(0, 80)
        self.restart.assert_not_called()
        self.observe(90, 100)
        self.restart.assert_called_once()
        self.observe(110, 110, state='liming_main')
        result = self.observe(120, 250)
        self.assertIn('请检查当前设备', result['operation'])
        self.assertEqual(self.restart.call_count, 1)
        self.observe(260, 260, state='relic_3_choice', action='已选择遗物')
        self.observe(270, 370)
        self.assertEqual(self.restart.call_count, 2)

    def test_correct_dialog_kind_and_owned_pending_purchase(self):
        self.observe(0, 100, state='shop_purchase_confirm', shop_purchase_dialog_kind='order')
        self.app._auto_shop_pending_purchase = {'stage': 'awaiting_result_confirm'}
        self.observe(110, 210, state='shop_purchase_confirm', shop_purchase_dialog_kind='result')
        self.restart.assert_not_called()
        self.app._auto_shop_pending_purchase = None
        self.observe(220, 320, state='shop_purchase_confirm', shop_purchase_dialog_kind='result')
        self.restart.assert_called_once()

    def test_resume_attempt_that_timed_out_recovers_and_in_flight_refresh_waits(self):
        self.app._lanly_context_recovery = {'phase': 'await_resume'}
        self.observe(0, 200, state='team_setup')
        self.restart.assert_not_called()
        self.app._lanly_context_recovery['phase'] = 'failed'
        self.observe(210, 310, state='team_setup')
        self.restart.assert_called_once()

    def test_known_foregrounds_that_have_no_authorized_next_input(self):
        for state, details in [('shop_refresh_confirm', {}), ('reward_pending', {}),
                               ('shop', {'shop_partial_buy_ready': True, 'shop_bottom_scroll_needed': True,
                                         'shop_scroll_position_observed': False})]:
            with self.subTest(state=state):
                self.app._navigation_stall_restarted = None
                self.app._navigation_stall_watch = None
                self.app._auto_role_reward_continue_count = 8
                self.restart.reset_mock()
                self.observe(0, 100, state=state, **details)
                self.restart.assert_called_once()

    def test_motion_transport_gaps_pause_wrong_device_and_missing_consent(self):
        self.observe(0, 200, stable=False)
        self.observe(5000, 5010)
        self.app._recognition_paused = True
        self.observe(5020, 5200)
        self.app._recognition_paused = False
        self.app.cfg.device_serial = 'device-b'
        self.observe(5210, 5400)
        self.app.cfg.device_serial = 'device-a'
        self.app.cfg.data['monitor']['auto_login_enabled'] = False
        self.assertIn('请手动', self.observe(5410, 5600)['operation'])
        self.app.cfg.data['monitor']['auto_login_enabled'] = True
        self.app._auto_battle_running_lock = True
        self.observe(5610, 5800)
        self.restart.assert_not_called()
