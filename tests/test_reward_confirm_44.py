"""Current-frame reward checks on real controls with simulated peripheral motion."""
import unittest
from unittest.mock import patch

from liming_maze_assistant import App
from tests import test_reward_animation_42 as replay


class RewardConfirmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        replay.WinAnimationTests.setUpClass()
        cls.addClassCleanup(replay.WinAnimationTests.doClassCleanups)

    def setUp(self):
        c = self.c = replay.WinAnimationTests()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.second = c.cards.copy()
        self.second[:, :64] = 255 - self.second[:, :64]

    def pair(self):
        c = self.c
        first = c.observe(c.cards.copy(), 0, control=False)
        self.assertNotIn('verified_reward', first)
        self.assertTrue(first['fast_next_capture'])
        return c.observe(self.second, .2, control=False)

    def test_scenery_only_can_move_on_second_capture_and_offer_must_be_live(self):
        c = self.c
        r = self.pair()
        self.assertGreater(r['auto_guard_diff'], 2.5)
        self.assertTrue(r['reward_foreground_stable'])
        self.assertEqual(r['reward_card_scope'][0], c.serial)
        self.assertEqual(r['verified_reward'][0], 'role_3_choice')
        for obj, field, value in (
            (c.engine, '_api_roster_owner_scope', ('other',)),
            (c.app, '_recognition_pause_generation', 1),
            (c.app, '_auto_shop_pending_purchase', {'slot': 1}),
            (c.app, '_auto_battle_running_lock', True),
        ):
            with patch.object(obj, field, value, create=True):
                self.assertIsNone(App._auto_choose_reward_card(c.app, c.serial, self.second, r))
        with patch.dict(c.api, candidateUnits=c.api['candidateUnits'][::-1]):
            self.assertIsNone(App._auto_choose_reward_card(c.app, c.serial, self.second, r))
        with patch.object(c.engine, 'detect_shop_purchase_confirm', return_value={'visible':True}):
            self.assertIsNone(App._auto_choose_reward_card(c.app, c.serial, self.second, r))
        c.app.adb.tap.assert_not_called()
        self.assertTrue(App._auto_choose_reward_card(c.app, c.serial, self.second, r))
        c.app.adb.tap.assert_called_once()

    def test_card_body_title_and_button_motion_block_foreground_confirmation(self):
        for x, y in ((361, 30), (144, 120), (404, 182), (612, 210), (151, 375)):
            with self.subTest(x=x, y=y):
                self.c.app._reset_auto_action_guard()
                self.second = self.c.cards.copy()
                self.second[:, :64] = 255 - self.second[:, :64]
                self.second[y:y+35, x:x+52] = 0
                self.assertNotIn('verified_reward', self.pair())
        self.c.app.adb.tap.assert_not_called()

    def test_missing_identity_stale_or_other_block_or_shop_cannot_accelerate(self):
        c = self.c
        for update in (dict(observedAt=c.wall()-27), dict(currentBlockId=10202),
                       dict(enterId=909), dict(endpoint='/labyrinth/shop_buy')):
            with self.subTest(**update), patch.dict(c.api, update):
                c.app._reset_auto_action_guard()
                self.assertNotIn('verified_reward', self.pair())
        c.app.adb.tap.assert_not_called()

    def test_fresh_capture_cannot_override_the_click_cooldown(self):
        c = self.c
        c.next_page()
        r = dict(state='battle_success')
        self.assertTrue(App._reward_just_tapped(c.app, c.serial, r))
        self.assertFalse(App._reward_just_tapped(c.app, 'another', r))
        self.assertFalse(App._reward_just_tapped(c.app, c.serial, dict(state='shop')))
        with patch.dict(c.app.cfg.data['monitor'], fast_verified_actions=False):
            self.assertFalse(App._reward_just_tapped(c.app, c.serial, r))
        c.observe(c.cards.copy(), .10)
        guarded = c.observe(self.second, .25)
        self.assertFalse(guarded['auto_wait_ready'])
        c.app.adb.tap.assert_called_once()
        c.observe(c.cards.copy(), .5)
        self.assertEqual(c.app.adb.tap.call_count, 2)

    def test_close_glow_never_acknowledges_a_second_tap_in_transition(self):
        c = self.c
        c.next_page()
        c.observe(c.joined.copy(), .5)
        c.observe(c.joined.copy(), .7)
        self.assertEqual(c.app.adb.tap.call_count, 2)
        self.assertTrue(App._reward_just_tapped(c.app, c.serial, dict(state='role_joined_popup')))
        changed = c.joined.copy()
        changed[105:335, :180] = 255 - changed[105:335, :180]
        c.observe(changed.copy(), .95)
        r = c.observe(changed.copy(), 1.20)
        self.assertTrue(r['auto_wait_ready'])
        self.assertFalse(r['auto_click_retry_ready'])
        self.assertEqual(c.app.adb.tap.call_count, 2)
        self.assertTrue(c.observe(changed.copy(), 4., control=False)['auto_click_retry_ready'])

    def test_positive_anchors_use_fewer_searches_with_the_same_decision(self):
        c = self.c
        def probe(fast, method, image, watched):
            with patch.dict(c.app.cfg.data['monitor'], fast_verified_actions=fast), \
                    patch.object(c.engine, watched, wraps=getattr(c.engine, watched)) as calls:
                matched = method(image)[0]
                return matched, calls.call_count
        for method, frame, watched in (
            (c.engine._battle_success_dual_anchor, c.win, '_match_template_masked'),
            (c.engine._role_choice_titles_visual, c.cards, '_shop_purchase_confirm_phash'),
            (c.engine._role_joined_title_visual, c.joined, '_shop_purchase_confirm_phash'),
        ):
            with self.subTest(probe=method.__name__):
                ok, count = probe(True, method, frame, watched)
                slow, old_count = probe(False, method, frame, watched)
                self.assertTrue(ok and slow)
                self.assertLess(count, old_count)
