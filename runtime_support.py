"""Persistent crash reports and lifetime management for owned Windows workers."""
from __future__ import annotations

import atexit
from contextlib import contextmanager
from collections import deque
import ctypes
from ctypes import wintypes
from datetime import datetime
import faulthandler
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import threading
import traceback
import time
import weakref
from uuid import uuid4

_diagnostic_stream = None
_diagnostic_path = None


def labyrinth_instance_slug(serial: str) -> str:
    """Return a stable, filesystem-safe namespace for one ADB serial."""
    text = str(serial or "").strip()
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._-") or "device"
    digest = hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:10]
    return f"{safe[:48]}_{digest}"


class RecentLogBuffer:
    """A bounded process-local log snapshot; worker threads never touch Tk."""
    def __init__(self, limit=80, line_limit=1200):
        self._lines = deque(maxlen=limit)
        self._line_limit, self._revision = line_limit, 0
        self._lock = threading.Lock()

    def append(self, line):
        with self._lock:
            self._lines.append(str(line)[:self._line_limit])
            self._revision += 1

    def clear(self):
        with self._lock:
            self._lines.clear()
            self._revision += 1

    def snapshot(self):
        with self._lock:
            return self._revision, list(self._lines)


class ConfigurationBusyError(OSError):
    """Another process owns a shared configuration lock."""


