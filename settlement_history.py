"""Per-account results from successful exits and confirmed run retreats."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4

from account_tickets import account_key
from runtime_support import atomic_json, configuration_lock

RESULT_LIMIT = 20


def history_path(root, *, account=None, alias='', profile_id=''):
    key = account_key(account)
    if not key:
        # A manually operated emulator can have a management profile without
        # a saved login. Keep those results separate from named game accounts.
        if not alias and not profile_id:
            return None
        identity = ('alias', alias) if alias else ('profile', profile_id)
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    return Path(root) / 'data' / 'settlement_scores' / (key + '.json')


def _failure_path(path):
    # Previous clients reject the entire score file if one row has no integer
    # score. Keep that file unchanged even when both versions are running.
    return path.parent / 'failures' / path.name


def _read_rows(path, *, failures=False):
    try:
        rows = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    if not isinstance(rows, list):
        raise ValueError('本地对局记录格式无效')
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get('id'), str)
                or type(row.get('time')) not in (int, float) or not 0 < row['time'] < 253402214400):
            raise ValueError('本地对局记录格式无效')
        if failures:
            if 'score' in row or not isinstance(row.get('reason'), str) or not row['reason'].strip():
                raise ValueError('本地失败记录格式无效')
        elif type(row.get('score')) is not int or row['score'] < 0:
            raise ValueError('本地结算记录格式无效')
    return rows


def _latest(rows):
    return sorted(rows, key=lambda row: row['time'], reverse=True)[:RESULT_LIMIT]


def _merged_results(scores, failures):
    """Merge before taking the limit. A server score, including zero, wins."""
    scored = {row['id'] for row in scores}
    return _latest(scores + [row for row in failures if row['id'] not in scored])


def read_settlements(path):
    if path is None:
        return []
    return _merged_results(_read_rows(path), _read_rows(_failure_path(path), failures=True))


def _run_id(enter_id):
    text = str(enter_id or '')
    if text.isascii() and text.isdigit() and text.lstrip('0'):
        return 'run-' + text.lstrip('0')
    return None


def _start_path(path):
    return path.parent / 'starts' / path.name


def _read_starts(path):
    # Timing is optional. A missing or damaged cache must never lose a result.
    try:
        starts = json.loads(_start_path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(starts, dict):
        return {}
    return {key: value for key, value in starts.items()
            if key.startswith('run-') and type(value) in (int, float) and 0 < value < 253402214400}


def record_run_start(path, enter_id, started_at):
    """Remember the first game opening, across proxy restarts and re-logins."""
    identity = _run_id(enter_id)
    if (path is None or not identity or type(started_at) not in (int, float)
            or not 0 < started_at < 253402214400):
        return
    with configuration_lock(path.parent):
        starts = _read_starts(path)
        if identity in starts:
            return
        starts[identity] = started_at
        # Keep recent IDs for delayed results without accumulating a play log.
        atomic_json(_start_path(path), dict(list(starts.items())[-RESULT_LIMIT:]))


def _add_duration(path, entry):
    start = _read_starts(path).get(entry['id'])
    if start is not None and start <= entry['time']:
        entry['duration_seconds'] = int(entry['time'] - start)


def record_failure(path, enter_id, reason, *, occurred_at=None):
    """Called once per confirmed retreat, never for an individual lost fight."""
    if path is None or not isinstance(reason, str) or not reason.strip():
        return False
    stamp = time.time() if occurred_at is None else occurred_at
    if type(stamp) not in (int, float) or not 0 < stamp < 253402214400:
        raise ValueError('对局结束时间无效')
    identity = _run_id(enter_id)
    # A live, confirmed return can lack a decoded enter_id. Historical imports
    # must always have an ID so they can be safely repeated.
    if identity is None:
        if occurred_at is not None:
            return False
        identity = 'retreat-' + uuid4().hex
    entry = dict(id=identity, time=stamp, reason=' '.join(reason.split()))
    with configuration_lock(path.parent):
        failures = _failure_path(path)
        scores = _read_rows(path)
        previous = _read_rows(failures, failures=True)
        if any(row['id'] == identity for row in scores + previous):
            return False
        rows = _merged_results(scores, previous)
        if len(rows) == RESULT_LIMIT and stamp < rows[-1]['time']:
            return False
        _add_duration(path, entry)
        atomic_json(failures, _latest([entry, *previous]))
        return True


def record_settlement(path, request, response, raw_response):
    data = response.get('data') if isinstance(response, dict) else None
    score = data.get('result_score') if isinstance(data, dict) else None
    if path is None or type(score) is not int or score < 0:
        return
    headers = response.get('data_headers') or {}
    result_code = headers.get('result_code', response.get('result_code')) if isinstance(headers, dict) else None
    if result_code is not None and str(result_code) != '1':
        return
    query = request if isinstance(request, dict) else {}
    if isinstance(query.get('data'), dict):
        query = query['data']
    identity = _run_id(query.get('enter_id', query.get('enterId')))
    if not identity:
        # Opaque requests still have a unique encrypted server response.
        # Identical packet replays never create a second history entry.
        identity = 'response-' + hashlib.sha256(raw_response).hexdigest()
    entry = dict(id=identity, time=time.time(), score=score)
    with configuration_lock(path.parent):
        rows = _read_rows(path)
        if all(row['id'] != identity for row in rows):
            _add_duration(path, entry)
            atomic_json(path, _latest([entry, *rows]))
