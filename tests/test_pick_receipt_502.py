"""Exercise real selection evidence without an emulator or live game profile."""
import time
import unittest
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import App, DecisionEngine
from team_pick_receipt import PickReceipt, SLOTS
from team_grid_view import prepare_grid
from tests.test_team_preposition_39 import TOP


class VerifiedPicksTests(unittest.TestCase):
    def setUp(self):
        self.names = tuple('ABCDE')
        units = TOP[:6]
        roles = [dict(name=n, db_unit_id=uid) for n,uid in zip('ABCDEZ', units)]
        self.cfg = SimpleNamespace(data=dict(monitor={'fast_verified_actions':True}, roles=roles,
            autopcr={'account_alias':'local'}), device_serial='mock',
            _managed_play_profile=dict(disabled_role_ids=units[5:]))
        now=time.time()
        self.engine = engine = DecisionEngine.__new__(DecisionEngine)
        engine.cfg=self.cfg
        engine.current_api_team_roster=dict(complete=True,enterId=1,runToken='r',observedAt=now,
            ownedUnits=[dict(unitId=uid,unitType=1) for uid in units],decks=[])
        engine.current_api_progress_context=dict(enterId=1,blockId=2,questId=3,observedAt=now)
        engine.current_api_battle_quest=dict(kind='normal',questId=3,observedAt=now)
        engine.detect_selected_team_members=Mock(return_value=[])
        self.a=SimpleNamespace(cfg=self.cfg,engine=engine,_active_serial='mock',_auto_team_preclear_done=True,
            _auto_team_api_selection_targets=self.names,_auto_team_api_run_token='r',_auto_team_committed_names=set(),
            _auto_team_confirmed_slot_count=0,_auto_team_api_pending_names=(),_auto_team_api_click_attempts={},
            _auto_team_target_signature=self.names,_recognition_pause_generation=0,_team_decision_generation=0,
            _auto_team_api_selection_started=True,_auto_team_pending_name='',_auto_team_preclear_burst_active=False,
            _auto_team_session_active=True,stop_event=threading.Event(),_auto_ready=lambda:True,
            log=Mock(),_auto_tap_base=Mock(return_value=True))
        self.tab=self.enterContext(patch.object(App,'_detect_boss_active_team',return_value=0))
        self.enterContext(patch('liming_maze_assistant.time.sleep'))
        self.t=time.monotonic()
        self.points={n:(95+i*92,147) for i,n in enumerate('ABCDEZ')}
        rng=np.random.default_rng(44)
        self.before=np.full((469,833,3),245,np.uint8)
        for x,y in self.points.values():
            self.before[y-40:y+40,x-40:x+40]=rng.integers(10,244,(80,80,3),dtype=np.uint8)
        self.after=self.lineup('ECBDA')
        self.grid=dict(points=self.points,order='编组顺序',confirmed=True,tab=1,
            pool=prepare_grid(engine.current_api_team_roster)[0],
            positions={n:((1,i+1),) for i,n in enumerate(self.names)})
        self.page=dict(team_grid=self.grid,team_api_roster_complete=True,team_frame_stable=True,
            team_selected_slot_count=0,team_api_run_token='r',team_api_battle_key=(1,2,3),
            team_api_quest_kind='normal',team_api_quest_id=3,team_selected_names=[],
            team_visible_targets=[dict(name=n,center=self.points[n]) for n in self.names])

    def lineup(self,names):
        img=self.before.copy()
        for i,n in enumerate(names):
            x,y=self.points[n]
            cx=SLOTS[i]
            img[356:436,cx-40:cx+40]=self.before[y-40:y+40,x-40:x+40]
        return img

    def record(self):
        a=self.a
        scope=App._party_pick_scope(a,self.before,self.names)
        self.assertTrue(scope)
        r=PickReceipt.capture(None,scope,self.names,set(),('A','B'),self.points,self.before,self.t)
        a._party_receipt=PickReceipt.capture(r,scope,self.names,{'A','B'},('C','D','E'),self.points,self.before,self.t)
        a._auto_team_committed_names=set(self.names)
        a._auto_team_confirmed_slot_count=5
        self.assertIsNotNone(a._party_receipt)

    def test_real_batch_acknowledgement_then_start_without_catalog_rescan(self):
        a=self.a
        options=dict(_auto_team_api_observe_coverage=Mock(return_value=(object(),{}, {},{},False)),
            _team_grid_step=Mock(return_value=(False,None,True)))
        with patch.multiple(App,**options):
            App._auto_team_api_selection_step(a,'mock',self.before,self.page,self.names,True)
            self.assertIsNotNone(a._party_receipt)
            self.assertEqual(a._auto_tap_base.call_count,5)
            self.assertFalse(App._party_receipt_members(a,self.after,final_targets=self.names))
            slots=App._party_receipt_members(a,self.after)
            self.assertEqual([x[0] for x in slots],list('ECBDA'))
            ack=dict(self.page,team_selected_slot_count=5,team_selected_names=list('ECBDA'))
            App._auto_team_api_selection_step(a,'mock',self.after,ack,self.names,True)
            self.assertTrue(App._battle_roles_verified(a,self.after,0,False))
            self.engine.detect_selected_team_members.assert_not_called()

    def test_cross_row_five_taps_reordered_by_game(self):
        self.record()
        self.assertTrue(App._battle_party_matches(self.a,self.after,self.names))
        self.engine.detect_selected_team_members.assert_not_called()

    def test_changed_or_duplicate_or_missing_member_always_requires_independent_recognition(self):
        self.record()
        for lineup in ['ECBDZ','ABCDA','BDAC','']:
            self.assertFalse(App._battle_party_matches(self.a,self.lineup(lineup),self.names))
        self.assertEqual(self.engine.detect_selected_team_members.call_count,4)

    def test_saved_exclusion_beats_position_and_count(self):
        self.record()
        self.cfg._managed_play_profile['disabled_role_ids']=[TOP[0]]
        self.assertFalse(App._battle_party_matches(self.a,self.after,self.names))
        self.assertIsNone(App._party_receipt_members(self.a,self.after))
        self.engine.detect_selected_team_members.assert_not_called()

    def test_receipts_cancel_on_pause_replan_optout_account_tab_or_device_change(self):
        for key,value in [('_recognition_pause_generation',1),('_team_decision_generation',2),
                          ('_active_serial','other'),('_auto_team_preclear_done',False)]:
            self.record()
            with patch.object(self.a,key,value):
                self.assertIsNone(App._party_receipt_members(self.a,self.after))
            self.assertIsNone(self.a._party_receipt)
        for fields,change in [(self.cfg.data['monitor'],{'fast_verified_actions':False}),
                 (self.cfg.data['autopcr'],{'account_alias':'other'}),
                 (self.engine.current_api_team_roster,{'runToken':'other'}),
                 (self.engine.current_api_progress_context,{'blockId':5}),
                 (self.engine.current_api_battle_quest,{'observedAt':0})]:
            self.record()
            with patch.dict(fields,change):
                self.assertIsNone(App._party_receipt_members(self.a,self.after))
        self.record()
        self.tab.return_value=2
        self.assertIsNone(App._party_receipt_members(self.a,self.after))

    def test_boss_second_party_is_bound_to_the_physical_tab(self):
        self.engine.current_api_battle_quest['kind']='boss'
        self.tab.return_value=2
        a=self.a
        a._auto_team_boss_preclear_all_completed=True
        a._auto_team_multi_boss_mode=True
        a._auto_team_multi_boss_active_team=2
        a._auto_team_multi_boss_targets=[('other',),self.names]
        self.record()
        self.assertTrue(App._battle_roles_verified(a,self.after,2,True))
        self.engine.detect_selected_team_members.assert_not_called()
        self.tab.return_value=1
        self.assertFalse(App._battle_roles_verified(a,self.after,2,True))

    def test_unverified_ambiguous_or_retried_grid_cannot_seed_receipt(self):
        a=self.a
        def check():
            return App._verified_pick_scope(a,'mock',self.before,self.page,self.names,[('A',self.points['A'])],0)
        self.assertTrue(check())
        for data,change in [(self.grid,{'order':'星级候选'}),(self.grid,{'confirmed':False}),
                (self.page,{'team_frame_stable':False}),(self.page,{'reused':True}),
                (self.grid,{'positions':{'A':((1,1),(1,2))}}),(self.grid,{'positions':{}}),
                (a._auto_team_api_click_attempts,{'A':1})]:
            with patch.dict(data,change):
                self.assertIsNone(check())

    def test_new_batch_requires_all_previous_picks_and_fresh_evidence(self):
        scope=App._party_pick_scope(self.a,self.before,self.names)
        receipt=PickReceipt.capture(None,scope,self.names,set(),('A',),self.points,self.before,self.t)
        self.assertIsNotNone(receipt)
        for first,batch,delay in [({'B'},('C',),0),({'A'},('B',),36),({'A'},('A',),0),({'A'},('Z',),0)]:
            self.assertIsNone(PickReceipt.capture(receipt,scope,self.names,first,batch,self.points,self.before,self.t+delay))

    def test_block_timer_tracks_exact_failed_frame_and_reset(self):
        a=self.a
        App._note_party_check(a,self.after,0,False)
        self.assertIs(a._party_check_blocked_frame(),self.after)
        self.assertGreater(a._party_check_pending_since,0)
        App._note_party_check(a,self.after,0,True)
        self.assertEqual(a._party_check_pending_since,0)
        self.record()
        App._reset_party_receipt(a)
        self.assertIsNone(a._party_receipt)

