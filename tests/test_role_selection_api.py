import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from labyrinth_api_test import role_selection_rule, write_role_selection_snapshot
from liming_maze_assistant import App, DecisionEngine, OCRWrapper, RoleMatch, cv_imread_unicode


class SelectionApiTests(unittest.TestCase):
    def engine(self, item_id, size):
        engine = object.__new__(DecisionEngine)
        engine.cfg = SimpleNamespace(data={'monitor': {}})
        engine.detect_autopcr_error_dialog = Mock(return_value=(False, ''))
        engine.current_api_choice_selection = {'active': True, 'observedAt': time.time(),
            'selectionKind': 'role_selection', 'itemId': item_id,
            'candidateUnits': [{'unitId': 100101 + i * 100} for i in range(size)]}
        return engine

    def test_api_item_distinguishes_opening_event_and_battle_cards(self):
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        for item, size, expected in ((13000009, 15, 'initial_role_select'),
                                     (13000009, 3, 'initial_role_select'),
                                     (11000000, 15, 'event_role_select'),
                                     (11000000, 3, 'event_role_select'),
                                     (21000000, 3, 'role_3_choice')):
            with self.subTest(item=item, size=size):
                engine = self.engine(item, size)
                engine._initial_role_select_dual_anchor = Mock(side_effect=AssertionError('API must decide'))
                engine._choice_controls_visible = Mock(return_value=True)
                self.assertEqual(engine.detect_state(frame)[0], expected)

    def test_unknown_item_does_not_infer_count_from_roster_size(self):
        self.assertEqual(role_selection_rule({'itemId': 999, 'candidateUnits': [1, 2, 3]}), ('', None))

    def test_sidecar_preserves_required_count_and_initial_block(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'labyrinth_progress.json'
            write_role_selection_snapshot(path, {'data': {'block_id': 10101, 'status': {
                'type': 1, 'item_id': 13000009, 'candidate_unit_list': [{'unit_id': 110301, 'unit_type': 1}]}}},
                endpoint='/labyrinth/resume')
            state = json.loads(path.with_name('labyrinth_role_selection.json').read_text(encoding='utf-8'))
            self.assertEqual(state['requiredCount'], 3)
            self.assertEqual(state['roleSelectionMode'], 'grid')
            self.assertEqual(state['currentBlockId'], 10101)

    def test_api_card_identity_does_not_run_image_matching(self):
        engine = self.engine(21000000, 3)
        roles = {100101 + i * 100: {'name': str(i)} for i in range(3)}
        engine._role_configs_by_id = Mock(return_value=roles)
        engine._role_choice_result = lambda index, role, *_: {'index': index, 'name': role['name']}
        engine.detect_roles_on_fixed_grid = Mock(side_effect=AssertionError('API identity must win'))
        self.assertEqual([x['name'] for x in engine.recognize_role_choices(None)], ['0', '1', '2'])

    def test_opening_uses_complete_api_roster_and_guild_preset(self):
        engine = self.engine(13000009, 5)
        engine.cfg.data['roles'] = [{'name': name, 'db_unit_id': 100101+i*100, 'weight': i}
                                    for i, name in enumerate('ABCDE')]
        engine.current_api_choice_selection['candidateUnits'][-1]['whiteMarker'] = True
        engine.api_marked_role_names, engine.api_marked_role_ids = set(), set()
        engine._role_selection_counter = Mock(return_value=(0, 3))
        engine._api_marked_role_name_map = Mock(return_value=({'E'}, {100501}))
        engine.role_total_score = lambda role: role['weight']
        engine.active_guild_initial_profile = lambda _valid_roles=None: {'name': 'preset', 'roles': ['B', 'D', 'A']}
        engine._initial_scrollbar_metrics = Mock(return_value={})
        engine.detect_roles_on_fixed_grid = Mock(return_value=[
            RoleMatch('A', '', '', 0, 0, .9, (100, 250)),
            RoleMatch('outside API', '', '', 100, 100, .99, (200, 250))])
        result = engine._event_role_invitation_result(None)
        self.assertEqual(result['role_selection_target_names'], ['B', 'D', 'A'])
        self.assertEqual([r['name'] for r in result['role_selection_visible_roles']], ['A'])
        self.assertTrue(result['initial_scan_completed'])

    def test_real_screenshots_confirm_selected_count(self):
        engine = object.__new__(DecisionEngine)
        engine.ocr = OCRWrapper()
        for selected in range(4):
            with self.subTest(selected=selected):
                frame = cv_imread_unicode(str(Path(__file__).parent/f'fixtures/initial_role_selection_{selected}_of_3.png'), cv2.IMREAD_COLOR)
                self.assertEqual(engine._role_selection_counter(frame), (selected, 3))

    def test_unrelated_boss_tab_detector_returns_a_number(self):
        self.assertEqual(App._detect_boss_active_team(np.zeros((469, 833, 3), dtype=np.uint8)), 0)


class SelectionClickTests(unittest.TestCase):
    def setUp(self):
        self.app = SimpleNamespace(_auto_ready=lambda: True, _auto_tap_base=Mock(),
            _auto_swipe_base=Mock(), _find_initial_confirm_button=Mock(return_value=((709, 413), .98, 'test')))
        self.result = {'role_selection_required_count': 3, 'role_selection_signature': 100,
            'role_selection_target_names': ['A', 'B', 'C'], 'role_selection_counter': (0, 3),
            'role_selection_visible_roles': [{'name': name, 'center': [100 + i * 90, 250]} for i, name in enumerate('ABC')]}
        self.now = 10

    def step(self, selected, advance=.3):
        self.now += advance
        self.result['role_selection_counter'] = (selected, self.result['role_selection_required_count']) if selected is not None else None
        with patch('liming_maze_assistant.time.monotonic', return_value=self.now):
            return App._auto_role_grid_selection(self.app, 'device', None, self.result)

    def test_full_three_person_flow_requires_each_counter_increment(self):
        for count in range(3):
            for _ in range(3):
                self.step(count)
            self.assertEqual(self.app._auto_tap_base.call_count, count + 1)
            self.app._find_initial_confirm_button.assert_not_called()
        self.step(3)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)
        self.step(3)
        self.assertEqual(self.app._auto_tap_base.call_count, 4)
        self.assertEqual(self.app._auto_role_grid_session['selected'], {'A', 'B', 'C'})
        self.app._find_initial_confirm_button.assert_called_once()

    def test_unrelated_frame_change_does_not_confirm_failed_tap(self):
        for _ in range(3):
            self.step(0)
        self.app._auto_pending_click = None  # Old generic click guard cleared.
        self.result['auto_click_retry_due'] = False
        for _ in range(4):
            self.step(0)
        self.assertEqual(self.app._auto_role_grid_session['selected'], set())
        self.app._find_initial_confirm_button.assert_not_called()

    def test_failed_selection_stops_after_three_taps(self):
        for _ in range(12):
            self.step(0, advance=2.1)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)
        self.assertTrue(self.app._auto_role_grid_session['halt'])
        self.app._find_initial_confirm_button.assert_not_called()

    def test_missing_counter_or_wrong_quota_blocks_taps(self):
        for _ in range(5):
            self.step(None)
        self.result['role_selection_counter'] = (0, 1)
        App._auto_role_grid_selection(self.app, 'device', None, self.result)
        self.app._auto_tap_base.assert_not_called()

    def test_event_selects_one_and_submit_retry_is_bounded(self):
        self.result.update(role_selection_required_count=1, role_selection_target_names=['A'])
        for _ in range(3):
            self.step(0)
        for _ in range(10):
            self.step(1, advance=3.1)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)  # One selection, two submissions.
        self.assertEqual(self.app._auto_role_grid_session['selected'], {'A'})
        self.assertTrue(self.app._auto_role_grid_session['halt'])


if __name__ == '__main__':
    unittest.main()
