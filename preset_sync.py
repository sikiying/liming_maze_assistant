"""Validated, read-only server preset downloads and three-way local merging."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


MAX_BYTES = 2 * 1024 * 1024


def fingerprint(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _name(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or ''))).casefold()


def _roles(value, field):
    if not isinstance(value, list) or len(value) > 2000 or any(not isinstance(x, str) or not x.strip() or len(x) > 150 for x in value):
        raise ValueError(f'{field}的角色列表格式无效')
    return list(dict.fromkeys(x.strip() for x in value))


def _count(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 5:
        raise ValueError(f'{field}必须为0～5的整数')
    return value


def validate_presets(payload):
    raw = payload.get('preset_teams', payload.get('teams')) if isinstance(payload, dict) else None
    if not isinstance(raw, list) or len(raw) > 1000:
        raise ValueError('服务器内容必须包含 preset_teams 阵容列表，且不超过1000项')
    teams, ids, names = [], set(), set()
    for source in raw:
        if not isinstance(source, dict):
            raise ValueError('阵容条目必须是对象')
        tid, name = source.get('id'), source.get('name')
        if not isinstance(tid, str) or not tid.strip() or len(tid) > 150:
            raise ValueError('阵容缺少有效的稳定ID')
        if not isinstance(name, str) or not name.strip() or len(name) > 150:
            raise ValueError('阵容名称无效')
        tid, name = tid.strip(), name.strip()
        if tid in ids or _name(name) in names:
            raise ValueError('服务器含有重复阵容ID或名称，已停止同步')
        ids.add(tid); names.add(_name(name))
        kind, stage = source.get('kind', '通用'), source.get('ex_stage', '')
        if (kind not in ('通用', 'EX对策') or not isinstance(stage, str) or len(stage) > 200
                or (kind == 'EX对策' and not stage.strip())):
            raise ValueError(f'阵容「{name}」的类型或关卡无效')
        enabled = source.get('enabled', True)
        if not isinstance(enabled, bool):
            raise ValueError('阵容启用状态必须是布尔值')
        required = _roles(source.get('required_roles', []), '必要角色')
        minimum = _count(source.get('min_required_role_count', 0), '必要角色数量')
        if len(required) > 5 or minimum > len(required):
            raise ValueError(f'阵容「{name}」的必要角色数量不匹配')
        professions = source.get('profession_minimums', {})
        if not isinstance(professions, dict) or len(professions) > 8:
            raise ValueError('职业保底格式无效')
        allowed = {'输出', '破防', '增益', '弱体', '充能', '治疗', '坦克', '干扰'}
        if any(p not in allowed for p in professions):
            raise ValueError('职业保底含未知职业')
        professions = {p: _count(v, '职业保底数量') for p, v in professions.items()}
        if sum(professions.values()) > 5:
            raise ValueError('职业保底合计超过5人')
        groups = source.get('selection_groups')
        if not isinstance(groups, list) or len(groups) > 5:
            raise ValueError(f'阵容「{name}」缺少有效的选择框配置，请用新版第4页导出')
        parsed_groups = []
        for group in groups:
            if not isinstance(group, dict):
                raise ValueError('选择框格式无效')
            parsed_groups.append({'roles': _roles(group.get('roles', []), '选择框'),
                                  'take_count': _count(group.get('take_count', 0), '选择框人数')})
        if sum(g['take_count'] for g in parsed_groups) > 5:
            raise ValueError('选择框人数合计超过5人')
        teams.append(dict(id=tid, name=name, enabled=enabled, kind=kind, ex_stage=stage.strip(),
                          required_roles=required, min_required_role_count=minimum,
                          profession_minimums=professions, selection_groups=parsed_groups))
    return teams


def team_hash(team):
    content = {k: copy.deepcopy(v) for k, v in team.items() if k not in ('id', '_sync')}
    # Missing zero minima and explicitly stored zero minima have the same effect.
    content['profession_minimums'] = {k: v for k, v in content.get('profession_minimums', {}).items() if v}
    return fingerprint(content)


def download_presets(url):
    url = str(url).strip()
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('请输入 http/https 阵容接口地址，不要把账号密码写在地址中')
    try:
        with urlopen(Request(url, headers={'Accept': 'application/json'}), timeout=12) as response:
            raw = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        if exc.code == 404:
            raise ValueError('服务器尚未提供阵容接口，请部署本次附带的新服务端，或填写已有的阵容JSON地址') from exc
        raise ValueError(f'读取阵容失败：HTTP {exc.code}') from exc
    except URLError as exc:
        raise ValueError(f'无法连接阵容服务器：{exc.reason}') from exc
    if len(raw) > MAX_BYTES:
        raise ValueError('服务器阵容文件超过2 MiB，未导入')
    try:
        payload = json.loads(raw.decode('utf-8-sig'))
    except (ValueError, UnicodeError) as exc:
        raise ValueError('服务器返回的内容不是有效JSON') from exc
    teams = validate_presets(payload)
    if not teams:
        raise ValueError('服务器还没有发布阵容，本地配置保持不变')
    return {'preset_teams': teams, 'revision': fingerprint(teams), 'updatedAt': payload.get('updatedAt')}


def build_sync_plan(local, remote, previous=None):
    previous = previous or {}
    local_ids = {str(t['id']): t for t in local}
    used = set()
    rows = []
    for server in remote:
        server_id = server['id']
        baseline = previous.get(server_id, {})
        match = local_ids.get(str(baseline.get('local_id', server_id)))
        if match is None:
            candidates = [t for t in local if _name(t.get('name')) == _name(server['name'])]
            if len(candidates) > 1:
                raise ValueError(f'本地存在重名阵容「{server["name"]}」，请先修改名称')
            match = candidates[0] if candidates else None
        if match is not None and str(match['id']) in used:
            raise ValueError('多个服务器阵容匹配到同一本地阵容，已停止同步')
        remote_hash = team_hash(server)
        if match is None:
            status = 'new'
        else:
            used.add(str(match['id']))
            current_hash = team_hash(match)
            if current_hash == remote_hash:
                status = 'same'
            elif baseline.get('hash') and current_hash == baseline['hash']:
                status = 'update'
            else:
                status = 'conflict'
        rows.append({'key': server_id, 'local': copy.deepcopy(match), 'remote': copy.deepcopy(server),
                     'hash': remote_hash, 'status': status,
                     'choice': 'keep' if status == 'conflict' else 'server'})
    for team in local:
        if str(team['id']) not in used:
            rows.append({'key': 'local:' + str(team['id']), 'local': copy.deepcopy(team), 'remote': None,
                         'status': 'local', 'choice': 'keep'})
    return rows


def apply_sync_plan(local, plan, previous=None):
    result = copy.deepcopy(local)
    index = {str(t['id']): i for i, t in enumerate(result)}
    metadata = copy.deepcopy(previous or {})
    counts = {'updated': 0, 'added': 0, 'kept': 0, 'same': 0}
    for row in plan:
        remote = row['remote']
        if remote is None or row.get('choice') != 'server':
            counts['kept'] += 1
            continue
        team = copy.deepcopy(remote)
        old = row['local']
        if old is not None:
            local_id = str(old['id'])
            if local_id not in index or team_hash(result[index[local_id]]) != team_hash(old):
                raise ValueError('本地阵容在预览后已变化，请重新检查更新')
            team['id'] = local_id  # Preserve manual team selection references.
            result[index[local_id]] = team
            counts['same' if row['status'] == 'same' else 'updated'] += 1
        else:
            if team['id'] in index:
                raise ValueError('本地阵容ID已变化，请重新检查更新')
            index[team['id']] = len(result)
            result.append(team)
            counts['added'] += 1
        metadata[remote['id']] = {'local_id': team['id'], 'hash': row['hash']}
    names = [_name(t.get('name')) for t in result]
    if len(names) != len(set(names)):
        raise ValueError('所选更新会产生同名阵容，请调整选择后再同步')
    return result, metadata, counts


def describe_team(team):
    if team is None:
        return '无'
    lines = [f'名称：{team.get("name", "")}', f'类型：{team.get("kind", "通用")}  关卡：{team.get("ex_stage") or "通用"}',
             f'启用：{"是" if team.get("enabled", True) else "否"}',
             f'必要角色（至少{team.get("min_required_role_count", 0)}名）：' + '、'.join(team.get('required_roles', [])),
             '职业保底：' + '、'.join(f'{p} {v}名' for p, v in team.get('profession_minimums', {}).items() if v)]
    for i, group in enumerate(team.get('selection_groups', []), 1):
        lines.append(f'选择框{i}（取{group.get("take_count", 0)}名）：' + '、'.join(group.get('roles', [])))
    return '\n'.join(lines)
