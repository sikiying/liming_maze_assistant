"""Stage V5.1.8 from V5.1.7 without modifying historical artifacts or local settings.

Use --check-base to audit the baseline alone. Run without arguments after
upstream review, source tests and release note updates. Run both self-checks
against the resulting dist directory before verify_package.py --frozen.
"""
import argparse
import json
import marshal
import os
from pathlib import Path
import py_compile
import shutil
import sys
import tempfile
from unittest.mock import patch

from archive_full import (
    ARCHIVE, BUILD, CHANGED_FILES, CHANGED_MODULES, CHECKSUM, CLIENT, DIST, LOOSE_CHANGES, NEW,
    OLD, ROOT, baseline_layout, baseline_report, check, read, sha256,
)


BASE = DIST / OLD


def write_json(path, data, *, newline=False):
    text = json.dumps(data, ensure_ascii=False, indent=2) + ('\n' if newline else '')
    path.write_text(text, encoding='utf-8', newline='\r\n')


def stage(scratch):
    from verify_package import audit, expected_manifest, expected_relic_catalog, verify_public_config
    from cn_release import public_analysis, public_roles, public_sync
    from app_update import APP_VERSION

    check(APP_VERSION == NEW[1:] and NEW in (ROOT / 'UPDATE_README.md').read_text('utf-8-sig'),
          'Update APP_VERSION and UPDATE_README.md before staging')
    previous = baseline_report['frozen'][0]['module_source_sha256']
    changed = {key.split('/')[-1] for key, digest in previous.items()
               if sha256(ROOT / (key.split('/')[-1] + '.py')) != digest}
    check(changed == CHANGED_MODULES, 'Unexpected changed source set: ' + str(sorted(changed)))
    sidecars = {name for name, digest in baseline_report['loose_source_sha256'].items() if sha256(ROOT / name) != digest}
    check(sidecars == {'labyrinth_guilds.py'}, 'Unexpected changed sidecar set: ' + str(sorted(sidecars)))
    staged = scratch / NEW
    shutil.copytree(BASE, staged)
    write_json(staged / 'client_version.json', dict(read(BASE / 'client_version.json'), version=APP_VERSION),
               newline=True)
    for name in LOOSE_CHANGES:
        shutil.copyfile(ROOT / name, staged / name)
    write_json(staged / 'config/relic_catalog.json', expected_relic_catalog())
    write_json(staged / 'config/role_weights.json', public_roles())
    write_json(staged / 'config/battle_analysis_units.json', public_analysis())
    write_json(staged / 'config/data_sync_baseline.json', public_sync(staged))
    write_json(staged / 'release_config_manifest.json', expected_manifest(staged))
    for name in sorted(CHANGED_MODULES):
        source = ROOT / (name + '.py')
        destination = staged / '_internal' / (name + '.pyc')
        py_compile.compile(str(source), cfile=str(destination), dfile=source.name, doraise=True,
                           optimize=0, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        code = marshal.loads(destination.read_bytes()[16:])
        check(code.co_filename == source.name, 'Absolute path in compiled module: ' + name)
        audit.verify_module(name, code)
    print('Verifying public settings, release signatures and all staged files', flush=True)
    verify_public_config(staged)
    baseline_layout(staged)
    check(not any(os.path.lexists(p) for p in (CLIENT, ARCHIVE, CHECKSUM)), 'Release already exists')
    staged.rename(CLIENT)
    print(json.dumps({'staged': str(CLIENT.relative_to(ROOT)), 'changes': sorted(CHANGED_FILES)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-base', action='store_true', help='Only verify the V5.1.7 directory and ZIP')
    args = parser.parse_args()
    check(BUILD.resolve() == BUILD and DIST.resolve() == DIST, 'Redirected workspace path')
    if not args.check_base:
        check(sys.version_info[:2] == (3, 11), 'Use the project Python 3.11 build environment')
        check(not any(os.path.lexists(p) for p in (CLIENT, ARCHIVE, CHECKSUM)), 'Release already exists')
    print('Verifying V5.1.7 files against the published ZIP and pinned SHA-256', flush=True)
    paths = baseline_layout(BASE)
    print('Verified', len(paths), 'archive entries', flush=True)
    if args.check_base:
        return
    with tempfile.TemporaryDirectory(dir=BUILD, prefix='stage-518-') as folder:
        scratch = Path(folder)
        with patch.object(tempfile, 'tempdir', folder), patch.dict(os.environ, {
                'LIMING_MAZE_USER_DATA_DIR': str(scratch / 'user'),
                'LIMING_MAZE_LEGACY_HOME': str(scratch / 'legacy'),
                'TMP': folder, 'TEMP': folder, 'PYTHONDONTWRITEBYTECODE': '1'}):
            stage(scratch)


if __name__ == '__main__':
    main()
