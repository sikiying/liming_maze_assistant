"""One monitor pass may share visual checks, never state from another capture."""
import copy
from pathlib import Path
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import (
    App, DEFAULT_CONFIG, DecisionEngine, _FrameChecks, cv_imread_unicode, normalize_frame,
)


class FrameCheckTests(unittest.TestCase):
    def setUp(self):
        cfg = SimpleNamespace(data=copy.deepcopy(DEFAULT_CONFIG), save=Mock())
        cfg.data['monitor'].update(use_ocr=False, team_decision_source='native')
        self.engine = DecisionEngine(cfg)
        self.app = SimpleNamespace(
            engine=self.engine, cfg=cfg, _sync_api_event_context=Mock(),
            _sync_api_shop_context=Mock(), _sync_api_selection_context=Mock(),
            _fast_frame_signature=App._fast_frame_signature,
            _team_selection_region_signature=App._team_selection_region_signature,
            _prepare_retry_reteam=Mock(),
        )
        for method in ('_analyze_with_reuse', '_reset_team_frame_stability', '_team_frame_stability'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.app._reset_team_frame_stability()

    def frame(self, name):
        return normalize_frame(cv_imread_unicode(Path(__file__).parent / 'fixtures' / (name + '.png')))

    def monitor(self, frame):
        result, reused = App._analyze_with_team_stability(self.app, frame, 'mock')
        self.assertFalse(reused)
        return result

    def test_map_shares_anchors_but_next_capture_rechecks_even_on_same_buffer(self):
        frame = self.frame('route_map_10202')
        self.engine.current_api_progress_context = dict(
            blockId=10202, area=1, column=2, row=2, statusType=0, observedAt=time.time(), maxAgeSeconds=30)
        with patch.object(self.engine, 'detect_state', wraps=self.engine.detect_state) as classify, \
                patch.object(self.engine, '_battle_failure_dual_anchor',
                             wraps=self.engine._battle_failure_dual_anchor) as failure, \
                patch.object(self.engine, '_battle_running_three_anchor',
                             wraps=self.engine._battle_running_three_anchor) as running:
            for count in (1, 2):
                self.assertEqual(self.monitor(frame)['state'], 'route_map')
                self.assertEqual((classify.call_count, failure.call_count, running.call_count), (count,) * 3)
            frame[:] = self.frame('battle_end_reward_exit_map')
            self.assertEqual(self.monitor(frame)['state'], 'battle_end_blocked')
            self.assertEqual(classify.call_count, 3)

    def test_other_frame_or_engine_rejects_previous_checks(self):
        frame = self.frame('battle_win_before_role_choice')
        checks = _FrameChecks(self.engine, frame)
        self.assertEqual(checks.visual_state()[0], 'battle_success')
        blocked = self.frame('battle_end_reward_exit_map')
        self.assertEqual(self.engine.analyze(blocked, _checks=checks)['state'], 'battle_end_blocked')
        self.assertIsNot(_FrameChecks.for_frame(object(), frame, checks), checks)

    def test_battle_button_loss_counts_captures_instead_of_classifier_calls(self):
        self.engine.last_state = 'battle_running'
        self.engine.battle_running_miss_streak = 0
        frame = self.frame('battle_reward_animation')
        for count, state in enumerate(('battle_running', 'battle_running', 'unknown'), start=1):
            self.assertEqual(self.monitor(frame)['state'], state)
            self.assertEqual(self.engine.battle_running_miss_streak, count)

    def test_unknown_light_scan_does_not_promote_the_team_precheck(self):
        self.engine.last_state = 'unknown'
        self.engine._unknown_deep_scan_last_at = time.monotonic()
        self.engine._unknown_deep_scan_interval_seconds = 60
        with patch.object(self.engine, 'detect_state', return_value=('battle_success', .99, '', [])), \
                patch.object(self.engine, 'detect_route_map_light', return_value=(False, '')) as light:
            self.assertEqual(self.monitor(self.frame('battle_reward_animation'))['state'], 'unknown')
        light.assert_called_once()

    def test_unknown_ocr_probe_is_independent_of_the_visual_probe(self):
        self.engine.cfg.data['monitor']['use_ocr'] = True
        self.engine.ocr = Mock()
        self.engine.ocr.available.return_value = False
        self.engine.ocr.read.return_value = []
        self.engine.ocr.read_line.return_value = ''
        self.engine._unknown_visual_streak = 4
        self.engine._unknown_deep_scan_last_at = 0
        with patch.object(self.engine, 'detect_title_login_screen', return_value=(False, '')), \
                patch.object(self.engine, 'detect_state', side_effect=[
                    ('unknown', 0., '', []), ('battle_end_blocked', .99, 'blocked', []),
                ]) as classify:
            self.monitor(self.frame('battle_reward_animation'))
        self.assertEqual([call.kwargs['use_ocr'] for call in classify.call_args_list], [False, True])

    def test_team_first_frame_still_waits_before_recognizing_roles(self):
        with patch.object(self.engine, 'analyze_api_team_setup') as api, \
                patch.object(self.engine, 'analyze') as full:
            result = self.monitor(self.frame('team_setup_retry_live'))
        self.assertEqual(result['state'], 'team_setup')
        self.assertFalse(result['team_frame_stable'])
        api.assert_not_called()
        full.assert_not_called()


if __name__ == '__main__':
    unittest.main()
