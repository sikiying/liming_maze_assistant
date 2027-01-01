"""Separate update channels, immutable promotion, local-only administration."""
import json
import shutil
import threading
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app_update as update
from server.battle_records_server import Handler, Service, ThreadingHTTPServer
from test_update_repository import RepositoryFixture
from test_app_update_page import UpdatePageTests
from update_page import UpdateStatusBar
from version_importer import VersionImporter


class ChannelRepositoryTests(RepositoryFixture):
    def add_beta(self):
        folder = self.root / 'beta-client'
        shutil.copytree(self.target, folder)
        update.write_version(folder, '4.37', channel='beta')
        self.repository.publish(folder, notes='测试说明', warm_cache=False)
        return folder

    def add_betas(self, *versions):
        for version in versions:
            update.write_version(self.target, version, channel='beta')
            self.repository.publish(self.target, notes='测试 ' + version, warm_cache=False)

    def test_promotion_uses_version_order_preserves_archives_and_is_idempotent(self):
        repo = self.repository
        self.add_betas('4.46.10', '4.46.9', '4.46.45', '5.0.0', '5.0.1')
        expected = ['4.46.9', '4.46.10', '4.46.45', '5.0.0']
        originals = {p: p.read_bytes() for p in repo.root.glob('versions/*/*')
                     if p.name in ('release.json', 'program.zip', 'notes.json')}
        repo.set_notes('4.46.9', '保留这条日志')
        self.assertEqual(repo.promote('5.0.0')['promoted_versions'], expected)
        self.assertEqual(repo.latest_version('stable'), '5.0.0')
        self.assertEqual(repo.latest_version('beta'), '5.0.1')
        self.assertEqual(repo.release('5.0.1')['channel'], 'beta')
        self.assertTrue(all(repo.release(v)['channel'] == 'stable' for v in expected))
        self.assertEqual(repo.notes('4.46.9')['notes'], '保留这条日志')
        self.assertFalse((repo.root / 'versions/4.36/channel.json').exists())
        self.assertEqual(repo.promote('5.0.0')['promoted_versions'], [])
        for path, content in originals.items():
            self.assertEqual(path.read_bytes(), content)

    def test_batch_rejects_stale_revision_and_undoes_failed_marker_or_pointer_writes(self):
        repo = self.repository
        self.add_betas('4.46.45', '5.0.0', '5.0.1')
        prior = repo.root / 'versions/4.46.45/channel.json'
        update.write_json(prior, {'channel': 'beta', 'extra': 'keep'})
        initial = prior.read_bytes()
        with self.assertRaisesRegex(ValueError, '日志已被修改'):
            repo.promote('5.0.1', expected_revision='stale')
        self.assertEqual(repo.release('4.46.45')['channel'], 'beta')
        for failed in ('versions/5.0.0/channel.json', 'latest.json'):
            def fail(path, data):
                if path == repo.root / failed:
                    raise OSError('simulated write failure')
                update.write_json(path, data)
            with self.subTest(failed=failed), patch('update_repository.write_json', side_effect=fail), \
                 self.assertRaises(OSError):
                repo.promote('5.0.1')
            self.assertEqual(prior.read_bytes(), initial)
            self.assertEqual(repo.latest_version(), '4.36')
            self.assertEqual([r['version'] for r in repo.versions() if r['channel']=='beta'],
                             ['5.0.1', '5.0.0', '4.46.45'])

    def test_auto_activation_during_promotion_cannot_replace_a_newer_stable(self):
        self.add_betas('4.46.45', '5.0.0')
        self.repository.promote('5.0.0')
        self.repository.activate('4.46.45', 'stable', only_if_newer=True)
        self.assertEqual(self.repository.latest_version(), '5.0.0')
        self.repository.activate('4.46.45', 'stable')
        self.assertEqual(self.repository.latest_version(), '4.46.45')

    def test_beta_is_opt_in_and_promotion_keeps_archive_and_preissued_packages(self):
        self.add_beta()
        self.assertEqual(self.repository.latest_version(), '4.36')
        self.assertEqual(self.repository.latest_version('beta'), '4.37')
        self.assertNotIn('4.37', [row['version'] for row in self.repository.versions('stable')])
        archive = self.repository.root / 'versions/4.37/program.zip'
        before = update.file_hash(archive)
        manifest = self.repository.manifest('4.35', channel='beta')
        package = self.repository.package('4.37', '4.35', expected_hash=manifest['package']['sha256'])
        package_hash = update.file_hash(package)
        notes = self.repository.notes('4.37')
        self.repository.promote('4.37', expected_revision=notes['revision'])
        self.assertEqual(self.repository.latest_version(), '4.37')
        self.assertEqual(self.repository.latest_version('beta'), '4.37')
        self.assertEqual(self.repository.release('4.37')['channel'], 'stable')
        self.assertEqual(update.file_hash(archive), before)
        self.assertEqual(update.file_hash(package), package_hash)

    def test_stable_target_rejects_unpromoted_beta_and_return_to_stable_is_explicit_rollback(self):
        self.add_beta()
        with self.assertRaises(FileNotFoundError):
            self.repository.manifest('4.35', '4.37', channel='stable')
        rollback = self.repository.manifest('4.37', channel='stable')
        self.assertTrue(rollback['rollback'])
        self.assertEqual(rollback['version'], '4.36')

    def test_new_upload_without_channel_defaults_to_beta_and_does_not_replace_stable(self):
        drop = self.root / 'upload-drop'
        drop.mkdir()
        folder = drop / 'new-build'
        shutil.copytree(self.target, folder)
        update.write_version(folder, '4.38')
        metadata = folder / update.VERSION_FILE
        raw = json.loads(metadata.read_text())
        raw.pop('channel')
        metadata.write_text(json.dumps(raw), encoding='utf-8')
        scanner = VersionImporter(drop, self.repository, log=lambda *_args, **_kwargs: None)
        scanner.scan_once()
        scanner.scan_once()
        self.assertEqual(self.repository.release('4.38')['channel'], 'beta')
        self.assertEqual(self.repository.latest_version(), '4.36')
        self.assertEqual(self.repository.latest_version('beta'), '4.38')

    def test_promotion_detects_stale_notes_and_does_not_downgrade_newer_stable(self):
        self.add_beta()
        notes = self.repository.notes('4.37')
        self.repository.set_notes('4.37', '已经修改')
        with self.assertRaisesRegex(ValueError, '日志已被修改'):
            self.repository.promote('4.37', expected_revision=notes['revision'])
        update.write_version(self.target, '4.38')
        self.repository.publish(self.target, warm_cache=False)
        self.repository.promote('4.37')
        self.assertEqual(self.repository.latest_version(), '4.38')

    def test_existing_unmarked_archives_remain_stable(self):
        path = self.repository.root / 'versions/4.36/release.json'
        data = json.loads(path.read_text())
        data.pop('channel')
        path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.repository.release('4.36')['channel'], 'stable')
        self.assertEqual(self.repository.latest_version(), '4.36')


