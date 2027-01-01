"""Controlled native-runtime isolation probe; no game, ADB or account actions.

Run explicitly (loopback access required):
python -m tests.probe_lanly_multi_process --program-dir . --report build/lanly-isolation.json
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


def worker(program_dir, state_dir):
    from lanly_runtime import LanlyRuntime
    runtime = LanlyRuntime(program_dir, state_dir)
    try:
        endpoint = runtime.start()
        print(json.dumps(dict(endpoint=endpoint, pid=os.getpid(),
                              native_pid=runtime.process.pid, state_dir=str(runtime.state_dir))), flush=True)
        sys.stdin.readline()
    finally:
        runtime.close()


def probe(program_dir, report):
    from lanly_runtime import runtime_directory
    directory = runtime_directory(program_dir)
    owned = json.loads((directory / 'models' / 'metadata.json').read_text(encoding='utf-8'))['unit_ids']
    http = build_opener(ProxyHandler({}))
    base = dict(protocol_version=1, kind='team', enter_id=1, region=5, block_id=50801,
                difficulty=5, gold=10000, owned_unit_ids=owned, owned_relic_ids=[],
                quest_id=770520101, party_count=1, past_attempts=[])
    def decide(endpoint, account, sequence):
        request_id = f'isolation-{account}-{sequence}'
        body = dict(base, request_id=request_id, enter_id=11 if account == 'A' else 22)
        req = Request(endpoint, data=json.dumps(body).encode(), headers={
            'Content-Type': 'application/json', 'uid': '11' if account == 'A' else '22'})
        with http.open(req, timeout=30) as response:
            result = json.loads(response.read())
        assert result['action'] == 'team' and result['request_id'] == request_id, result
        return result
    processes = []
    with tempfile.TemporaryDirectory(prefix='lanly-multi-process-') as shared:
        try:
            for _ in range(2):
                processes.append(subprocess.Popen(
                    [sys.executable, '-m', 'tests.probe_lanly_multi_process', '--worker',
                     '--program-dir', str(program_dir), '--state-dir', shared],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding='utf-8', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)))
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(process.stdout.readline) for process in processes]
                workers = [json.loads(future.result(timeout=45)) for future in futures]
            a, b = workers
            assert a['endpoint'] != b['endpoint'] and a['native_pid'] != b['native_pid']
            assert a['state_dir'] != b['state_dir']
            for current in workers:
                config = json.loads((Path(current['state_dir']) / 'labyrinth.json').read_text(encoding='utf-8'))
                assert config['server']['host'] == '127.0.0.1'
                assert config['server']['port'] == urlsplit(current['endpoint']).port
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(decide, current['endpoint'], account, 1)
                           for current, account in ((a, 'A'), (b, 'B'))]
                first = [future.result(timeout=35) for future in futures]
            processes[0].communicate('stop\n', timeout=10)
            assert processes[0].returncode == 0
            second_b = decide(b['endpoint'], 'B', 2)
            assert processes[1].poll() is None
            try:
                with socket.create_connection(('127.0.0.1', urlsplit(a['endpoint']).port), timeout=.5):
                    raise AssertionError('Closed worker A still has a live native service')
            except OSError:
                pass
            log_a = (Path(a['state_dir']) / 'decisions.jsonl').read_text(encoding='utf-8')
            log_b = (Path(b['state_dir']) / 'decisions.jsonl').read_text(encoding='utf-8')
            assert 'isolation-A-1' in log_a and 'isolation-B' not in log_a
            assert 'isolation-B-1' in log_b and 'isolation-A' not in log_b
            processes[1].communicate('stop\n', timeout=10)
            assert processes[1].returncode == 0
            result = dict(ok=True, real_game_actions=False, same_base_state_dir=True,
                          distinct_ports=True, distinct_configurations=True,
                          isolated_decision_logs=True, closing_a_keeps_b_alive=True,
                          owned_services_stopped=True, workers=workers,
                          initial_responses=first, surviving_b_response=second_b)
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps(result, ensure_ascii=False))
        finally:
            for process in processes:
                if process.poll() is None:
                    try:
                        process.communicate('stop\n', timeout=10)
                    except (OSError, subprocess.SubprocessError):
                        process.kill()
                        process.wait(timeout=5)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--program-dir', type=Path, required=True)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--state-dir', type=Path)
    args = parser.parse_args()
    if args.worker:
        worker(args.program_dir.resolve(), args.state_dir.resolve())
    else:
        probe(args.program_dir.resolve(), args.report or Path('build/lanly-multi-process-isolation.json'))
