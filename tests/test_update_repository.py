"""Integrated HTTP upgrades, retained releases and explicit historical rollbacks."""
import copy
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

import app_update as update
import update_repository as repository_module
from test_app_update import UpdateFixture
from update_repository import UpdateRepository, parse_notes_batch
from server.battle_records_server import Handler, Service, ThreadingHTTPServer


class RepositoryFixture(UpdateFixture):
    def setUp(self):
        super().setUp()
        self.repository = UpdateRepository(self.root / 'repository')
        self.repository.publish(self.base, notes='旧版')
        self.repository.publish(self.target, notes='新版')


class BatchNotesParserTests(unittest.TestCase):
    def test_paste_build_titles_and_files_distinguishes_version_references_from_headings(self):
        text = ('\ufeff V4.46.33（测试版）\r\n\r\n修复旧版\r\nV4.46.32 用户可直接升级。\r\n\r\n'
                '自动黎明界 V5.0.0 试用版\n第一行\n\n第二行\n'
                '## [v5.0.1]\n新内容\n【V5.0.2】：单行日志\n版本号：5.0.3 更新日志\n日志\n'
                '5.0.4\n测试\nV5.0.5 试用版 · 完整客户端\n正文')
        files = [{'name': 'V5.0.6-release-notes.txt', 'text': '\ufeffV5.0.6 试用版 · 完整客户端\r\n\r\n第六版\r\n'},
                 {'name': '5.0.7.txt', 'text': '第七版'}]
        self.assertEqual(parse_notes_batch(text, files), {
            '4.46.33': '修复旧版\nV4.46.32 用户可直接升级。', '5.0.0': '第一行\n\n第二行',
            '5.0.1': '新内容', '5.0.2': '单行日志', '5.0.3': '日志', '5.0.4': '测试',
            '5.0.5': '正文', '5.0.6': '第六版', '5.0.7': '第七版'})

    def test_rejects_empty_unframed_invalid_duplicate_and_excessive_sections(self):
        for text in ('', '无标题\nV5.0.1\n内容', 'V5.0.1\n \nV5.0.2\n内容',
                     'V5.0.1\n有效\nV5.0.x\n无效', 'V5.0.1\n有效\nV5.0.10\n无效',
                     'V4.36\n甲\nV4.36.0\n乙', 'V5.0.1\n甲\nv5.0.1\n乙',
                     'V5.0.1\n含\x00字符', 'V5.0.1\n' + '长' * 50001,
                     '\n'.join(f'V4.46.{i}\n日志' for i in range(51))):
            with self.subTest(text=text[:40]), self.assertRaises(ValueError):
                parse_notes_batch(text, [])
        for name, content in [('V5.0.1.txt', '重复版本'), ('V5.0.2.txt', 'V5.0.3\n不匹配'),
                              ('../V5.0.2.txt', '内容'), ('V5.0.2.txt', ''),
                              ('V5.0.2.txt', 'V5.0.2\n甲\nV5.0.3\n乙')]:
            with self.subTest(file=name, content=content), self.assertRaises(ValueError):
                parse_notes_batch('V5.0.1\n第一版', [{'name': name, 'text': content}])


