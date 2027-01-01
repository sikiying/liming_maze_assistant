"""One-capture processing and guarded follow-ups. No live inputs."""
import unittest
from unittest.mock import patch

import numpy as np

from liming_maze_assistant import App, DecisionEngine, _FrameChecks, normalize_frame
from tests import test_reward_transition as cards
from tests import test_shop_viewport as shop
from tests.test_verified_actions import guard_app


class CurrentCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cards.RewardTransitionTests.setUpClass()
        cls.addClassCleanup(cards.RewardTransitionTests.engine.ocr.close)

    def setUp(self):
        self.c = cards.RewardTransitionTests()
        self.c.setUp()
        self.c.app.cfg = self.c.engine.cfg
        self.app = guard_app(self.c.app)
        self.engine = self.c.engine

    def test_one_viewport_per_classification_never_carried_between_frames(self):
        raw = self.c.cards.copy()
        original = normalize_frame(raw)
        first = _FrameChecks(self.engine, raw)
        self.assertEqual(first.visual_state()[0], 'role_3_choice')
        self.assertTrue(np.array_equal(first.image, original))
        raw.fill(0)
        second = _FrameChecks(self.engine, raw)
        self.assertFalse(np.any(second.image))
        self.assertFalse(np.shares_memory(first.image, second.image))
        self.assertNotEqual(second.visual_state()[0], 'role_3_choice')

    def test_real_animation_cards_join_and_win_match_full_mode(self):
        for name in ('animation', 'cards', 'joined', 'win'):
            frame = getattr(self.c, name)
            observed = []
            for fast in (False, True):
                self.engine.cfg.data['monitor']['fast_verified_actions'] = fast
                result = self.engine.analyze(frame.copy())
                observed.append((result['state'], result.get('role_choice_index')))
            self.assertEqual(observed[0], observed[1], name)
            self.assertEqual(self.engine.last_battle_success_debug.get('title_skipped', False),
                             name in ('animation', 'cards') and observed[0][0] != 'battle_success'
                             if name != 'joined' else True)

    def test_equipment_still_needs_two_observations_and_action_interval(self):
        self.engine.special_equipment_phase = 'need_auto'
        self.app._configured_click_point = lambda _: (416, 390)
        self.app._auto_ready = lambda: False
        frame = np.zeros((469, 833, 3), np.uint8)
        frame[371:409, 345:485] = (240, 130, 25)
        def observe(**kw):
            return self.app._apply_auto_action_guard(frame.copy(), dict(
                state='special_equipment_setup', state_score=.99, **kw))
        first = observe()
        self.assertTrue(first['fast_next_capture'])
        self.assertFalse(first['auto_state_confirmed'])
        self.assertNotIn('fast_next_capture', observe(reused=True))
        self.assertFalse(observe()['auto_state_confirmed'])
        second = observe()
        self.assertTrue(second['auto_state_confirmed'])
        self.assertFalse(second['auto_wait_ready'])
        self.app._reset_auto_action_guard()
        self.engine.cfg.data['monitor']['fast_verified_actions'] = False
        self.assertNotIn('fast_next_capture', observe())
        self.assertFalse(observe()['auto_state_confirmed'])

    def test_popup_rechecks_current_controls_after_accelerated_capture(self):
        self.app._configured_click_point = lambda _: (416, 390)
        def observe(img):
            return self.app._apply_auto_action_guard(img, self.engine.analyze(img))
        self.assertTrue(observe(self.c.joined.copy())['fast_next_capture'])
        self.assertNotIn('verified_reward', observe(self.c.animation.copy()))
        self.assertNotIn('verified_reward', observe(self.c.joined.copy()))
        self.assertEqual(observe(self.c.joined.copy())['verified_reward'][0], 'role_joined_popup')
        self.app._auto_tap_base.assert_not_called()


class ShopCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shop.ShopViewportTests.setUpClass()
        cls.addClassCleanup(shop.ShopViewportTests.engine.ocr.close)

    def setUp(self):
        self.c = shop.ShopViewportTests()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.c.snapshot['observedAt'] = 100
        self.app = guard_app(self.c.app)
        self.engine = self.c.engine

    def test_real_shop_skips_detail_scan_but_never_buy_dialog(self):
        self.engine.last_state = 'shop'
        def state():
            return DecisionEngine.detect_state(self.engine, self.c.top, use_ocr=False)[0]
        with patch.object(self.engine, '_strict_battle_detail_type', side_effect=AssertionError):
            self.assertEqual(state(), 'shop')
            with patch.object(self.engine, 'detect_shop_purchase_confirm', return_value=dict(
                    visible=True, centered_dialog_present=True, dialog_kind='order')):
                self.assertEqual(state(), 'shop_purchase_confirm')

    def test_verified_offer_requires_two_captures_and_latest_balance_at_tap(self):
        frame = self.c.bottom()
        result = self.c.analyze(frame)
        with patch.object(self.engine, '_shop_page_visual_dual_anchor', return_value=(True, .95, .95, '')):
            def observe():
                return self.app._apply_auto_action_guard(frame.copy(), dict(result))
            self.assertNotIn('verified_shop_view', observe())
            current = observe()
            self.assertTrue(current.get('verified_shop_view'))
            self.c.snapshot['afterCurrencyNum'] -= 1
            self.assertIsNone(self.c.control(current, frame))
            self.app._auto_tap_base.assert_not_called()
            self.assertNotIn('verified_shop_view', observe())

    def test_missing_caption_or_changing_viewport_keeps_normal_verification(self):
        frame = self.c.bottom()
        result = self.c.analyze(frame)
        def observe(r):
            return self.app._apply_auto_action_guard(frame.copy(), dict(r))
        self.assertNotIn('verified_shop_view', observe(result))
        self.assertNotIn('verified_shop_view', observe(result))
        with patch.object(self.engine, '_shop_page_visual_dual_anchor', return_value=(True, .95, .95, '')):
            self.assertNotIn('verified_shop_view', observe(result))
            self.assertNotIn('verified_shop_view', observe(dict(result, shop_scroll_offset=-17)))
            self.assertNotIn('verified_shop_view', observe(dict(result, shop_api_reset_count=99)))
            self.assertNotIn('verified_shop_view', observe(dict(result, shop_scroll_position_observed=False)))
        self.app._auto_tap_base.assert_not_called()
