"""Page-12 visual diagnostics use the same complete portrait rows as matching."""
from copy import deepcopy
import json
from pathlib import Path
from types import MethodType,SimpleNamespace
import unittest
from unittest.mock import Mock

from liming_maze_assistant import App,DecisionEngine,DEFAULT_CONFIG,cv_imread_unicode,normalize_frame


class TeamTestRealFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root=Path(__file__).resolve().parents[1]
        cls.config=deepcopy(DEFAULT_CONFIG)
        cls.config['roles']=json.loads((root/'config/role_weights.json').read_text(encoding='utf-8'))['roles']
        cls.config['monitor']['team_decision_source']='lanly109'
        cls.frames={name:normalize_frame(cv_imread_unicode(str(root/'tests/fixtures'/name)))
                    for name in ('team_setup_selected_dark.png','team_setup_retry_live.png','boss_team2_selected.png')}
        warm=DecisionEngine(SimpleNamespace(data=deepcopy(cls.config)))
        warm._ensure_fast_role_index()
        cls.index=(warm.fast_role_matrix,warm.fast_role_meta,warm.fast_role_signature)

    def setUp(self):
        cfg=SimpleNamespace(data=deepcopy(self.config))
        main=DecisionEngine(cfg)
        main.fast_role_matrix,main.fast_role_meta,main.fast_role_signature=self.index
        self.app=SimpleNamespace(cfg=cfg,engine=main,_team_test_engine=None,log=Mock())
        self.app._get_team_test_engine=MethodType(App._get_team_test_engine,self.app)
        self.app._team_test_distinct_top_matches=App._team_test_distinct_top_matches
        self.app._team_test_visual_row_signature=MethodType(App._team_test_visual_row_signature,self.app)
        self.app._team_test_recognize_row=MethodType(App._team_test_recognize_row,self.app)
        self.engine=self.app._get_team_test_engine()
        self.engine._lanly_team_plan=Mock(side_effect=AssertionError('Pure visual diagnostics must not call model decisions'))

    def test_lanly_default_visual_snapshot_and_row_recognition_do_not_call_planner_or_mutate_main_scan(self):
        main=self.app.engine
        self.assertIsNot(self.engine,main)
        self.assertIs(self.engine.fast_role_matrix,main.fast_role_matrix)
        before=(dict(main.team_seen_roles),main.team_row_scan_accepted_rows,main.team_scan_completed)
        frame=self.frames['team_setup_selected_dark.png']
        App._team_test_snapshot(self.app,frame)
        App._team_test_recognize_row(self.app,frame,1,1)
        self.engine._lanly_team_plan.assert_not_called()
        self.assertEqual(self.app.cfg.data['monitor']['team_decision_source'],'lanly109')
        self.assertEqual((main.team_seen_roles,main.team_row_scan_accepted_rows,main.team_scan_completed),before)

    def test_normal_sixteen_portraits_share_complete_slots_and_row_signatures(self):
        frame=self.frames['team_setup_selected_dark.png']
        expected=[(row,column) for row in (1,2) for column in range(1,9)]
        self.assertEqual(self.engine._team_complete_square_slots(frame),expected)
        for row in (1,2):
            signature=App._team_test_visual_row_signature(self.app,frame,row)
            self.assertEqual(sorted(signature),list(range(1,9)))
            result=App._team_test_recognize_row(self.app,frame,row,row)
            self.assertEqual(result['count'],8)
            self.assertTrue(result['ready'],result['rows'])

    def test_static_normal_snapshot_reports_all_sixteen_cards_including_edge_recoveries(self):
        snapshot=App._team_test_snapshot(self.app,self.frames['team_setup_selected_dark.png'])
        self.assertEqual((snapshot['row1_count'],snapshot['row2_count']),(8,8))
        self.assertTrue(snapshot['row1_ready'])
        self.assertTrue(snapshot['row2_ready'])
        self.assertEqual(snapshot['accepted_rows'],2)
        self.assertEqual(snapshot['total_count'],16)
        self.assertEqual(len(snapshot['rows']),16)

    def test_real_boss_physical_first_row_is_selected_without_changing_legacy_grid_numbers(self):
        frame=self.frames['boss_team2_selected.png']
        rows,_pitch=self.engine._team_api_portrait_rows(frame,boss_mode=True)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['count'],8)
        self.assertLess(rows[0]['top'],164)
        # Legacy screen row 2 remains valid for automatic Boss scanning. The
        # page entry chooses the physical first complete row and labels it as
        # global row 1, instead of changing that global legacy contract.
        row=App._team_test_first_complete_row(self.app,frame)
        self.assertEqual(row['screen_row'],2)
        self.assertEqual(row['global_row'],1)
        self.assertEqual(row['count'],8)
        self.assertTrue(row['ready'],row['rows'])

    def test_geometry_counts_missing_identity_instead_of_prematurely_accepting_a_short_row(self):
        frame=self.frames['team_setup_retry_live.png']
        self.assertEqual(len(self.engine.detect_roles_on_fixed_grid(frame,'team')),14)
        first=App._team_test_recognize_row(self.app,frame,1,1)
        second=App._team_test_recognize_row(self.app,frame,2,2)
        self.assertEqual((first['count'],second['count']),(8,7))
        self.assertTrue(first['ready'])
        self.assertEqual(len(first['roles']),8)
        self.assertFalse(second['ready'],'A real seventh portrait has not passed identity confirmation')
        self.assertLess(len(second['roles']),second['count'])

    def assert_real_template_index_switch(self,rewarm_main):
        first=self.index[1][0][0]
        replacement=next(meta[0] for meta in reversed(self.index[1]) if meta[0]['name']!=first['name'])
        cfg=SimpleNamespace(data=deepcopy(self.config))
        cfg.data['roles']=[deepcopy(first)]
        main=DecisionEngine(cfg)
        main._ensure_fast_role_index()
        app=SimpleNamespace(cfg=cfg,engine=main,_team_test_engine=None,log=Mock())
        test_engine=App._get_team_test_engine(app)
        old_generation=getattr(app,'_team_test_template_generation',0)
        app._team_test_seq_rows=[{'roles':[first],'signature':{'old':'signature'}}]
        app._team_test_seq_started=True
        app._team_test_single_row_layout=True
        app._team_test_still_swipes=3
        app._team_test_single_row_position={'old':'position'}
        cfg.data['roles']=[deepcopy(replacement)]
        main.reload_templates()
        if rewarm_main:
            main._ensure_fast_role_index()
        refreshed=App._get_team_test_engine(app)
        self.assertIs(refreshed,test_engine)
        refreshed._ensure_fast_role_index()
        self.assertEqual({item[0]['name'] for item in refreshed.fast_role_meta},{replacement['name']})
        image=cv_imread_unicode(refreshed.fast_role_meta[0][2])
        matched=refreshed._match_fast_patch(image)
        self.assertIsNotNone(matched)
        self.assertEqual(matched[0]['name'],replacement['name'])
        self.assertGreater(getattr(app,'_team_test_template_generation',0),old_generation)
        self.assertEqual(app._team_test_seq_rows,[])
        self.assertFalse(app._team_test_seq_started)
        self.assertFalse(app._team_test_single_row_layout)
        self.assertEqual(app._team_test_still_swipes,0)
        self.assertIsNone(app._team_test_single_row_position)
        self.assertEqual(cfg.data['monitor']['team_decision_source'],'lanly109')
        current_generation=app._team_test_template_generation
        current_rows=[{'fresh':'row'}]
        app._team_test_seq_rows=current_rows
        self.assertIs(App._get_team_test_engine(app),refreshed)
        self.assertEqual(app._team_test_template_generation,current_generation)
        self.assertIs(app._team_test_seq_rows,current_rows)

    def test_rebuilt_main_real_template_index_replaces_nonempty_test_index(self):
        self.assert_real_template_index_switch(True)

    def test_invalidated_unwarmed_main_index_cannot_leave_old_roles_in_test_index(self):
        self.assert_real_template_index_switch(False)


if __name__=='__main__':
    unittest.main()
