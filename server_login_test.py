"""One-shot, read-only login verification for every configured game server."""
from __future__ import annotations

from datetime import datetime

from game_servers import game_server, normalize_credentials
from native_captcha import solve_in_browser
from native_game_session import NativeGameError, NativeGameSession, device_profile
from native_login_import_ui import collect_game_login
from native_4399_login import METHOD as PASSWORD_4399, M4399PasswordLogin, normalize_password_input
from native_huawei_login import METHOD as QR_HUAWEI, HuaweiQrLogin
from native_channel_game_login import ChannelGameLoginAssistant, ChannelGameLoginError
from labyrinth_certificate import AdbTransportError


RESEARCH_DATE = '2026-11-16'
REFERENCE_REPO = 'https://github.com/KKeygen/idv-login/tree/5359586d53f449bf5836aa8753d472863dfd500c'
CHANNEL_REFERENCE = 'https://github.com/wbero/limingjie-assistant/blob/b809b196988b019571caf5679ccf8d7ebb7f072d/android/docs/channel-servers.md'
CHANNEL_FINDINGS = {
    'cn-bilibili': (
        '已接入',
        '账号密码通过 B 站游戏 SDK 认证；遇到验证码时在浏览器中手动完成。'
        '本页随后验证游戏登录及基础资料。',
        ('https://github.com/cc004/autopcr/blob/main/autopcr/sdk/sdkclients.py',)),
    'cn-xiaomi': (
        '密码直登未接入',
        '已接入小米游戏内登录获取：冷启动所选客户端，在官方 SDK 中完成登录后接收本次游戏凭据，'
        '再关闭客户端独立验证玩家资料。第23页可验证后加密保存。SDK 平台会话不能直接填写为 access_key；本机渠道实测待完成。',
        ('https://dev.mi.com/xiaomihyperos/documentation/detail?pId=1423',
         'https://app.mi.com/details?id=com.bilibili.priconne.mi', CHANNEL_REFERENCE)),
    'cn-huawei': (
        '未证实',
        '第23页已接入“华为扫码导入（实验）”：手机扫码确认后，完成游戏授权、联运转换、独立游戏登录及基础资料读取，验证通过才允许加密保存。'
        '已核对客户端 11.7.2 的应用和渠道参数，官方二维码接口已连通；尚未完成真实帐号的扫码全流程验证。'
        '扫码通过不代表游戏登录成功，也不能据此确认密码直登。',
        ('https://consumer.huawei.com/cn/support/content/zh-cn00443930/',
         'https://developer.huawei.com/consumer/cn/codelab/HMSGameKit/index.html',
         'https://consumer.huawei.com/cn/support/content/zh-cn00447295/', REFERENCE_REPO)),
    'cn-vivo': (
        '密码直登未接入',
        '已接入 vivo 游戏内登录获取与临时竖屏等待；保留本次代理采集，回横屏后等待稳定。'
        '在 SDK 中完成登录或安全验证后，独立验证游戏资料，再由第23页加密保存。渠道实测待完成。',
        ('https://passport.vivo.com.cn/', CHANNEL_REFERENCE)),
    'cn-oppo': (
        '密码直登未接入',
        '已接入 OPPO 游戏内登录获取：在所选客户端完成官方 SDK 登录、短信或授权，'
        '只接收本次成功游戏登录凭据并独立验证资料；验证后可加密保存。渠道实测待完成。',
        ('https://open.oppomobile.com/documentation/page/info?id=12205', CHANNEL_REFERENCE)),
    'cn-aligames': (
        '密码直登未接入',
        '已接入九游游戏内登录获取、临时竖屏等待和登录历史识别。第23页可填写本次平台账号，'
        '仅账号唯一匹配且连续确认时选择对应历史条目；留空时手动选择。验证游戏资料后才允许保存。渠道实测待完成。',
        ('https://game.open.9game.cn/document/doc/detail/323', CHANNEL_REFERENCE)),
    'cn-4399': (
        '用户实测通过',
        '4399 支持账号网页登录；游戏 OAuth 会话还包含 uid / state 和游戏标识。'
        '平台账号密码与公主连结的 uid / access_key 不等同。'
        '“4399 账号密码（实验）”使用全新会话提交密码，再转换凭据并读取游戏资料。'
        '用户于 2026-10-19 13:37:20（UTC+08:00），使用客户端 11.7.2 实测密码认证、联运转换、独立游戏登录及基础资料读取全部通过。'
        '同日“游戏内登录后验证”也已实测通过。',
        ('https://sdkftp.4399doc.com/external/operate/3.18/server_api_1.html',
         'https://u.4399.com/sso/login.html', REFERENCE_REPO)),
    'cn-mumu': (
        '密码直登未接入',
        '已接入 MuMu 渠道游戏内获取与登录前关闭客户端，避免旧进程抢占会话。'
        '请在所选渠道游戏完成登录；获取后独立验证并可加密保存。模拟器账号不等于游戏渠道凭据；渠道实测待完成。',
        (CHANNEL_REFERENCE,)),
    'cn-tencent': (
        '密码直登未接入',
        '已接入应用宝游戏内获取与登录前关闭客户端；QQ / 微信授权在官方渠道客户端完成。'
        '只接收本次游戏凭据，再独立验证并由第23页加密保存。QQ / 微信平台令牌不能直接填写为 access_key；渠道实测待完成。',
        ('https://wikinew.open.qq.com/#/iwiki/1314826296', CHANNEL_REFERENCE)),
}

