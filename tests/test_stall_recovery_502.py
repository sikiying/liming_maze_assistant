"""Synthetic playback of unverified lineups and exhausted context refresh."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App


class TeamStallRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.serial = 'offline-device'
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(device_serial=self.serial, _managed_play_profile={'disabled_role_ids': [180201]}, data={
                'monitor': {'auto_login_enabled': True, 'auto_team_operation': True},
                'autopcr': {'account_alias': 'fixture'}}),
            _active_serial=self.serial, _recognition_pause_generation=1,
            _team_decision_generation=2, stop_event=threading.Event(),
            _auto_input_lock=threading.RLock(),
        )
        self.clock = self.enterContext(patch.object(
            App._recover_stalled_navigation.__globals__['time'], 'monotonic', return_value=100.))
        self.record = self.enterContext(patch.object(App, '_record_stall_evidence', return_value=True))
        self.restart = self.enterContext(patch.object(App, '_restart_stalled_game_session', return_value=True))

    def observe(self, now, *, failed=False, **fields):
        self.clock.return_value = now
        result = dict(state='team_setup', team_frame_stable=True, auto_state_confirmed=True,
                      auto_page_stable=True, auto_wait_ready=True)
        result.update(fields)
        frame = np.zeros((4, 4, 3), np.uint8)
        if failed:
            tab = result.get('boss_active_team_confirmed', 0)
            App._note_party_check(self.app, frame, tab, False, result if tab else None)
        App._recover_stalled_navigation(self.app, self.serial, result, None, frame)
        return result

    def test_empty_animation_frames_and_coverage_defaults_do_not_restart_90_seconds(self):
        same = dict(team_selected_slot_count=5, boss_active_team_confirmed=1,
                    team_api_run_token='run', team_api_battle_key=(1, 2, 3), team_api_covered_rows=[1, 3])
        for t in range(100, 190, 10):
            self.observe(t, **same)
            self.observe(t+2, team_frame_stable=False, team_selected_slot_count=0)
            self.observe(t+4, team_api_covered_rows=[], boss_active_team_confirmed=0)
            self.observe(t+6, team_selected_slot_count=5, team_api_covered_rows=[3])
            self.observe(t+8, state='unknown', auto_state_confirmed=False)
        self.observe(190, team_frame_stable=False)
        self.observe(191, reused=True)
        self.restart.assert_not_called()
        self.assertEqual(self.observe(192, **same)['stall_seconds'], 92)
        self.restart.assert_called_once()

    def test_real_tab_row_count_battle_and_decision_changes_restart_window(self):
        facts = dict(team_selected_slot_count=4, boss_active_team_confirmed=1,
                     team_api_battle_key=(1, 2, 3))
        for i, change in enumerate(({}, {'team_selected_slot_count': 5}, {'team_api_covered_rows': [2]},
                                    {'boss_active_team_confirmed': 2}, {'team_api_battle_key': (1, 4, 5)},
                                    {'team_api_run_token': 'new'})):
            facts.update(change)
            for t in range(100+90*i, 190+90*i, 10):
                self.observe(t, **facts)
        self.app._team_decision_generation += 1
        for t in range(640, 730, 10):
            self.observe(t, **facts)
        self.restart.assert_not_called()
        self.observe(730, **facts)
        self.restart.assert_called_once()

    def test_enduring_unknown_page_has_its_own_deadline(self):
        for t in range(100, 190, 10):
            self.observe(t, team_selected_slot_count=5)
        for t in range(181, 271, 10):
            self.observe(t, state='unknown', auto_state_confirmed=t > 181)
        self.restart.assert_not_called()
        self.observe(281, state='unknown')
        self.restart.assert_called_once()

    def test_boss_full_party_still_blocked_after_12_seconds_only_one_restart(self):
        facts = dict(team_selected_slot_count=5, boss_active_team_confirmed=2, failed=True)
        self.observe(100, **facts)
        self.observe(105, team_frame_stable=False)
        self.observe(111.99, **facts)
        self.restart.assert_not_called()
        self.assertEqual(self.observe(112, **facts)['stall_seconds'], 12)
        self.assertIn('编队成员', self.restart.call_args.args[-1])
        App._reset_party_receipt(self.app)
        self.observe(120, **facts)
        self.assertTrue(self.observe(132, **facts)['needs_attention'])
        self.observe(139, **facts)
        self.restart.assert_called_once()
        self.assertEqual(self.record.call_count, 2)

    def test_equipment_return_requires_actual_failure_on_new_current_frame(self):
        result = self.observe(100, failed=True)
        self.assertIn('暂不开战', result['operation'])
        self.observe(112, party_check_blocked=True)  # marker refers to a previous screenshot
        self.observe(114, failed=True, auto_page_stable=False)
        self.observe(115, failed=True, auto_state_confirmed=False)
        self.observe(116, failed=True, auto_wait_ready=False)
        self.app._last_stall_input = (self.serial, 'tap', (1, 2), 116.7)
        self.observe(117, failed=True)
        self.restart.assert_not_called()
        self.observe(118, failed=True)
        self.restart.assert_called_once()

    def test_success_or_owner_change_expires_old_failed_samples(self):
        self.observe(100, failed=True)
        App._note_party_check(self.app, None, 0, True)
        self.observe(111)
        self.observe(112, failed=True)
        self.app.cfg.data['autopcr']['account_alias'] = 'other'
        self.observe(124, failed=True)
        self.app._recognition_pause_generation += 1
        self.observe(136, failed=True)
        self.observe(180, failed=True)  # suspended or interrupted capture
        self.restart.assert_not_called()
        self.observe(192, failed=True)
        self.restart.assert_called_once()

    def test_abort_if_team_or_authorization_changes_during_capture(self):
        for key, value in (('_party_check_pending_since', 0), ('_team_decision_generation', 3),
                           ('_team_source_change_pending', True), ('_recognition_paused', True)):
            with self.subTest(key=key):
                App._reset_party_receipt(self.app)
                self.app._navigation_stall_watch = None
                prev = getattr(self.app, key, False)
                self.observe(100, failed=True)
                self.record.side_effect = lambda *_: setattr(self.app, key, value)
                self.observe(112, failed=True)
                self.restart.assert_not_called()
                setattr(self.app, key, prev)
        self.assertEqual(self.record.call_count, 4)

    def test_exhausted_refresh_exits_inflight_phase_without_more_navigation(self):
        self.app.engine = SimpleNamespace(current_api_team_roster=None,
                                          _api_progress_snapshot=lambda: {},
                                          _api_battle_quest_snapshot=lambda: None)
        self.app._auto_tap_base = Mock()
        budget = App._track_lanly_resume_node(self.app, self.serial, 123, 456)
        budget['rounds'] = 2
        result = {'state': 'team_setup'}
        with patch.dict(App._auto_recover_lanly_context.__globals__, {
                'lanly_enabled': lambda cfg: True, 'lanly_current_roster': lambda *_: None,
                'lanly_build_team_state': Mock(side_effect=ValueError)}):
            for t in range(100, 191, 10):
                self.clock.return_value = t
                self.assertEqual(App._auto_recover_lanly_context(
                    self.app, self.serial, None, result, {'recovery': 'resume_context'}), (True, None))
                self.assertEqual(self.app._lanly_context_recovery['phase'], 'failed')
                self.assertTrue(result['needs_attention'])
                self.observe(t)
        self.assertEqual(budget['rounds'], 2)
        self.app._auto_tap_base.assert_not_called()
        self.restart.assert_called_once()


if __name__ == '__main__':
    unittest.main()
