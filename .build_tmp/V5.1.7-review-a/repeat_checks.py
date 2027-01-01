import json, pathlib, hashlib, datetime, subprocess, os, time, re
from pathlib import Path
def read(p):return Path(p).read_text(encoding="utf-8-sig")
def load(p):return json.loads(read(p))
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def now():return datetime.datetime.now().astimezone().isoformat(timespec="seconds")
def put(p,obj):Path(p).write_text(json.dumps(obj, ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
prev=Path('build/V5.1.6-upstream-review.json')
old=load('.build_tmp/V5.1.6-review-a.json')
work=Path('.build_tmp/V5.1.7-review-a')
evidence=work/'official'
assert work.is_dir()
import sys
sys.path.insert(0,str(Path.cwd()))
import unittest, tempfile, shutil, sys
from unittest.mock import Mock
def verify_manifest():
 p=Path('database/download_latest_db.bat')
 scope={'__file__':str(p.resolve()),'__name__':'check_cn_release'}
 code=p.read_bytes().split(b'\n:PYTHON',1)[1].lstrip(b'\r\n')
 exec(compile(code,str(p),'exec'),scope)
 ver='202612111851'
 host='a-prod-patch-gzlj.bilibiligame.net/client_ob_100'
 md5='a'*32
 short='b'*16
 for fields,expected,key in [([md5,short],md5,short),([md5],md5,md5),([short],None,short)]:
  scope['get_json']=Mock(side_effect=[{'data':{'server':['l3-prod-all-gs-gzlj.bilibiligame.net']}},{'data_headers':{'result_code':1},'data':{'manifest_ver':ver,'resource':[host]}},{'status':0,'data':{'truthVersion':ver}}])
  scope['get_bytes']=Mock(return_value=(','.join(['a/masterdata_master.unity3d',*fields,'46778'])+'\n').encode())
  out=scope['cn_release']()
  assert out==(ver,'https://'+host+'/pool/AssetBundles/Android/'+key[:2]+'/'+key,'https://'+host+'/Manifest/AssetBundles/Android/'+ver+'/manifest/masterdata_assetmanifest',46778,expected,ver),out
 print('3/3 manifest format fixtures OK',flush=True)
verify_manifest()
with tempfile.TemporaryDirectory(dir=work.resolve()) as tmp:
 home=Path(tmp)
 os.environ.update(LIMING_MAZE_USER_DATA_DIR=str(home/'userdata'),LIMING_MAZE_LEGACY_HOME=str(home/'empty'),TCL_LIBRARY=str(Path('.build_tcl/tcl8.6').resolve()),TK_LIBRARY=str(Path('.build_tcl/tk8.6').resolve()))
 shutil.copytree('dist/V5.1.6/config',home/'userdata/config')
 validate=old['validation']
 validate['test_modules']=list(dict.fromkeys(validate['test_modules']+[
    'test_battle_start_517','test_login_session_516','test_opening_backend','test_route_map_api.RouteMapApiTests','test_route_return.RouteReturnTests',
    'test_route_return_points.RouteReturnPointTests','test_route_speed_38.RouteBackRetryTests',
    'test_route_worker_ownership.RouteWorkerOwnershipTests','test_route_worker_start_failure.RouteWorkerStartFailureTests',
    'test_battle_detail_handoff.BattleDetailHandoffTests']))
 for f in ['native_credentials.py','native_opening_page.py','native_game_session.py','labyrinth_progress.py','labyrinth_route_return.py','labyrinth_handoff.py','labyrinth_protocol.py','labyrinth_mitm_addon.py']:
  validate['test_file_sha256'][f]=''
 validate['notes']='临时目录验证 B 服授权绑定与失效、查票、手动验证、登录与 SDK、开局与交接、管理器验证、主页导航、路线 API 位置判断、返回点位及后台路线任务归属。离线模拟与截图测试，不连接游戏设备。'
 for name in validate['test_modules']:
  validate['test_file_sha256']['tests/'+name.split('.')[0]+'.py']=''

 before={p:sha(p) for p in validate['test_file_sha256']}
 sys.path.insert(0,str(Path('tests').resolve()))
 modules=validate['test_modules']
 suite=unittest.defaultTestLoader.loadTestsFromNames(['tests.'+m for m in modules])
 def ids(suite):
  for t in suite:
   if isinstance(t,unittest.TestSuite): yield from ids(t)
   else: yield t.id()
 case_ids=list(ids(suite))
 assert len(case_ids)==len(set(case_ids)), 'duplicate tests: '+str([i for i in case_ids if case_ids.count(i)>1][:10])
 validate['unique_test_cases']=len(set(case_ids))
 st=time.perf_counter()
 with (work/'tests.txt').open('w',encoding='utf-8') as log:
  result=unittest.TextTestRunner(stream=log,verbosity=2).run(suite)
 validate.update(checked_at=now(),seconds=round(time.perf_counter()-st,3),run=result.testsRun,passed=result.testsRun-len(result.failures)-len(result.errors)-len(result.skipped),failed=len(result.failures),errors=len(result.errors),skipped=len(result.skipped),test_file_sha256=before)
 assert result.wasSuccessful() and not result.skipped,read(work/'tests.txt')[-1400:]
 put(work/'tests.json',validate)
 print('Ran',validate['passed'],'verified tests in',validate['seconds'],'seconds')

import ast, xml.etree.ElementTree as ET
git_info={r['repository']:r for r in load('.build_tmp/V5.1.7-git-a.json')}
urls={r['name']:r for r in load(evidence/'urls.json')}
assert len(urls)==11 and all(u['status']==(403 if k.endswith('-api') else 200) for k,u in urls.items())
local=load(prev)
local_rows={r['repository']:r for r in local['sources']}
out={'version':'5.1.7','previous_review':prev.as_posix(),'previous_review_sha256':sha(prev),'network':'已通过 GitHub 核对远端及默认分支。三个工作区均干净且跟踪正确，实际执行 git pull --ff-only 并验证参考基线到当前分支的祖先关系。本次 GitHub REST API 返回 403 限流，改由官方发布页、Atom 和两个已有发布的资产页共 8 项核对，均返回 HTTP 200。仅将上次的 REST 结果用作比对基线。两个有发布的项目本次 Atom 内容与 V5.1.6 逐字节一致。','sources':[],'validation':load(work/'tests.json'),'checked_at':now()}
for row in old['sources']:
 repo=row['repository']
 prior=local_rows[repo]
 g=git_info[repo+'.git'];p=Path(g['directory']);name=p.name
 def git(*args):return subprocess.check_output(['git','-C',str(p),*args])
 def textgit(*args):return git(*args).decode('utf-8-sig').strip()
 head=textgit('rev-parse','HEAD')
 assert not textgit('status','--porcelain=v1')
 assert g['previous_review']==prior['head']
 assert g['exitCode']==0 and g['method']=='pull --ff-only' and g['clean'] and g['tip']==g['remote_head']==head==g['after']==g['before']==prior['head']==row['head']
 base=row['local_reference']
 assert textgit('cat-file','-t',base)=='commit'
 assert textgit('rev-list','--count',prior['head']+'..HEAD')=='0'
 git('merge-base','--is-ancestor',base,head)
 row['reference_commit_count']=int(textgit('rev-list','--count',base+'..HEAD'))
 assert not textgit('diff','--name-status',prior['head'],'HEAD','--',*row['reference_files_checked'])
 assert textgit('log','-1','--pretty=format:%cI %s')==row['head_timestamp']+' '+row['head_message']
 row.update(checked_at=now(),git=g,previous_reviewed_head=prior['head'],compare_url=repo+'/compare/'+prior['head']+'...'+head,reference_comparison='复核本地专项参考提交至当前 HEAD 的变动及 V5.1.6 后的相关差异，当前提交与 V5.1.6 一致。')
 row['reference_diff_files']=textgit('diff','--name-status',base,head,'--',*row['reference_files_checked']).splitlines()
 row['reference_blob_ids']={f:textgit('rev-parse','HEAD:'+f) for f in row['reference_files_checked']}
 assert row['reference_blob_ids']==prior['reference_blob_ids']
 assert row['reference_diff_files']==prior['reference_diff_files']
 for kind,key in [('api','release_api_attempt'),('releases','release_page'),('atom','release_atom')]:
  assert urls[name+'-'+kind]['url']==row[key]
 api=load(Path('.build_tmp/V5.1.6-review-a/official')/(name+'-api.txt'))
 html=read(evidence/(name+'-releases.txt'))
 tags=[r['tag_name'] for r in api]
 htmltags=list(dict.fromkeys(re.findall(r'href="/[^"]+/releases/tag/([^"]+)"',html)))
 atom=ET.fromstring(read(evidence/(name+'-atom.txt')))
 atomtags=[entry.find('{*}link').attrib['href'].split('/')[-1] for entry in atom.findall('{*}entry')]
 assert tags==htmltags[:len(tags)]==atomtags[:len(tags)]==row['release_tags_seen'],(tags,htmltags,atomtags)
 row.update(api_checked_at=urls[name+'-api']['time'],html_checked_at=urls[name+'-releases']['time'],atom_checked_at=urls[name+'-atom']['time'],api_status='HTTP 403 rate limit exceeded',api_and_html_match=None,previous_api_html_match=True,api_error=urls[name+'-api']['error'],html_and_atom_match=True,atom_entries_seen=len(atomtags))
 row['release_evidence']='本次 REST 限流。官方发布页标签、Atom 内容及附件 SHA256 与上次相同，说明正文沿用 V5.1.6 的 REST 快照。' if tags else '本次 REST 限流，官方发布页和 Atom 未列出 Release。'
 row['release_atom_sha256']=sha(evidence/(name+'-atom.txt'))
 if tags:
  assert row['release_atom_sha256']==prior['release_atom_sha256']
  assert sha(Path('.build_tmp/V5.1.6-review-a/official')/(name+'-atom.txt'))==row['release_atom_sha256']
  release=api[0]
  assert atom.findall('{*}entry')[0].find('{*}updated').text==release['updated_at']
  assert {k:release[k] for k in row['release']}==prior['release']
  assert release['updated_at']==prior['release_summary_updated_at']
  assert urls[name+'-assets']['url']==row['release_asset_page']
  row['release_asset_checked_at']=urls[name+'-assets']['time']
  assets=read(evidence/(name+'-assets.txt'))
  assert [{k:a[k] for k in ('name','browser_download_url','digest')} for a in release['assets']]==prior['release_assets']
  assert all(a['digest'] in assets and a['name'] in assets for a in release['assets'])
  assert set(re.findall(r'sha256:[0-9a-f]{64}',assets))=={a['digest'] for a in release['assets']}
  row['release_asset_sha256_matches_previous']=True
  row['release_notes_sha256']=hashlib.sha256(release['body'].encode('utf-8')).hexdigest()
  assert row['release_notes_sha256']==prior['release_notes_sha256']
 else:
  assert not htmltags and not atomtags and 'releases here' in html and not row['release']
 if name=='autopcr':
  def models(rev,f):
   tree=ast.parse(git('show',rev+':'+f).decode('utf-8-sig'))
   return {c.name:ast.dump(c) for c in tree.body if isinstance(c,ast.ClassDef) and 'Labyrinth' in c.name}
  for f,n in row['labyrinth_classes_checked'].items():
   m=models('HEAD',f)
   assert len(m)==n and m==models(base,f)
  assert hashlib.sha256(git('show','HEAD:data/rainbow.json')).hexdigest()==row['schema_map_sha256']
  assert git('show',base+':data/rainbow.json')==git('show','HEAD:data/rainbow.json')
  assert row['schema_map_sha256'] in read('database/download_latest_db.bat')
  assert base in read('labyrinth_guilds.py') and str(row['database_version']) in read('labyrinth_guilds.py')
  row['local_change_note']='本轮增加开战点击限制和编队页识别保护。游戏登录与迷宫接口未变，不更换主数据库和外部登录组件。'
  row['local_compatibility_files']=['liming_maze_assistant.py','native_opening.py','labyrinth_guilds.py','labyrinth_progress.py','labyrinth_handoff.py','labyrinth_route_return.py','labyrinth_protocol.py']
  for f in row['local_compatibility_files']:
   if f not in row['local_modules']: row['local_modules'].append(f)
  route_file='autopcr/module/modules/labyrinth.py'
  assert not textgit('diff','--name-status',base,head,'--',route_file)
  route_src=textgit('show',head+':'+route_file)
  assert all(term in route_src for term in ['_find_area_route','_find_routes','enter.map_list','labyrinth_top','labyrinth_enter'])
  row['route_review']=dict(file=route_file,blob=textgit('rev-parse',head+':'+route_file),link=repo+'/blob/'+head+'/'+route_file,
    conclusion='路线搜索、地图列表读取、top 与 enter 调用自上一轮无变化。d3609f5 仅作历史交叉对照，未作为整套库或路线逻辑的采用版本。底层 79 个迷宫模型与主库映射未变，保留本地逻辑。')
 elif name=='idv-login':
  assert base in read('NATIVE_HUAWEI_LOGIN_VALIDATION.txt')
  row['history_note']='V5.1.0 核查已补齐浅克隆历史，本地参考提交至当前 HEAD 为 197 条提交。相关文件共变动两次，均早于 V5.1.6 核查。'
  assert row['verified_blob']==textgit('rev-parse','HEAD:'+row['reference_file'])
  row['api_delta_note']='本次 REST 限流，官方发布页、Atom 和附件摘要复核通过。'
 else:
  assert base in read('THIRD_PARTY_NOTICES_NATIVE.txt') and head in read('THIRD_PARTY_NOTICES_NATIVE.txt')
  assert row['secondary_reference'].endswith(head)
  for module in ('native_credentials.py','multi_instance.py','local_account_dialog.py'):
   if module not in row['local_modules']:
    row['local_modules'].append(module)
  row['local_tracking_note']='本地账号及登录模块由本项目维护，路线和交接以本地会话和地图归属为准。'
  folder='android/app/src/main/java/com/landosol/toolbox/labyrinth/'
  assets='android/app/src/main/assets/resource-packs/cn-bilibili/vision/'
  files=[folder+f for f in ('LabyrinthEntryActionPlanner.kt','vision/LabyrinthEntryClassifier.kt','vision/AndroidLabyrinthEntryFrameProcessor.kt','vision/LabyrinthEntryFrameProcessor.kt')]+[assets+'entry_announcement_'+k+'.bmp' for k in ('header','close')]
  assert not textgit('diff','--name-status',prior['head'],'HEAD','--',*files)
  assert not textgit('diff','--name-status',base,head,'--',files[0],files[1],*files[4:])
  diff=textgit('diff','--unified=0',base,head,'--',*files[2:4])
  assert not re.search(r'ANNOUNCEMENT|entry_announcement|公告',diff)
  contents=textgit('show',head+':'+files[1])
  assert 'EntryAnchorId.ANNOUNCEMENT_HEADER' in contents and 'EntryAnchorId.ANNOUNCEMENT_CLOSE' in contents
  assert 'CLOSE_ANNOUNCEMENT' in textgit('show',head+':'+files[0])
  row['notice_review']=dict(blob_ids={f:textgit('rev-parse',head+':'+f) for f in files},
      links=[repo+'/blob/'+head+'/'+f for f in files],
      conclusion='核对主页公告分类、入口执行、帧处理及公告两处锚点。相对 63c42a5 的历史帧处理器变动未涉及公告，分类器、执行器及两个锚点文件无变化。该提交只作为渠道相关范围的历史对照。V5.1.6 以来无任何新提交。上游使用标题和关闭控件识别。保留本地实现，未移植代码或图片。')
  prefix='android/app/src/main/java/com/landosol/toolbox/'
  route_files=[prefix+f+'.kt' for f in ('labyrinth/RouteSearch','labyrinth/node/NodePositionMapper',
   'labyrinth/node/NodeTopologyMapper','labyrinth/node/LabyrinthNodeSession','labyrinth/LabyrinthNodeEntryRecovery',
   'protocol/labyrinth/LabyrinthContracts','protocol/labyrinth/BilibiliLabyrinthApi',
   'automation/session/GameSessionResetBackend','automation/session/GameSessionResetPlanner',
   'automation/session/GameSessionResetWorkflow')]
  assert not textgit('diff','--name-status',prior['head'],head,'--',*route_files)
  assert not textgit('diff','--name-status',base,head,'--',*route_files[:-1])
  assert textgit('diff','--name-only',base,head,'--',*route_files)==route_files[-1]
  api_text=textgit('show',head+':'+route_files[6])
  assert all(term in api_text for term in ('labyrinth/top','labyrinth/enter','labyrinth/resume','map_list','enter_id'))
  row['route_review']=dict(blob_ids={f:textgit('rev-parse',head+':'+f) for f in route_files},
    links=[repo+'/blob/'+head+'/'+f for f in route_files],
    conclusion='路线、节点位置与拓扑、接口和会话恢复十个文件自 V5.1.6 核查后无变化。额外以渠道参考 63c42a5 对照，仅 GameSessionResetWorkflow.kt 有历史变化，覆盖重启、无画面和渠道提示。交接专项参考 b809b19 与当前相同。无需同步。')
  for f in ['liming_maze_assistant.py','labyrinth_progress.py','labyrinth_route_return.py','native_credentials.py','native_opening_page.py','native_game_session.py']:
   if f not in row['local_modules']: row['local_modules'].append(f)
 row['assessment']=row['assessment'].replace('V5.1.5','V5.1.6')
 row['local_module_sha256']={f:sha(f) for f in row['local_modules']}
 row['local_hash_changes_since_previous']=[f for f,h in row['local_module_sha256'].items() if f in prior['local_module_sha256'] and prior['local_module_sha256'][f]!=h]
 row['local_hash_newly_tracked']=[f for f in row['local_modules'] if f not in prior['local_module_sha256']]
 print(name,head[:9],len(row['reference_blob_ids']),tags[:1],row['local_hash_changes_since_previous'])
 out['sources'].append(row)
assert len(out['sources'])==3
put('.build_tmp/V5.1.7-review-a.json',out)
print(now(),out['validation']['passed'])

