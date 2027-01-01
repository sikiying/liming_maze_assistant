"""Server-local, portable storage settings shared by serving and publishing."""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_SETTINGS = dict(schema=1, versions_dir='client_versions', updates_dir='updates',
                        auto_import=True, auto_activate_latest=True, scan_interval_seconds=10)


def server_settings(app_dir, *, settings_file=None, updates=None, versions=None, environ=None):
    app_dir = Path(app_dir).resolve()
    env = os.environ if environ is None else environ

    def local_path(value):
        if not isinstance(value, (str, Path)) or not str(value).strip() or '\x00' in str(value):
            raise ValueError('服务端目录设置必须是非空路径')
        path = Path(str(value).strip()).expanduser()
        return (path if path.is_absolute() else app_dir / path).resolve()

    path = local_path(settings_file) if settings_file is not None else app_dir / 'server_settings.json'
    values = dict(DEFAULT_SETTINGS)
    if path.exists():
        if path.stat().st_size > 65536:
            raise ValueError('server_settings.json 超过64 KiB')
        loaded = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(loaded, dict) or set(loaded) - set(DEFAULT_SETTINGS) or loaded.get('schema', 1) != 1:
            raise ValueError('server_settings.json 格式或字段无效')
        values.update(loaded)
    elif settings_file is not None:
        raise ValueError('指定的服务端设置文件不存在')
    for name in ('auto_import', 'auto_activate_latest'):
        if not isinstance(values[name], bool):
            raise ValueError(f'{name} 必须是 true 或 false')
    interval = values['scan_interval_seconds']
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not 1 <= interval <= 3600:
        raise ValueError('扫描间隔必须为1～3600秒')
    values['updates_dir'] = local_path(updates or env.get('LIMING_UPDATES_DIR') or values['updates_dir'])
    values['versions_dir'] = local_path(versions or env.get('LIMING_VERSIONS_DIR') or values['versions_dir'])
    source, cache = values['versions_dir'], values['updates_dir']
    if source == cache or source.is_relative_to(cache) or cache.is_relative_to(source):
        raise ValueError('客户端版本投放目录与程序存档目录必须分开')
    values['settings_file'] = path
    return values
