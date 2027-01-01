"""Real encrypted proxy shapes -> desktop synchronization -> model request."""
import json
from pathlib import Path
import tempfile
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from labyrinth_mitm_addon import LabyrinthMitmAddon
from liming_maze_assistant import App
from lanly_integration import engine_plan, resolve_catalog_quest, blocked_result
import tests.test_api_team_roster as api_harness
from tests.test_labyrinth_proxy_binary import flow


class LanlyLiveContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        api_harness.ApiFormationTests.setUpClass()

    def setUp(self):
        self.harness = api_harness.ApiFormationTests()
        self.addCleanup(self.harness.doCleanups)
        self.harness.setUp()
        self.app, self.engine, self.cfg = self.harness.app, self.harness.engine, self.harness.cfg
        # The synthetic synchronization source and its current owner must use
        # the same device, just like a real monitor's bound configuration.
        self.cfg.device_serial = 'test-device'
        self.app._active_serial = 'test-device'
        # The expensive engine is shared by the fixture class, but each test
        # starts a new proxy/session in its own temporary source directory.
        # Do not carry another test's accepted owner or transition barrier in.
        for name, value in (('_api_roster_lease', None), ('_api_roster_owner_scope', None),
                            ('_api_roster_owner_barrier', 0)):
            self.enterContext(patch.object(self.engine, name, value, create=True))
        self.harness.roles.extend(dict(name=f'接口角色{index}',db_unit_id=100001+100*index,
                                       attr='火',profession='输出',weight=100-index)
                                  for index in range(6,19))
        self.cfg.data['monitor']['team_decision_source'] = 'lanly109'
        self.cfg.data.setdefault('autopcr', {})['difficulty'] = 5
        self.cfg.data['battle_quest_mappings'] = [
            {'name':'测试EX','kind':'ex','quest_ids':[770120101,770220101],'enemy_ids':[]},
            {'name':'测试首领','kind':'boss','quest_ids':[770330101,770330102],'enemy_ids':[]},
        ]
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.directory)/'labyrinth_progress.json'
        self.addon = LabyrinthMitmAddon(progress_path=self.path)
        provider = SimpleNamespace(file_path=self.path,max_age_seconds=300)
        self.app._get_route_progress_provider = lambda _: provider
        self.app._api_test_resolve_battle_quest = MethodType(App._api_test_resolve_battle_quest,self.app)
        self.planner = Mock()
        self.planner.poll.return_value = {'action':'team','parties':[[r['db_unit_id'] for r in self.harness.roles[:5]]]}
        self.enterContext(patch.object(self.engine,'_lanly_planner',self.planner,create=True))
        self.enterContext(patch.object(self.engine,'_lanly_battle_settings',None,create=True))
        self.enterContext(patch.object(self.engine,'_lanly_settings_battle_identity',None,create=True))

    def resume_move(self,quest_id,region=1,boss=False,map_quest_id=None):
        nodes = [{'block_id':100+area,'area':area,'column':1,'row':1,'block_type':1}
                 for area in range(1,6)]
        target = 110+region
        nodes.append({'block_id':target,'area':region,'column':2,'row':1,
                      'block_type':8 if boss else 2,
                      'quest_id':quest_id if map_quest_id is None else map_quest_id})
        response={'data':dict(block_id=100+region,map_list=nodes,difficulty=5,
            unit_list=[dict(unit_id=role['db_unit_id'],unit_type=1) for role in self.harness.roles],
            relic_list=[],status={'type':0}),'result_code':1}
        self.addon.response(flow('/labyrinth/resume',{'enter_id':42},response))
        self.addon.response(flow('/labyrinth/move',{'enter_id':42,'block_id':target},
            {'data':{'status':{'type':6 if boss else 5,'quest_id':quest_id}},'result_code':1}))
        App._sync_api_selection_context(self.app,'test-device')

    def assert_model_receives(self,quest_id,kind):
        roster=self.engine.current_api_team_roster
        self.assertIsNotNone(roster)
        self.assertEqual(len(roster['ownedUnits']),19)
        self.assertTrue(roster['complete'])
        self.assertTrue(roster['decisionContext']['relicsComplete'])
        result=engine_plan(self.engine,'program','state')
        self.assertEqual(result.get('action'),'team',result)
        uid,state=self.planner.poll.call_args.args
        self.assertEqual(state['quest_id'],quest_id)
        self.assertEqual(state['party_count'],3 if kind=='boss' else 1)
        self.assertEqual(state['owned_unit_ids'],[r['db_unit_id'] for r in self.harness.roles])

    def test_normal_quest_without_user_mapping_reaches_model_with_actual_id(self):
        self.resume_move(770110101)
        self.assert_model_receives(770110101,'normal')

    def test_reported_third_area_normal_status_id_overrides_zero_map_quest(self):
        self.resume_move(770311601,region=3,map_quest_id=0)
        progress=json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(progress['area'],3)
        self.assertEqual(progress['currentQuestId'],770311601)
        target=next(node for node in progress['mapList'] if node['block_id']==progress['currentBlockId'])
        self.assertEqual(target['quest_id'],0)
        self.assertEqual(self.engine.current_api_battle_quest['kind'],'normal')
        self.assert_model_receives(770311601,'normal')

    def test_ex_mapping_list_preserves_actual_variant_instead_of_choosing_first_id(self):
        self.resume_move(770220101,region=2)
        self.assert_model_receives(770220101,'ex')

    def test_boss_mapping_list_preserves_actual_variant_for_three_party_request(self):
        self.resume_move(770330102,region=3,boss=True)
        self.assert_model_receives(770330102,'boss')

    def test_ambiguous_api_ids_never_choose_a_configured_variant_or_enemy_as_actual_quest(self):
        for mapping in (
            {'name':'数组配置','kind':'ex','quest_ids':[770120101,770220101],'enemy_ids':[770220101]},
            {'name':'单值配置','kind':'ex','quest_id':770120101,'enemy_ids':[770220101]},
        ):
            self.cfg.data['battle_quest_mappings']=[mapping]
            for raw in ([770120101,770220101],True,770220101.5,None,'770120101,770220101'):
                with self.subTest(mapping=mapping['name'],raw=raw):
                    row=App._resolve_runtime_battle_quest(self.app,raw,770220101)
                    self.assertEqual(row.get('kind'),'ex')
                    self.assertNotIn('questId',row)
                    self.assertNotIn('quest_id',row)
            self.assertEqual(mapping.get('quest_ids'),[770120101,770220101] if 'quest_ids' in mapping else None)

    def test_missing_roster_and_missing_battle_are_reported_as_distinct_prerequisites(self):
        self.resume_move(770220101,region=2)
        self.engine.current_api_battle_quest=None
        missing_quest=engine_plan(self.engine,'program','state')
        self.engine.current_api_team_roster=None
        missing_roster=engine_plan(self.engine,'program','state')
        self.assertNotEqual(missing_quest['message'],missing_roster['message'])
        self.assertIn('关卡',missing_quest['message'])
        self.assertIn('角色',missing_roster['message'])
        blocked=blocked_result(missing_quest['message'],missing_quest['inputs'])
        self.assertEqual(blocked['team_accumulated_selectable_count'],19)
        self.assertTrue(blocked['team_scan_completed'])
        self.assertTrue(blocked['team_decision_blocked'])
        self.assertEqual(blocked['team_target_names'],[])


