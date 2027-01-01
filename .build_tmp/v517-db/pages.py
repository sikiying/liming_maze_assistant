import json,re,html,datetime,urllib.request,concurrent.futures,time
from pathlib import Path
p=Path('.build_tmp/v517-db/release-checks.json')
raw=json.loads(Path('.build_tmp/v517-db/release-api.json').read_text('utf8'))
def fetch(url):
    for trial in range(3):
     try:
      with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}),timeout=25) as f:
        return f.read().decode('utf8','replace')
     except OSError:
        if trial==2: raise
        time.sleep(1)
def probe(r):
    try:
        r.pop('html_error',None)
        page=r['release_page']; body=fetch(page); repo=r['repo']
        base='https://github.com/'+repo
        tags=list(dict.fromkeys(re.findall('/'+re.escape(repo)+r'/releases/tag/([^"\s?#<]+)',body,re.I)))
        if not tags and 'any releases here' not in body and 'any releases yet' not in body:
            raise ValueError('unknown release list')
        r.update(time_checked_html=datetime.datetime.now().astimezone().isoformat(),releases=[dict(tag_name=t,html_url=page+'/tag/'+t) for t in tags[:5]],assets=[])
        notes=re.findall(r'<div[^>]*class="[^"]*markdown-body[^"]*"[^>]*>(.+?)</div>',body,re.S)
        r['notes']=html.unescape(re.sub('<[^>]+>', '',notes[0])).strip()[:2200] if notes else ''
        for t in tags[:1]:
            url=page+'/expanded_assets/'+t
            r['asset_page']=url
            content=fetch(url)
            for segment in re.findall(r'<li\b[^>]*>(.+?)</li>',content,re.S):
                links=re.findall(r'href="(/[^"]+/releases/download/[^"]+)"',segment)
                if not links:continue
                dig=re.search(r'sha256:([a-f0-9]{64})',segment)
                link=links[0]
                r['assets'].append(dict(name=link.split('/')[-1],browser_download_url='https://github.com'+link,digest=dig[0] if dig else None))
        print(repo,tags[:2],len(r['assets']),[(a['name'],(a['digest'] or '')[:14]) for a in r['assets'][:4]],r['notes'][:65],flush=True)
    except Exception as ex:
        print(r['repo'],ex,flush=True)
        r['html_error']=str(ex)
with concurrent.futures.ThreadPoolExecutor(5) as pool:list(pool.map(probe,raw['repositories']))
p.write_text(json.dumps(raw,ensure_ascii=False,indent=2),'utf8')
if any(x.get("html_error") for x in raw["repositories"]): raise SystemExit(1)
