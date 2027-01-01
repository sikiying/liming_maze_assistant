"""Small HTTP boundary to the original Lanly109 team decision engine.

The model, search and simulation remain in the upstream service.  This module
only sends the current state, remembers actual attempts and validates plans
before the desktop assistant is allowed to click any character.
"""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
import http.client
import json
import math
import socket
import threading
from urllib.parse import urlsplit
from uuid import uuid4


DEFAULT_ENDPOINT = "http://127.0.0.1:8081"
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_CONNECT_SECONDS = 5
_MAX_INT = 2**31 - 1


class LanlyDecisionError(RuntimeError):
    """An unavailable service or an unsafe/unsupported team plan."""

    def __init__(self, message, *, retryable=False, cancelled=False):
        super().__init__(message)
        self.retryable, self.cancelled = bool(retryable), bool(cancelled)


def _int(value, field, minimum=0, maximum=_MAX_INT):
    if type(value) is not int or not minimum <= value <= maximum:
        raise LanlyDecisionError(f"Lanly109 决策数据无效：{field}")
    return value


def _ids(values, field, *, unique=True):
    if not isinstance(values, (list, tuple)) or len(values) > 4096:
        raise LanlyDecisionError(f"Lanly109 决策数据无效：{field}")
    result = [_int(value, field, 1) for value in values]
    if unique and len(set(result)) != len(result):
        raise LanlyDecisionError(f"Lanly109 决策数据含重复 ID：{field}")
    return sorted(result)


def battle_key(uid, state):
    """Do not share failures between accounts, runs, nodes or quests."""
    if not isinstance(state, dict):
        raise LanlyDecisionError("Lanly109 当前战斗状态不完整")
    return (_int(uid, "uid", 1, 2**63 - 1),
            _int(state.get("enter_id"), "enter_id", 1),
            _int(state.get("block_id"), "block_id", 1),
            _int(state.get("quest_id"), "quest_id", 1),
            _int(state.get("difficulty"), "difficulty", 1))


def _training(value):
    if not isinstance(value, dict):
        raise LanlyDecisionError("Lanly109 帐号加成数据不完整")
    result = {}
    for name, id_field, level_field in (
        ("talent_levels", "talent_id", "level"),
        ("talent_skill_nodes", "node_id", "enhance_level"),
    ):
        rows = value.get(name)
        if not isinstance(rows, list) or len(rows) > 4096:
            raise LanlyDecisionError("Lanly109 帐号加成数据不完整")
        result[name] = []
        for row in rows:
            if not isinstance(row, dict):
                raise LanlyDecisionError("Lanly109 帐号加成数据无效")
            result[name].append({id_field: _int(row.get(id_field), id_field, 1),
                                 level_field: _int(row.get(level_field), level_field)})
    if "master_skill_node" in value:
        row = value["master_skill_node"]
        if not isinstance(row, dict):
            raise LanlyDecisionError("Lanly109 大师技能数据无效")
        result["master_skill_node"] = {
            "node_id": _int(row.get("node_id"), "node_id", 1),
            "enhance_level": _int(row.get("enhance_level"), "enhance_level"),
        }
    rows = value.get("role_mastery")
    if not isinstance(rows, list) or len(rows) > 128:
        raise LanlyDecisionError("Lanly109 职能练度数据不完整")
    result["role_mastery"] = []
    for row in rows:
        if not isinstance(row, dict):
            raise LanlyDecisionError("Lanly109 职能练度数据无效")
        mastery = {"unit_role_id": _int(row.get("unit_role_id"), "unit_role_id", 1)}
        for name, minimum in (("slot_levels", 0), ("enhance_levels", -1)):
            slots = row.get(name)
            if not isinstance(slots, list) or len(slots) != 4:
                raise LanlyDecisionError("Lanly109 职能练度应包含四个槽位")
            mastery[name] = [_int(slot, name, minimum) for slot in slots]
        result["role_mastery"].append(mastery)
    result["labyrinth_enhanced_node_ids"] = _ids(
        value.get("labyrinth_enhanced_node_ids"), "labyrinth_enhanced_node_ids")
    return result


