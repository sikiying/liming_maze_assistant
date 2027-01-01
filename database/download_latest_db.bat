@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
set "DB_PY=python.exe"
set "DB_PY_ARGS="
where py.exe >nul 2>nul
if not errorlevel 1 (
    set "DB_PY=py.exe"
    set "DB_PY_ARGS=-3"
)
if exist "%~dp0..\.build_venv\Scripts\python.exe" (
    set "DB_PY=%~dp0..\.build_venv\Scripts\python.exe"
    set "DB_PY_ARGS="
)
"%DB_PY%" %DB_PY_ARGS% --version >nul 2>nul
if errorlevel 1 (
    echo Python 3 is required. Install it from https://www.python.org/ and run this script again.
    if "%~1"=="" pause
    exit /b 1
)
"%DB_PY%" %DB_PY_ARGS% -c "import sys; from pathlib import Path; p=Path(sys.argv.pop(1)).resolve(); body=p.read_bytes().split(b'\n:PYTHON',1)[1].lstrip(b'\r\n'); exec(compile(body,str(p),'exec'),{'__name__':'__main__','__file__':str(p)})" "%~f0" %*
set "DB_EXIT=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %DB_EXIT%

:PYTHON
"""Download a versioned China-region Princess Connect master database."""

from argparse import ArgumentParser
from contextlib import closing
import csv
import os
from datetime import datetime, timezone
import hashlib
import importlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


HERE = Path(__file__).resolve().parent
OUT = HERE if HERE.name.casefold() == "database" else HERE / "database"
BOOTSTRAP = "https://l3-prod-all-gs-gzlj.bilibiligame.net"
CN_VERSION_INFO = "https://wthee.xyz/pcr/api/v1/db/info/v2"
SCHEMA_MAP = "https://raw.githubusercontent.com/cc004/autopcr/main/data/rainbow.json"
PINNED_MAP = "https://raw.githubusercontent.com/cc004/autopcr/d3609f5b2f7c8cf949760b547ada7de7c213d5eb/data/rainbow.json"
PINNED_MAP_SHA256 = "0a4deb5e0456e1d3c9035637e77acd120458a00d4c382f26848294aad11e07ca"
SQLITE_HEADER = b"SQLite format 3\0"
HASHED = re.compile(r"(?:v1_)?[0-9a-f]{64}")
SQL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MAX_BYTES = 200 * 1024 * 1024


def get_bytes(url, *, body=None, headers=None, limit=MAX_BYTES, timeout=50):
    request = Request(url, data=None if body is None else json.dumps(body).encode("utf-8"),
                      headers={"User-Agent": "PCR-MasterDB/1.0", **(headers or {})})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=timeout) as response:
                content = response.read(limit + 1)
            break
        except (URLError, TimeoutError) as error:
            retry = not isinstance(error, HTTPError) or error.code in (429, 502, 503, 504)
            if not retry or attempt == 2:
                raise
            time.sleep(attempt + 1)
    if not content or len(content) > limit:
        raise ValueError(f"下载内容为空或超过大小限制：{url}")
    return content


def get_json(url, *, body=None, headers=None, timeout=20):
    return json.loads(get_bytes(url, body=body, headers=headers, limit=4 * 1024 * 1024, timeout=timeout))


