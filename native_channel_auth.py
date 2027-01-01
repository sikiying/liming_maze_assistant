"""Acquire channel credentials, then verify them in an independent game session.

Source audit: wbero/limingjie-assistant main b809b196988b019571caf5679ccf8d7ebb7f072d,
android/docs/channel-servers.md and protocol/bilibili/BilibiliNativeLoginCoordinator.kt:
https://github.com/wbero/limingjie-assistant/tree/b809b196988b019571caf5679ccf8d7ebb7f072d
That upstream passes channel uid/access_key to the game. It does not implement
Xiaomi/vivo/OPPO/Aligames/MuMu/Tencent platform password or QR authentication.
Those channels use an injected, explicitly requested game-login collector.
Huawei QR and 4399 password acquisition reuse the existing local adapters and
their source notices; platform success alone never counts as game verification.
This module never imports the Tk collector and never saves account credentials.
"""
from __future__ import annotations

import re
import threading

from game_servers import game_server, normalize_credentials
from labyrinth_certificate import AdbTransportError
from native_channel_game_login import ChannelGameLoginAssistant
from native_4399_login import METHOD as PASSWORD_4399, M4399PasswordLogin, normalize_password_input
from native_game_session import NativeGameError, NativeGameSession, device_profile
from native_huawei_login import METHOD as QR_HUAWEI, HuaweiQrLogin


_DATA_FIELDS = frozenset(('viewer_id', 'user_name', 'team_level', 'user_stamina',
                          'jewel', 'free_jewel', 'mana'))
_STAGE_LABELS = {'device': '设备检查', 'credentials': '凭据获取', 'platform': '平台认证',
                 'authorization': '游戏授权', 'exchange': '联运转换',
                 'game': '游戏验证', 'data': '基础资料'}


class _CollectionCancelled(Exception):
    pass


