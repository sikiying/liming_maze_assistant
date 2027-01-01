# -*- coding: utf-8 -*-
"""Local, incremental analysis of EX/Boss battle lineups (standard library only).

The cache deliberately stores no raw request/response or login information.
``durationSeconds`` is the observed API lifecycle interval, not game battle time.
Only explicit successful outcomes contribute to lineup statistics.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
import hashlib
from itertools import combinations
import json
import math
from pathlib import Path
import sqlite3
from statistics import median
import sys
from typing import Any

from labyrinth_battle_records import extract_team, public_data
from cn_role_updates import CN_ANALYSIS_UNITS


_SCHEMA = """
CREATE TABLE IF NOT EXISTS analysis_records (
    record_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    stage_key TEXT NOT NULL,
    stage_label TEXT NOT NULL,
    machine_key TEXT NOT NULL,
    machine_label TEXT NOT NULL,
    success INTEGER,
    team_json TEXT NOT NULL,
    complete INTEGER NOT NULL,
    seconds REAL,
    stage_name TEXT,
    game_seconds REAL,
    wave_count INTEGER,
    auto_clear INTEGER
);
CREATE INDEX IF NOT EXISTS analysis_kind_stage ON analysis_records(kind, stage_key);
CREATE INDEX IF NOT EXISTS analysis_machine ON analysis_records(machine_key);
"""
_ID_FIELDS = ("unitId", "unit_id", "dbUnitId", "db_unit_id", "originalUnitId",
              "original_unit_id", "characterId", "character_id", "unit", "id")
_TEAM_FIELDS = ("team", "unit_id_list", "unitIdList", "unit_list", "unitList",
                "member_list", "memberList", "party", "deck", "deck_list", "deckList",
                "unit_id_array", "unitIdArray", "unit_ids", "unitIds",
                "member_unit_list", "memberUnitList", "battle_unit_list", "battleUnitList",
                "unit_data_list", "unitDataList", "selected_unit_list", "selectedUnitList")
_DECORATIONS = {"receivedat", "uploadedat", "importedat", "sourcefile", "sourcepath",
                "serverreceivedat", "uploadattempts", "lastuploadat"}
_ATTRIBUTES = ("火", "水", "风", "光", "暗")
_PROFESSIONS = {"输出", "破防", "增益", "弱体", "充能", "治疗", "坦克", "干扰"}
_ATTRIBUTE_ORDER = {value: index for index, value in enumerate((*_ATTRIBUTES, "混合属性", "未知属性"))}
_DAMAGE_ORDER = {value: index for index, value in enumerate(("物理", "法术", "混合", "无参判角色", "未知类型"))}


def _text(value: Any) -> str:
    return str(value).strip() if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def _positive_id(value: Any) -> int | None:
    """Normalize numeric spelling, never guess a character's base/variant ID."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(value)
        if isinstance(value, float) and (not math.isfinite(value) or value != number):
            return None
        return number if number > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _result(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)) and value in (0, 1):
        return int(value)
    if isinstance(value, str):
        value = value.strip().lower()
        if value in ("true", "1"):
            return 1
        if value in ("false", "0"):
            return 0
    return None


def _walk(value: Any):
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk(item)


def _first_id(record: Mapping, fields: tuple[str, ...]) -> int | None:
    for row in _walk(record):
        for field in fields:
            parsed = _positive_id(row.get(field))
            if parsed is not None:
                return parsed
    return None


def _member(item: Any) -> dict | None:
    if isinstance(item, Mapping):
        unit_id = next((_positive_id(item.get(key)) for key in _ID_FIELDS
                        if _positive_id(item.get(key)) is not None), None)
        name = next((_text(item.get(key)) for key in ("name", "unitName", "characterName")
                     if _text(item.get(key))), "")
    else:
        unit_id, name = _positive_id(item), ""
    return {"unitId": unit_id, "name": name} if unit_id else None