METHOD_LABELS = {'password': '账号密码', PASSWORD_4399: '4399 账号密码（实验）', QR_HUAWEI: '华为扫码（实验）',
                 'credentials': '游戏 uid / access_key', 'game': '在游戏内登录后验证'}
STAGE_LABELS = {'device': '设备检查', 'platform': '4399 密码认证', 'exchange': '联运凭据转换',
                'credentials': '凭据获取', 'game': '游戏登录', 'data': '基础资料'}
STATUS_LABELS = {'waiting': '未执行', 'running': '进行中', 'provided': '已提供',
                 'passed': '通过', 'failed': '失败', 'cancelled': '已取消'}
DATA_LABELS = {'viewer_id': '玩家 ID', 'user_name': '昵称', 'team_level': '玩家等级',
               'user_stamina': '体力', 'jewel': '付费宝石', 'free_jewel': '免费宝石', 'mana': '玛那'}


def stage_labels(method):
    if method == QR_HUAWEI:
        return dict(device='设备检查', platform='华为扫码认证', authorization='华为游戏授权',
                    exchange='联运凭据转换', credentials='凭据获取', game='游戏登录', data='基础资料')
    return {key: label for key, label in STAGE_LABELS.items()
            if method == PASSWORD_4399 or key not in ('platform', 'exchange')}


def available_methods(server_id):
    if server_id == 'cn-4399':
        return (PASSWORD_4399, 'credentials', 'game')
    if server_id == 'cn-huawei':
        return (QR_HUAWEI, 'credentials', 'game')
    return ('credentials', 'game') if game_server(server_id).channel else ('password',)


def normalize_test_input(server_id, method, username, password):
    if method == PASSWORD_4399 and server_id == 'cn-4399':
        return normalize_password_input(username, password)
    return normalize_credentials(server_id, username, password)


