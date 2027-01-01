"""Small, per-device owned roster and saved decks from successful game APIs."""
from __future__ import annotations

import math
import time
from pathlib import Path
from uuid import uuid4

from labyrinth_handoff import _map_signature
from runtime_support import atomic_json
from labyrinth_api_test import extract_api_choices
from labyrinth_shop import extract_response_currency, extract_shop_snapshot
from labyrinth_events import EVENT_BATTLE_CHOICES


# Fixed game choice IDs whose declared effects in DEFAULT_API_EVENTS are
# exclusively currency, imprint tickets, recruits or a further event. Do not
# infer this from editable user labels or apply it to unknown event IDs.
_NO_RELIC_EVENT_CHOICES = frozenset({
    11011, 11012, 11021, 11022, 11031, 11032, 11041, 11042,
    11072, 11073, 11082, 11101, 11102, 11103, 11111, 11121, 11122,
    13151, 23151, 23152, 33151, 33152,
    13161, 23161, 23162, 33161, 33162,
})


def roster_path(progress_path: Path) -> Path:
    return Path(progress_path).with_name("labyrinth_roster.json")


def _integer(value, *, allow_zero=False):
    if type(value) is int:
        number = value
    elif isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 12:
        number = int(value)
    else:
        return None
    return number if number >= (0 if allow_zero else 1) else None


def _data(payload):
    if not isinstance(payload, dict):
        return {}
    value = payload.get("data", payload)
    return value if isinstance(value, dict) else {}


def _units(rows):
    if not isinstance(rows, list) or len(rows) > 10000:
        return None
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        unit_id = _integer(row.get("unit_id", row.get("unitId")))
        unit_type = _integer(row.get("unit_type", row.get("unitType")))
        if unit_id is None or unit_type not in (1, 2):
            return None
        if unit_id in result and result[unit_id]["unitType"] != unit_type:
            return None
        # Discard unit_data and every unrelated field, including login metadata.
        result[unit_id] = {"unitId": unit_id, "unitType": unit_type}
    return result


def _deck(row, *, default_number=None):
    if not isinstance(row, dict):
        return None
    number = _integer(row.get("deck_number", row.get("deckNumber", default_number)))
    if number is None:
        return None
    if all(f"unit_id_{slot}" in row for slot in range(1, 6)):
        raw = [row[f"unit_id_{slot}"] for slot in range(1, 6)]
    else:
        raw = row.get("unit_id_list", row.get("unitIdList"))
    if not isinstance(raw, list) or len(raw) > 5:
        return None
    ids = [_integer(value, allow_zero=True) for value in raw]
    if any(value is None for value in ids):
        return None
    ids = [value for value in ids if value]
    if len(ids) != len(set(ids)):
        return None
    return {"deckNumber": number, "unitIds": ids}


def _relic_ids(rows):
    """Actual inventory/addition rows; preserve repeated relics, never options."""
    if not isinstance(rows, list) or len(rows) > 10000:
        return None
    result = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        identity = _integer(row.get('relic_id', row.get('relicId')))
        count = _integer(row.get('relic_count', row.get('count', 1)))
        if identity is None or count is None or count > 1000 or len(result) + count > 10000:
            return None
        result.extend([identity] * count)
    return result


def _reward_relic_ids(rows):
    """Read an awarded reward list, distinct from selectable reward options."""
    if not isinstance(rows, list) or len(rows) > 1000:
        return None
    result = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        reward_type = _integer(row.get('reward_type', row.get('rewardType', row.get('type'))))
        identity = _integer(row.get('reward_id', row.get('rewardId', row.get('id'))))
        count = _integer(row.get('reward_count', row.get('rewardCount', row.get('count', 1))))
        if reward_type is None or identity is None or count is None or count > 1000:
            return None
        if reward_type == 26:
            result.extend([identity] * count)
        if len(result) > 10000:
            return None
    return result


def _requested_lineups(query):
    for key in ('lineup_ids', 'lineup_id_list', 'lineupIds'):
        if key in query:
            raw = query[key]
            if not isinstance(raw, list) or not raw or len(raw) > 9:
                return None
            ids = [_integer(value) for value in raw]
            return ids if all(ids) and len(set(ids)) == len(ids) else None
    for key in ('lineup_id', 'lineupId', 'shop_lineup_id', 'slot_id'):
        if key in query:
            identity = _integer(query[key])
            return [identity] if identity is not None else None
    return None


