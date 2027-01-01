"""The reported 0.870 map must release a stale battle lock without clicking."""
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from liming_maze_assistant import App, cv_imread_unicode, normalize_frame
import tests.test_battle_retreat_flow as harness


class BattleLockMapRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.BattleRetreatFlowTests.setUpClass()
        cls.frame = normalize_frame(cv_imread_unicode(str(Path(__file__).parent /
            'fixtures/route_map_false_battle_lock_20261113.png')))

    def setUp(self):
        self.flow = harness.BattleRetreatFlowTests()
        self.flow.setUp()
        self.app, self.engine = self.flow.app, self.flow.engine
        self.app._auto_battle_running_lock = True
        self.app._auto_battle_lock_confirmed_by_buttons = True
        self.app._auto_battle_lock_armed_at = time.monotonic()-240
        self.app._auto_battle_exit_route_hits = 0

    def control(self, state='route_map', **kwargs):
        result = self.flow.ready(state, **kwargs)
        return App._auto_control(self.app, 'fake-device', self.frame, result)

    def test_reported_frame_is_a_map_with_score_below_the_old_unlock_threshold(self):
        self.assertFalse(self.engine._battle_running_three_anchor(self.frame)[0])
        self.assertTrue(self.engine.detect_route_map_by_retreat(self.frame, False)[0])
        _, score, _ = self.engine.find_route_retreat_button(self.frame)
        self.assertGreaterEqual(score, .84)
        self.assertLess(score, .88)
        self.assertTrue(self.engine._route_map_footer_confirmation(self.frame, score, False)[0])
        self.assertEqual(self.engine.analyze(self.frame)['state'], 'route_map')

    def test_three_confirmed_map_frames_release_all_lock_fields_and_require_fresh_api_verification(self):
        for _ in range(2):
            self.control()
            self.assertTrue(self.app._auto_battle_running_lock)
        self.control()
        self.assertFalse(self.app._auto_battle_running_lock)
        self.assertFalse(self.app._auto_battle_lock_confirmed_by_buttons)
        self.assertEqual(self.app._auto_battle_lock_armed_at, 0)
        self.assertTrue(self.app._auto_route_verify_needed)
        self.assertEqual(self.app._auto_route_cycle_phase, 'need_verify')
        self.assertEqual(self.app._auto_route_last_verified, {})
        self.app._auto_tap_base.assert_not_called()

    def test_weak_map_without_the_four_footer_labels_does_not_unlock(self):
        with patch.object(self.engine, '_route_map_footer_confirmation', return_value=(False, 'labels absent')):
            for _ in range(6): self.control()
        self.assertTrue(self.app._auto_battle_running_lock)
        self.app._auto_tap_base.assert_not_called()

    def test_map_confirmations_must_be_consecutive_across_a_real_battle_frame(self):
        self.control()
        self.control()
        self.control('battle_running', battle_buttons_confirmed=True)
        self.assertEqual(self.app._auto_battle_exit_route_hits, 0)
        self.control()
        self.assertTrue(self.app._auto_battle_running_lock)
        self.assertEqual(self.app._auto_battle_exit_route_hits, 1)

    def test_one_transient_battle_frame_cannot_arm_a_new_lock(self):
        self.app._auto_battle_running_lock = False
        self.app._auto_battle_lock_confirmed_by_buttons = False
        self.control('battle_running', battle_buttons_confirmed=True)
        self.assertFalse(self.app._auto_battle_running_lock)
        self.control('battle_running', battle_buttons_confirmed=False)
        self.assertFalse(self.app._auto_battle_running_lock)
        self.control('battle_running', battle_buttons_confirmed=True)
        self.assertFalse(self.app._auto_battle_running_lock)
        self.control('battle_running', battle_buttons_confirmed=True)
        self.assertTrue(self.app._auto_battle_running_lock)

    def test_a_recovery_pause_also_breaks_consecutive_map_confirmation(self):
        self.control()
        self.control()
        self.app._handle_autopcr_recovery = lambda *_: (True, 'waiting for login')
        self.control('unknown')
        self.assertEqual(self.app._auto_battle_exit_route_hits, 0)

    def test_high_template_scores_without_circular_buttons_do_not_confirm_combat(self):
        with patch('liming_maze_assistant.cv2.HoughCircles', return_value=None), \
                patch.object(self.engine, '_match_template', return_value=1.0):
            running, debug = self.engine._battle_running_three_anchor(self.frame)
        self.assertEqual(debug['template_hits'], 3)
        self.assertEqual(debug['circle_hits'], 0)
        self.assertFalse(running)
