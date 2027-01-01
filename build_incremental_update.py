"""Build a base-version-specific ZIP containing only changed client files."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import zipfile

from app_update import (APP_ID, APP_VERSION, VERSION_FILE, file_hash, installed_version,
                        managed_path, validate_manifest, version_key, write_json, client_executable)


# These modules are imported from the frozen EXE. Older updaters deliberately
# reject their loose root copies, including attempts to delete such copies.
FROZEN_MODULE_FILES = frozenset({'account_tickets.py'})
INSTALLER_PATH = '_internal/apply_incremental_update.ps1'


def delta_inventory(rows):
    return {name: row for name, row in rows.items() if name.casefold() not in FROZEN_MODULE_FILES}


def inventory(root):
    root = Path(root).resolve()
    result, names = {}, set()
    for path in sorted(root.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        try:
            managed_path(relative)
        except ValueError:
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError(f'发布文件不能使用符号链接：{relative}')
        if relative.casefold() in names:
            raise ValueError(f'发布目录存在大小写冲突：{relative}')
        names.add(relative.casefold())
        result[relative] = {'path': relative, 'size': path.stat().st_size, 'sha256': file_hash(path)}
    return result


def build_update(base, target, output, *, base_version=None, notes='', package_url=None, allow_downgrade=False):
    base, target, output = Path(base).resolve(), Path(target).resolve(), Path(output).resolve()
    if base == target or not base.is_dir() or not target.is_dir():
        raise ValueError('请指定两个不同的客户端发布目录')
    if output.is_relative_to(base) or output.is_relative_to(target):
        raise ValueError('增量包输出目录必须位于客户端目录之外')
    version = installed_version(target, fallback=APP_VERSION)
    if not (target / VERSION_FILE).is_file():
        raise ValueError('新版客户端缺少 client_version.json，请先完成客户端打包')
    if not (base / VERSION_FILE).exists() and base_version is None:
        raise ValueError('旧客户端无版本文件，请使用 --base-version 明确指定旧版版本号')
    previous_version = installed_version(base, fallback=base_version or APP_VERSION)
    rollback = version_key(version) < version_key(previous_version)
    if rollback and not allow_downgrade:
        raise ValueError('生成低版本回退包需要显式指定 --allow-downgrade')
    if base_version is not None and version_key(base_version) != version_key(previous_version):
        raise ValueError('--base-version 与旧客户端版本文件不一致')
    for root in (base, target):
        if client_executable(root) is None:
            raise ValueError('请选择包含自动黎明界主程序的客户端目录')
    old, new = delta_inventory(inventory(base)), delta_inventory(inventory(target))
    old_folded = {path.casefold(): path for path in old}
    if any(path.casefold() in old_folded and old_folded[path.casefold()] != path for path in new):
        raise ValueError('增量包不支持仅修改文件名大小写，请保持发布路径一致')
    files, deleted = [], []
    for path, row in new.items():
        previous = old.get(path)
        # A delta must also bootstrap managers released without an embedded
        # installer. Ship the verified worker even when its bytes are unchanged.
        if path.casefold() == INSTALLER_PATH or previous is None or previous['sha256'] != row['sha256']:
            files.append(dict(row, previous_sha256=previous['sha256'] if previous else None))
    for path, row in old.items():
        if path not in new:
            deleted.append({'path': path, 'previous_sha256': row['sha256']})
    manifest = validate_manifest({'schema': 1, 'app': APP_ID, 'version': version,
        'base_version': previous_version, 'published_at': datetime.now(timezone.utc).isoformat(),
        'notes': notes, 'files': files, 'delete': deleted, **({'rollback': True} if rollback else {})})
    package_name = f'{APP_ID}_{previous_version}_to_{version}.zip'
    # Fresh directories prevent replacing an already published package by accident.
    output.mkdir(parents=True, exist_ok=False)
    package = output / package_name
    with zipfile.ZipFile(package, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        for row in files:
            archive.write(target / row['path'], 'files/' + row['path'])
    # Reopen and verify the packaged bytes, detecting changes during a build.
    with zipfile.ZipFile(package) as archive:
        import hashlib
        for row in files:
            with archive.open('files/' + row['path']) as stream:
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            if digest.hexdigest() != row['sha256']:
                raise ValueError(f"打包期间文件发生变化，请重新生成：{row['path']}")
    manifest['package'] = {'url': package_url or package_name, 'size': package.stat().st_size,
                           'sha256': file_hash(package)}
    write_json(output / 'latest.json', validate_manifest(manifest))
    (output / (package_name + '.sha256')).write_text(
        f"{manifest['package']['sha256']}  {package_name}\n", encoding='ascii')
    return {'version': version, 'base_version': previous_version, 'changed': len(files),
            'deleted': len(deleted), 'download_bytes': package.stat().st_size, 'package': str(package)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, required=True, help='旧发布包的 client 目录')
    parser.add_argument('--target', type=Path, required=True, help='新发布包的 client 目录')
    parser.add_argument('--output', type=Path, required=True, help='全新的输出目录')
    parser.add_argument('--base-version', help='V4.35 等旧包无版本文件时，填写 4.35')
    parser.add_argument('--notes', default='程序与资源更新')
    parser.add_argument('--notes-file', type=Path)
    parser.add_argument('--package-url', help='可选的下载地址，默认与 latest.json 同目录')
    parser.add_argument('--allow-downgrade', action='store_true', help='允许生成明确标记的低版本回退包')
    args = parser.parse_args()
    result = build_update(args.base, args.target, args.output, base_version=args.base_version,
        notes=args.notes_file.read_text(encoding='utf-8-sig') if args.notes_file else args.notes,
        package_url=args.package_url, allow_downgrade=args.allow_downgrade)
    print(json.dumps(result, ensure_ascii=False, indent=2))
