# -*- coding: utf-8 -*-
"""Normalise the labyrinth shop API responses.

The game returns the shop lineup from both ``/labyrinth/move`` (when entering a
shop), ``/labyrinth/shop_buy`` (after a purchase) and ``/labyrinth/shop_reset``
(after refreshing). Keeping this small
normaliser separate from the route progress store lets the desktop use the
authoritative item order/currency while retaining the existing visual fallback.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from runtime_support import atomic_json
from typing import Any, Dict, Iterable, List, Mapping, Optional


def _key_text(key: Any) -> str:
    if isinstance(key, bytes):
        try:
            return key.decode("utf-8")
        except UnicodeDecodeError:
            return repr(key)
    return str(key)


def _normalise(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {_key_text(k): _normalise(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalise(v) for v in value]
    return value


def _as_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _walk(value: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _response_data(payload: Any) -> Dict[str, Any]:
    normal = _normalise(payload)
    if not isinstance(normal, dict):
        return {}
    data = normal.get("data")
    return data if isinstance(data, dict) else normal


def _status(data: Dict[str, Any]) -> Dict[str, Any]:
    status = data.get("status")
    return status if isinstance(status, dict) else {}


def extract_alpha_rupee(payload: Any) -> Optional[int]:
    """Find the current labyrinth currency in any decoded API response.

    ``labyrinth/resume`` exposes it as ``alpha_rupee`` while move/shop_buy
    builds may expose ``after_currency_num``.  Keep this lookup recursive so
    both response envelopes used by the game are accepted.
    """
    normal = _normalise(payload)
    for mapping in _walk(normal):
        for key in ("alpha_rupee", "alphaRupee"):
            if key in mapping:
                value = _as_int(mapping.get(key))
                if value is not None:
                    return value
    return None


def extract_response_currency(payload: Any):
    """Return an explicit post-response balance and its field name."""
    data = _response_data(payload)
    for mapping in _walk(data):
        for key in ("after_currency_num", "afterCurrencyNum"):
            value = _as_int(mapping.get(key))
            if value is not None and value >= 0:
                return value, "after_currency_num"
    value = extract_alpha_rupee(data)
    return (value, "alpha_rupee") if value is not None and value >= 0 else (None, "")


def _purchase_lineup(previous, data, request):
    """Apply only an unambiguous successful purchase to this shop's inventory."""
    rows = [dict(row) for row in previous.lineup]
    purchase = data.get("purchase_list", [])
    request = _response_data(request)
    requested = next((_as_int(request.get(k)) for k in ("lineup_id", "shop_lineup_id", "slot_id")
                      if _as_int(request.get(k)) is not None), None)
    entries = purchase if isinstance(purchase, list) and purchase else [None]
    for entry in entries:
        matches = [row for row in rows if not row["is_sold"] and row["availability"] != 3]
        if requested is not None:
            matches = [row for row in matches if row["lineup_id"] == requested]
        if isinstance(entry, dict):
            matches = [row for row in matches if row["reward_type"] == _as_int(entry.get("type"))
                       and row["reward_id"] == _as_int(entry.get("id"))]
        elif requested is None:
            return None
        if len(matches) != 1:
            return None
        matches[0].update(is_sold=1, availability=3)
    return _lineup({"lineup": rows})


