# -*- coding: utf-8 -*-
"""Small standalone EX/Boss battle record server and web dashboard.

Run from the project directory::

    python battle_records_server.py --host 0.0.0.0 --port 15565 --token CHANGE_ME

The desktop proxy uploads JSON to ``POST /api/records``.  Records are stored
in SQLite, so the service has no third-party runtime dependency and can be run
on a spare Windows machine or a small Linux host.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import zipfile
import ipaddress
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qs, urlsplit

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preset_sync import MAX_BYTES, fingerprint, validate_presets
from app_update import APP_ID, APP_VERSION, version_key, release_channel
from update_repository import UpdateRepository, canonical_version
from config_data_sync import MAX_DATA_BYTES, validate_bundle, public_bundle
from runtime_support import atomic_json
from server_settings import server_settings
from version_importer import VersionImporter


def _application_dir() -> Path:
    return Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent


SCHEMA = """
CREATE TABLE IF NOT EXISTS battle_records (
    record_id TEXT PRIMARY KEY,
    received_at REAL NOT NULL,
    machine_id TEXT NOT NULL,
    machine_name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('ex', 'boss')),
    success INTEGER NOT NULL,
    quest_id INTEGER,
    enemy_id INTEGER,
    battle_log_id INTEGER,
    started_at REAL,
    finished_at REAL,
    team_json TEXT NOT NULL,
    record_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_records_received ON battle_records(received_at DESC);
