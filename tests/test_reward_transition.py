from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2

from liming_maze_assistant import App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode


class RewardTransitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = DecisionEngine(ConfigManager(CONFIG_PATH))
        base = Path(__file__).parent / 'fixtures'
        cls.win = cv_imread_unicode(str(base / 'battle_win_before_role_choice.png'), cv2.IMREAD_COLOR)
        cls.animation = cv_imread_unicode(str(base / 'battle_reward_animation.png'), cv2.IMREAD_COLOR)
        cls.cards = cv_imread_unicode(str(base / 'battle_role_choice.png'), cv2.IMREAD_COLOR)
        cls.joined = cv_imread_unicode(str(base / 'roles_joined.png'), cv2.IMREAD_COLOR)

    def setUp(self):
        self.api = {'active': True, 'observedAt': time.time(), 'maxAgeSeconds': 300,
                    'endpoint': '/labyrinth/battle_finish', 'selectionKind': 'role_selection',
                    'itemId': 21000000, 'candidateUnits': [
                        {'unitId': uid, 'unitType': 1, 'slot': i + 1}
                        for i, uid in enumerate((127701, 112201, 180401))]}
        self.engine.current_api_choice_selection = self.api
        self.engine.current_api_role_selection = self.api
        self.engine.waiting_for_role_join_popup = False
        self.engine.last_state = 'unknown'
        self.app = SimpleNamespace(engine=self.engine, _auto_ready=lambda: True, _auto_tap_base=Mock())
        self.app._find_three_choice_button = lambda frame, index: App._find_three_choice_button(self.app, frame, index)
        self.result = {'state': 'role_3_choice', 'role_choice_ready': True, 'role_choice_all_known': True,
                       'role_choice_index': 2, 'role_choice_name': '佩可莉姆（公主）'}

    def test_pending_api_reward_does_not_cover_win_screen(self):
        for kind in ('role_selection', 'attribute_3_choice', 'relic_3_choice'):
            with self.subTest(kind=kind):
                self.api['selectionKind'] = kind
                self.api['choices'] = [{'rewardId': 31400000, 'choiceNum': 1}]
                self.assertEqual(self.engine.detect_state(self.win, use_ocr=False)[0], 'battle_success')

    def test_reward_animation_waits_for_controls_without_claiming_selection(self):
        result = self.engine.analyze(self.animation)
        self.assertEqual(result['state'], 'reward_pending')
        self.assertFalse(self.engine.waiting_for_role_join_popup)
        self.assertNotIn('role_choice_index', result)

    def test_join_context_cannot_turn_animation_into_close_dialog(self):
        self.engine.waiting_for_role_join_popup = True
        self.assertEqual(self.engine.analyze(self.animation)['state'], 'reward_pending')

    def test_real_join_dialog_takes_precedence_over_pending_api(self):
        self.assertEqual(self.engine.detect_state(self.joined, use_ocr=False)[0], 'role_joined_popup')

    def test_real_cards_keep_api_identities(self):
        with patch.object(self.engine, 'detect_roles_on_fixed_grid', side_effect=AssertionError('Do not re-identify API roles')):
            result = self.engine.analyze(self.cards)
        self.assertEqual(result['state'], 'role_3_choice')
        self.assertEqual([x['name'] for x in result['role_choice_candidates']],
                         ['琳德', '香澄（魔法少女）', '佩可莉姆（公主）'])
        self.assertFalse(self.engine.waiting_for_role_join_popup)

    def test_background_has_no_choice_button_or_fixed_coordinate_fallback(self):
        for frame in (self.win, self.animation):
            self.assertEqual(DecisionEngine._three_choice_button_centers(frame), [])
            self.assertIsNone(App._find_three_choice_button(self.app, frame, 2)[0])
            self.assertIsNone(App._auto_choose_reward_card(self.app, 'device', frame, self.result))
        self.app._auto_tap_base.assert_not_called()
        self.assertFalse(self.engine.waiting_for_role_join_popup)

    def test_actual_selection_targets_visible_button_and_arms_animation(self):
        action = App._auto_choose_reward_card(self.app, 'device', self.cards, self.result)
        self.assertTrue(action)
        args = self.app._auto_tap_base.call_args.args
        self.assertLessEqual(abs(args[2] - 657), 3)
        self.assertLessEqual(abs(args[3] - 385), 3)
        self.assertTrue(self.engine.waiting_for_role_join_popup)

    def test_three_choice_retries_are_bounded_despite_generic_retry_flag(self):
        for attempt in range(12):
            self.result['auto_click_retry_ready'] = True
            with patch('liming_maze_assistant.time.monotonic', return_value=10 + attempt * 2.1):
                App._auto_choose_reward_card(self.app, 'device', self.cards, self.result)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)
        self.assertIn('停止重复点击', self.result['operation'])

    def test_attributes_and_relics_use_same_physical_click_guard(self):
        for prefix in ('attribute', 'relic'):
            result = {'state': prefix + '_3_choice', prefix + '_choice_ready': True,
                      prefix + '_choice_index': 1, prefix + '_choice_name': 'from API'}
            self.assertIsNone(App._auto_choose_reward_card(self.app, 'device', self.win, result))
        self.app._auto_tap_base.assert_not_called()

    def test_new_api_reward_has_its_own_retry_budget(self):
        for attempt in range(3):
            with patch('liming_maze_assistant.time.monotonic', return_value=10 + attempt * 3):
                App._auto_choose_reward_card(self.app, 'device', self.cards, self.result)
        self.api['observedAt'] = time.time()
        with patch('liming_maze_assistant.time.monotonic', return_value=25):
            self.assertTrue(App._auto_choose_reward_card(self.app, 'device', self.cards, self.result))
        self.assertEqual(self.app._auto_reward_choice_session['attempts'], 1)


if __name__ == '__main__':
    unittest.main()