def _event_preserves_relics(query, data, observed_event_id=None, current_block_id=None):
    for mapping in (query, data):
        block_id = _integer(mapping.get('block_id', mapping.get('blockId')))
        if block_id is not None and block_id != current_block_id:
            return False
    choice_id = _integer(query.get('choice_id', query.get('choiceId')))
    event_id = _integer(query.get('event_id', query.get('eventId')))
    if (any(key in query for key in ('choice_id', 'choiceId')) and choice_id is None
            or any(key in query for key in ('event_id', 'eventId')) and event_id is None
            or choice_id is not None and event_id is not None and event_id != choice_id // 10):
        return False
    if observed_event_id is not None and (
            event_id is not None and event_id != observed_event_id
            or choice_id is not None and choice_id // 10 != observed_event_id):
        return False
    if choice_id in _NO_RELIC_EVENT_CHOICES:
        return True
    if (choice_id in EVENT_BATTLE_CHOICES
            or choice_id is None and observed_event_id in {value // 10 for value in EVENT_BATTLE_CHOICES}):
        status = data.get('status')
        return bool(isinstance(status, dict)
                    and _integer(status.get('type')) in (5, 6)
                    and _integer(status.get('quest_id', status.get('questId'))) is not None)
    return False


def usable_roster(snapshot, *, max_age_seconds=300.0, enter_id=None,
                  allow_stale_same_run=False, run_token=None, scope_matches=False):
    """Validate ownership facts without refreshing their observation timestamp.

    Expiry remains the default. A caller retaining a previously accepted pool
    may bypass age only when its device/account/file scope still matches, its
    previously accepted run token is unchanged, and fresh progress independently
    confirms the same positive enter ID. Dynamic progress and battle snapshots
    retain their own freshness checks; this does not make them current again.
    """
    if not isinstance(snapshot, dict) or snapshot.get("complete") is not True:
        return None
    stamp = snapshot.get("observedAt")
    try:
        max_age = float(max_age_seconds)
    except (TypeError, ValueError, OverflowError):
        return None
    if (type(stamp) not in (int, float) or not math.isfinite(stamp)
            or not math.isfinite(max_age) or max_age < 0):
        return None
    age = time.time() - stamp
    if not math.isfinite(age) or age < 0:
        return None
    stored_token = snapshot.get("runToken")
    if not isinstance(stored_token, str) or not stored_token.strip():
        return None
    if run_token is not None and (not isinstance(run_token, str) or not run_token.strip()
                                  or run_token != stored_token):
        return None
    current_id, stored_id = _integer(enter_id), _integer(snapshot.get("enterId"))
    if current_id is not None and stored_id is not None and current_id != stored_id:
        return None
    if age > max_age and not (
            allow_stale_same_run is True and scope_matches is True
            and isinstance(run_token, str) and bool(run_token.strip()) and run_token == stored_token
            and current_id is not None and stored_id is not None and current_id == stored_id):
        return None
    units = _units(snapshot.get("ownedUnits"))
    if units is None:
        return None
    return snapshot


class LabyrinthRosterStore:
    """Resume replaces the pool; summon_unit adds only actually acquired units.

    Candidate lists and battle requests never establish ownership. A restart,
    new opening or unparseable acquisition revokes completeness until resume.
    """

    def __init__(self, progress_path: Path):
        self.path = roster_path(progress_path)
        self._reset()
        self._publish("proxy_start")

    def _reset(self):
        self.run_token = uuid4().hex
        self.enter_id = None
        self.map_signature = ""
        self.complete = False
        self.units = {}
        self.decks = {}
        self.difficulty = None
        self.gold = 0
        self.gold_observed = False
        self.relics = []
        self.relics_complete = False
        self.relics_invalid_reason = '当前对局尚未取得完整遗物列表'
        self.relics_invalid_endpoint = ''
        self._choices = []
        self._shop_goods = {}
        self._current_block_id = None
        self._event_context = None
        self._event_battle = None

    def _observe_context(self, endpoint, response, data, query):
        for mapping in (data, query):
            found_difficulty = False
            for key in ('difficulty', 'difficulty_id', 'difficultyId'):
                difficulty = _integer(mapping.get(key))
                if difficulty is not None:
                    self.difficulty = difficulty
                    found_difficulty = True
                    break
            if found_difficulty:
                break
        currency, _source = extract_response_currency(response)
        if type(currency) is int and currency >= 0:
            self.gold, self.gold_observed = currency, True
        elif endpoint not in ('/labyrinth/update_deck', '/labyrinth/battle_start',
                              '/labyrinth/boss_battle_start', '/labyrinth/summon_unit'):
            # Retain the last actual value only as diagnostic state.
            self.gold_observed = False

        shop = extract_shop_snapshot(response, source=endpoint)
        current_goods = {row['lineup_id']: row for row in shop.lineup} if shop.lineup_present else {}
        full_inventory = 'relic_list' in data or 'relicList' in data
        explicit_additions = 'relic_info_list' in data or 'relicInfoList' in data
        if full_inventory:
            ids = _relic_ids(data.get('relic_list', data.get('relicList')))
            self.relics_complete = ids is not None
            self.relics = ids or []
            if self.relics_complete:
                self.relics_invalid_reason = self.relics_invalid_endpoint = ''
            else:
                self._invalidate_relics(endpoint, '接口完整遗物列表格式无效')
        elif explicit_additions:
            ids = _relic_ids(data.get('relic_info_list', data.get('relicInfoList')))
            self._apply_relic_additions(ids, endpoint, '接口新增遗物列表格式无效')
        elif endpoint in ('/labyrinth/resume', '/labyrinth/enter'):
            self.relics = []
            self._invalidate_relics(endpoint, '进入或恢复接口缺少完整遗物列表')
        elif endpoint == '/labyrinth/choice_reward':
            if 'reward_list' in data or 'rewards' in data:
                additions = _reward_relic_ids(data.get('reward_list', data.get('rewards')))
            else:
                selected = _integer(query.get('choice_num', query.get('choiceNum')))
                matches = [row for row in self._choices if row.get('choiceNum') == selected]
                additions = None
                if selected is not None and len(matches) == 1:
                    row = matches[0]
                    additions = _reward_relic_ids([dict(
                        reward_type=row.get('rewardType'), reward_id=row.get('rewardId'),
                        reward_count=row.get('rewardCount'))])
            self._apply_relic_additions(additions, endpoint, '奖励选择未能对应到已确认的奖励选项')
        elif endpoint == '/labyrinth/shop_buy':
            if 'purchase_list' in data:
                additions = _reward_relic_ids(data['purchase_list'])
            else:
                requested = _requested_lineups(query)
                goods = self._shop_goods or current_goods
                rows = [goods.get(identity) for identity in requested] if requested else []
                additions = (_reward_relic_ids(rows) if rows and all(rows) else None)
            self._apply_relic_additions(additions, endpoint, '购买结果未能确认实际获得的遗物')
        elif endpoint == '/labyrinth/event_effect':
            # Some events award, exchange or remove relics. Without an actual
            # result list an old inventory is not safe input for the model.
            rewards = next((data[key] for key in ('reward_list', 'rewards') if key in data), None)
            event_id = self._observed_event(data)
            if rewards is not None or not _event_preserves_relics(query, data, event_id, self._current_block_id):
                self._apply_relic_additions(_reward_relic_ids(rewards), endpoint,
                                            '事件结果未能确认遗物变化，需要重新读取完整列表')

        self._remember_event(endpoint, data, query)

        # Keep option/merchandise identities internal only. They become owned
        # solely after their successful, correlated acquisition response.
        choices_data = data
        status = data.get('status')
        if isinstance(status, dict) and 'choice_list' in status and 'choices' not in status:
            choices_data = dict(data, status=dict(status, choices=status['choice_list']))
        choices = extract_api_choices(choices_data).get('choices', [])
        if choices or endpoint in (
                '/labyrinth/enter', '/labyrinth/resume', '/labyrinth/move', '/labyrinth/event_effect',
                '/labyrinth/choice_reward', '/labyrinth/summon_unit', '/labyrinth/shop_buy',
                '/labyrinth/battle_start', '/labyrinth/battle_finish',
                '/labyrinth/boss_battle_start', '/labyrinth/boss_battle_finish'):
            self._choices = choices
        if shop.lineup_present:
            self._shop_goods = current_goods
        elif endpoint in ('/labyrinth/move', '/labyrinth/shop_reset', '/labyrinth/enter', '/labyrinth/resume'):
            self._shop_goods = {}
        if endpoint == '/labyrinth/shop_buy':
            for identity in _requested_lineups(query) or []:
                self._shop_goods.pop(identity, None)

    def _invalidate_relics(self, endpoint, reason):
        if self.relics_complete or not self.relics_invalid_endpoint:
            self.relics_invalid_endpoint = endpoint
            self.relics_invalid_reason = reason
        self.relics_complete = False

    def _observed_event(self, data):
        if self._event_context is not None:
            return self._event_context
        status = data.get('status')
        if isinstance(status, dict) and self._event_battle is not None:
            event_id, prior_status, prior_quest = self._event_battle
            if (status.get('type') == prior_status
                    and _integer(status.get('quest_id', status.get('questId'))) == prior_quest):
                return event_id
        return None

    def _remember_event(self, endpoint, data, query):
        if endpoint == '/labyrinth/event_effect':
            observed = self._observed_event(data)
            if observed is None:
                choice_id = _integer(query.get('choice_id', query.get('choiceId')))
                if choice_id in EVENT_BATTLE_CHOICES:
                    observed = choice_id // 10
            status = data.get('status')
            self._event_battle = None
            if observed is not None and _event_preserves_relics(query, data, observed, self._current_block_id):
                if isinstance(status, dict) and _integer(status.get('type')) in (5, 6):
                    # Consume the event observation. Only an identical battle
                    # response may be repeated without needing it again.
                    self._event_battle = (observed, status.get('type'),
                                          _integer(status.get('quest_id', status.get('questId'))))
            self._event_context = None
        elif endpoint in ('/labyrinth/enter', '/labyrinth/resume', '/labyrinth/move',
                          '/labyrinth/battle_start', '/labyrinth/boss_battle_start',
                          '/labyrinth/battle_finish', '/labyrinth/boss_battle_finish',
                          '/labyrinth/choice_reward', '/labyrinth/summon_unit'):
            self._event_context = self._event_battle = None
        status = data.get('status')
        if isinstance(status, dict) and _integer(status.get('type')) == 4:
            self._event_context = _integer(status.get('event_id', status.get('eventId')))

    def _apply_relic_additions(self, additions, endpoint, reason):
        if additions is None or len(self.relics) + len(additions) > 10000:
            self._invalidate_relics(endpoint, reason)
        else:
            self.relics.extend(additions)

    def _publish(self, endpoint):
        state = {
            "schemaVersion": 1, "complete": self.complete,
            "runToken": self.run_token, "enterId": self.enter_id,
            "observedAt": time.time(), "endpoint": endpoint,
            "ownedUnits": list(self.units.values()),
            "decks": list(self.decks.values()),
            "relicsInvalidReason": self.relics_invalid_reason,
            "relicsInvalidEndpoint": self.relics_invalid_endpoint or (endpoint if not self.relics_complete else ''),
            "decisionContext": {
                "difficulty": self.difficulty, "gold": self.gold, "goldObserved": self.gold_observed,
                "ownedRelicIds": list(self.relics), "relicsComplete": self.relics_complete,
            },
        }
        atomic_json(self.path, state)
        return state

    def observe(self, endpoint, response, request=None):
        data, query = _data(response), _data(request)
        enter_id = _integer(data.get("enter_id", data.get("enterId",
                            query.get("enter_id", query.get("enterId")))))
        signature = _map_signature(data.get("map_list")) if isinstance(data.get("map_list"), list) else ""
        if (endpoint in ("/labyrinth/enter", "/labyrinth/exit")
                or (enter_id is not None and self.enter_id is not None and enter_id != self.enter_id)
                or (signature and self.map_signature and signature != self.map_signature)):
            self._reset()
        if enter_id is not None:
            self.enter_id = enter_id
        if signature:
            self.map_signature = signature
        if endpoint in ('/labyrinth/enter', '/labyrinth/resume', '/labyrinth/move'):
            self._current_block_id = _integer(data.get('block_id', data.get('blockId',
                                               query.get('block_id', query.get('blockId')))))
        self._observe_context(endpoint, response, data, query)

        if endpoint in ("/labyrinth/resume", "/labyrinth/enter"):
            units = _units(data.get("unit_list"))
            self.complete = units is not None
            self.units = units or {}
            self.decks = {}
            raw_decks = data.get("deck_list", [])
            if isinstance(raw_decks, list):
                for row in raw_decks[:16]:
                    deck = _deck(row)
                    if deck is not None:
                        self.decks[deck["deckNumber"]] = deck
        elif endpoint == "/labyrinth/summon_unit" or "unit_info_list" in data:
            additions = _units(data.get("unit_info_list"))
            if additions is None:
                self.complete = False
            else:
                self.units.update(additions)

        if endpoint == "/labyrinth/update_deck":
            raw_decks = query.get("deck_list")
            rows = raw_decks if isinstance(raw_decks, list) else [query]
            for row in rows[:16]:
                deck = _deck(row)
                if deck is not None:
                    self.decks[deck["deckNumber"]] = deck
                else:
                    # A successful edit with unknown request encoding makes
                    # previously saved members unsuitable for a skip decision.
                    self.decks.clear()
                    break
        return self._publish(endpoint)
