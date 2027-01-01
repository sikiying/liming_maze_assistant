"""Near-bottom scrollbar evidence must not terminate a partial Boss team."""
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

import cv2
import numpy as np

from liming_maze_assistant import App, DecisionEngine, cv_imread_unicode
from pathlib import Path
import tests.test_api_team_roster as harness


def scrollbar_frame(top=164, height=146):
    frame=np.zeros((469,833,3),np.uint8)
    cv2.rectangle(frame,(793,164),(799,315),(160,160,160),-1)
    cv2.rectangle(frame,(793,top),(799,top+height-1),(255,160,80),-1)
    return frame


class ApiTeamScrollbarDetectionTests(unittest.TestCase):
    def test_long_boss_thumb_at_top_is_not_also_bottom_when_six_pixels_of_travel_remain(self):
        metrics=DecisionEngine._team_scrollbar_metrics(scrollbar_frame(),boss_mode=True)
        self.assertTrue(metrics['detected'])
        self.assertTrue(metrics['at_top'])
        self.assertFalse(metrics['at_bottom'])
        self.assertEqual(metrics['track_y2']-metrics['thumb_bottom'],6)

    def test_thumb_six_pixels_short_of_real_end_is_not_bottom(self):
        metrics=DecisionEngine._team_scrollbar_metrics(scrollbar_frame(top=230,height=80),boss_mode=True)
        self.assertTrue(metrics['detected'])
        self.assertFalse(metrics['at_bottom'])

    def test_real_boss_fixture_uses_boss_track_and_does_not_claim_bottom(self):
        frame=cv_imread_unicode(str(Path(__file__).parent/'fixtures/boss_team2_selected.png'))
        metrics=DecisionEngine._team_scrollbar_metrics(frame,boss_mode=True)
        self.assertTrue(metrics['detected'])
        self.assertFalse(metrics['at_bottom'])
        self.assertTrue(160 <= metrics['track_y1'] <= 166)
        self.assertGreater(metrics['track_y2']-metrics['thumb_bottom'],10)


class ApiTeamScrollControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.ApiFormationTests.setUpClass()

    def setUp(self):
        self.h=harness.ApiFormationTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.h.frame=self.h.frame.copy()
        self.h.ready_to_pick()
        self.h.selected=[role['name'] for role in self.h.roles[:4]]
        self.h.visible=[]
        self.app,self.engine=self.h.app,self.h.engine
        self.app._auto_team_committed_names=set(self.h.selected)
        self.app._auto_team_confirmed_slot_count=4
        self.app._auto_team_api_scroll_page=Mock(return_value=True)
        self.metrics=dict(detected=True,at_top=True,at_bottom=False,ratio=0.,
                          thumb_y=164,thumb_h=80,thumb_bottom=244,
                          track_x1=780,track_x2=816,track_y1=164,track_y2=316)
        self.metric_mock=self.enterContext(patch('liming_maze_assistant.DecisionEngine._team_scrollbar_metrics',
                                                side_effect=lambda *_a,**_kw:dict(self.metrics)))

    def tick(self):
        result=self.h.result()
        # These isolated rail tests supply no physical row-motion model.
        # Exercise the unknown-count fallback; the counted API path has
        # separate six-row translated-viewport end-to-end coverage.
        result.pop('team_api_total_role_count', None)
        result['team_visible_targets']=[]
        handled,action=App._auto_team_api_selection_step(self.app,'device-a',self.h.frame,result,
            tuple(role['name'] for role in self.h.roles[:5]),True)
        return action,result

    def test_single_party_boss_uses_boss_layout_summary_even_when_multi_mode_is_false(self):
        self.app._auto_team_multi_boss_mode=False
        self.app._auto_team_page11_scan_summary={'source':'api','boss_mode':True}
        self.app._auto_team_is_boss_room=lambda *_:True
        self.tick()
        self.assertTrue(self.metric_mock.call_args.kwargs['boss_mode'])

    def test_bottom_requires_an_accepted_downward_drag_and_stable_new_frames_before_halt(self):
        self.metrics.update(at_top=False,at_bottom=True,ratio=1.,thumb_y=236,thumb_bottom=316)
        self.app._auto_team_api_top_done=True
        for _ in range(3):
            self.tick()
        self.assertGreaterEqual(self.app._auto_team_api_scroll_page.call_count,1)
        self.assertFalse(self.app._auto_team_selection_halted)
        for _ in range(15):
            self.tick()
            if self.app._auto_team_selection_halted:
                break
        self.assertTrue(self.app._auto_team_selection_halted)
        self.assertEqual(self.app._auto_team_committed_names,set(self.h.selected))
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._find_team_start_battle_button.assert_not_called()

    def test_unknown_or_moving_viewport_cannot_accumulate_old_bottom_hits(self):
        self.metrics.update(at_top=False,at_bottom=True,ratio=1.,thumb_y=236,thumb_bottom=316)
        self.app._auto_team_api_top_done=True
        for _ in range(3):
            self.tick()
        self.h.frame[170:290,80:730]=0
        self.tick()
        self.assertFalse(self.app._auto_team_selection_halted)
        self.metrics['detected']=False
        self.tick()
        self.assertFalse(self.app._auto_team_selection_halted)
        self.metrics['detected']=True
        self.tick()
        self.assertFalse(self.app._auto_team_selection_halted)

    def test_cancelled_drag_never_consumes_scroll_budget_or_halts_selection(self):
        self.app._auto_team_api_scroll_page.return_value=False
        for _ in range(8):
            self.tick()
        self.assertGreater(self.app._auto_team_api_scroll_page.call_count,0)
        self.assertFalse(self.app._auto_team_selection_halted)
        self.assertEqual(getattr(self.app,'_auto_team_api_search_swipes',0),0)
        self.app._auto_team_api_scroll_page.return_value=True
        self.tick()
        self.assertEqual(getattr(self.app,'_auto_team_api_search_swipes',0),1)


