"""Replay actual WIN, loot and card pixels with a fake clock, progress and ADB."""
import json
from pathlib import Path
import unittest
from types import MethodType
from unittest.mock import Mock, patch

from liming_maze_assistant import App, DecisionEngine, normalize_frame
from tests import test_reward_transition as fixtures
from tests.test_boss_real_fixture_api import real_app
from tests.test_verified_actions import guard_app


class WinAnimationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.RewardTransitionTests.setUpClass()
        cls.addClassCleanup(fixtures.RewardTransitionTests.engine.ocr.close)

    def setUp(self):
        self.clock = self.enterContext(patch('liming_maze_assistant.time.monotonic', return_value=10.))
        self.wall = self.enterContext(patch('liming_maze_assistant.time.time', return_value=1800000000.))
        case = fixtures.RewardTransitionTests()
        case.setUp()
        self.api, self.engine = case.api, case.engine
        weights = Path(__file__).resolve().parents[1] / 'config/role_weights.json'
        self.enterContext(patch.dict(self.engine.cfg.data, roles=json.loads(weights.read_text('utf8'))['roles']))
        self.api.update(enterId=77, currentBlockId=10201)
        self.progress = dict(enterId=77, blockId=10201, area=1, observedAt=self.wall(), maxAgeSeconds=300)
        self.engine.current_api_progress_context = self.progress
        self.engine._api_roster_owner_scope = ('offline-fixture','fixture','offline','cn-bilibili')
        self.win, self.animation, self.cards, self.joined = (
            normalize_frame(x) for x in (case.win, case.animation, case.cards, case.joined))
        self.enterContext(patch.dict(self.engine.cfg.data['monitor'],
                                     auto_action_wait_seconds=.4, auto_no_change_retry_seconds=3., use_ocr=False))
        app = self.app = guard_app(real_app(self.engine.cfg, self.engine))
        self.serial = app._active_serial
        app._recognition_pause_generation = 0
        app._auto_ready = MethodType(App._auto_ready, app)
        app._auto_last_action_at = 0.
        app._auto_initial_session_active = False
        app._autopcr_recovery_phase = 'none'
        app._auto_team_selected_names = set()
        app._auto_team_committed_names = set()
        app._auto_team_click_failures = {}
        app._reset_auto_team_session()
        app._refresh_battle_failure_count_ui = Mock()
        app._auto_tap_base = Mock(wraps=app._auto_tap_base)

    def observe(self, img, t, *, reused=False, control=True):
        self.clock.return_value = 10 + t
        self.wall.return_value = 1800000000. + t
        result = self.engine.analyze(img)
        result['reused'] = reused
        self.app._apply_auto_action_guard(img, result)
        self.app._apply_auto_click_retry_guard(img, result)
        if control:
            self.app._auto_control(self.serial, img, result)
        return result

    def next_page(self):
        result = self.observe(self.win.copy(), 0.)
        self.assertEqual(result['state'], 'battle_success')
        self.app.adb.tap.assert_called_once()
        x, y = self.app.adb.tap.call_args.args[1:]
        self.assertTrue(680 < x < 780 and 390 < y < 455)
        self.assertTrue(self.app._win_reward_window)
        self.assertEqual(self.app._reward_follow[:2], (self.serial, 0))

    def test_win_animation_then_actual_cards(self):
        self.next_page()
        first = self.observe(self.animation.copy(), .5)
        self.assertEqual(first['state'], 'reward_pending')
        self.assertTrue(first['fast_next_capture'])
        self.assertNotIn('verified_win_loot', first)
        self.app.adb.tap.assert_called_once()
        second = self.observe(self.animation.copy(), .8)
        self.assertTrue(second['verified_win_loot'])
        self.assertEqual(self.app.adb.tap.call_count, 2)
        self.assertEqual(self.app.adb.tap.call_args.args, (self.serial, 416, 328))
        self.assertIsNone(self.app._win_reward_window)
        self.assertFalse(self.engine.waiting_for_role_join_popup)
        self.observe(self.animation.copy(), 1.3)
        self.observe(self.animation.copy(), 1.7)
        self.assertEqual(self.app.adb.tap.call_count, 2)
        cards = self.observe(self.cards.copy(), 2.)
        self.assertEqual(cards['state'], 'role_3_choice')
        self.assertNotIn('verified_win_loot', cards)
        self.observe(self.cards.copy(), 2.3)
        self.assertEqual(self.app.adb.tap.call_count, 3)
        self.assertGreater(self.app.adb.tap.call_args.args[2], 365)
        self.app.adb.swipe.assert_not_called()

    def ready(self):
        self.next_page()
        self.observe(self.animation.copy(), .5)
        img = self.animation.copy()
        result = self.observe(img, .8, control=False)
        self.assertTrue(result.get('verified_win_loot'))
        return img, result

    def test_animation_without_a_successful_win_tap_cannot_advance(self):
        self.app._auto_tap_base.return_value = False
        self.observe(self.win.copy(), 0.)
        self.assertFalse(getattr(self.app, '_win_reward_window', None))
        for t in (.4, .8):
            self.assertNotIn('verified_win_loot', self.observe(self.animation.copy(), t))
        self.app.adb.tap.assert_not_called()

    def test_reused_or_same_array_and_too_fast_or_delayed_pairs(self):
        self.next_page()
        frame = self.animation.copy()
        for t, img, reuse in ((.5, frame, False), (.8, frame, False),
                              (1., self.animation.copy(), True), (1.2, self.animation.copy(), False),
                              (1.24, self.animation.copy(), False), (3., self.animation.copy(), False)):
            r = self.observe(img, t, reused=reuse)
            self.assertNotIn('verified_win_loot', r)
            if reuse or t > 2:
                self.assertNotIn('fast_next_capture', r)
        self.app.adb.tap.assert_called_once()

    def test_first_pair_does_not_override_configured_wait_or_retry(self):
        self.next_page()
        self.observe(self.animation.copy(), .1)
        r = self.observe(self.animation.copy(), .25)
        self.assertFalse(r['auto_wait_ready'])
        self.app.adb.tap.assert_called_once()
        image = self.animation.copy()
        r = self.observe(image, .6, control=False)
        self.assertTrue(r['verified_win_loot'])
        for key in ('auto_wait_ready','auto_page_stable','auto_state_confirmed','auto_click_retry_ready'):
            with self.subTest(key=key):
                self.assertIsNone(self.app._advance_win_loot(self.serial, image, dict(r, **{key:False})))
        self.app.adb.tap.assert_called_once()

    def test_new_progress_candidates_and_stale_offer_revoke_confirmation(self):
        img, r = self.ready()
        for source, change in (
            (self.progress, dict(enterId=99)), (self.progress, dict(blockId=10202)),
            (self.progress, dict(observedAt=self.wall()-301)),
            (self.api, dict(endpoint='/labyrinth/move')), (self.api, dict(observedAt=self.wall()-26)),
            (self.api, dict(observedAt=self.wall()+1)), (self.api, dict(enterId=999)),
            (self.api, dict(currentBlockId=10202)), (self.api, dict(active=False)),
            (self.api, dict(candidateUnits=self.api['candidateUnits'][:2])),
            (self.api, dict(candidateUnits=self.api['candidateUnits'][::-1])),
        ):
            with self.subTest(keys=tuple(change)), patch.dict(source, change):
                self.assertIsNone(self.app._advance_win_loot(self.serial, img, r))
        self.assertIsNone(self.app._advance_win_loot('other', img, r))
        self.app.adb.tap.assert_called_once()

    def test_pause_device_owner_combat_and_shop_locks_block_final_input(self):
        img, r = self.ready()
        for obj, key, value in (
            (self.app, '_recognition_paused', True), (self.app, '_recognition_pause_generation', 2),
            (self.app, '_active_serial', 'different'), (self.engine, '_api_roster_owner_scope', ('different',)),
            (self.app, '_auto_battle_running_lock', True), (self.app, '_auto_shop_pending_purchase', {'slot': 1}),
            (self.app, '_auto_shop_refresh_pending', True), (self.engine, 'waiting_for_role_join_popup', True),
        ):
            with self.subTest(key=key), patch.object(obj, key, value, create=True):
                self.assertIsNone(self.app._advance_win_loot(self.serial, img, r))
        self.app.adb.tap.assert_called_once()

    def test_fast_disabled_after_confirmation_or_window_expiry(self):
        img, r = self.ready()
        with patch.dict(self.engine.cfg.data['monitor'], fast_verified_actions=False):
            self.assertIsNone(self.app._advance_win_loot(self.serial, img, r))
            self.assertNotIn('fast_next_capture', self.observe(img, 1.))
        self.clock.return_value = 14.01
        self.assertIsNone(self.app._advance_win_loot(self.serial, img, r))
        self.app.adb.tap.assert_called_once()

    def test_disabled_at_win_does_not_grant_a_later_animation_tap(self):
        with patch.dict(self.engine.cfg.data['monitor'], fast_verified_actions=False):
            self.observe(self.win.copy(), 0)
        self.assertIsNone(self.app._win_reward_window)
        for t in (.5, .8):
            self.assertNotIn('verified_win_loot', self.observe(self.animation.copy(), t))
        self.app.adb.tap.assert_called_once()

    def test_obscured_text_or_blank_strip_and_foreground_dialog_cannot_advance(self):
        img, r = self.ready()
        for x, y, w, h in ((316,122,62,17), (380,118,74,24), (364,310,102,36), (132,288,48,85)):
            changed = img.copy()
            changed[y:y+h, x:x+w] = 0
            self.assertFalse(DecisionEngine._win_loot_panel(changed))
            self.assertIsNone(self.app._advance_win_loot(self.serial, changed, r))
        for key in ('visible', 'centered_dialog_present', 'ssl_error', 'autopcr_error'):
            with patch.object(self.engine, 'detect_shop_purchase_confirm', return_value={key:True}):
                self.assertIsNone(self.app._advance_win_loot(self.serial, img, r))
        self.app.adb.tap.assert_called_once()

    def test_real_cards_join_or_next_never_receive_the_animation_tap(self):
        img, r = self.ready()
        for other in (self.cards, self.joined, self.win):
            self.assertIsNone(self.app._advance_win_loot(self.serial, other, r))
        with patch.object(self.engine, '_battle_success_dual_anchor', return_value=(True, .99, .99)):
            self.assertIsNone(self.app._advance_win_loot(self.serial, img, r))
        self.assertIsNone(self.app._advance_win_loot(self.serial, img, dict(r, reused=True)))
        self.app.adb.tap.assert_called_once()

    def test_only_stationary_title_and_button_can_ignore_moving_background(self):
        self.next_page()
        first = self.observe(self.joined.copy(), .45, control=False)
        self.assertNotIn('verified_reward', first)
        second = self.joined.copy()
        second[110:300, :175] = 255 - second[110:300, :175]
        confirmed = self.observe(second, .75, control=False)
        self.assertGreater(confirmed['auto_guard_diff'], 2.5)
        self.assertTrue(confirmed.get('reward_foreground_stable'))
        self.assertEqual(confirmed['verified_reward'][0], 'role_joined_popup')
        covered = self.joined.copy()
        covered[356:403,330:507] = 0
        self.assertNotIn('verified_reward', self.observe(covered, .95, control=False))
        self.app.adb.tap.assert_called_once()

    def test_unrelated_or_late_popup_needs_whole_screen_stability(self):
        self.next_page()
        self.observe(self.joined.copy(), 3., control=False)
        changed = self.joined.copy()
        changed[110:300, :175] = 255 - changed[110:300, :175]
        self.assertNotIn('verified_reward', self.observe(changed, 3.3, control=False))
        self.app.adb.tap.assert_called_once()

    def test_already_advanced_offer_cannot_be_rearmed(self):
        frame, result = self.ready()
        window = self.app._win_reward_window
        self.assertTrue(self.app._advance_win_loot(self.serial, frame, result))
        self.app._win_reward_window = window
        self.clock.return_value += .6
        self.assertIsNone(self.app._advance_win_loot(self.serial, frame.copy(), result))
        self.assertEqual(self.app.adb.tap.call_count, 2)


if __name__ == '__main__':
    unittest.main()
