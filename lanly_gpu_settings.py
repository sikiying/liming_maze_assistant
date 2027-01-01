"""One atomic GPU preference shared by every local assistant and manager."""
from __future__ import annotations

import json
from pathlib import Path
import time

from runtime_support import atomic_json, configuration_lock


class SharedLanlyGpuSettings:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / 'config' / 'lanly_gpu.json'
        self.lock_dir = self.root / 'data' / 'lanly109' / 'shared-settings-lock'

    def _read_file(self, *, retry=True):
        # Windows can briefly reject an open while another process publishes
        # its atomic replacement. Retry that sharing conflict, not bad JSON.
        for attempt in range(6):
            try:
                with self.path.open('rb') as stream:
                    raw = stream.read(4097)
                break
            except PermissionError:
                if not retry or attempt == 5:
                    raise
                time.sleep(.01 * (2 ** attempt))
        if len(raw) > 4096:
            raise ValueError('全局 GPU 设置文件过大，原文件已保留')
        try:
            value = json.loads(raw.decode('utf-8-sig'))
        except (UnicodeError, ValueError) as exc:
            raise ValueError('全局 GPU 设置格式无效，原文件已保留') from exc
        if (not isinstance(value, dict) or type(value.get('schemaVersion')) is not int
                or value['schemaVersion'] != 1 or type(value.get('useGpu')) is not bool):
            raise ValueError('全局 GPU 设置格式无效，原文件已保留')
        return value['useGpu']

    def _legacy_value(self):
        # Migrate the previous common saved preference once. Device caches
        # cannot override the shared preference after it has been created.
        for path in (self.root / 'config' / 'system.json', self.root / 'liming_maze_config.json',
                     self.root / 'config.json'):
            try:
                with path.open('rb') as stream:
                    raw = stream.read(16 * 1024 * 1024 + 1)
                if len(raw) > 16 * 1024 * 1024:
                    continue
                value = json.loads(raw.decode('utf-8-sig'))
                monitor = value.get('monitor', {}) if isinstance(value, dict) else {}
                enabled = monitor.get('lanly_use_gpu') if isinstance(monitor, dict) else None
                if type(enabled) is bool:
                    return enabled
            except (OSError, UnicodeError, ValueError):
                continue
        return False

    def ensure(self):
        # Windows' ordinary read handles do not share DELETE access, so an
        # open reader can prevent atomic replacement. Serialize the short read
        # with writers too instead of exhausting rename retries under polling.
        with configuration_lock(self.lock_dir):
            try:
                return self._read_file()
            except FileNotFoundError:
                enabled = self._legacy_value()
                atomic_json(self.path, {'schemaVersion': 1, 'useGpu': enabled})
                return enabled

    def read(self):
        return self.ensure()

    def poll(self):
        """Read a published preference without waiting for a writer."""
        with configuration_lock(self.lock_dir, timeout=0):
            return self._read_file(retry=False)

    def set(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('GPU 推理设置应为开启或关闭')
        with configuration_lock(self.lock_dir):
            # A damaged file should be repaired explicitly instead of being
            # silently replaced by an incidental checkbox click.
            if self.path.exists():
                self._read_file()
            atomic_json(self.path, {'schemaVersion': 1, 'useGpu': enabled})
        return enabled