@contextmanager
def configuration_lock(directory, timeout=5):
    """Serialize shared configuration read/modify/write across assistant copies."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / '.configuration.lock').open('a+b') as stream:
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b'0'); stream.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ConfigurationBusyError('另一个助手正在保存配置，请稍后重试')
                time.sleep(.04)
        try:
            yield
        finally:
            if os.name == 'nt':
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def atomic_replace(source, target):
    """Tolerate a Windows reader/rename briefly holding the destination open."""
    for attempt in range(6):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(.01 * (2 ** attempt))


def atomic_write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(".write." + uuid4().hex + ".tmp")
    try:
        if isinstance(value, bytes):
            temporary.write_bytes(value)
        else:
            temporary.write_text(value, encoding="utf-8")
        atomic_replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2))


class DeviceSessionBusy(RuntimeError):
    """Another assistant already controls this Android device."""


class ProcessExitWatch:
    """Observe a specific process without terminating it or reusing its PID."""
    def __init__(self, pid, *, started_before=None):
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
            raise ValueError('助手进程标识无效')
        self.pid = pid
        self._handle = None
        self._finalizer = None
        if os.name == 'nt':
            api = ctypes.WinDLL('kernel32', use_last_error=True)
            api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            api.OpenProcess.restype = wintypes.HANDLE
            api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            api.WaitForSingleObject.restype = wintypes.DWORD
            api.CloseHandle.argtypes = [wintypes.HANDLE]
            api.CloseHandle.restype = wintypes.BOOL
            api.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
            api.GetProcessTimes.restype = wintypes.BOOL
            self._api = api
            self._handle = api.OpenProcess(0x00100000 | 0x1000, False, pid)  # wait + query, never terminate
            if self._handle:
                self._finalizer = weakref.finalize(self, api.CloseHandle, self._handle)
                if started_before is not None:
                    created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
                    if not api.GetProcessTimes(self._handle, ctypes.byref(created), ctypes.byref(ended),
                                               ctypes.byref(kernel), ctypes.byref(user)):
                        raise ctypes.WinError(ctypes.get_last_error())
                    birth = ((created.dwHighDateTime << 32) | created.dwLowDateTime) / 10_000_000 - 11644473600
                    if birth > float(started_before) + 1:
                        self.close()  # PID now belongs to a later, unrelated process.
            elif ctypes.get_last_error() != 87:  # ERROR_INVALID_PARAMETER: already gone
                raise ctypes.WinError(ctypes.get_last_error())

    def exited(self):
        if os.name == 'nt':
            if self._handle is None:
                return True
            result = self._api.WaitForSingleObject(self._handle, 0)
            if result == 0:
                return True
            if result == 258:  # WAIT_TIMEOUT
                return False
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return True
        return False

    def close(self):
        if self._finalizer is not None:
            self._finalizer()
        self._handle = None


class DeviceSessionLease:
    """A process-lifetime device lease, shared across installation folders.

    Windows closes the named kernel object even on a native crash. No stale
    PID/lock file can permanently prevent the user from restarting a device.
    Handles are non-inheritable and may be closed by the cleanup thread.
    """

    def __init__(self, serial: str):
        self.serial = str(serial or "").strip()
        if not self.serial:
            raise ValueError("尚未选择模拟器设备")
        identity = self.serial.lower()
        for prefix in ("localhost:", "[::1]:"):
            if identity.startswith(prefix):
                identity = "127.0.0.1:" + identity[len(prefix):]
                break
        emulator = re.fullmatch(r"emulator-(\d+)", identity)
        if emulator:
            identity = f"127.0.0.1:{int(emulator.group(1)) + 1}"
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        if os.name == "nt":
            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            api.CreateMutexW.restype = wintypes.HANDLE
            api.CloseHandle.argtypes = [wintypes.HANDLE]
            api.CloseHandle.restype = wintypes.BOOL
            ctypes.set_last_error(0)
            handle = api.CreateMutexW(None, False, "Local\\LimingMazeDevice_" + digest)
            error = ctypes.get_last_error()
            if not handle:
                raise ctypes.WinError(error)
            if error == 183:  # ERROR_ALREADY_EXISTS
                api.CloseHandle(handle)
                raise DeviceSessionBusy(f"设备 {self.serial} 已被另一个助手占用，请为每个窗口选择不同的模拟器")
            self._finalizer = weakref.finalize(self, api.CloseHandle, handle)
        else:
            import fcntl
            directory = Path(tempfile.gettempdir()) / "LimingMazeAssistant" / "device_locks"
            directory.mkdir(parents=True, exist_ok=True)
            stream = (directory / (digest + ".lock")).open("a+b")
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                stream.close()
                raise DeviceSessionBusy(f"设备 {self.serial} 已被另一个助手占用") from None
            except BaseException:
                stream.close()
                raise
            self._finalizer = weakref.finalize(self, stream.close)

    def close(self):
        self._finalizer()


class AccountSessionBusy(RuntimeError):
    pass


class AccountSessionLease:
    """Exclude duplicate account logins without persisting account identifiers."""

    def __init__(self, server_id: str, account_id: str):
        identity = hashlib.sha256((str(server_id) + "\0" + str(account_id).strip().casefold()).encode("utf-8")).hexdigest()
        try:
            self._lease = DeviceSessionLease("account-" + identity)
        except DeviceSessionBusy:
            raise AccountSessionBusy("该游戏账号正在另一个助手中使用，请为各模拟器选择不同账号") from None

    def close(self):
        self._lease.close()


def diagnostic_path():
    return _diagnostic_path


def install_runtime_diagnostics(log_dir: Path, role: str = "client"):
    """Keep a real file open for faults that bypass Python exception handlers.

    This runs only at executable/worker entry, never just from importing a module.
    No account configuration, command line, environment dump or locals are logged.
    """
    global _diagnostic_stream, _diagnostic_path
    if _diagnostic_stream is not None:
        return _diagnostic_path
    name = f"crash_{role}_{datetime.now():%Y%m%d_%H%M%S}_{os.getpid()}.log"
    fallback = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "LimingMazeAssistant" / "logs"
    for directory in (Path(log_dir), fallback):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            stream = (directory / name).open("a", encoding="utf-8", buffering=1)
        except OSError:
            continue
        _diagnostic_stream, _diagnostic_path = stream, directory / name
        break
    if _diagnostic_stream is None:
        return None
    stream = _diagnostic_stream
    stream.write(f"role={role} pid={os.getpid()} python={sys.version.split()[0]} "
                 f"bits={struct.calcsize('P') * 8} frozen={bool(getattr(sys, 'frozen', False))}\n")
    # PyInstaller --windowed sets these to None, hiding native-library output.
    if sys.stderr is None:
        sys.stderr = stream
    if sys.stdout is None:
        sys.stdout = stream
    try:
        faulthandler.enable(file=stream, all_threads=True)
    except (OSError, RuntimeError):
        pass
    original_hook, original_thread_hook = sys.excepthook, threading.excepthook

    def exception_hook(kind, value, tb):
        traceback.print_exception(kind, value, tb, file=stream)
        stream.flush()
        if sys.stderr is not stream:
            original_hook(kind, value, tb)

    def thread_hook(args):
        stream.write(f"Unhandled thread exception: {args.thread.name if args.thread else '?'}\n")
        traceback.print_exception(args.exc_type, args.exc_value, args.exc_traceback, file=stream)
        stream.flush()
        if sys.stderr is not stream:
            original_thread_hook(args)

    sys.excepthook, threading.excepthook = exception_hook, thread_hook
    atexit.register(lambda: stream.write("Python exit handlers reached.\n"))
    return _diagnostic_path


class _BasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in
                ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                 "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class OwnedProcessJob:
    """Only assigned worker processes die when this app exits, including a crash."""
    def __init__(self, process_handle):
        if os.name != "nt":
            raise OSError("Windows job objects are unavailable")
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        api.SetInformationJobObject.restype = wintypes.BOOL
        api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        api.AssignProcessToJobObject.restype = wintypes.BOOL
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        self._api, self._handle = api, None
        handle = api.CreateJobObjectW(None, None)  # Unnamed, non-inheritable handle.
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not api.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not api.AssignProcessToJobObject(handle, int(process_handle)):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            api.CloseHandle(handle)
            raise
        self._handle = handle

    def close(self):
        handle, self._handle = self._handle, None
        if handle and not self._api.CloseHandle(handle):
            raise ctypes.WinError(ctypes.get_last_error())
