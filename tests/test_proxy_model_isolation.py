"""Interleaved encrypted game flows keep device/account state and plans apart."""
from copy import deepcopy
from pathlib import Path
import tempfile
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock

from labyrinth_mitm_addon import LabyrinthMitmAddon
from labyrinth_roster import roster_path
from lanly_integration import engine_plan
from lanly_planner import AsyncLanlyPlanner
from liming_maze_assistant import App
from tests.test_labyrinth_proxy_binary import flow
from tests.test_multi_instance_lanly_isolation import WireClient


class ProxyModelIsolationTests(unittest.TestCase):
    def setUp(self):
        # Keep the real nested device/account paths below Windows MAX_PATH,
        # including the atomic writer's random temporary suffix.
        scratch=Path(__file__).resolve().parents[1]/'build'
        scratch.mkdir(exist_ok=True)
        self.temporary=self.enterContext(tempfile.TemporaryDirectory(dir=scratch,prefix='iso-'))
        self.root=Path(self.temporary)

    def context(self,serial,alias,offset=0):
        units=[100101+offset+100*index for index in range(10)]
        cfg=SimpleNamespace(path=self.root/'shared-config.json',device_serial=serial,
            data={'monitor':{'team_decision_source':'lanly109','lanly_endpoint':'http://127.0.0.1:8081'},
                  'autopcr':{'account_alias':alias,'native_server_id':'synthetic-server','difficulty':5},
                  'route_plan':{'progress_source':{'file':str(self.root/'common/progress.json')}}})
        engine=SimpleNamespace(cfg=cfg,api_marked_role_names=set(),api_marked_role_ids=set(),
            pending_api_event_battle=None,_api_owned_team_roles=Mock(),
            _api_marked_role_name_map=lambda _: (set(),set()),
            _lanly_planner=AsyncLanlyPlanner('program',self.root/serial/alias,
                endpoint='http://127.0.0.1:8081',client_factory=WireClient))
        engine._api_progress_snapshot=lambda:engine.current_api_progress_context or {}
        engine._api_battle_quest_snapshot=lambda:engine.current_api_battle_quest or {}
        engine._role_configs_by_id=lambda:{unit:{'name':f'{alias}:{unit}'} for unit in units}
        app=SimpleNamespace(cfg=cfg,engine=engine,_route_progress_provider=None,
                            _route_progress_provider_signature=None)
        app._get_route_progress_provider=MethodType(App._get_route_progress_provider,app)
        app._api_test_resolve_battle_quest=lambda quest_id,enemy_id:dict(kind='normal',name='synthetic',questId=quest_id)
        provider=app._get_route_progress_provider(serial)
        addon=LabyrinthMitmAddon(progress_path=provider.file_path)
        self.addCleanup(addon.done)
        self.addCleanup(engine._lanly_planner.invalidate)
        return SimpleNamespace(app=app,engine=engine,provider=provider,addon=addon,units=units,
                               serial=serial,alias=alias)

    def resume(self,ctx):
        nodes=[dict(block_id=100+area,area=area,column=1,row=1,block_type=1)
               for area in range(1,6)]
        nodes.append(dict(block_id=111,area=1,column=2,row=1,block_type=2,quest_id=770110101))
        ctx.addon.response(flow('/labyrinth/resume',{'enter_id':42},{'data':{
            'block_id':101,'map_list':nodes,'difficulty':5,'relic_list':[],
            'unit_list':[dict(unit_id=unit,unit_type=1) for unit in ctx.units],
            'status':{'type':0}},'result_code':1}))

    def move(self,ctx):
        ctx.addon.response(flow('/labyrinth/move',{'enter_id':42,'block_id':111},
            {'data':{'status':{'type':5,'quest_id':770110101}},'result_code':1}))

    def ready(self,ctx):
        App._sync_api_selection_context(ctx.app,ctx.serial)
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            result=engine_plan(ctx.engine,'program',self.root/ctx.serial/ctx.alias)
            if result['action']!='pending':
                self.assertEqual(result['action'],'team',result)
                return result
            time.sleep(.001)
        self.fail('synthetic model did not finish')

    def test_two_devices_identical_battle_ids_keep_encrypted_flow_rosters_and_failed_plans_separate(self):
        a=self.context('device-a','account-a')
        b=self.context('device-b','account-b',100000)
        self.assertNotEqual(a.provider.file_path,b.provider.file_path)
        self.assertNotEqual(roster_path(a.provider.file_path),roster_path(b.provider.file_path))
        self.resume(a)
        self.resume(b)
        self.move(b)
        self.move(a)
        first_a,first_b=self.ready(a),self.ready(b)
        for ctx in (a,b):
            plan=ctx.engine._lanly_current_plan
            self.assertEqual((plan['state']['enter_id'],plan['state']['block_id'],plan['state']['quest_id']),
                             (42,111,770110101))
            self.assertEqual(plan['state']['owned_unit_ids'],ctx.units)
            self.assertTrue(all(name.startswith(ctx.alias+':') for name in plan['groups'][0]))
        self.assertNotEqual(a.engine._lanly_current_plan['uid'],b.engine._lanly_current_plan['uid'])
        self.assertNotEqual(a.engine._lanly_current_plan['run_token'],b.engine._lanly_current_plan['run_token'])
        b_roster=roster_path(b.provider.file_path).read_bytes()
        b_progress=b.provider.file_path.read_bytes()
        plan=deepcopy(a.engine._lanly_current_plan)
        a.engine._lanly_planner.record_attempt(plan['uid'],plan['state'],plan['parties'],event_id='synthetic-defeat-a')
        self.assertNotEqual(self.ready(a)['parties'],first_a['parties'])
        self.assertEqual(self.ready(b)['parties'],first_b['parties'])
        self.assertEqual(roster_path(b.provider.file_path).read_bytes(),b_roster)
        self.assertEqual(b.provider.file_path.read_bytes(),b_progress)
        self.assertEqual(b.engine._lanly_planner._client.export_history()['contexts'],[])

    def test_same_device_two_saved_accounts_cannot_reuse_progress_or_companion_state(self):
        a=self.context('same-device','account-a')
        b=self.context('same-device','account-b',100000)
        self.resume(a)
        self.move(a)
        self.resume(b)
        self.move(b)
        self.assertNotEqual(a.provider.file_path.parent,b.provider.file_path.parent)
        for name in ('labyrinth_progress.json','labyrinth_roster.json','labyrinth_battle.json',
                     'labyrinth_role_selection.json','labyrinth_shop.json'):
            self.assertNotEqual(a.provider.file_path.with_name(name),b.provider.file_path.with_name(name))
        self.assertEqual(self.ready(a)['parties'],[a.units[:5]])
        self.assertEqual(self.ready(b)['parties'],[b.units[:5]])
        self.assertNotEqual(a.engine._lanly_current_plan['uid'],b.engine._lanly_current_plan['uid'])


if __name__=='__main__':
    unittest.main()
