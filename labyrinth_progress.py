"""Labyrinth progress supplied by the game API (or a local API bridge).

The opaque ``block_id`` is deliberately resolved through ``map_list``.  It must
not be decoded arithmetically: live servers are free to assign arbitrary ids.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import urllib.request
from uuid import uuid4
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from labyrinth_protocol import LabyrinthProtocolError, decode_pcr_api_body
from runtime_support import atomic_replace


class ProgressUnavailable(RuntimeError):
    """The configured progress source has no fresh, usable API state."""


@dataclass(frozen=True)
class LabyrinthMapNode:
    block_id: int
    area: int
    column: int
    row: int
    block_type: int = 0
    quest_id: int = 0
    next_block_id_list: Tuple[int, ...] = ()


@dataclass(frozen=True)
class LabyrinthProgressSnapshot:
    current_block_id: int
    enter_id: Optional[int]
    area: int
    column: int
    row: int
    observed_at: float
    source: str
    map_nodes: Tuple[LabyrinthMapNode, ...]
    # ``labyrinth/move`` 的响应会在 status.event_id 中返回事件节点 ID。
    # 没有事件（普通任务、遗物等）时为 None；该字段用于让 UI/识别器优先
    # 使用接口事件 ID，避免再对事件文字做图片/OCR 分类。
    current_event_id: Optional[int] = None
    current_quest_id: Optional[int] = None
    current_status_type: Optional[int] = None
    battle_origin_event_id: Optional[int] = None
    battle_origin_choice_id: Optional[int] = None
    # Some game responses identify the battle enemy separately from the route
    # quest.  Keep it alongside quest_id so one configured Boss/EX mapping can
    # cover every difficulty/variant that uses the same counter team.
    current_enemy_id: Optional[int] = None
    # Counts come only from a complete resume inventory, never candidate/deck
    # lists. Keep its own timestamp so a later move cannot freshen old counts.
    owned_unit_count: Optional[int] = None
    owned_relic_count: Optional[int] = None
    inventory_observed_at: Optional[float] = None
    # Resume identifies the opening guild. Moves omit it, so retain it only
    # for the same enter_id when publishing subsequent progress updates.
    guild_id: Optional[int] = None

    @property
    def age_seconds(self) -> float:
        try:
            age = time.time() - float(self.observed_at)
        except (TypeError, ValueError, OverflowError):
            return float('inf')
        return age if math.isfinite(age) and age >= 0 else float('inf')

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "schemaVersion": 1,
            "currentBlockId": self.current_block_id,
            "enterId": self.enter_id,
            "guildId": self.guild_id,
            "area": self.area,
            "column": self.column,
            "row": self.row,
            "observedAt": self.observed_at,
            "source": self.source,
            "currentEventId": self.current_event_id,
            "currentQuestId": self.current_quest_id,
            "currentEnemyId": self.current_enemy_id,
            "currentStatusType": self.current_status_type,
            "battleOriginEventId": self.battle_origin_event_id,
            "battleOriginChoiceId": self.battle_origin_choice_id,
            "ownedUnitCount": self.owned_unit_count,
            "ownedRelicCount": self.owned_relic_count,
            "inventoryObservedAt": self.inventory_observed_at,
            "mapList": [
                {
                    "block_id": node.block_id,
                    "area": node.area,
                    "column": node.column,
                    "row": node.row,
                    "block_type": node.block_type,
                    "quest_id": node.quest_id,
                    "next_block_id_list": list(node.next_block_id_list),
                }
                for node in self.map_nodes
            ],
        }


def _key_text(key: Any) -> str:
    if isinstance(key, bytes):
        try:
            return key.decode("utf-8")
        except UnicodeDecodeError:
            return repr(key)
    return str(key)


def _normalise(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {_key_text(key): _normalise(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalise(item) for item in value]
    return value


def _as_int(value: Any) -> Optional[int]:
    try:
        if value is None or isinstance(value, bool):
            return None
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _as_timestamp(value: Any, fallback: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        stamp = float(value)
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        if stamp > 0:
            return stamp
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(text).timestamp()
        except ValueError:
            pass
    return fallback


def _walk_mappings(value: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk_mappings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_mappings(item)


def _extract_map_nodes(value: Any) -> List[LabyrinthMapNode]:
    normal = _normalise(value)
    best: List[LabyrinthMapNode] = []
    for mapping in _walk_mappings(normal):
        raw_list = mapping.get("map_list", mapping.get("mapList"))
        if not isinstance(raw_list, list):
            continue
        nodes: List[LabyrinthMapNode] = []
        for raw in raw_list:
            if not isinstance(raw, dict):
                continue
            block_id = _as_int(raw.get("block_id", raw.get("blockId")))
            area = _as_int(raw.get("area"))
            column = _as_int(raw.get("column"))
            row = _as_int(raw.get("row"))
            if block_id is None or area is None or column is None or row is None:
                continue
            if block_id <= 0 or area <= 0 or column <= 0:
                continue
            raw_next = raw.get("next_block_id_list", [])
            next_ids = tuple(value for value in (_as_int(x) for x in raw_next) if value is not None)[:8] if isinstance(raw_next, list) else ()
            nodes.append(LabyrinthMapNode(
                block_id, area, column, row,
                _as_int(raw.get("block_type")) or 0,
                _as_int(raw.get("quest_id")) or 0,
                next_ids,
            ))
        if len(nodes) > len(best):
            best = nodes
    return best


def _extract_value(value: Any, snake: str, camel: str) -> Optional[int]:
    normal = _normalise(value)
    # Prefer a mapping containing map_list/current state over request fragments.
    mappings = list(_walk_mappings(normal))
    mappings.sort(
        key=lambda item: int("map_list" in item or "mapList" in item),
        reverse=True,
    )
    for mapping in mappings:
        parsed = _as_int(mapping.get(snake, mapping.get(camel)))
        if parsed is not None:
            return parsed
    return None


def _extract_current_block_id(value: Any) -> Optional[int]:
    """Read response progress without mistaking a map node for current state."""
    normal = _normalise(value)
    mappings = list(_walk_mappings(normal))
    for mapping in mappings:
        if "currentBlockId" in mapping:
            parsed = _as_int(mapping.get("currentBlockId"))
            if parsed is not None:
                return parsed
    for mapping in mappings:
        is_map_node = all(key in mapping for key in ("area", "column", "row"))
        if is_map_node or "block_id" not in mapping:
            continue
        parsed = _as_int(mapping.get("block_id"))
        if parsed is not None:
            return parsed
    return None


def _extract_current_event_id(value: Any) -> Tuple[bool, Optional[int]]:
    """Return ``(seen, event_id)`` from a nested API status response.

    ``seen`` is deliberately separate from the ID: a successful response for a
    non-event node (for example ``status.type=5``) must clear the previous
    event ID instead of leaving stale event context active.
    """
    normal = _normalise(value)
    mappings = list(_walk_mappings(normal))

    # A published progress snapshot carries the resolved event directly,
    # including ``None`` when a new non-event node clears it.  Reading the
    # snapshot must preserve that value instead of keeping an older event.
    if isinstance(normal, dict) and "currentEventId" in normal:
        event_id = _as_int(normal.get("currentEventId"))
        return True, event_id if event_id is not None and event_id > 0 else None

    # Prefer the actual ``data.status`` mapping.  The request can contain
    # unrelated fields, while the response status is authoritative.
    status_mappings: List[Dict[str, Any]] = []
    for mapping in mappings:
        status = mapping.get("status")
        if isinstance(status, dict):
            status_mappings.append(status)
    for mapping in status_mappings:
        has_status_shape = any(
            key in mapping for key in ("type", "event_id", "eventId", "quest_id", "questId", "odds_id", "oddsId")
        )
        if not has_status_shape:
            continue
        raw = mapping.get("event_id", mapping.get("eventId"))
        event_id = _as_int(raw)
        return True, event_id if event_id is not None and event_id > 0 else None

    # Also accept a status mapping supplied directly by a lightweight bridge.
    for mapping in mappings:
        if not any(key in mapping for key in ("event_id", "eventId")):
            continue
        raw = mapping.get("event_id", mapping.get("eventId"))
        event_id = _as_int(raw)
        return True, event_id if event_id is not None and event_id > 0 else None
    return False, None


def _inventory_counts(payload: Any, observed_at: float):
    """Count unique owned IDs; enable/effected_count are not quantities."""
    if not isinstance(payload, dict):
        return None, None, None
    if "currentBlockId" in payload and "inventoryObservedAt" in payload:
        counts = [payload.get("ownedUnitCount"), payload.get("ownedRelicCount")]
        stamp = payload.get("inventoryObservedAt")
        if (all(type(n) is int and 0 <= n <= 10000 for n in counts)
                and type(stamp) in (int, float) and math.isfinite(stamp)
                and 0 < stamp <= observed_at):
            return *counts, float(stamp)
        return None, None, None
    response = payload.get("response", payload)
    if not isinstance(response, dict):
        return None, None, None
    body = response.get("data", response)
    if not isinstance(body, dict) or not isinstance(body.get("map_list"), list):
        return None, None, None
    counts = []
    for list_key, id_key in (("unit_list", "unit_id"), ("relic_list", "relic_id")):
        rows = body.get(list_key)
        if not isinstance(rows, list) or len(rows) > 10000:
            return None, None, None
        ids = set()
        for row in rows:
            raw = row.get(id_key) if isinstance(row, dict) else None
            if not ((type(raw) is int and raw > 0) or
                    (isinstance(raw, str) and raw.isascii() and raw.isdigit() and 0 < len(raw) <= 12 and int(raw) > 0)):
                return None, None, None
            ids.add(int(raw))
        counts.append(len(ids))
    return *counts, observed_at


class LabyrinthProgressStore:
    """Merge API observations while keeping the map needed to resolve block ids."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._nodes: Dict[int, LabyrinthMapNode] = {}
        self._enter_id: Optional[int] = None
        self._guild_id: Optional[int] = None
        self._current_event_id: Optional[int] = None
        self._current_quest_id: Optional[int] = None
        self._current_enemy_id: Optional[int] = None
        self._current_status_type: Optional[int] = None
        self._battle_origin_event_id: Optional[int] = None
        self._battle_origin_choice_id: Optional[int] = None
        self._snapshot: Optional[LabyrinthProgressSnapshot] = None

    def ingest(
        self,
        payload: Any,
        *,
        source: str = "接口",
        observed_at: Optional[float] = None,
        accept_current: bool = True,
    ) -> Optional[LabyrinthProgressSnapshot]:
        normal = _normalise(payload)
        now = float(observed_at if observed_at is not None else time.time())
        if isinstance(normal, dict):
            for key in ("observedAt", "observed_at", "timestamp"):
                if key in normal:
                    # An explicitly broken timestamp must not become fresh
                    # merely because its JSON file was copied or rewritten.
                    now = _as_timestamp(normal.get(key), float('nan'))
                    break
        if not math.isfinite(now) or now <= 0:
            return None

        nodes = _extract_map_nodes(normal)
        unit_count, relic_count, inventory_at = _inventory_counts(normal, now)
        enter_id = _extract_value(normal, "enter_id", "enterId")
        response = normal.get("response", normal) if isinstance(normal, dict) else normal
        guild_id = _extract_value(response, "guild_id", "guildId")
        current_id = _extract_current_block_id(normal) if accept_current else None
        event_seen, event_id = _extract_current_event_id(normal)
        status_seen = False
        quest_id = None
        enemy_id = None
        status_type = None
        for mapping in _walk_mappings(normal):
            status = mapping.get("status")
            if isinstance(status, dict) and "type" in status:
                status_seen = True
                status_type = _as_int(status.get("type"))
                quest_id = _as_int(status.get("quest_id", status.get("questId")))
                enemy_id = _as_int(status.get("enemy_id", status.get("enemyId")))
                break
        # Preserve these fields when reading the published bridge snapshot.
        if not status_seen and isinstance(normal, dict) and "currentStatusType" in normal:
            status_seen = True
            status_type = _as_int(normal.get("currentStatusType"))
            quest_id = _as_int(normal.get("currentQuestId"))
            enemy_id = _as_int(
                normal.get("currentEnemyId", normal.get("enemyId", normal.get("enemy_id")))
            )

        with self._lock:
            if enter_id is not None and enter_id > 0 and enter_id != self._enter_id:
                self._enter_id = enter_id
                self._guild_id = None
                self._nodes = {}
                self._current_event_id = None
                self._current_quest_id = None
                self._current_enemy_id = None
                self._current_status_type = None
                self._battle_origin_event_id = None
                self._battle_origin_choice_id = None
                self._snapshot = None
            if guild_id is not None and guild_id > 0:
                self._guild_id = guild_id
            if event_seen:
                self._current_event_id = event_id
            if status_seen:
                self._current_quest_id = quest_id
                self._current_enemy_id = enemy_id
                self._current_status_type = status_type
            if nodes:
                self._nodes = {node.block_id: node for node in nodes}
            if not accept_current or current_id is None or current_id <= 0:
                return self._snapshot

            node = self._nodes.get(current_id)
            if node is None:
                raise ProgressUnavailable(
                    f"接口 currentBlockId={current_id} 不在 map_list 中；已拒绝推算位置"
                )

            old = self._snapshot
            if old is not None and old.enter_id == self._enter_id:
                old_order = (old.area, old.column)
                new_order = (node.area, node.column)
                if new_order < old_order:
                    raise ProgressUnavailable(
                        f"接口进度从区域{old.area}第{old.column}列倒退到"
                        f"区域{node.area}第{node.column}列；已拒绝旧响应"
                    )

            # A move/resume is a new authoritative node observation.  Event
            # battle origin survives only when reading a published snapshot.
            self._battle_origin_event_id = _as_int(normal.get("battleOriginEventId")) if isinstance(normal, dict) else None
            self._battle_origin_choice_id = _as_int(normal.get("battleOriginChoiceId")) if isinstance(normal, dict) else None

            self._snapshot = LabyrinthProgressSnapshot(
                current_block_id=current_id,
                enter_id=self._enter_id,
                area=node.area,
                column=node.column,
                row=node.row,
                observed_at=now,
                source=source,
                map_nodes=tuple(self._nodes.values()),
                current_event_id=self._current_event_id,
                current_quest_id=self._current_quest_id,
                current_enemy_id=self._current_enemy_id,
                current_status_type=self._current_status_type,
                battle_origin_event_id=self._battle_origin_event_id,
                battle_origin_choice_id=self._battle_origin_choice_id,
                owned_unit_count=unit_count,
                owned_relic_count=relic_count,
                inventory_observed_at=inventory_at,
                guild_id=self._guild_id,
            )
            return self._snapshot

    def update_status(self, payload: Any, *, source: str = "事件接口",
                      origin_event_id: Optional[int] = None,
                      choice_id: Optional[int] = None) -> Optional[LabyrinthProgressSnapshot]:
        """Update an event chain/battle status without advancing its map node.

        event_effect carries the next event ID or its battle quest.  Reusing
        the preceding event ID would otherwise keep the GUI on the wrong page.
        Only move/resume can change currentBlockId and resolved coordinates.
        """
        normal = _normalise(payload)
        status = None
        for mapping in _walk_mappings(normal):
            candidate = mapping.get("status")
            if isinstance(candidate, dict) and "type" in candidate:
                status = candidate
                break
        if status is None:
            return None
        status_type = _as_int(status.get("type"))
        event_id = _as_int(status.get("event_id", status.get("eventId")))
        quest_id = _as_int(status.get("quest_id", status.get("questId")))
        enemy_id = _as_int(status.get("enemy_id", status.get("enemyId")))
        with self._lock:
            origin = _as_int(origin_event_id) or self._current_event_id
            if status_type == 5 and origin in (1105, 1109, 1113, 1117):
                self._battle_origin_event_id = origin
                self._battle_origin_choice_id = _as_int(choice_id)
            elif status_type == 4:
                self._battle_origin_event_id = None
                self._battle_origin_choice_id = None
            self._current_event_id = event_id if event_id and event_id > 0 else None
            self._current_quest_id = quest_id
            self._current_enemy_id = enemy_id
            self._current_status_type = status_type
            if self._snapshot is None:
                return None
            self._snapshot = replace(
                self._snapshot, observed_at=time.time(), source=source,
                current_event_id=self._current_event_id,
                current_quest_id=self._current_quest_id,
                current_enemy_id=self._current_enemy_id,
                current_status_type=self._current_status_type,
                battle_origin_event_id=self._battle_origin_event_id,
                battle_origin_choice_id=self._battle_origin_choice_id,
            )
            return self._snapshot

    def snapshot(self, max_age_seconds: float) -> LabyrinthProgressSnapshot:
        with self._lock:
            snapshot = self._snapshot
        if snapshot is None:
            raise ProgressUnavailable("进度源还没有返回 currentBlockId 与 map_list")
        if not math.isfinite(snapshot.age_seconds):
            raise ProgressUnavailable("接口进度时间无效或晚于当前时间，等待代理更新")
        if snapshot.age_seconds > max(0.1, float(max_age_seconds)):
            raise ProgressUnavailable(
                f"接口进度已过期 {snapshot.age_seconds:.1f} 秒"
            )
        return snapshot


