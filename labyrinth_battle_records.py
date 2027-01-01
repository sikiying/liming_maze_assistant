# -*- coding: utf-8 -*-
"""Save scrubbed EX/Boss battle records to the local append-only JSONL history."""

from __future__ import annotations

import json
import os
import platform
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional


def _application_dir() -> Path:
    # Frozen modules live in _internal (or a temporary _MEI folder), while
    # editable configuration is shipped beside the executable.
    if os.environ.get('LIMING_MAZE_USER_DATA_DIR'):
        return Path(os.environ['LIMING_MAZE_USER_DATA_DIR']).expanduser().resolve()
    return Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent


def _load_battle_quest_info() -> dict[int, dict[str, str]]:
    path = _application_dir() / "config" / "battle_quests.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return {}
    result: dict[int, dict[str, str]] = {}
    for row in payload.get("battle_quest_mappings", []) if isinstance(payload, Mapping) else []:
        if not isinstance(row, Mapping):
            continue
        kind = str(row.get("kind", "")).strip().lower()
        if kind not in {"ex", "boss"}:
            continue
        name = str(row.get("name", "")).strip()
        for field in ("quest_ids", "enemy_ids"):
            values = row.get(field, [])
            if isinstance(values, list):
                for value in values:
                    parsed = _int(value)
                    if parsed is not None:
                        result[parsed] = {"kind": kind, "name": name}
    return result


_BATTLE_QUEST_INFO: Optional[dict[int, dict[str, str]]] = None


PRIVATE_KEYS = {
    "sid", "viewer_id", "viewerid", "session_id", "access_token",
    "authorization", "cookie", "set-cookie", "token", "refresh_token",
}


def _key_text(key: Any) -> str:
    return key.decode("utf-8", errors="replace") if isinstance(key, bytes) else str(key)


def public_data(value: Any) -> Any:
    """Recursively remove transport/session secrets and normalise mappings."""
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            name = _key_text(key)
            if name.lower() in PRIVATE_KEYS:
                continue
            result[name] = public_data(item)
        return result
    if isinstance(value, (list, tuple)):
        return [public_data(item) for item in value]
    if isinstance(value, bytes):
        return {"bytesHex": value.hex()}
    return value


