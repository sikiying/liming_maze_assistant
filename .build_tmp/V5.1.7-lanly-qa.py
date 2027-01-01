r"""Rerun only the V5.1.7 local Lanly checks after edits, without external network or packaging.

From the repository root on Windows:
    .build_venv\Scripts\python.exe -B -X utf8 .build_tmp\V5.1.7-lanly-qa.py

Optional --extra tests.test_example includes a project test module in addition
to the previous eleven suites. Repeat --extra to include several modules.
"""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REVIEW = HERE / 'V5.1.7-review-lanly.json'
LOG = HERE / 'V5.1.7-lanly-qa.txt'
BASE = ROOT / 'build/V5.1.6-lanly-review.json'
PREP = ROOT / 'build/V5.1.6-verification-prep'
sys.dont_write_bytecode = True
sys.path[:0] = [str(PREP), str(ROOT)]
from archive_full import probe_lanly_cpu, verify_lanly


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--extra', action='append', default=[], metavar='tests.test_name')
    args = parser.parse_args()
    os.chdir(ROOT)
    baseline, record = read(BASE), read(REVIEW)
    review_hash = sha(REVIEW)
    require(record['previous_review_sha256'] == sha(BASE), 'Review has a different release baseline')
    require(record['git']['exitCode'] == 0 and record['git']['after'] == record['head'],
            'Missing the prior online upstream check')
    require(record['resource_verification']['adopted'] == read(ROOT / 'integrations/lanly109/UPSTREAM_VERSION.json'),
            'Local release metadata no longer matches the reviewed upstream')
    modules = list(dict.fromkeys([*record['local_modules'], 'lanly_integration.py', 'battle_role_rules.py']))
    suites = baseline['verification']['test_modules'].copy()
    require(len(suites) == 11 and len(set(suites)) == 11, 'Unexpected V5.1.6 suite list')
    for name in args.extra:
        require(re.fullmatch(r'tests\.test_\w+', name) and (ROOT / (name.replace('.', '/') + '.py')).is_file(),
                'Unknown project test module: ' + name)
        if name not in suites:
            suites.append(name)
    paths = list(dict.fromkeys(modules + [n.replace('.', '/') + '.py' for n in suites]))
    digests = {name: sha(ROOT / name) for name in paths}
    assets = verify_lanly()
    require(len(assets['sha256']) == 36 and assets['commit'] == record['local_reference'],
            'Integrated service, models or catalog differ from the reviewed v1.1 release')
    print(f'Validated {len(assets["sha256"])} local resources. Running {len(suites)} modules.', flush=True)
    with tempfile.TemporaryDirectory(dir=HERE, prefix='lanly517-check-') as tmp:
        home = Path(tmp)
        shutil.copytree(ROOT / 'dist/V5.1.6/config', home / 'user/config')
        os.environ.update(LIMING_MAZE_USER_DATA_DIR=str(home / 'user'),
                          LIMING_MAZE_LEGACY_HOME=str(home / 'legacy'),
                          PYTHONDONTWRITEBYTECODE='1', LIMING_LANLY_REAL_ISOLATION='1',
                          LIMING_LANLY_REAL_HTTP='1')
        probe = probe_lanly_cpu(ROOT, home / 'probe')
        print(json.dumps(probe, ensure_ascii=False), flush=True)
        tests = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'unittest', '-v', *suites],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               cwd=ROOT, text=True, encoding='utf-8', errors='replace')
    output = tests.stdout.rstrip()
    LOG.write_text(output + '\n', encoding='utf-8')
    match = re.search(r'^Ran (\d+) tests in [0-9.]+s$', output, re.MULTILINE)
    print(output[-450:], flush=True)
    require(tests.returncode == 0 and match and output.endswith('\nOK') and int(match[1]) >= 117,
            f'Regression failed, skipped or reduced. Inspect {LOG}')
    changed = [name for name, value in digests.items() if sha(ROOT / name) != value]
    require(not changed, 'Sources changed during tests. Rerun after editing: ' + ', '.join(changed))
    require(verify_lanly() == assets, 'Lanly resources changed during tests')
    require(sha(REVIEW) == review_hash, 'Review changed during tests. Rerun before merging.')
    record['local_modules'] = modules
    record['local_module_sha256'] = {k: digests[k] for k in modules}
    record['local_changes_since_v516'] = sorted(k for k in modules
                                                if digests[k] != baseline['local_module_sha256'].get(k))
    record['verification'] = dict(
        status='passed', cpu_probe=probe, test_modules=suites, summary=match[0], exit_code=tests.returncode,
        real_isolation=True, real_http=True, channel='临时目录与回环服务，使用合成角色，不登录游戏。',
        test_source_sha256={p: digests[p] for p in paths if p.startswith('tests/')},
        script=Path(__file__).resolve().relative_to(ROOT).as_posix(), script_sha256=sha(Path(__file__)),
        log=LOG.relative_to(ROOT).as_posix(), log_sha256=sha(LOG),
        completed_at=datetime.now().astimezone().isoformat())
    record['offline_tests'] = (f'{len(suites)} 个测试模块共 {match[1]} 项通过，'
                               '含双进程隔离、失败重选及 HTTP 取消。另经真实 CPU 服务验证 8 人单队推理。')
    delta = record['local_changes_since_v516']
    record['local_assessment'] = ('与 V5.1.6 相比，本地文件变更包括 ' + '、'.join(delta) +
                                  '。服务端、协议、模型及游戏数据继续使用已核验的 v1.1 原件。'
                                  if delta else '核查范围内的本地适配文件与 V5.1.6 相同。')
    staged = REVIEW.with_suffix('.json.tmp')
    staged.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    staged.replace(REVIEW)
    print(record['offline_tests'], 'Updated', REVIEW.relative_to(ROOT), flush=True)


if __name__ == '__main__':
    main()
