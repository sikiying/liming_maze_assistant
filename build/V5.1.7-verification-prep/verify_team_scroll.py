"""Replay a local, anonymized run in an isolated user directory. No emulator or network."""
import os,sys,json
from pathlib import Path
root=Path(__file__).resolve().parents[2]
os.chdir(root)
sys.path.insert(0,str(root))
sys.dont_write_bytecode=True
def load(p):return json.loads(Path(p).read_text(encoding="utf-8-sig"))
import tempfile,shutil,subprocess,atexit
temp=tempfile.TemporaryDirectory(dir='build',prefix='test-team-517-')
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
from tests.test_team_test_real_fixtures import TeamTestRealFixtureTests,normalize_frame,cv_imread_unicode
from liming_maze_assistant import normalize_name,App,DecisionEngine
from team_grid_plan import predict_team_grid
from team_grid_view import grid_sort
from boss_edge_portrait import boss_edge_hint
from unittest.mock import Mock,patch
from types import MethodType,SimpleNamespace
import time
fixture=load('.build_tmp/v516-qa/replay.json')
roster=dict(ownedUnits=fixture['units'],complete=True,enterId=42,runToken='simulation',observedAt=time.time())
TeamTestRealFixtureTests.setUpClass()
case=TeamTestRealFixtureTests()
case.setUp()
eng=case.engine
eng.current_api_team_roster=roster
quest=123
eng._api_progress_snapshot=lambda:dict(enterId=42,blockId=50801,questId=quest)
eng._api_battle_quest_snapshot=lambda:dict(kind='boss',questId=quest)
configs=eng._role_configs_by_id()
ids={normalize_name(v['name']):uid for uid,v in configs.items() if uid>100000}
parties=[[configs[ids[normalize_name(n)]]['name'] for n in group] for group in fixture['parties']]
eng._lanly_team_plan=lambda:dict(action='team',groups=parties)
grid=predict_team_grid(roster['ownedUnits'])
targets=tuple(map(normalize_name,parties[0]))
from liming_maze_assistant import USER_DIR
assert Path(USER_DIR).is_relative_to(home)
reports=[]
stalls=Path.home()/'Documents/LmjAutoManage/logs/stalls'
screens=sorted(file for file in stalls.glob('*/stall_20261223_10*.png') if file.stem[15:21] in ('103433','103640','104933'))
assert len(screens)==3, screens
for file in screens:
 if '无进展' not in load(file.with_suffix('.json'))['reason']:continue
 frame=normalize_frame(cv_imread_unicode(str(file)))
 assert not eng.detect_limimg_main_screen(frame)[0], file.name
 eng._team_grid_disabled=None
 r=eng.analyze_api_team_setup(frame)
 r.update(team_frame_stable=True,boss_active_team_confirmed=App._detect_boss_active_team(frame),team_multi_boss_team=1)
 metrics=eng._team_scrollbar_metrics(frame,boss_mode=True)
 selected=set(map(normalize_name,r['team_selected_names']))
 missing=[n for n in targets if n not in selected]
 hint=boss_edge_hint(frame,eng,r,missing,normalize=normalize_name,disabled=set(),metrics=metrics)
 print(file.stem[15:21],metrics['ratio'],r.get('boss_active_team_confirmed'),r['team_visible_targets'],hint)
 from threading import Event
 app=SimpleNamespace(engine=eng,cfg=eng.cfg,log=Mock(),stop_event=Event(),_auto_team_boss_layout=True,
       _auto_team_multi_boss_mode=True,_auto_team_multi_boss_active_team=1,
       _auto_team_boss_preclear_all_completed=True,_auto_team_confirmed_slot_count=2,
       _auto_team_committed_names=selected.copy(),_auto_team_selected_names=selected.copy(),
       _auto_team_pending_name='',_auto_ready=lambda:True,_auto_team_api_scroll_page=Mock(return_value=True),
       _reset_team_frame_stability=Mock(),_auto_tap_base=Mock(return_value=True))
 assert hint and len(hint.split('、'))==3
 assert r['team_api_visible_rows'][0]['count']==7
 assert all(r['team_api_planned_rows'][n]==5 for n in missing)
 grid_active=bool(r['team_grid'])
 def act(f,src):
  return App._auto_team_api_selection_step(app,'fixture',f,src,targets,True)
 used,reason=act(frame,r)
 print('first',used,reason,app._auto_team_api_scroll_page.call_args.kwargs)
 assert '回拉' in reason and app._auto_team_api_scroll_page.call_count==1
 app._auto_tap_base.assert_not_called()
 # Simulate a stable frame after the small upward reveal, with whole portrait identities.
 batch=[dict(name=n,center=(round(95+(grid[ids[n]][0][1]-1)*91.7),222)) for n in missing]
 new=dict(r,team_visible_targets=batch,team_api_visible_rows=[dict(top=179,bottom=265,count=8,complete=True,columns=tuple(range(1,9)))])
 with patch.object(DecisionEngine,'_team_scrollbar_metrics',return_value=dict(metrics,ratio=.89,at_bottom=False,thumb_y=metrics['thumb_y']-10)):
  app._auto_tap_base.assert_not_called()
  assert grid_active
  for stable,reused in [(False,False),(True,True),(True,False)]:
   act(frame.copy(),dict(new,team_frame_stable=stable,reused=reused))
   app._auto_tap_base.assert_not_called()
  act(frame.copy(),dict(new,team_frame_stable=False)) # any interruption resets the count
  act(frame.copy(),dict(new))
  app._auto_tap_base.assert_not_called()
  used,msg=act(frame.copy(),dict(new))
  print('batch',msg)
  assert app._auto_tap_base.call_count==3
  assert sorted(call.args[2] for call in app._auto_tap_base.call_args_list)==sorted(b['center'][0] for b in batch)
  assert all(call.args[3]==222 for call in app._auto_tap_base.call_args_list)
  act(frame.copy(),dict(new,team_selected_names=targets,team_selected_slot_count=5,team_visible_targets=[]))
  assert app._auto_team_committed_names==set(targets) and app._auto_team_api_scroll_page.call_count==1
 print('verified',len(app._auto_team_committed_names))
 reports.append(dict(when=file.stem[6:21],tab=r['boss_active_team_confirmed'],selected=len(selected),
  missing=len(missing),hints=len(hint.split('、')),drag=app._auto_team_api_scroll_page.call_args.kwargs,
  grid_present=grid_active,taps=app._auto_tap_base.call_count,final=len(app._auto_team_committed_names)))
