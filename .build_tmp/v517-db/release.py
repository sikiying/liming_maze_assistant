import datetime,json,concurrent.futures,pathlib,time,urllib.request
repos=["SonderXiaoming/priconne-database"]
endpoints=['https://'+h+'/api/databases?region=jp' for h in ['pcr.cialloworld.com','priconne-database.vercel.app']]
def query(item):
    api='https://api.github.com/repos/'+item+'/releases?per_page=5' if item in repos else item
    d={'time':datetime.datetime.now().astimezone().isoformat(),'api':api}
    if item in repos: d.update(repo=item,release_page='https://github.com/'+item+'/releases')
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(api,headers={'User-Agent':'Lmj-release-review','Accept':'application/json'}),timeout=18) as s:
                data=json.load(s)
            if item in repos:
                r=data[0] if data else {}
                d.update(releases=[{k:x[k] for k in ('tag_name','html_url','published_at','name','prerelease')} for x in data],notes=r.get('body'),assets=[{k:a.get(k) for k in ('name','size','digest','browser_download_url')} for a in r.get('assets',[])])
            else: d.update(endpoint=api,jp=data['latest']['jp'])
            break
        except Exception as e:
            d.setdefault('errors',[]).append(str(e))
            time.sleep(.6)
    print(item,str(d.get('releases',[d.get('jp')])[:1])[:180],d.get('errors'),flush=True)
    return d
with concurrent.futures.ThreadPoolExecutor(7) as pool:
    results=list(pool.map(query,repos+endpoints))
pathlib.Path('.build_tmp/v517-db/release-api.json').write_text(json.dumps(dict(repositories=results[:1],providers=results[1:]),indent=2,ensure_ascii=False),'utf-8')
if any("releases" not in x and "jp" not in x for x in results): raise SystemExit(1)