class BatchNotesTests(RepositoryFixture):
    def test_validates_every_revision_and_archive_before_first_write(self):
        repo = self.repository
        text = 'V4.35\n甲\nV4.36\n乙'
        revisions = {item['version']: item['revision'] for item in repo.preview_notes_batch(text)}
        repo.set_notes('4.36', '其他窗口写入')
        for invalid in (None, {}, {'4.35': revisions['4.35']}, revisions):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                repo.set_notes_batch(text, expected_revisions=invalid)
        with self.assertRaisesRegex(FileNotFoundError, 'V4.37'):
            repo.set_notes_batch('V4.35\n甲\nV4.37\n乙',
                                 expected_revisions={'4.35': revisions['4.35'], '4.37': 'missing'})
        self.assertFalse((repo.root / 'versions/4.35/notes.json').exists())
        self.assertEqual(repo.notes('4.36')['notes'], '其他窗口写入')

    def test_io_failure_restores_existing_override_and_removes_new_override(self):
        repo = self.repository
        update.write_version(self.target, '5.0.0', channel='beta')
        repo.publish(self.target, notes='测试说明', warm_cache=False)
        repo.set_notes('4.35', '已经修改')
        text = 'V4.35\n甲\nV4.36\n乙\nV5.0.0\n丙'
        revisions = {item['version']: item['revision'] for item in repo.preview_notes_batch(text)}
        before = {path: path.read_bytes() for path in repo.root.rglob('*.json')}

        def fail_last(path, data):
            if path.parent.name == '5.0.0':
                raise OSError('disk error')
            update.write_json(path, data)

        with patch.object(repository_module, 'write_json', side_effect=fail_last), self.assertRaises(OSError):
            repo.set_notes_batch(text, expected_revisions=revisions)
        self.assertEqual({path: path.read_bytes() for path in repo.root.rglob('*.json')}, before)
        result = repo.set_notes_batch(text, expected_revisions=revisions)
        self.assertEqual(result['saved_versions'], ['4.35', '4.36', '5.0.0'])
        self.assertEqual(UpdateRepository(repo.root).notes('5.0.0')['notes'], '丙')
        self.assertEqual(repo.notes('5.0.0')['channel'], 'beta')
        for path, original in before.items():
            if path.name != 'notes.json':
                self.assertEqual(path.read_bytes(), original)


