"""Non-blocking bridge between frame recognition and Lanly109 inference."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import threading
import time

from lanly_team_decision import LanlyDecisionError, LanlyTeamDecisionClient


class AsyncLanlyPlanner:
    """Keep one background job and discard results for superseded game state.

    ``poll`` is safe to call for every recognition frame: an unchanged state
    never duplicates an in-flight job. Transient service failures have bounded
    cooldown retries; input/protocol failures wait for an explicit change.
    Superseded network requests are cancelled before the next worker starts.
    """

    def __init__(self, program_dir, state_dir, options=None, endpoint=None, *,
                 client_factory=None, runtime_factory=None, clock=None):
        self.program_dir = Path(program_dir)
        self.state_dir = Path(state_dir)
        self.options = deepcopy(dict(options or {}))
        self.endpoint = endpoint
        self._client_factory = client_factory or LanlyTeamDecisionClient
        self._runtime_factory = runtime_factory
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._generation = 0
        self._fingerprint = None
        self._ready = None
        self._thread = None
        self._client = None
        self._client_endpoint = None
        self._phase = "正在启动 Lanly109 决策服务"
        self._service_failures = 0
        self._retry_at = None

    def invalidate(self, clear_history=False):
        """Cancel publication, without waiting for or multiplying workers."""
        with self._lock:
            self._generation += 1
            self._fingerprint = None
            self._ready = None
            self._service_failures = 0
            self._retry_at = None
            if self._client is not None:
                if clear_history:
                    self._client.clear()
                else:
                    self._client.invalidate()

    def record_attempt(self, uid, state, parties, outcome="defeat", event_id=None):
        with self._lock:
            if self._client is None:
                raise LanlyDecisionError("Lanly109 尚未生成可用于记录战斗的队伍")
            recorded = self._client.record_attempt(uid, state, parties, outcome=outcome, event_id=event_id)
            if recorded:
                self._generation += 1
                self._fingerprint = None
                self._ready = None
                self._service_failures = 0
                self._retry_at = None
            return recorded

    def poll(self, uid, state, run_token=""):
        try:
            # Snapshots keep a caller mutating its current API state from also
            # mutating the in-flight job or its comparison fingerprint.
            snapshot = deepcopy(state)
            options = deepcopy(self.options)
            endpoint = self.endpoint
            fingerprint = json.dumps(
                {"uid": uid, "run_token": run_token, "state": snapshot,
                 "options": options, "endpoint": endpoint},
                sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, RecursionError):
            self.invalidate()
            return {"action": "error", "message": "Lanly109 当前战斗状态或设置无效"}
        with self._lock:
            if fingerprint != self._fingerprint:
                self._generation += 1
                self._fingerprint = fingerprint
                self._ready = None
                self._service_failures = 0
                self._retry_at = None
                if self._client is not None:
                    self._client.invalidate()
            if self._ready is not None:
                if self._retry_at is None or self._clock() < self._retry_at:
                    return deepcopy(self._ready)
                self._ready = None
                self._retry_at = None
            if self._thread is not None:
                return {"action": "pending", "message": self._phase}
            generation = self._generation
            self._phase = "正在计算 Lanly109 候选队伍" if endpoint else "正在启动 Lanly109 决策服务"
            worker = threading.Thread(
                target=self._work, args=(generation, fingerprint, uid, snapshot, options, endpoint),
                name="lanly109-team-decision", daemon=True)
            self._thread = worker
            try:
                worker.start()
            except RuntimeError:
                self._thread = None
                self._ready = {"action": "error", "message": "无法启动 Lanly109 决策线程"}
                return deepcopy(self._ready)
            return {"action": "pending", "message": self._phase}

    def _work(self, generation, fingerprint, uid, state, options, endpoint):
        retryable = False
        try:
            if endpoint is None:
                runtime = self._runtime_factory
                if runtime is None:
                    from lanly_runtime import ensure_lanly_runtime
                    runtime = ensure_lanly_runtime
                endpoint = runtime(self.program_dir, self.state_dir, options=options)
            with self._lock:
                if generation != self._generation or fingerprint != self._fingerprint:
                    return
                if self._client is None or endpoint != self._client_endpoint:
                    replacement = self._client_factory(endpoint=endpoint, timeout=100)
                    if self._client is not None:
                        replacement.import_history(self._client.export_history())
                    self._client = replacement
                    self._client_endpoint = endpoint
                client = self._client
                self._phase = "正在计算 Lanly109 候选队伍及战斗评分"
            result = client.decide(uid, state)
        except Exception as exc:
            # The worker must always publish a stable error and release its
            # slot, even if an external runtime or HTTP library fails.
            result = {"action": "error", "message": str(exc) or "Lanly109 决策服务异常"}
            retryable = getattr(exc, 'retryable', False) is True and not getattr(exc, 'cancelled', False)
        finally:
            with self._lock:
                self._thread = None
                if (generation == self._generation and fingerprint == self._fingerprint
                        and "result" in locals()):
                    if retryable:
                        self._service_failures += 1
                        if self._service_failures < 3:
                            delay = 2 ** self._service_failures
                            self._retry_at = self._clock() + delay
                            result['message'] += f'；{delay}秒后自动重试（已失败{self._service_failures}/3次）'
                        else:
                            self._retry_at = None
                            result['message'] += '；已连续3次失败，请在第27页保存设置或重新启动助手后重试'
                    elif result.get('action') != 'error':
                        self._service_failures = 0
                        self._retry_at = None
                    self._ready = deepcopy(result)
