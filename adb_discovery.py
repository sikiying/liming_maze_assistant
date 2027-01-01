"""Shared, bounded ADB discovery for the assistant and standalone manager."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET


def parse_devices(output):
    rows = {}
    for line in (output or '').splitlines():
        parts = line.strip().split()
        if len(parts) < 2 or parts[0] in ('List', '*', 'adb:'):
            continue
        if parts[1] in ('device', 'offline', 'unauthorized', 'recovery', 'bootloader',
                        'sideload', 'connecting', 'authorizing', 'host'):
            rows[parts[0]] = parts[1]
        elif parts[1:3] == ['no', 'permissions']:
            rows[parts[0]] = 'no permissions'
    return list(rows.items())


def _endpoint(value):
    value = str(value or '').strip()
    match = re.fullmatch(r'(?:\[([^\]]+)\]|([^:\s]+)):(\d{1,5})', value)
    if not match or not 0 < int(match[3]) < 65536:
        return None
    return match[1] or match[2], int(match[3])


def _local(host):
    try:
        return host.lower() == 'localhost' or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _key(value):
    endpoint = _endpoint(value)
    if endpoint:
        host, port = endpoint
        return ('loopback' if _local(host) else host.lower(), port)
    match = re.fullmatch(r'emulator-(\d+)', str(value))
    if match:
        return 'loopback', int(match[1]) + 1
    return value


def _port_open(address):
    endpoint = _endpoint(address)
    if not endpoint:
        return False
    try:
        with socket.create_connection(endpoint, timeout=.15):
            return True
    except OSError:
        return False


def mumu_roots(configured=()):
    """Find current installations again on every refresh; never cache a device list."""
    app = Path(sys.executable if getattr(sys, 'frozen', False) else __file__).resolve().parent
    paths = [Path(value).expanduser() for value in configured if value]
    paths.extend(app / name for name in ('mumu', 'mumu12', 'MuMu Player 12'))
    for variable in ('ProgramFiles', 'ProgramFiles(x86)'):
        base = Path(os.environ.get(variable, 'C:/Program Files')) / 'Netease'
        paths.extend(base / name for name in ('MuMu', 'MuMuPlayer-12.0', 'MuMu Player 12'))
    if os.name == 'nt':
        script = (
            '[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); '
            "Get-Process -Name MuMuNxMain,MuMuNxDevice,MuMuNxService,MuMuPlayer,MuMuManager,MuMuVMMHeadless,NemuPlayer,NemuHeadless "
            '-ErrorAction SilentlyContinue | ForEach-Object { $_.Path }'
        )
        try:
            result = subprocess.run(['powershell', '-NoProfile', '-Command', script],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                errors='replace', timeout=4, creationflags=0x08000000)
            paths.extend(Path(line.strip()) for line in result.stdout.splitlines() if line.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    roots = {}
    for path in paths:
        for candidate in (path, *list(path.parents)[:5]):
            try:
                if (candidate / 'vms').is_dir() or any((candidate / relative).is_file() for relative in
                        ('nx_main/MuMuManager.exe', 'shell/MuMuManager.exe', 'MuMuManager.exe')):
                    roots.setdefault(str(candidate.resolve()).lower(), candidate)
                    break
            except OSError:
                continue
    return list(roots.values())


def _manager_endpoints(data):
    if isinstance(data, list):
        for row in data:
            yield from _manager_endpoints(row)
    elif isinstance(data, dict):
        if data.get('is_process_started') is False:
            return
        port = data.get('adb_port')
        host = str(data.get('adb_host_ip') or '127.0.0.1')
        address = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
        if _endpoint(address) and _local(host):
            yield address
        for row in data.values():
            if isinstance(row, (dict, list)):
                yield from _manager_endpoints(row)


def _mumu_manager_info(root, timeout):
    for relative in ('nx_main/MuMuManager.exe', 'shell/MuMuManager.exe', 'MuMuManager.exe'):
        manager = root / relative
        if not manager.is_file():
            continue
        try:
            result = subprocess.run([str(manager), 'info', '-v', 'all'], cwd=str(manager.parent),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                errors='replace', timeout=timeout, creationflags=0x08000000 if os.name == 'nt' else 0)
            if not getattr(result, 'returncode', 0):
                return json.loads(result.stdout.strip().lstrip('\ufeff'))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        break
    return None


def mumu_instance_for_serial(root, serial):
    """Optional cross-check for local ADB. Never authorize a binding from a port alone."""
    address = _endpoint(serial)
    if not address or not _local(address[0]):
        return None
    data = _mumu_manager_info(root, timeout=1.0)
    rows = data.values() if isinstance(data, dict) else data if isinstance(data, list) else ()
    indices = set()
    for row in rows:
        if not isinstance(row, dict) or row.get('is_process_started') is not True:
            continue
        host = str(row.get('adb_host_ip') or '127.0.0.1')
        if not _local(host) or str(row.get('adb_port')) != str(address[1]):
            continue
        index = str(row.get('index', ''))
        if not re.fullmatch(r'[0-9]{1,4}', index):
            return None
        indices.add(int(index))
    return indices.pop() if len(indices) == 1 else None


def mumu_endpoints(roots):
    endpoints = []
    for root in roots:
        endpoints.extend(_manager_endpoints(_mumu_manager_info(root, timeout=3)))
        # Older MuMu versions and a temporarily unavailable CLI still expose the
        # real per-instance forwarding port here, including non-default ports.
        try:
            machines = list((root / 'vms').iterdir())
        except OSError:
            continue
        for machine in machines:
            try:
                config = machine / 'configs/vm_config.json'
                if config.is_file():
                    data = json.loads(config.read_text(encoding='utf-8-sig'))
                    port = data.get('vm', data).get('nat', {}).get('port_forward', {}).get('adb', {}).get('host_port')
                    if _endpoint(f'127.0.0.1:{port}'):
                        endpoints.append(f'127.0.0.1:{port}')
                        continue
                for path in machine.glob('*.nemu'):
                    for node in ET.parse(path).iter():
                        if node.get('name') == 'ADB_PORT' and node.get('guestport') == '5555':
                            host = node.get('hostip') or '127.0.0.1'
                            address = f'{host}:{node.get("hostport")}'
                            if _endpoint(address) and _local(host):
                                endpoints.append(address)
            except (OSError, ValueError, TypeError, AttributeError, ET.ParseError):
                continue
    return list(dict.fromkeys(endpoints))


def scan_devices(adb, *, addresses=(), configured_roots=(), logger=None, attempts=3, retry_delay=.65):
    """Connect new emulator transports and wait for registration without a server reset.

    Each round replaces its snapshot: disappeared devices must not survive in an
    accumulated result. Failed connects are isolated from other devices.
    """
    log = logger or (lambda _message: None)
    roots = mumu_roots(configured_roots)
    explicit = list(dict.fromkeys(str(value).strip() for value in addresses if _endpoint(value)))
    rows, last_error = None, None
    reconnected = set()
    for attempt in range(max(1, attempts)):
        try:
            rows = adb.devices()
            last_error = None
        except Exception as exc:
            last_error = exc
            log(f'ADB 查询暂未成功，正在重试：{exc}')
        online = {_key(serial) for serial, state in (rows or []) if state == 'device'}
        for serial, state in (rows or []):
            if state == 'offline' and serial not in reconnected:
                reconnected.add(serial)
                try:
                    # Target this offline transport only; healthy transports and
                    # their reverse mappings stay connected.
                    adb.run(['-s', serial, 'reconnect'], timeout=2)
                    log(f'ADB 正在恢复离线设备：{serial}')
                except Exception as exc:
                    log(f'ADB 离线设备 {serial} 暂未恢复：{exc}')
        candidates = explicit + mumu_endpoints(roots)
        # Cheap loopback-only fallback for an installation absent from the CLI.
        candidates += [f'127.0.0.1:{16384 + index * 32}' for index in range(32)]
        candidates += ['127.0.0.1:7555', '127.0.0.1:5555']
        unique = {}
        for address in candidates:
            key = _key(address)
            if key not in online:
                unique.setdefault(key, address)
        with ThreadPoolExecutor(max_workers=16) as pool:
            opened = list(pool.map(_port_open, unique.values()))
        ready = [address for address, opened in zip(unique.values(), opened) if opened]
        # MuMu instance zero exposes legacy aliases for the same VM. Prefer its
        # actual port so it does not appear as three separate selectable devices.
        if ('loopback', 16384) in online or any(_key(value) == ('loopback', 16384) for value in ready):
            ready = [value for value in ready if value in explicit or _key(value) not in
                     (('loopback', 7555), ('loopback', 5555))]

        def connect(address):
            try:
                message = adb.connect(address, timeout=2)
                log(f'ADB 连接：{address}；{message or "等待设备登记"}')
            except Exception as exc:
                log(f'ADB 连接 {address} 暂未成功：{exc}')
        if ready:
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(connect, ready))
        # Even an initially populated list can be missing the newest instance.
        # Re-read after connect and on later rounds, regardless of list length.
        if retry_delay:
            time.sleep(retry_delay)
        try:
            rows = adb.devices()
            last_error = None
        except Exception as exc:
            last_error = exc
    if last_error is not None:
        raise RuntimeError(f'ADB 设备查询失败：{last_error}') from last_error
    return rows or []