def build_team_request(state, *, past_attempts=(), request_id=None):
    """Accept explicit protocol state only; never forward captured API bodies."""
    if not isinstance(state, dict):
        raise LanlyDecisionError("Lanly109 当前战斗状态不完整")
    body = {"protocol_version": 1, "request_id": request_id or uuid4().hex, "kind": "team"}
    for field in ("enter_id", "block_id", "quest_id"):
        body[field] = _int(state.get(field), field, 1)
    body["region"] = _int(state.get("region"), "region", 1, 5)
    body["difficulty"] = _int(state.get("difficulty"), "difficulty", 1)
    if body["difficulty"] != 5:
        raise LanlyDecisionError("Lanly109 当前编队模型仅支持难度 5")
    body["gold"] = _int(state.get("gold"), "gold")
    body["owned_unit_ids"] = _ids(state.get("owned_unit_ids"), "owned_unit_ids")
    if not body["owned_unit_ids"]:
        raise LanlyDecisionError("Lanly109 尚未取得完整可用角色池")
    body["owned_relic_ids"] = _ids(state.get("owned_relic_ids"), "owned_relic_ids", unique=False)
    party_count = _int(state.get("party_count"), "party_count", 1, 3)
    if party_count not in (1, 3):
        raise LanlyDecisionError("Lanly109 首领请求需要 party_count=3")
    body["party_count"] = party_count
    body["past_attempts"] = deepcopy(list(past_attempts))
    if len(body["past_attempts"]) > 256:
        raise LanlyDecisionError("Lanly109 当前关卡尝试次数过多，请停止自动挑战")
    if "unit_npc_flags" in state:
        flags = state["unit_npc_flags"]
        if not isinstance(flags, list) or len(flags) > 4096:
            raise LanlyDecisionError("Lanly109 NPC 标记无效")
        checked = []
        seen = set()
        for flag in flags:
            if not isinstance(flag, dict) or type(flag.get("is_npc")) is not bool:
                raise LanlyDecisionError("Lanly109 NPC 标记无效")
            unit = _int(flag.get("unit_id"), "unit_id", 1)
            if unit in seen or unit not in body["owned_unit_ids"]:
                raise LanlyDecisionError("Lanly109 NPC 标记与当前角色池不一致")
            seen.add(unit)
            checked.append({"unit_id": unit, "is_npc": flag["is_npc"]})
        body["unit_npc_flags"] = sorted(checked, key=lambda row: row["unit_id"])
    if state.get("account_training") is not None:
        body["account_training"] = _training(state["account_training"])
    if state.get("account_name"):
        name = state["account_name"]
        if isinstance(name, str) and len(name.encode("utf-8")) <= 128 and all(ord(c) >= 32 for c in name):
            body["account_name"] = name
    return body


def _parties(parties, request, *, require_complete=True):
    if not isinstance(parties, list) or not 1 <= len(parties) <= 3:
        raise LanlyDecisionError("Lanly109 返回的队伍数量无效")
    expected = request["party_count"]
    if expected == 1 and len(parties) != 1:
        raise LanlyDecisionError("Lanly109 单队战斗返回了多支队伍")
    if expected == 3:
        if request["region"] not in (3, 5) or (request["region"] == 5 and len(parties) != 3):
            raise LanlyDecisionError("Lanly109 第五层首领必须返回三支队伍")
    owned = set(request["owned_unit_ids"])
    used = set()
    result = []
    size = min(5, len(owned)) if expected == 1 else 5
    for party in parties:
        if not isinstance(party, list) or not 1 <= len(party) <= 5:
            raise LanlyDecisionError("Lanly109 返回了空队伍或超过五人的队伍")
        checked = _ids(party, "parties")
        if require_complete and len(checked) != size:
            raise LanlyDecisionError("Lanly109 返回的队伍人数不足")
        if not set(checked) <= owned:
            raise LanlyDecisionError("Lanly109 返回了当前未拥有的角色")
        if used.intersection(checked):
            raise LanlyDecisionError("Lanly109 多支队伍重复使用了角色")
        used.update(checked)
        result.append(checked)
    return result


