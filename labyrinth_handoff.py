"""Proof that a newly selected network route belongs to the live game run."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Mapping
from uuid import uuid4
from runtime_support import atomic_replace


def opening_path(progress_path: Path) -> Path:
    return Path(progress_path).with_name("labyrinth_initial_map.json")


def handoff_path(progress_path: Path) -> Path:
    return Path(progress_path).with_name("labyrinth_session_handoff.json")


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        atomic_replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _integer(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _data(value: Any) -> dict:
    if not isinstance(value, Mapping):
        return {}
    body = value.get("data")
    if isinstance(body, Mapping):
        return dict(body)
    return dict(value)


def _map_signature(nodes: Any) -> str:
    """Identify a complete map without storing or depending on login secrets."""
    values = []
    for node in nodes or ():
        if isinstance(node, Mapping):
            get = node.get
        else:
            get = lambda key, default=None: getattr(node, key, default)
        fields = (get("block_id", get("blockId")), get("area"), get("column"), get("row"))
        item = tuple(_integer(value) for value in fields)
        if any(value is None for value in item):
            return ""
        raw_next = get("next_block_id_list", ()) or ()
        if not isinstance(raw_next, (tuple, list)):
            return ""
        next_ids = tuple(sorted(value for value in (_integer(x) for x in raw_next) if value is not None))
        # Coordinates and block IDs are reused across openings. Include the
        # randomised node contents and edges, while excluding is_visited.
        values.append(item + (_integer(get("block_type")) or 0,
                              _integer(get("quest_id")) or 0, next_ids))
    if not values:
        return ""
    return hashlib.sha256(json.dumps(sorted(values), separators=(",", ":")).encode("ascii")).hexdigest()


def record_opening(progress_path: Path, response: Any, *, endpoint: str,
                   request: Any = None, observed_at: float | None = None) -> dict | None:
    """Save a bounded, credential-free map from a successful enter/resume response."""
    if endpoint not in ("/labyrinth/enter", "/labyrinth/resume"):
        return None
    data = _data(response)
    raw_nodes = data.get("map_list", data.get("mapList"))
    if not isinstance(raw_nodes, list) or not 5 <= len(raw_nodes) <= 512:
        return None
    nodes = []
    ids = set()
    for raw in raw_nodes:
        if not isinstance(raw, Mapping):
            return None
        block_id = _integer(raw.get("block_id", raw.get("blockId")))
        area = _integer(raw.get("area"))
        column = _integer(raw.get("column"))
        row = _integer(raw.get("row"))
        if block_id is None or block_id <= 0 or block_id in ids or not area or not 1 <= area <= 5 or not column or column < 1:
            return None
        ids.add(block_id)
        node = {"block_id": block_id, "area": area, "column": column,
                "row": row if row is not None else 0,
                "block_type": _integer(raw.get("block_type")) or 0,
                "quest_id": _integer(raw.get("quest_id")) or 0}
        next_ids = raw.get("next_block_id_list")
        if isinstance(next_ids, list):
            node["next_block_id_list"] = [i for i in (_integer(x) for x in next_ids) if i is not None][:8]
        nodes.append(node)
    if {node["area"] for node in nodes} not in ({1, 2, 3}, {1, 2, 3, 4, 5}):
        return None
    query = _data(request)
    enter_id = (_integer(data.get("enter_id", data.get("enterId")))
                or _integer(query.get("enter_id", query.get("enterId"))))
    if enter_id is not None and enter_id <= 0:
        enter_id = None
    current_id = _integer(data.get("block_id", data.get("currentBlockId")))
    if current_id is not None and current_id > 0 and current_id not in ids:
        return None
    result = {"schemaVersion": 1, "enterId": enter_id, "guildId": _integer(data.get("guild_id")),
              "currentBlockId": current_id if current_id and current_id > 0 else None,
              "mapList": nodes, "mapSignature": _map_signature(nodes), "endpoint": endpoint,
              "observedAt": float(observed_at if observed_at is not None else time.time())}
    _write_json(opening_path(progress_path), result)
    return result


def begin_handoff(progress_path: Path, route_text: str, *, account_alias: str = "",
                  expected_enter_id: int | None = None, expected_map_nodes=None,
                  started_at: float | None = None) -> dict:
    route = str(route_text or "").strip()
    areas = {int(x) for x in re.findall(r"(?m)^区域\s*([1-5])\s*[:：]", route)}
    if areas not in ({1, 2, 3}, {1, 2, 3, 4, 5}):
        raise ValueError("开局结果缺少完整区域路线，拒绝继续执行旧路线")
    signature = _map_signature(expected_map_nodes) if expected_map_nodes is not None else None
    if expected_map_nodes is not None and (not signature or {n.get("area") for n in expected_map_nodes} != areas):
        raise ValueError("直连初始地图与路线区域不一致")
    result = {"schemaVersion": 1, "state": "waiting_for_game_resume",
              "startedAt": float(started_at if started_at is not None else time.time()),
              "routeSha256": hashlib.sha256(route.encode("utf-8")).hexdigest(),
              "accountHash": hashlib.sha256(str(account_alias).encode("utf-8")).hexdigest()[:16],
              "expectedEnterId": _integer(expected_enter_id), "confirmedEnterId": None,
              "expectedMapSignature": signature}
    if expected_map_nodes is not None:
        _write_json(Path(progress_path).with_name("labyrinth_selected_opening.json"), {
            "enterId": _integer(expected_enter_id), "mapList": expected_map_nodes,
            "mapSignature": signature, "routeText": route, "selectedAt": result["startedAt"],
        })
    _write_json(handoff_path(progress_path), result)
    return result


ROUTE_CHANGED = "路线已变更，等待新的开局交接"


def confirm_handoff(progress_path: Path, route_text: str, progress: Any) -> tuple[bool, str]:
    path = handoff_path(progress_path)
    if not path.is_file():
        return True, "无待交接会话"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("state") not in {"active", "waiting_for_game_resume"}:
            return False, "交接状态文件无效，等待重新确认开局"
        was_active = state["state"] == "active"
        if hashlib.sha256(str(route_text or "").strip().encode("utf-8")).hexdigest() != state["routeSha256"]:
            return False, ROUTE_CHANGED
        opening = json.loads(opening_path(progress_path).read_text(encoding="utf-8"))
        already_confirmed = was_active and state.get("confirmedMapSignature") is not None
        ok, detail = _validate_resume(state, opening, route_text, progress)
        if not ok:
            return False, detail
        if already_confirmed:
            return True, "会话已核对"
        _write_json(path, state)
        return True, detail
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return False, "等待有效的开局地图和当前位置：" + str(exc)


def _validate_resume(state, opening, route_text, progress):
    """Validate the map, run and live position before accepting any route."""
    was_active = state["state"] == "active"
    if not isinstance(opening, dict):
        return False, "初始地图文件无效"
    route_areas = {int(x) for x in re.findall(r"(?m)^区域\s*([1-5])\s*[:：]", str(route_text))}
    map_areas = {_integer(n.get("area")) for n in opening.get("mapList", []) if isinstance(n, Mapping)}
    if map_areas != route_areas:
        return False, "游戏完整地图区域与选定路线不一致"
    started = float(state["startedAt"])
    opening_time = float(opening["observedAt"])
    progress_time = float(getattr(progress, "observed_at", 0)) if progress is not None else opening_time
    if not all(math.isfinite(value) for value in (started, opening_time, progress_time)):
        return False, "交接数据时间无效"
    if opening.get("endpoint") != "/labyrinth/resume" or opening_time < started:
        return False, "等待游戏重新登录后的最新 labyrinth/resume 地图"
    if progress_time < started:
        return False, "接口当前位置仍是旧会话"
    enter_id = _integer(opening.get("enterId"))
    progress_enter_id = _integer(getattr(progress, "enter_id", None)) if progress is not None else enter_id
    if enter_id != progress_enter_id:
        return False, "地图与当前位置的 Enter ID 不一致"
    expected = _integer(state.get("expectedEnterId"))
    if expected and enter_id and expected != enter_id:
        return False, "游戏开局 Enter ID 与网络刷取结果不一致"
    opening_signature = _map_signature(opening.get("mapList"))
    expected_signature = state.get("expectedMapSignature")
    if expected_signature and expected_signature != opening_signature:
        return False, "游戏完整地图与直连选定的初始地图不一致"
    if expected and not enter_id and not expected_signature:
        return False, "等待游戏开局 Enter ID"
    # A freshly entered run can have block_id=0 until initial selection.
    # Only a native result with the entire expected map may use this proof;
    # route movement still checks the actual currentBlockId separately.
    if progress is None and not expected_signature:
        return False, "等待接口当前位置"
    progress_signature = _map_signature(getattr(progress, "map_nodes", None)) if progress is not None else opening_signature
    if not opening_signature or opening_signature != progress_signature:
        return False, "完整地图内容与当前位置的接口地图不一致"
    if was_active:
        if _integer(state.get("confirmedEnterId")) != enter_id:
            return False, "游戏已切换开局，原路线会话已失效"
        confirmed_signature = state.get("confirmedMapSignature")
        # A legacy record without a signature still needs a matching run ID.
        if confirmed_signature != opening_signature and not (confirmed_signature is None and enter_id):
            return False, "游戏地图已变化，原路线会话已失效"
    if progress is not None and _integer(getattr(progress, "current_block_id", None)) not in {
        _integer(node.get("block_id")) for node in opening.get("mapList", [])
    }:
        return False, "接口当前位置不属于刚读取的地图"
    state["state"] = "active"
    state["confirmedEnterId"] = enter_id
    state["confirmedMapSignature"] = opening_signature
    state["confirmedAt"] = time.time()
    return True, (f"开局地图与当前位置已核对：Enter ID={enter_id}" if enter_id
                  else "开局地图与当前位置已核对：接口无 Enter ID，已核对完整地图指纹")


@contextmanager
def replan_handoff(progress_path, route_text, progress, *, account_alias, account_scope, fresh_after):
    """Replace the route only for a freshly resumed, corroborated game. Roll back on save errors."""
    path = handoff_path(progress_path)
    selected = path.with_name('labyrinth_selected_opening.json')
    opening = json.loads(opening_path(progress_path).read_text(encoding='utf-8'))
    if (not isinstance(opening, dict) or not math.isfinite(fresh_after) or fresh_after <= 0
            or float(opening.get('observedAt') or 0) < fresh_after
            or progress.observed_at < fresh_after
            or opening.get('currentBlockId') != progress.current_block_id):
        raise ValueError('重新寻路需要本次出发返回的地图和当前位置')
    if opening.get('guildId') and progress.guild_id and opening['guildId'] != progress.guild_id:
        raise ValueError('地图与接口进度的公会不一致')
    original = json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
    hashes = {hashlib.sha256(name.encode('utf-8')).hexdigest()[:16]
              for name in (account_alias, account_scope) if name}
    if original is None and not path.exists():
        if not account_alias or not progress.enter_id:
            raise ValueError('没有交接记录，需确认当前账号和对局编号')
        state = dict(schemaVersion=1, state='waiting_for_game_resume', startedAt=fresh_after,
                     expectedEnterId=progress.enter_id, expectedMapSignature=_map_signature(progress.map_nodes))
    else:
        if not isinstance(original, dict) or original.get('state') not in ('active', 'waiting_for_game_resume'):
            raise ValueError('原交接记录无效，保留原路线')
        if original.get('accountHash') not in hashes:
            raise ValueError('原交接记录属于其他账号，保留原路线')
        if not (original.get('expectedMapSignature') or original.get('confirmedMapSignature')
                or (progress.enter_id and (original.get('expectedEnterId') or original.get('confirmedEnterId')))):
            raise ValueError('原交接记录缺少本局地图或对局编号')
        state = dict(original)
    ok, detail = _validate_resume(state, opening, route_text, progress)
    if not ok:
        raise ValueError(detail)
    state.update(routeSha256=hashlib.sha256(route_text.strip().encode('utf-8')).hexdigest(),
                 accountHash=hashlib.sha256(account_alias.encode('utf-8')).hexdigest()[:16],
                 replannedAtBlock=progress.current_block_id)
    saved = json.loads(selected.read_text(encoding='utf-8')) if selected.exists() else None
    chosen = dict(enterId=progress.enter_id, mapList=opening['mapList'], routeText=route_text,
                  mapSignature=state['confirmedMapSignature'], selectedAt=state['startedAt'])
    _write_json(selected, chosen)
    try:
        _write_json(path, state)
        try:
            yield
        except BaseException:
            if original is None:
                path.unlink(missing_ok=True)
            else:
                _write_json(path, original)
            raise
    except BaseException:
        if saved is None:
            selected.unlink(missing_ok=True)
        else:
            _write_json(selected, saved)
        raise
