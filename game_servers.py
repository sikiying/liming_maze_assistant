"""Game channels and their shared protocol endpoints (native login)."""
from dataclasses import dataclass
import os


@dataclass(frozen=True)
class GameServer:
    id: str
    label: str
    package: str
    channel: bool = True

    @property
    def bootstrap(self):
        return ('https://l1-prod-uo-gs-gzlj.bilibiligame.net/' if self.channel
                else 'https://l3-prod-all-gs-gzlj.bilibiligame.net/')

    @property
    def res_key(self):
        setting = 'LIMING_CHANNEL_RES_KEY' if self.channel else 'LIMING_BILI_RES_KEY'
        return os.environ.get(setting, '')

    @property
    def platform_id(self):
        return '4' if self.channel else '2'


DEFAULT_SERVER = 'cn-bilibili'
GAME_SERVERS = (
    GameServer(DEFAULT_SERVER, 'B服（官服）', 'com.bilibili.priconne', False),
    GameServer('cn-xiaomi', '小米渠道服', 'com.bilibili.priconne.mi'),
    GameServer('cn-huawei', '华为渠道服', 'com.bilibili.priconne.huawei'),
    GameServer('cn-vivo', 'vivo渠道服', 'com.bilibili.priconne.vivo'),
    GameServer('cn-oppo', 'OPPO渠道服', 'com.bilibili.priconne.nearme.gamecenter'),
    GameServer('cn-aligames', '九游渠道服', 'com.bilibili.priconne.aligames'),
    GameServer('cn-4399', '4399渠道服', 'com.bilibili.priconne.m4399'),
    GameServer('cn-mumu', 'MuMu渠道服', 'com.bilibili.priconne.yofun.mumu'),
    GameServer('cn-tencent', '应用宝渠道服', 'com.tencent.tmgp.bilibili.priconne'),
)
SERVER_LABELS = tuple(server.label for server in GAME_SERVERS)
LOGIN_METHOD_LABELS = {'credentials': 'uid / access_key', 'password': '账号密码'}


def game_server(value=DEFAULT_SERVER):
    for server in GAME_SERVERS:
        if value in (server.id, server.label):
            return server
    raise ValueError('服务器类型未知，请重新选择游戏服务器')


def available_login_methods(server):
    server = game_server(server)
    if server.id == 'cn-4399':
        return ('credentials', 'password')
    return ('credentials',) if server.channel else ('password',)


def resolve_login_method(server, method=None):
    methods = available_login_methods(server)
    method = methods[0] if method is None else method
    if method not in methods:
        raise ValueError('所选服务器不支持此登录方式，请重新选择')
    return method


def credential_labels(server, method=None):
    method = resolve_login_method(server, method)
    if method == 'credentials':
        return '渠道 uid：', 'access_key：'
    if game_server(server).id == 'cn-4399':
        return '4399 账号：', '4399 密码：'
    return '游戏账号：', '游戏密码：'


def normalize_credentials(server, username, password, *, login_method=None):
    server = game_server(server)
    method = resolve_login_method(server.id, login_method)
    username = str(username).strip()
    password = str(password).strip() if method == 'credentials' else str(password)
    if not username or not password:
        raise ValueError('请填写 uid 和 access_key' if method == 'credentials' else '请填写游戏账号和密码')
    return username, password


def configured_game_server(settings):
    """Resolve the built-in login server without accessing Tk variables."""
    return game_server(settings.get('native_server_id', DEFAULT_SERVER))


def require_installed_client(adb, serial, server):
    from labyrinth_certificate import raise_for_adb_transport_error
    if not serial:
        raise ValueError('请先选择模拟器')
    try:
        result = adb.run(['-s', serial, 'shell', 'pm', 'path', server.package], timeout=10)
    except Exception as exc:
        raise_for_adb_transport_error(exc, serial)
        raise
    raise_for_adb_transport_error(result, serial)
    if result.returncode or not any(line.startswith('package:') for line in (result.stdout or '').splitlines()):
        raise ValueError(f'当前模拟器未安装或无法读取{server.label}客户端（{server.package}）')
    return server.package