def collect_channel_account(*, adb, serial, server_id, method='game', cancel=None,
                            report=lambda text: None, prepare_proxy=None, stop_proxy=None,
                            qr_presenter=None, username='', password='', game_collector=None,
                            profile_reader=device_profile, session_factory=NativeGameSession,
                            expected_uid='', expected_platform_account=''):
    """Return verified credentials, or None when cancelled; failures raise safely.

    ``expected_platform_account`` is only a hint for matching a game SDK login
    history entry (for example an Aligames phone number), and is passed solely
    to the injected collector. ``expected_uid`` optionally binds the resulting
    game-channel uid. These identities are deliberately not interchangeable.
    ``report`` receives sanitized strings. The returned credential dict belongs
    to the caller, which must clear it after explicit Save, Cancel or Close.
    """
    server = game_server(server_id)
    if not server.channel:
        raise ValueError('渠道账号导入需要选择渠道服务器')
    serial = str(serial or '').strip()
    if not serial:
        raise ValueError('请选择需要导入账号的模拟器')
    if method not in ('game', QR_HUAWEI, PASSWORD_4399):
        raise ValueError('所选渠道没有已接入的原生密码或扫码认证方式')
    if method == QR_HUAWEI and server.id != 'cn-huawei':
        raise ValueError('华为扫码只能用于华为渠道客户端')
    if method == PASSWORD_4399 and server.id != 'cn-4399':
        raise ValueError('4399 密码认证只能用于4399渠道客户端')
    if method == 'game' and (game_collector is None or prepare_proxy is None or stop_proxy is None):
        raise ValueError('当前页面未配置游戏内登录采集通道')
    cancel = cancel if cancel is not None else threading.Event()
    secrets = [str(value) for value in (username, password, expected_uid, expected_platform_account) if value]
    imported = session = channel_auth = None
    stages = {}

    def check_cancelled():
        if cancel.is_set():
            raise _CollectionCancelled()

    def safe(message):
        text = str(message)
        for value in sorted(set(secrets), key=len, reverse=True):
            text = text.replace(value, '<已隐藏>')
        text = re.sub(r'(?i)(["\']?(?:uid|access_key|password|token|secret)["\']?\s*[:=：]\s*)'
                      r'(["\']?)[^\s,;，；}\]]+', r'\1<已隐藏>', text)
        return text[:400]

    def progress(stage, status, message):
        check_cancelled()
        stages[stage] = status
        report(f'{_STAGE_LABELS.get(stage, "登录验证")}：{safe(message)}')

    def stop_selected_client():
        check_cancelled()
        helper = ChannelGameLoginAssistant(adb, serial, server.id, cancel,
            report=lambda text: progress('credentials', 'running', text))
        if helper.cold_stop() is not True:
            raise _CollectionCancelled()
        check_cancelled()

    def credential(value, *, uid=False):
        if uid and isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        if (not isinstance(value, str) or not value.strip() or len(value) > 8192
                or any(character in value for character in '\r\n\0')):
            raise NativeGameError('本次认证未返回完整的游戏登录凭据')
        return value.strip()

    try:
        check_cancelled()
        if method == PASSWORD_4399:
            username, password = normalize_password_input(username, password)
        progress('device', 'running', '读取所选渠道客户端和设备信息')
        profile = profile_reader(adb, serial, server.id, stop_event=cancel,
            progress=lambda text: progress('device', 'running', text))
        check_cancelled()
        if (not isinstance(profile, dict) or profile.get('server_id') != server.id
                or profile.get('package_name') != server.package
                or ('device_serial' in profile and profile['device_serial'] != serial)):
            raise NativeGameError('所选设备上的游戏客户端与目标渠道不一致')
        progress('device', 'passed', '已确认所选渠道客户端')

        if method == 'game':
            progress('credentials', 'running', '从所选游戏接收本次成功登录凭据')
            kwargs = dict(adb=adb, serial=serial, server_id=server.id, cancel=cancel,
                prepare_proxy=prepare_proxy, stop_proxy=stop_proxy,
                report=lambda text: progress('credentials', 'running', text))
            if expected_platform_account:
                kwargs['expected_platform_account'] = expected_platform_account
            imported = game_collector(**kwargs)
            check_cancelled()
            if (not isinstance(imported, dict) or imported.get('status') != 'success'
                    or imported.get('server_id') != server.id or imported.get('serial') != serial):
                raise NativeGameError('未收到属于所选渠道和模拟器的成功登录凭据')
        else:
            # The platform experiment must not race the installed game client
            # or replace the existing game session while that process is active.
            stop_selected_client()
            if method == QR_HUAWEI:
                channel_auth = HuaweiQrLogin(profile, stop_event=cancel, progress=progress,
                                             qr_presenter=qr_presenter)
                imported = channel_auth.login()
                required = ('platform', 'authorization', 'exchange')
            else:
                channel_auth = M4399PasswordLogin(profile, stop_event=cancel, progress=progress)
                imported = channel_auth.login(username, password)
                required = ('platform', 'exchange')
            check_cancelled()
            if any(stages.get(stage) != 'passed' for stage in required):
                raise NativeGameError('平台认证、游戏授权或联运转换尚未完成')
            if not isinstance(imported, dict):
                raise NativeGameError('本次认证未返回游戏登录凭据')

        # Remember secret values before any later validation can produce a
        # diagnostic, including mismatched identity or malformed fields.
        secrets.extend(str(imported.get(key, '')) for key in ('uid', 'access_key') if imported.get(key))
        uid = credential(imported.get('uid'), uid=True)
        access_key = credential(imported.get('access_key'))
        uid, access_key = normalize_credentials(server.id, uid, access_key, login_method='credentials')
        if expected_uid and uid != str(expected_uid).strip():
            raise NativeGameError('收到的游戏渠道账号与指定账号不一致，未开始独立验证')
        if method == 'game':
            progress('credentials', 'running', '已接收本次凭据，正在关闭所选客户端以避免会话冲突')
            stop_selected_client()
        progress('credentials', 'passed', '已取得本次凭据，开始独立游戏验证')
        check_cancelled()
        session = session_factory(profile, server_id=server.id, stop_event=cancel, login_progress=progress)
        session.login(uid, access_key)
        check_cancelled()
        data = dict(session.basic_data)
        viewer_id = data.get('viewer_id')
        if (session.logged_in is not True or isinstance(viewer_id, bool)
                or not isinstance(viewer_id, int) or viewer_id <= 0
                or viewer_id != session.viewer_id):
            raise NativeGameError('游戏服务器未返回与当前会话一致的有效玩家资料')
        verified = {key: value for key, value in data.items()
                    if key in _DATA_FIELDS and isinstance(value, (str, int, float)) and not isinstance(value, bool)}
        if 'user_name' in verified:
            verified['user_name'] = safe(verified['user_name'])[:100]
        progress('data', 'passed', '独立游戏登录和玩家资料验证通过；请确认后保存账号')
        check_cancelled()
        return dict(status='success', server_id=server.id, serial=serial, method=method,
                    uid=uid, access_key=access_key, data=verified)
    except _CollectionCancelled:
        return None
    except AdbTransportError:
        if cancel.is_set():
            return None
        raise
    except (NativeGameError, ValueError) as exc:
        if cancel.is_set():
            return None
        raise NativeGameError(safe(exc)) from None
    except Exception:
        if cancel.is_set():
            return None
        raise NativeGameError('渠道账号导入失败，请检查设备、网络和所选客户端后重试') from None
    finally:
        # Close both handles even if one cleanup fails. Imported dictionaries
        # belong only to this short-lived acquisition and are never persisted.
        for handle in (session, channel_auth):
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass
        if isinstance(imported, dict):
            imported.clear()
        secrets.clear()
        username = password = ''
