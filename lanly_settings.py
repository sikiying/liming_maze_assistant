"""Validate Lanly109 preferences and probe services without touching a live run."""
from __future__ import annotations

from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

from lanly_team_decision import LanlyDecisionError, LanlyTeamDecisionClient
from lanly_runtime import LanlyRuntimeError


DEFAULT_SETTINGS = {
    'lanly_candidates': 64,
    'lanly_threads': 2,
    'lanly_use_gpu': False,
    'lanly_third_boss_party_count': 1,
    'lanly_on_limit': 'restart',
    'battle_failure_retry_limit': 10,
    'lanly_endpoint': '',
}


def _number(value, label, minimum, maximum):
    if isinstance(value, str):
        value = value.strip()
        if not re.fullmatch(r'[0-9]{1,8}', value):
            raise LanlyDecisionError(f'{label}应为 {minimum}～{maximum} 的整数')
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise LanlyDecisionError(f'{label}应为 {minimum}～{maximum} 的整数')
    return value


def validate_endpoint(value):
    """An empty endpoint selects the private bundled model service."""
    if not isinstance(value, str):
        raise LanlyDecisionError('Lanly109 服务地址应为 HTTP 或 HTTPS 地址，留空使用内置模型')
    value = value.strip()
    if not value:
        return ''
    try:
        if any(ord(char) <= 32 or ord(char) == 127 for char in value) or '?' in value or '#' in value:
            raise ValueError('control characters or query')
        parsed = urlsplit(value)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ('', '/', '/labyrinth/decision')
                or parsed.query or parsed.fragment):
            raise ValueError('endpoint shape')
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError('port')
        # Spaces and control characters have already been rejected. IDNA
        # canonicalization makes an international DNS name safe for HTTPClient.
        host = parsed.hostname.encode('idna').decode('ascii')
        if not re.fullmatch(r'[A-Za-z0-9_.:\-]+', host):
            raise ValueError('hostname')
        authority = '['+host+']' if ':' in host else host
        if parsed.port is not None:
            authority += ':'+str(parsed.port)
        endpoint = parsed.scheme+'://'+authority+parsed.path.rstrip('/')
        # Reuse the transport boundary's stricter URL shape as a final guard.
        LanlyTeamDecisionClient(endpoint=endpoint)
        return endpoint
    except (UnicodeError, TypeError, ValueError, LanlyDecisionError) as exc:
        raise LanlyDecisionError('Lanly109 服务地址无效：仅支持 HTTP/HTTPS 主机地址或 /labyrinth/decision；不能包含账号密码、查询参数或片段') from exc


def validate_settings(values):
    """Return only canonical monitor settings, without mutating caller data."""
    if not isinstance(values, dict):
        raise LanlyDecisionError('Lanly109 配置格式无效')
    settings = dict(DEFAULT_SETTINGS)
    settings.update({key: values[key] for key in settings if key in values})
    for key, label, minimum, maximum in (
        ('lanly_candidates', '候选队伍数', 1, 128),
        ('lanly_threads', '推理线程数', 1, 64),
        ('lanly_third_boss_party_count', '第三层首领队伍数', 1, 3),
        ('battle_failure_retry_limit', '战斗失败重试次数', 0, 99),
    ):
        settings[key] = _number(settings[key], label, minimum, maximum)
    if type(settings['lanly_use_gpu']) is not bool:
        raise LanlyDecisionError('GPU 推理设置应为开启或关闭')
    if settings['lanly_on_limit'] not in ('restart', 'manual'):
        raise LanlyDecisionError('重试上限处理应为重新开局或转人工')
    settings['lanly_endpoint'] = validate_endpoint(settings['lanly_endpoint'])
    return settings


def runtime_options(monitor):
    settings = validate_settings(monitor)
    return {
        'candidates': settings['lanly_candidates'],
        'threads': settings['lanly_threads'],
        'use_gpu': settings['lanly_use_gpu'],
        'third_boss_party_count': settings['lanly_third_boss_party_count'],
        'on_limit': settings['lanly_on_limit'],
        'max_retries': settings['battle_failure_retry_limit'],
    }


def check_lanly_service(program_dir, state_dir, monitor, *,
                        client_factory=None, runtime_factory=None, runtime_closer=None):
    """Perform a synthetic real-inference check; call only in a UI worker.

    Unsaved options use a separate private runtime. No existing account state,
    login ID, token, character inventory or active service configuration is read.
    """
    settings = validate_settings(monitor)
    client_factory = client_factory or LanlyTeamDecisionClient
    endpoint = settings['lanly_endpoint']
    bundled = not endpoint
    probe_dir = None
    try:
        if bundled:
            if runtime_factory is None or runtime_closer is None:
                from lanly_runtime import ensure_lanly_runtime, close_lanly_runtime
                runtime_factory = runtime_factory or ensure_lanly_runtime
                runtime_closer = runtime_closer or close_lanly_runtime
            # Distinct from the active planner even when checking unsaved
            # settings while another account is currently fighting.
            probe_dir = Path(state_dir) / 'service-checks' / uuid4().hex
            endpoint = runtime_factory(program_dir, probe_dir, options=runtime_options(settings))
        client = client_factory(endpoint=endpoint, timeout=30)
        sample = dict(enter_id=1, region=1, block_id=10101, difficulty=5, gold=0,
            owned_unit_ids=[100101, 100201, 100301, 100401, 100501, 100601, 100701, 100801],
            owned_relic_ids=[], quest_id=770110101, party_count=1,
            account_name='Lanly109服务检查')
        reply = client.decide(1, sample)
        if reply.get('action') != 'team':
            raise LanlyDecisionError('决策服务已响应，但未返回测试队伍；请检查服务的编队开关、模型和关卡支持')
        return dict(ready=True, mode='bundled' if bundled else 'custom',
                    message=('内置模型' if bundled else '自定义决策服务')+'已连接，并完成真实编队测试。',
                    party_count=len(reply['parties']), tested_unit_count=len(sample['owned_unit_ids']))
    except LanlyDecisionError:
        raise
    except LanlyRuntimeError as exc:
        # This local exception contains a bounded native startup diagnostic,
        # including deterministic config failures, not a remote response.
        raise LanlyDecisionError(str(exc), retryable=exc.retryable) from exc
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        # Runtime errors may point to useful local diagnostic logs, but never
        # include remote response bodies or credential-bearing endpoint text.
        raise LanlyDecisionError('Lanly109 服务检测失败，请检查运行时文件和服务地址') from exc
    finally:
        if bundled and probe_dir is not None and runtime_closer is not None:
            runtime_closer(program_dir, probe_dir)
