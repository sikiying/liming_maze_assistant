"""Release-specific CN database verification, read-only on project databases."""
import csv, datetime, hashlib, json, re, sqlite3, sys
from pathlib import Path
from collections import Counter
from contextlib import closing

work = Path(__file__).resolve().parent
root = work.parents[1]
sys.path.insert(0, str(root))
import labyrinth_guilds as guilds
from cn_role_updates import CN_ANALYSIS_UNITS, CN_ROLE_CATALOG_VERSION
from role_professions import normalize_role_profession

def sha(data):
    return hashlib.sha256(data).hexdigest()

def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")

prior_path = root / "build/V5.1.6-cn-review.json"
old = json.loads(prior_path.read_text(encoding="utf-8-sig"))
ver = str(guilds.DATABASE_VERSION)
db_path = root / f"database/priconne_cn_{ver}.db"
assert old["baseline_version"] == ver == str(CN_ROLE_CATALOG_VERSION)
assert sha(db_path.read_bytes()) == old["baseline_database_sha256"]
batch = root / "database/download_latest_db.bat"
lib = dict(__name__="database", __file__=str(batch))
exec(compile(batch.read_bytes().split(b"\n:PYTHON", 1)[1].lstrip(b"\r\n"), str(batch), "exec"), lib)
lib["OUT"] = work
report = dict(region="cn", release="V5.1.7", baseline="labyrinth_guilds.py", baseline_version=ver,
              baseline_db=db_path.relative_to(root).as_posix(), baseline_database_sha256=sha(db_path.read_bytes()),
              previous_review=prior_path.relative_to(root).as_posix(), previous_review_sha256=sha(prior_path.read_bytes()),
              guild_code_reference=guilds.UPSTREAM_COMMIT, guild_code_reference_scope="仅公会数据参考基线",
              source_script=batch.relative_to(root).as_posix(), started_at=now(), discovery=[], resources=[])
get_json = lib["get_json"]

def track(url, **kw):
    row = dict(url=url)
    report["discovery"].append(row)
    try:
        obj = get_json(url, **kw)
    except Exception as e:
        row["error"] = str(e)
        raise
    data = obj.get("data") or {}
    row.update({k:data[k] for k in ("truthVersion", "manifest_ver", "required_manifest_ver") if k in data})
    row["result"] = obj.get("data_headers",{}).get("result_code", obj.get("status"))
    return obj

def open_db(path):
    db = sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    return closing(db)

