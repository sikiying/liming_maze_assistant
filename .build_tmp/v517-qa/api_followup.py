"""Supplement the 14 official release pages after the initial REST quota window."""
import json,hashlib,datetime,urllib.request,urllib.error,time
from pathlib import Path
now=lambda:datetime.datetime.now().astimezone().isoformat(timespec='seconds')
d=json.loads(Path('build/V5.1.7-upstream-review.json').read_text('utf-8-sig'))
result={'checked_at':now(),'before_packaging':True,'rest':[]}
def request(url):
    assert url.startswith('https://api.github.com/')
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Liming-Release-Review','Accept':'application/vnd.github+json'}),timeout=16) as resp:
        return json.load(resp)
try:
    limit=request('https://api.github.com/rate_limit')['resources']['core']
    result['remaining']=limit['remaining']
    result['reset']=limit['reset']
    if limit['remaining']>=8:
        for r in d['sources']:
            url=r.get('release_api_attempt') or r.get('release_api')
            assert url in [r['repository'].replace('https://github.com/','https://api.github.com/repos/')+path for path in ['/releases?per_page=5','/releases/latest']]
            data=request(url)
            releases=[data] if isinstance(data,dict) else data
            tags=[x['tag_name'] for x in releases]
            expected=r['final_release_check']['release_tags']
            assert tags==expected,(url,tags,expected)
            assets=r.get('release_assets') or []
            if tags:
                release=releases[0]
                assert release['html_url']==r['release']['html_url']
                assert {(a['name'],a['digest']) for a in assets}=={(a['name'],a['digest']) for a in release['assets']}
                if r.get('release_notes_sha256'):assert hashlib.sha256((release['body'] or '').encode()).hexdigest()==r['release_notes_sha256']
                if 'Lanly109' in url:assert release['body'].replace('\r','').strip()==r['release']['notes'].replace('\r','').strip()
            result['rest'].append(dict(url=url,tags=tags,assets=len(assets),checked_at=now(),match=True))
    else:
        result['limited']=True
except OSError as e:
    result['error']=str(e)
result['verified']=len(result['rest'])==5
Path('.build_tmp/v517-qa/api-later.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
print(result.get('remaining'),result['verified'],len(result['rest']),result.get('error'))