class CatalogQuestIdentityTests(unittest.TestCase):
    def test_catalog_resolves_exact_current_id_and_type_without_guessing_prefixes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            path=root/'integrations/lanly109/data/game_catalog.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'tables':{
                'labyrinth_quest_data':[
                    {'quest_id':770110101,'quest_type':1},
                    {'quest_id':770220101,'quest_type':2},
                    {'quest_id':770330102,'quest_type':3}],
                'labyrinth_quest_data_display':[{'quest_id':770110101,'quest_name':'普通关卡'}],
                'labyrinth_ex_quest_data_display':[{'quest_id':770330102,'quest_name':'实际首领变体'}],
            }}),encoding='utf-8')
            for identity,kind in [(770110101,'normal'),(770220101,'ex'),(770330102,'boss')]:
                with self.subTest(identity=identity):
                    quest=resolve_catalog_quest(root,identity)
                    self.assertEqual(quest['questId'],identity)
                    self.assertEqual(quest['kind'],kind)
            self.assertEqual(resolve_catalog_quest(root,770330102)['name'],'实际首领变体')
            for identity in (770330101,770999999,True,770110101.1,None,'enemy-770110101'):
                with self.subTest(identity=identity):
                    self.assertEqual(resolve_catalog_quest(root,identity),{})

    def test_packaged_internal_location_is_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            path=root/'_internal/integrations/lanly109/data/game_catalog.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'tables':{'labyrinth_quest_data':[
                {'quest_id':770110101,'quest_type':1}]}}),encoding='utf-8')
            self.assertEqual(resolve_catalog_quest(root,770110101)['kind'],'normal')


if __name__=='__main__':
    unittest.main()