def _team(record: Mapping) -> tuple[list[dict], bool]:
    # A declared top-level team is authoritative; do not accidentally mix in
    # opponents/reward units from a response when its members are incomplete.
    direct = record.get("team")
    if isinstance(direct, list) and direct:
        if len(direct) > 5:
            raise ValueError("队伍人数超过五人")
        candidates = [direct]
    else:
        candidates = []
        containers = [record]
        containers.extend(record.get(field) for field in
                          ("finishRequest", "startRequest", "request", "finishResponse", "startResponse", "response"))
        for container in containers:
            rows = [record] if container is record else _walk(container)
            for row in rows:
                for key in _TEAM_FIELDS:
                    raw = row.get(key)
                    if isinstance(raw, (list, tuple)) and raw:
                        candidates.append(raw)
                    elif isinstance(raw, Mapping) and raw:
                        candidates.append(list(raw.values()))
        if not candidates:
            fallback = extract_team(record)
            candidates = [fallback] if fallback else []
    best: list[dict] = []
    complete = False
    for raw in candidates:
        if len(raw) > 5:
            continue
        parsed = [member for item in raw if (member := _member(item)) is not None]
        unique = {item["unitId"]: item for item in parsed}
        members = sorted(unique.values(), key=lambda item: item["unitId"])
        candidate_complete = len(raw) == len(parsed) == len(unique) == 5
        if (candidate_complete, len(members)) > (complete, len(best)):
            best, complete = members, candidate_complete
    return best, complete