def cn_release():
    if not os.environ.get("LIMING_BILI_RES_KEY"):
        raise ValueError("Set LIMING_BILI_RES_KEY before downloading.")
    headers = {
        "Content-Type": "application/json", "APP-VER": "12.6.1", "RES-VER": "10002200",
        "X-Unity-Version": "2021.3.20f1c1", "PLATFORM": "2", "PLATFORM-ID": "2",
        "CHANNEL-ID": "1", "DEVICE": "2", "LOCALE": "CN",
        "RES-KEY": os.environ["LIMING_BILI_RES_KEY"],
    }
    discovery = get_json(BOOTSTRAP + "/source_ini/index?format=json", body={"viewer_id": "0"}, headers=headers)
    servers = discovery.get("data", {}).get("server", [])
    first = str(servers[0]).rstrip("/") if servers else urlsplit(BOOTSTRAP).hostname
    if not re.fullmatch(r"[a-z0-9-]+-prod-all-gs-gzlj\.bilibiligame\.net", first):
        raise ValueError("国服公开接口返回了未知服务器。")
    maintenance_url = f"https://{first}/source_ini/get_maintenance_status?format=json"
    for _ in range(3):
        payload = get_json(maintenance_url, body={"viewer_id": "0"}, headers=headers)
        response = payload.get("data_headers", {})
        if response.get("result_code") == 1:
            break
        store = str(response.get("store_url", ""))
        next_version = re.search(r"(?:^|/gzlj_)(\d+\.\d+\.\d+)(?=_|$)", store)
        if (response.get("result_code") != 204 or not next_version
                or next_version.group(1) == headers["APP-VER"]):
            raise ValueError(f"国服版本接口返回状态 {response.get('result_code')}。")
        headers["APP-VER"] = next_version.group(1)
    else:
        raise ValueError("未能确认国服客户端版本。")

    data = payload.get("data", {})
    official = str(data.get("manifest_ver") or data.get("required_manifest_ver") or "")
    if not re.fullmatch(r"\d{12}", official):
        raise ValueError("未能确认国服资源版本。")
    hosts = [item.rstrip("/") for item in data.get("resource", [])
             if re.fullmatch(r"[a-z0-9-]+-prod-patch-gzlj\.bilibiligame\.net/client_ob_\d+/?", item)]
    if not hosts:
        raise ValueError("未取得官方国服资源下载地址。")
    versions = [official]
    try:
        mirror = get_json(CN_VERSION_INFO, body={"regionCode": "cn"},
                          headers={"Content-Type": "application/json"}, timeout=6)
        ahead = str(mirror.get("data", {}).get("truthVersion", ""))
        if mirror.get("status") == 0 and re.fullmatch(r"\d{12}", ahead) and ahead > official:
            versions.insert(0, ahead)
    except (URLError, ValueError, TimeoutError):
        pass
    for version in versions:
        for host in hosts:
            cdn = f"https://{host}"
            manifest = f"{cdn}/Manifest/AssetBundles/Android/{version}/manifest/masterdata_assetmanifest"
            try:
                rows = csv.reader(get_bytes(manifest, limit=64 * 1024).decode("utf-8-sig").splitlines())
                row = next((row for row in rows if row and row[0] == "a/masterdata_master.unity3d"), [])
                keys = [field for field in row[1:3] if re.fullmatch(r"[0-9a-f]{16}|[0-9a-f]{32}", field)]
                size = next((int(field) for field in row[2:] if field.isdecimal()), 0)
                if not keys or not 0 < size <= MAX_BYTES:
                    raise ValueError(f"官方清单缺少主数据库条目：{manifest}")
                key = keys[-1]
                url = f"{cdn}/pool/AssetBundles/Android/{key[:2]}/{key}"
                md5 = keys[0] if len(keys[0]) == 32 else None
                return version, url, manifest, size, md5, official
            except HTTPError as error:
                if error.code != 404:
                    raise
    raise ValueError("官方 CDN 尚未提供可读取的国服主数据库清单。")


def unitypy():
    project_cache = HERE.parent / ".build_tmp" / "db_extract_libs"
    deps = OUT / ".download-deps" / (sys.implementation.cache_tag + "-" + sys.platform)
    for folder in (deps, project_cache):
        if folder.is_dir():
            sys.path.append(str(folder))
    try:
        return importlib.import_module("UnityPy")
    except ImportError:
        if str(project_cache) in sys.path:
            sys.path.remove(str(project_cache))
        print("首次下载国服数据库，正在安装 UnityPy 到本地下载工具目录…", flush=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "--target", str(deps), "UnityPy==1.25.4"], check=True)
        if str(deps) not in sys.path:
            sys.path.append(str(deps))
        importlib.invalidate_caches()
        return importlib.import_module("UnityPy")


def extract_cn(payload):
    unity = unitypy()
    unity.config.FALLBACK_UNITY_VERSION = "6000.0.58f2"
    matches = []
    for entry in unity.load(payload).objects:
        if entry.type.name == "TextAsset":
            value = entry.read().m_Script
            if isinstance(value, str):
                value = value.encode("utf-8", "surrogateescape")
            if value.startswith(SQLITE_HEADER):
                matches.append(value)
    if len(matches) != 1:
        raise ValueError("官方资源包中未找到唯一的 SQLite 主数据库。")
    return matches[0]


def name_mapping(data):
    identifiers = {}
    for table, fields in data.items():
        labels = fields.get("--table_name")
        if isinstance(labels, str):
            identifiers[table] = labels
        identifiers.update({key: value for key, value in fields.items() if key != "--table_name"})
    return {key: value for key, value in identifiers.items() if HASHED.fullmatch(key)
            and isinstance(value, str) and SQL_NAME.fullmatch(value)}


