# -*- coding: utf-8 -*-
"""mitmproxy addon that publishes labyrinth progress and shop state.

The proxy process is launched by the desktop assistant.  Only the target
response body is retained; request headers, cookies, SID and viewer_id are not
written to disk. Shop entry, purchase and refresh responses additionally
publish a minimal local shop snapshot for API-first purchase decisions.
Explicit channel-login import uses a separate, expiring scope and DPAPI-encrypted
credential exchange; no login body or access key is printed or stored as plaintext.
"""

from __future__ import annotations

import gzip
import json
import os
import sys
import time
import urllib.parse
import zlib
from pathlib import Path
from settlement_history import record_run_start, record_settlement
from runtime_support import atomic_json, atomic_write
from typing import Any, Callable, Optional, Tuple

from labyrinth_progress import (
    LabyrinthProgressStore,
    ProgressUnavailable,
    write_progress_snapshot,
)
from labyrinth_handoff import handoff_path, record_opening
from labyrinth_shop import (
    LabyrinthShopSnapshot,
    extract_response_currency,
    extract_shop_snapshot,
    write_inactive_shop_snapshot,
    write_shop_snapshot,
)
from labyrinth_protocol import decode_pcr_api_body
from game_login_import import GameLoginImportCapture
from labyrinth_api_test import (
    append_api_test_event,
    is_api_test_active,
    write_role_selection_snapshot,
)
from labyrinth_battle_records import BattleRecordCollector
from labyrinth_roster import LabyrinthRosterStore


APP_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
RESUME_PATH = "/labyrinth/resume"
ENTER_PATH = "/labyrinth/enter"
MOVE_PATH = "/labyrinth/move"
SHOP_BUY_PATH = "/labyrinth/shop_buy"
SHOP_RESET_PATH = "/labyrinth/shop_reset"
BATTLE_FINISH_PATH = "/labyrinth/battle_finish"
BATTLE_START_PATH = "/labyrinth/battle_start"
BOSS_BATTLE_START_PATH = "/labyrinth/boss_battle_start"
BOSS_BATTLE_FINISH_PATH = "/labyrinth/boss_battle_finish"
EVENT_EFFECT_PATH = "/labyrinth/event_effect"
CHOICE_REWARD_PATH = "/labyrinth/choice_reward"
SUMMON_UNIT_PATH = "/labyrinth/summon_unit"
UPDATE_DECK_PATH = "/labyrinth/update_deck"
EXIT_PATH = "/labyrinth/exit"


