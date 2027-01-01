"""Shop summons, the real bottom scrollbar and bounded visual fallback."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from labyrinth_mitm_addon import LabyrinthMitmAddon
from liming_maze_assistant import App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode
from tests.test_labyrinth_proxy_binary import flow


class RoleGridFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        # These cases exercise the OCR quota fallback, independent of whether
        # the user's current monitor configuration has OCR turned off.
        cfg.data['monitor']['use_ocr'] = True
        cls.base_config = copy.deepcopy(cfg.data)
        cls.engine = DecisionEngine(cfg)
        cls.addClassCleanup(cls.engine.ocr.close)
        cls.frame = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/role_selection_bottom_0_of_1.png'))
        cls.opening = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/initial_role_selection_0_of_3.png'))

    def setUp(self):
        e = self.engine
        e.cfg.data = copy.deepcopy(self.base_config)
        e.cfg.save = Mock(side_effect=AssertionError('Tests must not save user config'))
        e.current_api_choice_selection = None
        e.current_api_role_selection = None
        e.current_api_battle_quest = None
        e.current_api_progress_context = None
        e.api_marked_role_names.clear()
        e.api_marked_role_ids.clear()
        e.reset_initial_role_scan()
        e.waiting_for_role_join_popup = False
        e.last_state = 'unknown'
        self.app = SimpleNamespace(engine=e, cfg=e.cfg, stop_event=threading.Event(), log=Mock(),
            _auto_ready=lambda: True, _auto_tap_base=Mock(), _auto_swipe_base=Mock(),
            _reset_auto_team_session=Mock(), _handle_autopcr_recovery=lambda *_: (False, None),
            _find_initial_confirm_button=Mock(return_value=((709, 413), .98, 'test')))
        for name in ('_auto_role_grid_page', '_auto_role_grid_selection', '_api_event_choice_target',
                     '_apply_api_event_button_guard', '_apply_boss_team_tab_guard', '_apply_auto_action_guard',
                     '_apply_battle_failure_button_guard', '_apply_auto_click_retry_guard'):
            setattr(self.app, name, MethodType(getattr(App, name), self.app))
        self.app._auto_guard_signature = App._auto_guard_signature
        App._reset_auto_action_guard(self.app)

    def test_user_bottom_image_is_complete_one_person_page_without_resetting_run(self):
        with patch.object(self.engine, 'reset_route_progress') as route_reset, \
             patch.object(self.engine, 'reset_owned_professions') as owned_reset:
            result = self.engine.analyze(self.frame)
        self.assertEqual(result['state'], 'event_role_select')
        self.assertEqual(result['role_selection_counter'], (0, 1))
        self.assertEqual(result['role_selection_required_count'], 1)
        self.assertTrue(result['initial_scan_completed'])
        self.assertTrue(result['role_selection_at_bottom'])
        self.assertFalse(result.get('role_grid_selection', False))
        route_reset.assert_not_called()
        owned_reset.assert_not_called()
        self.engine.cfg.save.assert_not_called()

    def test_actual_analyze_guards_and_control_select_one_instead_of_scrolling_down(self):
        self.engine.cfg.data['monitor'].update(auto_global_static_frames_before_action=5,
                                               auto_state_confirm_frames=5)
        for _ in range(10):
            result = self.engine.analyze(self.frame)
            self.app._apply_auto_action_guard(self.frame, result)
            self.app._apply_auto_click_retry_guard(self.frame, result)
            action = App._auto_control(self.app, 'fake-device', self.frame, result)
            if self.app._auto_tap_base.called:
                break
        self.assertTrue(result['initial_scan_completed'])
        self.assertEqual(len(result['initial_target_names']), 1)
        self.app._auto_swipe_base.assert_not_called()
        self.app._auto_tap_base.assert_called_once()
        self.assertIn('等待已选人数确认', action)
        self.app._find_initial_confirm_button.assert_not_called()

    def test_real_three_person_page_still_resets_opening_and_uses_guild_preset(self):
        with patch.object(self.engine, 'reset_route_progress') as route_reset, \
             patch.object(self.engine, 'reset_owned_professions') as owned_reset, \
             patch.object(self.engine, 'choose_initial_roles', wraps=self.engine.choose_initial_roles) as choose:
            result = self.engine.analyze(self.opening)
        self.assertEqual(result['state'], 'initial_role_select')
        self.assertEqual(result['role_selection_required_count'], 3)
        route_reset.assert_called_once()
        owned_reset.assert_called_once()
        choose.assert_called_once()

    def test_unknown_quota_does_not_reset_run_scroll_or_assume_three(self):
        with patch.object(self.engine, '_role_selection_counter', return_value=None), \
             patch.object(self.engine, 'reset_route_progress') as reset:
            result = self.engine.analyze(self.frame)
        self.assertEqual(result['state'], 'event_role_select')
        self.assertIsNone(result['role_selection_required_count'])
        self.assertIsNone(self.app._auto_role_grid_page('fake-device', self.frame, result))
        self.app._auto_swipe_base.assert_not_called()
        self.app._auto_tap_base.assert_not_called()
        reset.assert_not_called()

    def scan_result(self, thumb_y=160):
        return {'state': 'event_role_select', 'role_selection_required_count': 1,
                'initial_scan_completed': False, 'role_selection_scrollbar': {
                    'detected': True, 'thumb_y': thumb_y, 'thumb_h': 80}}

    def test_three_ineffective_swipes_stop_without_claiming_scan_complete(self):
        result = self.scan_result()
        for _ in range(12):
            self.app._auto_role_grid_page('fake-device', self.frame, result)
        self.assertEqual(self.app._auto_swipe_base.call_count, 3)
        self.assertIn('停止重复下滑', result['operation'])
        self.assertFalse(result['initial_scan_completed'])
        self.app._auto_tap_base.assert_not_called()

    def test_actual_scroll_progress_clears_stall_and_unknown_geometry_is_bounded(self):
        for y in (130, 130, 145, 145, 160, 160):
            self.app._auto_role_grid_page('fake-device', self.frame, self.scan_result(y))
        self.assertEqual(self.app._auto_swipe_base.call_count, 6)
        self.engine.initial_scan_swipes = 40
        result = self.scan_result(200)
        self.app._auto_role_grid_page('fake-device', self.frame, result)
        self.assertEqual(self.app._auto_swipe_base.call_count, 6)
        self.assertIn('停止重复下滑', result['operation'])
        self.engine.reset_initial_role_scan()
        self.assertEqual(self.engine.initial_scan_halt, '')
        self.assertEqual(self.engine.initial_scan_swipes, 0)

    def test_marker_confirmation_and_cancelled_swipe_do_not_consume_scan_attempts(self):
        result = self.scan_result()
        result['initial_marker_pending'] = True
        self.app._auto_role_grid_page('fake-device', self.frame, result)
        self.app._auto_swipe_base.assert_not_called()
        result['initial_marker_pending'] = False
        self.app._auto_swipe_base.return_value = False
        self.assertIsNone(self.app._auto_role_grid_page('fake-device', self.frame, result))
        self.assertEqual(self.engine.initial_scan_swipes, 0)

    def test_shop_response_supplies_complete_roster_to_desktop_and_does_not_scan(self):
        ids = list(dict.fromkeys(int(r['db_unit_id']) for r in self.engine.cfg.data['roles']
                                if str(r.get('db_unit_id', '')).isdigit()))[:129]
        self.assertEqual(len(ids), 129)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'progress.json'
            addon = LabyrinthMitmAddon(progress_path=path)
            payload = {'data': {'after_currency_num': 7300, 'status': {'type': 1, 'item_id': 11005000,
                       'candidate_unit_list': [{'unit_id': uid, 'unit_type': 1} for uid in ids]}}}
            addon.response(flow('/labyrinth/shop_buy', {'slot_id': 2}, payload))
            state = json.loads(path.with_name('labyrinth_role_selection.json').read_text(encoding='utf-8'))
            self.assertTrue(state['active'])
            self.assertEqual(len(state['candidateUnits']), 129)
            self.assertEqual(state['requiredCount'], 1)
            self.app._get_route_progress_provider = lambda _: SimpleNamespace(file_path=path, max_age_seconds=1800)
            App._sync_api_selection_context(self.app, 'fake-device')
            with patch.object(self.engine, '_accumulate_initial_roles', side_effect=AssertionError('API roster needs no scan')), \
                 patch.object(self.engine, 'reset_route_progress') as reset:
                result = self.engine.analyze(self.frame)
            self.assertEqual(result['state'], 'event_role_select')
            self.assertTrue(result['role_grid_selection'])
            self.assertEqual(result['role_selection_source'], 'api')
            self.assertEqual(result['role_selection_candidate_count'], 129)
            self.assertEqual(len(result['role_selection_target_names']), 1)
            reset.assert_not_called()
            self.app._auto_role_grid_page('fake-device', self.frame, result)
            self.assertEqual(self.engine.initial_scan_swipes, 0)
            addon.response(flow('/labyrinth/summon_unit', {}, {'data': {}}))
            App._sync_api_selection_context(self.app, 'fake-device')
            self.assertIsNone(self.engine.current_api_role_selection)

    def test_pending_shop_roster_leaves_purchase_confirmation_in_front(self):
        state = {'active': True, 'observedAt': time.time(), 'selectionKind': 'role_selection',
                 'endpoint': '/labyrinth/shop_buy', 'itemId': 11005000,
                 'candidateUnits': [{'unitId': 110301, 'unitType': 1}]}
        self.engine.current_api_choice_selection = state
        self.engine.current_api_role_selection = state
        with patch.object(self.engine, 'detect_shop_purchase_confirm', return_value={
                'visible': True, 'detail': '购买完毕'}):
            self.assertEqual(self.engine.detect_state(self.frame)[0], 'shop_purchase_confirm')


class RoleScrollbarTests(unittest.TestCase):
    @staticmethod
    def scrollbar(top, height):
        frame = np.full((469, 833, 3), 255, dtype=np.uint8)
        frame[126:371, 793:801] = (188, 173, 170)
        frame[top:top + height, 793:801] = (220, 130, 50)
        return frame

    def test_real_bottom_measures_rail_instead_of_outer_crop(self):
        frame = cv_imread_unicode(str(Path(__file__).parent / 'fixtures/role_selection_bottom_0_of_1.png'))
        result = DecisionEngine._initial_scrollbar_metrics(frame)
        self.assertTrue(result['at_bottom'])
        self.assertGreater(result['ratio'], .99)
        self.assertEqual((result['track_y1'], result['track_y2']), (126, 371))

    def test_long_thumb_at_top_is_not_mistaken_for_bottom(self):
        result = DecisionEngine._initial_scrollbar_metrics(self.scrollbar(126, 210))
        self.assertTrue(result['detected'])
        self.assertFalse(result['at_bottom'])
        self.assertEqual(result['ratio'], 0)

    def test_middle_and_bottom_are_distinct(self):
        for top, expected in ((210, False), (300, True)):
            with self.subTest(top=top):
                result = DecisionEngine._initial_scrollbar_metrics(self.scrollbar(top, 70))
                self.assertEqual(result['at_bottom'], expected)

    def test_missing_thumb_is_unknown_not_bottom(self):
        result = DecisionEngine._initial_scrollbar_metrics(np.full((469, 833, 3), 255, dtype=np.uint8))
        self.assertFalse(result['detected'])
        self.assertFalse(result['at_bottom'])


if __name__ == '__main__':
    unittest.main()
