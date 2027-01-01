"""Launch the bundled, unmodified Lanly109 native decision service privately.

Each assistant process owns a separate loopback service and configuration. The
shared package contains only read-only resources; account logs stay in the
caller's instance data directory. No Android ADB forwarding is required because
the Python assistant itself calls the service.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time


class LanlyRuntimeError(RuntimeError):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def _options(values=None):
    values = dict(values or {})
    def number(name, default, low, high):
        value = values.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise LanlyRuntimeError(f'Lanly109 设置 {name} 应为 {low}～{high} 的整数')
        return value
    action = values.get('on_limit', 'restart')
    if action not in {'restart', 'manual'}:
        raise LanlyRuntimeError('Lanly109 重试上限处理设置无效')
    use_gpu = values.get('use_gpu', False)
    if type(use_gpu) is not bool:
        raise LanlyRuntimeError('Lanly109 设置 use_gpu 应为开启或关闭')
    return dict(max_retries=number('max_retries', 10, 0, 99), on_limit=action,
                third_boss_party_count=number('third_boss_party_count', 1, 1, 3),
                use_gpu=use_gpu,
                threads=number('threads', 2, 1, 64), candidates=number('candidates', 64, 1, 128))


def _validate_recruitment_targets(config):
    """The upstream's recruit goals accept 1/3, unlike its 1/2/3 team setting.

    This contract comes from src/config.cpp:256-278 and src/recruitment.cpp
    in the bundled v1.1 source. Targets are parsed even when disabled.
    """
    targets = config['policies'].get('unit_choice_targets')
    if targets is None:
        return
    path = 'policies.unit_choice_targets'
    if not isinstance(targets, dict) or not isinstance(targets.get('boss_targets'), dict):
        raise LanlyRuntimeError(f'Lanly109 配置无效：{path}.boss_targets 应为对象')
    for region, target in targets['boss_targets'].items():
        target_path = f'{path}.boss_targets.{region}'
        if not re.fullmatch(r'[1-5]', str(region)) or not isinstance(target, dict):
            raise LanlyRuntimeError(f'Lanly109 配置无效：{target_path} 不是有效区域目标')
        parties = target.get('parties')
        if type(parties) is not int or parties not in (1, 3):
            raise LanlyRuntimeError(f'Lanly109 配置无效：{target_path}.parties 应为 1 或 3；'
                                    '招募目标与第三层实际编队数是独立设置')


def _startup_error(log_path, log_offset, *, timed_out=False):
    """Surface this child's new startup diagnostic and stop retrying bad configs."""
    detail = ''
    try:
        with log_path.open('rb') as output:
            output.seek(log_offset)
            new_output = output.read(128 * 1024).decode('utf-8', errors='replace')
        errors = [line.strip() for line in new_output.splitlines() if '[ERROR]' in line]
        if errors:
            config_errors = [line for line in errors if 'Invalid labyrinth config:' in line]
            detail = (config_errors or errors)[-1].split('[ERROR]', 1)[-1].strip()[:600]
    except OSError:
        pass
    invalid_config = 'Invalid labyrinth config:' in detail
    message = 'Lanly109 决策服务启动超时' if timed_out else 'Lanly109 决策服务启动失败'
    if detail:
        message += '：' + detail
    if invalid_config:
        message += '；配置错误不会自动重试，请修正设置或重新解压完整客户端'
    return LanlyRuntimeError(f'{message}；日志：{log_path}', retryable=not invalid_config)


def runtime_directory(program_dir):
    """Find portable resources beside the assistant, also in source checkouts."""
    root = Path(program_dir).resolve()
    for directory in (root / 'integrations' / 'lanly109', root / '_internal' / 'integrations' / 'lanly109'):
        if (directory / 'labyrinth_server.exe').is_file():
            return directory
    raise LanlyRuntimeError('缺少 Lanly109 决策运行时，请使用包含 Lanly109 模型的完整客户端')


def _verify_models(directory):
    try:
        models = directory / 'models'
        bundle = json.loads((directory / 'UPSTREAM_VERSION.json').read_text(encoding='utf-8-sig'))
        if bundle['version'] != 'v1.1':
            raise ValueError('UPSTREAM_VERSION.json')
        # The v1.1 transformer and its server must be upgraded together.
        for name in ('labyrinth_server.exe', 'data/game_catalog.json', 'models/manifest.json'):
            if hashlib.sha256((directory / name).read_bytes()).hexdigest() != bundle['files'][name]:
                raise ValueError(name)
        manifest = json.loads((models / 'manifest.json').read_text(encoding='utf-8-sig'))
        networks = {'transformer.onnx', 'critic.onnx'}
        if (manifest['format'] != 'labyrinth_single_onnx_v2'
                or not isinstance(manifest['files'], dict)
                or set(manifest['files']) != networks | {'metadata.json', 'export_verification.json'}
                or {p.name for p in models.glob('*.onnx')} != networks):
            raise ValueError('manifest.json')
        for name, expected in manifest['files'].items():
            if hashlib.sha256((models / name).read_bytes()).hexdigest() != expected:
                raise ValueError(name)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LanlyRuntimeError('Lanly109 模型或游戏数据缺失/校验失败，请重新解压完整客户端') from exc