class RepositoryTests(RepositoryFixture):
    def test_workerless_old_cache_is_rebuilt_without_replacing_issued_packages(self):
        helper = '_internal/apply_incremental_update.ps1'
        raw = Path(update.__file__).with_name('apply_incremental_update.ps1').read_bytes()
        for client in (self.base, self.target):
            (client / helper).write_bytes(raw)
        repository = UpdateRepository(self.root / 'helper-repository')
        repository.publish(self.base, notes='base', warm_cache=False)
        repository.publish(self.target, notes='target', warm_cache=False)
        snapshot = repository.root / 'versions/4.36/program.zip'
        snapshot_hash = update.file_hash(snapshot)
        with patch.object(repository_module, 'PACKAGE_CACHE_POLICY', 'frozen_modules_v1'), \
                patch.object(repository_module, 'INSTALLER_PATH', 'old-policy-omits-unchanged-worker'):
            old_cache = repository._package_directory('4.36', '4.35', 'target')
            old_cache.parent.mkdir(parents=True, exist_ok=True)
            repository._build_archive_delta('4.35', '4.36', old_cache, 'target')
        original = json.loads((old_cache / 'latest.json').read_text(encoding='utf-8'))
        old_hash = original['package']['sha256']
        self.assertNotIn(helper, {row['path'] for row in original['files']})
        fixed = repository.manifest('4.35', '4.36')
        self.assertNotEqual(fixed['package']['sha256'], old_hash)
        worker = next(row for row in fixed['files'] if row['path'] == helper)
        self.assertEqual(worker['sha256'], worker['previous_sha256'])
        self.assertEqual(repository.package('4.36', '4.35', expected_hash=old_hash).parent, old_cache)
        self.assertEqual(update.file_hash(snapshot), snapshot_hash)
        stage, _ = update.stage_package(repository.package('4.36', '4.35'), self.base)
        self.assertEqual((stage / 'files' / helper).read_bytes(), raw)


    def test_zero_patch_spelling_cannot_overwrite_an_existing_legacy_version(self):
        archive = self.repository.root / 'versions/4.35/program.zip'
        original = archive.read_bytes()
        update.write_version(self.base, '4.35.0')
        with self.assertRaisesRegex(ValueError, '已存档'):
            self.repository.publish(self.base)
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(len(self.repository.versions()), 2)
        self.assertFalse((self.repository.root / 'versions/4.35.0').exists())

    def test_editing_release_notes_preserves_archives_and_already_issued_packages(self):
        original = self.repository.manifest('4.35', '4.36')
        old_hash = original['package']['sha256']
        old_package = self.repository.package('4.36', '4.35', expected_hash=old_hash).read_bytes()
        archived = (self.repository.root / 'versions/4.36/program.zip').read_bytes()
        previous = self.repository.notes('4.36')
        self.repository.set_notes('4.36', '新增：独立日志\n修复：启动时隐藏助手', expected_revision=previous['revision'])
        current = self.repository.manifest('4.35', '4.36')
        self.assertEqual(current['notes'], '新增：独立日志\n修复：启动时隐藏助手')
        self.assertNotEqual(current['package']['sha256'], old_hash)
        self.assertEqual(self.repository.package('4.36', '4.35', expected_hash=old_hash).read_bytes(), old_package)
        self.assertEqual((self.repository.root / 'versions/4.36/program.zip').read_bytes(), archived)
        for manifest in (original, current):
            path = self.repository.package('4.36', '4.35', expected_hash=manifest['package']['sha256'])
            stage, _ = update.stage_package(path, self.base, expected=manifest)
            update.verify_install(self.base, stage)
        self.assertEqual(UpdateRepository(self.repository.root).notes('4.36')['notes'], current['notes'])
        with self.assertRaisesRegex(ValueError, '其他窗口'):
            self.repository.set_notes('4.36', 'stale edit', expected_revision=previous['revision'])

    def test_each_version_has_independent_archive_and_no_private_files(self):
        self.assertEqual([r['version'] for r in self.repository.versions()], ['4.36', '4.35'])
        for version in ('4.35', '4.36'):
            directory = self.repository.root / 'versions' / version
            self.assertTrue((directory / 'release.json').is_file())
            with zipfile.ZipFile(directory / 'program.zip') as bundle:
                names = bundle.namelist()
                self.assertIn('files/liming_maze_assistant.exe', names)
                self.assertFalse(any('/config/' in name or '/data/' in name or 'accounts.json' in name for name in names))
        self.assertEqual(self.repository.latest_version(), '4.36')

    def test_upgrade_and_rollback_packages_match_the_selected_baseline(self):
        for base, target, client in (('4.35', '4.36', self.base), ('4.36', '4.35', self.target)):
            manifest = self.repository.manifest(base, target)
            self.assertEqual(manifest['base_version'], base)
            self.assertEqual(manifest['version'], target)
            self.assertEqual(manifest.get('rollback', False), base == '4.36')
            package = self.repository.package(target, base)
            stage, _ = update.stage_package(package, client, expected=manifest)
            update.verify_install(client, stage)
        self.assertEqual(self.repository.manifest('4.36')['status'], 'current')

    def test_same_version_cannot_be_replaced_and_activation_preserves_history(self):
        archive = self.repository.root / 'versions/4.35/program.zip'
        original = update.file_hash(archive)
        (self.base / 'assets/a.bin').write_bytes(b'different same-version build')
        with self.assertRaisesRegex(ValueError, '不能覆盖'):
            self.repository.publish(self.base)
        self.assertEqual(update.file_hash(archive), original)
        self.repository.activate('4.35')
        self.assertEqual(self.repository.latest_version(), '4.35')
        self.assertTrue(self.repository.manifest('4.36')['rollback'])
        self.assertEqual(len(self.repository.versions()), 2)

    def test_missing_base_and_traversal_never_fall_back_to_unchecked_updates(self):
        with self.assertRaises(FileNotFoundError):
            self.repository.manifest('4.34', '4.36')
        for version in ('../data', '4.35/../../x', '4.36:stream', ''):
            with self.subTest(version=version), self.assertRaises(ValueError):
                self.repository.release(version)

    def test_corrupt_cached_package_is_refused(self):
        package = self.repository.package('4.36', '4.35')
        package.write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, '校验失败'):
            self.repository.manifest('4.35', '4.36')
        self.assertTrue((self.repository.root / 'versions/4.35/program.zip').is_file())

    def test_rollback_requires_explicit_flag_and_correct_current_version(self):
        rollback = self.repository.manifest('4.36', '4.35')
        bad = copy.deepcopy(rollback)
        del bad['rollback']
        with self.assertRaisesRegex(ValueError, '回退'):
            update.validate_manifest(bad)
        with self.assertRaisesRegex(ValueError, '适用于'):
            update.compatible_manifest(rollback, '4.37')