class LanlyTeamDecisionClient:
    def __init__(self, endpoint=DEFAULT_ENDPOINT, timeout=100):
        parsed = urlsplit(endpoint)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ("", "/", "/labyrinth/decision")):
            raise LanlyDecisionError("Lanly109 决策服务地址无效")
        try:
            port = parsed.port
            timeout = float(timeout)
        except (TypeError, ValueError) as exc:
            raise LanlyDecisionError("Lanly109 服务地址或超时设置无效") from exc
        if not math.isfinite(timeout) or not 1 <= timeout <= 120:
            raise LanlyDecisionError("Lanly109 决策超时应为 1～120 秒")
        self.endpoint = endpoint.rstrip("/")
        self._host, self._port, self._secure = parsed.hostname, port, parsed.scheme == "https"
        self.timeout = timeout
        self._lock = threading.RLock()
        self._attempts = OrderedDict()
        self._events = {}
        self._cache = OrderedDict()
        self._epoch = 0
        self._active_requests = []
        self._post_context = threading.local()

    @staticmethod
    def _abort_request(request, *, timed_out=False):
        if timed_out:
            request['timed_out'].set()
        request['cancelled'].set()
        # HTTPConnection clears its sock after receiving Connection: close,
        # while HTTPResponse.fp still owns that same socket. Keep our original
        # reference so a stalled body read can be interrupted safely as well.
        with request['abort_lock']:
            sockets = (request.get('socket'), getattr(request['connection'], 'sock', None))
            seen = set()
            for current in sockets:
                if current is None or id(current) in seen:
                    continue
                seen.add(id(current))
                try:
                    current.shutdown(socket.SHUT_RDWR)
                except (OSError, ValueError):
                    pass
                # A Windows recv held by SocketIO may survive shutdown(), and
                # socket.close() defers the OS close while makefile refs exist.
                # Detach invalidates the shared Python socket before closing
                # its handle, so later response cleanup cannot close a reused
                # handle. Neither operation waits for BufferedReader's lock.
                detach = getattr(current, 'detach', None)
                if detach is not None:
                    try:
                        handle = detach()
                        if handle != -1:
                            socket.close(handle)
                    except (OSError, ValueError):
                        pass
        # Do not close response.fp from the UI thread: BufferedReader.close()
        # can wait for its read lock. The awakened worker owns final cleanup.

    @staticmethod
    def _check_request_cancelled(request):
        if request['timed_out'].is_set():
            raise LanlyDecisionError('Lanly109 决策请求已超过总时限', retryable=True)
        if request['cancelled'].is_set():
            raise LanlyDecisionError('旧的 Lanly109 决策请求已取消', cancelled=True)

    def clear(self):
        with self._lock:
            self._epoch += 1
            self._attempts.clear()
            self._events.clear()
            self._cache.clear()
            active = list(self._active_requests)
        for request in active:
            self._abort_request(request)

    def invalidate(self):
        """Drop cached/in-flight plans while retaining real battle evidence."""
        with self._lock:
            self._epoch += 1
            self._cache.clear()
            active = list(self._active_requests)
        for request in active:
            self._abort_request(request)

    def export_history(self):
        """Transfer only game attempt evidence when our private worker restarts."""
        with self._lock:
            return {"version": 1, "contexts": [
                {"key": list(key), "attempts": deepcopy(attempts),
                 "events": sorted(self._events.get(key, set()))}
                for key, attempts in self._attempts.items()]}

    def import_history(self, history):
        """Validate and atomically restore an owned client's attempt snapshot."""
        if not isinstance(history, dict) or history.get("version") != 1:
            raise LanlyDecisionError("Lanly109 战斗历史格式无效")
        contexts = history.get("contexts")
        if not isinstance(contexts, list) or len(contexts) > 32:
            raise LanlyDecisionError("Lanly109 战斗历史数量无效")
        attempts, events = OrderedDict(), {}
        for context in contexts:
            if not isinstance(context, dict):
                raise LanlyDecisionError("Lanly109 战斗历史格式无效")
            key = context.get("key")
            if not isinstance(key, list) or len(key) != 5:
                raise LanlyDecisionError("Lanly109 战斗历史账号或关卡标识无效")
            key = tuple(_int(value, "history key", 1, 2**63-1 if index == 0 else _MAX_INT)
                        for index, value in enumerate(key))
            if key[-1] != 5 or key in attempts:
                raise LanlyDecisionError("Lanly109 战斗历史难度或重复标识无效")
            rows, event_ids = context.get("attempts"), context.get("events")
            if not isinstance(rows, list) or len(rows) > 256 or not isinstance(event_ids, list) or len(event_ids) > 256:
                raise LanlyDecisionError("Lanly109 战斗历史尝试次数无效")
            validated = []
            for row in rows:
                if not isinstance(row, dict) or row.get("outcome") not in ("defeat", "victory", "unknown"):
                    raise LanlyDecisionError("Lanly109 战斗历史结果无效")
                parties = row.get("parties")
                if not isinstance(parties, list) or not 1 <= len(parties) <= 3:
                    raise LanlyDecisionError("Lanly109 战斗历史队伍数量无效")
                formation, used = [], set()
                for party in parties:
                    if not isinstance(party, list) or not 1 <= len(party) <= 5:
                        raise LanlyDecisionError("Lanly109 战斗历史队伍人数无效")
                    checked = _ids(party, "history parties")
                    if used.intersection(checked):
                        raise LanlyDecisionError("Lanly109 战斗历史跨队重复角色")
                    used.update(checked)
                    formation.append(checked)
                validated.append({"parties": formation, "outcome": row["outcome"]})
            if any(not isinstance(event, str) or len(event) > 512 for event in event_ids):
                raise LanlyDecisionError("Lanly109 战斗历史事件标识无效")
            attempts[key], events[key] = validated, set(event_ids)
        with self._lock:
            self._epoch += 1
            self._attempts, self._events = attempts, events
            self._cache.clear()

    def _post(self, uid, body):
        connection_type = http.client.HTTPSConnection if self._secure else http.client.HTTPConnection
        # A fresh TCP/TLS connection has no published socket to cancel yet.
        # Bound that phase separately from the longer model inference wait.
        connection = connection_type(self._host, self._port,
                                     timeout=min(self.timeout, MAX_CONNECT_SECONDS))
        request = {'connection':connection, 'socket':None, 'abort_lock':threading.Lock(),
                   'cancelled':threading.Event(), 'timed_out':threading.Event()}
        timer = threading.Timer(self.timeout, lambda: self._abort_request(request, timed_out=True))
        timer.daemon = True
        with self._lock:
            expected_epoch = getattr(self._post_context, 'epoch', self._epoch)
            if expected_epoch != self._epoch:
                connection.close()
                raise LanlyDecisionError('旧的 Lanly109 决策请求已取消', cancelled=True)
            self._active_requests.append(request)
        try:
            timer.start()
            self._check_request_cancelled(request)
            connection.connect()
            request['socket'] = connection.sock
            self._check_request_cancelled(request)
            connection.timeout = self.timeout
            connection.sock.settimeout(self.timeout)
            raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            connection.request("POST", "/labyrinth/decision", body=raw,
                               headers={"uid": str(uid), "Content-Type": "application/json",
                                        "Content-Length": str(len(raw)), "Connection": "close"})
            response = connection.getresponse()
            self._check_request_cancelled(request)
            if response.status != 200:
                raise LanlyDecisionError(f"Lanly109 决策服务返回 HTTP {response.status}",
                                         retryable=response.status in (408,429) or response.status >= 500)
            raw_response = response.read(MAX_RESPONSE_BYTES + 1)
            self._check_request_cancelled(request)
            if len(raw_response) > MAX_RESPONSE_BYTES:
                raise LanlyDecisionError("Lanly109 决策响应过大")
            try:
                return json.loads(raw_response.decode("utf-8"))
            except (UnicodeError, ValueError) as exc:
                raise LanlyDecisionError("Lanly109 决策服务未返回有效 JSON") from exc
        except LanlyDecisionError:
            raise
        except (OSError, http.client.HTTPException, ValueError) as exc:
            self._check_request_cancelled(request)
            raise LanlyDecisionError("无法连接 Lanly109 决策服务或等待响应超时，请检查本地服务", retryable=True) from exc
        finally:
            timer.cancel()
            with self._lock:
                if request in self._active_requests:
                    self._active_requests.remove(request)
            connection.close()

    def decide(self, uid, state):
        key = battle_key(uid, state)
        with self._lock:
            attempts = deepcopy(self._attempts.get(key, []))
            epoch = self._epoch
        body = build_team_request(state, past_attempts=attempts)
        signature_body = dict(body)
        signature_body.pop("request_id")
        signature = (uid, json.dumps(signature_body, sort_keys=True, ensure_ascii=False, allow_nan=False))
        with self._lock:
            if signature in self._cache:
                return deepcopy(self._cache[signature])
        self._post_context.epoch = epoch
        try:
            reply = self._post(uid, body)
        finally:
            del self._post_context.epoch
        if not isinstance(reply, dict) or reply.get("request_id") != body["request_id"]:
            raise LanlyDecisionError("Lanly109 决策响应与当前请求不匹配")
        action = reply.get("action")
        if action not in ("team", "noop", "manual", "retry_run"):
            raise LanlyDecisionError("Lanly109 返回了未知编队动作")
        result = {"action": action}
        if action == "team":
            result["parties"] = _parties(reply.get("parties"), body)
            if any(row["outcome"] == "defeat" and row["parties"] == result["parties"] for row in attempts):
                raise LanlyDecisionError("Lanly109 返回了本关已失败的相同编队，已停止自动选人")
        else:
            for field in ("defeat_count", "max_retries"):
                if field in reply:
                    result[field] = _int(reply[field], field)
        with self._lock:
            if epoch != self._epoch or attempts != self._attempts.get(key, []):
                raise LanlyDecisionError("Lanly109 决策期间战斗状态已变化，请重新获取队伍")
            self._cache[signature] = deepcopy(result)
            while len(self._cache) > 32:
                self._cache.popitem(last=False)
        return result

    def record_attempt(self, uid, state, parties, outcome="defeat", event_id=None):
        """Record only a real battle's full formation, not merely a suggestion."""
        if outcome not in ("defeat", "victory", "unknown"):
            raise LanlyDecisionError("Lanly109 战斗结果类型无效")
        key = battle_key(uid, state)
        request = build_team_request(state)
        formation = _parties(parties, request)
        with self._lock:
            events = self._events.setdefault(key, set())
            if event_id is not None:
                event_id = str(event_id)
                if event_id in events:
                    return False
            rows = self._attempts.setdefault(key, [])
            if len(rows) >= 256:
                raise LanlyDecisionError("Lanly109 当前关卡尝试次数过多，请停止自动挑战")
            rows.append({"parties": formation, "outcome": outcome})
            if event_id is not None:
                events.add(event_id)
            self._attempts.move_to_end(key)
            while len(self._attempts) > 32:
                old_key, _ = self._attempts.popitem(last=False)
                self._events.pop(old_key, None)
            self._cache.clear()
        return True
