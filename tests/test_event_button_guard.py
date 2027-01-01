"""Event identity comes from the API; only the target control must settle."""
import copy
import json
from pathlib import Path
import tempfile
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from labyrinth_events import DEFAULT_API_EVENTS
from liming_maze_assistant import App, ConfigManager, DecisionEngine, cv_imread_unicode


class EventButtonGuardTests(unittest.TestCase):
    def setUp(self):
        rows = copy.deepcopy(DEFAULT_API_EVENTS)
        next(row for row in rows if row['event_id'] == 1111)['selected_choice_id'] = 11112
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(data={'api_event_settings': rows, 'monitor': {
                'auto_global_static_frames_before_action': 5,
                'auto_global_static_diff_threshold': 2.5, 'auto_state_confirm_frames': 5}}),
            engine=SimpleNamespace(
                current_api_event_id='1111', current_api_progress_context={'enterId': 54826, 'blockId': 40402},
                _normalise_api_event_id=DecisionEngine._normalise_api_event_id,
                _api_event_choice_clicks=DecisionEngine._api_event_choice_clicks,
                _event_choice_button_rect=DecisionEngine._event_choice_button_rect,
                _event_options_page_visible=Mock(side_effect=AssertionError('No title classifier for API event'))),
            _auto_ready=lambda: True, _auto_tap_base=Mock())
        for method in ('_api_event_choice_target', '_apply_api_event_button_guard', '_apply_auto_action_guard',
                       '_apply_boss_team_tab_guard', '_apply_battle_failure_button_guard'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.app._auto_guard_signature = App._auto_guard_signature
        App._reset_auto_action_guard(self.app)

    @staticmethod
    def frame(background=30, shift=0, brightness=230, target=True):
        frame = np.full((469, 833, 3), background, dtype=np.uint8)
        if target:
            cv2.rectangle(frame, (449 + shift, 366), (609 + shift, 406), (brightness, 115, 20), -1)
            cv2.putText(frame, 'SELECT', (485 + shift, 393), cv2.FONT_HERSHEY_SIMPLEX,
                        .55, (250, 250, 250), 1, cv2.LINE_AA)
        return frame

    @staticmethod
    def result():
        return {'state': 'event', 'api_event_setting': True, 'api_event_id': '1111',
                'api_event_selected_choice_id': 11112, 'operation': 'API choice'}

    def settle(self, frame=None):
        frame = self.frame() if frame is None else frame
        for _ in range(6):
            result = self.app._apply_auto_action_guard(frame, self.result())
        return result

    def test_animated_background_does_not_block_stable_button_or_api_choice(self):
        for index in range(6):
            frame = self.frame(background=20 if index % 2 else 180)
            result = self.app._apply_auto_action_guard(frame, self.result())
        self.assertGreater(result['auto_guard_diff'], 2.5)
        self.assertTrue(result['auto_page_stable'])
        self.assertTrue(result['auto_state_confirmed'])
        self.assertTrue(App._auto_api_event_choice(self.app, 'device', frame, result))
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (529, 386))
        self.app.engine._event_options_page_visible.assert_not_called()

    def test_api_arrives_before_button_and_static_blank_cannot_trigger_tap(self):
        frame = self.frame(target=False)
        result = self.settle(frame)
        self.assertFalse(result['auto_page_stable'])
        self.assertIn('等待目标按钮显示', result['operation'])
        self.assertIsNone(App._auto_api_event_choice(self.app, 'device', frame, result))
        self.app._auto_tap_base.assert_not_called()

    def test_moving_target_button_cannot_trigger_early_tap(self):
        for index in range(12):
            frame = self.frame(shift=0 if index % 2 else 8)
            result = self.app._apply_auto_action_guard(frame, self.result())
            self.assertFalse(result['auto_event_button_stable'])
            self.assertIsNone(App._auto_api_event_choice(self.app, 'device', frame, result))
        self.app._auto_tap_base.assert_not_called()

    def test_target_fade_restarts_local_confirmation(self):
        self.settle()
        result = self.app._apply_auto_action_guard(self.frame(brightness=130), self.result())
        self.assertFalse(result['auto_event_button_stable'])
        self.assertEqual(result['auto_event_button_hits'], 0)

    def test_disappearing_button_is_rechecked_before_actual_tap(self):
        result = self.settle()
        self.assertIsNone(App._auto_api_event_choice(self.app, 'device', self.frame(target=False), result))
        self.app._auto_tap_base.assert_not_called()

    def test_api_acknowledgement_or_changed_choice_invalidates_old_target(self):
        result = self.settle()
        self.app.engine.current_api_event_id = ''
        self.assertIsNone(App._auto_api_event_choice(self.app, 'device', self.frame(), result))
        self.app.engine.current_api_event_id = '1111'
        row = next(row for row in self.app.cfg.data['api_event_settings'] if row['event_id'] == 1111)
        row['selected_choice_id'] = 11111
        self.assertIsNone(App._auto_api_event_choice(self.app, 'device', self.frame(), result))
        self.app._auto_tap_base.assert_not_called()

    def test_retries_wait_for_response_and_remain_bounded(self):
        result = self.settle()
        with patch('liming_maze_assistant.time.monotonic', return_value=10):
            self.assertTrue(App._auto_api_event_choice(self.app, 'device', self.frame(), result))
        with patch('liming_maze_assistant.time.monotonic', return_value=10.5):
            self.assertIsNone(App._auto_api_event_choice(self.app, 'device', self.frame(), result))
        for attempt in range(9):
            result['auto_click_retry_ready'] = True
            with patch('liming_maze_assistant.time.monotonic', return_value=12 + attempt * 2.1):
                App._auto_api_event_choice(self.app, 'device', self.frame(), result)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)
        self.assertIn('停止重复点击', result['operation'])
        self.app.engine.current_api_progress_context['blockId'] = 50402
        result = self.settle()
        self.assertTrue(App._auto_api_event_choice(self.app, 'device', self.frame(), result))

    def test_new_event_occurrence_requires_new_button_confirmation(self):
        result = self.settle()
        self.app.engine.current_api_progress_context['blockId'] = 50402
        self.assertIsNone(App._auto_api_event_choice(self.app, 'device', self.frame(), result))
        fresh = self.app._apply_auto_action_guard(self.frame(), self.result())
        self.assertFalse(fresh['auto_event_button_stable'])

    def test_actual_game_button_and_no_fixed_coordinate_fallback(self):
        base = Path(__file__).parent / 'fixtures'
        cards = cv_imread_unicode(str(base / 'battle_role_choice.png'), cv2.IMREAD_COLOR)
        self.assertIsNotNone(DecisionEngine._event_choice_button_rect(cards, (657, 385)))
        blank = np.full((469, 833, 3), (230, 115, 20), dtype=np.uint8)
        self.assertIsNone(DecisionEngine._event_choice_button_rect(blank, (529, 386)))

    def test_slot_final_real_buttons_keep_the_configured_slot_and_require_stability(self):
        frame = cv_imread_unicode(Path(__file__).parent / 'fixtures/event_3316_final_choice.png', cv2.IMREAD_COLOR)
        self.assertEqual(frame.shape[:2], (469, 833))
        self.app.engine.current_api_event_id = '3316'
        row = next(row for row in self.app.cfg.data['api_event_settings'] if row['event_id'] == 3316)
        for choice, point in ((33162, (295, 388)), (33161, (536, 388))):
            row['selected_choice_id'] = choice
            for shift in (0, -8):
                with self.subTest(choice=choice, shift=shift):
                    game = cv2.warpAffine(frame, np.float32([[1, 0, 0], [0, 1, shift]]), (833, 469),
                                          borderMode=cv2.BORDER_REPLICATE)
                    if shift:
                        legacy = (298 if choice == 33162 else 536, 411)
                        self.assertIsNone(DecisionEngine._event_choice_button_rect(game, legacy))
                    self.app._auto_event_button_guard = None
                    self.app._auto_event_choice_session = None
                    self.app._auto_tap_base.reset_mock()
                    for index in range(6):
                        result = dict(self.result(), api_event_id='3316', api_event_selected_choice_id=choice)
                        self.app._apply_auto_action_guard(game, result)
                        fired = App._auto_api_event_choice(self.app, 'device', game, result)
                        self.assertEqual(bool(fired), index == 5)
                    self.assertEqual(self.app._auto_tap_base.call_count, 1)
                    self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], point)
                    self.assertIn(f'choice_id={choice}', self.app._auto_tap_base.call_args.args[4])
                    # If the chosen button disappears just before input, a visible
                    # alternative must never substitute for it.
                    occluded = game.copy()
                    x, y = point
                    occluded[y-54:y+54, x-75:x+75] = 100
                    self.app._auto_event_choice_session = None
                    self.assertIsNone(App._auto_api_event_choice(self.app, 'device', occluded, result))
                    self.assertEqual(self.app._auto_tap_base.call_count, 1)

    def test_old_slot_preset_migrates_once_without_changing_user_points(self):
        root = Path(__file__).resolve().parents[1]
        shipped = json.loads((root / 'config/system.json').read_text(encoding='utf-8-sig'))
        preset = 'slot_machine_gamble_stage_3'
        old, centered, custom = [[298, 411], [536, 411]], [[295, 388], [536, 388]], [[289, 402], [536, 411]]
        self.assertEqual(shipped['monitor']['event_recognition']['click_points_by_type'][preset], centered)
        for saved, expected in ((old, centered), (custom, custom), ([], [])):
            with self.subTest(saved=saved), tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)
                document = copy.deepcopy(shipped)
                event = document['monitor']['event_recognition']
                event['builtin_event_catalog_version'] = 7
                event['click_points_by_type'][preset] = saved
                event['click_points_by_type']['api_event_3316'] = custom
                path = directory / 'config/system.json'
                path.parent.mkdir()
                path.write_text(json.dumps(document), encoding='utf-8')
                original = path.read_bytes()
                cfg = ConfigManager(directory / 'liming_maze_config.json')
                saved_event = json.loads(path.read_text(encoding='utf-8-sig'))['monitor']['event_recognition']
                self.assertEqual(cfg.data['monitor']['event_recognition']['builtin_event_catalog_version'], 8)
                if saved == old:
                    self.assertEqual(saved_event['builtin_event_catalog_version'], 8)
                else:
                    self.assertEqual(path.read_bytes(), original)
                self.assertEqual(saved_event['click_points_by_type'][preset], expected)
                row = next(row for row in DEFAULT_API_EVENTS if row['event_id'] == 3316)
                self.assertEqual(DecisionEngine._api_event_choice_clicks(saved_event, row), [tuple(p) for p in custom])
                cfg.data['monitor']['event_recognition']['click_points_by_type'][preset] = old
                cfg.save()
                reopened = ConfigManager(cfg.path).data['monitor']['event_recognition']
                self.assertEqual(reopened['click_points_by_type'][preset], old)

    def test_first_stable_frame_does_not_click_immediately(self):
        result = self.app._apply_auto_action_guard(self.frame(), self.result())
        self.assertFalse(result['auto_event_button_stable'])
        self.assertIsNone(App._auto_api_event_choice(self.app, 'device', self.frame(), result))

    def test_non_event_pages_keep_whole_page_stability_guard(self):
        for index in range(8):
            result = self.app._apply_auto_action_guard(self.frame(background=30 if index % 2 else 180), {'state': 'shop'})
        self.assertFalse(result['auto_page_stable'])
        self.assertNotIn('auto_event_button_stable', result)


if __name__ == '__main__':
    unittest.main()
