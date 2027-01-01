"""Known bottom-slot identity conflicts must override matching member counts."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from liming_maze_assistant import App


class TeamIdentityCommitTests(unittest.TestCase):
    def app(self, *, pending):
        targets = ('A', 'B', 'C', 'D', 'E')
        committed = set(targets[:-1] if pending else targets)
        model = SimpleNamespace(
            _auto_team_api_selection_started=True, _auto_team_api_selection_targets=targets,
            _auto_team_api_run_token='run-a', _auto_team_committed_names=committed,
            _auto_team_selected_names=set(committed), _auto_team_pending_name='E' if pending else '',
            _auto_team_api_pending_names=('E',) if pending else (),
            _auto_team_pending_before_count=4, _auto_team_pending_started=0,
            _auto_team_confirmed_slot_count=4 if pending else 5,
            _auto_team_api_click_attempts={'E': 1}, _auto_team_selection_halted=False,
            _auto_team_selection_halt_reason='', _auto_team_multi_boss_mode=False,
            _auto_team_schedule_full_rescan=Mock(return_value=True),
            _auto_team_start_battle=Mock(return_value='started'), log=Mock())
        return model, targets

    def result(self, names):
        return dict(team_api_run_token='run-a', team_selected_slot_count=5,
                    team_selected_names=list(names))

    def visual_app(self, *, pending):
        app, targets = self.app(pending=pending)
        app._auto_team_batch_plan_ready = True
        app._auto_team_batch_plan = []
        app._auto_team_batch_cursor = 0
        app._auto_team_batch_pending_names = ['E'] if pending else []
        app._auto_team_batch_pending_before_count = 4
        app._auto_team_batch_pending_expected_count = 5
        app._auto_team_batch_pending_started = 0
        app._auto_team_batch_pending_row = 1
        app._auto_team_batch_final_wait_started = 0
        app._auto_ready = lambda: True
        app._find_special_equipment_button = Mock(return_value=((530, 397), .99))
        app._find_team_start_battle_button = Mock(return_value=((733, 397), .99, 'test'))
        app._auto_tap_base = Mock(return_value=True)
        app._auto_team_start_battle = lambda *args: App._auto_team_start_battle(app, *args)
        return app, targets

    def test_count_increase_does_not_commit_intended_role_when_a_different_role_is_recognized(self):
        app, targets = self.app(pending=True)
        result = self.result(('A', 'B', 'C', 'D', 'X'))
        App._auto_team_api_selection_step(app, 'device-a', None, result, targets, False)
        self.assertNotIn('E', app._auto_team_committed_names)
        self.assertTrue(result['team_identity_conflict_pending'])
        self.assertFalse(app._auto_team_selection_halted)
        app._auto_team_schedule_full_rescan.assert_not_called()
        app._auto_team_start_battle.assert_not_called()

    def test_full_count_and_committed_targets_do_not_start_with_known_wrong_member(self):
        app, targets = self.app(pending=False)
        result = self.result(('A', 'B', 'C', 'D', 'X'))
        App._auto_team_api_selection_step(app, 'device-a', None, result, targets, False)
        app._auto_team_start_battle.assert_not_called()
        self.assertTrue(result['team_identity_conflict_pending'])
        self.assertFalse(app._auto_team_selection_halted)
        app._auto_team_schedule_full_rescan.assert_not_called()

    def test_unrecognized_slot_animation_does_not_veto_acknowledged_count(self):
        app, targets = self.app(pending=True)
        handled, _ = App._auto_team_api_selection_step(
            app, 'device-a', None, self.result(('A', 'D')), targets, False)
        self.assertTrue(handled)
        self.assertIn('E', app._auto_team_committed_names)
        self.assertFalse(app._auto_team_selection_halted)
        app._auto_team_schedule_full_rescan.assert_not_called()

    def test_visual_count_increase_does_not_commit_a_known_wrong_member(self):
        app, targets = self.visual_app(pending=True)
        result = self.result(('A', 'B', 'C', 'D', 'X'))
        App._auto_team_batch_selection_step(app, 'device-a', None, result, targets, False)
        self.assertNotIn('E', app._auto_team_committed_names)
        self.assertTrue(app._auto_team_selection_halted or app._auto_team_schedule_full_rescan.called)
        app._auto_tap_base.assert_not_called()

    def test_visual_full_count_cannot_equip_a_known_wrong_team(self):
        app, targets = self.visual_app(pending=False)
        result = self.result(('A', 'B', 'C', 'D', 'X'))
        App._auto_team_batch_selection_step(app, 'device-a', None, result, targets, True)
        app._auto_tap_base.assert_not_called()
        self.assertTrue(app._auto_team_selection_halted or app._auto_team_schedule_full_rescan.called)

    def test_visual_complete_team_starts_when_automatic_equipment_is_disabled(self):
        app, targets = self.visual_app(pending=False)
        result = self.result(targets)
        handled, action = App._auto_team_batch_selection_step(app, 'device-a', None, result, targets, False)
        self.assertTrue(handled)
        self.assertIsInstance(action, str)
        app._auto_tap_base.assert_called_once()
        self.assertEqual(app._auto_tap_base.call_args.args[2:4], (733, 397))

    def test_visual_oversized_batch_count_does_not_commit_pending_target(self):
        app, targets = self.visual_app(pending=True)
        result = self.result(targets)
        result['team_selected_slot_count'] = 6
        App._auto_team_batch_selection_step(app, 'device-a', None, result, targets, False)
        self.assertNotIn('E', app._auto_team_committed_names)
        app._auto_tap_base.assert_not_called()

    def test_visual_final_count_must_equal_required_on_both_observed_and_trusted_counts(self):
        for raw, trusted in ((6, 5), (5, 6)):
            with self.subTest(raw=raw, trusted=trusted):
                app, targets = self.visual_app(pending=False)
                app._auto_team_confirmed_slot_count = trusted
                result = self.result(targets)
                result['team_selected_slot_count'] = raw
                App._auto_team_batch_selection_step(app, 'device-a', None, result, targets, False)
                app._auto_tap_base.assert_not_called()


if __name__ == '__main__':
    unittest.main()