class ChannelHttpTests(ChannelRepositoryTests):
    # The repository cases also run through an active service in this fixture.
    def setUp(self):
        super().setUp()
        self.service = Service(self.root / 'records.sqlite3', token='admin-token', updates_path=self.repository.root)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.service = self.service
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop_server)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(3)

    def test_admin_api_reports_all_changed_versions_and_leaves_later_beta_alone(self):
        self.add_betas('4.46.45', '5.0.0', '5.0.1')
        request = Request(self.origin + '/api/updates/promote/5.0.0', data=b'{}', headers={
            'Content-Type': 'application/json', 'X-API-Key': 'admin-token'})
        with urlopen(request) as response:
            self.assertEqual(json.load(response)['promoted_versions'], ['4.46.45', '5.0.0'])
        with urlopen(self.origin + '/api/updates/admin/versions') as response:
            versions = {row['version']: row['channel'] for row in json.load(response)['versions']}
        self.assertEqual(versions['4.46.45'], 'stable')
        self.assertEqual(versions['5.0.0'], 'stable')
        self.assertEqual(versions['5.0.1'], 'beta')

    def test_selected_channel_reaches_server_and_promoted_version_reaches_stable(self):
        self.add_beta()
        url = self.origin + '/api/updates/latest'
        self.assertEqual(update.latest_release_version(url, '4.35'), '4.36')
        self.assertEqual(update.latest_release_version(url, '4.35', channel='beta'), '4.37')
        manifest, source = update.check_update(url, '4.35', channel='beta')
        self.assertIn('channel=beta', source)
        downloaded = self.root / 'downloaded-beta.zip'
        update.download_package(manifest, source, downloaded)
        stage, _ = update.stage_package(downloaded, self.base, expected=manifest)
        self.assertEqual(update.verify_install(self.base, stage)['version'], '4.37')
        request = Request(self.origin + '/api/updates/promote/4.37', data=b'{}', headers={
            'Content-Type': 'application/json', 'X-API-Key': 'admin-token'})
        with urlopen(request) as response:
            self.assertEqual(json.load(response)['channel'], 'stable')
        self.assertEqual(update.check_update(url, '4.35')[0]['version'], '4.37')

    def test_admin_page_and_every_admin_api_reject_remote_host_even_with_token(self):
        paths = ['/updates', '/updates/', '/api/updates/admin/versions', '/api/updates/notes/4.36',
                 '/api/updates/import-status']
        for path in paths:
            request = Request(self.origin + path, headers={'Host': 'public.example', 'X-API-Key': 'admin-token'})
            with self.subTest(path=path), self.assertRaises(HTTPError) as error:
                urlopen(request)
            self.assertEqual(error.exception.code, 403)
        for path in ('/api/updates/notes/4.36', '/api/updates/promote/4.36'):
            request = Request(self.origin + path, data=b'{}', headers={
                'Host': 'public.example', 'X-API-Key': 'admin-token', 'Content-Type': 'application/json'})
            with self.assertRaises(HTTPError) as error:
                urlopen(request)
            self.assertEqual(error.exception.code, 403)
        # Public client update APIs remain usable by other machines.
        request = Request(self.origin + '/api/updates/versions', headers={'Host': 'public.example'})
        with urlopen(request) as response:
            self.assertEqual(json.load(response)['latest'], '4.36')

    def test_local_admin_rejects_forwarding_and_cross_origin_and_keeps_token_guard(self):
        with urlopen(self.origin + '/updates') as response:
            self.assertIn('转为正式版', response.read().decode('utf-8'))
        for headers in ({'X-Forwarded-For': '203.0.113.7'}, {'Host': 'localhost'}, {'Origin': 'https://evil.invalid'}):
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(self.origin + '/updates', headers=headers))
            self.assertEqual(error.exception.code, 403)
        request = Request(self.origin + '/api/updates/promote/4.36', data=b'{}', headers={'Content-Type': 'application/json'})
        with self.assertRaises(HTTPError) as error:
            urlopen(request)
        self.assertEqual(error.exception.code, 401)