class LabyrinthMitmAddon:
    def running(self):
        """Acknowledge only our parent after mitmproxy bound its own listener."""
        token = os.environ.get('LIMING_MAZE_PROXY_READY_TOKEN', '')
        if len(token) == 32 and all(char in '0123456789abcdef' for char in token):
            print('LIMING_PROXY_READY ' + token, flush=True)

    def __init__(
        self,
        *,
        progress_path: Optional[Path] = None,
        raw_capture_path: Optional[Path] = None,
        shop_state_path: Optional[Path] = None,
        source_label: str = "内置HTTPS代理",
        record_logger: Optional[Callable[[str], None]] = None,
        machine_id: str = "",
    ) -> None:
        self.progress_path = Path(
            progress_path
            or os.environ.get(
                "LIMING_MAZE_PROGRESS_PATH",
                Path(os.environ.get('LIMING_MAZE_USER_DATA_DIR') or APP_DIR) / "logs" / "labyrinth_progress.json",
            )
        ).resolve()
        self.raw_capture_path = Path(
            raw_capture_path
            or os.environ.get(
                "LIMING_MAZE_RAW_CAPTURE_PATH",
                self.progress_path.with_name("labyrinth_resume.body"),
            )
        ).resolve()
        self.login_import = GameLoginImportCapture(self.progress_path, os.environ.get('LIMING_MAZE_DEVICE_ID', ''))
        self.login_import_only = os.environ.get('LIMING_MAZE_LOGIN_IMPORT_ONLY') == '1'
        history_file = os.environ.get('LIMING_MAZE_SCORE_HISTORY_PATH')
        self.score_history_path = Path(history_file) if history_file else None
        if self.login_import_only:
            return
        self.shop_state_path = Path(
            shop_state_path
            or os.environ.get(
                "LIMING_MAZE_SHOP_STATE_PATH",
                self.progress_path.with_name("labyrinth_shop.json"),
            )
        ).resolve()
        # Battle status is written separately from route progress.  A move
        # response can identify quest_id/type even when its request wrapper is
        # opaque and therefore cannot advance currentBlockId.
        self.battle_state_path = self.progress_path.with_name("labyrinth_battle.json")
        self.source_label = str(source_label or "内置HTTPS代理").strip() or "内置HTTPS代理"
        default_history = self.progress_path.with_name("ex_boss_battle_records.jsonl")
        records_path = Path(os.environ.get("LIMING_MAZE_BATTLE_RECORDS_PATH") or default_history).resolve()
        # A legacy queue or marker must never become the active history file.
        if records_path.name.lower().endswith((".pending.jsonl", ".upload-state.json")):
            records_path = default_history
        self.store = LabyrinthProgressStore()
        self.roster = LabyrinthRosterStore(self.progress_path)
        self._record_log = record_logger or (lambda message: print("LIMING_PROXY_RECORD " + str(message), flush=True))
        self.battle_records = BattleRecordCollector(
            records_path,
            machine_id=machine_id or os.environ.get("LIMING_MAZE_DEVICE_ID", ""),
            machine_name=os.environ.get("LIMING_MAZE_DEVICE_NAME", ""),
        )
        self.shop_snapshot: Optional[LabyrinthShopSnapshot] = None
        self.alpha_rupee: Optional[int] = None
        self.alpha_rupee_valid = False
        try:
            write_inactive_shop_snapshot(
                self.shop_state_path,
                source=f"{self.source_label}启动",
            )
        except OSError:
            pass
        write_role_selection_snapshot(self.progress_path, active=False)
        self._write_battle_context(None, source=f"{self.source_label}启动")

    def done(self) -> None:
        collector = getattr(self, "battle_records", None)
        if collector is not None:
            collector.clear()

    @staticmethod
    def _find_battle_status(payload: Any) -> Optional[dict]:
        seen = set()
        def walk(value):
            if isinstance(value, dict):
                marker = id(value)
                if marker in seen:
                    return None
                seen.add(marker)
                status = value.get("status")
                if isinstance(status, dict) and "type" in status:
                    return status
                for child in value.values():
                    found = walk(child)
                    if found is not None:
                        return found
            elif isinstance(value, list):
                for child in value:
                    found = walk(child)
                    if found is not None:
                        return found
            return None
        return walk(payload)

    def _write_battle_context(self, payload: Any, *, source: str = "接口") -> None:
        status = self._find_battle_status(payload) if payload is not None else None
        try:
            status_type = int(status.get("type")) if isinstance(status, dict) else None
        except (TypeError, ValueError):
            status_type = None
        context = {
            "schemaVersion": 1,
            "active": status_type in (5, 6),
            "statusType": status_type,
            "questId": status.get("quest_id", status.get("questId")) if isinstance(status, dict) else None,
            "enemyId": status.get("enemy_id", status.get("enemyId")) if isinstance(status, dict) else None,
            "eventId": status.get("event_id", status.get("eventId")) if isinstance(status, dict) else None,
            "observedAt": time.time(),
            "source": str(source or "接口"),
        }
        target = self.battle_state_path
        atomic_json(target, context)

    def _target_path(self, flow) -> Tuple[str, str]:
        request = getattr(flow, "request", None)
        if request is None:
            return "", ""
        host = str(
            getattr(request, "pretty_host", "")
            or getattr(request, "host", "")
            or ""
        ).lower().rstrip(".")
        path = str(getattr(request, "path", "") or "").split("?", 1)[0].lower().rstrip("/")
        # 游戏区服会使用 le1、l3 等不同主机名。当前位置接口只按稳定路径
        # 批量匹配所有主机，避免主机写死后漏掉真实请求。
        if path in (ENTER_PATH, RESUME_PATH, MOVE_PATH, SHOP_BUY_PATH, SHOP_RESET_PATH,
                    BATTLE_START_PATH, BOSS_BATTLE_START_PATH,
                    BATTLE_FINISH_PATH, BOSS_BATTLE_FINISH_PATH, EVENT_EFFECT_PATH):
            return path, f"{host}{path}"
        if path in (CHOICE_REWARD_PATH, SUMMON_UNIT_PATH, UPDATE_DECK_PATH, EXIT_PATH):
            return path, f"{host}{path}"
        # A victory can open a relic panel, followed by a character panel from
        # another selection endpoint. Observe all labyrinth responses only
        # while this device's opt-in test lease is active.
        if path.startswith("/labyrinth/") and is_api_test_active(self.progress_path):
            return path, f"{host}{path}"
        return "", ""

    @staticmethod
    def _body(flow) -> bytes:
        response = getattr(flow, "response", None)
        if response is None:
            return b""
        # mitmproxy's content property is the reassembled/decompressed HTTP body.
        body = getattr(response, "content", None)
        if body is None:
            body = getattr(response, "raw_content", None)
        if isinstance(body, str):
            return body.encode("utf-8")
        return bytes(body or b"")

    @staticmethod
    def _request_body(flow) -> bytes:
        request = getattr(flow, "request", None)
        if request is None:
            return b""
        body = getattr(request, "content", None)
        if body is None:
            body = getattr(request, "raw_content", None)
        if isinstance(body, str):
            return body.encode("utf-8")
        return bytes(body or b"")

    @staticmethod
    def _decode_request_payload(body: bytes):
        """Decode a request when the game/client changes its body wrapper."""
        if not body:
            return None
        try:
            return decode_pcr_api_body(body)
        except Exception as encrypted_exc:
            candidates = [bytes(body)]
            for decoder in (gzip.decompress, zlib.decompress):
                try:
                    unpacked = decoder(body)
                except Exception:
                    continue
                if unpacked not in candidates:
                    candidates.append(unpacked)

            for candidate in candidates:
                stripped = candidate.strip()
                # Plain JSON is used by a few game/client builds for the
                # lightweight resume request.
                try:
                    value = json.loads(stripped.decode("utf-8"))
                except Exception:
                    value = None
                if isinstance(value, (dict, list)):
                    return value

                # MessagePack without the PCR AES wrapper.
                try:
                    import msgpack  # type: ignore

                    value = msgpack.unpackb(
                        stripped,
                        raw=False,
                        strict_map_key=False,
                    )
                except Exception:
                    value = None
                if isinstance(value, (dict, list)):
                    return value

                # Last-resort form/query encoding; only retain the fields
                # needed for labyrinth progress correlation.
                try:
                    text = stripped.decode("utf-8")
                    fields = urllib.parse.parse_qs(text, keep_blank_values=True)
                except Exception:
                    fields = {}
                if fields:
                    parsed = {}
                    allowed = {
                        "enter_id", "enterId", "block_id", "blockId", "event_id", "choice_id", "eventId", "choiceId",
                        "quest_id", "questId", "enemy_id", "enemyId", "battle_quest_id", "battleQuestId",
                        "battle_log_id", "battleLogId", "unit_id_list", "unitIdList", "unit_ids", "unitIds",
                        "unit_id_array", "unitIdArray", "party", "team", "deck", "unit_list", "unitList",
                        "deck_list", "deckList", "deck_number", "deckNumber",
                        "unit_id_1", "unit_id_2", "unit_id_3", "unit_id_4", "unit_id_5",
                        "difficulty", "difficulty_id", "choice_num", "choiceNum",
                        "lineup_id", "lineup_ids", "lineup_id_list", "shop_lineup_id", "slot_id",
                    }
                    for key, values in fields.items():
                        if key not in allowed or not values:
                            continue
                        raw_value = values[-1]
                        try:
                            parsed[key] = json.loads(raw_value)
                        except Exception:
                            parsed[key] = raw_value
                    if parsed:
                        return parsed
            raise encrypted_exc

    @staticmethod
    def _result_code(payload) -> Optional[int]:
        if not isinstance(payload, dict):
            return None
        headers = payload.get("data_headers")
        if not isinstance(headers, dict):
            return None
        try:
            return int(headers.get("result_code"))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _atomic_write_bytes(path: Path, data: bytes) -> None:
        atomic_write(path, data)

    def _record_run_start(self, opening, response):
        """Only time an actual game opening, never a routine mid-run resume."""
        if self.score_history_path is None or str(response.get("result_code", 1)) != "1":
            return
        enter_id = opening["enterId"]
        if opening["endpoint"] == RESUME_PATH:
            current = opening["currentBlockId"]
            if current is not None:
                if not any(n["block_id"] == current and n["area"] == n["column"] == 1
                           for n in opening["mapList"]):
                    return
            # At the initial role selection the game may omit the block or
            # run ID. Only the selected full map can supply that missing proof.
            data = response.get("data") if isinstance(response.get("data"), dict) else response
            unplaced = str(data.get("block_id", data.get("currentBlockId"))) == "0"
            if not enter_id or (current is None and not unplaced):
                try:
                    state = json.loads(handoff_path(self.progress_path).read_text(encoding="utf-8"))
                except FileNotFoundError:
                    return
                if (not isinstance(state, dict) or state.get("state") != "waiting_for_game_resume"
                        or state.get("expectedMapSignature") != opening["mapSignature"]
                        or (enter_id and state.get("expectedEnterId") not in (None, enter_id))):
                    return
                enter_id = enter_id or state.get("expectedEnterId")
        record_run_start(self.score_history_path, enter_id, opening["observedAt"])

    def response(self, flow) -> None:
        self.login_import.response(flow)
        if self.login_import_only:
            return
        target_path, matched_url = self._target_path(flow)
        if not target_path:
            return
        response = getattr(flow, "response", None)
        try:
            status_code = int(getattr(response, "status_code", 200) or 200)
        except (TypeError, ValueError):
            status_code = 0
        if not 200 <= status_code < 300:
            append_api_test_event(self.progress_path, endpoint=target_path,
                                  http_status=status_code, error=f"HTTP状态={status_code}")
            print(
                f"LIMING_PROXY_ERROR {target_path} HTTP状态={status_code}，未更新进度",
                flush=True,
            )
            return
        response_body = b""
        response_payload = None
        result_code = None
        snapshot = None
        test_shop = None
        test_error = ""
        processing_error = ""
        try:
            response_body = self._body(flow)
            if not response_body:
                raise ProgressUnavailable(f"{target_path} 响应正文为空")
            response_payload = decode_pcr_api_body(response_body)
            result_code = self._result_code(response_payload)
            if result_code not in (None, 1):
                if result_code == 6002:
                    print(f"LIMING_PROXY_SESSION_REJECTED {target_path}", flush=True)
                raise ProgressUnavailable(
                    f"{target_path} result_code={result_code}，未更新进度"
                )
            response_alpha_rupee, _currency_source = extract_response_currency(response_payload)
            if response_alpha_rupee is not None:
                self.alpha_rupee = response_alpha_rupee
                self.alpha_rupee_valid = True
            else:
                data = response_payload.get("data", {}) if isinstance(response_payload, dict) else {}
                status = data.get("status", {}) if isinstance(data, dict) else {}
                # Entering a shop and selecting a purchased character do not
                # spend currency. Other amount-less responses may award/spend
                # money, so an older balance is then diagnostic only.
                no_currency_change = bool(
                    target_path == SUMMON_UNIT_PATH
                    or (target_path == MOVE_PATH and isinstance(status, dict) and status.get("type") == 7)
                )
                if not no_currency_change:
                    self.alpha_rupee_valid = False

            if target_path in (
                RESUME_PATH, MOVE_PATH, EVENT_EFFECT_PATH,
                BATTLE_START_PATH, BOSS_BATTLE_START_PATH,
                BATTLE_FINISH_PATH, BOSS_BATTLE_FINISH_PATH,
            ):
                self._write_battle_context(
                    response_payload,
                    source=f"{self.source_label} {target_path}",
                )

            # Event 1107 returns the complete recruitable roster.  Keep this
            # tiny live state separate from the text logs so the automation
            # can distinguish it from the initial three-person selection.
            # Every response that can open or finish a selection panel updates
            # one atomic API snapshot.  A battle_finish response may contain a
            # fresh relic/role panel, so it must never blindly clear a valid
            # selection from the same response.
            if target_path in (
                ENTER_PATH, RESUME_PATH, MOVE_PATH, EVENT_EFFECT_PATH, BATTLE_FINISH_PATH,
                BOSS_BATTLE_FINISH_PATH, CHOICE_REWARD_PATH, SUMMON_UNIT_PATH,
                SHOP_BUY_PATH,
            ):
                write_role_selection_snapshot(
                    self.progress_path, response_payload,
                    endpoint=target_path,
                    active=None,
                )
            elif target_path in (BATTLE_START_PATH, BOSS_BATTLE_START_PATH):
                write_role_selection_snapshot(
                    self.progress_path, endpoint=target_path, active=False,
                )

            # Publish the shop response before decoding the move request.  The
            # response is authoritative for the test page and remains useful
            # even when a client build uses an unsupported request wrapper.
            if (target_path in (RESUME_PATH, MOVE_PATH, SHOP_BUY_PATH, SHOP_RESET_PATH, ENTER_PATH)
                    or (target_path in (SUMMON_UNIT_PATH, CHOICE_REWARD_PATH)
                        and self.shop_snapshot is not None and self.shop_snapshot.active)):
                purchase_request = None
                if target_path == SHOP_BUY_PATH:
                    try:
                        purchase_request = self._decode_request_payload(self._request_body(flow))
                    except Exception:
                        # A response amount is still valid if the request
                        # format is unavailable. Never log session content.
                        pass
                shop_snapshot = extract_shop_snapshot(
                    response_payload,
                    source=f"{self.source_label} {target_path}",
                    observed_at=time.time(),
                    previous=self.shop_snapshot,
                    currency_override=self.alpha_rupee,
                    currency_override_observed=self.alpha_rupee_valid,
                    purchase_request=purchase_request,
                )
                self.shop_snapshot = shop_snapshot
                if shop_snapshot.after_currency_num is not None:
                    self.alpha_rupee = shop_snapshot.after_currency_num
                write_shop_snapshot(self.shop_state_path, shop_snapshot)
                test_shop = shop_snapshot.to_public_dict()

            request_payload = None
            request_decode_error = ""
            request_body = self._request_body(flow) if target_path in (
                ENTER_PATH, RESUME_PATH, MOVE_PATH, EVENT_EFFECT_PATH,
                BATTLE_START_PATH, BOSS_BATTLE_START_PATH,
                BATTLE_FINISH_PATH, BOSS_BATTLE_FINISH_PATH,
                UPDATE_DECK_PATH, EXIT_PATH, CHOICE_REWARD_PATH, SHOP_BUY_PATH,
            ) else b""
            if request_body:
                try:
                    request_payload = self._decode_request_payload(request_body)
                except Exception as request_exc:
                    if target_path in (ENTER_PATH, RESUME_PATH, EVENT_EFFECT_PATH):
                        # The resume response itself already contains the
                        # authoritative block_id + map_list.  Some client
                        # versions encode the request differently, so a
                        # request decode failure must not discard a valid
                        # response.  The move endpoint remains strict because
                        # its response intentionally has no block_id.
                        print(
                            "LIMING_PROXY_WARN "
                            f"{target_path} 请求正文无法解码，已忽略请求字段：{request_exc}",
                            flush=True,
                        )
                    else:
                        # Keep the decoded response for the API test page. The
                        # route progress worker will report the missing request
                        # correlation separately below.
                        print(
                            "LIMING_PROXY_WARN "
                            f"{target_path} 请求正文无法解码，保留响应供接口测试：{request_exc}",
                            flush=True,
                        )
                        request_decode_error = str(request_exc)

            if target_path == EXIT_PATH and self.score_history_path is not None:
                try:
                    record_settlement(self.score_history_path, request_payload, response_payload, response_body)
                except (OSError, ValueError) as exc:
                    self._record_log('保存结算分数失败：' + str(exc))

            # Ownership is independent of route parsing and the opt-in API
            # test lease. Publish every successful acquisition/deck update.
            try:
                self.roster.observe(target_path, response_payload, request_payload)
            except Exception as roster_exc:
                print("LIMING_PROXY_WARN 角色接口状态更新失败：" + str(roster_exc), flush=True)

            # Battle records are independent from route progress.  Observe the
            # decoded request even when the response carries no map/status data.
            if target_path in (
                BATTLE_START_PATH, BOSS_BATTLE_START_PATH,
                BATTLE_FINISH_PATH, BOSS_BATTLE_FINISH_PATH,
            ):
                try:
                    battle_context = {}
                    try:
                        # event_effect/move normally publishes the battle quest
                        # just before battle_start.  Supplying that snapshot
                        # lets the collector classify EX runs even when the
                        # battle request itself is an opaque wrapper.
                        battle_context = self.store.snapshot(120.0).to_public_dict()
                    except Exception:
                        battle_context = {}
                    self.battle_records.observe(
                        target_path, request_payload, response_payload,
                        context=battle_context,
                    )
                except Exception as record_exc:
                    # A local history write failure must never discard a valid
                    # game response or stop the HTTPS proxy.
                    self._record_log("EX/Boss本地战斗记录保存失败：" + str(record_exc))

            if target_path in (ENTER_PATH, RESUME_PATH):
                opening = record_opening(
                    self.progress_path, response_payload, endpoint=target_path,
                    request=request_payload, observed_at=time.time(),
                )
                if opening is not None:
                    try:
                        self._record_run_start(opening, response_payload)
                    except (OSError, ValueError, RecursionError) as exc:
                        self._record_log("保存本局开始时间失败：" + str(exc))
                    print("LIMING_PROXY_MAP "
                          f"source={target_path.rsplit('/', 1)[-1]} "
                          f"enterId={opening['enterId'] or 'unavailable'} nodes={len(opening['mapList'])}",
                          flush=True)
            if target_path == RESUME_PATH:
                # Resume responses contain map_list + block_id. Some client
                # versions send an opaque request without a readable enter_id;
                # the complete map fingerprint is the handoff fallback.
                payload = {
                    "response": response_payload,
                    "request": request_payload,
                }
                snapshot = self.store.ingest(
                    payload,
                    source=f"{self.source_label} labyrinth/resume",
                    observed_at=time.time(),
                )
            elif target_path == MOVE_PATH:
                if request_payload is None:
                    raise ProgressUnavailable(
                        "labyrinth/move 请求正文无法解码，未更新路线位置"
                        if request_decode_error else "labyrinth/move 请求正文为空，未更新路线位置"
                    )
                # The move response has status/rewards but no block_id.  Advance
                # only after a successful response, using its paired request's
                # block_id and the map previously supplied by resume.  Keep the
                # response beside the request so status.event_id is published
                # together with the progress snapshot; the desktop can then
                # classify event pages from the API without image/OCR scanning.
                snapshot = self.store.ingest(
                    {"response": response_payload, "request": request_payload},
                    source=f"{self.source_label} labyrinth/move",
                    observed_at=time.time(),
                )
            elif target_path in (EVENT_EFFECT_PATH, BATTLE_FINISH_PATH):
                request_data = request_payload if isinstance(request_payload, dict) else {}
                if isinstance(request_data.get("data"), dict):
                    request_data = request_data["data"]
                snapshot = self.store.update_status(
                    response_payload,
                    source=f"{self.source_label} {target_path}",
                    origin_event_id=request_data.get("event_id"),
                    choice_id=request_data.get("choice_id"),
                )
            else:
                # Purchases, refreshes and battle results do not carry route
                # map progress; their responses are independently useful.
                snapshot = None
            if target_path in (RESUME_PATH, MOVE_PATH) and snapshot is None:
                raise ProgressUnavailable("响应中没有同时出现 currentBlockId 与 map_list")
            if target_path == RESUME_PATH:
                self._atomic_write_bytes(self.raw_capture_path, response_body)
            if snapshot is not None:
                write_progress_snapshot(self.progress_path, snapshot)
        except Exception as exc:
            test_error = str(exc)
            if response_payload is not None:
                processing_error = test_error
                test_error = ""
            if target_path == RESUME_PATH and response_body:
                # Keep the failed response for diagnosis without exposing
                # cookies or headers.  It is deliberately separate from the
                # active capture path so the provider will not repeatedly
                # consume an invalid packet.
                try:
                    failed_path = self.raw_capture_path.with_name(
                        self.raw_capture_path.name + ".failed"
                    )
                    self._atomic_write_bytes(failed_path, response_body)
                    response_meta = getattr(flow, "response", None)
                    content_type = ""
                    if response_meta is not None:
                        headers = getattr(response_meta, "headers", None)
                        if headers is not None:
                            try:
                                content_type = str(headers.get("content-type", ""))
                            except Exception:
                                content_type = ""
                    print(
                        "LIMING_PROXY_ERROR "
                        f"resume正文解码失败：len={len(response_body)} "
                        f"head={response_body[:16].hex()} "
                        f"content-type={content_type or '-'} "
                        f"诊断文件={failed_path}",
                        flush=True,
                    )
                except Exception:
                    pass
            print("LIMING_PROXY_ERROR " + str(exc), flush=True)
            return
        finally:
            append_api_test_event(
                self.progress_path, endpoint=target_path, payload=response_payload,
                shop=test_shop, progress=snapshot.to_public_dict() if snapshot else None,
                http_status=status_code, result_code=result_code, error=test_error,
                processing_error=processing_error,
            )
        if snapshot is not None:
            print(
                "LIMING_PROXY_PROGRESS "
                f"source={target_path.rsplit('/', 1)[-1]} "
                f"match={matched_url} "
                f"currentBlockId={snapshot.current_block_id} "
                f"area={snapshot.area} column={snapshot.column} row={snapshot.row} "
                f"shop={'yes' if self.shop_snapshot and self.shop_snapshot.active else 'no'}",
                flush=True,
            )
        elif target_path in (SHOP_BUY_PATH, SHOP_RESET_PATH):
            lineup_count = len(self.shop_snapshot.lineup) if self.shop_snapshot else 0
            currency = self.shop_snapshot.after_currency_num if self.shop_snapshot else None
            print(
                "LIMING_PROXY_SHOP "
                f"source={target_path.rsplit('/', 1)[-1]} match={matched_url} lineup={lineup_count} "
                f"after_currency_num={currency if currency is not None else '-'}",
                flush=True,
            )
        else:
            print(
                "LIMING_PROXY_API "
                f"source={target_path.rsplit('/', 1)[-1]} match={matched_url}",
                flush=True,
            )


# mitmproxy gives loaded scripts the dedicated ``__mitmproxy_script__`` module
# name.  Avoid constructing the global script addon during ordinary imports:
# offline tools and tests create their own separately configured instances.
addons = [LabyrinthMitmAddon()] if __name__.startswith("__mitmproxy_script__") else []
