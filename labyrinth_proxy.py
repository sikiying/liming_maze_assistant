# -*- coding: utf-8 -*-
"""Manage the bundled mitmdump child process used for emulator HTTPS capture."""

from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4
from pathlib import Path
from typing import Callable, Optional, Tuple

from runtime_support import OwnedProcessJob


class LabyrinthProxyUnavailable(RuntimeError):
    pass


def configure_proxy_output() -> None:
    """Keep frozen Windows child output consistent with the UTF-8 pipe reader.

    PyInstaller's embedded interpreter may ignore PYTHONUTF8/PYTHONIOENCODING,
    so set the live streams before mitmproxy or its addons print any Chinese.
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace", line_buffering=True)


class LabyrinthProxyProcess:
    CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
    CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0

    def __init__(
        self,
        *,
        progress_path: Path,
        raw_capture_path: Path,
        addon_path: Path,
        confdir: Path,
        host: str = "127.0.0.1",
        port: int = 8766,
        device_id: str = "",
        device_name: str = "",
        score_history_path: Optional[Path] = None,
        login_import_only: bool = False,
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.progress_path = Path(progress_path).resolve()
        self.raw_capture_path = Path(raw_capture_path).resolve()
        self.addon_path = Path(addon_path).resolve()
        self.confdir = Path(confdir).resolve()
        self.host = str(host or "127.0.0.1")
        self.port = int(port)
        self.device_id = str(device_id or "").strip()
        self.device_name = str(device_name or "").strip()
        self.score_history_path = score_history_path
        self.login_import_only = bool(login_import_only)
        self.logger = logger
        self.process: Optional[subprocess.Popen] = None
        self._process_job = None
        self._reader_thread: Optional[threading.Thread] = None
        self._last_lines = []
        self._lock = threading.Lock()
        self._ready_token = ''
        self._ready_event = threading.Event()
        self.session_rejection = None
        self.confirmed_progress_at = 0.0

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    @property
    def is_healthy(self) -> bool:
        """Return whether the child is alive and its listening socket accepts TCP.

        ``is_running`` alone is insufficient here: mitmdump can remain alive
        while its listener has stopped accepting connections.  In that state
        Android still points at the old proxy and every browser request fails
        with ``ERR_PROXY_CONNECTION_FAILED``.
        """
        if not self.is_running:
            return False
        try:
            with socket.create_connection((self.host, self.port), timeout=0.35):
                return True
        except OSError:
            return False

    @property
    def ca_certificate_path(self) -> Path:
        return self.confdir / "mitmproxy-ca-cert.cer"

    def _log(self, message: str) -> None:
        if self.logger is not None:
            try:
                self.logger(str(message))
            except Exception:
                pass

    @staticmethod
    def _find_mitmdump() -> Optional[Path]:
        if bool(getattr(sys, "frozen", False)):
            executable = Path(sys.executable).resolve()
            return executable if executable.is_file() else None
        candidates = []
        located = shutil.which("mitmdump")
        if located:
            candidates.append(Path(located))
        executable_dir = Path(sys.executable).resolve().parent
        candidates.extend(
            [
                executable_dir / "Scripts" / "mitmdump.exe",
                executable_dir / "Scripts" / "mitmdump",
                executable_dir / "mitmdump.exe",
                executable_dir / "mitmdump",
            ]
        )
        return next((path.resolve() for path in candidates if path.is_file()), None)

    def _read_output(self, process: subprocess.Popen) -> None:
        stream = process.stdout
        if stream is None:
            return
        try:
            for line in stream:
                text = str(line or "").strip()
                if not text:
                    continue
                if text.startswith('LIMING_PROXY_READY '):
                    if self._ready_token and text == 'LIMING_PROXY_READY ' + self._ready_token:
                        self._ready_event.set()
                    continue
                if text.startswith('LIMING_PROXY_SESSION_REJECTED '):
                    if process is self.process:
                        self.session_rejection = (text.split(' ', 1)[1], time.monotonic())
                    continue
                if (process is self.process and
                        text.startswith(('LIMING_PROXY_PROGRESS source=resume ', 'LIMING_PROXY_PROGRESS source=move '))):
                    self.confirmed_progress_at = time.monotonic()
                    self.session_rejection = None
                with self._lock:
                    self._last_lines.append(text)
                    self._last_lines = self._last_lines[-20:]
                if text.startswith("LIMING_PROXY_PROGRESS "):
                    self._log("内置代理已更新进度：" + text.split(" ", 1)[1])
                elif text.startswith("LIMING_PROXY_SHOP "):
                    self._log("内置代理已更新商店：" + text.split(" ", 1)[1])
                elif text.startswith("LIMING_PROXY_MAP "):
                    self._log("内置代理已更新初始地图：" + text.split(" ", 1)[1])
                elif text.startswith("LIMING_PROXY_RECORD "):
                    self._log(text.split(" ", 1)[1])
                elif text.startswith("LIMING_PROXY_RECORD_ERROR "):
                    self._log("EX/Boss通关记录生成失败：" + text.split(" ", 1)[1])
                elif text.startswith("LIMING_PROXY_WARN "):
                    self._log("内置代理提示：" + text.split(" ", 1)[1])
                elif text.startswith("LIMING_PROXY_ERROR "):
                    self._log("内置代理解析失败：" + text.split(" ", 1)[1])
                elif "error" in text.lower() or "failed" in text.lower():
                    self._log("内置代理：" + text)
        except Exception:
            pass
        finally:
            # Only the reader closes a pipe while it may be blocked in a
            # buffered read. Closing it from stop() can wait on that read lock
            # even after the launcher has exited and the bounded join ended.
            try:
                stream.close()
            except Exception:
                pass
            # Keep a child exit visible in the session log.  The main app's
            # watchdog uses this signal to remove the Android proxy mapping
            # and start a fresh listener instead of leaving a dead endpoint.
            return_code = process.poll()
            if return_code is not None:
                self._log(f"内置代理进程已退出，返回码={return_code}。")

    def _recent_output(self) -> str:
        with self._lock:
            return " | ".join(self._last_lines[-5:])

    def start(self, timeout_seconds: float = 10.0) -> Tuple[str, int]:
        if self.is_running:
            return self.host, self.port
        if self.process is not None or self._process_job is not None:
            self.stop()
        if importlib.util.find_spec("mitmproxy") is None:
            raise LabyrinthProxyUnavailable(
                "缺少 mitmproxy 11.0.2，请运行 install_all_dependencies.bat"
            )
        executable = self._find_mitmdump()
        if executable is None:
            raise LabyrinthProxyUnavailable("已安装 mitmproxy，但没有找到 mitmdump")
        if not self.addon_path.is_file():
            raise LabyrinthProxyUnavailable(f"找不到代理捕获脚本：{self.addon_path}")

        self.confdir.mkdir(parents=True, exist_ok=True)
        self.progress_path.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        self._ready_event.clear()
        self._ready_token = uuid4().hex
        env['LIMING_MAZE_PROXY_READY_TOKEN'] = self._ready_token
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["LIMING_MAZE_PROGRESS_PATH"] = str(self.progress_path)
        env["LIMING_MAZE_RAW_CAPTURE_PATH"] = str(self.raw_capture_path)
        env['LIMING_MAZE_SCORE_HISTORY_PATH'] = str(self.score_history_path or '')
        env['LIMING_MAZE_LOGIN_IMPORT_ONLY'] = '1' if self.login_import_only else '0'
        if self.device_id:
            env["LIMING_MAZE_DEVICE_ID"] = self.device_id
        if self.device_name:
            env["LIMING_MAZE_DEVICE_NAME"] = self.device_name
        command = [str(executable)]
        if bool(getattr(sys, "frozen", False)):
            command.append("--mitmdump-child")
        command.extend([
            "--listen-host",
            self.host,
            "--listen-port",
            str(self.port),
            "--set",
            f"confdir={self.confdir}",
            "--set",
            "anticomp=true",
            "--set",
            "keep_alt_svc_header=false",
            "--quiet",
            "-s",
            str(self.addon_path),
        ])
        process = subprocess.Popen(
            command,
            cwd=str(self.addon_path.parent),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=self.CREATE_NO_WINDOW | self.CREATE_NEW_PROCESS_GROUP,
        )
        self.process = process
        if os.name == "nt":
            try:
                # The proxy shares the frozen runtime files. Tie only this
                # worker tree to the GUI lifetime, including abnormal exits.
                self._process_job = OwnedProcessJob(process._handle)
            except OSError as exc:
                self._log(f"代理子进程退出联动不可用：{exc}；正常停止时仍会回收进程。")
        self._reader_thread = threading.Thread(
            target=self._read_output,
            args=(process,),
            daemon=True,
            name="labyrinth-proxy-output",
        )
        self._reader_thread.start()

        deadline = time.monotonic() + max(1.0, float(timeout_seconds))
        while time.monotonic() < deadline:
            if process.poll() is not None:
                detail = self._recent_output()
                self.stop()
                raise LabyrinthProxyUnavailable(
                    "内置代理启动后立即退出" + ("：" + detail if detail else "")
                )
            # A TCP listener alone may belong to a different assistant that
            # claimed the free port while this process was loading. The addon
            # emits this launch's nonce only after mitmproxy bound its servers.
            if not self._ready_event.is_set():
                time.sleep(0.05)
                continue
            try:
                with socket.create_connection((self.host, self.port), timeout=0.25):
                    self._log(
                        f"内置HTTPS代理已启动：http://{self.host}:{self.port}；"
                        f"CA证书：{self.ca_certificate_path}"
                    )
                    return self.host, self.port
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise LabyrinthProxyUnavailable("内置代理启动超时，端口未开始监听")

    def stop(self) -> None:
        self._ready_event.clear()
        process = self.process
        self.process = None
        self.session_rejection = None
        self.confirmed_progress_at = 0.0
        job, self._process_job = self._process_job, None
        if job is not None:
            try:
                # Also closes descendants when the launcher has already died.
                job.close()
                if process is not None:
                    process.wait(timeout=3)
            except Exception as exc:
                self._log(f"代理子进程联动回收失败，继续按进程清理：{exc}")
        if process is None:
            return
        if process.poll() is None:
            try:
                # PyInstaller one-file launches a short-lived bootstrap process
                # and a child containing the actual mitmdump runtime.  Terminating
                # only Popen's PID can leave that child listening on the proxy
                # port, especially when several emulator instances are used.
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        timeout=5,
                    )
                    process.wait(timeout=3)
                else:
                    process.terminate()
                    process.wait(timeout=4)
            except Exception:
                try:
                    process.kill()
                    process.wait(timeout=2)
                except Exception:
                    pass
        thread = self._reader_thread
        self._reader_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        if process.stdout is not None and (thread is None or not thread.is_alive()):
            try:
                process.stdout.close()
            except Exception:
                pass
        self._log("内置HTTPS代理已停止。")
