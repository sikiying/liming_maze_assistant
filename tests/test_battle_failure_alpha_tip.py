"""Reported failure screen with an Alpha tutorial banner, using real pixels."""
from pathlib import Path
import unittest

import cv2

from liming_maze_assistant import cv_imread_unicode, normalize_frame
import tests.test_battle_retreat_flow as harness


class BattleFailureAlphaTipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.BattleRetreatFlowTests.setUpClass()
        cls.raw = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/battle_failure_alpha_tip.png'))
        cls.frame = normalize_frame(cls.raw)

    def setUp(self):
        self.fixture = harness.BattleRetreatFlowTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.engine, self.app = self.fixture.engine, self.fixture.app

    def assert_failure(self, frame):
        confirmed, title, _retry = self.engine._battle_failure_dual_anchor(frame)
        self.assertTrue(confirmed, f'title={title:.6f}')
        self.assertGreaterEqual(title, .58)
        self.assertEqual(self.engine.detect_state(frame, use_ocr=False)[0], 'battle_failure')

    def test_reported_raw_and_normalized_screenshot_without_ocr(self):
        self.assert_failure(self.raw)
        self.assert_failure(self.frame)

    def test_common_capture_resolutions_preserve_failure_identity(self):
        for width, height in ((960, 540), (1280, 720), (1920, 1080)):
            with self.subTest(size=(width, height)):
                self.assert_failure(cv2.resize(self.frame, (width, height), interpolation=cv2.INTER_CUBIC))

    def test_character_and_tutorial_banner_are_not_recognition_anchors(self):
        for brightness in (25, 225):
            changed = self.frame.copy()
            changed[115:360, :260] = brightness
            changed[115:360, 315:790] = brightness
            self.assert_failure(changed)

    def test_buttons_without_failure_title_cannot_identify_a_failure(self):
        changed = self.frame.copy()
        changed[:94, 145:680] = 30
        self.assertFalse(self.engine._battle_failure_dual_anchor(changed)[0])
        self.assertNotEqual(self.engine.detect_state(changed, use_ocr=False)[0], 'battle_failure')

    def test_fresh_enemy_api_cannot_hide_the_actual_failure_page(self):
        for kind in ('normal', 'ex', 'boss'):
            with self.subTest(kind=kind):
                self.engine.current_api_battle_quest['kind'] = kind
                self.assert_failure(self.frame)

    def test_success_map_team_shop_and_end_dialogs_are_not_failure_pages(self):
        fixtures = Path(__file__).parent / 'fixtures'
        names = ('route_map_10202.png', 'team_setup_retry_live.png', 'boss_team2_selected.png',
                 'final_boss_score_details.png', 'final_boss_score_details_47600.png',
                 'battle_end_reward_exit_map.png', 'ex_detail_layout.png')
        for name in names:
            with self.subTest(name=name):
                frame = cv_imread_unicode(str(fixtures / name))
                self.assertIsNotNone(frame)
                self.assertNotEqual(self.engine.detect_state(frame, use_ocr=False)[0], 'battle_failure')
        for state, frame in self.fixture.frames.items():
            if state != 'battle_failure':
                with self.subTest(state=state):
                    self.assertEqual(self.engine.detect_state(frame, use_ocr=False)[0], state)

    def test_real_failure_screen_reaches_guarded_retry_without_ending_challenge(self):
        self.fixture.frames = dict(self.fixture.frames)
        self.fixture.frames['battle_failure'] = self.frame
        action, result = self.fixture.drive('battle_failure')
        self.assertEqual(result['state'], 'battle_failure')
        self.assertIsNotNone(action)
        self.assertEqual(self.app._auto_battle_failure_count, 1)
        self.assertTrue(self.app._auto_tap_base.call_args_list)
        self.assertTrue(all(call.args[2:4] == (720, 429)
                            for call in self.app._auto_tap_base.call_args_list))


if __name__ == '__main__':
    unittest.main()
