"""API rewards require distinct current captures, a live offer and a valid target."""
import unittest
import time
from unittest.mock import patch

from liming_maze_assistant import App
from tests import test_event_button_guard as events
from tests import test_reward_transition as cards
from tests import test_role_selection_counter as grid
from tests.test_verified_actions import guard_app


class RewardSpeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cards.RewardTransitionTests.setUpClass()
        cls.addClassCleanup(cards.RewardTransitionTests.engine.ocr.close)

    def setUp(self):
        self.case = cards.RewardTransitionTests()
        self.case.setUp()
        self.app = self.case.app
        self.app.cfg = self.app.engine.cfg
        self.app = guard_app(self.app)
        self.frame = self.case.cards

    def observe(self, frame=None):
        image = self.frame.copy() if frame is None else frame
        return self.app._apply_auto_action_guard(image, self.app.engine.analyze(image))

    def test_two_real_captures_and_fresh_ordered_offer_required(self):
        self.assertFalse(self.observe(self.frame)['auto_page_stable'])
        self.assertFalse(self.observe(self.frame)['auto_page_stable'])
        result = self.observe()
        self.assertTrue(result['verified_reward'])
        self.case.api['candidateUnits'].reverse()
        self.assertIsNone(App._auto_choose_reward_card(self.app, 'test', self.frame, result))
        self.assertFalse(self.observe()['auto_page_stable'])
        self.app._auto_tap_base.assert_not_called()

    def test_control_rechecks_title_and_all_buttons_once_and_keeps_cancel_safe(self):
        self.observe()
        result = self.observe()
        self.app._auto_tap_base.return_value = False
        engine = self.app.engine
        with patch.object(engine, '_three_choice_button_centers',
                          wraps=engine._three_choice_button_centers) as locate:
            self.assertIsNone(App._auto_choose_reward_card(self.app, 'test', self.frame, result))
            locate.assert_called_once()
        self.assertFalse(engine.waiting_for_role_join_popup)
        self.assertEqual(self.app._auto_reward_choice_session['attempts'], 0)
        self.assertIsNone(App._auto_choose_reward_card(self.app, 'test', self.case.win, result))
        self.app._auto_tap_base.assert_called_once()

    def test_armed_cooldown_and_shop_and_battle_locks(self):
        for field in ('_auto_shop_pending_purchase', '_auto_battle_running_lock',
                      '_auto_route_runtime_busy', '_auto_retreat_after_failures'):
            self.app._reset_auto_action_guard()
            setattr(self.app, field, True)
            self.observe()
            self.assertNotIn('verified_reward', self.observe(), field)
            setattr(self.app, field, False)
        self.app._reset_auto_action_guard()
        self.app._auto_ready = lambda: False
        self.observe()
        result = self.observe()
        self.assertFalse(result['auto_wait_ready'])
        self.assertIsNone(App._auto_choose_reward_card(self.app, 'test', self.frame, result))
        self.app._auto_tap_base.assert_not_called()

    def test_event_needs_two_local_differences_and_same_target_on_click(self):
        case = events.EventButtonGuardTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        for count in (1, 2, 3):
            result = case.app._apply_auto_action_guard(case.frame(), dict(case.result(), state_score=.99))
            self.assertEqual(result['auto_event_button_stable'], count == 3)
        self.assertIsNone(App._auto_api_event_choice(case.app, 'test', case.frame(shift=8), result))
        case.app._auto_tap_base.assert_not_called()
        self.assertTrue(App._auto_api_event_choice(case.app, 'test', case.frame(), result))


class GridSpeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        grid.OpeningWithoutOcrTests.setUpClass()
        cls.addClassCleanup(grid.OpeningWithoutOcrTests.doClassCleanups)

    def test_counter_and_avatar_agree_in_parallel_without_extra_taps(self):
        case = grid.OpeningWithoutOcrTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.engine.cfg.data['monitor']['fast_verified_actions'] = True
        case.app._auto_click_retry_seconds = lambda: 5.
        for count, frame in enumerate(case.frames):
            App._reset_auto_action_guard(case.app)
            if count:
                # Force a tiny visual change below the generic retry threshold.
                case.app._auto_pending_click = dict(state='initial_role_select', at=time.monotonic(),
                                                    sig=case.app._auto_guard_signature(frame))
            case.step(frame.copy())
            self.assertEqual(case.app._auto_tap_base.call_count, count)
            result, action = case.step(frame.copy())
            self.assertTrue(result.get('verified_reward'), result.get('operation'))
            if count:
                self.assertIn('人数增加', result['auto_click_retry_reason'])
            self.assertEqual(case.app._auto_tap_base.call_count, count + 1, action)
            self.assertEqual(len(case.app._auto_role_grid_session['selected']), count)
