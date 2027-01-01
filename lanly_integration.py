"""Translate fresh game facts to Lanly109; the existing UI controller executes plans."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from battle_role_rules import api_marker_names, disabled_role_ids
from decision_source import LANLY109, normalize_decision_source
from lanly_settings import runtime_options, validate_settings
from lanly_team_decision import LanlyDecisionError


class MissingTeamContext(ValueError):
    """A bounded resume recovery is needed before asking the model again."""

    reason = 'missing_team_context'
    recovery = 'resume_context'


class MissingRosterInventory(MissingTeamContext):
    reason = 'missing_roster_inventory'


class MissingProgressContext(MissingTeamContext):
    reason = 'missing_progress_context'


class MissingBattleContext(MissingTeamContext):
    reason = 'missing_battle_context'


class MissingRelicInventory(MissingTeamContext):
    """The current battle needs a fresh, complete resume inventory."""

    reason = 'missing_relic_inventory'
    recovery = 'resume_relics'


def enabled(cfg):
    return normalize_decision_source(cfg.data.get('monitor', {}).get('team_decision_source')) == LANLY109


def _integer(value, *, positive=False):
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 10:
        value = int(value)
    if type(value) is not int or not (1 if positive else 0) <= value <= 2**31-1:
        raise ValueError('接口中的整数或角色ID无效')
    return value


@lru_cache(maxsize=4)
def _catalog_quests(path, stamp, size):
    if size > 16*1024*1024:
        return {}
    payload = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    tables = payload.get('tables', {})
    names = {}
    for table in ('labyrinth_quest_data_display', 'labyrinth_ex_quest_data_display'):
        for row in tables.get(table, []):
            if isinstance(row, dict) and type(row.get('quest_id')) is int and isinstance(row.get('quest_name'), str):
                names[row['quest_id']] = row['quest_name'].strip()
    result = {}
    for row in tables.get('labyrinth_quest_data', []):
        if not isinstance(row, dict) or type(row.get('quest_id')) is not int:
            continue
        kind = {1:'normal', 2:'ex', 3:'boss'}.get(row.get('quest_type'))
        identity = row['quest_id']
        if kind and 0 < identity <= 2**31-1:
            result[identity] = dict(questId=identity, quest_id=identity, kind=kind,
                                    name=names.get(identity) or f'关卡 {identity}')
    return result


def resolve_catalog_quest(program_dir, quest_id):
    """Classify an exact current quest using original game data, never its digits."""
    try:
        identity = _integer(quest_id, positive=True)
        root = Path(program_dir)
        for directory in (root/'integrations'/'lanly109', root/'_internal'/'integrations'/'lanly109'):
            path = directory/'data'/'game_catalog.json'
            if path.is_file():
                stat = path.stat()
                return dict(_catalog_quests(str(path.resolve()), stat.st_mtime_ns, stat.st_size).get(identity, {}))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {}


def input_status(roster, progress, quest):
    """Expose readiness independently of visual scanning or a model response."""
    roster = roster if isinstance(roster, dict) else None
    progress = progress if isinstance(progress, dict) else None
    quest = quest if isinstance(quest, dict) else None
    units = roster.get('ownedUnits', []) if isinstance(roster, dict) else []
    units = units if isinstance(units, list) else []
    context = roster.get('decisionContext', {}) if isinstance(roster, dict) else {}
    context = context if isinstance(context, dict) else {}
    owned = sum(1 for row in units if isinstance(row, dict) and row.get('unitType') == 1)
    excluded = sum(1 for row in units if isinstance(row, dict) and row.get('unitType') == 2)
    invalid_reason = (roster or {}).get('relicsInvalidReason', '')
    known_reasons = (
        '当前对局尚未取得完整遗物列表', '接口完整遗物列表格式无效', '接口新增遗物列表格式无效',
        '进入或恢复接口缺少完整遗物列表', '奖励选择未能对应到已确认的奖励选项',
        '购买结果未能确认实际获得的遗物', '事件结果未能确认遗物变化，需要重新读取完整列表')
    invalid_endpoint = (roster or {}).get('relicsInvalidEndpoint', '')
    known_endpoints = ('/labyrinth/resume', '/labyrinth/enter', '/labyrinth/exit',
                      '/labyrinth/event_effect', '/labyrinth/shop_buy', '/labyrinth/choice_reward',
                      '/labyrinth/summon_unit')
    return dict(owned_count=owned, total_count=owned+excluded, excluded_count=excluded,
                roster_complete=bool(roster and roster.get('complete') is True),
                progress_ready=bool(progress), quest_ready=bool(quest),
                relics_complete=context.get('relicsComplete') is True,
                run_token=(roster or {}).get('runToken'),
                relics_invalid_reason=invalid_reason if invalid_reason in known_reasons else '',
                relics_invalid_endpoint=invalid_endpoint if invalid_endpoint in known_endpoints else '',
                enter_id=(progress or {}).get('enterId') or (roster or {}).get('enterId'),
                battle_key=tuple((progress or {}).get(key) for key in ('enterId', 'blockId'))
                    + ((quest or {}).get('quest_id') or (quest or {}).get('questId'),))


def build_team_state(cfg, roster, progress, quest, *, excluded_ids=()):
    if not isinstance(roster, dict) or roster.get('complete') is not True:
        raise MissingRosterInventory('等待当前对局的完整角色池接口，准备自动重新读取 resume')
    count = input_status(roster, progress, quest)['owned_count']
    if not isinstance(progress, dict) or not progress:
        raise MissingProgressContext(f'已读取 {count} 名角色，等待当前地图位置接口，准备自动重新读取 resume')
    if not isinstance(quest, dict) or not quest:
        raise MissingBattleContext(f'已读取 {count} 名角色，等待当前战斗关卡ID接口，准备自动重新读取 resume')
    try:
        roster_enter = _integer(roster.get('enterId') or 0, positive=True)
    except ValueError:
        raise MissingRosterInventory('角色池缺少可确认的本局ID，需要重新读取完整角色池') from None
    try:
        progress_enter = _integer(progress.get('enterId') or 0, positive=True)
    except ValueError:
        raise MissingProgressContext('等待地图接口确认本局ID，准备自动重新读取 resume') from None
    if roster_enter != progress_enter:
        raise MissingRosterInventory('角色池与当前对局ID不一致，需要重新读取当前对局的完整角色池')
    context = roster.get('decisionContext')
    context = context if isinstance(context, dict) else {}
    if not context.get('relicsComplete'):
        raise MissingRelicInventory('等待完整遗物接口，准备自动返回并重新进入黎明界以读取 resume')
    difficulty = _integer(context.get('difficulty') or cfg.data.get('autopcr', {}).get('difficulty') or 0)
    if difficulty != 5:
        raise ValueError('Lanly109 当前模型只支持难度5，请切换内置决策或使用难度5')
    region = _integer(progress.get('area') or 0)
    quest_id = _integer(quest.get('quest_id') or quest.get('questId') or 0)
    state = {
        'enter_id': progress_enter,
        'region': region, 'block_id': _integer(progress.get('blockId') or 0),
        'difficulty': difficulty, 'gold': _integer(context.get('gold') or 0),
        'owned_unit_ids': [_integer(row['unitId'], positive=True) for row in roster['ownedUnits'] if row.get('unitType') == 1],
        'owned_relic_ids': [_integer(value, positive=True) for value in (context.get('ownedRelicIds') or [])],
        'quest_id': quest_id, 'party_count': 3 if quest.get('kind') == 'boss' else 1,
    }
    if not quest_id:
        raise MissingBattleContext('等待接口确认当前关卡ID，准备自动重新读取 resume')
    if not (state['block_id'] > 0 and 1 <= region <= 5):
        raise MissingProgressContext('等待接口确认区域和当前位置，准备自动重新读取 resume')
    if not state['owned_unit_ids']:
        raise ValueError('接口中没有当前可上阵角色')
    # Limit only the planner's candidates. The full inventory still determines
    # portrait positions, ownership counts and the original battle evidence.
    disabled = disabled_role_ids(cfg).union(excluded_ids)
    if not disabled.isdisjoint(state['owned_unit_ids']):
        available = [unit for unit in state['owned_unit_ids'] if unit not in disabled]
        if not available:
            raise ValueError('当前可上阵角色已全部禁用或有不可选标记，请检查账号设置和本场标记')
        if state['party_count'] == 3:
            minimum = 15 if region == 5 else 5
            count = len(set(available))
            if count < minimum:
                raise ValueError(f'排除禁用和标记角色后仅剩 {count} 名可用角色，第{region}层首领至少需要 {minimum} 名')
        state['owned_unit_ids'] = available
    return state


@lru_cache(maxsize=4)
def _model_pool(path, stamp, size):
    if size > 2 * 1024 * 1024:
        return frozenset(), frozenset()
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    return frozenset(data['unit_ids']), frozenset(data['quest_ids'])


def _can_add_third_boss_party(program_dir, state):
    # The official service requires five distinct supported units for EACH
    # boss party. A raw roster size (which can include unknown IDs) won't do.
    if not state or state['region'] != 3 or state['party_count'] != 3 or state['difficulty'] != 5:
        return False
    if len(set(state['owned_unit_ids'])) < 10:
        return False
    try:
        from lanly_runtime import runtime_directory, LanlyRuntimeError
        path = runtime_directory(program_dir) / 'models' / 'metadata.json'
        stat = path.stat()
        units, quests = _model_pool(str(path), stat.st_mtime_ns, stat.st_size)
        return (state['quest_id'] in quests and len(units.intersection(state['owned_unit_ids'])) >= 10
                and resolve_catalog_quest(program_dir, state['quest_id']).get('kind') == 'boss')
    except (OSError, ValueError, KeyError, TypeError, LanlyRuntimeError):
        return False


def planner_for(engine, program_dir, state_dir, battle_identity=None, *, battle_state=None):
    planner = getattr(engine, '_lanly_planner', None)
    monitor = engine.cfg.data.get('monitor', {})
    snapshot = getattr(engine, '_lanly_battle_settings', None)
    same_battle = snapshot is not None and getattr(engine, '_lanly_settings_battle_identity', None) == battle_identity
    if same_battle and planner is not None:
        # The fallback to one party updates both the snapshot and planner.options.
        # Revalidating a remote endpoint on every frame creates a throwaway client.
        return planner
    if not same_battle:
        shared_gpu = getattr(engine.cfg, 'shared_lanly_gpu_settings', None)
        if shared_gpu is not None:
            monitor = dict(monitor, lanly_use_gpu=shared_gpu.read())
        snapshot = validate_settings(monitor)
        auto = (monitor.get('lanly_auto_third_boss', True) is True
                and monitor.get('fast_verified_actions', True) is True
                and snapshot['lanly_third_boss_party_count'] == 1 and not snapshot['lanly_endpoint'])
        # Bind the decision to this run, block and quest. Do not change the
        # party count midway through selecting roles or processing a defeat.
        engine._lanly_added_party = bool(auto and _can_add_third_boss_party(program_dir, battle_state))
        if engine._lanly_added_party:
            snapshot['lanly_third_boss_party_count'] = 2
        elif auto and battle_state and not (battle_state['region'] == 3 and battle_state['party_count'] == 3):
            # Other quests ignore this setting. Reuse the current model process.
            previous = getattr(planner, 'options', None)
            if isinstance(previous, dict) and previous.get('third_boss_party_count') == 2:
                snapshot['lanly_third_boss_party_count'] = 2
        engine._lanly_battle_settings = deepcopy(snapshot)
        engine._lanly_settings_battle_identity = battle_identity
    options = runtime_options(snapshot)
    endpoint = snapshot['lanly_endpoint'] or None
    if planner is None:
        from lanly_planner import AsyncLanlyPlanner
        planner = AsyncLanlyPlanner(program_dir, state_dir, options=options,
                                   endpoint=endpoint)
        engine._lanly_planner = planner
    else:
        planner.options = options
        planner.endpoint = endpoint
    return planner


def current_roster(engine, progress=None):
    """Retain only an inventory previously accepted in this exact owner scope.

    The synchronization layer owns the file/owner lease and must revoke it on
    source replacement or invalidation. Neither this reader nor model polling
    modifies observedAt, the lease, or dynamic progress freshness.
    """
    from labyrinth_roster import usable_roster
    if progress is None:
        progress = engine._api_progress_snapshot()
    progress = progress if isinstance(progress, dict) else {}
    raw = getattr(engine, 'current_api_team_roster', None)
    raw = raw if isinstance(raw, dict) else None
    lease = getattr(engine, '_api_roster_lease', None)
    retention = {}
    if lease is not None:
        if not isinstance(lease, dict):
            return None
        scope = lease.get('scope')
        account = engine.cfg.data.get('autopcr', {})
        expected_scope = (str(getattr(engine.cfg, 'device_serial', '') or ''),
                          str(account.get('account_alias', '') or ''))
        if not (isinstance(scope, (tuple, list)) and len(scope) in (3, 4)
                and all(isinstance(value, str) and value for value in (scope[0], scope[2]))
                and tuple(scope[:2]) == expected_scope
                and (len(scope) == 3 or scope[3] == account.get('native_server_id', 'cn-bilibili'))
                and isinstance(lease.get('run_token'), str) and lease['run_token'].strip()):
            return None
        try:
            if (_integer(lease.get('enter_id'), positive=True)
                    != _integer((raw or {}).get('enterId'), positive=True)):
                return None
        except ValueError:
            return None
        retention = dict(run_token=lease['run_token'])
        if progress.get('enterId') == lease['enter_id']:
            retention.update(allow_stale_same_run=True, scope_matches=True)
    return usable_roster(raw, max_age_seconds=(raw or {}).get('maxAgeSeconds', 300),
                         enter_id=progress.get('enterId'), **retention)


def engine_plan(engine, program_dir, state_dir, *, normalize=lambda name: str(name).strip()):
    """A pending/error response is deliberately never replaced by native weights."""
    inputs = input_status(None, None, None)
    try:
        progress = engine._api_progress_snapshot()
        quest = engine._api_battle_quest_snapshot()
        roster = current_roster(engine, progress)
        inputs = input_status(roster, progress, quest)
        marked = api_marker_names(engine)
        configs = engine._role_configs_by_id() if marked else None
        excluded = {uid for uid, row in (configs or {}).items() if normalize(row.get('name', '')) in marked}
        state = build_team_state(engine.cfg, roster, progress, quest, excluded_ids=excluded)
        # The upstream uid is a log partition, not authentication. Never copy
        # a login ViewerId, session, token or raw API response into this service.
        identity = str(getattr(engine.cfg, 'device_serial', '') or getattr(engine.cfg, 'path', 'assistant')) + ':' + roster['runToken']
        uid = int.from_bytes(hashlib.sha256(identity.encode('utf-8')).digest()[:7], 'big') + 1
        planner = planner_for(engine, program_dir, state_dir,
                              (uid, roster['runToken'], state['enter_id'], state['block_id'], state['quest_id']),
                              battle_state=state)
        result = planner.poll(uid, state, run_token=roster['runToken'])
        if result.get('action') == 'noop' and getattr(engine, '_lanly_added_party', False):
            # No initial two-party candidate. Go back to the original setting
            # once. Never override a manual stop, retry limit, or service error.
            engine._lanly_added_party = False
            engine._lanly_battle_settings['lanly_third_boss_party_count'] = 1
            planner.options = runtime_options(engine._lanly_battle_settings)
            result = planner.poll(uid, state, run_token=roster['runToken'])
        if result.get('action') != 'team':
            return dict(result, inputs=inputs)
        if configs is None:
            configs = engine._role_configs_by_id()
        disabled = disabled_role_ids(engine.cfg)
        groups = []
        seen = set()
        for party in result['parties']:
            names = []
            for unit_id in party:
                if unit_id in disabled:
                    raise ValueError('推荐队伍包含已禁用角色，已停止自动编队')
                if unit_id not in state['owned_unit_ids']:
                    raise ValueError('推荐队伍包含本场已标记或不在可选名单中的角色，已停止自动编队')
                name = str((configs.get(unit_id) or {}).get('name') or '').strip()
                key = normalize(name)
                if not key or key in seen:
                    raise ValueError('推荐角色未映射到本机头像角色表，或名称重复')
                names.append(name)
                seen.add(key)
            groups.append(names)
        engine._lanly_current_plan = {
            'uid': uid, 'state': state, 'run_token': roster['runToken'],
            'parties': result['parties'], 'groups': groups,
        }
        return dict(result, groups=groups, inputs=inputs)
    except (ValueError, TypeError, KeyError, OSError, LanlyDecisionError) as exc:
        result = {'action': 'error', 'message': 'Lanly109：' + str(exc), 'inputs':inputs}
        if isinstance(exc, MissingTeamContext):
            result['reason'] = exc.reason
            result['recovery'] = exc.recovery
        return result


def blocked_result(message, inputs=None):
    inputs = inputs or {}
    complete = inputs.get('roster_complete') is True
    details = [message]
    if inputs.get('relics_invalid_reason'):
        details.append('遗物失效原因：' + inputs['relics_invalid_reason']
                       + '；来源=' + (inputs.get('relics_invalid_endpoint') or '尚未获取完整列表'))
    return {
        'state': 'team_setup', 'state_label': '队伍编组', 'state_score': .99,
        'ocr_text': '', 'reused': False, 'operation': message,
        'recommendation': '等待决策就绪，或切换到内置决策。', 'details': details,
        'team_decision_source': 'lanly109', 'team_decision_blocked': True,
        'team_target_names': [], 'team_scan_completed': complete,
        'team_api_roster': complete, 'team_identification_phase': False,
        'team_api_roster_complete': complete,
        'team_api_total_role_count': inputs.get('total_count', 0),
        'team_api_expected_rows': (int(inputs.get('total_count', 0)) + 7) // 8,
        'team_api_run_token': inputs.get('run_token'),
        'team_api_battle_key': inputs.get('battle_key', ()),
        'team_accumulated_role_count': inputs.get('total_count', 0),
        'team_accumulated_selectable_count': inputs.get('owned_count', 0),
        'team_accumulated_excluded_count': inputs.get('excluded_count', 0),
        'team_decision_inputs': dict(inputs),
    }