def compare_rows(path):
    with open_db(path) as db:
        tables = set(old["checked_tables"])
        tables.update(k[0] for k in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'labyrinth_*'"))
        result = {}
        for name in sorted(tables):
            assert re.fullmatch("[A-Za-z0-9_]+", name)
            fields = sorted('"' + v[1].replace('"','""') + '"' for v in db.execute('PRAGMA table_info('+name+')'))
            if fields:
                result[name] = (fields, Counter(db.execute("SELECT "+",".join(fields)+" FROM "+name)))
        return result

def compare_guilds(path):
    with open_db(path) as db:
        actual_guilds = {}
        unmatched = {}
        names = {}
        for gid, master in db.execute("SELECT guild_id, guild_master_id FROM labyrinth_enter_guild ORDER BY guild_id"):
            rows = db.execute("""SELECT p.unit_id,p.unit_name FROM unit_profile p
                                 JOIN labyrinth_npc_unit_data n ON p.unit_id=n.unit_id
                                 WHERE p.guild_id=(SELECT guild_id FROM unit_profile WHERE unit_id=?)""", (master,)).fetchall()
            units = [str(uid//100) for uid, _ in rows]
            if Counter(units) == Counter(guilds.GUILD_INITIAL_UNIT_IDS.get(gid,())):
                actual_guilds[gid] = len(units)
            else:
                unmatched[gid] = units
            for uid, display_name in rows:
                bundled = guilds.GUILD_UNIT_NAMES.get(str(uid//100))
                if display_name != bundled:
                    names[uid] = dict(database=display_name, bundled=bundled)
        items = dict(db.execute("""SELECT r.reward_id,g.guild_id FROM labyrinth_enter_guild g
                                  JOIN labyrinth_enter_reward r ON g.reward_group_id=r.reward_group_id
                                  WHERE r.reward_type=25"""))
        added = {}
        for uid, data in CN_ANALYSIS_UNITS.items():
            row = db.execute("""SELECT u.unit_name,u.atk_type,t.talent_id,rt.unit_role_name
                                FROM labyrinth_npc_unit_data n JOIN unit_data u ON n.unit_id=u.unit_id
                                JOIN unit_talent t ON t.unit_id=u.unit_id JOIN unit_role_data rd ON rd.unit_id=u.unit_id
                                JOIN unit_role_type rt ON rd.unit_role_id=rt.unit_role_id WHERE u.unit_id=?""",(uid,)).fetchone()
            if row and row[0] == data["name"] and row[1] == 2 and data["attackType"] == "magic" and (
                {1:"火", 2:"水"}.get(row[2]) == data["attribute"] and normalize_role_profession(row[3]) == data["profession"]):
                added[uid] = row[0]
        count = db.execute("SELECT count(*) FROM labyrinth_npc_unit_data").fetchone()[0]
        return dict(matched_guild_pools=actual_guilds, mismatched_guild_pools=unmatched,
                    initial_item_ids_match=items == guilds.GUILD_INITIAL_ITEM_IDS,
                    verified_roster_additions=added, labyrinth_npc_count=count, guild_label_overrides=names)

lib["get_json"] = track
version, _, manifest, _, _, official = lib["cn_release"]()
report.update(official_active_manifest=official, version=version)
print(report["discovery"], flush=True)
baseline = compare_rows(db_path)
report["checked_tables"] = sorted(baseline)
report["comparison_method"] = "在线重取官方清单及资源，核验长度和 MD5，以 SHA256 对照前次已提取主库。按列名排序，逐行比较并保留重复行计数。"
report.update(compare_guilds(db_path))
report["local_database_integrity"] = lib["inspect_db"](db_path)
for current in dict.fromkeys((version, official, str(ver))):
    man = manifest.replace("/"+version+"/", "/"+current+"/")
    content = lib["get_bytes"](man, limit=65536)
    row = next(row for row in csv.reader(content.decode("utf-8-sig").splitlines()) if row and row[0]=="a/masterdata_master.unity3d")
    key = row[2]
    assert re.fullmatch("[0-9a-f]{16}",key)
    url = man.split("/Manifest/")[0] + f"/pool/AssetBundles/Android/{key[:2]}/{key}"
    size = next(int(n) for n in row[3:] if n.isdecimal())
    assert 0 < size <= lib["MAX_BYTES"]
    blob = lib["get_bytes"](url, limit=size)
    assert len(blob)==size and hashlib.md5(blob).hexdigest()==row[1]
    entry = dict(version=current, manifest_url=man, manifest_sha256=sha(content), url=url,
                 content_key=key, bytes=size, bundle_sha256=sha(blob), bundle_md5=row[1])
    match = next((p for p in old["resources"] if p["bundle_sha256"]==entry["bundle_sha256"]),None)
    if match:
        path = root/match["database"]
        meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8-sig"))
        assert meta["sha256"]==entry["bundle_sha256"] and sha(path.read_bytes())==meta["database_sha256"]==match["database_sha256"]
        entry.update(identical_to_prior_bundle_version=match["version"],
                     manifest_matches_previous=entry["manifest_sha256"]==match["manifest_sha256"])
    else:
        # Extract new downloads only into the release-specific scratch directory.
        sys.path.append(str(root / ".build_tmp/db_extract_libs"))
        import UnityPy
        lib["unitypy"] = lambda: UnityPy
        lib["publish_database"](current, lib["extract_cn"](blob), dict(entry,sha256=sha(blob)))
        path = work/f"priconne_cn_{current}.db"
    entry.update(database=path.relative_to(root).as_posix(), database_sha256=sha(path.read_bytes()), **lib["inspect_db"](path))
    data = compare_rows(path)
    changes = {}
    for table in sorted(set(data)|set(baseline)):
        a, left = baseline.get(table,([],Counter()))
        b, right = data.get(table,([],Counter()))
        if a!=b or left!=right:
            changes[table] = dict(old=sum(left.values()), current=sum(right.values()), columns_changed=a!=b,
                                  added_or_changed=sum((right-left).values()), removed_or_changed=sum((left-right).values()))
    entry.update(comparison_to_baseline=dict(tables_compared=len(set(data)|set(baseline)), changes=changes))
    report["resources"].append(entry)
    print(entry, flush=True)
covered = (all(not r["comparison_to_baseline"]["changes"] for r in report["resources"])
           and report["matched_guild_pools"].keys()==guilds.GUILD_INITIAL_UNIT_IDS.keys() and not report["mismatched_guild_pools"]
           and report["initial_item_ids_match"] and report["verified_roster_additions"].keys()==CN_ANALYSIS_UNITS.keys())
report["decision"] = ("已覆盖或无需同步。官方在用清单与官方 CDN 候选清单的已识别迷宫和角色相关表均与本地基线一致，十个公会的初始角色 ID、选择印记 ID 和近期新增角色资料匹配。"
                      if covered else "发现差异，需评估。")
report["scope"] = "本地基线也单独重查官方候选资源，wthee 仅提供候选版本线索，版本是否可用以官方 CDN 为准。三张未解析表不计入比对范围。已存在的公会名称别名及全半角差异按角色 ID 比对。"
report["checked_at"] = now()
report["local_files_updated_from_upstream"] = []
(root/".build_tmp/v517-db/cn-review.json").write_text(json.dumps(report, ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print(report["decision"])
