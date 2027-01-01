"""Create the single-launcher V5.1.8 full ZIP with validated external modules."""
from datetime import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath
import tempfile
import time
import zipfile


BUILD = Path(__file__).resolve().parents[1]
DIST = BUILD.parent / 'dist'
OLD = 'V5.1.7'
NEW = 'V5.1.8'
CLIENT = DIST / NEW
ARCHIVE = DIST / (NEW + '.zip')
CHECKSUM = DIST / (NEW + '.zip.sha256')
BASELINE_SHA256 = '115b51e5eb189c1a219d347ed78ba155396584eca2e4bccaa031cf92a60ec48e'
LANLY = '_internal/integrations/lanly109/'
LANLY_DOC = '_internal/LANLY_DECISION_README.md'
ROOT = BUILD.parent
LAUNCHER = '多开账户管理.exe'
LAUNCHER_SHA256 = 'bd5172d87b0351d8914f7e3dc70e7117b161fe58ac951d0b1e0653ed3a9d080a'
CHANGED_MODULES = {'app_update', 'liming_maze_assistant', 'cn_role_updates', 'labyrinth_guilds', 'team_grid_plan'}
LOOSE_CHANGES = {'UPDATE_README.md', 'labyrinth_guilds.py'}
PUBLIC_CHANGES = {'config/relic_catalog.json', 'config/role_weights.json', 'config/battle_analysis_units.json',
                  'config/data_sync_baseline.json', 'release_config_manifest.json'}
CHANGED_FILES = ({'client_version.json'} | LOOSE_CHANGES | PUBLIC_CHANGES
                 | {'_internal/' + name + '.pyc' for name in CHANGED_MODULES})
baseline_report = json.loads((BUILD / (OLD + '-package-verification.json')).read_text('utf-8-sig'))
MODULES = {name.removeprefix('PYC/') for name in baseline_report['frozen'][0]['module_source_sha256'] if name.startswith('PYC/')}
MODEL_FILES = {'transformer.onnx', 'critic.onnx', 'metadata.json', 'export_verification.json'}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def latest_code_mtime_ns(client):
    # This release reuses the launcher. Both self-checks must cover the new application code.
    files = {LAUNCHER} | {path for path in CHANGED_FILES if path.endswith(('.pyc', '.py'))}
    return max((client / path).stat().st_mtime_ns for path in files)


def verify_launcher(client):
    executables = baseline_report['frozen']
    check(len(executables) == 1 and executables[0]['executable'] == LAUNCHER
          and executables[0]['sha256'] == LAUNCHER_SHA256, 'Unexpected baseline launcher')
    check(executables[0]['module_source_sha256'].keys() ==
          ({'PYC/' + name for name in MODULES} | {'CArchive/desktop_entry'})
          and 'desktop_entry' not in MODULES and MODULES == baseline_report['module_sha256'].keys()
          and len(MODULES) == baseline_report['external_modules'] == 79, 'Unexpected baseline module list')
    check(set(client.glob('*.exe')) == {client / LAUNCHER} and sha256(client / LAUNCHER) == LAUNCHER_SHA256,
          'Launcher differs from V5.1.7 or another root executable is present')


def verify_lanly(client=None):
    """Match all retained headless files to independent hashes of the official v1.1 ZIP."""
    reference = read(Path(__file__).with_name('lanly-v1.1.json'))
    expected = reference['expected_metadata']
    files = dict(reference['official_files'])
    check(len(files) == 34 and expected['version'] == 'v1.1', 'Wrong Lanly release reference')
    source = BUILD.parent / 'integrations/lanly109'
    metadata = read(source / 'UPSTREAM_VERSION.json')
    for key, value in expected.items():
        check(metadata.get(key) == value, 'Incorrect UPSTREAM_VERSION.json field: ' + key)
    check(metadata['files'] == files, 'UPSTREAM_VERSION file digests differ from the official Windows ZIP')
    files[expected['source_archive']] = expected['source_archive_sha256']
    files['UPSTREAM_VERSION.json'] = reference['version_file_sha256']
    directories = [source]
    if client is not None:
        check(not (client / 'integrations/lanly109').exists(), 'Unexpected Lanly search path')
        directories.append(client / LANLY)
        check(sha256(client / LANLY_DOC) == sha256(BUILD.parent / 'LANLY_DECISION_README.md'),
              'Shipped Lanly documentation differs from source')
    for folder in directories:
        check(folder.is_dir() and folder.resolve() == folder, 'Missing or redirected: ' + str(folder))
        actual = {}
        for path in folder.rglob('*'):
            check(path.resolve() == path, 'Redirected file: ' + str(path))
            if not path.is_dir():
                name = path.relative_to(folder).as_posix()
                check(path.is_file() and name in files, 'Unexpected file: ' + str(path))
                actual[name] = sha256(path)
                check(actual[name] == files[name], 'Unreviewed Lanly payload: ' + str(path))
        check(actual.keys() == files.keys(), 'Missing Lanly files: ' + str(sorted(files.keys() - actual.keys())))
    manifest = read(source / 'models/manifest.json')
    check(manifest['format'] == 'labyrinth_single_onnx_v2' and
          manifest['files'] == {name: files['models/' + name] for name in MODEL_FILES},
          'Lanly manifest does not describe precisely the four approved v2 files')
    return dict(version=metadata['version'], commit=metadata['commit'], format=manifest['format'],
                sha256={LANLY + name: digest for name, digest in files.items()},
                added=[], removed=[])