class LanlyRuntime:
    def __init__(self, program_dir, state_dir, options=None):
        self.directory = runtime_directory(program_dir)
        self.state_dir = Path(state_dir).resolve() / 'lanly109' / f'worker-{os.getpid()}'
        self.options = _options(options)
        self.process = None
        self.job = None
        self.output = None
        self.endpoint = None

    def start(self, timeout=30.0):
        if self.process is not None and self.process.poll() is None:
            return self.endpoint
        if self.process is not None:
            self.close()
        _verify_models(self.directory)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        try:
            config = json.loads((self.directory / 'config' / 'labyrinth.json').read_text(encoding='utf-8-sig'))
            if (not isinstance(config, dict) or not isinstance(config.get('server'), dict)
                    or not isinstance(config.get('model'), dict)
                    or not isinstance(config.get('policies'), dict)
                    or not isinstance(config['policies'].get('team'), dict)):
                raise LanlyRuntimeError('Lanly109 配置模板无效：server、model、policies.team 应为对象')
            _validate_recruitment_targets(config)
            config['server'].update(host='127.0.0.1', port=port,
                                    catalog=str(self.directory / 'data' / 'game_catalog.json'))
            config['model'].update(directory=str(self.directory / 'models'),
                                   use_gpu=self.options['use_gpu'], threads=self.options['threads'],
                                   candidates=self.options['candidates'])
            team = config['policies']['team']
            team.update(enabled=True, scopes=dict(normal=True, ex=True, boss=True),
                        third_boss_party_count=self.options['third_boss_party_count'])
            team['battle_retry'] = dict(max_retries=self.options['max_retries'], on_limit=self.options['on_limit'])
            # Actual combat may use two parties. Recruit goals are separately
            # defined as one-party/three-party goals by the upstream config.
            # Preserve the template's valid targets instead of copying 2 here.
            config_path = self.state_dir / 'labyrinth.json'
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
            log_path = self.state_dir / 'service.log'
            log_offset = log_path.stat().st_size if log_path.exists() else 0
            startup_marker = f'Listening on 127.0.0.1:{port}/labyrinth/decision'.encode('utf-8')
            args = [str(self.directory / 'labyrinth_server.exe'), '--config', str(config_path),
                    '--catalog', str(self.directory / 'data' / 'game_catalog.json'),
                    '--models-dir', str(self.directory / 'models'), '--host', '127.0.0.1', '--port', str(port),
                    '--log-file', str(self.state_dir / 'server.log'),
                    '--decision-log', str(self.state_dir / 'decisions.jsonl')]
            self.output = log_path.open('ab', buffering=0)
            self.process = subprocess.Popen(args, cwd=str(self.directory), stdin=subprocess.DEVNULL,
                                            stdout=self.output, stderr=self.output,
                                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if os.name == 'nt':
                from runtime_support import OwnedProcessJob
                self.job = OwnedProcessJob(self.process._handle)
            deadline = time.monotonic() + max(0.1, timeout)
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise _startup_error(log_path, log_offset)
                # A free port reservation must be released before the native
                # executable can bind. Never accept another process that won
                # that tiny race: require this child's own startup marker.
                with log_path.open('rb') as startup_log:
                    startup_log.seek(log_offset)
                    owned_listener_ready = startup_marker in startup_log.read()
                if not owned_listener_ready:
                    time.sleep(0.05)
                    continue
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                        pass
                    if self.process.poll() is None:
                        self.endpoint = f'http://127.0.0.1:{port}/labyrinth/decision'
                        return self.endpoint
                except PermissionError as exc:
                    raise LanlyRuntimeError('本机回环连接被系统拦截，无法连接 Lanly109 决策服务', retryable=True) from exc
                except OSError:
                    time.sleep(0.05)
            raise _startup_error(log_path, log_offset, timed_out=True)
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            self.close()
            raise LanlyRuntimeError('Lanly109 配置模板结构或 JSON 格式无效，请重新解压完整客户端') from exc
        except BaseException:
            self.close()
            raise

    def close(self):
        process, self.process = self.process, None
        try:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
        finally:
            job, self.job = self.job, None
            try:
                if job is not None:
                    job.close()
            finally:
                output, self.output = self.output, None
                if output is not None:
                    output.close()
                self.endpoint = None


_lock = threading.RLock()
_runtimes = {}


def ensure_lanly_runtime(program_dir, state_dir, options=None):
    """Return this process's owned decision URL, starting it on first use."""
    key = (str(Path(program_dir).resolve()), str(Path(state_dir).resolve()))
    desired = _options(options)
    with _lock:
        runtime = _runtimes.get(key)
        if runtime is not None and runtime.options != desired:
            runtime.close()
            runtime = None
        if runtime is None:
            runtime = LanlyRuntime(program_dir, state_dir, desired)
            _runtimes[key] = runtime
        return runtime.start()


def close_lanly_runtime(program_dir=None, state_dir=None):
    """Stop only owned services; never terminate another assistant or user server."""
    with _lock:
        keys = list(_runtimes)
        if program_dir is not None and state_dir is not None:
            keys = [(str(Path(program_dir).resolve()), str(Path(state_dir).resolve()))]
        for key in keys:
            runtime = _runtimes.pop(key, None)
            if runtime is not None:
                try:
                    runtime.close()
                except (OSError, subprocess.SubprocessError):
                    pass


atexit.register(close_lanly_runtime)