def _lineup(status: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = status.get(
        "shop_lineup_list",
        status.get("shopLineupList", status.get("lineup", status.get("shop_lineup", []))),
    )
    if not isinstance(raw, list):
        return []
    result: List[Dict[str, Any]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        sold_raw = item.get("is_sold", item.get("isSold", item.get("sold", item.get("soldOut"))))
        sold_value = int(sold_raw) if isinstance(sold_raw, bool) else (_as_int(sold_raw, 0) or 0)
        row = {
            "lineup_id": _as_int(item.get("lineup_id", item.get("lineupId")), index) or index,
            "reward_type": _as_int(item.get("reward_type", item.get("rewardType")), 0) or 0,
            "reward_id": _as_int(item.get("reward_id", item.get("rewardId")), 0) or 0,
            "reward_count": _as_int(item.get("reward_count", item.get("rewardCount")), 1) or 1,
            "is_sold": sold_value,
            "availability": _as_int(item.get("availability", item.get("status")), 0) or 0,
            "price": _as_int(
                item.get(
                    "price",
                    item.get(
                        "buy_price",
                        item.get("buyPrice", item.get("shop_price", item.get("cost"))),
                    ),
                ),
                0,
            ) or 0,
        }
        result.append(row)
    # shop_buy keeps the stable lineup IDs in the response, but the game UI
    # moves sold cards to the end.  Partition explicitly instead of treating
    # lineup_id/the raw response index as the current clickable screen slot.
    result = ([row for row in result if not row["is_sold"] and row["availability"] != 3]
              + [row for row in result if row["is_sold"] or row["availability"] == 3])
    for slot, row in enumerate(result, start=1):
        row["slot"] = slot
    return result


@dataclass(frozen=True)
class LabyrinthShopSnapshot:
    active: bool
    shop_type: Optional[int]
    shop_group_id: Optional[int]
    shop_reset_count: Optional[int]
    lineup: tuple
    after_currency_num: Optional[int]
    observed_at: float
    source: str
    currency_source: str = ""
    # Distinguish a valid empty lineup (all cards sold / server returned an
    # empty list) from a response that did not contain lineup data at all.
    # Missing inventory falls back only for item identities. An explicit
    # balance and refresh count remain authoritative independently of it.
    lineup_present: bool = False
    currency_observed: bool = False
    refresh_cost: Optional[int] = None

    @property
    def age_seconds(self) -> float:
        return max(0.0, time.time() - float(self.observed_at))

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "schemaVersion": 1,
            "active": bool(self.active),
            "shopType": self.shop_type,
            "shopGroupId": self.shop_group_id,
            "shopResetCount": self.shop_reset_count,
            "lineup": [dict(row) for row in self.lineup],
            "afterCurrencyNum": self.after_currency_num,
            "observedAt": self.observed_at,
            "source": self.source,
            "currencySource": self.currency_source,
            "lineupPresent": bool(self.lineup_present),
            "currencyObserved": bool(self.currency_observed),
            "refreshCost": self.refresh_cost,
        }


def extract_shop_snapshot(
    payload: Any,
    *,
    source: str = "接口",
    observed_at: Optional[float] = None,
    previous: Optional[LabyrinthShopSnapshot] = None,
    active: Optional[bool] = None,
    currency_override: Optional[int] = None,
    currency_override_observed: bool = False,
    purchase_request: Any = None,
) -> LabyrinthShopSnapshot:
    """Extract a shop state from a decoded move/shop_buy/shop_reset response."""

    data = _response_data(payload)
    status = _status(data)
    raw_type = status.get("type")
    shop_type = _as_int(raw_type)
    status_lineup_keys = ("shop_lineup_list", "shopLineupList")
    data_lineup_keys = ("shop_lineup_list", "shopLineupList", "lineup", "shop_lineup")
    status_lineup_present = any(key in status and isinstance(status.get(key), list) for key in status_lineup_keys)
    rows = _lineup(status)
    # shop_reset returns the replacement lineup directly under data, without
    # status.type or shop_group_id. Never reuse the previous sold lineup when
    # a fresh list is present here.
    data_lineup_present = any(key in data and isinstance(data.get(key), list) for key in data_lineup_keys)
    if not status_lineup_present and not rows:
        rows = _lineup(data)
    lineup_present = bool(status_lineup_present or data_lineup_present)
    # A non-empty list that normalised to no rows is malformed API data. An
    # actually empty list remains valid and is intentionally kept distinct.
    raw_lineup_items = []
    for mapping, keys in ((status, status_lineup_keys), (data, data_lineup_keys)):
        for key in keys:
            raw_value = mapping.get(key)
            if isinstance(raw_value, list):
                raw_lineup_items.extend(raw_value)
    if lineup_present and raw_lineup_items and not rows:
        lineup_present = False
    source_lower = str(source or "").lower()
    is_purchase = "/labyrinth/shop_buy" in source_lower
    is_refresh = "/labyrinth/shop_reset" in source_lower
    reward_return = any(endpoint in source_lower for endpoint in ("/labyrinth/summon_unit", "/labyrinth/choice_reward"))
    is_shop = bool(lineup_present or rows or shop_type == 7 or is_purchase or is_refresh
                   or (reward_return and previous is not None and previous.active))
    if active is not None:
        is_shop = bool(active)

    currency, currency_source = extract_response_currency(payload)
    currency_observed = bool(currency is not None)
    if currency is None:
        currency = _as_int(currency_override)
        if currency is not None:
            # A tracked balance is usable only while the caller has seen no
            # response that could change it without providing a new amount.
            currency_source = "tracked_alpha_rupee" if currency_override_observed else "cached_alpha_rupee"
            currency_observed = bool(currency_override_observed)
    reset_names = (
        "shop_reset_count", "shopResetCount", "reset_count", "resetCount",
        "shop_reset_num", "shopResetNum", "refresh_count", "refreshCount",
    )
    refresh_names = (
        "refresh_cost", "refreshCost", "shop_reset_cost", "shopResetCost",
        "shop_reset_price", "shopResetPrice", "reset_cost", "resetCost",
        "reset_price", "resetPrice",
    )

    def first_int(names: tuple) -> Optional[int]:
        mappings = [status]
        mappings.extend(mapping for mapping in _walk(data) if mapping is not status)
        for mapping in mappings:
            for key in names:
                if key in mapping:
                    value = _as_int(mapping.get(key))
                    if value is not None:
                        return value
        return None

    incoming_group = _as_int(status.get("shop_group_id", status.get("shopGroupId",
                                data.get("shop_group_id", data.get("shopGroupId")))))
    incoming_reset = first_int(reset_names)
    same_shop = bool(
        previous is not None and previous.active and is_shop
        and (incoming_group is None or incoming_group == previous.shop_group_id)
        and "/labyrinth/move" not in source_lower
        and (is_purchase or is_refresh or reward_return
             or (incoming_group is not None and incoming_group == previous.shop_group_id))
    )
    if currency is None and same_shop:
        currency = previous.after_currency_num
        if currency is not None:
            currency_source = previous.currency_source or "previous_shop"
            currency_observed = bool(reward_return and previous.currency_observed)
    if not lineup_present and same_shop and previous.lineup_present and not raw_lineup_items:
        rows = [dict(row) for row in previous.lineup]
        if is_purchase:
            updated_rows = _purchase_lineup(previous, data, purchase_request)
            if updated_rows is not None:
                rows, lineup_present = updated_rows, True
        elif reward_return:
            lineup_present = True
        # A refresh without a replacement lineup must remain unknown.
        if is_refresh:
            rows = []
    reset_count = incoming_reset
    if reset_count is None:
        if same_shop:
            reset_count = previous.shop_reset_count
            if is_refresh:
                reset_count = int(reset_count or 0) + 1
        elif is_shop and not is_purchase and not is_refresh:
            reset_count = 0
    refresh_cost = first_int(refresh_names)
    if refresh_cost is None and same_shop and not is_refresh:
        refresh_cost = previous.refresh_cost
    return LabyrinthShopSnapshot(
        active=is_shop,
        shop_type=shop_type if shop_type is not None else (7 if is_shop else None),
        shop_group_id=incoming_group if incoming_group is not None else (previous.shop_group_id if same_shop else None),
        shop_reset_count=reset_count,
        lineup=tuple(rows),
        after_currency_num=currency,
        observed_at=float(observed_at if observed_at is not None else time.time()),
        source=str(source or "接口"),
        currency_source=currency_source,
        lineup_present=bool(lineup_present),
        currency_observed=bool(currency_observed),
        refresh_cost=refresh_cost,
    )


def write_shop_snapshot(path: Path, snapshot: LabyrinthShopSnapshot) -> None:
    atomic_json(Path(path).resolve(), snapshot.to_public_dict())


def write_inactive_shop_snapshot(path: Path, *, source: str = "初始化") -> None:
    write_shop_snapshot(
        path,
        LabyrinthShopSnapshot(
            active=False,
            shop_type=None,
            shop_group_id=None,
            shop_reset_count=None,
            lineup=tuple(),
            after_currency_num=None,
            observed_at=time.time(),
            source=source,
            lineup_present=False,
            currency_observed=False,
            refresh_cost=None,
        ),
    )


def read_shop_snapshot(path: Path, max_age_seconds: float = 1800.0) -> Optional[Dict[str, Any]]:
    try:
        target = Path(path)
        payload = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        observed = float(payload.get("observedAt", target.stat().st_mtime))
        if time.time() - observed > max(1.0, float(max_age_seconds)):
            return None
        if not bool(payload.get("active", False)):
            return None
        lineup = payload.get("lineup", [])
        if not isinstance(lineup, list):
            return None
        return payload
    except (OSError, ValueError, TypeError):
        return None