def probe_lanly_cpu(program, state):
    """Use the selected application modules and that application's own service and models."""
    from lanly_runtime import runtime_directory
    from lanly_settings import check_lanly_service
    expected = program / (LANLY if program == CLIENT else 'integrations/lanly109')
    check(runtime_directory(program) == expected, 'Wrong Lanly service or models directory')
    result = check_lanly_service(program, state, {'lanly_use_gpu': False, 'lanly_endpoint': ''})
    check(result['ready'] and result['mode'] == 'bundled' and result['party_count'] == 1
          and result['tested_unit_count'] == 8, 'Bundled CPU team decision failed')
    configs = list((state / 'service-checks').glob('*/lanly109/worker-*/labyrinth.json'))
    check(len(configs) == 1, 'Expected one isolated CPU probe config')
    config = read(configs[0])
    check(config['model']['use_gpu'] is False and config['server']['host'] == '127.0.0.1'
          and Path(config['model']['directory']) == expected / 'models'
          and Path(config['server']['catalog']) == expected / 'data/game_catalog.json',
          'Incorrect probe device, endpoint, catalog or models')
    return dict(result, use_gpu=False)


def member_paths(archive, root):
    prefix = root + '/'
    paths = []
    for info in archive.infolist():
        name = info.filename
        check(name.startswith(prefix), f'Unexpected ZIP prefix: {name!r}')
        relative = name[len(prefix):]
        components = relative.removesuffix('/').split('/')
        check('\\' not in relative and ':' not in relative
              and all(part not in ('', '.', '..') for part in components),
              f'Invalid ZIP path: {name!r}')
        paths.append(relative)
    check(len({p.rstrip('/').casefold() for p in paths}) == len(paths),
          'Duplicate ZIP names or directory/file conflicts')
    return paths


def reviewed_paths(lanly):
    archive = DIST / (OLD + '.zip')
    baseline = read(BUILD / (OLD + '-package-verification.json'))
    check(baseline['ok'] and baseline['phase'] == 'full' and baseline['version'] == OLD[1:]
          and baseline['full']['sha256'] == sha256(archive) == BASELINE_SHA256, 'Unexpected V5.1.7 baseline')
    check(archive.with_suffix('.zip.sha256').read_text(encoding='utf-8-sig').split()
          == [BASELINE_SHA256, archive.name], 'Published V5.1.7 ZIP checksum mismatch')
    with zipfile.ZipFile(archive) as previous:
        paths = member_paths(previous, OLD)
    check(CHANGED_FILES <= set(paths) and LAUNCHER in paths, 'Baseline client paths differ')
    reviewed = {p for p in paths if p.startswith(LANLY)}
    check(reviewed == lanly['sha256'].keys(), 'Lanly resources differ from reviewed file set')
    return paths


def verify_payload_changes(paths, client):
    """Require byte equality with the published ZIP for every other file."""
    changed = set()
    with zipfile.ZipFile(DIST / (OLD + '.zip')) as previous:
        for item, name in zip(previous.infolist(), paths, strict=True):
            check(item.filename == OLD + '/' + name, 'Baseline ZIP path mismatch: ' + name)
            if item.is_dir():
                check(item.file_size == 0, 'Nonempty directory record: ' + name)
                continue
            with previous.open(item) as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != sha256(client / name):
                    changed.add(name)
    if client == DIST / OLD:
        check(not changed, f'Published directory differs from pinned ZIP: {sorted(changed)}')
        return
    check(changed == CHANGED_FILES, f'Missing changes: {CHANGED_FILES - changed}, unexpected: {changed - CHANGED_FILES}')
    old = read(DIST / OLD / 'client_version.json')
    check(old.get('version') == OLD[1:] and old.get('channel') == 'beta' and
          read(client / 'client_version.json') == dict(old, version=NEW[1:]), 'Unexpected version metadata change')


