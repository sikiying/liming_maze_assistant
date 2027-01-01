"""Persistent OCR worker: native ONNX failures must not terminate the desktop UI."""
from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
import threading
import weakref

from runtime_support import OwnedProcessJob, install_runtime_diagnostics


class OCRProcessUnavailable(RuntimeError):
    pass


def _ocr_worker(connection, log_dir):
    path = install_runtime_diagnostics(Path(log_dir), "ocr")
    try:
        print("Loading RapidOCR / ONNX Runtime", flush=True)
        from rapidocr_onnxruntime import RapidOCR
        # Several emulator windows can use OCR at once. Bound per-model threads.
        engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        print("RapidOCR ready", flush=True)
        connection.send({"ready": True, "diagnostic_path": str(path or "")})
        while True:
            request = connection.recv()
            if request["op"] == "stop":
                return
            try:
                value = engine(request["image"], **request["options"])
                connection.send({"value": value})
            except Exception as exc:
                connection.send({"error": f"{type(exc).__name__}: {exc}"})
    except EOFError:
        pass
    except Exception as exc:
        import traceback
        traceback.print_exc()
        try:
            connection.send({"error": f"{type(exc).__name__}: {exc}"})
        except (OSError, EOFError):
            pass
    finally:
        connection.close()


def _close_worker(process, connection, job):
    try:
        if process.is_alive():
            try:
                connection.send({"op": "stop"})
            except (OSError, EOFError):
                pass
            process.join(timeout=0.5)
        if process.is_alive():
            process.terminate()
            process.join(timeout=2)
    finally:
        if job is not None:
            job.close()
        connection.close()


class OCRProcessClient:
    def __init__(self, log_dir, logger=None, *, startup_timeout=30.0, request_timeout=8.0,
                 _worker_target=None):
        self._lock = threading.RLock()
        self._logger = logger or (lambda _: None)
        self._request_timeout = request_timeout
        self._closed = False
        self.diagnostic_path = ""
        ctx = multiprocessing.get_context("spawn")
        connection, child = ctx.Pipe()
        self._connection = connection
        self._process = ctx.Process(target=_worker_target or _ocr_worker,
                                    args=(child, str(log_dir)), name="liming-ocr", daemon=True)
        try:
            self._process.start()
        except BaseException:
            connection.close()
            raise
        finally:
            child.close()
        job = None
        if os.name == "nt":
            try:
                job = OwnedProcessJob(self._process.sentinel)
            except OSError as exc:
                self._logger(f"OCR 子进程退出联动不可用：{exc}；仍保留超时回收。")
        self._finalizer = weakref.finalize(self, _close_worker, self._process, connection, job)
        try:
            ready = self._receive(startup_timeout)
            if not ready.get("ready"):
                raise OCRProcessUnavailable(ready.get("error") or "OCR worker failed to initialize")
            self.diagnostic_path = ready.get("diagnostic_path", "")
        except BaseException:
            self.close()
            raise

    def _receive(self, timeout):
        try:
            if not self._connection.poll(timeout):
                raise OCRProcessUnavailable(f"OCR 子进程等待超过 {timeout:g} 秒")
            return self._connection.recv()
        except (EOFError, OSError) as exc:
            self._process.join(timeout=0.2)
            code = self._process.exitcode
            detail = f"{code} (0x{code & 0xffffffff:08X})" if code is not None else "未知"
            raise OCRProcessUnavailable(f"OCR 子进程中断，退出码={detail}；请查看 logs/crash_ocr_*.log") from exc

    def __call__(self, image, **options):
        with self._lock:
            if self._closed:
                raise OCRProcessUnavailable("OCR 子进程已停止")
            try:
                self._connection.send({"op": "read", "image": image, "options": options})
                response = self._receive(self._request_timeout)
            except (OSError, EOFError, OCRProcessUnavailable) as exc:
                self.close()
                if isinstance(exc, OCRProcessUnavailable):
                    raise
                raise OCRProcessUnavailable(f"OCR 子进程连接中断：{exc}") from exc
            if "error" in response:
                raise RuntimeError(response["error"])
            return response["value"]

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._finalizer()
