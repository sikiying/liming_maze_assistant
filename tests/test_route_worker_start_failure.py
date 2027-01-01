"""A failed route thread start must release ownership and retry after cooldown."""
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App


class RouteWorkerStartFailureTests(unittest.TestCase):
    def test_start_failure_releases_verifying_then_retries_only_after_six_seconds(self):
        frame = np.zeros((469,833,3),np.uint8)
        for error in (RuntimeError('synthetic thread capacity'), OSError('synthetic thread start failure')):
            with self.subTest(error=type(error).__name__):
                engine = SimpleNamespace(route_progress_pending=False,route_progress_paused=False,
                    waiting_for_role_join_popup=False,current_api_shop_state=None,
                    reset_shop_session=Mock(),route_current_target=lambda:{'type':'普通'})
                app = SimpleNamespace(cfg=SimpleNamespace(data={'monitor':{'team_decision_source':'native'}}),
                    engine=engine,stop_event=threading.Event(),_auto_input_lock=threading.RLock(),
                    _handle_autopcr_recovery=lambda *_:(False,None),_auto_ready=lambda:True,
                    _auto_click_retry_seconds=lambda:.5,log=Mock(),
                    _auto_route_cycle_phase='need_verify',_auto_route_verify_needed=True,
                    _auto_route_runtime_busy=False,_auto_route_last_state='route_map',
                    _runtime_verify_route_position_worker=Mock(),
                    _auto_tap_base=Mock(side_effect=AssertionError('No map click during verification')),
                    _auto_swipe_base=Mock(side_effect=AssertionError('No map swipe during verification')))
                failed_thread = Mock()
                failed_thread.start.side_effect = error
                accepted_thread = Mock()
                def control(now):
                    result = dict(state='route_map',auto_page_stable=True,auto_state_confirmed=True,
                                  auto_wait_ready=True,auto_click_retry_ready=True)
                    with patch('liming_maze_assistant.time.monotonic',return_value=now):
                        App._auto_control(app,'synthetic-device',frame,result)
                    return result
                with patch('liming_maze_assistant.threading.Thread',side_effect=[failed_thread,accepted_thread]) as create:
                    first = control(100)
                    self.assertIn('6秒',first['operation'])
                    self.assertFalse(app._auto_route_runtime_busy)
                    self.assertIsNone(app._auto_route_runtime_thread)
                    self.assertFalse(engine.route_progress_pending)
                    self.assertEqual(app._auto_route_cycle_phase,'verify_failed_hold')
                    self.assertEqual(app._auto_route_hold_next_retry_at,106)
                    for now in (101,103,105.999):
                        control(now)
                        self.assertFalse(app._auto_route_runtime_busy)
                        self.assertEqual(app._auto_route_cycle_phase,'verify_failed_hold')
                    self.assertEqual(create.call_count,1)
                    control(106)
                    self.assertEqual(create.call_count,2)
                    self.assertIs(app._auto_route_runtime_thread,accepted_thread)
                    self.assertTrue(app._auto_route_runtime_busy)
                    self.assertTrue(engine.route_progress_pending)
                    self.assertEqual(app._auto_route_cycle_phase,'verifying')
                    accepted_thread.start.assert_called_once()
                    self.assertEqual(create.call_args.kwargs['args'],('synthetic-device',))
                app._auto_tap_base.assert_not_called()
                app._auto_swipe_base.assert_not_called()
                app._runtime_verify_route_position_worker.assert_not_called()


if __name__ == '__main__':
    unittest.main()
