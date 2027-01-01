"""Read-only timing hints for results written before duration_seconds existed."""
from __future__ import annotations

from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
import re

_LIMIT = 2 * 3600
_NAME = re.compile(r'run_(\d{8}_\d{6})_\d+\.log')
_LOGIN = '已同意自动登录，正在为当前设备准备账号 '
_DEPART = '自动点击：会话交接：出发读取新开局接口'
_MAP = '内置代理已更新初始地图：source='
_MARKERS = tuple(s.encode() for s in (_LOGIN, _DEPART, _MAP, '账号已切换', '本轮游戏客户端：'))
_CLOCK = re.compile(rb'\[(\d\d:\d\d:\d\d)\] ')


@lru_cache(maxsize=2)
def _archive(directory):
    # Historical snapshot for this process. New results carry their own timing.
    files = []
    try:
        for path in directory.glob('run_*.log'):
            if not _NAME.fullmatch(path.name):
                continue
            try:
                files.append((path.stat().st_mtime, path))
            except OSError:
                continue
    except OSError:
        return ()
    return tuple(sorted(files, reverse=True)[:128])


@lru_cache(maxsize=256)
def _starts(path):
    # Keep only the first map proof, never whole logs or the intervening actions.
    found = {}
    alias = serial = ''
    departed = None
    try:
        date = datetime.strptime(_NAME.fullmatch(path.name)[1], '%Y%m%d_%H%M%S')
        prev = date.strftime('%H:%M:%S').encode()
        with path.open('rb') as source:
            for line in source:
                match = _CLOCK.match(line)
                if not match:
                    continue
                clock = match[1]
                if clock < prev and int(prev[:2])-int(clock[:2]) > 12:
                    date += timedelta(days=1)
                prev = clock
                if not line.startswith(_MARKERS, match.end()):
                    continue
                msg = line[match.end():].decode('utf-8').rstrip()
                if msg.startswith(_LOGIN) or msg.startswith('账号已切换'):
                    alias = msg[len(_LOGIN):-1] if msg.startswith(_LOGIN) and msg.endswith('。') else ''
                    departed = None
                    continue
                if msg.startswith('本轮游戏客户端：'):
                    device = msg.partition('；设备=')[2]
                    if device != serial:
                        departed = None
                    serial = device
                    continue
                h, m, s = map(int, clock.split(b':'))
                stamp = date.replace(hour=h, minute=m, second=s).timestamp()
                if msg.startswith(_DEPART):
                    departed = stamp
                    continue
                run = re.match(r'(resume|enter) enterId=([1-9]\d*) nodes=', msg[len(_MAP):])
                if run:
                    key = 'run-' + run[2]
                    if key not in found:
                        ok = run[1] == 'resume' and alias and departed is not None and 0 <= stamp-departed <= 20
                        found[key] = (alias, serial, stamp) if ok else None
                    elif departed is not None or (found[key] and found[key][:2] != (alias, serial)):
                        found[key] = None
                departed = None
    except (OSError, ValueError, OverflowError):
        return {}
    return found


def legacy_result_durations(root, alias, rows) -> list[dict]:
    """Enrich copies only when a unique, account-matched first resume is provable."""
    results = list(rows)
    needed = {r['id']: r['time'] for r in results
              if 'duration_seconds' not in r and r['id'].startswith('run-')}
    if not alias or not needed:
        return results
    earliest = min(needed.values()) - _LIMIT
    starts = {}
    for modified, path in _archive(Path(root) / 'logs'):
        if modified < earliest:
            break
        events = _starts(path)
        for key in needed.keys() & events.keys():
            # Conflicting files or an earlier unverified map mean a resumed run.
            starts[key] = None if key in starts else events[key]
    for i, row in enumerate(results):
        proof = starts.get(row['id'])
        if proof and proof[0] == alias and 'duration_seconds' not in row:
            duration = row['time'] - proof[2]
            if 0 <= duration <= _LIMIT:
                results[i] = dict(row, duration_seconds=int(duration), duration_from_log=True)
    return results
