from copy import deepcopy
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock

from lanly_integration import planner_for
from lanly_settings import DEFAULT_SETTINGS
from liming_maze_assistant import App


class LanlySettingsLifecycleTests(unittest.TestCase):
    def engine(self):
        return SimpleNamespace(cfg=SimpleNamespace(data={'monitor': dict(DEFAULT_SETTINGS)}), _lanly_planner=Mock())

    def test_active_battle_keeps_options_and_endpoint_then_next_battle_applies_saved_settings(self):
        engine = self.engine()
        planner = planner_for(engine, 'program', 'state', ('account', 'run', 1))
        old = deepcopy(planner.options)
        engine.cfg.data['monitor'].update(lanly_candidates=128, lanly_endpoint='http://127.0.0.1:9000',
                                           lanly_on_limit='manual', battle_failure_retry_limit=2)
        self.assertIs(planner_for(engine, 'program', 'state', ('account', 'run', 1)), planner)
        self.assertEqual(planner.options, old)
        self.assertIsNone(planner.endpoint)
        planner_for(engine, 'program', 'state', ('account', 'run', 2))
        self.assertEqual(planner.options['candidates'], 128)
        self.assertEqual(planner.options['on_limit'], 'manual')
        self.assertEqual(planner.options['max_retries'], 2)
        self.assertEqual(planner.endpoint, 'http://127.0.0.1:9000')

    def test_saving_during_selection_does_not_reset_plan_or_old_retry_limit(self):
        engine = self.engine()
        planner_for(engine, 'program', 'state', 'battle')
        engine.cfg.data['monitor'].update(team_decision_source='lanly109', battle_failure_retry_limit=0)
        app = SimpleNamespace(cfg=engine.cfg, engine=engine, _auto_team_session_active=True,
                              log=Mock(), battle_failure_retry_limit_var=Mock())
        App._on_lanly_settings_changed(app)
        engine._lanly_planner.invalidate.assert_not_called()
        self.assertEqual(App._battle_failure_retry_limit(app), 10)
        app.battle_failure_retry_limit_var.set.assert_called_once_with('0')

    def test_idle_save_cancels_old_job_once_and_forces_a_new_formation(self):
        engine = self.engine()
        planner_for(engine, 'program', 'state', 'battle')
        engine.cfg.data['monitor']['team_decision_source'] = 'lanly109'
        app = SimpleNamespace(cfg=engine.cfg, engine=engine, log=Mock(), _auto_input_lock=threading.RLock())
        App._on_lanly_settings_changed(app)
        engine._lanly_planner.invalidate.assert_called_once()
        self.assertIsNone(engine._lanly_battle_settings)
        self.assertTrue(app._team_source_change_pending)


if __name__ == '__main__':
    unittest.main()
