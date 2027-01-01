"""One per-user Documents folder with restart-safe, copy-once legacy migration."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
import uuid

from runtime_support import atomic_json, configuration_lock
from config_sections import CONFIG_SECTION_FILES, CONFIG_SECTION_KEYS


def documents_directory():
    if os.name == 'nt':
        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer) == 0 and buffer.value:
            return Path(buffer.value).resolve()
    return Path.home() / 'Documents'


def user_data_directory():
    override = os.environ.get('LIMING_MAZE_USER_DATA_DIR', '').strip()
    return Path(override).expanduser().resolve() if override else documents_directory() / 'LmjAutoManage'


def legacy_home_directory():
    override = os.environ.get('LIMING_MAZE_LEGACY_HOME', '').strip()
    return Path(override).expanduser().resolve() if override else Path.home() / '.liming_maze_assistant'


def _linked(path):
    return path.is_symlink() or bool(getattr(path.stat(), 'st_file_attributes', 0) & 0x400)


def _files(folder):
    if not folder.is_dir() or _linked(folder):
        return
    for directory, directories, filenames in os.walk(folder, followlinks=False):
        current = Path(directory)
        directories[:] = [name for name in directories if not _linked(current / name)
                          and name not in {'managed_instances', '__pycache__', '.updates'}]
        for name in filenames:
            file = current / name
            if (not name.endswith(('.lock', '.tmp', '.part')) and not name.startswith('command.')
                    and not _linked(file)):
                yield file


def _copy_missing(source, destination, transform=None):
    if destination.exists():
        return False
    if not source.is_file() or _linked(source):
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name('.migrate-' + uuid.uuid4().hex + '.tmp')
    try:
        shutil.copy2(source, temporary)
        if transform is not None:
            transform(temporary)
        try:
            # Publish complete bytes without replacing a file another assistant
            # may have created while this source was being copied.
            if os.name == 'nt':
                temporary.rename(destination)
            else:
                os.link(temporary, destination)
        except FileExistsError:
            return False
        return True
    finally:
        temporary.unlink(missing_ok=True)


def _source_key(source):
    return hashlib.sha256(os.path.normcase(str(source.resolve())).encode('utf-8')).hexdigest()


def _migrate_source(source, destination, *, state, label):
    source = Path(source).resolve()
    key = _source_key(source)
    if key in state['sources'] or not source.is_dir() or source == destination:
        return
    copied = 0
    def normalize_progress(path):
        if path.suffix != '.tmp':
            return
        try:
            payload = json.loads(path.read_text(encoding='utf-8-sig'))
        except (ValueError, UnicodeError):
            return
        if not isinstance(payload, dict):
            return
        route = payload.get('route_plan', {})
        if not isinstance(route, dict):
            return
        progress = route.get('progress_source', {})
        if not isinstance(progress, dict) or not isinstance(progress.get('file'), str):
            return
        old = Path(progress['file'])
        if old.is_absolute() and old.resolve().is_relative_to(source):
            relative = old.resolve().relative_to(source)
            if relative.parts and relative.parts[0] in ('data', 'logs'):
                progress['file'] = ('logs/labyrinth_progress.json' if old.name == 'labyrinth_progress.json'
                                    else str(destination / relative))
                path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    for folder_name in ('config', 'data', 'logs', 'accounts', 'certificates'):
        folder = source / folder_name
        for file in _files(folder):
            target = destination / folder_name / file.relative_to(folder)
            if not target.resolve().is_relative_to(destination):
                raise ValueError('迁移目标超出用户数据目录，已有文件未覆盖')
            copied += _copy_missing(file, target, normalize_progress if file.suffix.lower() == '.json' else None)
    for filename in ('liming_maze_config.json', 'priwiki_character_names.json', 'hoshino_character_names.json'):
        copied += _copy_missing(source / filename, destination / filename,
                                normalize_progress if filename.endswith('.json') else None)
    state['sources'][key] = dict(path=str(source), kind=label, completed_at=time.time(), copied_files=copied)


def _old_programs(app_dir):
    candidates = []
    for folder in app_dir.parent.iterdir():
        try:
            if folder == app_dir or not folder.is_dir() or _linked(folder):
                continue
            metadata = folder / 'client_version.json'
            if not metadata.is_file() or metadata.stat().st_size > 4096:
                continue
            raw = json.loads(metadata.read_text(encoding='utf-8-sig'))
            if raw.get('app') == 'liming_maze_assistant':
                version = tuple(int(part) for part in str(raw['version']).split('.'))
                candidates.append((version, folder))
        except (OSError, ValueError, KeyError, AttributeError):
            continue
    return [folder for _version, folder in sorted(candidates, key=lambda row: row[0], reverse=True)]


def _has_history(app_dir):
    if (app_dir / 'liming_maze_config.json').is_file() or any(_files(app_dir / 'data')):
        return True
    manifest = app_dir / 'release_config_manifest.json'
    if not manifest.is_file():
        return (app_dir / 'config').is_dir()
    raw = json.loads(manifest.read_text(encoding='utf-8-sig'))
    for name, digest in raw.get('config_sha256', {}).items():
        file = app_dir / 'config' / name
        if file.is_file() and hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            return True
    return False


def _preserve_saved_gpu_before_defaults(app_dir, destination):
    """Do not let a new CPU seed hide an older explicitly saved GPU value."""
    if not (Path(app_dir) / 'config/lanly_gpu.json').is_file():
        return
    if (destination / 'config/lanly_gpu.json').exists():
        return
    if any((destination / relative).is_file() for relative in
           ('config/system.json', 'liming_maze_config.json', 'config.json')):
        from lanly_gpu_settings import SharedLanlyGpuSettings
        SharedLanlyGpuSettings(destination).ensure()


def _materialize_legacy_sections(destination, state):
    """Give explicitly saved single-file values ownership before package seeds.

    Existing split files always win. The once-only record also respects a user
    deleting a section later instead of reviving its stale legacy copy.
    """
    marker_key = 'single_file_sections_v1'
    legacy = destination / 'liming_maze_config.json'
    if marker_key in state or not legacy.is_file() or _linked(legacy):
        return
    if legacy.stat().st_size > 16 * 1024 * 1024:
        raise ValueError('历史单文件配置过大，原文件和已有配置已保留')
    payload = json.loads(legacy.read_text(encoding='utf-8-sig'))
    if not isinstance(payload, dict):
        raise ValueError('历史单文件配置顶层必须是对象，原文件和已有配置已保留')
    materialized = []
    for section, filename in CONFIG_SECTION_FILES.items():
        explicit = {key: payload[key] for key in CONFIG_SECTION_KEYS[section] if key in payload}
        if not explicit:
            continue
        target = destination / 'config' / filename
        if not target.resolve().is_relative_to(destination):
            raise ValueError('迁移目标超出用户数据目录，已有文件未覆盖')
        def write_section(path, values=explicit):
            path.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding='utf-8')
        if _copy_missing(legacy, target, write_section):
            materialized.append(filename)
    state[marker_key] = dict(completed_at=time.time(), materialized=materialized)


def initialize_user_storage(app_dir=None, *, destination=None, legacy_home=None, include_siblings=True):
    """Copy missing data once per old installation, leaving every source intact."""
    destination = Path(destination or user_data_directory()).resolve()
    home_source = Path(legacy_home or legacy_home_directory()).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    marker = destination / 'migration_state.json'
    with configuration_lock(destination / '.migration', timeout=120):
        state = json.loads(marker.read_text(encoding='utf-8-sig')) if marker.exists() else dict(schema=1, sources={})
        if not isinstance(state, dict) or state.get('schema') != 1 or not isinstance(state.get('sources'), dict):
            raise ValueError('历史数据迁移记录无效；原记录和数据已保留')
        original = json.dumps(state, sort_keys=True)
        _migrate_source(home_source, destination, state=state, label='legacy-user-directory')
        if app_dir is not None:
            app_dir = Path(app_dir).resolve()
            _preserve_saved_gpu_before_defaults(app_dir, destination)
            if _source_key(app_dir) not in state['sources'] and _has_history(app_dir):
                _migrate_source(app_dir, destination, state=state, label='application-directory')
            if include_siblings and app_dir.parent.is_dir():
                for source in _old_programs(app_dir):
                    if _source_key(source) not in state['sources'] and _has_history(source):
                        _migrate_source(source, destination, state=state, label='older-version-directory')
            _materialize_legacy_sections(destination, state)
            _preserve_saved_gpu_before_defaults(app_dir, destination)
            _migrate_source(app_dir, destination, state=state, label='application-defaults')
        else:
            _materialize_legacy_sections(destination, state)
        if not marker.exists() or original != json.dumps(state, sort_keys=True):
            atomic_json(marker, state)
    return destination


def credential_file():
    return initialize_user_storage() / 'accounts/native-game.dpapi'
