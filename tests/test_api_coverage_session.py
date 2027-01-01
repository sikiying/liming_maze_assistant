"""A new formation cannot inherit the previous battle's row-position proof."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App
from team_scroll_coverage import TeamScrollCoverage


class ApiCoverageSessionTests(unittest.TestCase):
    serial='synthetic-device'
    targets=('target-a','target-b','target-c','target-d','target-e')

    def complete_previous_battle(self):
        tracker=TeamScrollCoverage(43)
        texture=np.random.default_rng(719).integers(20,230,(256,80),dtype=np.uint8)
        def observe(offset,at_top=False):
            rows=[]
            for row in range(6):
                top=8+96*row-offset
                if top+80>0 and top<192:
                    rows.append(dict(top=top,bottom=top+80,count=3 if row==5 else 8,
                                     complete=top>=0 and top+80<=192))
            return tracker.observe(rows=rows,viewport=(0,192),frame=texture[offset//3:offset//3+64],
                                   row_pitch=96,at_top=at_top)
        observe(0,True)
        for offset in range(48,385,48):
            tracker.record_drag(True)
            state=observe(offset)
        self.assertEqual(state['covered_rows'],[1,2,3,4,5,6])
        self.assertTrue(state['can_confirm_bottom'])
        return tracker

    def app(self):
        tracker=self.complete_previous_battle()
        app=SimpleNamespace(engine=SimpleNamespace(_team_reset_button_visible=Mock(return_value=True)),
            cfg=SimpleNamespace(data={'monitor': {'team_scroll_row_drag_distance': 44}}),
            _auto_team_api_coverage=tracker,
            _auto_team_api_coverage_context=None,
            _auto_team_api_row_relocations=1,_auto_team_api_recovery_drags=2,
            _auto_team_api_motion_rechecks=3,_team_identity_conflict={'old':'identity'},
            _auto_team_page11_scan_summary={'boss_mode':False},
            _auto_team_selected_names={'target-a'},_auto_team_committed_names={'target-a'},
            _auto_team_click_failures={},_recognition_pause_generation=0,_team_decision_generation=0)
        # Seed the real production context shape instead of mirroring its
        # identity tuple; then restore genuine previous-battle coverage.
        self.observe(app)
        app._auto_team_api_coverage=tracker
        app._auto_team_api_row_relocations=1
        app._auto_team_api_recovery_drags=2
        app._auto_team_api_motion_rechecks=3
        return app,tracker

    def observe(self,app,total=43,battle_key=(42,111,770110101)):
        result=dict(team_api_total_role_count=total,team_api_run_token='same-run',team_frame_stable=True,
            team_api_battle_key=battle_key,
            team_api_visible_rows=[dict(top=110,bottom=192,count=8,complete=True),
                                   dict(top=206,bottom=288,count=8,complete=True)],team_api_row_pitch=96)
        frame=np.zeros((469,833,3),dtype=np.uint8)
        metrics=dict(detected=True,at_top=True,at_bottom=False,ratio=0,thumb_h=70,thumb_y=108,
                     thumb_cy=143,track_y1=108,track_y2=316)
        with patch('liming_maze_assistant.DecisionEngine._team_scrollbar_metrics',return_value=metrics):
            observed=App._auto_team_api_observe_coverage(app,self.serial,frame,result,self.targets)
        return observed[0],observed[1]

    def test_new_battle_session_same_run_and_targets_drops_previous_six_row_proof(self):
        app,old=self.app()
        self.assertIs(self.observe(app)[0],old)
        App._reset_auto_team_session(app)
        current,status=self.observe(app)
        self.assertIsNot(current,old)
        self.assertEqual(status['covered_rows'],[1,2])
        self.assertEqual(status['actual_moves'],0)
        self.assertEqual(status['offset_rows'],0)
        self.assertFalse(status['can_confirm_bottom'])
        self.assertEqual(app._auto_team_api_row_relocations,0)
        self.assertEqual(app._auto_team_api_recovery_drags,0)
        self.assertEqual(app._auto_team_api_motion_rechecks,0)
        self.assertIsNone(app._team_identity_conflict)

    def test_source_or_pause_context_change_relocates_without_clearing_selected_members(self):
        for field in ('_team_decision_generation','_recognition_pause_generation'):
            with self.subTest(field=field):
                app,old=self.app()
                setattr(app,field,1)
                current,status=self.observe(app)
                self.assertIsNot(current,old)
                self.assertEqual(status['covered_rows'],[1,2])
                self.assertFalse(status['can_confirm_bottom'])
                self.assertEqual(app._auto_team_committed_names,{'target-a'})
                self.assertEqual(app._auto_team_selected_names,{'target-a'})

    def test_same_formation_43_to_42_keeps_six_row_session_until_explicit_reset(self):
        app,old=self.app()
        current,status=self.observe(app,total=42)
        self.assertIs(current,old)
        self.assertEqual(status['expected_rows'],6)
        self.assertEqual(status['covered_rows'],[1,2,3,4,5,6])
        self.assertEqual(status['actual_moves'],8)

    def test_same_run_and_targets_next_battle_key_replaces_previous_position_proof(self):
        app,old=self.app()
        current,status=self.observe(app,battle_key=(42,112,770110102))
        self.assertIsNot(current,old)
        self.assertEqual(status['covered_rows'],[1,2])
        self.assertFalse(status['can_confirm_bottom'])


if __name__=='__main__':
    unittest.main()
