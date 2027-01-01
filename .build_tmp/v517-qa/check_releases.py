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

tasks=[]
for project in projects:
    name=project.split('/')[-1]
    base='https://github.com/'+project
    tasks.extend([(name+'-api','https://api.github.com/repos/'+project+'/releases?per_page=5'),
                  (name+'-releases',base+'/releases'),(name+'-atom',base+'/releases.atom')])
    if prior[base].get('release'):
        tag=prior[base]['release']['tag_name']
        assert re.fullmatch(r'[\w.-]+',tag)
        tasks.append((name+'-assets',base+'/releases/expanded_assets/'+tag))
with ThreadPoolExecutor(8) as executor:
    repos=[]
    if '--git-only' not in sys.argv:
        urls=list(executor.map(fetch,tasks))
        save(work/'urls.json',urls)

tasks=[('release_api','https://api.github.com/repos/Lanly109/PCR_Labyrinth_Decision_System/releases/latest'),
       ('release_latest','https://github.com/Lanly109/PCR_Labyrinth_Decision_System/releases/latest'),
       ('release_asset_page','https://github.com/Lanly109/PCR_Labyrinth_Decision_System/releases/expanded_assets/v1.1')]
with ThreadPoolExecutor(3) as executor:
    more=list(executor.map(fetch,tasks))
save(work/'lanly.json',more)
if any(r['status']!=200 for r in urls+more):raise SystemExit(1)
