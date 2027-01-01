"""Complete selected-member facts prevent toggling an existing target off."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App


class ApiTeamExistingMemberTests(unittest.TestCase):
    def app(self):
        return SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {}}),
            engine=SimpleNamespace(team_seen_roles={'A': 1, 'B': 1, 'C': 1},
                _team_reset_button_visible=Mock(return_value=True)),
            _auto_team_api_selection_started=True, _auto_team_api_selection_targets=('A', 'B', 'C'),
            _auto_team_api_run_token='run', _auto_team_pending_name='',
            _auto_team_committed_names={'A'}, _auto_team_selected_names={'A'},
            _auto_team_confirmed_slot_count=1, _auto_team_api_top_done=True,
            _auto_team_api_search_swipes=0, _auto_team_api_position_hits={},
            _auto_team_api_empty_hits=0, _auto_team_api_click_attempts={},
            _auto_team_selection_halted=False, _auto_team_start_battle=Mock(),
            _auto_team_api_tap_batch=Mock(), _auto_tap_base=Mock(),
            _auto_team_schedule_full_rescan=Mock(), _auto_ready=lambda: False, log=Mock())

    def result(self, names):
        return dict(team_api_run_token='run', team_selected_slot_count=1,
                    team_selected_names=names, team_visible_targets=[{'name': 'B', 'center': [280, 212]}])

    def step(self, app, result):
        with patch('liming_maze_assistant.DecisionEngine._team_scrollbar_metrics',
                   return_value={'detected': True, 'at_top': True, 'ratio': 0.}), \
             patch('liming_maze_assistant.App._auto_team_api_scroll_observation', return_value={'at_bottom': False}):
            return App._auto_team_api_selection_step(app, 'device-a', None, result, ('A', 'B', 'C'), False)

    def test_existing_target_reconciles_even_when_selected_count_has_not_changed(self):
        app = self.app()
        result = self.result(['B'])
        self.step(app, result)
        self.step(app, result)
        self.assertEqual(app._auto_team_committed_names, {'B'})
        self.assertEqual(app._auto_team_selected_names, {'B'})
        self.assertNotIn(('B', (280, 212)), app._auto_team_api_position_hits)
        app._auto_tap_base.assert_not_called()
        app._auto_team_start_battle.assert_not_called()

    def test_partial_unknown_identity_does_not_erase_prior_acknowledgement(self):
        app = self.app()
        self.step(app, self.result([]))
        self.assertEqual(app._auto_team_committed_names, {'A'})

    def test_non_target_identity_cannot_replace_acknowledgement_or_start_a_battle(self):
        app = self.app()
        result = self.result(['wrong'])
        self.step(app, result)
        self.assertEqual(app._auto_team_committed_names, {'A'})
        self.assertTrue(result['team_identity_conflict_pending'])
        app._auto_tap_base.assert_not_called()
        app._auto_team_start_battle.assert_not_called()

    def test_diagnostics_distinguish_complete_api_inventory_from_incomplete_physical_scan(self):
        app = SimpleNamespace(_last_diag_state='team_setup', _last_diag_operation='',
                              _last_team_diag_signature=None, log=Mock())
        App._log_result_diagnostics(app, dict(state='team_setup', team_frame_stable=True,
            team_api_roster=True, team_api_roster_complete=True, team_scan_completed=True,
            team_api_total_role_count=43, team_api_expected_rows=6, team_api_covered_rows=[1,2],
            team_api_coverage_complete=False, team_api_scroll_swipes=1, team_api_actual_scroll_moves=1))
        text = app.log.call_args.args[0]
        self.assertIn('接口角色=43，每行8人，应有6行', text)
        self.assertIn('（2/6）', text)
        self.assertIn('接口名单完整=是，列表扫描完成=否', text)


if __name__ == '__main__':
    unittest.main()
