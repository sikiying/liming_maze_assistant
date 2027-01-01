# -*- coding: utf-8 -*-
"""Opt-in, per-device API observations for the desktop test page.

The proxy checks a short-lived lease before writing anything. Normal operation
continues to publish only its existing progress/shop files and text logs.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from runtime_support import atomic_json
from labyrinth_guilds import GUILD_INITIAL_ITEM_IDS
from pathlib import Path
from typing import Any, Mapping, Optional


LEASE_SECONDS = 20.0
PRIVATE_KEYS = {"sid", "viewer_id", "viewerid", "session_id", "access_token",
                "authorization", "cookie", "set-cookie", "token"}

# Reward ids used by the labyrinth's attribute choice panels.  These are
# deliberately kept as labels for the test view; production logs remain text.
ATTRIBUTE_CHOICE_NAMES = {
    31500000: "暗",
    31400000: "光",
    31300000: "风",
    31200000: "水",
    31100000: "火",
}

# labyrinth_summon_unit: (summon_type, summon_num). Type 1 is a
# scrollable selection roster; type 2 is the battle reward's three cards.
# Keep the rule tied to the API item ID, never to the roster's length.
ROLE_SUMMON_RULES = {
    **{item: (1, 1) for item in (11000000, 11000999, 11001000, 11002000,
        11003000, 11004000, 11005000, 11006000, 11007000, 11008000)},
    **{item: (1, 3) for item in GUILD_INITIAL_ITEM_IDS},
    21000000: (2, 1),
}


def role_selection_rule(state: Mapping) -> tuple[str, Optional[int]]:
    """Return panel layout and required count; unknown metadata stays unknown."""
    item = _number(state.get("itemId", state.get("item_id")))
    rule = ROLE_SUMMON_RULES.get(item)
    if rule:
        return ("cards" if rule[0] == 2 else "grid"), rule[1]
    count = _number(state.get("requiredCount", state.get("summon_num")))
    mode = str(state.get("roleSelectionMode", ""))
    return (mode, count) if mode in ("grid", "cards") and count in (1, 2, 3) else ("", None)


def _public_data(value: Any) -> Any:
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            name = key.decode("utf-8", errors="replace") if isinstance(key, bytes) else str(key)
            if name.lower() not in PRIVATE_KEYS:
                result[name] = _public_data(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_public_data(item) for item in value]
    if isinstance(value, bytes):
        return {"bytesHex": value.hex()}
    return value


def _walk_mappings(value: Any):
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk_mappings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_mappings(item)


def _number(value: Any, default: Any = None) -> Any:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def extract_candidate_units(payload: Any) -> list:
    """Extract every ordered candidate in a role selection response.

    Battle rewards contain three entries, while event 1107 contains the full
    recruitable roster.  The caller decides whether to render three cards or
    the complete list; parsing must never discard the latter.
    """
    normal = _public_data(payload)
    for mapping in _walk_mappings(normal):
        raw = mapping.get("candidate_unit_list", mapping.get("candidateUnitList"))
        if not isinstance(raw, list):
            continue
        result = []
        for index, item in enumerate(raw, 1):
            if not isinstance(item, Mapping):
                continue
            unit_id = _number(item.get("unit_id", item.get("unitId")))
            unit_type = _number(item.get("unit_type", item.get("unitType")))
            result.append({
                "slot": index,
                "unitId": unit_id,
                "unitType": unit_type,
                "isNpc": unit_type == 2,
                "whiteMarker": unit_type == 2,
            })
        return result
    return []


def extract_api_choices(payload: Any) -> dict:
    """Extract a status choice panel (attributes or relics) for the test view."""
    normal = _public_data(payload)
    for mapping in _walk_mappings(normal):
        raw = mapping.get("choices")
        if not isinstance(raw, list):
            continue
        choices = []
        for index, item in enumerate(raw[:3], 1):
            if not isinstance(item, Mapping):
                continue
            reward_id = _number(item.get("reward_id", item.get("rewardId")))
            choices.append({
                "choiceNum": _number(item.get("choice_num", item.get("choiceNum")), index),
                "rewardType": _number(item.get("reward_type", item.get("rewardType"))),
                "rewardId": reward_id,
                "rewardCount": _number(item.get("reward_count", item.get("rewardCount")), 1),
                "attributeName": ATTRIBUTE_CHOICE_NAMES.get(reward_id, ""),
            })
        return {
            "statusType": _number(mapping.get("type"), None),
            "oddsId": _number(mapping.get("odds_id", mapping.get("oddsId")), None),
            "currentChoiceCount": _number(mapping.get("current_choice_count", mapping.get("currentChoiceCount")), None),
            "remainChoiceCount": _number(mapping.get("remain_choice_count", mapping.get("remainChoiceCount")), None),
            "choices": choices,
        }
    return {}


def classify_api_selection(candidate_units: list, choices: dict, status_type: Any = None) -> str:
    """Return the stable kind used by the desktop selection synchronizer.

    The response status is the source of truth.  Reward type 25 is the
    attribute panel and reward type 26 is the relic panel; candidate units are
    the invitation/role panel.  An empty string means that the response does
    not describe a selectable panel.
    """
    if candidate_units:
        return "role_selection"
    rows = choices.get("choices", []) if isinstance(choices, Mapping) else []
    reward_types = {int(row.get("rewardType")) for row in rows
                    if isinstance(row, Mapping) and str(row.get("rewardType", "")).strip().isdigit()}
    if 25 in reward_types or _number(status_type) == 2:
        return "attribute_3_choice"
    if 26 in reward_types or _number(status_type) == 9:
        return "relic_3_choice"
    return ""


def control_path(progress_path: Path) -> Path:
    return Path(progress_path).with_name("labyrinth_api_test.control.json")


def _active_test_session_id(progress_path: Path) -> str:
    try:
        lease = json.loads(control_path(progress_path).read_text(encoding="utf-8"))
        session_id = str(lease.get("sessionId", ""))
        if (float(lease.get("expiresAt", 0)) < time.time()
                or len(session_id) != 32
                or any(char not in "0123456789abcdef" for char in session_id)):
            return ""
        return session_id
    except (OSError, ValueError, TypeError, AttributeError):
        return ""


def is_api_test_active(progress_path: Path) -> bool:
    return bool(_active_test_session_id(progress_path))


def role_selection_path(progress_path: Path) -> Path:
    """Per-device live state for the event invitation screen."""
    return Path(progress_path).with_name("labyrinth_role_selection.json")


def write_role_selection_snapshot(progress_path: Path, payload: Any = None,
                                  *, endpoint: str = "", active: Optional[bool] = None,
                                  choices: Optional[dict] = None,
                                  selection_kind: str = "") -> None:
    """Publish only the small, non-sensitive role-selection state.

    This is used by the normal automation path as well as the API test page.
    Session headers are removed before writing and an inactive response clears
    the previous candidate roster.
    """
    try:
        normal = _public_data(payload)
        data = normal.get("data", normal) if isinstance(normal, Mapping) else {}
        status = data.get("status", {}) if isinstance(data, Mapping) else {}
        candidates = extract_candidate_units(data)
        choice_state = choices if isinstance(choices, Mapping) else extract_api_choices(data)
        if not isinstance(status, Mapping):
            status = {}
        status_type = _number(status.get("type"), choice_state.get("statusType"))
        kind = str(selection_kind or classify_api_selection(candidates, choice_state, status_type) or "")
        role_mode, required_count = role_selection_rule(status)
        if active is None:
            active = bool(candidates or choice_state.get("choices"))
        if not (candidates or choice_state.get("choices")):
            active = False
        state = {
            "active": bool(active),
            "observedAt": time.time(),
            "endpoint": str(endpoint or ""),
            "selectionKind": kind if active else "",
            "statusType": status_type,
            "itemId": _number(status.get("item_id", status.get("itemId"))) if isinstance(status, Mapping) else None,
            "roleSelectionMode": role_mode if active else "",
            "requiredCount": required_count if active else None,
            "currentBlockId": _number(data.get("block_id", data.get("currentBlockId"))),
            "candidateUnits": candidates if active else [],
            "choices": list(choice_state.get("choices", [])) if active else [],
            "oddsId": choice_state.get("oddsId") if active else None,
            "currentChoiceCount": choice_state.get("currentChoiceCount") if active else None,
            "remainChoiceCount": choice_state.get("remainChoiceCount") if active else None,
            "choiceCount": len(choice_state.get("choices", [])) if active else 0,
        }
        path = role_selection_path(Path(progress_path))
        atomic_json(path, state)
    except (OSError, ValueError, TypeError):
        pass


def append_api_test_event(progress_path: Path, *, endpoint: str, payload: Any = None,
                          shop: Optional[dict] = None, progress: Optional[dict] = None,
                          http_status: int = 200, result_code: Optional[int] = None,
                          error: str = "", processing_error: str = "") -> None:
    """Record each response, including identical responses, only during a test.

    Exclude transport/session headers and requests. A diagnostic recording must
    never prevent the normal proxy handler from publishing its live state.
    """
    try:
        session_id = _active_test_session_id(progress_path)
        if not session_id:
            return
        normal = _public_data(payload)
        data = normal.get("data", normal) if isinstance(normal, dict) else normal
        if isinstance(data, dict):
            data = {key: item for key, item in data.items() if key != "data_headers"}
        candidate_units = extract_candidate_units(data)
        choices = extract_api_choices(data)
        selection_kind = classify_api_selection(candidate_units, choices,
                                                choices.get("statusType"))
        event = {"sessionId": session_id, "observedAt": time.time(),
                 "endpoint": endpoint, "httpStatus": http_status,
                 "resultCode": result_code, "responseData": data,
                 "shop": shop, "progress": progress, "error": str(error or ""),
                 "processingError": str(processing_error or ""),
                 "candidateUnits": candidate_units,
                 "choices": choices,
                 "selectionKind": selection_kind}
        path = Path(progress_path).with_name(f"labyrinth_api_test_{session_id}.jsonl")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
    except (OSError, ValueError, TypeError):
        pass


class ApiTestSession:
    def __init__(self, progress_path: Path):
        self.progress_path = Path(progress_path).resolve()
        self.session_id = uuid.uuid4().hex
        self.path = self.progress_path.with_name(f"labyrinth_api_test_{self.session_id}.jsonl")
        self.active = False
        self._offset = 0
        self._heartbeat_at = 0.0

    def start(self) -> None:
        self.progress_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            lease = json.loads(control_path(self.progress_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            lease = {}
        if float(lease.get("expiresAt", 0)) > time.time():
            raise RuntimeError("此设备已有接口测试正在记录，请先停止另一窗口的测试。")
        self.path.touch()
        self.active = True
        try:
            self.heartbeat(force=True)
        except Exception:
            self.active = False
            raise

    def heartbeat(self, *, force: bool = False) -> None:
        if not self.active or (not force and time.time() - self._heartbeat_at < 5):
            return
        target = control_path(self.progress_path)
        if not force:
            lease = json.loads(target.read_text(encoding="utf-8"))
            if lease.get("sessionId") != self.session_id:
                self.active = False
                raise RuntimeError("接口测试记录已被另一会话接管。")
        atomic_json(target, {"sessionId": self.session_id, "expiresAt": time.time() + LEASE_SECONDS})
        self._heartbeat_at = time.time()

    def stop(self) -> None:
        self.active = False
        target = control_path(self.progress_path)
        try:
            lease = json.loads(target.read_text(encoding="utf-8"))
            if lease.get("sessionId") == self.session_id:
                target.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass

    def read_events(self, limit: int = 100) -> list:
        events = []
        if not self.path.is_file():
            return events
        with self.path.open("rb") as stream:
            stream.seek(self._offset)
            for _ in range(limit):
                start = stream.tell()
                line = stream.readline()
                if not line.endswith(b"\n"):
                    stream.seek(start)
                    break
                self._offset = stream.tell()
                try:
                    event = json.loads(line.decode("utf-8"))
                    if isinstance(event, dict) and event.get("sessionId") == self.session_id:
                        events.append(event)
                except (ValueError, UnicodeDecodeError):
                    continue
        return events


def shop_test_rows(snapshot: dict) -> list:
    """Use the production sold rule and returned balance; keep every card.

    Availability stays visible so the tester can compare its actual meaning.
    Only sold cards move to the end; insufficient funds never move a card.
    """
    currency = snapshot.get("afterCurrencyNum")
    rows = []
    for index, item in enumerate(snapshot.get("lineup", []), 1):
        row = dict(item)
        sold = bool(row.get("is_sold") or row.get("availability") == 3)
        insufficient = currency is not None and int(row.get("price", 0)) > int(currency)
        row["canBuy"] = not sold and not insufficient
        row["buyState"] = ("不可购买 · 已售出" if sold else
                           "不可购买 · 金币不足" if insufficient else
                           "可购买" if int(row.get("availability", 0) or 0) == 1 else
                           "可购买 · 金币未返回" if currency is None else "可购买")
        row["apiSlot"] = row.get("slot", index)
        rows.append(row)
    return sorted(rows, key=lambda row: bool(row.get("is_sold") or row.get("availability") == 3))