def baseline_layout(client=CLIENT):
    paths = reviewed_paths(verify_lanly(client))
    expected = {p.rstrip('/') for p in paths}
    for p in paths:
        expected.update(d.as_posix() for d in PurePosixPath(p).parents if d.parts)
    actual = set()
    check(client.resolve() == client and client.is_dir(), 'Client folder missing or redirected')
    for p in client.rglob('*'):
        name = p.relative_to(client).as_posix()
        check(p.resolve() == p, 'Redirected release path: ' + name)
        check(p.name.casefold() != 'startup_event_notice.png', 'Test fixture in client: ' + name)
        actual.add(name)
        if p.is_dir():
            if not any(p.iterdir()):
                check(name + '/' in paths, 'Empty directory missing in ZIP layout: ' + name)
        else:
            check(p.is_file() and name in expected, 'Unexpected release file: ' + name)
    check(actual == expected, 'Client paths differ from baseline: ' + str(sorted(actual ^ expected)[:12]))
    for name in paths:
        path = client / name
        check(path.is_dir() if name.endswith('/') else path.is_file(), 'Changed entry type: ' + name)
    verify_launcher(client)
    verify_payload_changes(paths, client)
    return paths


def verify_layout(path=ARCHIVE, *, paths=None, compare_payloads=False):
    if paths is None:
        paths = baseline_layout()
    with zipfile.ZipFile(path) as archive:
        check(member_paths(archive, NEW) == paths, 'ZIP entries differ from reviewed V5.1.8 layout')
        if compare_payloads:
            for info, name in zip(archive.infolist(), paths, strict=True):
                if info.is_dir():
                    check(info.file_size == 0, 'Nonempty ZIP directory record: ' + name)
                    continue
                with archive.open(info) as stream:
                    # Reading to EOF checks the ZIP member CRC as well.
                    check(hashlib.file_digest(stream, 'sha256').hexdigest() == sha256(CLIENT / name),
                          'ZIP contents differ from client: ' + name)
    return dict(same_paths_as_baseline=True, added=[], removed=[], changed=sorted(CHANGED_FILES),
                files=sum(not p.endswith('/') for p in paths),
                entries=len(paths), directories=sum(p.endswith('/') for p in paths))


def main():
    start = time.monotonic()
    if ARCHIVE.exists() or CHECKSUM.exists():
        raise FileExistsError('A V5.1.8 ZIP or checksum already exists. No files changed.')
    version = read(CLIENT / 'client_version.json')
    check(version['version'] == NEW[1:] and version['channel'] == 'beta', 'Unexpected client version')
    latest_code = latest_code_mtime_ns(CLIENT)
    for pattern in ('runtime-check/runtime_check_*.json', 'manager-runtime-check/manager_runtime_check_*.json'):
        report = max((BUILD / NEW).glob(pattern), key=lambda p: p.stat().st_mtime_ns, default=None)
        check(report is not None and report.stat().st_mtime_ns >= latest_code,
              'Missing current self-check: ' + pattern)
        data = read(report)
        check(data['ok'] and data['version'] == NEW, 'Invalid self-check: ' + pattern)
    frozen = read(BUILD / (NEW + '-frozen-verification.json'))
    check(frozen['phase'] == 'frozen' and frozen['version'] == NEW[1:] and frozen['ok']
          and frozen['release_file_hashes'] == {name: sha256(CLIENT / name) for name in CHANGED_FILES},
          'Run verify_package.py --frozen against this release before creating the ZIP')
    paths = baseline_layout()
    print('Creating', ARCHIVE, 'with', len(paths), 'entries', flush=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix='full-518-') as scratch:
        staged = Path(scratch) / ARCHIVE.name
        checksum = Path(scratch) / CHECKSUM.name
        with zipfile.ZipFile(staged, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=6,
                             strict_timestamps=False) as archive:
            for name in paths:
                archive.write(CLIENT / name, NEW + '/' + name)
        layout = verify_layout(staged, paths=paths, compare_payloads=True)
        digest = sha256(staged)
        checksum.write_text(f'{digest}  {ARCHIVE.name}\n', encoding='ascii')
        staged.rename(ARCHIVE)
        checksum.rename(CHECKSUM)
    report = dict(version=NEW[1:], date=datetime.now().astimezone().isoformat(), full=True,
                  method='zipfile/deflate level 6', source=str(CLIENT.relative_to(DIST.parent)),
                  **layout, sha256=digest, bytes=ARCHIVE.stat().st_size,
                  crc_verified=True, all_release_bytes_verified=True,
                  seconds=round(time.monotonic() - start, 2))
    (BUILD / (NEW + '-archive.json')).write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report))


if __name__ == '__main__':
    main()