def load_schema_map():
    try:
        return get_bytes(SCHEMA_MAP, limit=4 * 1024 * 1024, timeout=12), SCHEMA_MAP
    except (URLError, TimeoutError):
        cached = HERE.parent / ".build_tmp" / "upstream_guilds_20261113" / "rainbow.json"
        data = cached.read_bytes() if cached.is_file() else b""
        if hashlib.sha256(data).hexdigest() != PINNED_MAP_SHA256:
            data = get_bytes(PINNED_MAP, limit=4 * 1024 * 1024, timeout=20)
        if hashlib.sha256(data).hexdigest() != PINNED_MAP_SHA256:
            raise ValueError("备用角色表字段映射的 SHA256 校验失败。")
        return data, PINNED_MAP


def restore_names(path, mapping):
    def translate(text):
        return HASHED.sub(lambda match: mapping.get(match[0], match[0]), text) if text else text

    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        revision = db.execute("PRAGMA schema_version").fetchone()[0]
        changes = []
        for rowid, name, table, sql in db.execute("SELECT rowid,name,tbl_name,sql FROM sqlite_schema"):
            old = (name, table, sql)
            new = tuple(translate(text) for text in old)
            if new != old:
                changes.append((*new, rowid))
        if changes:
            db.execute("PRAGMA writable_schema=ON")
            db.execute("BEGIN IMMEDIATE")
            db.executemany("UPDATE sqlite_master SET name=?, tbl_name=?, sql=? WHERE rowid=?", changes)
            db.execute(f"PRAGMA schema_version={revision + 1}")
            db.execute("COMMIT")
            db.execute("PRAGMA writable_schema=RESET")
            db.execute("ANALYZE")


def inspect_db(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError(f"SQLite 完整性校验失败：{path.name}")
        rows = db.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall()
        if db.execute("SELECT count(*) FROM unit_data WHERE unit_id IS NOT NULL").fetchone()[0] == 0:
            raise ValueError("主数据库的角色表为空。")
        if db.execute("SELECT count(*) FROM labyrinth_enter_guild WHERE guild_id IS NOT NULL").fetchone()[0] == 0:
            raise ValueError("主数据库的黎明界公会表为空。")
    return dict(integrity_check="ok", tables=len(rows),
                unresolved_tables=sum(bool(HASHED.fullmatch(name)) for (name,) in rows))


def publish_database(version, db_bytes, details):
    OUT.mkdir(exist_ok=True)
    output = OUT / f"priconne_cn_{version}.db"
    if output.exists():
        inspect_db(output)
        print(f"本地已有，校验通过：{output}")
        return
    if not db_bytes.startswith(SQLITE_HEADER):
        raise ValueError("下载到的内容不是 SQLite 主数据库。")
    with tempfile.TemporaryDirectory(prefix=".masterdb-", dir=OUT) as temporary:
        staging = Path(temporary) / output.name
        staging.write_bytes(db_bytes)
        with closing(sqlite3.connect(staging)) as db:
            needs_mapping = db.execute("SELECT 1 FROM sqlite_schema WHERE name='unit_data'").fetchone() is None
        schema = {}
        if needs_mapping:
            raw_map, map_source = load_schema_map()
            restore_names(staging, name_mapping(json.loads(raw_map)))
            schema = {"schema_map_url": map_source, "schema_map_sha256": hashlib.sha256(raw_map).hexdigest()}
        checks = inspect_db(staging)
        metadata = {
            "version": version, "region": "cn", **details, **schema, **checks,
            "database": str(output),
            "database_bytes": staging.stat().st_size,
            "database_sha256": hashlib.sha256(staging.read_bytes()).hexdigest(),
            "downloaded_at": datetime.now(timezone.utc).isoformat(),
        }
        note = staging.with_suffix(".json")
        note.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        staging.rename(output)
        note.replace(output.with_suffix(".json"))
    print(f"已保存并通过 SQLite 校验：{output}")


def download_cn():
    version, url, manifest, size, md5, official = cn_release()
    output = OUT / f"priconne_cn_{version}.db"
    print(f"国服资源版本：{version}", flush=True)
    if output.exists():
        inspect_db(output)
        print(f"本地已有，校验通过：{output}")
        return
    payload = get_bytes(url, limit=size)
    if len(payload) != size or (md5 and hashlib.md5(payload).hexdigest() != md5):
        raise ValueError("国服资源包与官方清单的长度或 MD5 不一致。")
    publish_database(version, extract_cn(payload), {
        "url": url, "manifest_url": manifest, "official_active_manifest": official,
        "content_key": url.rsplit("/", 1)[-1], "bundle_md5": md5,
        "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload),
    })


def main():
    parser = ArgumentParser(prog="download_latest_db.bat", description="下载并校验最新国服主数据库")
    parser.add_argument("--no-pause", action="store_true", help="运行完直接退出窗口")
    parser.parse_args()
    try:
        download_cn()
    except Exception as error:
        print(f"国服数据库下载失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
