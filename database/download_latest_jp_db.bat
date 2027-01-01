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
"""Download and verify the latest published readable Japanese master database."""

from argparse import ArgumentParser
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from urllib.request import Request, urlopen


HERE = Path(__file__).resolve().parent
OUT = HERE if HERE.name.casefold() == "database" else HERE / "database"
PROVIDERS = ("pcr.cialloworld.com", "priconne-database.vercel.app")
REPO = "SonderXiaoming/priconne-database"
BLOCK_SIZE = 1024 * 1024
MAX_DB_SIZE = 256 * BLOCK_SIZE


def open_url(url, *, timeout=25):
    return urlopen(Request(url, headers={"User-Agent": "PCR-MasterDB-JP/1.0"}), timeout=timeout)


def latest_release():
    failures = []
    for host in PROVIDERS:
        try:
            with open_url(f"https://{host}/api/databases?region=jp") as response:
                data = json.loads(response.read(4 * BLOCK_SIZE + 1))
            entry = data["latest"]["jp"]
            version = str(entry["version"])
            filename = entry["filename"]
            digest = entry["sha256"].lower()
            if (entry["region"] != "jp" or not re.fullmatch(r"\d{8}", version)
                    or entry["tag"] != f"database-jp-{version}"
                    or not re.fullmatch(fr"master_jp_unhash_{version}_\d{{4}}-\d{{2}}-\d{{2}}\.db", filename)
                    or not re.fullmatch(r"[a-f0-9]{64}", digest)):
                raise ValueError("日服发行元数据格式无效。")
            release = f"https://github.com/{REPO}/releases/download/database-jp-{version}/{filename}"
            proxy = "https://gh.rem.asia/" + release
            if entry.get("url") == proxy:
                return version, digest, (proxy, release)
            if entry.get("urls", {}).get("proxy") == proxy:
                return version, digest, (release, proxy)
            return version, digest, (release,)
        except (OSError, TimeoutError, ValueError, KeyError, TypeError, AttributeError) as error:
            failures.append(f"{host}：{error}")
    raise ValueError("无法查询日服发行版本。" + " / ".join(failures))


def stream_hash(stream, target=None):
    digest = hashlib.sha256()
    size = 0
    while block := stream.read(BLOCK_SIZE):
        size += len(block)
        if size > MAX_DB_SIZE:
            raise ValueError("数据库超过 256 MiB。")
        digest.update(block)
        if target is not None:
            target.write(block)
    return digest.hexdigest()


def check_db(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite 完整性校验失败。")
        if db.execute("SELECT unit_id, unit_name FROM unit_data LIMIT 1").fetchone() is None:
            raise ValueError("数据库中的 unit_data 角色表为空。")


def check_existing(path, digest):
    with path.open("rb") as source:
        if stream_hash(source) != digest:
            raise ValueError(f"本地同名文件的 SHA-256 与发行版不一致：{path}")
    check_db(path)


def download_jp():
    version, digest, urls = latest_release()
    OUT.mkdir(exist_ok=True)
    destination = OUT / f"priconne_jp_{version}.db"
    print(f"日服资源版本：{version}", flush=True)
    if destination.exists():
        check_existing(destination, digest)
        print(f"本地已有并通过校验：{destination}")
        return
    with tempfile.TemporaryDirectory(prefix=".jp-download-", dir=OUT) as temporary:
        staging = Path(temporary) / destination.name
        failures = []
        for url in urls:
            try:
                print(f"正在下载：{url}", flush=True)
                with open_url(url, timeout=90) as source, staging.open("wb") as target:
                    if stream_hash(source, target) != digest:
                        raise ValueError("下载文件的 SHA-256 与发行版不一致。")
                check_db(staging)
                break
            except (OSError, TimeoutError, ValueError, sqlite3.Error) as error:
                failures.append(str(error))
        else:
            raise ValueError("未取得通过校验的日服数据库。" + " / ".join(failures))
        try:
            staging.rename(destination)
        except FileExistsError:
            check_existing(destination, digest)
    print(f"已下载并通过 SHA-256 和 SQLite 校验：{destination}")


def main():
    parser = ArgumentParser(prog="download_latest_jp_db.bat", description="下载最新可读日服主数据库")
    parser.add_argument("--no-pause", action="store_true", help="运行完直接退出窗口")
    parser.parse_args()
    try:
        download_jp()
    except (OSError, TimeoutError, ValueError, sqlite3.Error) as error:
        print(f"日服数据库下载失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