class LocalPeerGuardTests(unittest.TestCase):
    def test_spoofing_loopback_host_from_another_machine_never_passes(self):
        handler = SimpleNamespace(headers={'Host': '127.0.0.1:15565', 'X-API-Key': 'known-token'},
                                  client_address=('192.0.2.20', 50000), _json=Mock())
        self.assertFalse(Handler._local_update_admin(handler))
        self.assertEqual(handler._json.call_args.args[0], 403)


class ChannelPageTests(UpdatePageTests):
    def test_switch_channel_persists_preference_and_invalidates_staged_old_channel(self):
        self.page.staged = self.root / 'old-stage'
        self.page.install_button.configure(state='normal')
        self.page.channel_var.set('测试版')
        with patch('update_page.check_update', return_value=(self.manifest, 'https://example.test/latest')) as check:
            self.page._channel_changed()
            self.finish_worker()
        self.assertIsNone(self.page.staged)
        self.assertEqual(str(self.page.install_button['state']), 'disabled')
        self.assertEqual(check.call_args.kwargs['channel'], 'beta')
        self.assertEqual(update.configured_update_channel(self.base), 'beta')
        self.assertEqual(self.page.channel_var.get(), '测试版')

    def test_startup_notice_uses_beta_preference_and_refreshes_if_channel_changes_during_check(self):
        update.write_json(self.base / 'config/update_settings.json', {'url': 'https://example.test/latest', 'channel': 'beta'})
        bar = UpdateStatusBar(self.window, app_dir=self.base, data_dir=self.base, on_open=Mock(), auto_check=False)
        try:
            with patch('update_page.latest_release_version', return_value='4.37') as latest:
                bar.check()
                deadline = time.monotonic()+3
                while bar.busy and time.monotonic() < deadline:
                    self.window.update()
                    time.sleep(.01)
            latest.assert_called_once_with('https://example.test/latest', '4.35', channel='beta')
            self.assertIn('测试版', bar.status_var.get())
        finally:
            bar.close()
            bar.destroy()


if __name__ == '__main__':
    unittest.main()