class ApiTeamScrollGestureTests(unittest.TestCase):
    def app(self,point):
        return SimpleNamespace(cfg=SimpleNamespace(data={'monitor':{
            'click_points':{'team_scroll_drag_start':point}}}),
            _auto_swipe_base=Mock(return_value=True),_auto_ready=lambda:True,
            log=Mock())

    def test_default_rail_point_falls_back_inside_boss_content_and_each_device_keeps_its_serial(self):
        for serial in ('device-a','device-b'):
            with self.subTest(serial=serial):
                app=self.app({'x':796,'y':178})
                self.assertTrue(App._auto_team_api_scroll_page(app,serial,scrollbar_frame(),boss_mode=True))
                args=app._auto_swipe_base.call_args.args
                self.assertEqual(args[0],serial)
                self.assertLess(args[2],780)
                self.assertGreater(args[3],args[5])
                self.assertGreaterEqual(args[5],160)

    def test_valid_user_content_start_is_preserved_and_cancelled_swipe_returns_false(self):
        app=self.app({'x':400,'y':270})
        app._auto_swipe_base.return_value=False
        self.assertFalse(App._auto_team_api_scroll_page(app,'device-a',scrollbar_frame(),boss_mode=True,distance=44))
        args=app._auto_swipe_base.call_args.args
        self.assertEqual(args[2:4],(400,270))
        self.assertEqual(args[4:6],(400,226))


class ApiTeamScrollEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.ApiFormationTests.setUpClass()

    def setUp(self):
        self.h=harness.ApiFormationTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.h.roles.extend(dict(name=f'接口角色{index}',db_unit_id=100001+100*index,
                                 attr='火',profession='输出',weight=100-index)
                            for index in range(6,24))
        self.h.roles[22]['name']='忍'
        self.h.roles[23]['name']='雪菲(夏日)'
        self.app,self.engine,self.cfg=self.h.app,self.h.engine,self.h.cfg
        self.cfg.data['monitor'].update(team_decision_source='lanly109',auto_special_equipment=True)
        self.cfg.data.setdefault('autopcr',{})['difficulty']=5
        self.engine.current_api_progress_context['area']=3
        self.engine.current_api_battle_quest.update(kind='boss',questId=770330101)
        self.engine.current_api_team_roster['ownedUnits']=[
            dict(unitId=role['db_unit_id'],unitType=1) for role in self.h.roles]
        self.engine.current_api_team_roster['decisionContext']={
            'relicsComplete':True,'difficulty':5,'gold':0,'ownedRelicIds':[]}
        self.plan=Mock()
        self.plan.poll.return_value={'action':'team','parties':[[
            self.h.roles[index]['db_unit_id'] for index in (0,1,2,22,23)]]}
        self.enterContext(patch.object(self.engine,'_lanly_planner',self.plan,create=True))
        self.enterContext(patch.object(self.engine,'_lanly_current_plan',None,create=True))
        self.enterContext(patch.object(self.engine,'_lanly_battle_settings',None,create=True))
        self.enterContext(patch.object(self.engine,'_lanly_settings_battle_identity',None,create=True))
        self.enterContext(patch.object(self.engine,'route_current_target',return_value={'type':'boss'}))
        self.h.ready_to_pick()
        self.h.selected=[role['name'] for role in self.h.roles[:3]]
        self.h.visible=[role['name'] for role in self.h.roles[3:19]]
        self.app._auto_team_committed_names=set(self.h.selected)
        self.app._auto_team_confirmed_slot_count=3
        self.app._auto_team_is_boss_room=lambda *_:True
        self.app._auto_team_is_multi_boss_room=lambda *_:False
        self.app._confirmed_boss_active_team=lambda *_:1
        self.app._auto_team_boss_layout=True
        self.app._auto_team_page11_scan_summary={'source':'api','boss_mode':True}
        self.app._auto_team_multi_boss_mode=False
        self.h.frame=self.h.frame.copy()
        self.metrics=dict(detected=True,at_top=False,at_bottom=True,ratio=.916,
                          thumb_y=230,thumb_h=80,thumb_bottom=310,
                          track_x1=780,track_x2=816,track_y1=164,track_y2=316)
        self.enterContext(patch('liming_maze_assistant.DecisionEngine._team_scrollbar_metrics',
                                side_effect=lambda *_a,**_kw:dict(self.metrics)))
        self.app._auto_team_api_scroll_page=Mock(return_value=True)
        original_result = self.h.result
        def rail_result():
            result = original_result()
            # This historical regression changes the rail and visible names,
            # without rendering physical rows. Counted geometry is verified
            # by the normal/Boss six-row translated-viewport replays.
            result.pop('team_api_total_role_count', None)
            return result
        self.h.result = rail_result

    def test_reported_single_boss_24_roles_keeps_three_then_scrolls_finds_two_and_only_then_equips(self):
        def move(*_args,**_kwargs):
            self.h.frame[170:290,80:730]=175
            self.metrics.update(at_bottom=True,ratio=1.,thumb_y=236,thumb_bottom=316)
            self.h.visible=[self.h.roles[22]['name'],self.h.roles[23]['name']]
            return True
        self.app._auto_team_api_scroll_page.side_effect=move
        equipment_seen=False
        with patch('liming_maze_assistant.time.sleep'):
            for _ in range(30):
                before=len(self.h.selected)
                action,result=self.h.control()
                if before<5:
                    self.app._find_special_equipment_button.assert_not_called()
                    self.app._find_team_start_battle_button.assert_not_called()
                for pending in self.app._auto_team_api_pending_names:
                    if pending not in self.h.selected:
                        self.h.selected.append(pending)
                if action and '特别装备' in action:
                    equipment_seen=True
                    break
                self.assertFalse(self.app._auto_team_selection_halted,result.get('operation'))
            else:
                self.fail('Missing Boss targets were not found after a real content scroll')
        self.assertTrue(equipment_seen)
        self.assertEqual(len(self.h.selected),5)
        self.assertIn('忍',self.app._auto_team_committed_names)
        self.assertIn('雪菲(夏日)',self.app._auto_team_committed_names)
        self.assertGreaterEqual(self.app._auto_team_api_scroll_page.call_count,1)
        self.assertTrue(all(call.kwargs['boss_mode'] for call in self.app._auto_team_api_scroll_page.call_args_list))
        self.assertTrue(all(not call.kwargs.get('toward_top',False) for call in self.app._auto_team_api_scroll_page.call_args_list))
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._drag_team_page_toward_true_top.assert_not_called()

    def test_stationary_nonbottom_view_has_bounded_stop_without_clearing_or_returning_up(self):
        self.metrics.update(at_bottom=False,ratio=.5,thumb_y=200,thumb_bottom=280)
        for _ in range(30):
            _,result=self.h.control()
            if self.app._auto_team_selection_halted:
                break
        else:
            self.fail('A non-moving list retried forever')
        self.assertIn('无进展',self.app._auto_team_selection_halt_reason)
        self.assertGreaterEqual(self.app._auto_team_api_scroll_page.call_count,1)
        self.assertLessEqual(self.app._auto_team_api_scroll_page.call_count,6)
        self.assertEqual(self.app._auto_team_committed_names,set(self.h.selected))
        self.assertEqual(len(self.h.selected),3)
        self.app._start_team_preclear_burst.assert_not_called()
        self.app._drag_team_page_toward_true_top.assert_not_called()
        self.app._find_special_equipment_button.assert_not_called()
        self.app._find_team_start_battle_button.assert_not_called()


if __name__=='__main__':
    unittest.main()
