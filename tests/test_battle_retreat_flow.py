"""Failure limits, foreground retreat acknowledgement, and RESULT input lifetime."""
import copy
from pathlib import Path
from types import MethodType, SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode, normalize_frame


class BattleRetreatFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        cfg.save = Mock(side_effect=AssertionError('No config writes'))
        cls.engine = DecisionEngine(cfg)
        cls.frames = {
            name: normalize_frame(cv_imread_unicode(str(Path(__file__).parent / 'fixtures' / filename)))
            for name, filename in (
                ('battle_failure', 'battle_failure_gray.png'),
                ('battle_end_confirm', 'battle_end_retreat.png'),
                ('battle_end_ticket_confirm', 'battle_end_ticket.png'),
            )
        }

    def setUp(self):
        self.engine.current_api_progress_context = dict(
            enterId=54826, blockId=40501, area=4, observedAt=time.time(), maxAgeSeconds=300)
        self.engine.current_api_battle_quest = dict(
            kind='ex', name='同一战斗', questId=4005, observedAt=time.time(), maxAgeSeconds=300)
        self.engine.last_state = 'unknown'
        self.engine.waiting_for_role_join_popup = False
        self.engine.current_api_role_selection = None
        cfg = SimpleNamespace(data=copy.deepcopy(self.engine.cfg.data))
        cfg.data['monitor'].update(team_decision_source='native', auto_global_static_frames_before_action=5,
                                   auto_global_static_diff_threshold=2.5, auto_state_confirm_frames=5)
        self.app = SimpleNamespace(
            cfg=cfg, engine=self.engine, stop_event=threading.Event(), log=Mock(),
            _handle_autopcr_recovery=lambda *_: (False, None),
            _auto_ready=lambda: True, _send_automatic_input=Mock(return_value=True),
            _base_to_device=lambda frame, x, y: (int(x), int(y)),
            _invalidate_fast_reuse=Mock(), _reset_team_frame_stability=Mock(),
            _battle_failure_retry_limit=lambda: 10, _battle_failure_allow_reteam=lambda: False,
            _refresh_battle_failure_count_ui=Mock(), _reset_auto_team_session=Mock(),
            _auto_reroll_unstarted_maze=Mock(return_value='已启动刷开局'),
            _configured_click_point=lambda name: {
                'battle_failure_retry': (720, 429), 'battle_failure_end': (516, 429),
                'battle_end_confirm_retreat': (417, 322), 'battle_end_ticket_confirm': (512, 322),
                'final_boss_result_next': (416, 435),
            }[name],
        )
        for method in (
            '_api_event_choice_target', '_apply_api_event_button_guard', '_apply_boss_team_tab_guard',
            '_apply_auto_action_guard', '_reset_auto_action_guard', '_apply_battle_failure_button_guard', '_battle_failure_action_target',
            '_battle_action_button_ready', '_apply_auto_click_retry_guard', '_auto_click_retry_seconds',
            '_battle_detail_identity', '_battle_api_identity', '_observe_battle_detail',
            '_retry_preserve_matches_detail', '_release_retry_team_preserve', '_complete_failure_retreat',
            '_stop_final_boss_result_next_spam', '_auto_final_boss_result_next',
        ):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.app._auto_guard_signature = App._auto_guard_signature
        self.app._battle_context_changed = App._battle_context_changed
        self.app._auto_tap_base = Mock(wraps=MethodType(App._auto_tap_base, self.app))
        App._reset_auto_action_guard(self.app)

    def control(self, frame, result):
        return App._auto_control(self.app, 'mock-device', frame, result)

    def drive(self, state, *, animate=False, score=None):
        action = None
        for index in range(6):
            frame = self.frames[state].copy()
            if animate:
                # Characters/background can animate while the modal is stationary.
                frame[150:390, :195] = 25 if index % 2 else 225
            result = self.engine.analyze(frame)
            self.assertEqual(result['state'], state)
            if score is not None:
                result['state_score'] = score
            self.app._apply_auto_action_guard(frame, result)
            self.app._apply_auto_click_retry_guard(frame, result)
            action = self.control(frame, result)
        return action, result

    @staticmethod
    def ready(state, **extra):
        if state == 'battle_running':
            extra.setdefault('battle_buttons_confirmed', True)
        return dict(state=state, state_score=.99, auto_page_stable=True,
                    auto_state_confirmed=True, auto_wait_ready=True, auto_click_retry_ready=True, **extra)

    def test_real_failure_and_both_dialogs_stay_foreground_over_api_enemy(self):
        for kind in ('normal', 'ex', 'boss'):
            self.engine.current_api_battle_quest['kind'] = kind
            for state, frame in self.frames.items():
                with self.subTest(kind=kind, state=state):
                    self.assertEqual(self.engine.analyze(frame)['state'], state)
                    self.assertFalse(self.engine._final_boss_result_dual_anchor(frame)[0])

    def test_eleventh_loss_end_retreat_confirm_then_acknowledge_main(self):
        self.app._auto_battle_failure_count = 10
        for state in self.frames:
            action, _ = self.drive(state)
            self.assertIsNotNone(action)
            self.assertTrue(self.app._auto_retreat_after_failures)
            self.assertEqual(self.app._auto_battle_failure_count, 11)
        points = [call.args[2:4] for call in self.app._auto_tap_base.call_args_list]
        self.assertEqual(points, [(516, 429), (417, 322), (512, 322)])
        self.assertIn('等待返回主菜单', action)
        with patch.object(self.engine, 'detect_limimg_main_screen', return_value=(True, .81, 'main')):
            action = self.control(self.frames['battle_failure'],
                                  self.ready('liming_main', liming_challenge_active=False))
        self.assertEqual(action, '已启动刷开局')
        self.assertFalse(self.app._auto_retreat_after_failures)
        self.assertEqual(self.app._auto_battle_failure_count, 0)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)

    def test_low_score_dialog_with_animated_background_uses_stable_button(self):
        self.app._auto_retreat_after_failures = True
        self.app._auto_battle_failure_count = 11
        for state in ('battle_end_confirm', 'battle_end_ticket_confirm'):
            action, result = self.drive(state, animate=True, score=.83)
            self.assertGreater(result['auto_guard_diff'], 2.5)
            self.assertEqual(result['auto_guard_static_count'], 0)
            self.assertTrue(result['auto_battle_failure_button_stable'])
            self.assertIsNotNone(action)
        self.assertEqual(self.app._auto_tap_base.call_count, 2)

    def test_unknown_transition_does_not_count_the_same_loss_twice(self):
        self.drive('battle_failure')
        self.assertEqual(self.app._auto_battle_failure_count, 1)
        result = self.ready('unknown')
        result['auto_state_confirmed'] = False
        self.control(np.zeros((469, 833, 3), np.uint8), result)
        self.drive('battle_failure')
        self.assertEqual(self.app._auto_battle_failure_count, 1)

    def test_eleven_actual_battles_accumulate_despite_ocr_name_changes(self):
        for loss in range(1, 12):
            self.app._observe_battle_detail('ex_monster', {'detected_ex_boss_name': 'Lvi' * loss})
            self.app._apply_auto_click_retry_guard(self.frames['battle_failure'], self.ready('battle_running'))
            self.control(self.frames['battle_failure'], self.ready('battle_running'))
            action, _ = self.drive('battle_failure')
            self.assertEqual(self.app._auto_battle_failure_count, loss)
            point = (720, 429) if loss <= 10 else (516, 429)
            self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], point)
            self.assertIsNotNone(action)
        self.assertEqual(self.app._auto_tap_base.call_count, 11)

    def lock_battle(self):
        self.app._auto_battle_failure_count = 6
        self.app._auto_retry_preserve_team = True
        self.app._auto_retry_battle_identity = 'ex_monster|boss=old OCR'
        self.app._auto_retry_battle_context = self.app._battle_api_identity()

    def test_missing_or_expired_api_and_new_ocr_text_preserve_retry_count(self):
        self.lock_battle()
        self.engine.current_api_progress_context['observedAt'] = 1
        self.engine.current_api_battle_quest['observedAt'] = 1
        self.app._observe_battle_detail('ex_monster', {'detected_ex_boss_name': 'LviLv'})
        self.assertEqual(self.app._auto_battle_failure_count, 6)
        self.assertTrue(self.app._retry_preserve_matches_detail('ex_monster', {'detected_ex_boss_name': 'Lvi'}))

    def test_only_changed_known_api_fields_reset_battle_count(self):
        for key in ('enterId', 'blockId', 'questId'):
            with self.subTest(key=key):
                self.lock_battle()
                row = (self.engine.current_api_battle_quest if key == 'questId'
                       else self.engine.current_api_progress_context)
                row[key] += 1
                self.assertFalse(self.app._retry_preserve_matches_detail('ex_monster'))
                self.app._observe_battle_detail('ex_monster', {'detected_ex_boss_name': 'same OCR'})
                self.assertEqual(self.app._auto_battle_failure_count, 0)
                self.assertFalse(self.app._auto_retry_preserve_team)

    def test_newly_available_api_fields_do_not_reset_count(self):
        self.lock_battle()
        self.app._auto_retry_battle_context = {}
        self.app._observe_battle_detail('ex_monster', {'detected_ex_boss_name': 'new OCR'})
        self.assertEqual(self.app._auto_battle_failure_count, 6)
        self.assertEqual(self.app._auto_retry_battle_context['blockId'], 40501)

    def test_unacknowledged_confirmation_keeps_retreat_for_retry(self):
        self.app._auto_retreat_after_failures = True
        self.app._auto_battle_failure_count = 11
        self.app._auto_battle_failure_latched = True
        self.drive('battle_end_ticket_confirm')
        self.assertTrue(self.app._auto_retreat_after_failures)
        # Simulate a fresh observation after the configured no-change wait.
        App._reset_auto_action_guard(self.app)
        self.app._auto_pending_click['at'] -= 10
        self.drive('battle_end_ticket_confirm')
        self.assertEqual(self.app._auto_tap_base.call_count, 2)
        self.assertEqual(self.app._auto_battle_failure_count, 11)

    def test_paused_dispatch_does_not_report_retreat_completed(self):
        self.app._auto_retreat_after_failures = True
        self.app._auto_battle_failure_count = 11
        self.app._auto_tap_base.return_value = False
        action, _ = self.drive('battle_end_ticket_confirm')
        self.assertIsNone(action)
        self.assertTrue(self.app._auto_retreat_after_failures)
        self.assertEqual(self.app._auto_battle_failure_count, 11)

    def test_manual_end_dialog_is_not_automatically_confirmed(self):
        for state in ('battle_end_confirm', 'battle_end_ticket_confirm'):
            self.drive(state)
        self.app._auto_tap_base.assert_not_called()

    def test_missing_or_changed_target_button_blocks_retreat(self):
        self.app._auto_retreat_after_failures = True
        with patch.object(self.engine, '_battle_failure_action_button_rect', return_value=None):
            for state in ('battle_end_confirm', 'battle_end_ticket_confirm'):
                self.drive(state)
        self.app._auto_tap_base.assert_not_called()

    def test_ex_details_cannot_restart_a_battle_during_retreat(self):
        self.app._auto_retreat_after_failures = True
        result = self.ready('ex_monster')
        self.assertIsNone(self.control(self.frames['battle_failure'], result))
        self.assertIn('等待结束', result['operation'])
        self.app._auto_tap_base.assert_not_called()

    def test_fresh_area_or_enemy_api_rejects_false_final_result(self):
        self.assertFalse(self.engine._final_boss_result_context_allows())
        self.engine.current_api_progress_context['area'] = 5
        self.assertFalse(self.engine._final_boss_result_context_allows())
        self.engine.current_api_battle_quest['kind'] = 'boss'
        self.assertTrue(self.engine._final_boss_result_context_allows())
        self.engine.current_api_progress_context.update(area=4, observedAt=1)
        self.engine.current_api_battle_quest.update(kind='ex', observedAt=1)
        self.assertTrue(self.engine._final_boss_result_context_allows())

    def final_ready(self):
        self.engine.current_api_progress_context['area'] = 5
        self.engine.current_api_battle_quest['kind'] = 'boss'
        self.engine.last_final_boss_result_debug = dict(confirmed=True, panel_score=.9, upper_white=.5, next_score=.9)
        return self.ready('final_boss_result')

    def test_result_clicks_require_each_current_frame_and_never_start_a_thread(self):
        result = self.final_ready()
        with patch.object(self.engine, '_final_boss_result_dual_anchor', return_value=(True, .9, .9)), \
             patch('liming_maze_assistant.threading.Thread', side_effect=AssertionError('No result worker')):
            self.assertIsNotNone(self.control(self.frames['battle_failure'], result))
            self.app._auto_tap_base.assert_called_once()
            unknown = self.ready('unknown')
            unknown['auto_state_confirmed'] = False
            self.control(self.frames['battle_failure'], unknown)
            self.assertFalse(self.app._final_boss_result_spam_active)
            self.assertEqual(self.app._auto_tap_base.call_count, 1)
            self.control(self.frames['battle_failure'], self.ready('battle_running'))
            self.assertEqual(self.app._auto_tap_base.call_count, 1)

    def test_result_single_frame_and_paused_or_pending_clicks_never_dispatch(self):
        for blocked in ('auto_state_confirmed', 'auto_wait_ready', 'auto_click_retry_ready', 'paused', 'stopped'):
            with self.subTest(blocked=blocked):
                result = self.final_ready()
                self.app._recognition_paused = blocked == 'paused'
                self.app.stop_event.clear()
                if blocked == 'stopped':
                    self.app.stop_event.set()
                else:
                    result[blocked] = False
                with patch.object(self.engine, '_final_boss_result_dual_anchor', return_value=(True, .9, .9)):
                    self.assertIsNone(self.control(self.frames['battle_failure'], result))
        self.app._auto_tap_base.assert_not_called()

    def test_result_rechecks_anchors_and_api_before_clicking(self):
        result = self.final_ready()
        self.assertIsNone(self.control(self.frames['battle_failure'], result))
        self.engine.current_api_progress_context['area'] = 4
        with patch.object(self.engine, '_final_boss_result_dual_anchor', return_value=(True, .9, .9)):
            self.assertIsNone(self.control(self.frames['battle_failure'], result))
        self.app._auto_tap_base.assert_not_called()

    def test_result_retries_are_bounded_even_with_unknown_frames_between(self):
        result = self.final_ready()
        with patch.object(self.engine, '_final_boss_result_dual_anchor', return_value=(True, .9, .9)):
            for _ in range(12):
                self.control(self.frames['battle_failure'], result)
                unknown = self.ready('unknown')
                unknown['auto_state_confirmed'] = False
                self.control(self.frames['battle_failure'], unknown)
        self.assertEqual(self.app._auto_tap_base.call_count, 10)
        self.assertIn('已停止重复点击', result['operation'])


if __name__ == '__main__':
    unittest.main()
