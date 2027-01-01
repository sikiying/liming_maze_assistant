from pathlib import Path
import hashlib, json, urllib.request, datetime, xml.etree.ElementTree as ET
p=Path(__file__).resolve().parent
repo=json.loads((p/'release-checks.json').read_text('utf8'))['repositories'][0]
assets=repo['assets']
entry=next(x for x in assets if x['name']=='SHA256SUMS')
assert entry['browser_download_url']=='https://github.com/SonderXiaoming/priconne-database/releases/download/database-jp-10071810/SHA256SUMS'
def get(url,head=False):
 for i in range(3):
  try:
   with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'},method='HEAD' if head else 'GET'),timeout=18) as r:
    return int(r.headers['Content-Length']) if head else r.read(524288)
  except (OSError, TypeError) as exc:
   print(url.split('/')[-1], type(exc).__name__,flush=True)
   if i==2: raise
from concurrent.futures import ThreadPoolExecutor
pool=ThreadPoolExecutor(4)
sizes=[pool.submit(get,a['browser_download_url'],True) for a in assets[:2]]
now=datetime.datetime.now().astimezone().isoformat(timespec='seconds')
feed='https://github.com/SonderXiaoming/priconne-database/releases.atom'
atom=pool.submit(get,feed)
body=get(entry['browser_download_url'])
assert hashlib.sha256(body).hexdigest()==entry['digest'].split(':')[-1]
txt=body.decode('utf-8-sig')
print(txt[:560],flush=True)
assert txt.split()==[assets[0]['digest'].split(':')[-1],assets[0]['name']]
(p/'SHA256SUMS').write_bytes(body)
doc=ET.fromstring(atom.result())
links=[v.find('{*}link').attrib['href'] for v in doc.findall('{*}entry')]
assert links[0]==repo['releases'][0]['html_url']
print('Atom:',links[0])
data=dict(checked_at=now, feed=feed, links=links,updated=doc.find('{*}entry').find('{*}updated').text)
(p/'atom.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
lengths={a['name']:n for a,n in zip(assets,[t.result() for t in sizes]+[len(body)])}
(p/'lengths.json').write_text(json.dumps(lengths,indent=2),encoding='utf8')
print(data['updated'],lengths)