class RealGridSelectionTests(unittest.TestCase):
    def test_two_real_grid_frames_then_reordered_bottom_use_no_full_roster_lookup(self):
        from tests import test_team_preposition_39 as pre
        pre.PrepositionTests.setUpClass()
        t = pre.PrepositionTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        e, a = t.engine, t.app
        a.cfg.device_serial = a._active_serial = 'offline'
        a.cfg._managed_play_profile = dict(disabled_role_ids=[180201])
        e.current_api_progress_context = dict(enterId=42,blockId=11,questId=777,observedAt=time.time())
        e.current_api_battle_quest = dict(kind='normal',questId=777,observedAt=time.time())
        t.observe()
        frame, result = t.observe()
        self.assertTrue(result['team_grid']['confirmed'])
        self.assertIn('同屏5个', t.act(frame,result)[1])
        self.assertIsNotNone(a._party_receipt)
        # Model the game's layout change, using only the original fixture's top row.
        ack = frame.copy()
        points = result['team_grid']['points']
        for i,name in enumerate(reversed(a._auto_team_api_selection_targets)):
            x,y = points[name]
            cx = SLOTS[i]
            ack[356:436,cx-40:cx+40] = frame[y-40:y+40,x-40:x+40]
        e.detect_selected_team_slot_occupancy.side_effect = DecisionEngine.detect_selected_team_slot_occupancy
        e.detect_selected_team_members.reset_mock()
        current = App._party_receipt_members(a,ack)
        self.assertEqual([x[0] for x in current], list(reversed(a._auto_team_api_selection_targets)))
        result = e.analyze_api_team_setup(ack,include_visible=False,pick_matches=current)
        result.update(team_frame_stable=True)
        t.act(ack,result)
        self.assertEqual(a._auto_team_confirmed_slot_count, 5)
        self.assertTrue(App._battle_party_matches(a,ack,a._auto_team_api_selection_targets))
        e.detect_selected_team_members.assert_not_called()
