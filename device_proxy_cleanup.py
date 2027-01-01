"""Explicit cleanup of one captured ADB target; never use an implicit device."""
from __future__ import annotations

from runtime_support import DeviceSessionLease


ANDROID_PROXY_KEYS = ('http_proxy', 'global_http_proxy_host', 'global_http_proxy_port',
                      'global_http_proxy_exclusion_list', 'global_proxy_pac_url')


def _run(adb, arguments, *, timeout=6):
    result = adb.run(arguments, timeout=timeout)
    # The standalone manager returns text; the assistant returns CompletedProcess.
    if isinstance(result, str):
        return result
    if getattr(result, 'returncode', 1):
        raise RuntimeError(((getattr(result, 'stderr', '') or '') +
                            (getattr(result, 'stdout', '') or '')).strip() or 'ADB操作失败')
    return result.stdout or ''


def clear_idle_device_proxy(adb, serial):
    """Acquire the device lease before deleting proxy keys and rebooting it."""
    target = str(serial or '').strip()
    if not target:
        raise ValueError('缺少目标设备，未清除任何代理')
    lease = DeviceSessionLease(target)
    try:
        online = dict(adb.devices())
        if online.get(target) != 'device':
            raise RuntimeError('目标设备不在线，未清除代理：' + target)
        failures = []
        for key in ANDROID_PROXY_KEYS:
            try:
                _run(adb, ['-s', target, 'shell', 'settings', 'delete', 'global', key])
            except (RuntimeError, OSError) as exc:
                failures.append(key + ': ' + str(exc))
        if failures:
            raise RuntimeError('；'.join(failures))
        # Only the assistant proxy's device-side reverse mapping is removed.
        # An already absent mapping must not prevent verified proxy cleanup.
        try:
            _run(adb, ['-s', target, 'reverse', '--remove', 'tcp:8766'])
        except (RuntimeError, OSError):
            pass
        for key in ANDROID_PROXY_KEYS:
            value = _run(adb, ['-s', target, 'shell', 'settings', 'get', 'global', key]).strip().lower()
            if value not in ('', 'null', ':0', '0.0.0.0:0', 'localhost:0') and not value.startswith('no value for '):
                raise RuntimeError('代理清除后校验失败：' + key)
        _run(adb, ['-s', target, 'reboot'], timeout=8)
        return '已清除代理并重启当前设备：' + target
    finally:
        lease.close()
