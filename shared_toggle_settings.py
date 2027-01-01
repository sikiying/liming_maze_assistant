"""Small shared switches stored outside device profiles and public release configs."""
from __future__ import annotations

import json
from pathlib import Path

from runtime_support import atomic_json, configuration_lock


class SharedToggleSettings:
    def __init__(self, root, folder, label, *, default):
        self.path = Path(root) / 'data' / folder / 'settings.json'
        self.label = label
        self.default = default

    def _read_locked(self):
        try:
            with self.path.open('rb') as stream:
                raw = stream.read(4097)
        except FileNotFoundError:
            return self.default
        if len(raw) > 4096:
            raise ValueError(self.label + '设置文件过大，原文件已保留')
        try:
            data = json.loads(raw.decode('utf-8-sig'))
        except (ValueError, RecursionError) as exc:
            raise ValueError(self.label + '设置格式无效，原文件已保留') from exc
        if (not isinstance(data, dict) or type(data.get('schemaVersion')) is not int
                or data['schemaVersion'] != 1 or type(data.get('enabled')) is not bool):
            raise ValueError(self.label + '设置格式无效，原文件已保留')
        return data['enabled']

    def read(self):
        with configuration_lock(self.path.parent):
            return self._read_locked()

    def poll(self):
        """Avoid blocking the running game or account status refresh on writes."""
        with configuration_lock(self.path.parent, timeout=0):
            return self._read_locked()

    def set(self, enabled):
        if type(enabled) is not bool:
            raise ValueError(self.label + '设置应为开启或关闭')
        with configuration_lock(self.path.parent):
            # Never replace an unrecognized settings file on a checkbox click.
            self._read_locked()
            atomic_json(self.path, {'schemaVersion': 1, 'enabled': enabled})
        return enabled


class SharedMuMuIpcSettings(SharedToggleSettings):
    def __init__(self, root):
        super().__init__(root, 'force_mumu_ipc', '强制启用 MuMu IPC', default=True)