class LabyrinthProgressProvider:
    """Read progress from an HTTP JSON endpoint, with a JSON file as fallback."""

    def __init__(
        self,
        *,
        url: str = "",
        file_path: Optional[Path] = None,
        raw_capture_path: Optional[Path] = None,
        max_age_seconds: float = 30.0,
        timeout_seconds: float = 1.5,
    ) -> None:
        self.url = str(url or "").strip()
        self.file_path = Path(file_path).resolve() if file_path else None
        if raw_capture_path is not None:
            self.raw_capture_path = Path(raw_capture_path).resolve()
        elif self.file_path is not None:
            self.raw_capture_path = self.file_path.with_name(
                "labyrinth_resume.body"
            )
        else:
            self.raw_capture_path = None
        self.max_age_seconds = max(0.5, float(max_age_seconds))
        self.timeout_seconds = max(0.2, float(timeout_seconds))
        self.store = LabyrinthProgressStore()
        self._read_lock = threading.Lock()

    def _read_url(self) -> Any:
        request = urllib.request.Request(
            self.url,
            headers={"Accept": "application/json", "User-Agent": "liming-maze-assistant/1"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            return json.loads(response.read().decode("utf-8"))

    def _read_file(self) -> Tuple[Any, float]:
        if self.file_path is None:
            raise FileNotFoundError("未配置进度文件")
        stamp = self.file_path.stat().st_mtime
        return json.loads(self.file_path.read_text(encoding="utf-8")), stamp

    def _read_raw_capture(self) -> Tuple[Any, float]:
        if self.raw_capture_path is None:
            raise FileNotFoundError("未配置接口响应文件")
        stamp = self.raw_capture_path.stat().st_mtime
        payload = decode_pcr_api_body(self.raw_capture_path.read_bytes())
        return payload, stamp

    def file_source_exists(self) -> bool:
        return bool(
            (self.file_path is not None and self.file_path.is_file())
            or (
                self.raw_capture_path is not None
                and self.raw_capture_path.is_file()
            )
        )

    def read(self) -> LabyrinthProgressSnapshot:
        with self._read_lock:
            return self._read_locked()

    def _read_locked(self) -> LabyrinthProgressSnapshot:
        errors: List[str] = []
        if self.url:
            try:
                payload = self._read_url()
                if self.store.ingest(payload, source="接口", observed_at=time.time()) is None:
                    raise ProgressUnavailable("接口未返回有效进度")
                return self.store.snapshot(self.max_age_seconds)
            except (OSError, ValueError, ProgressUnavailable) as exc:
                errors.append(f"接口：{exc}")
        if self.file_path is not None and self.file_path.is_file():
            try:
                # The bridge/proxy publishes a merged snapshot after every
                # move or event response.  A raw resume packet can be older;
                # reading it first would roll the route back to that node.
                payload, stamp = self._read_file()
                normal = _normalise(payload)
                if not _extract_current_block_id(normal) or not _extract_map_nodes(normal):
                    raise ProgressUnavailable("状态文件缺少 currentBlockId 或完整 map_list")
                if self.store.ingest(payload, source="接口状态文件", observed_at=stamp) is None:
                    raise ProgressUnavailable("状态文件未返回有效进度")
                return self.store.snapshot(self.max_age_seconds)
            except (OSError, ValueError, ProgressUnavailable) as exc:
                # The live proxy owns this file. An older resume must never
                # replace a newer move just because a read briefly failed.
                raise ProgressUnavailable(f"状态文件暂不可用，等待代理更新：{exc}") from exc
        if self.raw_capture_path is not None:
            try:
                payload, stamp = self._read_raw_capture()
                snapshot = self.store.ingest(
                    payload,
                    source="接口响应文件 labyrinth/resume",
                    observed_at=stamp,
                )
                if snapshot is None:
                    raise ProgressUnavailable(
                        "响应中没有同时出现 block_id 与 map_list"
                    )
                snapshot = self.store.snapshot(self.max_age_seconds)
                return snapshot
            except (
                OSError,
                ValueError,
                LabyrinthProtocolError,
                ProgressUnavailable,
            ) as exc:
                errors.append(f"接口响应文件：{exc}")
        if not errors:
            errors.append("没有配置接口地址或状态文件")
        raise ProgressUnavailable("；".join(errors))


def write_progress_snapshot(path: Path, snapshot: LabyrinthProgressSnapshot) -> None:
    """Atomically publish a snapshot for the desktop assistant."""

    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(snapshot.to_public_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        atomic_replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
