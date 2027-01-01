"""Check only the three official GitHub projects assigned to review A."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import json
import re
import subprocess
import sys
import time
from urllib.request import Request, urlopen

work = Path('.build_tmp/V5.1.7-review-a/official')
previous = json.loads(Path('build/V5.1.6-upstream-review.json').read_text('utf-8-sig'))
assert previous['version'] == '5.1.6'
prior = {row['repository']: row for row in previous['sources']}
projects = ['cc004/autopcr', 'KKeygen/idv-login', 'wbero/limingjie-assistant']

def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')

def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', 'utf-8')

def git_check(project):
    repo = 'https://github.com/' + project
    relative = '.build_tmp/upstream-git/' + project.split('/')[-1]
    directory = Path(relative)
    assert directory.resolve().parent == Path('.build_tmp/upstream-git').resolve()
    def git(*args):
        return subprocess.check_output(['git', '-C', relative, *args], timeout=90).decode('utf-8-sig').strip()
    remote = git('remote','get-url','origin')
    assert remote == repo + '.git'
    branch = git('branch','--show-current')
    tracking = git('rev-parse','--abbrev-ref','@{u}')
    before = git('rev-parse','HEAD')
    clean = not git('status','--porcelain=v1')
    default_info = git('ls-remote','--symref','origin','HEAD')
    default = re.search(r'^ref: refs/heads/(\S+)\s+HEAD$', default_info, re.M)[1]
    remote_head = re.search(r'^([a-f0-9]{40})\s+HEAD$',default_info,re.M)[1]
    behind_only = git('rev-list','--count','@{u}..HEAD') == '0'
    pull = clean and branch == default and tracking == 'origin/' + default and behind_only
    method = 'pull --ff-only' if pull else 'fetch origin'
    result = subprocess.run(['git','-C',relative,*method.split()], timeout=120,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    tip = git('rev-parse','origin/'+default)
    after = git('rev-parse','HEAD')
    old = prior[repo]['head']
    for base in (prior[repo]['local_reference'],old):
        assert git('cat-file','-t',base)=='commit'
        subprocess.run(['git','-C',relative,'merge-base','--is-ancestor',base,tip],check=True)
    row = dict(repository=remote,directory=relative,before=before,previous_review=old,
               branch=branch,tracking=tracking,clean=clean,default_branch=default,remote_head=remote_head,
               method=method,result=result.stdout.decode('utf-8','replace').strip(),exitCode=result.returncode,
               tip=tip,changes=git('diff','--name-status',old,tip).splitlines(),
               commits=git('log','--format=%H %cI %s',old+'..'+tip).splitlines(),after=after,checked_at=now())
    print(project,method,before,after,row['result'],flush=True)
    return row

def fetch(task):
    name, url = task
    request = Request(url, headers={'User-Agent':'Liming-Release-Review', 'Cache-Control':'no-cache'})
    for attempt in range(3):
        try:
            with urlopen(request,timeout=35) as response:
                body=response.read()
                row=dict(name=name,url=url,status=response.status,time=now(),size=len(body))
                (work/(name+'.txt')).write_bytes(body)
                print(name,row['status'],len(body),flush=True)
                return row
        except OSError as exc:
            print(name,str(exc),flush=True)
            if attempt==2 or getattr(exc,'code',0)==403:
                return dict(name=name,url=url,status=getattr(exc,'code',0),time=now(),error=str(exc))
            time.sleep(2)


import hashlib, xml.etree.ElementTree as ET
work=Path('.build_tmp/v517-qa/last-pages')
work.mkdir(exist_ok=True)
prior=json.loads((work.parent/'trial-review.json').read_text(encoding='utf8'))['sources']
tasks=[]
for row in prior:
    name=row['repository'].split('/')[-1]
    page=row['release_page']
    assert page==row['repository']+'/releases'
    tasks.extend([(name+'-html',page),(name+'-atom',page+'.atom')])
    if row['release']:
        assert row['release_asset_page']==page+'/expanded_assets/'+row['release']['tag_name']
        tasks.append((name+'-assets',row['release_asset_page']))
with ThreadPoolExecutor(5) as pool:
    results=list(pool.map(fetch,tasks))
save(work/'checks.json',results)
assert all(x['status']==200 for x in results)
report={}
def body(key):
    return (work/(key+'.txt')).read_text(encoding='utf-8-sig')
for row in prior:
    name=row['repository'].split('/')[-1]
    html=body(name+'-html')
    tags=list(dict.fromkeys(re.findall('href="/[^"]+/releases/tag/([^"]+)"',html)))
    elements=ET.fromstring(body(name+'-atom')).findall('{*}entry')
    atomtags=[entry.find('{*}link').attrib['href'].split('/')[-1] for entry in elements]
    prev=row.get('release_tags_seen') or ([row['release']['tag_name']] if row['release'] else [])
    if not prev:assert not tags and not atomtags and 'releases here' in html
    assert tags[:len(prev)]==prev==atomtags[:len(prev)],(name,prev,tags,atomtags)
    assets=row.get('release_assets') or []
    if prev:
        text=body(name+'-assets')
        assert all(a['name'] in text and a['digest'] in text for a in assets)
        assert {a['digest'] for a in assets}==set(re.findall('sha256:[0-9a-f]{64}',text))
    if name in ['limingjie-assistant','idv-login']:
        assert hashlib.sha256((work/(name+'-atom.txt')).read_bytes()).hexdigest()==row['release_atom_sha256']
    if name=='PCR_Labyrinth_Decision_System':
        assert all(x in html for x in ('更新阵容生成','SET','战斗模拟','更新游戏数据'))
    relevant=[dict(x,sha256=hashlib.sha256((work/(x['name']+'.txt')).read_bytes()).hexdigest()) for x in results if x['name'].startswith(name+'-')]
    report[row['repository']]=dict(pages=relevant,release_tags=prev,compared_asset_hashes=len(assets),conclusion='本次官方发布页、Atom 及可用的资产摘要与前次核查相符。')
    print('OK',name,prev[:1],len(assets),flush=True)
save(work/'verified.json',report)
