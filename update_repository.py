"""Immutable per-version program archives and cached bidirectional deltas."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import threading
import zipfile

from app_update import (APP_ID, MAX_FILES, MAX_MANIFEST_BYTES, MAX_PACKAGE_BYTES, VERSION_FILE,
                        file_hash, installed_version, managed_path, read_manifest, safe_child,
                        version_key, write_json, validate_manifest, client_executable,
                        release_channel, installed_channel)
from build_incremental_update import inventory, delta_inventory, INSTALLER_PATH
from runtime_support import atomic_write, configuration_lock


PACKAGE_CACHE_POLICY = 'frozen_modules_v1_installer_v2'
MAX_BATCH_VERSIONS = 50

# A heading must fill its line. A sentence such as "V4.46.32 用户可升级…"
# in an older release note refers to a version and does not start a section.
_NOTES_HEADING = re.compile(
    r'(?:#{1,6}\s*)?(?:自动黎明界\s*)?(?P<label>版本(?:号)?(?:\s*[:：])?\s*)?'
    r'(?:(?P<open>\[|【)\s*)?(?P<v>[vV]\s*)?(?P<number>[0-9][.0-9a-zA-Z_]*)(?:\s*(?P<close>\]|】))?'
    r'(?:\s*(?:正式版|测试版|试用版)(?:\s*·\s*完整客户端)?|'
    r'\s*[（(](?:正式版|测试版|试用版|[0-9]{4}-[0-9]{2}-[0-9]{2})[）)])?'
    r'(?:\s*(?:更新日志|更新说明))?(?:\s*[:：]\s*(?P<inline>.*))?'
)
_NOTES_FILENAME = re.compile(r'v?([0-9.]+)(?:(?:-from[0-9]+)?-release-notes)?\.txt', re.I)


def canonical_version(value):
    version_key(value)
    # Keep the publisher's component count, including a zero patch number.
    # Existing two-component archives keep their original directory names.
    return '.'.join(str(int(part)) for part in value.split('.'))


def parse_notes_batch(text, files):
    """Parse pasted sections and individual release files before touching the repository."""
    if not isinstance(text, str) or not isinstance(files, list) or len(files) > MAX_BATCH_VERSIONS:
        raise ValueError(f'请粘贴文本或选择不超过 {MAX_BATCH_VERSIONS} 个日志文件')
    entries, seen = {}, set()

    def add(version, lines):
        key = version_key(version)
        if key in seen:
            raise ValueError(f'V{version} 重复出现，请每个版本只录入一次')
        if len(entries) >= MAX_BATCH_VERSIONS:
            raise ValueError(f'一次最多录入 {MAX_BATCH_VERSIONS} 个版本')
        notes = '\n'.join(lines).strip()
        if not notes or len(notes) > 50000 or '\x00' in notes:
            raise ValueError(f'V{version} 的更新日志不能为空，最多 50000 字，不能包含空字符')
        entries[version] = notes
        seen.add(key)

    def parse(source, file_version=None):
        source.encode('utf-8')  # Reject unpaired surrogates before any version is written.
        version, lines = None, []
        for index, line in enumerate(source.replace('\r\n', '\n').replace('\r', '\n').split('\n'), 1):
            stripped = line.strip().lstrip('\ufeff').strip()
            if not stripped and not lines:
                continue
            heading = _NOTES_HEADING.fullmatch(stripped)
            if heading and (heading['v'] or heading['label'] or re.match(r'[0-9]+\.[0-9]', heading['number'])):
                try:
                    if heading['close'] != {None: None, '[': ']', '【': '】'}[heading['open']]:
                        raise ValueError('标题括号不匹配')
                    number = canonical_version(heading['number'])
                except ValueError as exc:
                    raise ValueError(f'第 {index} 行版本标题无效，{exc}') from exc
                if file_version and (version or number != file_version):
                    raise ValueError(f'V{file_version} 文件应只包含该版本的日志，请核对文件名和标题')
                if version:
                    add(version, lines)
                version = number
                lines = [heading['inline']] if heading['inline'] else []
            else:
                if not version:
                    if not file_version:
                        raise ValueError(f'第 {index} 行缺少版本标题，请先单独写一行 V5.0.7')
                    version = file_version
                lines.append(line)
        if version or file_version:
            add(version or file_version, lines)

    parse(text)
    for file in files:
        if (not isinstance(file, dict) or set(file) != {'name', 'text'}
                or not isinstance(file['name'], str) or not isinstance(file['text'], str)):
            raise ValueError('日志文件内容无效')
        match = _NOTES_FILENAME.fullmatch(file['name'])
        if not match:
            raise ValueError('请使用 V5.0.7-release-notes.txt 或 V5.0.7.txt 格式的文件名')
        parse(file['text'].removeprefix('\ufeff'), canonical_version(match[1]))
    if not entries:
        raise ValueError('请先粘贴分版本的更新日志或选择日志文件')
    return entries


def read_json(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError('版本资料过大')
    return json.loads(raw.decode('utf-8-sig'))


class UpdateRepository:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self._lock = threading.RLock()

    def _version_dir(self, version):
        version = canonical_version(version)
        return safe_child(self.root, 'versions/' + version)

    def release(self, version):
        version = canonical_version(version)
        try:
            data = read_json(self._version_dir(version) / 'release.json')
        except FileNotFoundError as exc:
            raise FileNotFoundError(f'服务器未存档 V{version}，请先发布该版本程序包') from exc
        if (not isinstance(data, dict) or data.get('schema') != 1 or data.get('app') != APP_ID
                or data.get('version') != version or not isinstance(data.get('notes'), str)
                or not isinstance(data.get('archive'), dict)):
            raise ValueError(f'V{version} 的版本资料无效')
        notes_file = self._version_dir(version) / 'notes.json'
        if notes_file.is_file():
            edited = read_json(notes_file)
            if (not isinstance(edited, dict) or not isinstance(edited.get('notes'), str)
                    or len(edited['notes']) > 50000):
                raise ValueError(f'V{version} 的更新日志格式无效')
            data = dict(data, notes=edited['notes'])
        channel_file = self._version_dir(version) / 'channel.json'
        channel = read_json(channel_file).get('channel') if channel_file.is_file() else data.get('channel', 'stable')
        data = dict(data, channel=release_channel(channel))
        return data

    def notes(self, version):
        release = self.release(version)
        return dict(version=release['version'], notes=release['notes'],
                    channel=release['channel'],
                    revision=hashlib.sha256(release['notes'].encode('utf-8')).hexdigest())

    def set_notes(self, version, notes, *, expected_revision=None):
        version = canonical_version(version)
        if not isinstance(notes, str) or len(notes) > 50000 or '\x00' in notes:
            raise ValueError('更新日志必须是最多50000字的文本')
        with self._lock, configuration_lock(self.root / '.notes'):
            current = self.notes(version)
            if expected_revision is not None and expected_revision != current['revision']:
                raise ValueError('其他窗口已修改该版本日志，请刷新后再保存')
            write_json(self._version_dir(version) / 'notes.json',
                       dict(schema=1, notes=notes, updated_at=datetime.now(timezone.utc).isoformat()))
            return self.notes(version)

    def preview_notes_batch(self, text='', files=None):
        entries = parse_notes_batch(text, [] if files is None else files)
        with self._lock:
            return [dict(self.notes(version), new_notes=notes) for version, notes in entries.items()]

    def set_notes_batch(self, text='', files=None, *, expected_revisions):
        entries = parse_notes_batch(text, [] if files is None else files)
        if not isinstance(expected_revisions, dict) or expected_revisions.keys() != entries.keys():
            raise ValueError('请先预览全部版本，确认后再批量保存')
        with self._lock, configuration_lock(self.root / '.notes'):
            pending, unchanged = [], []
            for version, notes in entries.items():
                current = self.notes(version)
                if current['revision'] != expected_revisions[version]:
                    raise ValueError(f'V{version} 的日志已被修改，本批未保存，请重新预览')
                if current['notes'] == notes:
                    unchanged.append(version)
                    continue
                path = self._version_dir(version) / 'notes.json'
                previous = path.read_bytes() if path.exists() else None
                pending.append((version, path, previous))

            # Keep the original per-version override format. As with promote(),
            # restore all preceding writes if a later file cannot be replaced.
            written = []
            try:
                timestamp = datetime.now(timezone.utc).isoformat()
                for version, path, previous in pending:
                    write_json(path, dict(schema=1, notes=entries[version], updated_at=timestamp))
                    written.append((path, previous))
                items = [self.notes(version) for version in entries]
            except (OSError, ValueError, KeyError):
                for path, previous in reversed(written):
                    if previous is None:
                        path.unlink(missing_ok=True)
                    else:
                        atomic_write(path, previous)
                raise
            return dict(items=items, saved_versions=[v for v, _, _ in pending], unchanged_versions=unchanged)

    def _package_directory(self, target, base, notes):
        # Include the file policy in the cache key so previously issued unsafe
        # packages are not reused. Keep the existing flat cache layout and URLs.
        directory = safe_child(self._version_dir(target), 'packages/' + base)
        digest = hashlib.sha256((PACKAGE_CACHE_POLICY + '\x00' + notes).encode('utf-8')).hexdigest()[:16]
        return safe_child(directory, 'notes_' + digest)

    def versions(self, channel=None):
        if channel is not None:
            release_channel(channel)
        directory = self.root / 'versions'
        if not directory.exists():
            return []
        result = []
        for child in directory.iterdir():
            if not child.is_dir() or not re.fullmatch(r'\d{1,4}(?:\.\d{1,4}){1,3}', child.name):
                continue
            if (child / 'release.json').is_file():
                row = self.release(child.name)
                if channel == 'stable' and row['channel'] != 'stable':
                    continue
                result.append({key: row[key] for key in ('version', 'notes', 'published_at', 'file_count', 'channel')})
        return sorted(result, key=lambda row: version_key(row['version']), reverse=True)

    def latest_version(self, channel='stable'):
        release_channel(channel)
        if channel == 'beta':
            candidates = []
            for name in ('latest-beta.json', 'latest.json'):
                try:
                    version = canonical_version(read_json(self.root / name)['version'])
                    row = self.release(version)
                    if name == 'latest-beta.json' or row['channel'] == 'stable':
                        candidates.append(version)
                except FileNotFoundError:
                    pass
            if candidates:
                return max(candidates, key=version_key)
            rows = self.versions()
            if not rows:
                raise FileNotFoundError('服务器尚未发布客户端版本')
            return rows[0]['version']
        try:
            pointer = read_json(self.root / 'latest.json')
            version = canonical_version(pointer['version'])
            if self.release(version)['channel'] != 'stable':
                raise FileNotFoundError('正式版指向了测试版')
        except FileNotFoundError:
            versions = self.versions('stable')
            if not versions:
                raise FileNotFoundError('服务器尚未发布正式版，请先在本机 updates 页面将测试版转为正式版')
            version = versions[0]['version']
        self.release(version)
        return version

    def activate(self, version, channel=None, *, only_if_newer=False):
        with self._lock, configuration_lock(self.root / '.channels'):
            return self._activate_locked(version, channel, only_if_newer=only_if_newer)

    def _activate_locked(self, version, channel, *, only_if_newer):
        version = canonical_version(version)
        row = self.release(version)
        channel = release_channel(channel or row['channel'])
        if channel == 'stable' and row['channel'] != 'stable':
            raise ValueError('请先将测试版转为正式版')
        if only_if_newer:
            try:
                latest = self.latest_version(channel)
            except FileNotFoundError:
                latest = None
            if latest and version_key(latest) > version_key(version):
                return {'active_version': latest, 'channel': channel}
        name = 'latest.json' if channel == 'stable' else 'latest-beta.json'
        write_json(self.root / name, {'schema': 1, 'app': APP_ID, 'version': version})
        return {'active_version': version, 'channel': channel}

    def promote(self, version, *, expected_revision=None):
        version = canonical_version(version)
        with self._lock, configuration_lock(self.root / '.channels'), configuration_lock(self.root / '.notes'):
            current = self.notes(version)
            if expected_revision is not None and current['revision'] != expected_revision:
                raise ValueError('更新日志已被修改，请刷新后再转为正式版')
            if current['channel'] == 'stable':
                return dict(current, promoted_versions=[])
            cutoff = version_key(version)
            # versions() is newest first. Write the chosen release last, then
            # advance the recommendation once, leaving issued packages intact.
            promoted = [row['version'] for row in reversed(self.versions())
                        if row['channel'] == 'beta' and version_key(row['version']) <= cutoff]
            marker = {'channel': 'stable', 'promoted_at': datetime.now(timezone.utc).isoformat()}
            written = []
            try:
                for number in promoted:
                    path = self._version_dir(number) / 'channel.json'
                    previous = path.read_bytes() if path.exists() else None
                    write_json(path, marker)
                    written.append((path, previous))
                self._activate_locked(version, 'stable', only_if_newer=True)
            except (OSError, ValueError, KeyError):
                for path, previous in reversed(written):
                    if previous is None:
                        path.unlink(missing_ok=True)
                    else:
                        atomic_write(path, previous)
                raise
            return dict(current, channel='stable', promoted_versions=promoted)

    def publish(self, client, *, notes='', activate=True, warm_cache=True, channel=None):
        client = Path(client).resolve()
        if not (client / VERSION_FILE).is_file() or client_executable(client) is None:
            raise ValueError('请选择已打包且带 client_version.json 的客户端目录')
        version = canonical_version(installed_version(client))
        channel = release_channel(channel or installed_channel(client))
        if installed_version(client) != version:
            raise ValueError('发布版本号应使用规范格式，例如 5.0.0。旧版 4.45 和 4.46.45 仍可归档')
        if not isinstance(notes, str) or len(notes) > 50000:
            raise ValueError('发布说明格式无效')
        destination = self._version_dir(version)
        previous = self.versions()
        if destination.exists() or any(version_key(row['version']) == version_key(version) for row in previous):
            raise ValueError(f'V{version} 已存档，不能覆盖；修改程序后请使用新的版本号')
        rows = list(inventory(client).values())
        if len(rows) > MAX_FILES or sum(row['size'] for row in rows) > MAX_PACKAGE_BYTES:
            raise ValueError('版本程序包过大')
        if any(Path(row['path']).suffix.lower() in {'.db', '.sqlite', '.sqlite3', '.dpapi'} for row in rows):
            raise ValueError('版本程序包不能包含数据库或账号库')
        versions = safe_child(self.root, 'versions')
        versions.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix='.publishing-', dir=versions))
        try:
            archive = temporary / 'program.zip'
            with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
                bundle.writestr('archive.json', json.dumps({'schema': 1, 'app': APP_ID,
                    'version': version, 'files': rows}, ensure_ascii=False))
                for row in rows:
                    bundle.write(client / row['path'], 'files/' + row['path'])
            release = {'schema': 1, 'app': APP_ID, 'version': version, 'notes': notes, 'channel': channel,
                       'published_at': datetime.now(timezone.utc).isoformat(), 'file_count': len(rows),
                       'archive': {'size': archive.stat().st_size, 'sha256': file_hash(archive)}}
            if archive.stat().st_size > MAX_PACKAGE_BYTES:
                raise ValueError('压缩版本程序包超过 2 GiB')
            write_json(temporary / 'release.json', release)
            # Verify the snapshot before making this immutable version visible.
            with tempfile.TemporaryDirectory(prefix='verify-', dir=temporary) as verify:
                self._extract_snapshot(temporary, release, Path(verify))
            temporary.rename(destination)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        # Warm the newest upgrade and rollback pair; older pairs are cached on demand.
        if previous and warm_cache:
            base = previous[0]['version']
            self.manifest(base, version)
            self.manifest(version, base)
        if activate:
            self.activate(version, channel)
        return release

    def _extract_snapshot(self, directory, release, destination):
        archive = directory / 'program.zip'
        expected = release['archive']
        if archive.stat().st_size != expected['size'] or file_hash(archive) != expected['sha256']:
            raise ValueError(f"V{release['version']} 存档包校验失败")
        with zipfile.ZipFile(archive) as bundle:
            info = bundle.getinfo('archive.json')
            if info.file_size > MAX_MANIFEST_BYTES:
                raise ValueError('存档清单过大')
            data = json.loads(bundle.read(info).decode('utf-8-sig'))
            if data.get('app') != APP_ID or data.get('version') != release['version']:
                raise ValueError('存档内容与版本资料不一致')
            rows = data.get('files')
            if not isinstance(rows, list) or not rows or len(rows) > MAX_FILES:
                raise ValueError('存档文件列表无效')
            names, total = set(), 0
            for row in rows:
                relative = managed_path(row['path'])
                size = row['size']
                if (relative.casefold() in names or isinstance(size, bool) or not isinstance(size, int)
                        or size < 0 or not re.fullmatch('[0-9a-f]{64}', row['sha256'])):
                    raise ValueError('存档文件元数据无效')
                names.add(relative.casefold())
                total += size
            expected_names = {'archive.json'} | {'files/' + row['path'] for row in rows}
            if (total > MAX_PACKAGE_BYTES or len(bundle.infolist()) != len(expected_names)
                    or set(bundle.namelist()) != expected_names):
                raise ValueError('存档含未声明或重复的文件')
            for row in rows:
                info = bundle.getinfo('files/' + row['path'])
                if info.file_size != row['size']:
                    raise ValueError('存档文件大小不一致')
                target = safe_child(destination, row['path'])
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                with bundle.open(info) as source, target.open('xb') as output:
                    for chunk in iter(lambda: source.read(1024 * 1024), b''):
                        output.write(chunk)
                        digest.update(chunk)
                if digest.hexdigest() != row['sha256']:
                    raise ValueError(f"存档文件校验失败：{row['path']}")
        if installed_version(destination, fallback='0.0') != release['version']:
            raise ValueError('存档版本文件不一致')

    def manifest(self, current=None, target=None, *, channel=None):
        with self._lock:
            target = canonical_version(target or self.latest_version(channel or 'stable'))
            release = self.release(target)
            if channel is not None:
                release_channel(channel)
                if channel == 'stable' and release['channel'] != 'stable':
                    raise FileNotFoundError('此版本尚未转为正式版，请选择测试版通道')
            if current is None:
                # Legacy clients can use the same URL without a current parameter.
                older = [row['version'] for row in self.versions() if version_key(row['version']) < version_key(target)]
                current = older[0] if older else target
            current = canonical_version(current)
            if version_key(current) == version_key(target):
                return {'schema': 1, 'app': APP_ID, 'status': 'current', 'version': target,
                        'notes': release['notes']}
            try:
                self.release(current)
            except FileNotFoundError as exc:
                raise FileNotFoundError(f'服务器未存档当前版本 V{current}，无法生成增量包。'
                    f'请使用完整客户端 ZIP 升级，或将原版 V{current}.zip 放入 client_versions 补齐存档。') from exc
            pair = self._package_directory(target, current, release['notes'])
            if not pair.exists():
                work_root = safe_child(self.root, '.work')
                work_root.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix='delta-', dir=work_root) as temporary:
                    work = Path(temporary)
                    package_name = f'{APP_ID}_{current}_to_{target}.zip'
                    self._build_archive_delta(current, target, work / 'package', release['notes'])
                    index_path = work / 'package/latest.json'
                    index = read_json(index_path)
                    index['package']['url'] = f"/api/updates/packages/{target}/{current}/{index['package']['sha256']}.zip"
                    write_json(index_path, index)
                    pair.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        (work / 'package').rename(pair)
                    except OSError:
                        # Another server/publisher process completed this exact pair.
                        if not (pair / 'latest.json').is_file():
                            raise
            manifest = read_manifest((pair / 'latest.json').read_bytes())
            if manifest['base_version'] != current or manifest['version'] != target:
                raise ValueError('缓存的增量包版本不一致')
            if manifest.get('notes', '') != release['notes']:
                raise ValueError('更新日志缓存标识冲突，请重新保存日志')
            self.package(target, current, expected_hash=manifest['package']['sha256'])
            return manifest

    def _snapshot_inventory(self, version):
        """Read a verified snapshot without extracting unchanged assets to disk."""
        directory, release = self._version_dir(version), self.release(version)
        path, expected = directory / 'program.zip', release['archive']
        if path.stat().st_size != expected['size'] or file_hash(path) != expected['sha256']:
            raise ValueError(f'V{version} 存档包校验失败')
        with zipfile.ZipFile(path) as bundle:
            info = bundle.getinfo('archive.json')
            if info.file_size > MAX_MANIFEST_BYTES:
                raise ValueError('存档清单过大')
            data = json.loads(bundle.read(info).decode('utf-8-sig'))
            if data.get('app') != APP_ID or data.get('version') != version:
                raise ValueError('存档版本资料无效')
            rows = data.get('files')
            if not isinstance(rows, list) or not rows or len(rows) > MAX_FILES:
                raise ValueError('存档文件列表无效')
            result, folded, total = {}, set(), 0
            for row in rows:
                name = managed_path(row['path'])
                size = row['size']
                if (name.casefold() in folded or isinstance(size, bool) or not isinstance(size, int)
                        or size < 0 or not re.fullmatch('[0-9a-f]{64}', row['sha256'])):
                    raise ValueError('存档文件元数据无效')
                if bundle.getinfo('files/' + name).file_size != size:
                    raise ValueError('存档文件大小不一致')
                folded.add(name.casefold()); total += size; result[name] = row
            names = {'archive.json'} | {'files/' + name for name in result}
            if total > MAX_PACKAGE_BYTES or len(bundle.infolist()) != len(names) or set(bundle.namelist()) != names:
                raise ValueError('存档含未声明或重复文件')
        return result

    def _build_archive_delta(self, base, target, output, notes):
        old, new = delta_inventory(self._snapshot_inventory(base)), delta_inventory(self._snapshot_inventory(target))
        old_folded = {name.casefold(): name for name in old}
        if any(name.casefold() in old_folded and old_folded[name.casefold()] != name for name in new):
            raise ValueError('增量包不支持仅修改文件名大小写')
        files = [dict(row, previous_sha256=old[name]['sha256'] if name in old else None)
                 for name, row in new.items() if name.casefold() == INSTALLER_PATH
                 or name not in old or row['sha256'] != old[name]['sha256']]
        deleted = [dict(path=name, previous_sha256=row['sha256']) for name, row in old.items() if name not in new]
        manifest = validate_manifest(dict(schema=1, app=APP_ID, version=target, base_version=base,
            published_at=datetime.now(timezone.utc).isoformat(), notes=notes, files=files, delete=deleted,
            **({'rollback': True} if version_key(target) < version_key(base) else {})))
        output.mkdir()
        name = f'{APP_ID}_{base}_to_{target}.zip'
        package = output / name
        with zipfile.ZipFile(self._version_dir(target) / 'program.zip') as source, \
             zipfile.ZipFile(package, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
            bundle.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
            for row in files:
                digest = hashlib.sha256()
                with source.open('files/' + row['path']) as incoming, bundle.open('files/' + row['path'], 'w') as outgoing:
                    for chunk in iter(lambda: incoming.read(1024 * 1024), b''):
                        digest.update(chunk); outgoing.write(chunk)
                if digest.hexdigest() != row['sha256']:
                    raise ValueError('存档中的更新文件校验失败')
        manifest['package'] = dict(url=name, size=package.stat().st_size, sha256=file_hash(package))
        write_json(output / 'latest.json', validate_manifest(manifest))
        (output / (name + '.sha256')).write_text(f"{manifest['package']['sha256']}  {name}\n", encoding='ascii')

    def package(self, target, base, expected_hash=None):
        target, base = canonical_version(target), canonical_version(base)
        self.release(target)
        self.release(base)
        legacy = safe_child(self._version_dir(target), 'packages/' + base)
        directory = self._package_directory(target, base, self.release(target)['notes'])
        if expected_hash is not None:
            candidates = [legacy, *sorted(legacy.glob('notes_*'))]
            directory = next((path for path in candidates if (path / 'latest.json').is_file()
                and read_json(path / 'latest.json').get('package', {}).get('sha256') == expected_hash), None)
            if directory is None:
                raise FileNotFoundError('所请求的增量包校验标识不存在，请重新检查更新')
        manifest = read_manifest((directory / 'latest.json').read_bytes())
        if expected_hash is not None and expected_hash != manifest['package']['sha256']:
            raise FileNotFoundError('所请求的增量包校验标识不存在，请重新检查更新')
        package = safe_child(directory, f'{APP_ID}_{base}_to_{target}.zip')
        if package.stat().st_size != manifest['package']['size'] or file_hash(package) != manifest['package']['sha256']:
            raise ValueError('服务器增量包校验失败，请重新生成该缓存')
        return package


def main():
    parser = argparse.ArgumentParser(description='按版本保存客户端程序包，保留旧版本以供增量升级与回退')
    parser.add_argument('--repository', type=Path, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--publish-client', type=Path)
    action.add_argument('--activate-version')
    parser.add_argument('--notes', default='程序与资源更新')
    parser.add_argument('--notes-file', type=Path)
    parser.add_argument('--no-activate', action='store_true')
    parser.add_argument('--channel', choices=('stable', 'beta'))
    args = parser.parse_args()
    repository = UpdateRepository(args.repository)
    result = repository.publish(args.publish_client, notes=args.notes_file.read_text(encoding='utf-8-sig')
        if args.notes_file else args.notes, activate=not args.no_activate, channel=args.channel) if args.publish_client else repository.activate(args.activate_version, args.channel)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
