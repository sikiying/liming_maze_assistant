"""Versioned, file-level client updates. User configuration is never a payload."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import uuid
import zipfile


APP_ID = 'liming_maze_assistant'
APP_VERSION = '5.1.8'
UPDATE_CHANNELS = {'stable': '正式版', 'beta': '测试版'}
MAIN_EXECUTABLE = '自动黎明界.exe'
MANAGER_EXECUTABLE = '多开账户管理.exe'
MAIN_EXECUTABLE_NAMES = (MAIN_EXECUTABLE, f'{APP_ID}.exe')
MANAGER_EXECUTABLE_NAMES = (MANAGER_EXECUTABLE, 'liming_multi_account_manager.exe')
SINGLE_ENTRY_MODULES = ('_internal/liming_maze_assistant.pyc', '_internal/multi_account_manager_app.pyc')
DEFAULT_SERVER_URL = 'http://127.0.0.1:15565'
VERSION_FILE = 'client_version.json'
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_PACKAGE_BYTES = 2 * 1024 * 1024 * 1024
MAX_FILES = 50000
MANAGED_DIRS = {'_internal', 'adb', 'assets', 'unit', 'relic_icons', 'reward_icons'}
MANAGED_FILES = {
    *MAIN_EXECUTABLE_NAMES, *MANAGER_EXECUTABLE_NAMES, VERSION_FILE, 'priwiki_character_names.json',
    'hoshino_character_names.json', 'labyrinth_mitm_addon.py', 'labyrinth_handoff.py',
    'labyrinth_battle_records.py', 'labyrinth_progress.py', 'labyrinth_protocol.py',
    'labyrinth_shop.py', 'labyrinth_api_test.py', 'game_login_import.py',
    'game_servers.py', 'native_credentials.py', 'account_tickets.py', '使用说明.txt', 'run_info.txt',
    'UPDATE_README.md', 'THIRD_PARTY_NOTICES_NATIVE.txt',
}


def client_executable_name(has_file):
    """Recognize the installed layout even when an older EXE was left behind."""
    if has_file(MANAGER_EXECUTABLE) and all(has_file(path) for path in SINGLE_ENTRY_MODULES):
        return MANAGER_EXECUTABLE
    return next((name for name in MAIN_EXECUTABLE_NAMES if has_file(name)), None)


def _nonempty_file(path):
    return path.is_file() and path.stat().st_size > 0


def client_executable(root):
    root = Path(root)
    name = client_executable_name(lambda path: _nonempty_file(root / path))
    return root / name if name else None


def version_key(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{1,4}(?:\.\d{1,4}){1,3}', value):
        raise ValueError('版本号格式无效，请使用 5.0.0 这样的数字格式')
    parts = tuple(int(part) for part in value.split('.'))
    # Keep the original 4.x archive names readable for upgrades and rollback.
    if parts[0] >= 5 and not re.fullmatch(r'[5-9]\.[0-9]\.[0-9]', value):
        raise ValueError('从 5.0.0 起，版本号必须为三段，每段只能是一位数字')
    return parts + (0,) * (4 - len(parts))


def managed_path(value):
    """Use portable Windows names, rejecting traversal, ADS and aliasing."""
    if not isinstance(value, str) or not value or len(value) > 220:
        raise ValueError('更新文件路径无效')
    parts = value.split('/')
    if any(not part or part in ('.', '..') or part[-1:] in (' ', '.')
           or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
           or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', part, re.I)
           for part in parts):
        raise ValueError(f'更新文件路径不安全：{value}')
    first = parts[0].casefold()
    allowed = ((len(parts) > 1 and first in MANAGED_DIRS)
               or (len(parts) == 1 and (first in {p.casefold() for p in MANAGED_FILES}
                   or re.fullmatch(r'[a-z0-9_]+_validation\.txt', first))))
    # Some old bundles contain a config copy under _internal; it is local too.
    if not allowed or (first == '_internal' and len(parts) > 1 and parts[1].casefold() in
                       {'config', 'data', 'logs', 'accounts', '.mitmproxy'}):
        raise ValueError(f'更新包不能修改此文件（配置、账号和记录会保留）：{value}')
    return value


def safe_child(root, relative):
    root = Path(root).absolute()
    parts = PurePosixPath(relative).parts
    target = root.joinpath(*parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError('更新路径超出程序目录')
    paths = [root]
    for part in parts:
        paths.append(paths[-1] / part)
    for path in paths:
        if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
            raise ValueError('更新目录不能使用符号链接或目录联接')
        if path.exists() and getattr(path.stat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('更新目录不能使用重解析点')
    return target


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def release_channel(value):
    if not isinstance(value, str) or value not in UPDATE_CHANNELS:
        raise ValueError('更新通道必须为正式版或测试版')
    return value


def write_version(root, version=APP_VERSION, *, channel='stable'):
    version_key(version)
    write_json(Path(root) / VERSION_FILE, {'app': APP_ID, 'schema': 1, 'version': version,
                                         'channel': release_channel(channel)})


def installed_channel(root, fallback='stable'):
    path = Path(root) / VERSION_FILE
    if not path.exists():
        return release_channel(fallback)
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    return release_channel(data.get('channel', fallback))


def installed_version(root, fallback=APP_VERSION):
    path = Path(root) / VERSION_FILE
    if not path.exists():
        version_key(fallback)
        return fallback
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or data.get('app') != APP_ID or data.get('schema') != 1:
        raise ValueError('本地版本文件无效，请使用完整客户端恢复')
    version_key(data.get('version'))
    return data['version']


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('更新文件缺少有效的 SHA256 校验值')
    return value


def _size(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_PACKAGE_BYTES:
        raise ValueError('更新文件大小无效或超过 2 GiB')
    return value


def http_url(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
            or parsed.password or parsed.fragment or any(c.isspace() for c in value)):
        raise ValueError('请输入有效的 http/https 更新地址，地址中不能包含账号密码')
    return value


def validate_manifest(data):
    if (not isinstance(data, dict) or data.get('schema') != 1 or data.get('app') != APP_ID):
        raise ValueError('不是此助手支持的增量更新清单')
    version_key(data.get('version'))
    version_key(data.get('base_version'))
    direction = version_key(data['version']) > version_key(data['base_version'])
    rollback = data.get('rollback', False)
    if not isinstance(rollback, bool) or version_key(data['version']) == version_key(data['base_version']):
        raise ValueError('增量包必须对应不同的版本')
    if (not direction and not rollback) or (direction and rollback):
        raise ValueError('低版本必须使用明确标记的回退包')
    files, deleted = data.get('files'), data.get('delete', [])
    if (not isinstance(files, list) or not files or not isinstance(deleted, list)
            or len(files) + len(deleted) > MAX_FILES):
        raise ValueError('增量更新文件列表无效')
    names, total = set(), 0
    for row in files + deleted:
        if not isinstance(row, dict):
            raise ValueError('更新文件条目无效')
        path = managed_path(row.get('path'))
        if path.casefold() in names:
            raise ValueError(f'更新清单包含重复文件：{path}')
        names.add(path.casefold())
    for row in files:
        total += _size(row.get('size'))
        _sha(row.get('sha256'))
        if row.get('previous_sha256') is not None:
            _sha(row['previous_sha256'])
    for row in deleted:
        _sha(row.get('previous_sha256'))
        if row['path'].casefold() == VERSION_FILE:
            raise ValueError('不能删除版本文件')
    if total > MAX_PACKAGE_BYTES or VERSION_FILE not in {row['path'] for row in files}:
        raise ValueError('增量包过大或缺少版本文件')
    if not isinstance(data.get('notes', ''), str) or len(data.get('notes', '')) > 50000:
        raise ValueError('更新说明格式无效')
    if 'package' in data:
        package = data['package']
        if not isinstance(package, dict) or not isinstance(package.get('url'), str) or not package['url']:
            raise ValueError('缺少增量包下载地址')
        _sha(package.get('sha256'))
        _size(package.get('size'))
    return data


def manifest_core(manifest):
    return {key: value for key, value in manifest.items() if key != 'package'}


def compatible_manifest(manifest, current):
    validate_manifest(manifest)
    if version_key(manifest['version']) <= version_key(current) and not manifest.get('rollback', False):
        return False
    if version_key(manifest['base_version']) != version_key(current):
        raise ValueError(f"此增量包适用于 V{manifest['base_version']}，当前为 V{current}；请使用对应增量包")
    return True


def read_manifest(raw):
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError('更新清单超过 8 MiB')
    try:
        return validate_manifest(json.loads(raw.decode('utf-8-sig')))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('更新地址返回的不是有效 JSON 清单') from exc


def default_update_url(root):
    config_path = Path(os.environ.get('LIMING_MAZE_BATTLE_RECORD_CONFIG') or
                       Path(root) / 'config/battle_records.json')
    try:
        config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        config = {}
    upload_url = str(os.environ.get('LIMING_MAZE_BATTLE_RECORD_URL') or
                     (config.get('uploadUrl') if isinstance(config, dict) else '') or DEFAULT_SERVER_URL)
    parsed = urlsplit(http_url(upload_url.strip()))
    prefix = parsed.path[:-len('/api/records')] if parsed.path.endswith('/api/records') else ''
    return urlunsplit((parsed.scheme, parsed.netloc, prefix + '/api/updates/latest', '', ''))


def configured_update_url(root):
    try:
        settings = json.loads((Path(root) / 'config/update_settings.json').read_text(encoding='utf-8-sig'))
        url = str(settings.get('url') or '').strip() if isinstance(settings, dict) else ''
    except (OSError, ValueError):
        url = ''
    return url or default_update_url(root)


def configured_update_channel(root):
    try:
        data = json.loads((Path(root) / 'config/update_settings.json').read_text(encoding='utf-8-sig'))
        return release_channel(data.get('channel', 'stable'))
    except (OSError, ValueError, AttributeError):
        return 'stable'


def _channel_url(url, channel):
    release_channel(channel)
    parsed = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parsed.query) if key != 'channel']
    if channel == 'beta':
        query.append(('channel', channel))
    return urlunsplit(parsed._replace(query=urlencode(query)))


def _endpoint(url, name):
    parsed = urlsplit(http_url(str(url).strip()))
    prefix = parsed.path.split('/api/updates/', 1)[0] if '/api/updates/' in parsed.path else ''
    return urlunsplit((parsed.scheme, parsed.netloc, prefix + '/api/updates/' + name, '', ''))


def _get_update_json(url):
    try:
        with urlopen(Request(http_url(url), headers={'Accept': 'application/json'}), timeout=90) as response:
            final_url = http_url(response.geturl())
            raw = response.read(MAX_MANIFEST_BYTES + 1)
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read(4096).decode('utf-8')).get('error', '')
        except (ValueError, AttributeError):
            detail = ''
        raise ValueError(f'更新服务器 HTTP {exc.code}：{detail or "请检查服务端是否已升级并发布版本"}') from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError('更新响应超过 8 MiB')
    try:
        data = json.loads(raw.decode('utf-8-sig'))
    except (UnicodeError, ValueError) as exc:
        raise ValueError('更新服务器返回的不是有效 JSON') from exc
    return data, final_url


def package_download_url(source, declared):
    parsed = urlsplit(source)
    if declared.startswith('/api/updates/') and '/api/updates/' in parsed.path:
        declared = parsed.path.split('/api/updates/', 1)[0] + declared
    return http_url(urljoin(source, declared))


def check_update(url, current=None, target=None, *, channel='stable'):
    url = http_url(str(url).strip())
    parsed = urlsplit(url)
    if parsed.path in ('', '/'):
        url = _endpoint(url, 'latest')
        parsed = urlsplit(url)
    if target is not None:
        version_key(target)
        url = _endpoint(url, 'versions/' + target)
        parsed = urlsplit(url)
    if current and '/api/updates/' in parsed.path:
        version_key(current)
        query = [(key, value) for key, value in parse_qsl(parsed.query) if key != 'current']
        url = urlunsplit(parsed._replace(query=urlencode(query + [('current', current)])))
    manifest, final_url = _get_update_json(_channel_url(url, channel))
    if isinstance(manifest, dict) and manifest.get('status') == 'current':
        if manifest.get('app') != APP_ID or manifest.get('schema') != 1:
            raise ValueError('更新服务器响应格式无效')
        version_key(manifest.get('version'))
        if current and version_key(manifest['version']) != version_key(current):
            raise ValueError('更新服务器返回了错误的当前版本')
        return manifest, final_url
    validate_manifest(manifest)
    if 'package' not in manifest:
        raise ValueError('在线更新清单缺少下载信息')
    # Do not rewrite the signed-by-hash manifest content when resolving relative URLs.
    package_download_url(final_url, manifest['package']['url'])
    return manifest, final_url


def list_versions(url, *, channel='stable'):
    data, _ = _get_update_json(_channel_url(_endpoint(url, 'versions'), channel))
    if not isinstance(data, dict) or data.get('app') != APP_ID or not isinstance(data.get('versions'), list):
        raise ValueError('此更新源尚未提供历史版本列表')
    names = set()
    for row in data['versions']:
        if not isinstance(row, dict):
            raise ValueError('历史版本列表格式无效')
        version_key(row.get('version'))
        if row['version'] in names:
            raise ValueError('历史版本列表重复')
        names.add(row['version'])
    return data


def latest_release_version(url, current, *, channel='stable'):
    options = {'channel': release_channel(channel)} if channel != 'stable' else {}
    # Checking the version index avoids generating a large delta at startup
    # and still works when the server has no archive for the installed version.
    try:
        data = list_versions(url, **options)
        latest = data.get('latest')
        version_key(latest)
        if latest not in {row['version'] for row in data['versions']}:
            raise ValueError('最新版本不在服务端版本列表中')
        return latest
    except ValueError:
        # Older/custom update sources may expose only a latest manifest.
        manifest, _ = check_update(url, current, **options)
        return manifest['version']


def _cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise ValueError('更新操作已取消')


def download_package(manifest, manifest_url, destination, *, progress=None, cancel=None):
    package = validate_manifest(manifest)['package']
    url = package_download_url(manifest_url, package['url'])
    count, digest = 0, hashlib.sha256()
    try:
        with urlopen(Request(url, headers={'Accept': 'application/zip'}), timeout=20) as response, \
                Path(destination).open('xb') as stream:
            http_url(response.geturl())
            while True:
                _cancelled(cancel)
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                count += len(chunk)
                if count > package['size']:
                    raise ValueError('下载的增量包超过清单声明的大小')
                stream.write(chunk)
                digest.update(chunk)
                if progress:
                    progress(count, package['size'])
        if count != package['size'] or digest.hexdigest() != package['sha256']:
            raise ValueError('增量包校验失败，请重新检查更新')
    except Exception:
        Path(destination).unlink(missing_ok=True)
        raise


def stage_package(package_path, root, *, current=None, expected=None, progress=None, cancel=None):
    """Inspect every ZIP member before extracting only verified payload files."""
    root = Path(root).resolve()
    current = current or installed_version(root)
    if Path(package_path).stat().st_size > MAX_PACKAGE_BYTES:
        raise ValueError('增量包超过 2 GiB')
    stage = None
    try:
        with zipfile.ZipFile(package_path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES + 1 or len({i.filename.casefold() for i in entries}) != len(entries):
                raise ValueError('增量包文件过多或存在重复路径')
            try:
                info = archive.getinfo('manifest.json')
            except KeyError as exc:
                raise ValueError('此 ZIP 不是助手增量包：缺少 manifest.json') from exc
            if info.file_size > MAX_MANIFEST_BYTES:
                raise ValueError('更新清单过大')
            manifest = read_manifest(archive.read(info))
            if not compatible_manifest(manifest, current):
                raise ValueError('此增量包版本不高于当前版本，无需安装')
            if expected is not None and manifest_core(manifest) != manifest_core(expected):
                raise ValueError('下载的增量包与检查到的更新清单不一致')
            allowed = {'manifest.json'} | {'files/' + row['path'] for row in manifest['files']}
            if {i.filename for i in entries} != allowed:
                raise ValueError('增量包含有未声明文件或缺少文件')
            for row in manifest['files']:
                info = archive.getinfo('files/' + row['path'])
                if info.file_size != row['size'] or stat.S_ISLNK(info.external_attr >> 16):
                    raise ValueError(f"增量文件大小或类型无效：{row['path']}")
            updates = safe_child(root, '.updates')
            updates.mkdir(exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix='update-', dir=updates))
            total, count = sum(row['size'] for row in manifest['files']), 0
            for row in manifest['files']:
                destination = safe_child(stage, 'files/' + row['path'])
                destination.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                with archive.open('files/' + row['path']) as source, destination.open('xb') as stream:
                    while True:
                        _cancelled(cancel)
                        chunk = source.read(256 * 1024)
                        if not chunk:
                            break
                        stream.write(chunk)
                        digest.update(chunk)
                        count += len(chunk)
                        if progress:
                            progress(count, total)
                if digest.hexdigest() != row['sha256']:
                    raise ValueError(f"更新文件校验失败：{row['path']}")
            if installed_version(stage / 'files', fallback='0.0') != manifest['version']:
                raise ValueError('版本文件与更新清单不一致')
            write_json(stage / 'manifest.json', manifest_core(manifest))
            return stage, manifest
    except Exception:
        if stage is not None:
            shutil.rmtree(stage)
        raise


def verify_install(root, stage, *, current=None):
    root = Path(root).resolve()
    stage = Path(stage).resolve()
    if stage.parent != safe_child(root, '.updates').resolve():
        raise ValueError('更新暂存目录无效')
    manifest = read_manifest((stage / 'manifest.json').read_bytes())
    if not compatible_manifest(manifest, current or installed_version(root)):
        raise ValueError('此更新已经安装')
    for row in manifest['files'] + manifest['delete']:
        target = safe_child(root, managed_path(row['path']))
        previous = row.get('previous_sha256')
        if ((previous is None and target.exists()) or
                (previous is not None and (not target.is_file() or file_hash(target) != previous))):
            raise ValueError(f"基础文件已变动，未覆盖，请使用匹配的客户端：{row['path']}")
    for row in manifest['files']:
        source = safe_child(stage, 'files/' + row['path'])
        if not source.is_file() or source.stat().st_size != row['size'] or file_hash(source) != row['sha256']:
            raise ValueError(f"暂存文件校验失败：{row['path']}")
    # A version-only update may leave the application modules unchanged.
    # Check the resulting layout, including deletions, before stopping the app.
    changed = {row['path'].casefold(): row['size'] > 0 for row in manifest['files']}
    changed.update((row['path'].casefold(), False) for row in manifest['delete'])

    def will_exist(path):
        if path.casefold() in changed:
            return changed[path.casefold()]
        return _nonempty_file(safe_child(root, path))

    if client_executable_name(will_exist) is None:
        raise ValueError('更新后缺少客户端启动程序或配套模块，请使用完整客户端恢复')
    return manifest


def is_update_installing(root):
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    # Query Windows directly: Python's file open can discard the underlying
    # sharing-violation code and expose only a generic PermissionError.
    handle = api.CreateFileW(str(Path(root) / '.updates/install.lock'), 0x80000000,
                             1 | 2 | 4, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        return ctypes.get_last_error() in (32, 33)
    api.CloseHandle(handle)
    return False


def installer_script(root):
    """Resolve a frozen manager's own worker or the installed shared copy."""
    name = 'apply_incremental_update.ps1'
    for candidate in (Path(__file__).with_name(name), Path(root) / '_internal' / name):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError('客户端缺少更新安装脚本，请完整解压最新版客户端后重试')