def _fingerprint(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _fingerprint(item) for key, item in value.items()
                if str(key).lower().replace("_", "").replace("-", "") not in _DECORATIONS}
    if isinstance(value, (list, tuple)):
        return [_fingerprint(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _seconds(record: Mapping) -> float | None:
    # Missing starts produce a synthetic zero in historical collector output.
    value = record.get("durationSeconds")
    if value is None and record.get("startedAt") is not None and record.get("finishedAt") is not None:
        try:
            value = float(record["finishedAt"]) - float(record["startedAt"])
        except (TypeError, ValueError, OverflowError):
            return None
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _stage_name_from_label(label: str) -> str:
    """Recover the display name from historical cache labels."""
    parts = label.split(" · ", 1)
    return parts[-1].rsplit(" · ", 1)[0] if len(parts) > 1 else label


def _integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
        return number if math.isfinite(float(value)) and float(value) == number else None
    except (TypeError, ValueError, OverflowError):
        return None


def _game_seconds(record: Mapping, kind: str, limit: float | None,
                  team: list[dict], complete: bool) -> tuple[float | None, int | None, int | None]:
    """Extract game-clock time only from known finish fields (milliseconds).

    Multi-team Boss victories cannot be attributed to the cached first team.
    ``auto_clear`` is a game mode integer (observed as 0 and 3), so preserve
    its value without treating a nonzero value as evidence of a skipped fight.
    """
    payload = record.get("finishRequest")
    if not isinstance(payload, Mapping) or not payload:
        payload = record.get("request")
    if not isinstance(payload, Mapping):
        payload = {}
    auto_clear = _integer(payload.get("auto_clear"))
    wave_count = 1 if kind == "ex" else None
    remain = payload.get("remain_time") if kind == "ex" else None
    if kind == "boss":
        waves = payload.get("wave_result_list")
        if isinstance(waves, list):
            wave_count = len(waves)
            if wave_count != 1 or not isinstance(waves[0], Mapping):
                return None, wave_count, auto_clear
            wave = waves[0]
            if "wave_num" in wave and _integer(wave.get("wave_num")) != 1:
                return None, wave_count, auto_clear
            wave_units = wave.get("unit_info_list")
            if not isinstance(wave_units, list):
                return None, wave_count, auto_clear
            members = [_member(unit) for unit in wave_units]
            if (len(members) != 5 or any(member is None for member in members)
                    or {member["unitId"] for member in members if member is not None}
                    != {member["unitId"] for member in team}):
                return None, wave_count, auto_clear
            remain = wave.get("remain_time")
    if not complete or limit is None or isinstance(remain, bool):
        return None, wave_count, auto_clear
    try:
        milliseconds = float(remain)
        seconds = float(limit) - milliseconds / 1000.0
        if (math.isfinite(milliseconds) and 0 <= milliseconds <= float(limit) * 1000
                and math.isfinite(seconds) and seconds > 0):
            return round(seconds, 6), wave_count, auto_clear
    except (TypeError, ValueError, OverflowError):
        pass
    return None, wave_count, auto_clear


class _JSONStream:
    """Decode array items without holding a full JSON export in memory."""
    def __init__(self, stream):
        self.stream, self.buffer, self.pos, self.eof = stream, "", 0, False
        self.decoder = json.JSONDecoder()

    def fill(self):
        self.buffer = self.buffer[self.pos:]
        self.pos = 0
        chunk = self.stream.read(65536)
        self.eof = not chunk
        self.buffer += chunk

    def peek(self):
        while True:
            while self.pos < len(self.buffer) and self.buffer[self.pos].isspace():
                self.pos += 1
            if self.pos < len(self.buffer):
                return self.buffer[self.pos]
            if self.eof:
                return ""
            self.fill()

    def expect(self, token):
        if self.peek() != token:
            raise ValueError("JSON 结构不完整或格式错误")
        self.pos += 1

    def value(self):
        self.peek()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer, self.pos)
                if end == len(self.buffer) and not self.eof:
                    self.fill()
                    continue
                self.pos = end
                return value
            except json.JSONDecodeError as exc:
                if self.eof:
                    raise ValueError("JSON 内容格式错误") from exc
                self.fill()

    def array(self):
        self.expect("[")
        if self.peek() == "]":
            self.pos += 1
            return
        while True:
            yield self.value()
            token = self.peek()
            if token == "]":
                self.pos += 1
                return
            self.expect(",")

    def records(self):
        if self.peek() == "[":
            yield from self.array()
        elif self.peek() == "{":
            self.expect("{")
            found = False
            single = {}
            if self.peek() != "}":
                while True:
                    key = self.value()
                    if not isinstance(key, str):
                        raise ValueError("JSON 对象的字段名必须是字符串")
                    self.expect(":")
                    if key == "records":
                        if found:
                            raise ValueError("JSON 中 records 字段重复")
                        found = True
                        yield from self.array()
                    else:
                        single[key] = self.value()
                    if self.peek() == "}":
                        break
                    self.expect(",")
            self.expect("}")
            if not found:
                if any(key in single for key in ("kind", "questId", "quest_id", "enemyId", "enemy_id", "team", "startRequest", "success")):
                    yield single
                else:
                    raise ValueError("JSON 应为战斗记录、记录数组或包含 records 数组的对象")
        else:
            raise ValueError("JSON 应为战斗记录、记录数组或包含 records 数组的对象")
        if self.peek():
            raise ValueError("JSON 结尾存在多余内容")


class AnalysisStore:
    """Incremental local cache; methods use separate connections for UI workers."""
    def __init__(self, path: Path, catalog_path: Path | None = None,
                 quest_times_path: Path | None = None):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._connect() as db:
                db.executescript(_SCHEMA)
                columns = {row[1] for row in db.execute("PRAGMA table_info(analysis_records)")}
                for column, sql_type in (("stage_name", "TEXT"), ("game_seconds", "REAL"),
                                         ("wave_count", "INTEGER"), ("auto_clear", "INTEGER")):
                    if column not in columns:
                        db.execute(f"ALTER TABLE analysis_records ADD COLUMN {column} {sql_type}")
                for record_id, stage_label in db.execute(
                        "SELECT record_id, stage_label FROM analysis_records WHERE stage_name IS NULL OR stage_name=''"
                ).fetchall():
                    db.execute("UPDATE analysis_records SET stage_name=? WHERE record_id=?",
                               (_stage_name_from_label(stage_label), record_id))
                # EX is a single team by definition. Historical Boss caches
                # need their original payload to establish the team count.
                db.execute("UPDATE analysis_records SET wave_count=1 WHERE kind='ex' AND wave_count IS NULL")
        except sqlite3.Error as exc:
            raise ValueError(f"无法打开本地分析缓存：{exc}") from exc
        self.names: dict[int, str] = {}
        self.quest_info: dict[int, dict] = {}
        roots = [Path(__file__).resolve().parent]
        if getattr(sys, "frozen", False):
            roots.insert(0, Path(sys.executable).resolve().parent)
        for root in reversed(roots):
            try:
                payload = json.loads((root / "priwiki_character_names.json").read_text(encoding="utf-8-sig"))
                for key, name in payload.get("names", {}).items():
                    if _positive_id(key) and _text(name):
                        self.names[_positive_id(key)] = _text(name)
            except (OSError, ValueError, TypeError, AttributeError):
                pass
            for relative in ("battle_quests.json", "config/battle_quests.json"):
                try:
                    payload = json.loads((root / relative).read_text(encoding="utf-8-sig"))
                    for row in payload.get("battle_quest_mappings", []):
                        if not isinstance(row, Mapping):
                            continue
                        for field in ("quest_ids", "enemy_ids"):
                            for key in row.get(field, []):
                                if _positive_id(key):
                                    self.quest_info[_positive_id(key)] = dict(row)
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
        self.unit_catalog: dict[int, dict] = {}
        # A file next to the packaged executable may be updated independently.
        # Older caches hold only team IDs, so classifications always use the
        # current catalog without requiring a cache migration or reimport.
        catalog_paths = ([Path(catalog_path).expanduser().resolve()] if catalog_path is not None
                         else [root / "config" / "battle_analysis_units.json" for root in roots])
        for candidate in catalog_paths:
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8-sig"))
                if (not isinstance(payload, Mapping) or payload.get("schemaVersion") != 1
                        or not isinstance(payload.get("units"), Mapping)):
                    continue
                for key, entry in payload["units"].items():
                    unit_id = _positive_id(key)
                    if unit_id is None or not isinstance(entry, Mapping):
                        continue
                    self.unit_catalog[unit_id] = {
                        "attribute": _text(entry.get("attribute")),
                        "attackType": _text(entry.get("attackType")),
                        "profession": _text(entry.get("profession")),
                    }
                    if _text(entry.get("name")):
                        self.names.setdefault(unit_id, _text(entry["name"]))
                break
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        if catalog_path is None:
            for unit_id, entry in CN_ANALYSIS_UNITS.items():
                self.unit_catalog.setdefault(unit_id, {key: entry[key] for key in ("attribute", "attackType", "profession")})
                self.names.setdefault(unit_id, entry["name"])
        self.quest_limits: dict[int, float] = {}
        times_paths = ([Path(quest_times_path).expanduser().resolve()] if quest_times_path is not None
                       else [root / "config" / "battle_analysis_quest_times.json" for root in roots])
        for candidate in times_paths:
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8-sig"))
                if (not isinstance(payload, Mapping) or payload.get("schemaVersion") != 1
                        or not isinstance(payload.get("questLimitSeconds"), Mapping)):
                    continue
                for key, value in payload["questLimitSeconds"].items():
                    quest_id = _positive_id(key)
                    if quest_id is None or isinstance(value, bool):
                        continue
                    try:
                        limit = float(value)
                        if math.isfinite(limit) and limit > 0:
                            self.quest_limits[quest_id] = limit
                    except (TypeError, ValueError, OverflowError):
                        continue
                break
            except (OSError, ValueError, TypeError, AttributeError):
                pass

    def classify_team(self, team: list, complete: bool) -> tuple[str, str]:
        """Return the team's majority attribute and participating damage types.

        A known, complete five-person team is required. Only tank and healer
        professions are excluded from damage classification; support roles
        participate using their catalog attack type. Missing metadata remains
        unknown instead of being inferred from a name, ID, or other members.
        """
        members = [_member(member) for member in team]
        if (not complete or len(members) != 5 or any(member is None for member in members)
                or len({member["unitId"] for member in members if member is not None}) != 5):
            return "未知属性", "未知类型"
        entries = [self.unit_catalog.get(member["unitId"], {}) for member in members]
        attributes = [entry.get("attribute") for entry in entries]
        attribute = "未知属性"
        if all(value in _ATTRIBUTES for value in attributes):
            majority, count = Counter(attributes).most_common(1)[0]
            attribute = majority if count >= 3 else "混合属性"
        if any(entry.get("profession") not in _PROFESSIONS for entry in entries):
            return attribute, "未知类型"
        participants = [entry for entry in entries if entry["profession"] not in {"坦克", "治疗"}]
        if not participants:
            return attribute, "无参判角色"
        attack_types = {entry.get("attackType") for entry in participants}
        if not attack_types <= {"physical", "magic"}:
            return attribute, "未知类型"
        damage_type = ("混合" if len(attack_types) == 2
                       else "物理" if "physical" in attack_types else "法术")
        return attribute, damage_type

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _normalize(self, raw: Any) -> tuple:
        if not isinstance(raw, Mapping) or not any(key in raw for key in
                ("kind", "questId", "quest_id", "enemyId", "enemy_id", "team", "startRequest", "success")):
            raise ValueError("不是战斗记录")
        record = public_data(raw)
        quest = _first_id(record, ("questId", "quest_id", "battleQuestId", "battle_quest_id"))
        enemy = _first_id(record, ("enemyId", "enemy_id", "battleEnemyId", "battle_enemy_id"))
        info = self.quest_info.get(quest) or self.quest_info.get(enemy) or {}
        mapped_kind = _text(info.get("kind")).lower()
        kind = mapped_kind if mapped_kind in {"ex", "boss"} else _text(record.get("kind")).lower() or "unknown"
        name = _text(record.get("stageName")) or _text(record.get("bossName")) or _text(info.get("name"))
        if quest:
            stage_key, identifier = f"{kind}:quest:{quest}", f"quest={quest}"
        elif enemy:
            stage_key, identifier = f"{kind}:enemy:{enemy}", f"enemy={enemy}"
        elif name:
            stage_key, identifier = f"{kind}:name:{name}", "无关卡 ID"
        else:
            stage_key, identifier = f"{kind}:unknown", "无关卡 ID"
        kind_label = {"ex": "EX", "boss": "Boss", "unknown": "未知类型"}.get(kind, kind)
        stage_label = f"{kind_label} · {name or '未知关卡'} · {identifier}"
        machine_id = _text(record.get("machineId"))
        machine_name = _text(record.get("machineName"))
        machine_key = json.dumps([machine_name, machine_id], ensure_ascii=False, separators=(",", ":"))
        machine_label = f"{machine_name} ({machine_id})" if machine_name and machine_id else machine_name or machine_id or "未知机器"
        team, complete = _team(record)
        game_seconds, wave_count, auto_clear = _game_seconds(
            record, kind, self.quest_limits.get(quest or enemy), team, complete)
        stage_name = _text(info.get("name")) or name or "未知关卡"
        record_id = _text(record.get("recordId"))
        if not record_id:
            content = json.dumps(_fingerprint(record), sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            record_id = "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()
        return (record_id, kind, stage_key, stage_label, machine_key, machine_label,
                _result(record.get("success")), json.dumps(team, ensure_ascii=False, separators=(",", ":")),
                int(complete), _seconds(record), stage_name, game_seconds, wave_count, auto_clear)

    def import_records(self, records: Iterable) -> dict:
        stats = {"seen": 0, "imported": 0, "duplicates": 0, "invalid": 0}
        try:
            with self._connect() as db:
                for raw in records:
                    stats["seen"] += 1
                    try:
                        values = self._normalize(raw)
                    except (ValueError, TypeError, OverflowError, RecursionError):
                        stats["invalid"] += 1
                        continue
                    result = db.execute("""INSERT OR IGNORE INTO analysis_records
                        (record_id, kind, stage_key, stage_label, machine_key, machine_label,
                         success, team_json, complete, seconds, stage_name, game_seconds, wave_count, auto_clear)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values)
                    stats["imported" if result.rowcount else "duplicates"] += 1
                    if not result.rowcount:
                        db.execute("""UPDATE analysis_records SET
                            stage_name=COALESCE(NULLIF(stage_name,''),?),
                            game_seconds=COALESCE(game_seconds,?),
                            wave_count=COALESCE(wave_count,?),
                            auto_clear=COALESCE(auto_clear,?)
                            WHERE record_id=?""", (*values[10:], values[0]))
        except sqlite3.Error as exc:
            raise ValueError(f"本地分析缓存写入失败：{exc}") from exc
        return stats

    def _read_path(self, path: Path):
        if path.is_dir():
            found = False
            for candidate in path.rglob("ex_boss_battle_records.jsonl"):
                if candidate.is_file():
                    found = True
                    yield from self._read_path(candidate)
            if not found:
                raise ValueError("目录中没有找到 ex_boss_battle_records.jsonl；请选择记录文件或其所在目录")
            return
        if not path.is_file():
            raise ValueError(f"找不到数据文件：{path}")
        if path.name.endswith((".pending.jsonl", ".upload-state.json")):
            raise ValueError("这是上传队列或上传状态文件，请选择 ex_boss_battle_records.jsonl 原始记录")
        suffix = path.suffix.lower()
        try:
            with path.open("rb") as stream:
                is_sqlite = stream.read(16) == b"SQLite format 3\x00"
            if is_sqlite or suffix in {".db", ".sqlite", ".sqlite3"}:
                source = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
                try:
                    tables = [row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
                    found = False
                    for table in tables:
                        quoted = '"' + table.replace('"', '""') + '"'
                        columns = [row[1] for row in source.execute(f"PRAGMA table_info({quoted})")]
                        if "record_json" not in columns:
                            continue
                        found = True
                        for (payload,) in source.execute(f"SELECT record_json FROM {quoted}"):
                            try:
                                yield json.loads(payload)
                            except (ValueError, TypeError, UnicodeError):
                                yield None
                    if not found:
                        raise ValueError("数据库中没有 record_json 记录列，请选择服务器 battle_records 数据库")
                finally:
                    source.close()
            elif suffix == ".jsonl":
                with path.open("r", encoding="utf-8-sig") as stream:
                    for line in stream:
                        if not line.strip():
                            continue
                        try:
                            yield json.loads(line)
                        except (ValueError, TypeError):
                            yield None
            elif suffix == ".json":
                with path.open("r", encoding="utf-8-sig") as stream:
                    yield from _JSONStream(stream).records()
            else:
                raise ValueError("支持 SQLite 数据库、JSONL 或 JSON 记录导出文件")
        except (OSError, UnicodeError, sqlite3.Error) as exc:
            raise ValueError(f"数据文件读取失败（{path.name}）：{exc}") from exc

    def import_path(self, path: Path) -> dict:
        return self.import_records(self._read_path(Path(path).expanduser().resolve()))

    def count(self) -> int:
        with self._connect() as db:
            return db.execute("SELECT COUNT(*) FROM analysis_records").fetchone()[0]

    def choices(self) -> dict:
        with self._connect() as db:
            stages = db.execute("SELECT stage_key, MAX(stage_label) FROM analysis_records GROUP BY stage_key ORDER BY MAX(stage_label)").fetchall()
            machines = db.execute("SELECT machine_key, MAX(machine_label) FROM analysis_records GROUP BY machine_key ORDER BY MAX(machine_label)").fetchall()
        return {"stages": stages, "machines": machines}

    def speed_records(self, kind: str = "", stage: str = "", machine: str = "",
                      attribute: str = "", damage_type: str = "") -> list[dict]:
        """Return complete successful lineups with separate API/game clocks.

        Missing clocks and multi-team Boss rows are retained so exporters can
        explain exclusions instead of silently substituting another metric.
        Raw API payloads, account details and machine display names stay out.
        """
        clauses, params = ["success=1", "complete=1"], []
        for column, value in (("kind", kind), ("stage_key", stage), ("machine_key", machine)):
            if value:
                clauses.append(f"{column}=?")
                params.append(value)
        query = """SELECT record_id, kind, stage_key, stage_name, stage_label, machine_key,
                          team_json, seconds, game_seconds, wave_count, auto_clear
                   FROM analysis_records WHERE """ + " AND ".join(clauses) + " ORDER BY record_id"
        result = []
        with self._connect() as db:
            for (record_id, row_kind, stage_key, stage_name, stage_label, machine_key,
                 team_json, seconds, game_seconds, wave_count, auto_clear) in db.execute(query, params):
                team = json.loads(team_json)
                team_attribute, team_damage = self.classify_team(team, True)
                if ((attribute and team_attribute != attribute)
                        or (damage_type and team_damage != damage_type)):
                    continue
                stage_info = {}
                if ":quest:" in stage_key or ":enemy:" in stage_key:
                    stage_info = self.quest_info.get(_positive_id(stage_key.rsplit(":", 1)[-1]), {})
                result.append({
                    "recordId": record_id, "kind": row_kind, "stage": stage_key,
                    "stageName": (_text(stage_info.get("name")) or stage_name
                                  or _stage_name_from_label(stage_label)),
                    "attribute": team_attribute, "damageType": team_damage,
                    "team": [{"unitId": member["unitId"],
                              "name": member.get("name") or self.names.get(member["unitId"], "")}
                             for member in team],
                    "seconds": seconds, "gameSeconds": game_seconds,
                    "waveCount": wave_count, "autoClear": auto_clear, "machine": machine_key,
                })
        return result

    def analyze(self, kind: str = "", stage: str = "", machine: str = "", min_count: int = 3,
                min_share: float = 0.0, attribute: str = "", damage_type: str = "") -> dict:
        min_count = max(1, int(min_count))
        min_share = float(min_share)
        if not math.isfinite(min_share) or not 0 <= min_share <= 1:
            raise ValueError("最低占比应为 0 到 1 之间的数值")
        clauses, params = [], []
        for column, value in (("kind", kind), ("stage_key", stage), ("machine_key", machine)):
            if value:
                clauses.append(f"{column}=?")
                params.append(value)
        query = "SELECT kind, stage_key, stage_label, machine_key, success, team_json, complete, seconds FROM analysis_records"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        summary = {key: 0 for key in ("total", "success", "failed", "unknown", "withTeam", "completeTeams", "missingTeam", "machines", "stages")}
        all_machines, all_stages, stage_labels, stage_denominators = set(), set(), {}, Counter()
        buckets: list[dict] = [{}, {}, {}, {}]
        classification_buckets: dict[tuple[str, str, str], dict] = {}
        names = dict(self.names)
        with self._connect() as db:
            for _, stage_key, stage_label, machine_key, success, team_json, complete, seconds in db.execute(query, params):
                team = json.loads(team_json)
                team_attribute, team_damage = self.classify_team(team, bool(complete))
                if ((attribute and team_attribute != attribute)
                        or (damage_type and team_damage != damage_type)):
                    continue
                summary["total"] += 1
                all_machines.add(machine_key)
                all_stages.add(stage_key)
                stage_labels[stage_key] = stage_label
                if success != 1:
                    summary["failed" if success == 0 else "unknown"] += 1
                    continue
                summary["success"] += 1
                if not team:
                    summary["missingTeam"] += 1
                    continue
                summary["withTeam"] += 1
                stage_denominators[stage_key] += 1
                ids = tuple(sorted({member["unitId"] for member in team}))
                for member in team:
                    if member.get("name") and member["unitId"] not in names:
                        names[member["unitId"]] = member["name"]
                if complete:
                    summary["completeTeams"] += 1
                classification = classification_buckets.setdefault(
                    (team_attribute, team_damage, stage_key),
                    {"count": 0, "machines": set(), "teams": set(), "seconds": []})
                classification["count"] += 1
                classification["machines"].add(machine_key)
                if complete:
                    classification["teams"].add(ids)
                if seconds is not None:
                    classification["seconds"].append(seconds)
                for index, size in enumerate((1, 2, 3, 5)):
                    if size == 5 and not complete:
                        continue
                    for group in combinations(ids, size):
                        bucket = buckets[index].setdefault(group, {"count": 0, "machines": set(), "stages": set(), "seconds": [], "per_stage": {}})
                        bucket["count"] += 1
                        bucket["machines"].add(machine_key)
                        bucket["stages"].add(stage_key)
                        if seconds is not None:
                            bucket["seconds"].append(seconds)
                        if size != 5:
                            per = bucket["per_stage"].setdefault(stage_key, {"count": 0, "machines": set(), "seconds": []})
                            per["count"] += 1
                            per["machines"].add(machine_key)
                            if seconds is not None:
                                per["seconds"].append(seconds)
        summary["machines"], summary["stages"] = len(all_machines), len(all_stages)

        def label(group):
            return " + ".join(f"{names[unit]} ({unit})" if unit in names else str(unit) for unit in group)

        def row(group, bucket, denominator):
            return {"label": label(group), "count": bucket["count"],
                    "share": bucket["count"] / denominator if denominator else 0.0,
                    "machines": len(bucket["machines"]), "stages": len(bucket["stages"]),
                    "medianSeconds": median(bucket["seconds"]) if bucket["seconds"] else None}

        result = {"summary": summary}
        for name, bucket in zip(("roles", "pairs", "triples", "teams"), buckets):
            denominator = summary["completeTeams" if name == "teams" else "withTeam"]
            rows = [row(group, aggregate, denominator) for group, aggregate in bucket.items()
                    if aggregate["count"] >= min_count and denominator
                    and aggregate["count"] / denominator >= min_share]
            result[name] = sorted(rows, key=lambda item: (-item["count"], item["label"]))
        cross = []
        for type_name, bucket in zip(("角色", "双人", "三人"), buckets):
            for group, aggregate in bucket.items():
                qualified = {key: value for key, value in aggregate["per_stage"].items()
                             if value["count"] >= min_count
                             and value["count"] / stage_denominators[key] >= min_share}
                if len(qualified) < 2:
                    continue
                combined = {"count": sum(value["count"] for value in qualified.values()),
                            "machines": set().union(*(value["machines"] for value in qualified.values())),
                            "stages": set(qualified),
                            "seconds": [seconds for value in qualified.values() for seconds in value["seconds"]]}
                item = row(group, combined, summary["withTeam"])
                item["type"] = type_name
                item["detail"] = "；".join(f"{stage_labels[key]}：{value['count']}/{stage_denominators[key]} 次"
                                          for key, value in sorted(qualified.items(), key=lambda pair: stage_labels[pair[0]]))
                cross.append(item)
        result["crossStage"] = sorted(cross, key=lambda item: (-item["stages"], -item["count"], item["type"], item["label"]))
        denominator = summary["withTeam"]
        classifications = []
        for (team_attribute, team_damage, stage_key), aggregate in classification_buckets.items():
            if (aggregate["count"] < min_count or not denominator
                    or aggregate["count"] / denominator < min_share):
                continue
            classifications.append({
                "attribute": team_attribute, "damageType": team_damage,
                "stage": stage_key, "stageLabel": stage_labels[stage_key], "label": stage_labels[stage_key],
                "count": aggregate["count"], "share": aggregate["count"] / denominator,
                "teams": len(aggregate["teams"]), "machines": len(aggregate["machines"]), "stages": 1,
                "medianSeconds": median(aggregate["seconds"]) if aggregate["seconds"] else None,
            })
        result["classifications"] = sorted(classifications, key=lambda item: (
            _ATTRIBUTE_ORDER[item["attribute"]], _DAMAGE_ORDER[item["damageType"]], item["stage"]))
        return result

    def close(self):
        """No persistent connection is held; provided for GUI shutdown hooks."""
