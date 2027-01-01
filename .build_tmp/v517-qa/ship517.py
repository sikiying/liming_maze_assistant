"""Run V5.1.7 team scrolling, startup authorization, route handoff, startup notices, home navigation, previous regressions and the Lanly CPU probe."""
from pathlib import Path
import subprocess,sys,re,tempfile,os,json
root=Path(__file__).resolve().parents[2]
os.chdir(root)
sys.dont_write_bytecode=True
sys.path[:0]=[str(root/'build/V5.1.7-verification-prep'),str(root)]
from archive_full import verify_lanly,probe_lanly_cpu
names=set()
for name in ['frozen-assistant-tests','source-tests-release']:
 names.update(re.findall(r'\((?:tests\.)?(test_\w+)\.',Path(f'build/V5.1.6-{name}.txt').read_text('utf-8-sig')))
names.update(p.stem for p in Path('tests').glob('test_*.py') if any(k in p.stem for k in ('team','boss','stall','grid','_battle_roles','verified','retain','portrait','formation','receipt_502')))
names.update(['test_lanly_planner','test_lanly_team_decision','test_lanly_disabled_roles','test_multi_instance_lanly_isolation'])
names.update(['test_selected_identity_recheck','test_result_duration','test_result_duration_ui','test_result_duration_logs','test_labyrinth_handoff','test_labyrinth_proxy_binary','test_labyrinth_score','test_battle_retreat_flow','test_results_43','test_settlement_history'])
import shutil,concurrent.futures
names.update(p.stem for p in Path('tests').glob('test_*504.py'))
names.update(['test_first_sort_41','test_team_portrait_toggle_ui','test_api_unknown_motion_recovery','test_navigation_stalls'])
names.update('test_mumu_capture_recovery test_mumu_binding_authority test_monitor_device_offline test_force_mumu_ipc_505 test_lanly_gpu_toggle test_manager_gpu_toggle test_multi_instance_runtime test_lanly_shared_gpu test_async_shutdown test_monitor_startup test_startup_transport_recovery'.split())
names.update(['test_managed_verification','test_native_opening','test_opening_auto_reconcile.OpeningAutoReconcileTests'])
names.discard('test_opening_auto_reconcile')
names.update(['test_restart_verification_507','test_idle_managed_start','test_manager_lifecycle_hangs','test_manager_proxy_clear_ui'])
names.update(['test_native_scan_input_guard', 'test_preclear_speed_40', 'test_team_role_detail_508'])
names.update(['test_lanly_runtime','test_lanly_liveness','test_lanly_settings','test_battle_records'])
names.update(['test_desktop_entry_510', 'test_mumu_prebind_511', 'test_team_npc_source_512',
              'test_team_conflict_511', 'test_boss_edge_portrait_504', 'test_team_portrait_check_504'])
names.update(['test_account_edit_513','test_account_settings_copy','test_idle_managed_start'])
notice_suites={'test_startup_notice_41','test_home_navigation','test_4399_startup_consent'}
names.update(notice_suites)
names.add('test_route_handoff_515')
names.update('test_route_worker_ownership test_route_worker_start_failure test_unstarted_opening test_route_return test_route_map_api test_labyrinth_score'.split())
names.update(['test_team_scroll_516','test_login_session_516','test_opening_backend'])
names.add('test_battle_start_517')
names=sorted(names)
names.remove('test_manager_gpu_toggle')
groups=[['test_manager_gpu_toggle']]+[names[i::2] for i in range(2)]
print('modules',len(names)+1,flush=True)
resources=verify_lanly()
with tempfile.TemporaryDirectory(dir='build',prefix='isolated-517-cpu-') as scratch:
 cpu=probe_lanly_cpu(root,Path(scratch).resolve())
 print(json.dumps(dict(lanly=resources['version'],verified_files=len(resources['sha256']),
                       cpu=cpu),ensure_ascii=False),flush=True)
def run(row):
 i,g=row
 with tempfile.TemporaryDirectory(dir='build',prefix='isolated-517-tests-') as d:
  home=Path(d).resolve()
  shutil.copytree('dist/V5.1.6/config',home/'userdata/config')
  env=dict(os.environ,LIMING_MAZE_USER_DATA_DIR=str(home/'userdata'),LIMING_MAZE_LEGACY_HOME=str(home/'empty'),
           TCL_LIBRARY=str(root/'.build_tcl/tcl8.6'),TK_LIBRARY=str(root/'.build_tcl/tk8.6'),
           LIMING_LANLY_REAL_ISOLATION='1',LIMING_LANLY_REAL_HTTP='1',PYTHONDONTWRITEBYTECODE='1')
  f=Path('build/V5.1.7-release-suite-'+str(i)+'.txt')
  with f.open('w',encoding='utf-8') as stream:
   rc=subprocess.call([sys.executable,'-B','-X','utf8','-m','unittest','-v']+['tests.'+s for s in g],env=env,stdout=stream,stderr=subprocess.STDOUT)
  output=f.read_text('utf-8-sig')
  print(i,rc,output[-360:],flush=True)
  return output,rc
results=[run((0,groups[0]))]
with concurrent.futures.ThreadPoolExecutor(2) as pool: results.extend(pool.map(run,enumerate(groups[1:],1)))
if any(rc!=0 or not output.rstrip().endswith('OK') for output,rc in results):raise SystemExit(1)
total=sum(int(re.search(r'Ran (\d+) tests in',s)[1]) for s,_ in results)
joined='\n'.join(s[:s.rfind('Ran ')] for s,rc in results)
checks=re.findall(r'^test_[^\n]+ \(tests\.test_\w+\..+?\) \.\.\.',joined,re.M)
print(len(checks),len(set(checks)),total)
if len(set(checks))!=len(checks) or len(checks)!=total:
 raise RuntimeError('Missing or duplicate test results')
for required in sorted(notice_suites | {'test_battle_start_517','test_account_edit_513', 'test_route_handoff_515','test_login_session_516','test_team_scroll_516'}):
 if not any('(tests.'+required+'.' in row for row in checks):
  raise RuntimeError('Missing test suite: '+required)
assert sum('(tests.test_battle_start_517.' in row for row in checks)==11
Path('build/V5.1.7-source-tests-release.txt').write_text(joined+f'\nRan {total} tests in 3 isolated groups\n\nOK\n',encoding='utf-8')
