"""Selected-device channel login assistance adapted from the official Android reference.

Source: wbero/limingjie-assistant, commit
b809b196988b019571caf5679ccf8d7ebb7f072d, automation/session/{ChannelLoginPrompts,
GameClientHardCloser,GameSessionResetWorkflow}.kt. See THIRD_PARTY_NOTICES_NATIVE.txt.

The desktop uses ADB force-stop instead of Android killBackgroundProcesses.
UI trees stay in memory; no credentials or raw UI text enter progress messages.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from game_servers import game_server
from labyrinth_certificate import AdbTransportError, raise_for_adb_transport_error


UPSTREAM_COMMIT = 'b809b196988b019571caf5679ccf8d7ebb7f072d'
MAX_UI_BYTES = 2 * 1024 * 1024
ROTATING_CHANNELS = frozenset({'cn-vivo', 'cn-4399', 'cn-aligames'})
HARD_CLOSE_CHANNELS = frozenset({'cn-4399', 'cn-tencent', 'cn-mumu'})
_BOUNDS = re.compile(r'^\[(\d+),(\d+)\]\[(\d+),(\d+)\]$')


class ChannelGameLoginError(ValueError):
    """A bounded local workflow failure, containing no credential material."""


@dataclass(frozen=True)
class ChannelLoginObservation:
    state: str
    message: str = ''
    hold_game_actions: bool = False


@dataclass(frozen=True)
class ChannelPromptMatch:
    bounds: tuple[int, int, int, int]
    path: tuple[int, ...]
    rotation: int

    @property
    def center(self):
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2


def _text(value):
    return value.decode('utf-8', 'replace') if isinstance(value, bytes) else str(value or '')


def _label(value):
    return ''.join(str(value or '').split())


def _node_labels(node):
    return {_label(node.get(key, '')) for key in ('text', 'content-desc')} - {''}


def _bounds(node):
    match = _BOUNDS.fullmatch(node.get('bounds', ''))
    if not match:
        return None
    x1, y1, x2, y2 = map(int, match.groups())
    return (x1, y1, x2, y2) if 0 <= x1 < x2 <= 20000 and 0 <= y1 < y2 <= 20000 else None


def parse_ui_dump(raw):
    """Parse a bounded Android hierarchy without entities, paths or diagnostics."""
    value = raw if isinstance(raw, bytes) else _text(raw).encode('utf-8')
    if len(value) > MAX_UI_BYTES or b'<!DOCTYPE' in value.upper() or b'<!ENTITY' in value.upper():
        return None
    start = value.find(b'<hierarchy')
    end = value.rfind(b'</hierarchy>')
    if start < 0 or end < start:
        return None
    try:
        root = ET.fromstring(value[start:end + len(b'</hierarchy>')])
    except (ValueError, ET.ParseError):
        return None
    pending = [(root, 0)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if count > 5000 or depth > 64:
            return None
        pending.extend((child, depth + 1) for child in node)
    return root


def match_jiuyou_login_history(raw, expected_account, package):
    """Match only a unique recent-login row displaying the requested identity."""
    account = _label(expected_account)
    root = parse_ui_dump(raw)
    if not account or len(account) > 256 or root is None:
        return None
    nodes = list(root.iter('node'))
    local = [node for node in nodes if node.get('package') == package]
    if not any(any('登录历史' in label for label in _node_labels(node)) for node in local):
        return None
    targets = [node for node in local if '最近登录' in _node_labels(node) and _bounds(node)]
    if len(targets) != 1:
        return None
    parents = {child: parent for parent in root.iter() for child in parent}
    target = targets[0]
    if target.get('enabled', 'true') != 'true' or target.get('visible-to-user', 'true') != 'true':
        return None
    owner = target
    for _ in range(4):
        if owner.tag != 'node' or owner.get('package') != package:
            return None
        if (owner.get('clickable') == 'true' and owner.get('enabled', 'true') == 'true'
                and owner.get('visible-to-user', 'true') == 'true'):
            break
        owner = parents.get(owner)
        if owner is None:
            return None
    else:
        return None
    descendants = list(owner.iter('node'))
    if any(node.get('package') != package for node in descendants):
        return None
    if any(node is not owner and node.get('clickable') == 'true' for node in descendants):
        return None
    labels = set().union(*(_node_labels(node) for node in descendants))
    if account not in labels or any('登录历史' in label for label in labels):
        return None
    rect, target_rect = _bounds(owner), _bounds(target)
    if not rect or not target_rect:
        return None
    if not (rect[0] <= target_rect[0] < target_rect[2] <= rect[2]
            and rect[1] <= target_rect[1] < target_rect[3] <= rect[3]):
        return None
    path = []
    node = owner
    while node is not root:
        parent = parents.get(node)
        if parent is None:
            return None
        path.append(list(parent).index(node))
        node = parent
    try:
        rotation = int(root.get('rotation', '0'))
    except ValueError:
        return None
    if rotation not in (0, 1, 2, 3):
        return None
    return ChannelPromptMatch(rect, tuple(reversed(path)), rotation)


def foreground_package(raw):
    lines = _text(raw).splitlines()
    focus = [line for line in lines if 'mCurrentFocus=' in line]
    if not focus:
        focus = [line for line in lines if 'mFocusedApp=' in line]
    if len(focus) != 1:
        return ''
    match = re.search(r'\b([a-zA-Z][\w]*(?:\.[\w]+)+)/[\w.$]+', focus[0])
    return match.group(1) if match else ''


def display_dimensions(raw):
    match = re.search(r'\bcur=(\d+)x(\d+)\b', _text(raw))
    if not match:
        match = re.search(r'\breal\s+(\d+)\s*x\s*(\d+)\b', _text(raw))
    if not match:
        return None
    width, height = map(int, match.groups())
    return (width, height) if 0 < width <= 20000 and 0 < height <= 20000 else None


class ChannelGameLoginAssistant:
    """Bound to one import/login task; user verification remains interactive."""

    def __init__(self, adb, serial, server_id, cancel, report=None, expected_account=None,
                 guard=None, clock=None):
        self.adb, self.serial, self.server = adb, str(serial or '').strip(), game_server(server_id)
        if not self.serial or not self.server.channel:
            raise ChannelGameLoginError('请先选择渠道服和模拟器')
        self.cancel, self.report, self.guard = cancel, report or (lambda _: None), guard
        self.expected_account = _label(expected_account)
        self.clock = clock or time.monotonic
        self._binding = (self.serial, self.server.id, self.server.package)
        self._stopped = False
        self._launched = False
        self._last_poll = None
        self._last_notice = ''
        self._candidate = None
        self._hits = 0
        self._last_tap = None
        self._taps = 0
        self._portrait_since = None
        self._settle_until = 0.0

    def _active(self):
        if self.cancel.is_set():
            return False
        if (self.serial, self.server.id, self.server.package) != self._binding:
            raise ChannelGameLoginError('登录任务所属设备或渠道已变化，已停止操作')
        if self.guard is not None:
            try:
                current = self.guard()
            except Exception:
                current = False
            if not current:
                raise ChannelGameLoginError('登录任务所属设备或账号已变化，已停止操作')
        return True

    def _run(self, command, *, timeout=8):
        if not self._active():
            return None
        try:
            result = self.adb.run(['-s', self._binding[0], *command], timeout=timeout)
        except Exception as exc:
            try:
                raise_for_adb_transport_error(exc, self._binding[0])
            except AdbTransportError:
                raise AdbTransportError('error: device offline；所选渠道游戏连接已中断') from None
            raise ChannelGameLoginError('所选渠道游戏的设备操作失败，请检查连接后重试') from None
        if not self._active():
            return None
        if result.returncode:
            try:
                # Never send UI XML/stdout through an exception or progress log.
                raise_for_adb_transport_error(SimpleNamespace(stdout='', stderr=getattr(result, 'stderr', ''),
                                                              returncode=result.returncode), self._binding[0])
            except AdbTransportError:
                raise AdbTransportError('error: device offline；所选渠道游戏连接已中断') from None
        return result

    def _observe(self, state, message='', hold=False):
        if message and message != self._last_notice:
            self._last_notice = message
            self.report(message)
        return ChannelLoginObservation(state, message, hold)

    def cold_stop(self):
        """Stop exactly the selected package and verify no process survived."""
        self._stopped = False
        result = self._run(['shell', 'am', 'force-stop', self._binding[2]], timeout=10)
        if result is None:
            return False
        if result.returncode:
            raise ChannelGameLoginError('无法关闭所选渠道游戏，请关闭后重新导入')
        process = self._run(['shell', 'pidof', self._binding[2]], timeout=5)
        if process is None:
            return False
        if (process.returncode not in (0, 1) or _text(getattr(process, 'stdout', '')).strip()
                or _text(getattr(process, 'stderr', '')).strip()):
            raise ChannelGameLoginError('所选游戏进程尚未确认关闭，已停止登录以免混用旧会话')
        self._stopped = True
        self._launched = False
        self._observe('stopped', '所选渠道游戏已关闭，准备本次登录会话。')
        return True

    def launch(self):
        if not self._active():
            return False
        if not self._stopped:
            raise ChannelGameLoginError('请先关闭所选渠道游戏，再开始本次登录')
        result = self._run(['shell', 'monkey', '-p', self._binding[2],
                            '-c', 'android.intent.category.LAUNCHER', '1'], timeout=15)
        if result is None:
            return False
        if result.returncode:
            raise ChannelGameLoginError('所选渠道游戏启动失败，请取消后重新导入')
        self._stopped = False  # Consume the verified stop receipt once.
        self._launched = True
        self._candidate = None
        self._hits = self._taps = 0
        self._last_tap = self._last_poll = self._portrait_since = None
        self._settle_until = 0.0
        self._observe('launched', '所选渠道游戏已冷启动；请完成登录、验证码或第三方授权。')
        return True

    def _dump(self):
        result = self._run(['exec-out', 'uiautomator', 'dump', '--compressed', '/dev/tty'], timeout=6)
        return _text(getattr(result, 'stdout', '')) if result is not None and result.returncode == 0 else ''

    def _foreground(self):
        result = self._run(['shell', 'dumpsys', 'window', 'windows'], timeout=5)
        return foreground_package(getattr(result, 'stdout', '')) if result is not None and result.returncode == 0 else ''

    def poll(self):
        """Poll at most twice a second; never recreate capture during SDK rotation."""
        if not self._active():
            return ChannelLoginObservation('cancelled')
        if not self._launched:
            raise ChannelGameLoginError('本次渠道游戏尚未启动')
        now = self.clock()
        if self._last_poll is not None and now - self._last_poll < .5:
            return ChannelLoginObservation('throttled')
        self._last_poll = now
        if self.server.id in ROTATING_CHANNELS:
            display = self._run(['shell', 'dumpsys', 'window', 'displays'], timeout=5)
            dimensions = display_dimensions(getattr(display, 'stdout', '')) if display is not None and display.returncode == 0 else None
            if dimensions and dimensions[1] > dimensions[0]:
                self._candidate, self._hits = None, 0
                self._portrait_since = now if self._portrait_since is None else self._portrait_since
                if now - self._portrait_since > 120:
                    raise ChannelGameLoginError('渠道登录竖屏页面超过120秒，请完成页面操作后重新导入')
                return self._observe('portrait', '渠道SDK暂时进入竖屏登录页；保持等待，请完成页面验证。', True)
            if self._portrait_since is not None:
                self._portrait_since = None
                self._settle_until = now + 1.0
            if now < self._settle_until:
                return self._observe('settling', '渠道SDK已回到横屏，等待画面稳定后继续。', True)
        if not self._active():
            return ChannelLoginObservation('cancelled')
        if self.server.id != 'cn-aligames':
            return self._observe('waiting', '请在所选游戏中完成手机号、验证码或第三方授权；助手等待成功登录请求。')
        if not self.expected_account:
            return self._observe('manual_account', '九游登录历史请手动选择本次账号；未指定账号时不会自动选择最近登录。', True)
        if self._foreground() != self._binding[2]:
            self._candidate, self._hits = None, 0
            return self._observe('waiting', '请保持所选九游客户端在前台，并完成渠道登录。', True)
        candidate = match_jiuyou_login_history(self._dump(), self.expected_account, self._binding[2])
        if not candidate:
            self._candidate, self._hits = None, 0
            return self._observe('manual_account', '未确认唯一且匹配的九游账号条目，请在游戏中手动选择。', True)
        self._hits = self._hits + 1 if candidate == self._candidate else 1
        self._candidate = candidate
        if self._taps >= 3:
            return self._observe('manual_account', '九游登录条目已尝试3次，请在游戏中手动完成登录。', True)
        if self._hits < 2 or self._last_tap is not None and now - self._last_tap < 4:
            return self._observe('confirming', '正在复核九游登录条目，确认账号和位置稳定后继续。', True)
        fresh = match_jiuyou_login_history(self._dump(), self.expected_account, self._binding[2])
        if fresh != candidate or self._foreground() != self._binding[2] or not self._active():
            self._candidate, self._hits = None, 0
            return self._observe('changed', '渠道登录画面已变化，等待重新确认。', True)
        x, y = candidate.center
        tapped = self._run(['shell', 'input', 'tap', str(x), str(y)], timeout=4)
        if tapped is None:
            return ChannelLoginObservation('cancelled')
        if tapped.returncode:
            raise ChannelGameLoginError('渠道登录条目点击未成功，请手动完成登录')
        self._taps += 1
        self._last_tap = now
        self._candidate, self._hits = None, 0
        return self._observe('clicked', '已选择本次指定的九游登录条目，等待游戏确认登录。', True)