CREATE INDEX IF NOT EXISTS idx_records_machine ON battle_records(machine_id);
CREATE INDEX IF NOT EXISTS idx_records_kind ON battle_records(kind);
"""


def _int(value: Any):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _walk(value: Any):
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _first_int(value: Any, keys: tuple[str, ...]):
    wanted = {str(key).lower() for key in keys}
    for mapping in _walk(value):
        for key in keys:
            parsed = _int(mapping.get(key))
            if parsed is not None:
                return parsed
        for key, item in mapping.items():
            if str(key).lower() in wanted:
                parsed = _int(item)
                if parsed is not None:
                    return parsed
    return None


def _unit_id(item: Any):
    if isinstance(item, Mapping):
        for key in ("unit_id", "unitId", "db_unit_id", "dbUnitId", "character_id", "characterId", "id", "unit"):
            parsed = _int(item.get(key))
            if parsed is not None and parsed > 0:
                return parsed
    return _int(item) if not isinstance(item, (Mapping, list)) else None


def _extract_team(value: Any) -> list[dict[str, Any]]:
    preferred = (
        "unit_id_list", "unitIdList", "unit_list", "unitList", "member_list", "memberList",
        "party", "team", "deck", "deck_list", "deckList", "unit_id_array", "unitIdArray",
        "unit_ids", "unitIds", "member_unit_list", "memberUnitList", "battle_unit_list", "battleUnitList",
        "unit_data_list", "unitDataList", "selected_unit_list", "selectedUnitList",
    )
    candidates = []
    for mapping in _walk(value):
        for key in preferred:
            raw = mapping.get(key)
            if isinstance(raw, (list, tuple)) and raw:
                candidates.append(raw)
            elif isinstance(raw, Mapping) and raw:
                candidates.append(list(raw.values()))
        for key, raw in mapping.items():
            text = str(key).lower()
            if "unit" in text and ("list" in text or "array" in text or "ids" in text) and isinstance(raw, (list, tuple)) and raw:
                candidates.append(raw)
    best = []
    for raw_list in candidates:
        parsed = []
        for index, item in enumerate(raw_list, 1):
            unit_id = _unit_id(item)
            if unit_id is not None:
                parsed.append({"slot": index, "unitId": unit_id})
        if len(parsed) > len(best):
            best = parsed
    if not best:
        flat = []
        for mapping in _walk(value):
            for key, item in mapping.items():
                text = str(key).lower().replace("-", "_")
                is_numbered_unit = text.startswith("unit_") and text[5:].isdigit()
                if text.startswith(("unit_id_", "unitid_", "member_")) or is_numbered_unit:
                    parsed = _int(item)
                    if parsed:
                        flat.append((text, parsed))
        best = [{"slot": index, "unitId": unit_id} for index, (_key, unit_id) in enumerate(sorted(flat), 1)]
    return best[:5]


def _load_battle_quest_info() -> dict[int, dict[str, str]]:
    candidates = [
        _application_dir() / "battle_quests.json",
    ]
    payload = None
    for path in candidates:
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
            break
        except (OSError, ValueError, TypeError):
            continue
    result: dict[int, dict[str, str]] = {}
    if not isinstance(payload, Mapping):
        return result
    for row in payload.get("battle_quest_mappings", []):
        if not isinstance(row, Mapping):
            continue
        kind = str(row.get("kind", "")).strip().lower()
        if kind not in {"ex", "boss"}:
            continue
        info = {"kind": kind, "name": str(row.get("name", "")).strip()}
        for field in ("quest_ids", "enemy_ids"):
            values = row.get(field, [])
            if isinstance(values, list):
                for value in values:
                    parsed = _int(value)
                    if parsed is not None:
                        result[parsed] = info
    return result


BATTLE_QUEST_INFO = _load_battle_quest_info()


def _load_unit_names() -> dict[int, str]:
    candidates = [
        _application_dir() / "priwiki_character_names.json",
    ]
    if not getattr(sys, "frozen", False):
        candidates.append(_application_dir().parent / "priwiki_character_names.json")
    for path in candidates:
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
            names = payload.get("names", {}) if isinstance(payload, Mapping) else {}
            return {int(key): str(value) for key, value in names.items() if _int(key) is not None}
        except (OSError, ValueError, TypeError):
            continue
    return {}


UNIT_NAMES = _load_unit_names()


def _decorate_record(record: dict[str, Any]) -> dict[str, Any]:
    """Backfill names, IDs and teams for old records stored before this fix."""
    identifier_keys = ("quest_id", "questId", "battle_quest_id", "battleQuestId", "enemy_id", "enemyId", "battle_enemy_id", "battleEnemyId")
    if record.get("questId") is None:
        record["questId"] = _first_int(record, identifier_keys[:4])
    if record.get("enemyId") is None:
        record["enemyId"] = _first_int(record, identifier_keys[4:])
    mapped = BATTLE_QUEST_INFO.get(_int(record.get("questId"))) or BATTLE_QUEST_INFO.get(_int(record.get("enemyId")))
    if mapped:
        if not str(record.get("stageName", "") or "").strip():
            record["stageName"] = mapped.get("name", "")
        if not str(record.get("bossName", "") or "").strip() and mapped.get("kind") == "boss":
            record["bossName"] = mapped.get("name", "")
        # Older clients could only recognize the boss endpoint.  If an ID is
        # unambiguously an EX ID, expose the corrected type in the dashboard.
        if mapped.get("kind") in {"ex", "boss"}:
            record["kind"] = mapped["kind"]
    if not isinstance(record.get("team"), list) or not record.get("team"):
        for key in ("finishRequest", "startRequest", "finishResponse", "startResponse", "request", "response"):
            team = _extract_team(record.get(key))
            if team:
                record["team"] = team
                break
    if isinstance(record.get("team"), list):
        for member in record["team"]:
            if not isinstance(member, dict) or member.get("name"):
                continue
            unit_id = _int(member.get("unitId", member.get("unit_id", member.get("dbUnitId"))))
            if unit_id in UNIT_NAMES:
                member["name"] = UNIT_NAMES[unit_id]
    return record


class RecordStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        db = sqlite3.connect(self.path)
        try:
            db.executescript(SCHEMA)
            db.commit()
        finally:
            db.close()
        self._backfill_legacy_records()

    def _backfill_legacy_records(self) -> None:
        """Normalize records saved by older clients so EX rows are filterable."""
        with self.lock:
            db = sqlite3.connect(self.path)
            try:
                rows = db.execute("SELECT record_id, record_json FROM battle_records").fetchall()
                for record_id, payload in rows:
                    try:
                        record = _decorate_record(json.loads(payload))
                    except (ValueError, TypeError):
                        continue
                    kind = str(record.get("kind", "")).strip().lower()
                    team = record.get("team", []) if isinstance(record.get("team"), list) else []
                    db.execute(
                        """UPDATE battle_records SET kind=?, quest_id=?, enemy_id=?,
                        team_json=?, record_json=? WHERE record_id=?""",
                        (kind, _int(record.get("questId")), _int(record.get("enemyId")),
                         json.dumps(team, ensure_ascii=False),
                         json.dumps(record, ensure_ascii=False, separators=(",", ":")), record_id),
                    )
                db.commit()
            finally:
                db.close()

    def insert(self, record: Mapping[str, Any]) -> bool:
        record = _decorate_record(dict(record))
        record_id = str(record.get("recordId", "")).strip()
        kind = str(record.get("kind", "")).strip().lower()
        if not record_id or kind not in {"ex", "boss"}:
            raise ValueError("recordId and kind(ex/boss) are required")
        if not bool(record.get("success")):
            raise ValueError("only successful battle records are accepted")
        machine_id = str(record.get("machineId", "unknown")).strip() or "unknown"
        machine_name = str(record.get("machineName", machine_id)).strip() or machine_id
        team = record.get("team", [])
        if not isinstance(team, list):
            team = []
        payload = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with self.lock:
            db = sqlite3.connect(self.path)
            try:
                cursor = db.execute(
                    """INSERT OR IGNORE INTO battle_records
                    (record_id, received_at, machine_id, machine_name, kind, success,
                     quest_id, enemy_id, battle_log_id, started_at, finished_at,
                     team_json, record_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (record_id, time.time(), machine_id, machine_name, kind,
                     1 if bool(record.get("success")) else 0,
                     _int(record.get("questId")), _int(record.get("enemyId")),
                     _int(record.get("battleLogId")), record.get("startedAt"),
                     record.get("finishedAt"), json.dumps(team, ensure_ascii=False), payload),
                )
                db.commit()
                return cursor.rowcount > 0
            finally:
                db.close()

    def list(self, *, limit=200, kind="", machine="", success="") -> list[dict[str, Any]]:
        limit = max(1, min(1000, int(limit or 200)))
        clauses, params = [], []
        if kind in {"ex", "boss"}:
            clauses.append("kind=?"); params.append(kind)
        if machine:
            clauses.append("(machine_id=? OR machine_name LIKE ?)")
            params.extend([machine, "%" + machine + "%"])
        if success in {"0", "1"}:
            clauses.append("success=?"); params.append(int(success))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        query = "SELECT record_json, received_at FROM battle_records" + where + " ORDER BY received_at DESC LIMIT ?"
        params.append(limit)
        with self.lock:
            db = sqlite3.connect(self.path)
            try:
                rows = db.execute(query, params).fetchall()
            finally:
                db.close()
        result = []
        for payload, received_at in rows:
            try:
                item = json.loads(payload)
            except ValueError:
                continue
            item = _decorate_record(item)
            item["receivedAt"] = received_at
            result.append(item)
        return result

    def summary(self) -> dict[str, Any]:
        with self.lock:
            db = sqlite3.connect(self.path)
            try:
                total, success = db.execute("SELECT COUNT(*), COALESCE(SUM(success),0) FROM battle_records").fetchone()
                by_kind = {row[0]: {"total": row[1], "success": row[2]}
                           for row in db.execute("SELECT kind, COUNT(*), COALESCE(SUM(success),0) FROM battle_records GROUP BY kind")}
                machines = [{"machineId": row[0], "machineName": row[1], "records": row[2]}
                            for row in db.execute("SELECT machine_id, machine_name, COUNT(*) FROM battle_records GROUP BY machine_id, machine_name ORDER BY COUNT(*) DESC")]
            finally:
                db.close()
        return {"total": total, "success": success, "failed": total - success,
                "byKind": by_kind, "machines": machines}

    def export(self, *, after=0, until=None, limit=500) -> dict[str, Any]:
        """Read a stable rowid range without the dashboard's latest-row limit."""
        for name, value in (("after", after), ("until", until), ("limit", limit)):
            if value is None and name == "until":
                continue
            if type(value) is not int or not 0 <= value <= 9223372036854775807:
                raise ValueError(f"{name} must be a non-negative SQLite integer")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if until is not None and until < after:
            raise ValueError("until must be greater than or equal to after")
        with self.lock:
            db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
            try:
                # Keep MAX, COUNT and rows consistent even if another process
                # writes to this database while a page is being read.
                db.execute("BEGIN")
                snapshot = until if until is not None else db.execute(
                    "SELECT COALESCE(MAX(rowid), 0) FROM battle_records").fetchone()[0]
                total = db.execute("SELECT COUNT(*) FROM battle_records WHERE rowid<=?",
                                   (snapshot,)).fetchone()[0]
                rows = db.execute(
                    "SELECT rowid, record_json, received_at FROM battle_records "
                    "WHERE rowid>? AND rowid<=? ORDER BY rowid ASC LIMIT ?",
                    (after, snapshot, limit + 1)).fetchall()
            finally:
                db.close()
        page = rows[:limit]
        records = []
        for _cursor, payload, received_at in page:
            try:
                item = json.loads(payload)
            except (ValueError, TypeError):
                continue
            if not isinstance(item, dict):
                continue
            item = _decorate_record(item)
            item["receivedAt"] = received_at
            records.append(item)
        return {"records": records, "count": len(records),
                "nextCursor": page[-1][0] if page else after,
                "hasMore": len(rows) > limit, "snapshot": snapshot, "total": total}


HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>黎明界 EX / Boss 通关记录</title>
<style>
body{font-family:system-ui,"Microsoft YaHei",sans-serif;background:#f4f6fb;color:#182235;margin:0}
header{background:#172554;color:white;padding:22px 5vw} header h1{margin:0 0 6px;font-size:24px} header p{margin:0;color:#c7d2fe}
main{max-width:1500px;margin:22px auto;padding:0 18px}.cards{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:16px}.card{background:white;border-radius:12px;padding:14px 18px;min-width:130px;box-shadow:0 2px 10px #1e293b12}.card b{font-size:25px;display:block}.card span{color:#64748b;font-size:13px}
.toolbar{display:flex;gap:9px;flex-wrap:wrap;margin:12px 0}select,input,button{padding:8px;border:1px solid #cbd5e1;border-radius:7px;background:white}button{cursor:pointer;background:#2563eb;color:white;border:0}.table-wrap{overflow:auto;background:white;border-radius:12px;box-shadow:0 2px 10px #1e293b12}table{border-collapse:collapse;width:100%;min-width:1050px}th,td{padding:10px 12px;border-bottom:1px solid #e2e8f0;text-align:left;vertical-align:top}th{background:#f8fafc;position:sticky;top:0}.ok{color:#15803d;font-weight:700}.bad{color:#b91c1c;font-weight:700}.tag{display:inline-block;border-radius:999px;padding:2px 8px;background:#dbeafe;color:#1d4ed8;font-size:12px}.tag.boss{background:#fef3c7;color:#92400e}.team{font-size:12px;color:#475569;max-width:280px}.muted{color:#64748b;font-size:12px}details{max-width:300px}pre{white-space:pre-wrap;max-height:280px;overflow:auto;background:#0f172a;color:#dbeafe;padding:10px;border-radius:7px}
</style></head><body><header><h1>黎明界 EX / Boss 通关记录</h1><p>统一查看各模拟器/设备上传的队伍、关卡、奖励与结果</p><p style="margin-top:12px"><a href="/updates" style="color:white">版本更新日志管理 →</a></p></header><main>
<section id="summary" class="cards"></section><div class="toolbar"><select id="kind"><option value="">全部类型</option><option value="ex">EX</option><option value="boss">Boss</option></select><select id="success"><option value="">全部结果</option><option value="1">成功</option><option value="0">失败</option></select><input id="machine" placeholder="筛选机器 ID / 名称"><button onclick="loadAll()">刷新</button></div>
<div class="table-wrap"><table><thead><tr><th>时间</th><th>机器</th><th>类型</th><th>结果</th><th>Boss / 关卡名称</th><th>关卡 / 敌人 ID</th><th>通关队伍</th><th>详情</th></tr></thead><tbody id="rows"></tbody></table></div></main>
<script>
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt=t=>t?new Date(Number(t)*1000).toLocaleString():'-';
async function loadAll(){let q=new URLSearchParams({limit:500,kind:kind.value,success:success.value,machine:machine.value});let [s,r]=await Promise.all([fetch('/api/summary').then(x=>x.json()),fetch('/api/records?'+q).then(x=>x.json())]);summary.innerHTML=`<div class="card"><b>${s.total}</b><span>总记录</span></div><div class="card"><b class="ok">${s.success}</b><span>成功</span></div><div class="card"><b class="bad">${s.failed}</b><span>失败</span></div>`+(s.machines||[]).slice(0,8).map(m=>`<div class="card"><b>${m.records}</b><span>${esc(m.machineName)}<br>${esc(m.machineId)}</span></div>`).join(''); rows.innerHTML=(r.records||[]).map(x=>{let team=(x.team||[]).map(u=>{let id=u&&typeof u==='object'?(u.unitId??u.unit_id??u.dbUnitId??u.id):u;let label=u&&typeof u==='object'&&u.name?`${u.name} (${id??'-'})`:(id??'-');return esc(label)}).join(' · ')||'<span class="muted">未解析（展开详情查看原始请求）</span>';let name=x.stageName||x.bossName||'未识别';let raw=esc(JSON.stringify(x,null,2));return `<tr><td>${fmt(x.finishedAt)}</td><td><b>${esc(x.machineName)}</b><br><span class="muted">${esc(x.machineId)}</span></td><td><span class="tag ${x.kind==='boss'?'boss':''}">${x.kind==='boss'?'Boss':'EX'}</span></td><td class="${x.success?'ok':'bad'}">${x.success?'成功':'失败'}</td><td><b>${esc(name)}</b></td><td>quest=${esc(x.questId??'-')}<br>enemy=${esc(x.enemyId??'-')}</td><td class="team">${team}</td><td><details><summary>查看完整数据</summary><pre>${raw}</pre></details></td></tr>`}).join('')||'<tr><td colspan="8" class="muted">暂无记录</td></tr>'}
['kind','success','machine'].forEach(id=>document.getElementById(id).addEventListener('change',loadAll));loadAll();setInterval(loadAll,30000);
</script></body></html>"""


NOTES_HTML = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>版本管理 · 自动黎明界</title><style>
body{margin:0;background:#f4f6fb;color:#182235;font-family:system-ui,"Microsoft YaHei",sans-serif}
main{max-width:900px;margin:32px auto;padding:0 20px}a{color:#2563eb}h1{font-size:26px}
.panel{background:white;padding:24px;border-radius:14px;box-shadow:0 4px 24px #17255412;display:grid;gap:16px}
.bar{display:flex;gap:10px;align-items:center;flex-wrap:wrap}label{font-weight:600}
input,select,textarea,button{font:inherit;border:1px solid #cbd5e1;border-radius:7px;padding:10px}
textarea{box-sizing:border-box;width:100%;min-height:300px;resize:vertical;line-height:1.7}
button{cursor:pointer;background:#2563eb;color:white;border:0}button:disabled{opacity:.5;cursor:default}
.hint{color:#64748b;font-size:14px;line-height:1.6}.status{min-height:24px;white-space:pre-wrap}
.editor:not([hidden]){display:grid;gap:12px;min-width:0}
.modes button[aria-pressed=false],.secondary{background:#e8eef8;color:#234675}
.modes{border-bottom:1px solid #e2e8f0;padding-bottom:14px}
#files{max-width:100%;box-sizing:border-box}
dialog{border:0;border-radius:14px;width:min(760px,85vw);color:inherit;padding:20px}
dialog::backdrop{background:#0f172a80}dialog h2,dialog p{margin:0 0 12px}
#preview{max-height:52vh;overflow:auto;margin-bottom:16px}
details{border-top:1px solid #e2e8f0;padding:10px 4px}
summary{cursor:pointer}pre{font:inherit;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere;padding:10px;margin:6px 0;background:#f4f6fb}
</style></head><body><main><a href="/">← 通关记录</a><h1>版本更新日志与发布管理</h1>
<section class="panel">
<div class="bar modes"><button type="button" id="singleMode" aria-pressed="true" aria-controls="singlePane">单个版本与发布</button>
<button type="button" id="batchMode" aria-pressed="false" aria-controls="batchPane">批量录入日志</button></div>
<div id="singlePane" class="editor">
<div class="bar"><label for="version">版本</label><select id="version"></select>
<button id="refresh" type="button">刷新版本</button><span id="kind" class="hint"></span></div>
<label for="notes">更新日志</label><textarea id="notes" maxlength="50000" placeholder="例如：修复多账号启动和窗口显示问题…"></textarea>
<div class="bar"><button id="save" type="button" disabled>保存此版本日志</button><button id="promote" type="button" disabled>转为正式版</button><span id="count" class="hint">0 / 50000</span></div>
<div class="hint">点击“转为正式版”会将所选版本和所有版本号更低的测试版一起转正。更高的测试版保持不变，已发布的正式版不会降级。</div>
</div>
<div id="batchPane" class="editor" hidden>
<label for="batchText">粘贴多个版本的更新日志</label>
<div class="hint">每个版本号单独一行，下方填写日志，可写多行。一次最多 50 个已归档版本，每版最多 50000 字。批量录入只修改日志，保留发布状态。</div>
<textarea id="batchText" placeholder="V5.0.7&#10;修复启动问题&#10;优化窗口显示&#10;&#10;V5.0.8&#10;修复配队问题"></textarea>
<label for="files">也可多选 UTF-8 日志文件</label>
<div class="bar"><input id="files" type="file" accept=".txt" multiple><button id="clearFiles" class="secondary" type="button">清除文件选择</button></div>
<div class="hint">文件名示例为 V5.0.7-release-notes.txt 或 V5.0.8.txt。文件和粘贴内容会一起录入，版本不能重复。</div>
<div class="bar"><button id="batchSave" type="button">批量保存日志</button><span class="hint">先核对版本和内容，确认后一次保存。</span></div>
</div>
<div class="bar"><label for="token">访问令牌</label><input id="token" type="password" autocomplete="off" placeholder="服务端配置了令牌时填写"></div>
<div class="hint">仅限服务器本机通过 http://127.0.0.1:端口/updates 访问。设置过服务端令牌时，预览、保存和转正均需填写令牌。</div>
<div id="status" class="status" role="status"></div></section></main>
<dialog id="batchDialog" aria-labelledby="previewTitle">
<h2 id="previewTitle">核对批量更新日志</h2><p id="previewSummary"></p>
<div id="preview"></div>
<form method="dialog" class="bar"><button value="cancel" class="secondary" autofocus>返回修改</button><button value="save" id="confirmBatch">确认保存</button></form>
</dialog><script>
const $=id=>document.getElementById(id), version=$('version'), notes=$('notes'), status=$('status');
let selected='', revision='', selectedChannel='', dirty=false, busy=false;
const message=(text,bad=false)=>{status.textContent=text;status.style.color=bad?'#b91c1c':'#166534'};
function controls(value){
  busy=value;$('save').disabled=value||!selected;$('promote').disabled=value||!selected||selectedChannel!=='beta';
  for(const id of ['refresh','version','notes','singleMode','batchMode','batchSave','batchText','files','clearFiles','token'])$(id).disabled=value;
}
async function request(path,options){const response=await fetch(path,options);const data=await response.json();if(!response.ok)throw new Error(data.error||'请求失败');return data}
const channelName=channel=>channel==='beta'?'测试版':'正式版';
function headers(){const value={'Content-Type':'application/json'};if($('token').value)value['X-API-Key']=$('token').value;return value}
async function loadVersion(value){const previous=selected;controls(true);try{const data=await request('/api/updates/notes/'+encodeURIComponent(value));selected=value;revision=data.revision;selectedChannel=data.channel;notes.value=data.notes;dirty=false;$('kind').textContent=channelName(selectedChannel);$('count').textContent=notes.value.length+' / 50000';message('正在编辑 V'+value+'（'+channelName(selectedChannel)+'）的更新日志。')}catch(error){version.value=previous;message(error.message,true)}finally{controls(false)}}
async function refresh(){if(dirty&&!confirm('当前日志尚未保存，是否放弃修改并刷新？'))return;controls(true);try{const data=await request('/api/updates/admin/versions');version.replaceChildren(...data.versions.map(row=>new Option('V'+row.version+' · '+channelName(row.channel),row.version)));if(!data.versions.length)throw new Error('暂无版本，请先把完整客户端ZIP放入client_versions，再刷新。');const wanted=data.versions.some(row=>row.version===selected)?selected:data.versions[0].version;version.value=wanted;await loadVersion(wanted)}catch(error){message(error.message,true)}finally{controls(false)}}
version.addEventListener('change',()=>{if(dirty&&!confirm('当前日志尚未保存，是否放弃修改并切换版本？')){version.value=selected;return}loadVersion(version.value)});
notes.addEventListener('input',()=>{dirty=true;$('count').textContent=notes.value.length+' / 50000'});
$('refresh').addEventListener('click',refresh);
async function saveNotes(){const data=await request('/api/updates/notes/'+encodeURIComponent(selected),{method:'POST',headers:headers(),body:JSON.stringify({notes:notes.value,revision})});revision=data.revision;dirty=false}
$('save').addEventListener('click',async()=>{if(busy||!selected)return;controls(true);try{await saveNotes();message('V'+selected+' 更新日志已保存，客户端检查该版本时会显示。')}catch(error){message(error.message,true)}finally{controls(false)}});
$('promote').addEventListener('click',async()=>{
  if(busy||!selected||selectedChannel!=='beta')return;
  controls(true);
  try{
    if(dirty)await saveNotes();
    const data=await request('/api/updates/promote/'+encodeURIComponent(selected),{method:'POST',headers:headers(),body:JSON.stringify({revision})});
    const changed=new Set(data.promoted_versions);
    selectedChannel=data.channel;
    $('kind').textContent=channelName(selectedChannel);
    for(const option of version.options){
      if(changed.has(option.value)||option.value===selected)option.textContent='V'+option.value+' · 正式版';
    }
    message(changed.size ? '已将 '+changed.size+' 个版本转为正式版，最高为 V'+selected+'。' : 'V'+selected+' 已是正式版。');
  }catch(error){message(error.message,true)}finally{controls(false)}
});
function switchMode(batch){
  $('singlePane').hidden=batch;$('batchPane').hidden=!batch;
  $('batchMode').setAttribute('aria-pressed',String(batch));$('singleMode').setAttribute('aria-pressed',String(!batch));
  message(batch?'':dirty?'当前版本有未保存的修改。':'');
}
$('singleMode').addEventListener('click',()=>switchMode(false));
$('batchMode').addEventListener('click',()=>switchMode(true));
$('clearFiles').addEventListener('click',()=>{$('files').value=''});
async function batchInput(){
  const files=Array.from($('files').files),text=$('batchText').value;
  if(!text.trim()&&!files.length)throw new Error('请先粘贴日志或选择文件。');
  if(files.length>50)throw new Error('一次最多选择 50 个文件。');
  if(files.reduce((sum,file)=>sum+file.size,0)>4*1024*1024)throw new Error('文件合计超过 4 MiB，请分批录入。');
  const input={text,files:[]};
  for(const file of files){
    try{input.files.push({name:file.name,text:new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer())})}
    catch(error){throw new Error(file.name+' 读取失败，请确认文件可读且为 UTF-8 编码。')}
  }
  return input;
}
function confirmBatch(items,changed){
  const dialog=$('batchDialog'),preview=$('preview');
  const overwritten=changed.filter(item=>item.notes).length;
  $('previewSummary').textContent='共 '+items.length+' 个版本，将保存 '+changed.length+' 个，其中覆盖已有日志 '+overwritten+' 个。展开各版本可对比内容。';
  $('confirmBatch').textContent='确认保存 '+changed.length+' 个版本';
  preview.replaceChildren();
  for(const item of items){
    const row=document.createElement('details'),title=document.createElement('summary');
    const state=item.notes===item.new_notes?'未变化，跳过':item.notes?'覆盖已有日志':'新增日志';
    title.textContent='V'+item.version+' · '+channelName(item.channel)+' · '+state+' · '+Array.from(item.new_notes).length+' 字';
    row.append(title);
    for(const [label,value] of [['新日志',item.new_notes],['原日志',item.notes]]){
      const block=document.createElement('pre');block.textContent=value||'（空）';row.append(label,block);
    }
    preview.append(row);
  }
  dialog.returnValue='';dialog.showModal();
  return new Promise(resolve=>dialog.addEventListener('close',()=>resolve(dialog.returnValue==='save'),{once:true}));
}
async function sendBatch(path,payload){
  const body=JSON.stringify(payload);
  if(new Blob([body]).size>4*1024*1024)throw new Error('批量日志请求超过 4 MiB，请分批录入。');
  return request('/api/updates/notes/batch'+path,{method:'POST',headers:headers(),body});
}
$('batchSave').addEventListener('click',async()=>{
  if(busy)return;
  controls(true);message('正在核对版本和日志…');
  try{
    const input=await batchInput();
    const {items}=await sendBatch('/preview',input);
    const changed=items.filter(item=>item.notes!==item.new_notes);
    if(!changed.length){message('全部 '+items.length+' 个版本的日志均相同，无需保存。');return}
    if(dirty&&items.some(item=>item.version===selected))throw new Error('V'+selected+' 有未保存的单条修改，请先切回单个版本保存或刷新。');
    if(!await confirmBatch(items,changed)){message('已取消，本批未保存。');return}
    message('正在保存…');
    const revisions=Object.fromEntries(items.map(item=>[item.version,item.revision]));
    const result=await sendBatch('',{...input,revisions});
    const current=result.items.find(item=>item.version===selected);
    if(current){
      revision=current.revision;notes.value=current.notes;selectedChannel=current.channel;
      $('kind').textContent=channelName(selectedChannel);$('count').textContent=notes.value.length+' / 50000';
    }
    $('batchText').value='';$('files').value='';
    const saved=result.saved_versions,skipped=result.unchanged_versions;
    message('已保存 '+saved.length+' 个版本（V'+saved.join('、V')+'）。'+(skipped.length?'未变化，已跳过 V'+skipped.join('、V')+'。':''));
  }catch(error){message(error.message,true)}finally{controls(false)}
});
window.addEventListener('beforeunload',event=>{if(dirty||$('batchText').value.trim()||$('files').files.length){event.preventDefault();event.returnValue=''}});refresh();
</script></body></html>'''


class Handler(BaseHTTPRequestHandler):
    server_version = f"LimingMazeBattleRecords/{APP_VERSION}"

    def _service(self):
        return self.server.service  # type: ignore[attr-defined]

    def _json(self, status: int, value: Any):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data))); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(data)

    def _authorized(self) -> bool:
        expected = self._service().token
        if not expected:
            return True
        supplied = self.headers.get("X-API-Key", "")
        if supplied.startswith("Bearer "):
            supplied = supplied[7:]
        supplied = supplied or self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        return secrets.compare_digest(supplied, expected)

    def _local_update_admin(self):
        try:
            host = urlsplit('http://' + self.headers.get('Host', '')).hostname
            origin = self.headers.get('Origin', '')
            same_origin = not origin or (urlsplit(origin).netloc == self.headers.get('Host', '')
                                        and urlsplit(origin).scheme in ('http', 'https'))
        except ValueError:
            host, same_origin = '', False
        forwarded = any(self.headers.get(name) for name in ('Forwarded', 'X-Forwarded-For', 'X-Real-IP'))
        if self.client_address[0] != '127.0.0.1' or host != '127.0.0.1' or not same_origin or forwarded:
            self._json(403, {'error': '版本管理仅允许在服务器本机通过 http://127.0.0.1:端口/updates 访问'})
            return False
        return True

    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path in ('/updates', '/updates/'):
            if not self._local_update_admin():
                return
            data = NOTES_HTML.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Frame-Options', 'DENY')
            self.end_headers()
            self.wfile.write(data)
            return
        if path == '/api/config-data':
            try:
                file = self._service().config_data_path
                if file.stat().st_size > MAX_DATA_BYTES:
                    raise ValueError('页面数据超过8 MiB')
                payload = validate_bundle(json.loads(file.read_text(encoding='utf-8-sig')))
                payload['updatedAt'] = file.stat().st_mtime
                self._json(200, payload)
            except (OSError, ValueError) as exc:
                self._json(503, {'error': '页面数据尚未发布或格式无效', 'detail': str(exc)})
            return
        if path.startswith('/api/updates/'):
            self._updates_get(path)
            return
        if path == "/":
            data = HTML.encode("utf-8"); self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
        if path in ("/health", "/healthz"):
            self._json(200, {"ok": True, "service": "liming-maze-battle-records"}); return
        if path == "/api/presets":
            try:
                file = self._service().presets_path
                if file.stat().st_size > MAX_BYTES:
                    raise ValueError("阵容文件超过2 MiB")
                teams = validate_presets(json.loads(file.read_text(encoding="utf-8-sig")))
                if not teams:
                    raise ValueError("服务器还没有发布阵容")
                self._json(200, {"schemaVersion": 1, "revision": fingerprint(teams),
                                 "updatedAt": file.stat().st_mtime, "preset_teams": teams})
            except (OSError, ValueError) as exc:
                self._json(503, {"error": "阵容文件不可用，请检查服务端 team_presets.json", "detail": str(exc)})
            return
        if path == "/api/summary":
            self._json(200, self._service().store.summary()); return
        if path == "/api/records/export":
            if not self._authorized():
                self._json(401, {"error": "unauthorized"}); return
            try:
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True,
                                 strict_parsing=True)
                if set(query) - {"after", "until", "limit"}:
                    raise ValueError("only after, until and limit are supported")
                values = {}
                for name, items in query.items():
                    if len(items) != 1 or not items[0] or any(
                            char not in "0123456789" for char in items[0]):
                        raise ValueError(f"{name} must be a single non-negative integer")
                    values[name] = int(items[0])
                self._json(200, self._service().store.export(**values))
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            return
        if path == "/api/records":
            query = parse_qs(urlsplit(self.path).query)
            rows = self._service().store.list(limit=(query.get("limit") or [200])[0], kind=(query.get("kind") or [""])[0], machine=(query.get("machine") or [""])[0], success=(query.get("success") or [""])[0])
            self._json(200, {"records": rows, "count": len(rows)}); return
        self._json(404, {"error": "not found"})

    def _updates_get(self, path):
        repository = self._service().updates
        if path == '/api/updates/import-status':
            if not self._local_update_admin():
                return
            importer = self._service().version_importer
            self._json(200, importer.status() if importer is not None else {'enabled': False, 'items': []})
            return
        try:
            if path == '/api/updates/admin/versions':
                if not self._local_update_admin():
                    return
                latest = {}
                for kind in ('stable', 'beta'):
                    try:
                        latest[kind] = repository.latest_version(kind)
                    except FileNotFoundError:
                        latest[kind] = None
                self._json(200, {'app': APP_ID, 'versions': repository.versions(), 'latest': latest})
                return
            if path.startswith('/api/updates/notes/'):
                if not self._local_update_admin():
                    return
                version = path.removeprefix('/api/updates/notes/')
                self._json(200, repository.notes(version))
                return
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, strict_parsing=True)
            if set(query) - {'current', 'channel'} or any(len(values) != 1 for values in query.values()):
                raise ValueError('只支持单个 current 和 channel 参数')
            channel = release_channel(query.get('channel', ['stable'])[0])
            current = query.get('current', [None])[0]
            if current is not None:
                version_key(current)
            if path == '/api/updates/latest':
                self._json(200, repository.manifest(current, channel=channel))
            elif path == '/api/updates/versions':
                self._json(200, {'schema': 1, 'app': APP_ID, 'channel': channel,
                                 'latest': repository.latest_version(channel), 'versions': repository.versions(channel)})
            elif path.startswith('/api/updates/versions/'):
                target = path.removeprefix('/api/updates/versions/')
                version_key(target)
                self._json(200, repository.manifest(current, target, channel=channel))
            elif path.startswith('/api/updates/packages/'):
                parts = path.removeprefix('/api/updates/packages/').split('/')
                if len(parts) != 3:
                    raise ValueError('增量包路径无效')
                target, base, name = parts
                if (target != canonical_version(target) or base != canonical_version(base)
                        or not re.fullmatch(r'[0-9a-f]{64}\.zip', name)):
                    raise ValueError('增量包名称无效')
                package = repository.package(target, base, expected_hash=name[:-4])
                with package.open('rb') as stream:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/zip')
                    self.send_header('Content-Length', str(package.stat().st_size))
                    self.send_header('Content-Disposition', f'attachment; filename="{name}"')
                    self.send_header('Cache-Control', 'public, max-age=31536000, immutable')
                    self.end_headers()
                    try:
                        while chunk := stream.read(256 * 1024):
                            self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
            else:
                self._json(404, {'error': '更新接口不存在'})
        except FileNotFoundError as exc:
            self._json(404, {'error': str(exc) if exc.strerror is None else '服务器尚未提供此版本或增量包'})
        except (ValueError, TypeError, KeyError, zipfile.BadZipFile) as exc:
            self._json(400, {'error': str(exc)})
        except OSError:
            self._json(503, {'error': '版本存档暂不可用，请检查服务端 updates 目录及写入权限'})

    def do_POST(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path.startswith(('/api/updates/notes/', '/api/updates/promote/')):
            if not self._local_update_admin():
                return
            if not self._authorized():
                self._json(401, {'error': '保存日志需要正确的服务端访问令牌'})
                return
            try:
                batch = path in ('/api/updates/notes/batch', '/api/updates/notes/batch/preview')
                size = int(self.headers.get('Content-Length', '-1'))
                maximum = 4 * 1024 * 1024 if batch else 256 * 1024
                if not 0 < size <= maximum or self.headers.get_content_type() != 'application/json':
                    raise ValueError('批量日志请求必须是最多 4 MiB 的 JSON' if batch else '日志请求必须是最多256 KiB的JSON')
                body = json.loads(self.rfile.read(size).decode('utf-8'))
                promote = path.startswith('/api/updates/promote/')
                if batch:
                    preview = path.endswith('/preview')
                    fields = {'text', 'files'} if preview else {'text', 'files', 'revisions'}
                    if (not isinstance(body, dict) or set(body) - fields
                            or not isinstance(body.get('files', []), list)):
                        raise ValueError('批量日志字段无效')
                    repository = self._service().updates
                    text, files = body.get('text', ''), body.get('files', [])
                    if preview:
                        result = {'items': repository.preview_notes_batch(text, files)}
                    else:
                        result = repository.set_notes_batch(text, files, expected_revisions=body.get('revisions'))
                elif not isinstance(body, dict) or set(body) - ({'revision'} if promote else {'notes', 'revision'}):
                    raise ValueError('日志字段无效')
                elif promote:
                    result = self._service().updates.promote(path.removeprefix('/api/updates/promote/'),
                        expected_revision=body.get('revision'))
                else:
                    result = self._service().updates.set_notes(path.removeprefix('/api/updates/notes/'),
                        body.get('notes'), expected_revision=body.get('revision'))
                self._json(200, result)
            except FileNotFoundError as exc:
                self._json(404, {'error': str(exc) if batch and str(exc).startswith('服务器未存档 V')
                                 else '该版本尚未归档，请先投放完整客户端ZIP'})
            except (ValueError, KeyError, UnicodeError) as exc:
                self._json(400, {'error': str(exc)})
            except OSError:
                self._json(503, {'error': '保存版本信息失败，请检查版本目录写入权限后重试'})
            return
        if urlsplit(self.path).path != "/api/records": self._json(404, {"error": "not found"}); return
        if not self._authorized(): self._json(401, {"error": "unauthorized"}); return
        try: length = int(self.headers.get("Content-Length", "-1"))
        except ValueError: length = -1
        if length < 1 or length > 8 * 1024 * 1024: self._json(413, {"error": "invalid body"}); return
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            records = value if isinstance(value, list) else [value]
            inserted = sum(1 for item in records if isinstance(item, Mapping) and self._service().store.insert(item))
        except (ValueError, UnicodeDecodeError, sqlite3.Error) as exc:
            self._json(400, {"error": str(exc)}); return
        self._json(201, {"ok": True, "inserted": inserted})

    def log_message(self, fmt, *args):
        return


class Service:
    def __init__(self, db: Path, token: str = "", presets_path=None, updates_path=None, config_data_path=None,
                 version_source=None, auto_import=False, scan_interval=10, auto_activate=True):
        self.store = RecordStore(db)
        self.token = token.strip()
        self.presets_path = Path(presets_path) if presets_path else _application_dir() / "team_presets.json"
        if updates_path is None:
            updates_path = server_settings(_application_dir())['updates_dir']
        else:
            updates_path = Path(updates_path).expanduser()
            if not updates_path.is_absolute():
                updates_path = _application_dir() / updates_path
        self.updates = UpdateRepository(updates_path)
        self.config_data_path = Path(config_data_path) if config_data_path else _application_dir() / 'config_data.json'
        if version_source is not None and not Path(version_source).is_absolute():
            version_source = _application_dir() / version_source
        self.version_importer = (VersionImporter(version_source or server_settings(_application_dir())['versions_dir'],
            self.updates, interval=scan_interval, auto_activate=auto_activate) if auto_import else None)

    def serve(self, host: str, port: int):
        server = ThreadingHTTPServer((host, port), Handler); server.service = self  # type: ignore[attr-defined]
        print(f"Dashboard: http://{host}:{port}/", flush=True)
        print(f"POST endpoint: http://{host}:{port}/api/records", flush=True)
        print(f"Preset sync: http://{host}:{port}/api/presets", flush=True)
        print(f"Database: {self.store.path}", flush=True)
        print(f"Presets file: {self.presets_path.resolve()}", flush=True)
        print(f"Client updates: http://{host}:{port}/api/updates/latest", flush=True)
        print(f"Version notes: http://127.0.0.1:{port}/updates", flush=True)
        print(f"Page data: http://{host}:{port}/api/config-data", flush=True)
        print(f"Version archive: {self.updates.root}", flush=True)
        if self.version_importer is not None:
            print(f"Client version drop folder: {self.version_importer.source_dir}", flush=True)
            self.version_importer.start()
        try:
            server.serve_forever()
        finally:
            if self.version_importer is not None:
                self.version_importer.stop()
            server.server_close()


def main():
    parser = argparse.ArgumentParser(description="EX/Boss 通关记录接收与网页管理服务")
    parser.add_argument("--host", default=os.environ.get("BATTLE_RECORDS_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("BATTLE_RECORDS_PORT", "15565")))
    parser.add_argument("--db", default=os.environ.get("BATTLE_RECORDS_DB") or
                        str(_application_dir() / "data" / "battle_records.sqlite3"))
    parser.add_argument("--token", default=os.environ.get("BATTLE_RECORDS_TOKEN", ""))
    parser.add_argument("--presets", default=os.environ.get("BATTLE_PRESETS_PATH") or None,
                        help="第4页导出的 team_presets.json；默认放在服务端程序旁，修改后立即生效")
    parser.add_argument('--settings', type=Path, help='服务端设置文件；默认读取EXE旁的 server_settings.json')
    parser.add_argument('--updates', type=Path, help='内部版本存档目录；相对路径从EXE目录计算')
    parser.add_argument('--versions-dir', type=Path, help='完整客户端ZIP或文件夹的自动识别目录')
    parser.add_argument('--no-auto-import', action='store_true', help='本次启动不扫描客户端版本目录')
    parser.add_argument('--config-data', type=Path, default=os.environ.get('LIMING_CONFIG_DATA') or _application_dir() / 'config_data.json',
                        help='第1/2/3/4/5/7/22/24页公开数据文件')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--publish-client', type=Path, help='导入客户端版本，保留全部旧版；完成后退出')
    actions.add_argument('--activate-version', help='将指定存档版本设为默认发布版本；完成后退出')
    actions.add_argument('--publish-data', type=Path, help='从指定客户端目录导出公开页面数据；完成后退出')
    parser.add_argument('--release-notes', default='程序与资源更新')
    parser.add_argument('--release-notes-file', type=Path)
    parser.add_argument('--no-activate', action='store_true', help='仅保存版本，不切换默认发布版本')
    parser.add_argument('--release-channel', choices=('stable', 'beta'), help='发布通道；默认读取客户端版本文件')
    args = parser.parse_args()
    try:
        storage = server_settings(_application_dir(), settings_file=args.settings, updates=args.updates,
                                  versions=args.versions_dir)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.publish_data:
        payload = validate_bundle(public_bundle(args.publish_data))
        atomic_json(args.config_data, payload)
        print(json.dumps({'file': str(args.config_data), 'datasets': list(payload['datasets']),
                          'revision': payload['revision']}, ensure_ascii=False), flush=True)
        return
    if args.publish_client or args.activate_version:
        repository = UpdateRepository(storage['updates_dir'])
        if args.publish_client:
            notes = args.release_notes_file.read_text(encoding='utf-8-sig') if args.release_notes_file else args.release_notes
            result = repository.publish(args.publish_client, notes=notes, activate=not args.no_activate, channel=args.release_channel)
        else:
            result = repository.activate(args.activate_version, args.release_channel)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        return
    Service(Path(args.db), args.token, args.presets, updates_path=storage['updates_dir'],
            config_data_path=args.config_data, version_source=storage['versions_dir'],
            auto_import=storage['auto_import'] and not args.no_auto_import,
            scan_interval=storage['scan_interval_seconds'], auto_activate=storage['auto_activate_latest']).serve(args.host, args.port)


if __name__ == "__main__":
    main()