def prepare_install(root, stage, *, current=None, parent_pid=None, restart=True, serial='', shutdown_timeout=30,
                    restart_target='client'):
    if restart_target not in ('client', 'manager'):
        raise ValueError('更新后启动的程序无效')
    root, stage = Path(root).resolve(), Path(stage).resolve()
    manifest = verify_install(root, stage, current=current)
    current_executable = client_executable(root)
    if current_executable is None:
        raise ValueError('当前不是 Windows 发布客户端，请在打包后的程序中安装更新')
    worker = stage / 'apply-update.ps1'
    installer = None
    for row in manifest['files']:
        if row['path'].casefold() == '_internal/apply_incremental_update.ps1':
            installer = safe_child(stage, 'files/' + row['path'])
            break
    # A legacy target's installer predates the combined manager/assistant.
    # Run our own worker for rollback while restoring the archived script on disk.
    if installer is None or (manifest.get('rollback') and current_executable.name == MANAGER_EXECUTABLE):
        installer = installer_script(root)
    shutil.copyfile(installer, worker)
    if serial and not re.fullmatch(r'[a-zA-Z0-9_.:\-\[\]]{1,160}', str(serial)):
        raise ValueError('设备序列号格式无效，请重新选择设备')
    if isinstance(shutdown_timeout, bool) or not isinstance(shutdown_timeout, (int, float)) or not 1 <= shutdown_timeout <= 120:
        raise ValueError('更新退出等待时间必须为1～120秒')
    plan = {'root': str(root), 'parent_pid': parent_pid or os.getpid(), 'shutdown_timeout_seconds': shutdown_timeout,
            'current_version': current or installed_version(root), 'restart': bool(restart),
            'serial': str(serial), 'restart_target': restart_target, 'manifest': manifest_core(manifest)}
    write_json(stage / 'install-plan.json', plan)
    return worker, stage / 'install-plan.json'


def launch_installer(root, stage, *, restart=True, serial='', restart_target='client'):
    if os.name != 'nt' or not getattr(sys, 'frozen', False):
        raise ValueError('源码运行可检查和下载更新；安装请使用 Windows 发布客户端')
    worker, plan = prepare_install(root, stage, restart=restart, serial=serial, restart_target=restart_target)
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith('_PYI_') and key != '_MEIPASS2'}
    environment['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    return subprocess.Popen([str(powershell), '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                             'Bypass', '-File', str(worker), '-PlanPath', str(plan)],
                            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, env=environment)


def last_result(root):
    try:
        data = json.loads((Path(root) / '.updates/last_result.json').read_text(encoding='utf-8-sig'))
        return str(data.get('message', '')) if isinstance(data, dict) else ''
    except (OSError, ValueError):
        return ''
