"""Replay a local, anonymized run in an isolated user directory. No emulator or network."""
import os,sys,json
from pathlib import Path
root=Path(__file__).resolve().parents[2]
os.chdir(root)
sys.path.insert(0,str(root))
sys.dont_write_bytecode=True
def load(p):return json.loads(Path(p).read_text(encoding="utf-8-sig"))
import tempfile,shutil,subprocess,atexit
temp=tempfile.TemporaryDirectory(dir='build',prefix='test-stall-517-')
atexit.register(temp.cleanup)
home=Path(temp.name).resolve()
shutil.copytree('dist/V5.1.6/config', home/'userdata/config')
os.environ.update(LIMING_MAZE_USER_DATA_DIR=str(home/'userdata'),LIMING_MAZE_LEGACY_HOME=str(home/'empty'),PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1',TCL_LIBRARY=str(Path('.build_tcl/tcl8.6').resolve()),TK_LIBRARY=str(Path('.build_tcl/tk8.6').resolve()))
legacy='--legacy' in sys.argv
frozen='--source' not in sys.argv
if frozen:
 sys.path.insert(0,'build/V5.1.6-verification-prep' if legacy else 'build/V5.1.7-verification-prep')
 from verify_results import ClientModules
 modules=ClientModules(manager=False)
 sys.meta_path.insert(0,modules)

from tests.test_battle_start_517 import App, BattleStartTests
from app_update import APP_VERSION
assert APP_VERSION==('5.1.6' if legacy else '5.1.7')
BattleStartTests.setUpClass()
def run(mode):
 case=BattleStartTests()
 try:
  case.setUp()
  app=case.app
  serial=case.trace.serial
  frame=case.frame
  taps=[]
  restarts=[]
  phase=[]
  app._auto_tap_base.side_effect=lambda *a: taps.append(now) is None
  case.trace.restart.side_effect=lambda *a: restarts.append(now) is None
  if mode=='manual':
   app.cfg.data['monitor']['auto_login_enabled']=False
  elif mode=='foreground_unavailable':
   case.trace.record.return_value=None
  # 55 seconds in half-second increments, 2.5 s pre-lock, stable editor after equipment.
  for j in range(110):
   now=j/2
   case.trace.clock.return_value=100+now
   state='battle_running' if mode=='delayed_start' and now>=17 else 'team_setup'
   row=case.sim.ready(state,team_frame_stable=True)
   if state=='battle_running':
    row['battle_buttons_confirmed']=True
   from unittest.mock import patch
   with patch.object(App,'_auto_battle_enable_controls',return_value=None):
    act=case.sim.control(frame,row)
   App._recover_stalled_navigation(app,serial,row,act,frame)
   if row.get('needs_attention'):phase.append(now)
  obj=dict(mode=mode,clicks=len(taps),first=taps[0],last=taps[-1],restart_times=restarts,records=case.trace.record.call_count,attention=bool(phase))
  print(obj,flush=True)
  if legacy:
   assert len(taps)>10 and not restarts
  else:
   assert len(taps)==3
   if mode=='standard':
    assert len(restarts)==1 and restarts[0]-taps[-1]>=12
   else:
    assert not restarts
   if mode in ('manual','foreground_unavailable'): assert phase
   if mode=='delayed_start':assert not phase and not case.trace.record.called
  return obj
 finally:
  case.doCleanups()
cases=[run(mode) for mode in (['standard'] if legacy else ['standard','manual','foreground_unavailable','delayed_start'])]
if frozen:assert 'liming_maze_assistant' in modules.loaded
rep=dict(version=APP_VERSION,ok=True,frozen=frozen,seconds=55,real_input=False,real_network=False,cases=cases)
suffix='-baseline' if legacy else '-frozen' if frozen else ''
Path('build/V5.1.7-battle-cycle'+suffix+'.json').write_text(json.dumps(rep,ensure_ascii=False,indent=2),encoding='utf8')