def run_login_test(*, server_id, method, adb, serial, cancel, report=lambda event: None,
                   username='', password='', prepare_proxy=None, stop_proxy=None,
                   profile_reader=device_profile, session_factory=NativeGameSession,
                   collector=collect_game_login, captcha_solver=None,
                   channel_auth_factory=M4399PasswordLogin, image_captcha_solver=None,
                   huawei_auth_factory=HuaweiQrLogin, qr_presenter=None):
    """Return only sanitized stage outcomes and a fresh game-data snapshot.

    No saved account store is consulted or modified. Channel imports use the
    existing short-lived encrypted handoff, removed by the collector's finally.
    Authentication itself can replace another session for the same account.
    """
    server = game_server(server_id)
    if method not in available_methods(server.id):
        raise ValueError('所选服务器尚未接入此登录方式；不能把渠道密码当作 access_key')
    result = dict(server_id=server.id, method=method, success=False, cancelled=False,
                  tested_at=datetime.now().astimezone().isoformat(timespec='seconds'),
                  stages={key: dict(status='waiting', message='未执行') for key in stage_labels(method)},
                  data={}, message='尚未开始')
    current = 'device'
    session = None
    imported = None
    channel_auth = None
    secret_values = [username, password]

    def safe(message):
        text = str(message)
        for value in secret_values:
            if value:
                text = text.replace(str(value), '<已隐藏>')
        return text[:400]

    def check_cancelled():
        if cancel.is_set():
            raise NativeGameError('测试已取消')

    def progress(stage, status, message):
        nonlocal current
        check_cancelled()
        current = stage
        # Imported credentials already have a more specific provenance.
        if method in ('game', PASSWORD_4399, QR_HUAWEI) and stage == 'credentials' and status == 'provided':
            return
        result['stages'][stage] = dict(status=status, message=safe(message))
        report(dict(stage=stage, **result['stages'][stage]))

    try:
        if method not in ('game', QR_HUAWEI):
            username, password = normalize_test_input(server.id, method, username, password)
            secret_values.extend((username, password))
        progress('device', 'running', '读取所选模拟器的游戏版本及设备信息')
        profile = profile_reader(adb, serial, server.id, stop_event=cancel,
                                 progress=lambda text: progress('device', 'running', text))
        if profile.get('server_id') != server.id or profile.get('package_name') != server.package:
            raise ValueError('设备上的游戏客户端与所选服务器不一致')
        result['client_version'] = str(profile.get('version', ''))[:40]
        progress('device', 'passed', f"客户端 {result['client_version']}，设备信息读取完成")
        assistant = (ChannelGameLoginAssistant(adb, serial, server.id, cancel,
            report=lambda text: progress('credentials', 'running', text)) if server.channel else None)
        if assistant is not None and method != 'game':
            if not assistant.cold_stop():
                check_cancelled()
                raise NativeGameError('无法确认所选游戏已经关闭')
        if method == PASSWORD_4399:
            progress('credentials', 'running', '正在关闭所选游戏，准备独立的 4399 密码登录测试')
            check_cancelled()
            channel_auth = channel_auth_factory(profile, stop_event=cancel, progress=progress,
                                                 image_captcha_solver=image_captcha_solver)
            imported = channel_auth.login(username, password)
            check_cancelled()
            if not isinstance(imported, dict):
                raise NativeGameError('密码认证未返回游戏凭据')
            username, password = normalize_credentials(server.id, imported.get('uid', ''), imported.get('access_key', ''))
            secret_values.extend((username, password))
            if any(result['stages'][key]['status'] != 'passed' for key in ('platform', 'exchange')):
                raise NativeGameError('密码认证或凭据转换步骤未完成，不能确认密码登录')
            progress('credentials', 'passed', '已由本次账号密码认证取得游戏凭据，开始独立游戏验证')
        if method == QR_HUAWEI:
            progress('credentials', 'running', '正在关闭所选游戏，准备独立的华为扫码测试')
            check_cancelled()
            channel_auth = huawei_auth_factory(profile, stop_event=cancel, progress=progress, qr_presenter=qr_presenter)
            imported = channel_auth.login()
            check_cancelled()
            if not isinstance(imported, dict):
                raise NativeGameError('华为扫码未返回游戏凭据')
            username, password = normalize_credentials(server.id, imported.get('uid', ''), imported.get('access_key', ''))
            secret_values.extend((username, password))
            if any(result['stages'][key]['status'] != 'passed' for key in ('platform', 'authorization', 'exchange')):
                raise NativeGameError('华为扫码认证、游戏授权或联运转换未完成，不能确认登录')
            progress('credentials', 'passed', '已由本次扫码认证取得游戏凭据，开始独立游戏验证')
        if method == 'game':
            if prepare_proxy is None or stop_proxy is None:
                raise ValueError('当前页面未配置游戏内登录通道')
            progress('credentials', 'running', '准备从所选游戏接收本次登录凭据')
            imported = collector(adb=adb, serial=serial, server_id=server.id,
                                 prepare_proxy=prepare_proxy, stop_proxy=stop_proxy, cancel=cancel,
                                 report=lambda text: progress('credentials', 'running', text))
            check_cancelled()
            if not imported or imported.get('status') != 'success' or imported.get('server_id') != server.id:
                raise ValueError('未收到所选服务器的成功登录凭据')
            if imported.get('serial') != serial:
                raise ValueError('收到的登录凭据不属于所选模拟器')
            username, password = normalize_credentials(server.id, imported.get('uid', ''), imported.get('access_key', ''))
            secret_values.extend((username, password))
            progress('credentials', 'running', '已收到游戏凭据，正在关闭所选客户端以避免会话冲突')
            if not assistant.cold_stop():
                check_cancelled()
                raise NativeGameError('无法确认所选游戏已经关闭')
            check_cancelled()
            progress('credentials', 'passed', '已从所选游戏接收登录凭据，正在独立验证可用性')
        check_cancelled()

        def solve(challenge):
            progress(current, 'running', '请在浏览器中手动完成验证码，完成后继续测试')
            return (captcha_solver(challenge) if captcha_solver is not None
                    else solve_in_browser(challenge, stop_event=cancel))

        session = session_factory(profile, server_id=server.id, stop_event=cancel,
                                  captcha_solver=solve, login_progress=progress)
        session.login(username, password)
        check_cancelled()
        data = dict(session.basic_data)
        if not session.logged_in or not data.get('viewer_id') or data['viewer_id'] != session.viewer_id:
            raise NativeGameError('游戏返回的基础资料与当前会话不一致，不能确认登录成功')
        if any(result['stages'][key]['status'] != 'passed' for key in ('game', 'data')):
            raise NativeGameError('登录验证步骤未完成')
        # The protocol layer already applies a field allowlist; repeat it at
        # the UI boundary so future protocol changes cannot expose tokens.
        result['data'] = {key: value for key, value in data.items() if key in DATA_LABELS}
        result['success'] = True
        result['message'] = '登录验证成功：游戏服务器已返回有效玩家资料；本次连接已结束'
    except Exception as exc:
        result['cancelled'] = cancel.is_set()
        status = 'cancelled' if result['cancelled'] else 'failed'
        message = ('测试已取消；未完成的步骤不能算作成功' if result['cancelled'] else
                   safe(exc) if isinstance(exc, (NativeGameError, ChannelGameLoginError, AdbTransportError)) else
                   '测试失败，请检查所选客户端、模拟器及输入格式' if isinstance(exc, ValueError) else
                   '测试发生异常；请检查网络、模拟器和客户端版本后重试')
        result['stages'][current] = dict(status=status, message=message)
        result['message'] = message
    finally:
        if session is not None:
            session.close()
        if isinstance(imported, dict):
            imported.clear()
        if channel_auth is not None:
            channel_auth.close()
        secret_values.clear()
        username = password = ''
    return result