class UpdateHttpTests(RepositoryFixture):
    def setUp(self):
        super().setUp()
        self.service = Service(self.root / 'records.sqlite3', token='record-token',
                               updates_path=self.repository.root)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.service = self.service
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop_server)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.url = self.origin + '/api/updates/latest'

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(3)

    def test_full_patch_version_is_preserved_in_http_lists_manifests_and_downloads(self):
        update.write_version(self.target, '4.46.0')
        self.repository.publish(self.target, notes='完整版本号与票数显示')
        rows = update.list_versions(self.url)
        self.assertEqual(rows['latest'], '4.46.0')
        self.assertEqual(rows['versions'][0]['version'], '4.46.0')
        manifest, source = update.check_update(self.url, '4.35')
        self.assertEqual(manifest['version'], '4.46.0')
        self.assertIn('/4.46.0/', manifest['package']['url'])
        package = self.root / 'full-version-download.zip'
        update.download_package(manifest, source, package)
        stage, _ = update.stage_package(package, self.base, expected=manifest)
        self.assertEqual(update.verify_install(self.base, stage)['version'], '4.46.0')
        self.assertEqual(self.repository.manifest('4.46')['status'], 'current')
        with urlopen(self.origin + '/health', timeout=2) as response:
            self.assertIn(update.APP_VERSION, response.headers['Server'])

    def test_existing_server_delivers_versions_download_and_explicit_rollback(self):
        rows = update.list_versions(self.url)
        self.assertEqual(rows['latest'], '4.36')
        self.assertEqual(len(rows['versions']), 2)
        for current, target, client in (('4.35', '4.36', self.base), ('4.36', '4.35', self.target)):
            manifest, source = update.check_update(self.url, current, target)
            download = self.root / (current + '-download.zip')
            update.download_package(manifest, source, download)
            stage, _ = update.stage_package(download, client, expected=manifest)
            self.assertEqual(update.verify_install(client, stage)['version'], target)
        self.assertEqual(update.check_update(self.origin, '4.36')[0]['status'], 'current')

    def test_version_notes_editor_requires_authorization_and_updates_client_visible_notes(self):
        with urlopen(self.origin + '/updates') as response:
            self.assertIn('保存此版本日志', response.read().decode('utf-8'))
        with urlopen(self.origin + '/api/updates/notes/4.36') as response:
            current = json.load(response)
        payload = json.dumps(dict(notes='测试更新日志\n支持多账号', revision=current['revision'])).encode('utf-8')
        request = Request(self.origin + '/api/updates/notes/4.36', data=payload, headers={'Content-Type': 'application/json'})
        with self.assertRaises(HTTPError) as error:
            urlopen(request)
        self.assertEqual(error.exception.code, 401)
        request.add_header('X-API-Key', 'record-token')
        with urlopen(request) as response:
            self.assertEqual(json.load(response)['notes'], '测试更新日志\n支持多账号')
        manifest, _ = update.check_update(self.origin, '4.35')
        self.assertEqual(manifest['notes'], '测试更新日志\n支持多账号')
        request.add_header('Origin', 'https://unrelated.invalid')
        with self.assertRaises(HTTPError) as error:
            urlopen(request)
        self.assertEqual(error.exception.code, 403)

    def test_batch_ui_preview_save_and_retry_are_local_authorized_and_revision_checked(self):
        with urlopen(self.origin + '/updates') as response:
            page = response.read().decode('utf-8')
        for token in ('批量录入日志', '批量保存日志', 'type="file" accept=".txt" multiple', '保存此版本日志', '转为正式版'):
            self.assertIn(token, page)
        payload = {'text': 'V4.35\n旧版', 'files': [{'name': 'V4.36-release-notes.txt',
                                                    'text': 'V4.36（测试版）\n新版改动\n第二行'}]}

        def post(suffix, **headers):
            request = Request(self.origin + '/api/updates/notes/batch' + suffix,
                              data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json',
                              'X-API-Key': 'record-token', **headers})
            with urlopen(request, timeout=5) as response:
                return json.load(response)

        for suffix in ('/preview', ''):
            for headers, code in (({'X-API-Key': ''}, 401), ({'Host': 'external.invalid'}, 403),
                                  ({'Origin': 'https://external.invalid'}, 403),
                                  ({'X-Forwarded-For': '127.0.0.1'}, 403)):
                with self.subTest(suffix=suffix, headers=headers), self.assertRaises(HTTPError) as error:
                    post(suffix, **headers)
                self.assertEqual(error.exception.code, code)
        with self.assertRaises(HTTPError) as error:
            post('')
        self.assertEqual(error.exception.code, 400)
        preview = post('/preview')['items']
        self.assertEqual(preview[1]['notes'], '新版')
        self.assertEqual(preview[1]['new_notes'], '新版改动\n第二行')
        self.assertEqual(self.repository.notes('4.36')['notes'], '新版')
        payload['revisions'] = {row['version']: row['revision'] for row in preview}
        result = post('')
        self.assertEqual(result['saved_versions'], ['4.36'])
        self.assertEqual(result['unchanged_versions'], ['4.35'])
        self.assertFalse((self.repository.root / 'versions/4.35/notes.json').exists())
        manifest, _ = update.check_update(self.origin, '4.35')
        self.assertEqual(manifest['notes'], '新版改动\n第二行')
        with self.assertRaises(HTTPError) as error:
            post('')
        self.assertEqual(error.exception.code, 400)
        self.assertIn('V4.36', json.load(error.exception)['error'])
        payload.clear()
        payload['text'] = 'V4.35\n不应保存\nV5.0.7\n还未归档'
        with self.assertRaises(HTTPError) as error:
            post('/preview')
        self.assertEqual(error.exception.code, 404)
        self.assertIn('V5.0.7', json.load(error.exception)['error'])
        self.assertEqual(self.repository.notes('4.35')['notes'], '旧版')

    def test_default_url_follows_existing_record_server_and_preserves_prefix(self):
        from app_update import default_update_url
        settings = self.base / 'config/battle_records.json'
        settings.write_text(json.dumps({'uploadUrl': self.origin + '/prefix/api/records'}), encoding='utf-8')
        with patch.dict('os.environ', {'LIMING_MAZE_BATTLE_RECORD_URL': '', 'LIMING_MAZE_BATTLE_RECORD_CONFIG': ''}):
            self.assertEqual(default_update_url(self.base), self.origin + '/prefix/api/updates/latest')
        with patch.dict('os.environ', {'LIMING_MAZE_BATTLE_RECORD_URL': self.origin + '/api/records'}):
            self.assertEqual(default_update_url(self.base), self.url)
        self.assertEqual(update.package_download_url(self.origin + '/prefix/api/updates/latest',
            '/api/updates/packages/4.36/4.35/a.zip'), self.origin + '/prefix/api/updates/packages/4.36/4.35/a.zip')

    def test_without_token_notes_can_be_edited_locally_but_reject_remote_host(self):
        self.service.token = ''
        payload = json.dumps({'notes': '本机保存的日志'}).encode('utf-8')
        request = Request(self.origin + '/api/updates/notes/4.36', data=payload,
                          headers={'Content-Type': 'application/json'})
        with urlopen(request) as response:
            self.assertEqual(json.load(response)['notes'], '本机保存的日志')
        request = Request(self.origin + '/api/updates/notes/4.36', data=payload,
                          headers={'Content-Type': 'application/json', 'Host': 'public-server.invalid'})
        with self.assertRaises(HTTPError) as error:
            urlopen(request)
        self.assertEqual(error.exception.code, 403)

    def test_public_updates_do_not_disable_existing_record_token_or_export_auth(self):
        self.assertEqual(update.check_update(self.url, '4.36')[0]['status'], 'current')
        with self.assertRaises(HTTPError) as error:
            urlopen(self.origin + '/api/records/export')
        self.assertEqual(error.exception.code, 401)
        with urlopen(self.origin + '/health') as response:
            self.assertTrue(json.load(response)['ok'])

    def test_bad_queries_unknown_versions_and_path_traversal_are_rejected(self):
        for path, code in (
            ('/api/updates/latest?current=4.34', 404),
            ('/api/updates/latest?current=4.35&current=4.36', 400),
            ('/api/updates/latest?current=', 400),
            ('/api/updates/latest?file=../data', 400),
            ('/api/updates/versions/../../data', 400),
            ('/api/updates/packages/4.36/4.35/release.json', 400),
            ('/api/updates/packages/4.36/4.35/' + '0' * 64 + '.zip', 404),
        ):
            with self.subTest(path=path), self.assertRaises(HTTPError) as error:
                urlopen(self.origin + path)
            self.assertEqual(error.exception.code, code)


if __name__ == '__main__':
    unittest.main()
