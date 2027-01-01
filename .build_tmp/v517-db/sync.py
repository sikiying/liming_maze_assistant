import json, pathlib, datetime, subprocess, os, concurrent.futures
P = pathlib.Path
prev = json.loads(P('build/V5.1.6-upstream-review.json').read_text('utf-8-sig'))
repos = ["SonderXiaoming/priconne-database"]
def check(repo):
    directory='.build_tmp/upstream-git/'+repo.split('/')[1]
    url='https://github.com/'+repo+'.git'
    last=next(x['head'] for x in prev['sources'] if x['repository']+'.git'==url)
    def git(*args,must=True):
        p=subprocess.run(['git','-C',directory,*args],env=dict(os.environ,GIT_TERMINAL_PROMPT='0'),capture_output=True,timeout=45)
        msg=(p.stdout+p.stderr).decode('utf-8','replace').strip()
        if must and p.returncode: raise RuntimeError(msg)
        return msg if must else (p.returncode,msg)
    assert git('remote','get-url','origin')==url
    before=git('rev-parse','HEAD')
    branch=git('branch','--show-current')
    tracking=git('rev-parse','--abbrev-ref','@{u}')
    clean=not git('status','--porcelain')
    data=dict(repository=url,directory=directory,before=before,previous_review=last,branch=branch,tracking=tracking,clean=clean)
    try:
        remote=git('ls-remote','--symref','origin','HEAD').splitlines()
        default=remote[0].split()[1].removeprefix('refs/heads/')
        remote_head=remote[-1].split()[0]
        data.update(default_branch=default,remote_head=remote_head)
        ahead=git('rev-list','--count',tracking+'..HEAD')
        method=['pull','--ff-only'] if clean and branch==default and tracking=='origin/'+branch and ahead=='0' else ['fetch','origin']
        rc,out=git(*method,must=False)
        if rc and method[0]=='pull':
            data['pull_error']=out
            method=['fetch','origin']
            rc,out=git(*method,must=False)
        tip=git('rev-parse','origin/'+default)
        data.update(method=' '.join(method),result=out,exitCode=rc,tip=tip,
                    changes=git('diff','--name-status',last,tip).splitlines(),commits=git('log','--oneline',last+'..'+tip).splitlines())
    except Exception as e:
        data.update(exitCode=1,result=str(e))
    data.update(after=git('rev-parse','HEAD'),checked_at=datetime.datetime.now().astimezone().isoformat())
    print(repo,data.get('method'),data['after'],data['result'][:500],flush=True)
    return data
with concurrent.futures.ThreadPoolExecutor(4) as pool: records=list(pool.map(check,repos))
P('.build_tmp/v517-db/git-sync.json').write_text(json.dumps(records,indent=2,ensure_ascii=False),'utf-8')
if any(r['exitCode'] for r in records): raise SystemExit(1)