from boss_edge_portrait import _visible_face,_face,role_unit_id
from collections import defaultdict
eng._ensure_fast_role_index()
icons=defaultdict(list)
for role,_,f in eng.fast_role_meta:
 uid = role_unit_id(role)
 if uid not in configs: continue
 st=Path(f).stat()
 v=_face(f,st.st_mtime_ns,st.st_size)
 if v is not None: icons[uid].append(v)
print(len(icons),len(eng.fast_role_meta))
samples=[]
for stem in ('20261222_180611','20261223_033047','20261223_065343'):
 file=next(stalls.glob('*/stall_'+stem+'_*.png'))
 d=load(file.with_suffix('.json')); frame=normalize_frame(cv_imread_unicode(str(file)))
 assert not eng.detect_limimg_main_screen(frame)[0], file.name
 metrics=eng._team_scrollbar_metrics(frame,boss_mode=True)
 rows,pitch=eng._team_api_portrait_rows(frame,boss_mode=True)
 missing=d['reason'].split('仍缺：')[-1].split('、')
 y=round((rows[0]['top']+rows[0]['bottom'])/2)-96 if rows else 178

 found=[_visible_face(frame,y,icons,ids[normalize_name(n)]) for n in missing]
 samples.append(dict(when=stem,considered=len(icons),visible_full_rows=len(rows),matches=sum(x is not None for x in found)))
assert [s['matches'] for s in samples]==[0,0,4],samples
if frozen:
 assert {'liming_maze_assistant','team_scroll_coverage','boss_edge_portrait'}.issubset(set(modules.loaded))
record=dict(version='5.1.7',ok=True,frozen=frozen,real_input=False,real_game_login=False,
 evidence='3 original stall captures with saved formation and API units. Post-scroll complete target observations and device input simulated. 3 earlier photos checked against full portrait catalog.',cases=reports,earlier=samples)
Path('build/V5.1.7-team-replay'+('-frozen' if frozen else '')+'.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
print('ok',reports,samples)
