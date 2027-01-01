from pathlib import Path
import hashlib,json,subprocess,datetime,io
work=Path('.build_tmp/v517-db')
gitfile=work/'git-sync.json'
relfile=work/'release-checks.json'
apifile=work/'release-api.json'
def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def git(*args):
    return subprocess.check_output(['git','-C',sync['directory'],*args])
now=lambda:datetime.datetime.now().astimezone().isoformat(timespec='seconds')
last=read('build/V5.1.6-upstream-review.json')
jp=next(x for x in last['sources'] if x['repository']=='https://github.com/SonderXiaoming/priconne-database')
source={'sources':[jp], 'local_files_updated_from_upstream':[]}
for r in source['sources']:
    sync=next(x for x in read(gitfile) if x['repository']==r['repository']+'.git')
    assert sync['clean'] and sync['exitCode']==0 and sync['method']=='pull --ff-only' and sync['tracking']=='origin/'+sync['default_branch']
    assert sync['tip']==sync['remote_head']==sync['after']==sync['before']==sync['previous_review']==r['head']
    assert not sync['changes'] and not sync['commits']
    assert sync['branch']==sync['default_branch']==r['default_branch']
    time,msg=git('log','-1','--format=%cI%n%s').decode().splitlines()
    assert msg==r['head_message']
    sync.update(head_timestamp=time,head_message=msg)
    rel=next(x for x in read(relfile)['repositories'] if x['release_page']==r['release_page'])
    assert '403' in str(read(apifile)['repositories'][0]['errors'])
    api=next(x for x in read('.build_tmp/v516-db/release-api.json')['repositories'] if x['release_page']==r['release_page'])
    atom=read(work/'atom.json')
    assert not api.get('errors') and len(api['releases'])==5
    assert [x['html_url'] for x in api['releases']]==[x['html_url'] for x in rel['releases']]
    assert api['notes']==rel['notes'] and not api['releases'][0]['prerelease']
    assert api['releases'][0]['published_at']==r['published_at']
    assert [{k:v for k,v in a.items() if k!='size'} for a in api['assets']]==rel['assets']
    assert {a['name']:a['size'] for a in api['assets']}==read(work/'lengths.json')
    assert atom['links'][:5]==[x['html_url'] for x in rel['releases']]
    assert atom['updated']==r['published_at']
    assert read(work/'lengths.json')==r['release_sizes']
    assert digest(work/'SHA256SUMS')==rel['assets'][2]['digest'].split(':')[-1]
    assert (work/'SHA256SUMS').read_text().split()==[rel['assets'][0]['digest'].split(':')[-1],rel['assets'][0]['name']]
    assert rel['api']==r['release_api_attempt']
    assert rel['asset_page']==r['release_asset_page']
    assert rel['assets']==r['release_assets'] and rel['assets'][0]==r['release_asset']
    assert dict(rel['releases'][0],notes=rel['notes'])==r['release']
    assert r['local_module_sha256']=={k:digest(k) for k in r['local_modules']}
    r.update(git=sync,head_timestamp=time,previous_reviewed_head=r['head'],checked_at=now(),
             html_checked_at=rel['time_checked_html'],api_checked_at=rel['time'],
             api_html_digest_match=None,previous_api_html_digest_match=True, atom_html_match=True, atom_url=atom['feed'], atom_checked_at=atom['checked_at'],
             api_error=rel['errors'][0],api_status='HTTP 403 rate limit exceeded',release_tags_seen=[x['tag_name'] for x in rel['releases']],
             atom_updated=atom['updated'],release_sizes=read(work/'lengths.json'))
    r['local_reference_scope']=r['local_reference_scope'].replace('V5.1.5','V5.1.6')
    r['release_verification']='本次 REST API 限流，已用官方发布页、Atom 验证最新五项的链接及顺序，并与 V5.1.6 的 REST 快照对照。日服说明、Atom 更新时间和三件资源的文件名、长度、地址及 SHA256 与上次记录一致。展开资源页和 SHA256SUMS 校验通过。'
    r['sha256sums_url']=rel['assets'][2]['browser_download_url']
    r['sha256sums_asset_matches']=True
    r['sha256sums_uncompressed_db_matches']=True
sync=jp['git']
entry=max((x for x in read(Path(sync['directory'])/'data/history.json')['entries'] if x['region']=='jp'),key=lambda x:int(x['version']))
assert entry==jp['git_latest_jp']
assert entry['tag']==jp['release']['tag_name'] and entry['sha256']==jp['release_asset']['digest'].split(':')[1]
batch=Path(jp['local_modules'][0]);lib=dict(__name__='review',__file__=str(batch.resolve()))
exec(compile(batch.read_bytes().split(b'\n:PYTHON',1)[1].lstrip(b'\r\n'),str(batch),'exec'),lib)
provs=read(relfile)['providers']
assert len(provs)==2
for i,x in enumerate(provs):
    assert x['endpoint']=='https://'+lib['PROVIDERS'][i]+'/api/databases?region=jp'
    assert all(x['jp'][k]==v for k,v in entry.items())
    def replay(url,**kwargs):
        if url!=x['endpoint']:raise OSError('test failover')
        return io.BytesIO(json.dumps({'latest':{'jp':x['jp']}}).encode())
    lib['open_url']=replay
    ver,sha,links=lib['latest_release']()
    assert ver==entry['version'] and sha==entry['sha256'] and entry['url'] in links
jp.update(providers=provs,git_latest_jp=entry)
cn=read(work/'cn-review.json');grid=read(work/'cn-grid-review.json')
assert read(cn['previous_review']) == next(item for item in last['additional_sources'] if item['region']=='cn')
assert len(cn['resources'])==2 and all(x['comparison_to_baseline']==dict(tables_compared=46,changes={}) for x in cn['resources'])
assert all(x['matched']==310 for x in grid['resources'])
grid.pop('cn_review_sha256');grid.update(cn_review='additional_sources')
jp['verification']=['已复核 api/databases.py 与下载脚本的 region=jp、latest.jp、tag、URL 和摘要校验逻辑。实测两个版本接口并使用原 latest_release() 重放，通过主站与备用站两条获取路径。Git data/history.json 与 GitHub 展开资产页三份摘要对照 V5.1.6 未变，另下载官方 SHA256SUMS 文本并核实其文件摘要与所列未压缩数据库摘要，未重新下载整份日服数据库。']
jp['assessment']='master 无新增提交，最新 JP 发布仍为 10071810。Git、两个版本查询接口、GitHub 最新发布页与 SHA256SUMS 中未压缩数据库的版本、文件名、摘要一致，继续保留现有日服独立下载工具。'
source.update(version='5.1.7',checked_at=now(),previous_review='build/V5.1.6-upstream-review.json',additional_sources=cn,grid_check=grid,
              network='日服仓库已执行 git pull --ff-only。本次 GitHub REST API 受限，已通过官方发布页、Atom、展开资源页、文件长度和 SHA256SUMS 交叉核对。日服两个元数据接口及国服官方 CDN 两个资源均已重取。')
out=Path('.build_tmp/V5.1.7-review-db.json')
out.write_text(json.dumps(source,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
print(out,out.stat().st_size,source['checked_at'],ver,sha)
