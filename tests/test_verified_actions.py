"""Exercise the fast path with fresh captures, stale data, and real shop/choice images."""
from pathlib import Path
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App, cv_imread_unicode
import tests.test_shop_viewport as shop


def guard_app(app):
    app.cfg.data['monitor'].update(auto_state_confirm_frames=4, auto_global_static_frames_before_action=4,
                                   fast_verified_actions=True)
    app._auto_guard_signature = App._auto_guard_signature
    for method in ('_api_event_choice_target', '_apply_api_event_button_guard', '_apply_boss_team_tab_guard',
                   '_apply_battle_failure_button_guard', '_find_three_choice_button',
                   '_find_role_join_close_button', '_apply_auto_action_guard', '_reset_auto_action_guard'):
        setattr(app, method, MethodType(getattr(App, method), app))
    app._reset_auto_action_guard()
    return app


class VerifiedActionTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((469, 833, 3), np.uint8)
        self.app = guard_app(SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {}}), _auto_ready=lambda: True,
            _configured_click_point=lambda key: (416, 390),
            engine=SimpleNamespace(_api_choice_state=Mock(return_value={'observedAt': 10}))))

    def observe(self, state='route_map', **data):
        return self.app._apply_auto_action_guard(
            self.frame.copy(), dict(state=state, state_score=.99, **data))

    def test_map_verification_needs_same_map_and_does_not_skip_action_wait(self):
        self.app._auto_route_cycle_phase = 'outside_after_select'
        self.assertFalse(self.observe(region=2)['auto_state_confirmed'])
        self.app._auto_route_verify_needed = True
        self.app._auto_route_cycle_phase = 'verify_return'
        self.assertFalse(self.observe(region=3)['auto_state_confirmed'])
        self.app._auto_ready = lambda: False
        result = self.observe(region=3)
        self.assertTrue(result['fast_verified_action'])
        self.assertFalse(result['auto_wait_ready'])
        self.app._reset_auto_action_guard()
        self.assertFalse(self.observe(region=3)['auto_state_confirmed'])

    def test_never_accelerate_recovery_pause_boundary_or_failed_retreat(self):
        app = self.app
        app._auto_route_cycle_phase = 'verify_return'
        app._auto_route_verify_needed = True
        self.observe()
        app._recognition_pause_generation = 1
        self.assertFalse(self.observe()['auto_state_confirmed'])
        for flag in ('_auto_retreat_after_failures', '_score_retreat_context',
                     '_auto_battle_running_lock', '_auto_route_runtime_busy', '_auto_mismatch_recovery_active'):
            app._reset_auto_action_guard()
            setattr(app, flag, True)
            for _ in range(3):
                self.assertFalse(self.observe()['auto_state_confirmed'])
            setattr(app, flag, False)
        app._reset_auto_action_guard()
        app.cfg.data['monitor']['fast_verified_actions'] = False
        for i in range(4):
            self.assertEqual(self.observe()['auto_state_confirmed'], i == 3)

    def test_same_frame_or_long_gap_cannot_finish_a_fast_check(self):
        self.app._auto_route_cycle_phase = 'outside_after_select'
        def check(frame):
            return self.app._apply_auto_action_guard(frame, dict(state='route_map', state_score=.99))
        with patch('liming_maze_assistant.time.monotonic', side_effect=[10, 11, 15]):
            self.assertFalse(check(self.frame)['auto_state_confirmed'])
            self.assertFalse(check(self.frame)['auto_state_confirmed'])
            self.assertFalse(check(self.frame.copy())['auto_state_confirmed'])

    def test_equipment_title_without_complete_button_cannot_accelerate(self):
        self.app.engine.special_equipment_phase = 'need_auto'
        self.app.cfg.data['monitor']['special_equipment_take_from_others'] = False
        for state in ('special_equipment_setup', 'auto_special_equipment_dialog'):
            self.app._reset_auto_action_guard()
            self.frame.fill(0)
            for _ in range(2):
                self.assertFalse(self.observe(state)['auto_state_confirmed'])
            self.frame[371:409, 345:485] = (240, 130, 25)
            self.assertFalse(self.observe(state)['auto_state_confirmed'])
            self.app._reset_auto_action_guard()
            self.observe(state)
            self.assertTrue(self.observe(state)['fast_verified_action'])

    def test_reward_controls_and_current_offer_have_to_match(self):
        self.frame = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/battle_role_choice.png'))
        def card():
            return self.observe('role_3_choice', role_choice_ready=True, role_choice_all_known=True,
                                role_choice_name='佩可莉姆（公主）', role_choice_index=2)
        self.assertFalse(card()['auto_page_stable'])
        self.assertFalse(card()['auto_page_stable'])
        self.app.engine._api_choice_state.return_value = {'observedAt': 11}
        self.assertFalse(card()['auto_page_stable'])
        self.assertTrue(card()['fast_verified_action'])
        self.app._reset_auto_action_guard()
        self.frame.fill(0)
        for _ in range(3):
            self.assertFalse(card()['auto_page_stable'])

    def test_no_acceleration_of_unconfirmed_roles_or_gray_equipment_cancel(self):
        for _ in range(3):
            self.assertFalse(self.observe('initial_role_select', role_grid_selection=True)['auto_page_stable'])
        self.app.engine.special_equipment_phase = 'post_auto'
        self.app.engine.special_equipment_confirm_enabled = Mock(return_value=(False, 40))
        for _ in range(3):
            self.assertFalse(self.observe('special_equipment_setup')['auto_state_confirmed'])
        self.app._reset_auto_action_guard()
        self.app.engine.special_equipment_confirm_enabled.return_value = (True, 232)
        self.assertFalse(self.observe('special_equipment_setup')['auto_state_confirmed'])
        self.assertTrue(self.observe('special_equipment_setup')['fast_verified_action'])

    def test_role_join_requires_visible_close_and_still_frame(self):
        self.frame = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/roles_joined.png'))
        self.observe('role_joined_popup')
        self.frame[:] = 0
        self.assertFalse(self.observe('role_joined_popup')['auto_page_stable'])
        self.frame = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/roles_joined.png'))
        for i in range(3):
            self.assertEqual(self.observe('role_joined_popup')['auto_page_stable'], i == 2)


class VerifiedShopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shop.ShopViewportTests.setUpClass()

    def setUp(self):
        self.case = shop.ShopViewportTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.snapshot['observedAt'] = 101
        self.app = guard_app(self.case.app)

    def test_hidden_product_busy_or_stale_shop_keeps_normal_limits(self):
        self.assertIsNone(App._verified_shop_target(self.app, self.case.analyze()))
        result = self.case.analyze(self.case.bottom())
        self.assertIsNotNone(App._verified_shop_target(self.app, result))
        for prop in ('shop_gold_from_api', 'shop_api_used', 'shop_api_lineup_present', 'shop_current_gold_recognized'):
            self.assertIsNone(App._verified_shop_target(self.app, dict(result, **{prop: False})))
        self.app._auto_shop_pending_purchase = dict(stage='awaiting_result_confirm', api_observed_at=100)
        self.assertIsNone(App._verified_shop_target(self.app, result))
        self.app._auto_shop_pending_purchase.update(stage='result_confirm_clicked', api_observed_at=101)
        self.assertIsNone(App._verified_shop_target(self.app, result))
        self.app._auto_shop_pending_purchase['api_observed_at'] = 100
        target = App._verified_shop_target(self.app, result)
        self.assertIsNotNone(target)
        self.app._auto_shop_pending_purchase['key'] = target[2]
        self.assertIsNone(App._verified_shop_target(self.app, result))
        self.app._auto_shop_pending_purchase = None
        self.app._auto_shop_refresh_pending = {'started_at': 90}
        self.assertIsNone(App._verified_shop_target(self.app, result))

    def test_moved_buy_button_cannot_receive_accelerated_click(self):
        frame = self.case.bottom()
        result = self.case.analyze(frame)
        for _ in range(3):
            guarded = self.app._apply_auto_action_guard(frame.copy(), dict(result))
        self.assertTrue(guarded['fast_verified_action'])
        self.app._find_shop_buy_button = Mock(return_value=((213, 291), .97, 'shop-buy-blue-contour'))
        self.assertIsNone(self.case.control(guarded, frame))
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_swipe_base.assert_not_called()

    def test_visible_purchase_rechecked_and_transitional_order_not_replayed(self):
        frame = self.case.bottom()
        result = self.case.analyze(frame)
        for _ in range(3):
            guarded = self.app._apply_auto_action_guard(frame.copy(), dict(result))
        self.assertTrue(guarded['fast_verified_action'])
        self.assertIn('已点击槽4', self.case.control(guarded, frame))
        pending = self.app._auto_shop_pending_purchase
        self.assertEqual(pending['api_observed_at'], 101)
        self.app._auto_tap_base.reset_mock()
        dialog = dict(state='shop_purchase_confirm', state_score=.99, auto_wait_ready=True)
        info = dict(visible=True, dialog_kind='order', confirm_center=(505, 375))
        with patch.object(self.case.engine, 'detect_shop_purchase_confirm', return_value=info):
            self.case.control(dialog, frame, now=101)
            self.case.control(dialog, frame, now=101.9)
            self.app._auto_tap_base.assert_called_once()
            self.case.control(dialog, frame, now=103)
            self.app._auto_tap_base.assert_called_once()
            self.case.control(dialog, frame, now=116)
            self.app._auto_tap_base.assert_called_once()
            self.assertTrue(dialog.get('shop_stall_reason'))
            pending['stage'] = 'result_confirm_clicked'
            self.case.control(dialog, frame, now=118)
            self.app._auto_tap_base.assert_called_once()
