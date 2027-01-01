"""Explicit, short-lived import of the user's channel game login.

The request file contains scope only. Results are encrypted with Windows DPAPI;
HTTP bodies and access keys are never printed or written as plaintext.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

from game_servers import GAME_SERVERS, game_server, normalize_credentials
from labyrinth_protocol import decode_pcr_api_body
from native_credentials import _credentials_lock, _protect


MAX_BODY = 1024 * 1024


def _paths(progress_path, request_id=None):
    root = Path(progress_path).resolve().parent
    if request_id is not None and not re.fullmatch(r'[0-9a-f]{32}', str(request_id)):
        raise ValueError('登录导入会话无效')
    return root / 'login_import_request.json', root / f'login_import_{request_id}.dpapi'


def _atomic_bytes(path, content):
    fd, temp = tempfile.mkstemp(prefix='.login-import-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(content)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _read_request(path):
    if not path.exists() or path.stat().st_size > 4096:
        return None
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        return None
    _paths(path, value.get('id', ''))
    server = game_server(value.get('server_id', ''))
    if not server.channel or not value.get('serial'):
        return None
    if not float(value['started_at']) <= time.time() < float(value['expires_at']):
        return None
    if float(value['expires_at']) - float(value['started_at']) > 600:
        return None
    return value


def begin_login_import(progress_path, server_id, serial, *, ttl=300):
    server = game_server(server_id)
    if not server.channel or not serial:
        raise ValueError('请先选择渠道服和模拟器')
    control, _ = _paths(progress_path)
    control.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    request = dict(id=uuid.uuid4().hex, server_id=server.id, serial=str(serial),
                   started_at=now, expires_at=now + min(600, max(1, ttl)))
    with _credentials_lock(control):
        if _read_request(control):
            raise ValueError('该设备已有登录导入任务，请先取消原任务')
        _atomic_bytes(control, json.dumps(request).encode('utf-8'))
    return request


def read_login_import(progress_path, request):
    control, result = _paths(progress_path, request['id'])
    if time.time() >= request['expires_at']:
        return None
    with _credentials_lock(control):
        active = _read_request(control)
        if not active or any(active.get(key) != request.get(key) for key in ('id', 'server_id', 'serial')):
            return None
        if not result.exists():
            return None
        if result.stat().st_size > 65536:
            raise ValueError('登录导入结果格式无效')
        payload = json.loads(_protect(result.read_bytes(), decrypt=True).decode('utf-8'))
        if not isinstance(payload, dict) or any(payload.get(k) != request[k] for k in ('id', 'server_id', 'serial')):
            raise ValueError('登录导入结果不属于当前设备或渠道')
        if payload.get('status') == 'success':
            if not isinstance(payload.get('uid'), str) or not isinstance(payload.get('access_key'), str):
                raise ValueError('登录凭据格式无效')
            uid, key = normalize_credentials(request['server_id'], payload.get('uid', ''), payload.get('access_key', ''))
            if len(uid) > 256 or len(key) > 8192:
                raise ValueError('登录凭据长度无效')
            payload.update(uid=uid, access_key=key)
        return payload


def end_login_import(progress_path, request):
    control, result = _paths(progress_path, request['id'])
    with _credentials_lock(control):
        if control.exists():
            try:
                active = json.loads(control.read_text(encoding='utf-8'))
            except (ValueError, OSError):
                active = {}
            if active.get('id') == request['id']:
                control.unlink(missing_ok=True)
        result.unlink(missing_ok=True)


def require_single_game_client(adb, serial, server):
    """Same UO endpoint cannot distinguish eight APKs; bind by active client."""
    result = adb.run(['-s', serial, 'shell', 'ps', '-A'], timeout=10)
    if result.returncode:
        raise ValueError('无法核对运行中的游戏客户端，请检查 ADB')
    names = {line.split()[-1].split(':')[0] for line in (result.stdout or '').splitlines() if line.split()}
    others = [item.label for item in GAME_SERVERS if item.package != server.package and item.package in names]
    if others:
        raise ValueError('请先关闭同一模拟器中其它游戏客户端：' + '、'.join(others))


def require_foreground_client(adb, serial, server):
    result = adb.run(['-s', serial, 'shell', 'dumpsys', 'activity', 'activities'], timeout=10)
    resumed = [line for line in (result.stdout or '').splitlines()
               if 'mResumedActivity' in line or 'topResumedActivity' in line]
    if result.returncode or not any(re.search(r'(?<![\w.])' + re.escape(server.package) + r'/', line) for line in resumed):
        raise ValueError(f'无法确认前台客户端，请保持{server.label}游戏在前台后重新导入')


class GameLoginImportCapture:
    def __init__(self, progress_path, serial):
        self.progress_path, self.serial = Path(progress_path), str(serial)

    @staticmethod
    def _decode(body):
        raw = body.encode() if isinstance(body, str) else bytes(body or b'')
        if not raw or len(raw) > MAX_BODY:
            raise ValueError('invalid body')
        if raw.lstrip().startswith(b'{'):
            # Ciphertext can start with a JSON-looking byte by chance. A
            # failed JSON probe must still reach the encrypted packet decoder.
            try:
                value = json.loads(raw)
            except (UnicodeDecodeError, ValueError):
                value = None
            if isinstance(value, dict):
                return value
        return decode_pcr_api_body(raw)

    def response(self, flow):
        req = getattr(flow, 'request', None)
        if not req or str(getattr(req, 'path', '')).split('?', 1)[0].rstrip('/') != '/tool/sdk_login':
            return
        # TLS and the game gateway are both checked. Unrelated websites are
        # never sources of account material even if they use the same path.
        host = str(getattr(req, 'pretty_host', '') or getattr(req, 'host', '')).lower().rstrip('.')
        if (getattr(req, 'scheme', '') != 'https' or getattr(req, 'method', '') != 'POST'
                or not re.fullmatch(r'[a-z0-9-]+-prod-uo-gs-gzlj\.bilibiligame\.net', host)):
            return
        headers = getattr(req, 'headers', {})
        platform = headers.get('PLATFORM-ID', headers.get('platform-id', ''))
        if str(platform) != '4':
            return
        control, _ = _paths(self.progress_path)
        if not control.exists():
            return
        try:
            with _credentials_lock(control):
                scope = _read_request(control)
                if not scope or scope['serial'] != self.serial:
                    return
                timestamp = float(getattr(req, 'timestamp_start', 0) or 0)
                if not scope['started_at'] <= timestamp < scope['expires_at']:
                    return
                _, target = _paths(self.progress_path, scope['id'])
                if target.exists():
                    existing = json.loads(_protect(target.read_bytes(), decrypt=True))
                    if existing.get('status') == 'success':
                        return
                response = getattr(flow, 'response', None)
                if not response or getattr(response, 'status_code', 0) != 200:
                    return
                incoming = self._decode(response.content)
                head, data = incoming.get('data_headers', {}), incoming.get('data', {})
                if not isinstance(head, dict) or not isinstance(data, dict):
                    return
                result = dict(id=scope['id'], server_id=scope['server_id'], serial=scope['serial'])
                risk = str(data.get('is_risk', False)).lower() not in ('0', 'false', 'none', '')
                if int(head.get('result_code', incoming.get('result_code', 0))) != 1 or data.get('server_error'):
                    result.update(status='waiting', message='游戏登录未成功，请在游戏中处理提示后重试')
                elif risk:
                    result.update(status='waiting', message='游戏要求登录验证，请在游戏中完成验证')
                else:
                    fields = self._decode(req.content)
                    if (not isinstance(fields.get('uid'), (int, str)) or isinstance(fields.get('uid'), bool)
                            or not isinstance(fields.get('access_key'), str)):
                        return
                    uid, key = normalize_credentials(scope['server_id'], fields.get('uid', ''), fields.get('access_key', ''))
                    if len(uid) > 256 or len(key) > 8192:
                        return
                    result.update(status='success', uid=uid, access_key=key)
                _atomic_bytes(target, _protect(json.dumps(result, ensure_ascii=False).encode('utf-8')))
        except Exception:
            # Exceptions may contain decoded game data. Never log their repr.
            return
