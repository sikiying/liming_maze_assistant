"""Recognize complete client folders/ZIPs placed beside the server, without executing them."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import threading
import time
import zipfile

from app_update import (APP_ID, MANAGED_DIRS, MAX_FILES, MAX_MANIFEST_BYTES, MAX_PACKAGE_BYTES,
                        VERSION_FILE, managed_path, version_key, client_executable,
                        client_executable_name, release_channel)
from update_repository import canonical_version

SKIP_DIRS = {'_internal', 'adb', 'assets', 'unit', 'relic_icons', 'reward_icons', 'config',
             'data', 'logs', 'updates', '.updates', 'source', '__pycache__', 'client_versions'}


def _version(raw):
    if (not isinstance(raw, dict) or raw.get('app') != APP_ID or raw.get('schema') != 1
            or not isinstance(raw.get('version'), str)):
        raise ValueError('client_version.json 格式无效；请放入完整客户端')
    version = canonical_version(raw['version'])
    if version != raw['version']:
        raise ValueError('客户端版本号格式无效')
    return version


def _managed(name):
    try:
        managed_path(name)
        return True
    except ValueError:
        return False


def _link(path):
    return path.is_symlink() or bool(getattr(path.stat(), 'st_file_attributes', 0) & 0x400)


def _walk_error(error):
    raise error


class ClientSource:
    def __init__(self, path):
        self.path = Path(path)
        self.root = None
        self.prefix = ''
        if _link(self.path):
            raise ValueError('版本目录不能使用符号链接或目录联接')
        if self.path.is_dir():
            roots, pending = [], [(self.path, 0)]
            while pending:
                folder, depth = pending.pop()
                if (folder / VERSION_FILE).is_file() and client_executable(folder) is not None:
                    roots.append(folder)
                    continue
                if depth < 3:
                    pending.extend((child, depth + 1) for child in folder.iterdir()
                                   if child.is_dir() and child.name.casefold() not in SKIP_DIRS and not _link(child))
            if len(roots) != 1:
                raise ValueError('每个版本文件夹须包含一套完整客户端及 client_version.json')
            self.root = roots[0]
            metadata = self.root / VERSION_FILE
            if metadata.stat().st_size > MAX_MANIFEST_BYTES:
                raise ValueError('客户端版本资料过大')
            raw = json.loads(metadata.read_text(encoding='utf-8-sig'))
            self.version = _version(raw)
            self.channel = release_channel(raw.get('channel', 'beta'))
        else:
            with zipfile.ZipFile(self.path) as bundle:
                items = self._zip_items(bundle)
                if 'manifest.json' in items:
                    raise ValueError('请放完整客户端 ZIP，不能使用增量更新包')
                roots = []
                for name in items:
                    if name != VERSION_FILE and not name.endswith('/' + VERSION_FILE):
                        continue
                    prefix = name[:-len(VERSION_FILE)]
                    if '.updates' in prefix.casefold().split('/'):
                        continue
                    if client_executable_name(lambda path: prefix + path in items and items[prefix + path].file_size):
                        roots.append(prefix)
                # A working client's update staging/backups can contain another
                # executable and version file; the enclosing client owns them.
                roots = [root for root in roots if not any(other != root and root.startswith(other) for other in roots)]
                if len(roots) != 1:
                    raise ValueError('ZIP 中须包含一套完整客户端及 client_version.json')
                self.prefix = roots[0]
                info = items[self.prefix + VERSION_FILE]
                if info.file_size > MAX_MANIFEST_BYTES:
                    raise ValueError('客户端版本资料过大')
                raw = json.loads(bundle.read(info).decode('utf-8-sig'))
                self.version = _version(raw)
                self.channel = release_channel(raw.get('channel', 'beta'))

    @staticmethod
    def _zip_items(bundle):
        if len(bundle.infolist()) > MAX_FILES * 2:
            raise ValueError('ZIP 文件数量过多')
        result, folded = {}, set()
        for info in bundle.infolist():
            name = info.filename.replace('\\', '/').rstrip('/')
            if (not name or name.startswith('/') or any(part in ('', '.', '..') for part in name.split('/'))
                    or re.search(r'[:\x00-\x1f]', name) or stat.S_ISLNK(info.external_attr >> 16)):
                raise ValueError('ZIP 含不安全路径或符号链接')
            if info.flag_bits & 1:
                raise ValueError('不支持加密客户端 ZIP')
            if name.casefold() in folded:
                raise ValueError('ZIP 含重复或大小写冲突的路径')
            folded.add(name.casefold())
            if not info.is_dir():
                result[name] = info
        return result

    def files(self):
        rows, names, total = [], set(), 0
        for directory, folders, files in os.walk(self.root, followlinks=False, onerror=_walk_error):
            directory = Path(directory)
            if directory == self.root:
                folders[:] = [name for name in folders if name.casefold() in MANAGED_DIRS]
            elif directory.relative_to(self.root).as_posix().casefold() == '_internal':
                folders[:] = [name for name in folders if name.casefold() not in {'config', 'data', 'logs', 'accounts', '.mitmproxy'}]
            if any(_link(directory / name) for name in folders):
                raise ValueError('版本目录不能使用符号链接或目录联接')
            for filename in files:
                path = directory / filename
                name = path.relative_to(self.root).as_posix()
                if not _managed(name):
                    continue
                if _link(path) or not path.resolve().is_relative_to(self.root.resolve()):
                    raise ValueError('版本文件不能使用符号链接或目录联接')
                if name.casefold() in names:
                    raise ValueError('版本文件存在大小写冲突')
                names.add(name.casefold())
                details = path.stat()
                total += details.st_size
                rows.append((name, details.st_size, details.st_mtime_ns))
                if len(rows) > MAX_FILES or total > MAX_PACKAGE_BYTES:
                    raise ValueError('客户端版本过大')
        return sorted(rows)

    def signature(self):
        if self.root is None:
            details = self.path.stat()
            return f'{details.st_size}:{details.st_mtime_ns}'
        return hashlib.sha256(json.dumps(self.files(), ensure_ascii=False).encode('utf-8')).hexdigest()

    def copy_to(self, destination, stop):
        destination = Path(destination)
        if self.root is not None:
            for name, _size, _mtime in self.files():
                if stop.is_set():
                    raise InterruptedError('服务已停止')
                target = destination.joinpath(*PurePosixPath(name).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.root / name, target)
        else:
            with zipfile.ZipFile(self.path) as bundle:
                selected, total = [], 0
                for name, info in self._zip_items(bundle).items():
                    if not name.startswith(self.prefix):
                        continue
                    relative = name[len(self.prefix):]
                    if not _managed(relative):
                        continue
                    if info.flag_bits & 1:
                        raise ValueError('不支持加密客户端 ZIP')
                    total += info.file_size
                    selected.append((relative, info))
                if len(selected) > MAX_FILES or total > MAX_PACKAGE_BYTES:
                    raise ValueError('客户端版本过大')
                for name, info in selected:
                    target = destination.joinpath(*PurePosixPath(name).parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(info) as source, target.open('xb') as output:
                        while chunk := source.read(1024 * 1024):
                            if stop.is_set():
                                raise InterruptedError('服务已停止')
                            output.write(chunk)
        if client_executable(destination) is None or not (destination / VERSION_FILE).is_file():
            raise ValueError('缺少客户端程序或版本资料')


class VersionImporter:
    def __init__(self, source_dir, repository, *, interval=10, auto_activate=True, log=print):
        self.source_dir, self.repository = Path(source_dir).resolve(), repository
        self.interval, self.auto_activate, self.log = interval, auto_activate, log
        self._stop, self._scan_lock, self._status_lock = threading.Event(), threading.Lock(), threading.RLock()
        self._seen, self._failed, self._items = {}, {}, {}
        self._last_scan, self._scanning, self._thread = None, False, None

    def status(self):
        with self._status_lock:
            return dict(enabled=True, scanning=self._scanning, last_scan=self._last_scan,
                        items=copy.deepcopy(list(self._items.values())))

    def _record(self, label, state, *, version=None, message=''):
        value = dict(file=label, state=state, version=version, message=message)
        with self._status_lock:
            previous = self._items.get(label)
            self._items[label] = value
            if len(self._items) > 200:
                self._items.pop(next(iter(self._items)))
        if value != previous and state in ('importing', 'imported', 'error'):
            self.log(f'版本自动导入：{label} · {version or ""} · {message}', flush=True)

    def scan_once(self):
        if not self._scan_lock.acquire(blocking=False):
            return
        with self._status_lock:
            self._scanning = True
        try:
            self.source_dir.mkdir(parents=True, exist_ok=True)
            if (self.source_dir == self.repository.root or self.source_dir.is_relative_to(self.repository.root)
                    or self.repository.root.is_relative_to(self.source_dir)):
                raise ValueError('版本投放目录与内部存档目录必须分开')
            rows = self.repository.versions()
            known = {row['version'] for row in rows}
            previous_highest = {channel: max((row['version'] for row in rows if row['channel'] == channel),
                                            key=version_key, default=None) for channel in ('stable', 'beta')}
            candidates = []
            for path in sorted(self.source_dir.iterdir()):
                if path.name.startswith('.') or path.name.lower().endswith(('.tmp', '.part', '.uploading')):
                    continue
                if not path.is_dir() and path.suffix.lower() != '.zip':
                    continue
                try:
                    source = ClientSource(path)
                    if source.version in known:
                        self._record(path.name, 'archived', version=source.version,
                                     message='此版本已保留；修改程序请使用新的版本号')
                        continue
                    signature = source.signature()
                    if self._seen.get(str(path)) != signature:
                        self._seen[str(path)] = signature
                        self._record(path.name, 'waiting', version=source.version, message='等待复制完成')
                        continue
                    if self._failed.get(str(path)) != signature:
                        candidates.append((source, signature))
                except (OSError, ValueError, RuntimeError, UnicodeError, zipfile.BadZipFile) as exc:
                    self._record(path.name, 'error', message=str(exc).replace(str(self.source_dir), '版本目录')[:500])
            imported = []
            for source, signature in sorted(candidates, key=lambda row: (version_key(row[0].version), row[0].path.name)):
                if self._stop.is_set():
                    break
                label = source.path.name
                if source.version in known:
                    self._record(label, 'archived', version=source.version, message='此版本已保留')
                    continue
                try:
                    self._record(label, 'importing', version=source.version, message='正在读取并校验客户端')
                    self.repository.root.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(prefix='.auto-import-', dir=self.repository.root) as directory:
                        staged = Path(directory)
                        source.copy_to(staged, self._stop)
                        if source.signature() != signature:
                            raise ValueError('复制仍在进行，文件稳定后会重试')
                        self.repository.publish(staged, notes=f'目录自动识别 V{source.version}', activate=False,
                                                warm_cache=False, channel=source.channel)
                    known.add(source.version)
                    imported.append((source.version, source.channel))
                    self._record(label, 'imported', version=source.version, message='已加入更新列表')
                except InterruptedError:
                    break
                except (OSError, ValueError, RuntimeError, UnicodeError, zipfile.BadZipFile) as exc:
                    self._failed[str(source.path)] = signature
                    self._record(label, 'error', version=source.version,
                                 message=str(exc).replace(str(self.source_dir), '版本目录').replace(str(self.repository.root), '存档目录')[:500])
            if imported and self.auto_activate:
                for channel in ('stable', 'beta'):
                    highest = max((version for version, kind in imported if kind == channel), key=version_key, default=None)
                    previous = previous_highest[channel]
                    if highest and (previous is None or version_key(highest) > version_key(previous)):
                        # The admin may have promoted a later release during this scan.
                        self.repository.activate(highest, channel, only_if_newer=True)
        except (OSError, ValueError) as exc:
            self._record('版本目录', 'error', message=str(exc)[:500])
        finally:
            with self._status_lock:
                self._last_scan, self._scanning = time.time(), False
            self._scan_lock.release()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        def work():
            while not self._stop.is_set():
                self.scan_once()
                self._stop.wait(self.interval)
        self._thread = threading.Thread(target=work, daemon=True, name='client-version-import')
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
