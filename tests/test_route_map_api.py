import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2

from liming_maze_assistant import App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode


class RouteMapApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = ConfigManager(CONFIG_PATH)
        config.save = Mock()  # Page-entry bookkeeping must not save user settings in replay tests.
        cls.engine = DecisionEngine(config)
        cls.engine.cfg.data['monitor']['use_ocr'] = False
        cls.base = Path(__file__).parent / 'fixtures'
        cls.frame = cv_imread_unicode(str(cls.base / 'route_map_10202.png'), cv2.IMREAD_COLOR)

    def setUp(self):
        self.context = {'blockId': 10202, 'area': 1, 'column': 2, 'row': 2,
                        'statusType': 0, 'observedAt': time.time(), 'maxAgeSeconds': 30}
        self.engine.current_api_progress_context = self.context
        self.engine.current_api_choice_selection = None
        self.engine.current_api_role_selection = None
        self.engine.current_region = 0
        self.engine.last_state = 'unknown'
        self.engine.waiting_for_role_join_popup = False
        self.engine._unknown_deep_scan_last_at = 0

    def test_fresh_api_confirms_weak_template_and_sets_region_without_ocr(self):
        with patch.object(self.engine.ocr, 'read_line', side_effect=AssertionError('API must win')):
            result = self.engine.analyze(self.frame)
        self.assertEqual(result['state'], 'route_map')
        self.assertEqual(self.engine.get_route_region(), 1)
        self.assertTrue(any('currentBlockId=10202' in text for text in result['details']))

    def test_light_scan_uses_same_api_and_footer_rules(self):
        self.assertTrue(self.engine.detect_route_map_light(self.frame)[0])

    def test_returned_map_clears_stale_role_animation_wait(self):
        self.engine.waiting_for_role_join_popup = True
        self.assertEqual(self.engine.analyze(self.frame)['state'], 'route_map')
        self.assertFalse(self.engine.waiting_for_role_join_popup)

    def test_stale_or_nonidle_api_never_supplies_position(self):
        for changes in ({'observedAt': time.time() - 31}, {'observedAt': time.time() + 10},
                        {'statusType': 5}, {'statusType': None}, {'blockId': 0}, {'area': 0}):
            with self.subTest(changes=changes):
                self.engine.current_api_progress_context = dict(self.context, **changes)
                self.assertIsNone(self.engine._api_route_map_context())

    def test_no_api_and_ocr_disabled_still_recognizes_both_text_buttons(self):
        self.engine.current_api_progress_context = None
        with patch.object(self.engine.ocr, 'read', side_effect=AssertionError('OCR disabled')), \
             patch.object(self.engine.ocr, 'read_line', side_effect=AssertionError('OCR disabled')):
            self.assertTrue(self.engine.detect_route_map_by_retreat(self.frame, allow_ocr=False)[0])
            self.assertTrue(self.engine.detect_route_map_light(self.frame)[0])
            self.assertEqual(self.engine.analyze(self.frame)['state'], 'route_map')

    def test_fresh_map_api_cannot_expose_controls_behind_other_pages(self):
        for name in ('battle_win_before_role_choice.png', 'roles_joined.png', 'battle_role_choice.png',
                     'initial_role_selection_0_of_3.png', 'battle_reward_animation.png'):
            with self.subTest(name=name):
                frame = cv_imread_unicode(str(self.base / name), cv2.IMREAD_COLOR)
                self.assertFalse(self.engine._route_map_footer_confirmation(frame, .83, False)[0])
                self.assertNotEqual(self.engine.analyze(frame)['state'], 'route_map')

    def test_pending_api_reward_is_protected_from_map_background(self):
        self.engine.current_api_choice_selection = {'active': True, 'selectionKind': 'role_selection',
            'observedAt': time.time(), 'itemId': 21000000, 'candidateUnits': [{'unitId': 180401}]}
        frame = cv_imread_unicode(str(self.base / 'battle_reward_animation.png'), cv2.IMREAD_COLOR)
        with patch.object(self.engine, 'detect_route_map_by_retreat', return_value=(True, 'background map')) as detector:
            self.assertEqual(self.engine.analyze(frame)['state'], 'reward_pending')
        detector.assert_not_called()

    def test_desktop_sync_preserves_idle_api_status(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'labyrinth_progress.json'
            path.write_text(json.dumps({'currentBlockId': 10202, 'currentStatusType': 0,
                'enterId': 54826, 'observedAt': time.time(), 'area': 1, 'column': 2, 'row': 2}), encoding='utf-8')
            app = SimpleNamespace(engine=self.engine,
                _get_route_progress_provider=lambda _: SimpleNamespace(file_path=path, max_age_seconds=30))
            App._sync_api_selection_context(app, 'test-device')
            self.assertEqual(self.engine._api_route_map_context()['statusType'], 0)
            self.assertEqual(self.engine._api_route_map_context()['blockId'], 10202)


if __name__ == '__main__':
    unittest.main()