def _walk(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _int(value: Any) -> Optional[int]:
    try:
        if value is None or isinstance(value, bool):
            return None
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _first_int(value: Any, keys: tuple[str, ...]) -> Optional[int]:
    wanted = {str(key).lower() for key in keys}
    for mapping in _walk(value):
        for key in keys:
            parsed = _int(mapping.get(key))
            if parsed is not None:
                return parsed
        # Decoded PCR payloads from older clients occasionally use a different
        # spelling/case for the same field.  Matching normalized key names
        # keeps classification independent of that wrapper detail.
        for actual, item in mapping.items():
            if str(actual).lower() in wanted:
                parsed = _int(item)
                if parsed is not None:
                    return parsed
    return None


def _unit_id(item: Any) -> Optional[int]:
    if isinstance(item, Mapping):
        for key in (
            "unit_id", "unitId", "db_unit_id", "dbUnitId", "original_unit_id", "originalUnitId",
            "character_id", "characterId", "unit", "unit_id_value", "id",
        ):
            parsed = _int(item.get(key))
            if parsed is not None and parsed > 0:
                return parsed
        wanted = {"unit_id", "unitid", "db_unit_id", "dbunitid", "character_id", "characterid", "id"}
        for key, value in item.items():
            if str(key).lower().replace("-", "_") in wanted:
                parsed = _int(value)
                if parsed is not None and parsed > 0:
                    return parsed
    return _int(item) if not isinstance(item, (Mapping, list)) else None


def extract_team(value: Any) -> list[dict[str, Any]]:
    """Extract ordered battle members from common game request wrappers.

    The API has used both ``unit_id_list`` and arrays of unit objects across
    client versions.  Keep unknown metadata on object entries and never treat
    reward/relic arrays as a team.
    """
    normal = public_data(value)
    preferred = (
        "unit_id_list", "unitIdList", "unit_list", "unitList", "member_list",
        "memberList", "party", "team", "deck", "deck_list", "deckList",
        "unit_id_array", "unitIdArray", "unit_ids", "unitIds",
        "member_unit_list", "memberUnitList", "battle_unit_list", "battleUnitList",
        "unit_data_list", "unitDataList", "selected_unit_list", "selectedUnitList",
    )
    candidates: list[Any] = []
    for mapping in _walk(normal):
        for key in preferred:
            raw = mapping.get(key)
            if isinstance(raw, (list, tuple)) and raw:
                candidates.append(raw)
            elif isinstance(raw, Mapping) and raw:
                candidates.append(list(raw.values()))
        # Some builds wrap five members in a generic battle_unit_list.
        for key, raw in mapping.items():
            text = str(key).lower()
            if "unit" in text and ("list" in text or "array" in text or "ids" in text) and isinstance(raw, (list, tuple)) and raw:
                candidates.append(raw)

    best: list[dict[str, Any]] = []
    for raw_list in candidates:
        parsed = []
        for index, item in enumerate(raw_list, 1):
            unit_id = _unit_id(item)
            if unit_id is None:
                continue
            entry: dict[str, Any] = {"slot": index, "unitId": unit_id}
            if isinstance(item, Mapping):
                for key in ("unit_type", "unitType", "is_support", "isSupport", "position", "slot"):
                    if key in item and key not in entry:
                        entry[key] = item[key]
            parsed.append(entry)
        if len(parsed) > len(best):
            best = parsed

    # A flat request may expose IDs as unit_id_1 ... unit_id_5.
    if not best:
        flat = []
        for mapping in _walk(normal):
            for key, item in mapping.items():
                text = str(key).lower().replace("-", "_")
                is_numbered_unit = text.startswith("unit_") and text[5:].isdigit()
                if (text.startswith("unit_id_") or text.startswith("unitid_")
                        or text.startswith("member_") or is_numbered_unit):
                    unit_id = _int(item)
                    if unit_id:
                        flat.append((text, unit_id))
        for index, (_key, unit_id) in enumerate(sorted(flat), 1):
            best.append({"slot": index, "unitId": unit_id})
    return best[:5]


def _merge_identifier(request: Any, response: Any, keys: tuple[str, ...]) -> Optional[int]:
    return _first_int(request, keys) or _first_int(response, keys)


class BattleRecordCollector:
    """Pair battle_start and battle_finish responses into one record."""

    def __init__(self, records_path: Path, *,
                 machine_id: str = "", machine_name: str = "") -> None:
        self.records_path = Path(records_path).resolve()
        self.machine_id = str(machine_id or os.environ.get("LIMING_MAZE_DEVICE_ID", "") or "unknown").strip()
        self.machine_name = str(machine_name or os.environ.get("LIMING_MAZE_DEVICE_NAME", "") or platform.node() or "unknown").strip()
        self._starts: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def clear(self) -> None:
        """Discard incomplete start/finish pairs when the proxy stops."""
        with self._lock:
            self._starts.clear()

    @staticmethod
    def _battle_info(endpoint: str, request: Any = None, response: Any = None,
                     context: Any = None) -> dict[str, str]:
        if "boss_battle" in str(endpoint).lower():
            default = {"kind": "boss", "name": ""}
        else:
            default = {"kind": "", "name": ""}
        global _BATTLE_QUEST_INFO
        if _BATTLE_QUEST_INFO is None:
            _BATTLE_QUEST_INFO = _load_battle_quest_info()
        quest_keys = ("quest_id", "questId", "battle_quest_id", "battleQuestId")
        enemy_keys = ("enemy_id", "enemyId", "battle_enemy_id", "battleEnemyId")
        values = []
        for payload in (request, response):
            values.extend((_first_int(payload, quest_keys), _first_int(payload, enemy_keys)))
        values.extend((_first_int(context, ("currentQuestId", "current_quest_id")),
                       _first_int(context, ("currentEnemyId", "current_enemy_id"))))
        for value in values:
            if value in _BATTLE_QUEST_INFO:
                mapped = _BATTLE_QUEST_INFO[value]
                # An explicit boss endpoint remains authoritative, while an
                # EX ID on the generic battle endpoint identifies an EX run.
                if default["kind"] == "boss":
                    return {"kind": "boss", "name": mapped.get("name", "")}
                return {"kind": mapped.get("kind", ""), "name": mapped.get("name", "")}
        for payload in (request, response, context):
            for mapping in _walk(payload):
                value = str(mapping.get("kind", mapping.get("battle_kind", mapping.get("battleKind", "")))).lower()
                if value in {"ex", "boss"}:
                    return {"kind": value, "name": str(mapping.get("stageName", mapping.get("bossName", "")) or "")}
        return default

    @classmethod
    def _kind(cls, endpoint: str, request: Any = None, response: Any = None,
              context: Any = None) -> str:
        return cls._battle_info(endpoint, request, response, context).get("kind", "")

    def observe(self, endpoint: str, request: Any, response: Any,
                context: Any = None) -> Optional[dict[str, Any]]:
        endpoint = str(endpoint or "")
        lower = endpoint.lower()
        if lower not in ("/labyrinth/battle_start", "/labyrinth/boss_battle_start",
                         "/labyrinth/battle_finish", "/labyrinth/boss_battle_finish"):
            return None
        now = time.time()
        req = public_data(request) if request is not None else {}
        resp = public_data(response) if response is not None else {}
        ctx = public_data(context) if context is not None else {}
        info = self._battle_info(endpoint, req, resp, ctx)
        kind = info.get("kind", "")
        quest_keys = ("quest_id", "questId", "battle_quest_id", "battleQuestId")
        enemy_keys = ("enemy_id", "enemyId", "battle_enemy_id", "battleEnemyId")
        if lower.endswith("_start"):
            # /battle_start is also used by ordinary monsters.  Only retain
            # mappings explicitly identified as EX; Boss has its own endpoint.
            if not kind:
                return None
            key = f"{kind}:{uuid.uuid4().hex}"
            with self._lock:
                self._starts[kind] = {"key": key, "startedAt": now, "endpoint": endpoint,
                                       "request": req, "response": resp,
                                       "context": ctx,
                                       "team": extract_team(req) or extract_team(resp) or extract_team(ctx),
                                       "stageName": info.get("name", ""),
                                       "questId": (_merge_identifier(req, resp, quest_keys)
                                                   or _first_int(ctx, ("currentQuestId", "current_quest_id"))),
                                       "enemyId": (_merge_identifier(req, resp, enemy_keys)
                                                   or _first_int(ctx, ("currentEnemyId", "current_enemy_id"))),
                                       "battleLogId": _merge_identifier(req, resp, ("battle_log_id", "battleLogId")),}
            return None

        with self._lock:
            if not kind:
                # Successful finish responses often omit quest_id; pair them
                # with the most recent identified EX start.
                pending_kind = "ex" if self._starts.get("ex") else "boss" if self._starts.get("boss") else ""
                start = self._starts.pop(pending_kind, None) or {}
                kind = pending_kind
            else:
                start = self._starts.pop(kind, None) or {}
        if not start and not kind:
            return None
        if not kind:
            kind = str(start.get("kind", ""))
        if kind not in {"ex", "boss"}:
            return None
        if not info.get("name"):
            info["name"] = str(start.get("stageName", "") or "")
        result_type = _first_int(resp, ("result_type", "resultType"))
        record = {
            "schemaVersion": 1,
            "recordId": uuid.uuid4().hex,
            "kind": kind,
            "stageName": info.get("name", ""),
            "bossName": info.get("name", "") if kind == "boss" else "",
            "source": "labyrinth_api",
            "machineId": self.machine_id,
            "machineName": self.machine_name,
            "startedAt": start.get("startedAt", now),
            "finishedAt": now,
            "durationSeconds": round(max(0.0, now - float(start.get("startedAt", now))), 3),
            "success": result_type == 2,
            "resultType": result_type,
            "questId": (_merge_identifier(req, resp, quest_keys)
                        or start.get("questId")
                        or _first_int(ctx, ("currentQuestId", "current_quest_id"))
                        or _first_int(start.get("context"), ("currentQuestId", "current_quest_id"))),
            "enemyId": (_merge_identifier(req, resp, enemy_keys)
                         or start.get("enemyId")
                         or _first_int(ctx, ("currentEnemyId", "current_enemy_id"))
                         or _first_int(start.get("context"), ("currentEnemyId", "current_enemy_id"))),
            "battleLogId": _merge_identifier(req, resp, ("battle_log_id", "battleLogId")) or start.get("battleLogId"),
            "team": extract_team(req) or extract_team(resp) or start.get("team", []) or extract_team(start.get("context")),
            "startRequest": start.get("request", {}),
            "startResponse": start.get("response", {}),
            "startEndpoint": start.get("endpoint", ""),
            "finishRequest": req,
            "finishResponse": resp,
            # Keep the short aliases for consumers that only need the final
            # response; the paired payloads above retain the full lifecycle.
            "request": req,
            "response": resp,
        }
        # Both wins and losses belong in the same per-device history.
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            self.records_path.parent.mkdir(parents=True, exist_ok=True)
            with self.records_path.open("a", encoding="utf-8") as stream:
                stream.write(line)
        return record
