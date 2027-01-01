"""Read the two releases with the V5.1.0 server, without staging or starting a service."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
from zipfile import ZipFile


BUILD = Path(__file__).resolve().parents[1]
DIST = BUILD.parent / 'dist'
BASE_VERSION, VERSION = '5.1.6', '5.1.7'
BASE_SHA256 = json.loads((BUILD / f'V{BASE_VERSION}-package-verification.json').read_text('utf-8-sig'))['full']['sha256']
SERVER_VERSION = '5.1.0'
SERVER_SOURCE = DIST / f'V{SERVER_VERSION}_server' / 'source'
CLIENT = DIST / f'V{VERSION}'
SPLIT_MODULES = {'_internal/liming_maze_assistant.pyc', '_internal/multi_account_manager_app.pyc'}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def deployed_parser():
    check(SERVER_SOURCE.is_dir() and SERVER_SOURCE.resolve() == SERVER_SOURCE, 'Missing deployed server source')
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(SERVER_SOURCE))
    import app_update
    import version_importer
    import update_repository
    for module in (app_update, version_importer, update_repository):
        check(Path(module.__file__).resolve().parent == SERVER_SOURCE, 'Wrong parser origin: ' + module.__name__)
    check(app_update.APP_VERSION == SERVER_VERSION, 'Wrong server version')
    return version_importer.ClientSource


def check_release(bundle, prefix):
    """Compare every ZIP member to the release tree, including empty directories."""
    check(CLIENT.is_dir() and CLIENT.resolve() == CLIENT, 'Missing or redirected client directory')
    actual = set()
    for path in CLIENT.rglob('*'):
        check(path.resolve() == path and (path.is_file() or path.is_dir()), 'Invalid release path: ' + str(path))
        actual.add(path.relative_to(CLIENT).as_posix())
    archived, files = set(), set()
    for item in bundle.infolist():
        check(item.filename.startswith(prefix), 'Member outside client: ' + item.filename)
        name = item.filename[len(prefix):].removesuffix('/')
        if not name:
            check(item.is_dir() and not item.file_size, 'Invalid archive root')
            continue
        check(name in actual, 'Unexpected archive member: ' + name)
        archived.add(name)
        archived.update(p.as_posix() for p in PurePosixPath(name).parents if p.parts)
        path = CLIENT / name
        if item.is_dir():
            check(path.is_dir() and not item.file_size, 'Directory mismatch: ' + name)
            continue
        check(path.is_file() and path.stat().st_size == item.file_size, 'File size mismatch: ' + name)
        with bundle.open(item) as stream:
            # Reading the complete member validates its CRC as well.
            check(hashlib.file_digest(stream, 'sha256').hexdigest() == digest(path),
                  'Release file differs from ZIP: ' + name)
        files.add(name)
    check(archived == actual, 'Missing release paths: ' + str(sorted(actual - archived)[:20]))
    check(SPLIT_MODULES <= files, 'Missing split application modules')
    check({f for f in files if '/' not in f and f.lower().endswith('.exe')} == {'多开账户管理.exe'},
          'Expected only the account manager executable at client root')
    return len(files)


def report():
    parser = deployed_parser()
    packages = {}
    for version in (BASE_VERSION, VERSION):
        path = DIST / f'V{version}.zip'
        sha = digest(path)
        check(path.with_suffix('.zip.sha256').read_text('utf-8-sig').split() == [sha, path.name],
              'ZIP checksum file mismatch: ' + path.name)
        if version == BASE_VERSION:
            check(sha == BASE_SHA256, 'The published V5.1.6 package changed')
        source = parser(path)
        check(source.version == version and source.channel == 'beta' and source.prefix == f'V{version}/',
              'Client version, channel or root mismatch: ' + path.name)
        with ZipFile(path) as bundle:
            count = (check_release(bundle, source.prefix) if version == VERSION else
                     sum(not member.is_dir() for member in bundle.infolist()))
        packages[version] = dict(file=path.name, sha256=sha, bytes=path.stat().st_size, files=count,
                                 channel=source.channel, prefix=source.prefix, recognized=True)
    current = packages[VERSION]
    result = dict(ok=True, server=SERVER_VERSION, client=VERSION, channel=current['channel'], files=current['files'],
                  zip_size=current['bytes'], read_only=True, checked_at=datetime.now(timezone.utc).isoformat(),
                  recognized_versions=list(packages), packages=packages, all_release_bytes_verified=True,
                  split_modules=sorted(SPLIT_MODULES), service_started=False)
    output = BUILD / f'V{VERSION}-recognition.json'
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(output, result)


if __name__ == '__main__':
    report()
