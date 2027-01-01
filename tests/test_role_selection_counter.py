"""Replay the reported opening with OCR disabled and real selection screenshots."""
import copy
from pathlib import Path
import threading
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import (App, ASSET_DIR, CONFIG_PATH, ConfigManager,
                                  DecisionEngine, cv_imread_unicode, normalize_frame,
                                  normalize_name)
from role_selection_counter import read_selection_counter


FIXTURES = Path(__file__).parent / 'fixtures'
TEMPLATES = ASSET_DIR / 'role_selection_counters'


def screenshot(name):
    return normalize_frame(cv_imread_unicode(str(FIXTURES / name)))


class CounterImageTests(unittest.TestCase):
    def test_captured_counts_need_no_ocr(self):
        engine = object.__new__(DecisionEngine)
        engine.ocr = SimpleNamespace(read_line=Mock(side_effect=AssertionError('No OCR needed')))
        cases = [(f'initial_role_selection_{n}_of_3.png', (n, 3)) for n in range(4)]
        cases += [('initial_role_selection_0_of_3_1851.png', (0, 3)),
                  ('role_selection_bottom_0_of_1.png', (0, 1))]
        for name, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(engine._role_selection_counter(screenshot(name)), expected)
                self.assertEqual(engine.last_role_selection_counter_source, '图片')
        engine.ocr.read_line.assert_not_called()

    def test_resolution_and_jpeg_capture_do_not_change_counts(self):
        for selected in range(4):
            frame = screenshot(f'initial_role_selection_{selected}_of_3.png')
            for size in ((1600, 900), (1920, 1080)):
                with self.subTest(selected=selected, size=size):
                    large = cv2.resize(frame, size)
                    encoded = cv2.imencode('.jpg', large, [cv2.IMWRITE_JPEG_QUALITY, 85])[1]
                    captured = normalize_frame(cv2.imdecode(encoded, cv2.IMREAD_COLOR))
                    self.assertEqual(read_selection_counter(captured, TEMPLATES), (selected, 3))

    def test_small_capture_offsets_remain_readable(self):
        for selected in range(4):
            frame = screenshot(f'initial_role_selection_{selected}_of_3.png')
            for dx, dy in ((-1, -1), (1, 1), (-1, 1), (1, -1)):
                with self.subTest(selected=selected, offset=(dx, dy)):
                    shifted = cv2.warpAffine(frame, np.float32([[1, 0, dx], [0, 1, dy]]), (833, 469))
                    self.assertEqual(read_selection_counter(shifted, TEMPLATES), (selected, 3))

    def test_blank_covered_and_dimmed_counter_are_not_accepted(self):
        source = screenshot('initial_role_selection_0_of_3_1851.png')
        frames = []
        for value in (0, 127, 255):
            frame = source.copy()
            frame[59:78, 777:810] = value
            frames.append(frame)
        frames.append((source * .55).astype(np.uint8))
        for frame in frames:
            self.assertIsNone(read_selection_counter(frame, TEMPLATES))

    def test_other_pages_do_not_supply_selection_count(self):
        for name in ('battle_failure_gray.png', 'battle_end_retreat.png', 'battle_end_ticket.png',
                     'final_boss_score_details_47600.png', 'route_map_10202.png',
                     'team_setup_selected_dark.png', 'boss_team2_selected.png',
                     'shop_hidden_second_row.png', 'guild_selection_unstarted.png'):
            with self.subTest(name=name):
                self.assertIsNone(read_selection_counter(screenshot(name), TEMPLATES))

    def test_missing_templates_can_still_use_enabled_ocr(self):
        engine = object.__new__(DecisionEngine)
        engine.ocr = SimpleNamespace(read_line=Mock(return_value=('2/3', .99)))
        with patch('liming_maze_assistant.read_selection_counter', return_value=None):
            self.assertEqual(engine._role_selection_counter(screenshot('initial_role_selection_2_of_3.png')), (2, 3))
        self.assertEqual(engine.last_role_selection_counter_source, 'OCR兜底')


class OpeningWithoutOcrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        cfg.data['monitor'].update(use_ocr=False, auto_global_static_frames_before_action=2,
                                   auto_state_confirm_frames=2)
        cls.targets = ['咲恋（夏日）', '咲恋（圣诞节）', '咲恋（新年）']
        cfg.data['guild_initial_profiles'] = [{'id': 'regression', 'name': '公会1',
                                               'enabled': True, 'roles': cls.targets}]
        cfg.data['guild_initial_runtime'] = {'active_profile_id': 'regression'}
        cls.base_config = copy.deepcopy(cfg.data)
        cls.engine = DecisionEngine(cfg)
        cls.addClassCleanup(cls.engine.ocr.close)
        cls.frames = [screenshot('initial_role_selection_0_of_3_1851.png')]
        cls.frames += [screenshot(f'initial_role_selection_{n}_of_3.png') for n in (1, 2, 3)]

    def setUp(self):
        e = self.engine
        e.cfg.data = copy.deepcopy(self.base_config)
        e.cfg.save = Mock(side_effect=AssertionError('Do not change user configuration'))
        e.reset_initial_role_scan()
        e.api_marked_role_names.clear()
        e.api_marked_role_ids.clear()
        e.waiting_for_role_join_popup = False
        e.last_state = 'unknown'
        e.current_api_battle_quest = e.current_api_progress_context = None
        # Public IDs from the reported resume, frozen independently of live sidecars.
        ids = [102801, 102501, 102301, 102101, 110301, 107701, 114501, 108501,
               108601, 133501, 112101, 121301, 123201, 127501, 130801]
        state = {'active': True, 'observedAt': time.time(), 'maxAgeSeconds': 300,
                 'selectionKind': 'role_selection', 'endpoint': '/labyrinth/resume',
                 'itemId': 13000009, 'requiredCount': 3, 'roleSelectionMode': 'grid',
                 'currentBlockId': 10101, 'candidateUnits': [
                     {'unitId': uid, 'unitType': 2 if uid == 107701 else 1,
                      'whiteMarker': uid == 107701} for uid in ids]}
        e.current_api_choice_selection = e.current_api_role_selection = state
        self.enterContext(patch.object(e, 'reset_route_progress'))
        self.enterContext(patch.object(e, 'reset_owned_professions'))
        self.app = SimpleNamespace(engine=e, cfg=e.cfg, stop_event=threading.Event(), log=Mock(),
            _auto_ready=lambda: True, _auto_tap_base=Mock(), _auto_swipe_base=Mock(),
            _reset_auto_team_session=Mock(), _handle_autopcr_recovery=lambda *_: (False, None))
        for name in ('_auto_role_grid_page', '_auto_role_grid_selection', '_api_event_choice_target',
                     '_apply_api_event_button_guard', '_apply_boss_team_tab_guard', '_apply_auto_action_guard',
                     '_apply_battle_failure_button_guard', '_apply_auto_click_retry_guard',
                     '_find_initial_confirm_button'):
            setattr(self.app, name, MethodType(getattr(App, name), self.app))
        self.app._auto_guard_signature = App._auto_guard_signature
        self.app._find_large_blue_action_button = App._find_large_blue_action_button
        App._reset_auto_action_guard(self.app)

    def step(self, frame):
        result = self.engine.analyze(frame)
        self.app._apply_auto_action_guard(frame, result)
        self.app._apply_auto_click_retry_guard(frame, result)
        action = App._auto_control(self.app, 'mock-device', frame, result)
        return result, action

    def test_user_frame_with_api_locates_all_targets_while_ocr_disabled(self):
        result = self.engine.analyze(self.frames[0])
        self.assertEqual(result['state'], 'initial_role_select')
        self.assertEqual(result['role_selection_counter'], (0, 3))
        self.assertEqual(result['role_selection_target_names'], self.targets)
        visible = {normalize_name(r['name']) for r in result['role_selection_visible_roles']}
        self.assertTrue({normalize_name(n) for n in self.targets} <= visible)
        self.assertEqual(result['role_selection_candidate_count'], 15)
        self.assertIn('图片；仅用于确认点击结果', '\n'.join(result['details']))
        self.assertFalse(self.engine.ocr.enabled_getter())
        self.assertIsNone(self.engine.ocr.engine)

    def test_actual_analysis_and_guards_select_three_then_invite(self):
        for selected, frame in enumerate(self.frames):
            for _ in range(8):
                result, action = self.step(frame)
                if self.app._auto_tap_base.call_count == selected + 1:
                    break
            self.assertEqual(self.app._auto_tap_base.call_count, selected + 1,
                             (selected, result['operation'], action))
            self.assertEqual(len(self.app._auto_role_grid_session['selected']), selected)
        taps = self.app._auto_tap_base.call_args_list
        for call, wanted, center in zip(taps[:3], self.targets, ((370, 256), (462, 256), (645, 256))):
            self.assertIn(normalize_name(wanted), call.args[-1])
            self.assertLessEqual(abs(call.args[2] - center[0]), 5)
            self.assertLessEqual(abs(call.args[3] - center[1]), 5)
        self.assertIn('去邀请', taps[3].args[-1])
        self.assertIn('3/3', taps[3].args[-1])
        self.app._auto_swipe_base.assert_not_called()
        self.engine.cfg.save.assert_not_called()
        self.assertIsNone(self.engine.ocr.engine)

    def test_missing_count_with_disabled_ocr_cannot_click_or_submit(self):
        frame = self.frames[0].copy()
        frame[54:79, 774:812] = 255
        for _ in range(5):
            result, _ = self.step(frame)
        self.assertIsNone(result['role_selection_counter'])
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_swipe_base.assert_not_called()

    def test_visual_quota_cannot_override_api(self):
        frame = self.frames[0].copy()
        one = screenshot('role_selection_bottom_0_of_1.png')
        frame[54:79, 774:812] = one[54:79, 774:812]
        for _ in range(5):
            result, _ = self.step(frame)
        self.assertEqual(result['role_selection_counter'], (0, 1))
        self.assertEqual(result['role_selection_required_count'], 3)
        self.assertIn('接口要求选择3名', result['operation'])
        self.app._auto_tap_base.assert_not_called()


if __name__ == '__main__':
    unittest.main()
