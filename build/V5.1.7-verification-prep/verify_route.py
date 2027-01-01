"""Replay a local, anonymized run in an isolated user directory. No emulator or network."""
import os,sys,json
from pathlib import Path
root=Path(__file__).resolve().parents[2]
os.chdir(root)
sys.path.insert(0,str(root))
sys.dont_write_bytecode=True
def load(p):return json.loads(Path(p).read_text(encoding="utf-8-sig"))
import tempfile,shutil,subprocess,atexit
temp=tempfile.TemporaryDirectory(dir='build',prefix='test-route-517-')
atexit.register(temp.cleanup)
home=Path(temp.name).resolve()
shutil.copytree('dist/V5.1.6/config', home/'userdata/config')
os.environ.update(LIMING_MAZE_USER_DATA_DIR=str(home/'userdata'),LIMING_MAZE_LEGACY_HOME=str(home/'empty'),PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1',TCL_LIBRARY=str(Path('.build_tcl/tcl8.6').resolve()),TK_LIBRARY=str(Path('.build_tcl/tk8.6').resolve()))
frozen='--source' not in sys.argv
if frozen:
 sys.path.insert(0,'build/V5.1.7-verification-prep')
 from verify_results import ClientModules
 modules=ClientModules(manager=False)
 sys.meta_path.insert(0,modules)
import threading,time,hashlib
from types import SimpleNamespace,MethodType
from unittest.mock import Mock,patch
from liming_maze_assistant import App,ConfigManager,DecisionEngine,parse_route_plan,confirm_handoff,USER_DIR
import numpy as np
assert Path(USER_DIR).is_relative_to(home),USER_DIR
r=load('.build_tmp/v515-qa/replay.json')
serial='fixture-516'
cfgpath=home/'userdata/liming_maze_config.json'
frame=np.zeros((469,833,3),dtype=np.uint8)
check=[]
profile=dict(id='offline',account_alias='fixture',serial=serial,auto_login=False,account_scope='offline-renamed')
def new_app():
 cfg=ConfigManager(cfgpath)
 cfg.bind_device(serial)
 cfg.apply_managed_profile(profile)
 app=SimpleNamespace(cfg=cfg,stop_event=threading.Event(),_auto_input_lock=threading.RLock(), _active_serial=serial,
            _auto_route_runtime_busy=True, _auto_route_cycle_phase='verifying',
            engine=SimpleNamespace(cfg=cfg,route_progress_pending=False, route_progress_paused=False,
                detect_route_map_by_retreat=Mock(return_value=(True, 'fixture map')),
                detect_region_from_top=lambda *_: 2,
                _route_step_index=DecisionEngine._route_step_index, set_route_player_step=Mock(), set_route_step_number=Mock(),
                detect_move_target_confirm_popup=Mock(return_value={'visible': False})),
            capture=SimpleNamespace(screenshot=Mock(return_value=(frame, 'fixture'))),
            _runtime_recenter_map_for_position_check=Mock(return_value=(frame, 'fixture')),
            _route_progress_provider=None,_route_progress_provider_signature=None,_check_final_shop_score=Mock(return_value=True),
            _test_select_next_route_from_centered_map=Mock(return_value=dict(kind='selected', x=1, y=2)),
            _tap_move_target_confirm_without_validation=Mock(return_value={'confirmed': True}),
            serial_var=SimpleNamespace(get=lambda:serial), route_text=Mock(),route_manual_region_var=Mock(),
            _queue_operation_status=Mock(), log=Mock())
 app._get_route_progress_provider=MethodType(App._get_route_progress_provider,app)
 app.engine.route_plan=MethodType(DecisionEngine.route_plan,app.engine)
 return app
app=new_app()
app.cfg.data['autopcr'].update(r["settings"],account_alias='fixture',native_account_alias='fixture')
app.cfg.data['route_plan'].update(text=r['ruta'])
app.cfg._save_device_runtime()
provider=app._get_route_progress_provider(serial)
folder=provider.file_path.parent
assert folder.is_relative_to(home)
def put(k,v):
 (folder/('labyrinth_'+k+'.json')).write_text(json.dumps(v,ensure_ascii=False),encoding='utf8')
def resume():
 t=time.time()
 r['progress']['observedAt']=t
 r['opening']['observedAt']=t-.008
 put('progress',r['progress']);put('initial_map',r['opening'])
def run(app):
 resume()
 App._runtime_verify_route_position_worker(app,serial)
 print('phase',app._auto_route_cycle_phase,app.log.call_args_list[:3])
def verify(app,repair):
 v=app._auto_route_last_verified
 assert v['next_block_id']==20503 and v['current_block_id']==20402 and v['enter_id']==39838 and v['direction']=='上'
 assert v['route_text']==r['picked']['routeText']
 assert app._test_select_next_route_from_centered_map.call_count==1
 assert app._tap_move_target_confirm_without_validation.call_count==1
 assert app._runtime_recenter_map_for_position_check.call_count==1
 assert bool(getattr(app,'_replanned_route_ui',None))==repair
 if repair:
  App._consume_replanned_route_ui(app)
  app.route_text.insert.assert_called_once_with("1.0",v['route_text'])
  assert app.route_text_initial==v['route_text']
 assert confirm_handoff(provider.file_path,v['route_text'],provider.read())[0]
 assert load(folder/'labyrinth_selected_opening.json')['routeText']==v['route_text']
 assert load(app.cfg._device_profile_path)['route_plan']['text']==v['route_text']
 check.append('route repaired and persisted' if repair else 'restart same route without repair')
put('session_handoff',r['hand']);put('selected_opening',r['picked']);resume()
print('old',confirm_handoff(provider.file_path,r['ruta'],provider.read()))
assert not confirm_handoff(provider.file_path,r['ruta'],provider.read())[0]
run(app);verify(app,True)
app=new_app()
assert app.cfg.data['route_plan']['text']==r['picked']['routeText']
run(app);verify(app,False)
for reason in ('identity','save','switch','progress','missing'):
 app=new_app()
 app.cfg.data['route_plan']['text']=r['ruta']
 put('session_handoff',dict(r['hand'],accountHash='different') if reason=='identity' else r['hand'])
 if reason=='save':app.cfg._save_device_runtime=Mock(side_effect=OSError('write failed'))
 if reason=='switch':
  def change(*args,**kwargs):
   app.cfg.data['autopcr']['account_alias']='second'
   return frame,'fixture'
  app._runtime_recenter_map_for_position_check.side_effect=change
 if reason=='progress':
  def changed(*args,**kwargs):
   r['progress']['observedAt']=time.time()+.01
   put('progress',r['progress'])
   return True
  app._check_final_shop_score.side_effect=changed
 if reason=='missing':
  (folder/'labyrinth_session_handoff.json').unlink()
  app.cfg.data['route_plan']['text']=''
 run(app)
 if reason=='missing':
  verify(app,True)
  check.append('missing route and missing handoff')
  continue
 app._test_select_next_route_from_centered_map.assert_not_called()
 app._tap_move_target_confirm_without_validation.assert_not_called()
 if reason in ('identity','save'):
  assert app._auto_route_cycle_phase=='progress_source_missing'
  assert app.engine.route_progress_paused
  assert app.cfg.data['route_plan']['text']==r['ruta']
  assert load(folder/'labyrinth_session_handoff.json')['routeSha256']==r['hand']['routeSha256']
 check.append('no click on '+reason)
from dataclasses import replace
from native_opening import OpeningConfig,find_routes,route_text,AREA_TYPES
from account_settings_copy import read_profile_runtime
from labyrinth_route_return import linked_route_block
cfg=OpeningConfig.from_settings(r['settings'])
nodes=r['progress']['mapList']
s=provider.read()
byid={n['block_id']:n for n in nodes}
exact=nonexact=seen_ends=verified_edges=0
def suffix(i):
 node=byid[i]
 children=[j for j in node['next_block_id_list'] if byid[j]['area']==node['area']]
 if not children:yield []
 for c in children:
  for tail in suffix(c):yield [c]+tail
def deviation(i):
 n=byid[i]
 a,c=n['area'],n['column']
 return n['block_type'] not in ((6,7) if (a,c)==(2,4) else (AREA_TYPES[a][c-1],))
for n in nodes:
 block,area,col=n['block_id'],n['area'],n['column']
 sr=replace(s,area=area,column=col,row=n['row'],current_block_id=block)
 routes=find_routes(nodes,cfg,current_block_id=block)
 assert routes and routes[area][col-1]['block_id']==block
 text=route_text(routes,nodes); steps=parse_route_plan(text)[area]
 assert not App._route_needs_replan(sr,steps)
 path=[v['block_id'] for v in routes[area][col:]]
 options=list(suffix(block))
 assert path in options
 m=min(sum(map(deviation,o)) for o in options)
 assert sum(map(deviation,path))==m,(block,path,m)
 if m==0:exact+=1
 else:nonexact+=1
 if path:
  linked=linked_route_block(sr,col+1,App._normalize_route_direction(steps[col]['direction']))
  assert linked and linked.block_id==path[0]
  verified_edges+=1
 else: seen_ends+=1
 if block==20402:assert path==[20503,20602,20701]
assert (exact+nonexact,verified_edges,seen_ends)==(78,73,5)
assert read_profile_runtime(cfgpath.parent,profile)['route_plan']['text']==r['picked']['routeText']
check.append('managed profile saved; all 78 anchors verified by independent enumeration')
print(exact,nonexact,verified_edges,seen_ends)
if frozen:
 assert {'liming_maze_assistant','native_opening','labyrinth_handoff'}.issubset(set(modules.loaded)),modules.loaded[:3]
record=dict(frozen=frozen,exhaustive=dict(exact_remaining=exact,minimum_deviation=nonexact,next_checked=verified_edges,ends=seen_ends),run=39838,current=20402,following=[20503,20602,20701],nodes=len(r['progress']['mapList']),matched_original_all_areas=True,checks=check,method="Isolated local replay. Freshness timestamps rebased, account replaced. Screens and clicks simulated.")
Path('build/V5.1.7-route-replay'+('-frozen' if frozen else '')+'.json').write_text(json.dumps(record,indent=2),encoding='utf8')
print('OK',record)
