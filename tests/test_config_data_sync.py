import copy
import gc
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import config_data_sync as sync
from runtime_support import atomic_json


ROOT = Path(__file__).resolve().parents[1]
URL = 'https://example.invalid/api/config-data'


def role(identity='1001', weight=50):
    return dict(unit_id=identity, name='角色' + identity, attr='火', profession='输出', weight=weight,
                templates={'3': 'unit/icon_unit_100131.png'})


class DataMergeTests(unittest.TestCase):
    def test_incremental_updates_untouched_rows_and_keeps_local_changes_additions_and_deletions(self):
        old = [role(str(i)) for i in range(4)]
        baseline = sync.seed_baseline({'roles': old})['roles']
        local = copy.deepcopy(old[:3]) + [role('local')]
        local[1]['weight'] = 99
        remote = [role(str(i), 75) for i in range(5)]
        result, state, counts = sync.merge_dataset('roles', local, remote, baseline)
        self.assertEqual({r['unit_id']: r['weight'] for r in result}, {'0': 75, '1': 99, '2': 75, 'local': 50, '4': 75})
        self.assertEqual(counts, dict(added=1, updated=2, kept=3, same=0, removed=0))
        self.assertEqual(state['1'], baseline['1'])
        self.assertEqual(state['3'], baseline['3'])
        self.assertNotEqual(state['0'], baseline['0'])

    def test_unknown_baseline_preserves_differences_and_links_identical_rows(self):
        result, state, counts = sync.merge_dataset('roles', [role('1', 88), role('2')], [role('1'), role('2'), role('3')])
        self.assertEqual([r['weight'] for r in result], [88, 50, 50])
        self.assertEqual((counts['kept'], counts['same'], counts['added']), (1, 1, 1))
        self.assertNotIn('1', state)
        self.assertIn('2', state)

    def test_replace_uses_server_rows_order_and_removes_local_only(self):
        local, remote = [role('local'), role('1', 88)], [role('1'), role('new')]
        result, state, counts = sync.merge_dataset('roles', local, remote, mode='replace')
        self.assertEqual(result, remote)
        self.assertEqual(counts['removed'], 1)
        self.assertEqual(set(state), {'1', 'new'})

    def test_weights_and_runtime_are_compared_per_setting(self):
        baseline = sync.seed_baseline({'attributes': {'火': 10, '水': 20}})['attributes']
        result, _, counts = sync.merge_dataset('attributes', {'火': 99, '水': 20, '风': 5}, {'火': 15, '水': 25, '暗': 1}, baseline)
        self.assertEqual(result, {'火': 99, '水': 25, '风': 5, '暗': 1})
        self.assertEqual(counts['kept'], 2)

    def test_saving_numeric_values_as_floats_does_not_create_false_local_changes(self):
        baseline = sync.seed_baseline({'attributes': {'火': 20}, 'roles': [role(weight=50)]})
        result, _, counts = sync.merge_dataset('attributes', {'火': 20.0}, {'火': 25}, baseline['attributes'])
        self.assertEqual(result['火'], 25)
        self.assertEqual(counts['updated'], 1)
        result, _, counts = sync.merge_dataset('roles', [role(weight=50.0)], [role(weight=60)], baseline['roles'])
        self.assertEqual(result[0]['weight'], 60)
        self.assertEqual(counts['updated'], 1)

    def test_team_name_match_preserves_manual_reference_in_incremental_mode(self):
        team = dict(id='local', name='队伍', kind='通用', enabled=True, ex_stage='', required_roles=[],
                    min_required_role_count=0, profession_minimums={}, selection_groups=[])
        result, state, counts = sync.merge_dataset('presets', [team], [dict(team, id='server')])
        self.assertEqual(result[0]['id'], 'local')
        self.assertEqual(state['server']['local_key'], 'local')
        self.assertEqual(counts['same'], 1)

    def test_dataset_and_payload_validation_rejects_private_paths_bad_types_and_duplicates(self):
        cases = [('runtime', {'serial': 'device'}), ('runtime', {'interval_ms': -1}),
                 ('runtime', {'use_ocr': 'yes'}), ('roles', [dict(role(), password='private')]),
                 ('roles', [dict(role(), templates={'3': '../secret'})]),
                 ('roles', [dict(role(), templates={'3': r'C:\private.png'})]),
                 ('roles', [dict(role(), weight=float('nan'))]), ('roles', [role(), role()]),
                 ('professions', {'输出': {'weight': 2}}), ('api_events', [{}])]
        for key, value in cases:
            with self.subTest(key=key, value_type=type(value).__name__), self.assertRaises(ValueError):
                sync.validate_dataset(key, value)
        with self.assertRaises(ValueError):
            sync.validate_bundle({'schema': 1, 'datasets': {'accounts': []}})

    def test_shared_save_merges_independent_changes_and_rejects_conflicting_edits(self):
        old = {'火': 10, '水': 20}
        local = {'火': 15, '水': 20}
        disk = {'火': 10, '水': 30}
        self.assertEqual(sync.merge_shared_changes(old, local, old, disk), {'火': 15, '水': 30})
        self.assertEqual(sync.merge_shared_changes(old, old, old, disk), disk)
        with self.assertRaises(ValueError):
            sync.merge_shared_changes(old, local, old, {'火': 22, '水': 20})
        self.assertEqual(sync.merge_shared_changes({'a': 1}, {}, {'a': 1}, {'a': 1, 'b': 2}), {'b': 2})


class DataPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=ROOT / '.build_tmp')
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.weights = self.root / 'config/role_weights.json'
        atomic_json(self.weights, {'roles': [role()], 'attribute_weights': {'火': 10},
                                   'profession_owned_counts': {'输出': 7}, 'owned_role_keys': ['private-progress']})
        self.system = self.root / 'config/system.json'
        atomic_json(self.system, dict(monitor=dict(serial='local-device', adb_path='local-adb', interval_ms=700),
                                     route_plan=dict(current_step=11)))

    def apply(self, keys, remote, mode='incremental'):
        expected = sync.read_local(self.root, keys)
        prior = sync.load_baseline(self.root, URL)
        values, state, counts = sync.plan_updates(expected, remote, prior, keys, mode)
        backup = sync.apply_updates(self.root, URL, expected, values, state, prior)
        return backup, counts

    def test_page_scope_backups_baseline_and_device_progress_preservation(self):
        before = self.weights.read_bytes()
        system_before = self.system.read_bytes()
        backup, _ = self.apply(['attributes'], {'attributes': {'水': 20}}, 'replace')
        saved = json.loads(self.weights.read_text(encoding='utf-8'))
        self.assertEqual(saved['attribute_weights'], {'水': 20})
        self.assertEqual(saved['roles'], [role()])
        self.assertEqual(saved['profession_owned_counts'], {'输出': 7})
        self.assertEqual(saved['owned_role_keys'], ['private-progress'])
        self.assertEqual(self.system.read_bytes(), system_before)
        self.assertEqual((backup / 'role_weights.json').read_bytes(), before)
        prior = sync.load_baseline(self.root, URL)
        self.assertIn('水', prior['attributes'])
        self.apply(['attributes'], {'attributes': {'水': 30}})
        self.assertEqual(sync.read_local(self.root, ['attributes']), {'attributes': {'水': 30}})

    def test_runtime_does_not_replace_adb_paths_serial_or_route_progress(self):
        self.apply(['runtime'], {'runtime': {'interval_ms': 900, 'use_ocr': True}}, 'replace')
        saved = json.loads(self.system.read_text(encoding='utf-8'))
        self.assertEqual(saved['monitor']['serial'], 'local-device')
        self.assertEqual(saved['monitor']['adb_path'], 'local-adb')
        self.assertEqual(saved['route_plan']['current_step'], 11)
        self.assertEqual(saved['monitor']['interval_ms'], 900)

    def test_incremental_preserves_user_bound_absolute_portrait_paths(self):
        payload = json.loads(self.weights.read_text(encoding='utf-8'))
        payload['roles'][0]['templates']['3'] = r'C:\my-images\custom.png'
        atomic_json(self.weights, payload)
        self.apply(['roles'], {'roles': [role(), role('new')]})
        saved = sync.read_local(self.root, ['roles'])['roles']
        self.assertEqual(saved[0]['templates']['3'], r'C:\my-images\custom.png')
        self.assertEqual(len(saved), 2)

    def test_preview_rejects_edits_from_another_window_before_writing(self):
        expected = sync.read_local(self.root, ['attributes'])
        values, state, _ = sync.plan_updates(expected, {'attributes': {'火': 20}}, {}, ['attributes'], 'replace')
        payload = json.loads(self.weights.read_text(encoding='utf-8'))
        payload['attribute_weights']['火'] = 99
        atomic_json(self.weights, payload)
        before = self.weights.read_bytes()
        with self.assertRaisesRegex(ValueError, '预览后已变化'):
            sync.apply_updates(self.root, URL, expected, values, state, {})
        self.assertEqual(self.weights.read_bytes(), before)

    def test_failed_write_restores_every_previously_written_file(self):
        expected = sync.read_local(self.root, ['attributes', 'runtime'])
        values, state, _ = sync.plan_updates(expected, {'attributes': {'火': 20}, 'runtime': {'interval_ms': 900}}, {}, list(expected), 'replace')
        originals = {path: path.read_bytes() for path in (self.weights, self.system)}
        original_writer = sync.atomic_json
        def fail(path, payload):
            if Path(path) == self.system:
                raise OSError('simulated write failure')
            return original_writer(path, payload)
        with patch.object(sync, 'atomic_json', side_effect=fail), self.assertRaises(OSError):
            sync.apply_updates(self.root, URL, expected, values, state, {})
        for path, raw in originals.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertFalse((self.root / 'config/data_sync_state.json').exists())

    def test_old_windows_cannot_undo_downloads_by_saving_unrelated_settings(self):
        from liming_maze_assistant import ConfigManager
        cfg = ConfigManager(self.root / 'config.json')
        self.apply(['roles', 'attributes', 'runtime'], {'roles': [role(weight=88)], 'attributes': {'火': 20},
                                                      'runtime': {'interval_ms': 900}}, 'replace')
        for attempt in range(2):
            cfg.data['monitor']['unrelated_test_option'] = attempt
            cfg.save()
            current = sync.read_local(self.root, ['roles', 'attributes', 'runtime'])
            self.assertEqual(current['roles'][0]['weight'], 88)
            self.assertEqual(current['attributes']['火'], 20)
            self.assertEqual(current['runtime']['interval_ms'], 900)
        cfg.data['roles'][0]['weight'] = 77
        with self.assertRaisesRegex(ValueError, '另一个窗口'):
            cfg.save()
        fresh = ConfigManager(self.root / 'config.json')
        fresh.data['roles'][0]['weight'] = 77
        fresh.save()
        self.assertEqual(sync.read_local(self.root, ['roles'])['roles'][0]['weight'], 77)

    def test_published_bundle_contains_only_the_eight_allowed_datasets(self):
        payload = sync.public_bundle(self.root)
        self.assertEqual(set(payload['datasets']), set(sync.DATASETS))
        raw = json.dumps(payload)
        for value in ('local-device', 'local-adb', 'private-progress', 'owned_role_keys'):
            self.assertNotIn(value, raw)
        self.assertNotIn('route_plan', payload['datasets']['runtime'])

    def test_shop_mark_priority_roundtrips_without_reordering_or_filling_legacy_rows(self):
        from liming_maze_assistant import DEFAULT_RELIC_STRATEGIES
        rows = copy.deepcopy(DEFAULT_RELIC_STRATEGIES)
        rows.append(dict(id='legacy', name='旧版策略'))
        for identity, priority in [('custom', ['守备', '', '会心', '', '弱体']),
                                   ('short', ['强化']), ('empty', []), ('blank', [''] * 5)]:
            rows.append(dict(id=identity, name=identity, shop_relic_mark_priority=priority))
        data = {'relic_strategies': rows}
        transmitted = sync.validate_bundle({'schema': 1, 'datasets': data})['datasets']
        self.apply(['relic_strategies'], transmitted, 'replace')
        self.assertEqual(sync.read_local(self.root, ['relic_strategies']), data)
        self.assertEqual(sync.public_bundle(self.root)['datasets']['relic_strategies'], rows)

    def test_invalid_shop_mark_priority_cannot_replace_saved_strategy_or_sync_baseline(self):
        strategy = dict(id='custom', name='商店', shop_relic_mark_priority=['加速', '', '弱体'])
        datasets = {'relic_strategies': [strategy]}
        self.apply(['relic_strategies'], datasets, 'replace')
        paths = [self.root / 'config/relic_catalog.json', self.root / 'config/data_sync_state.json']
        before = [path.read_bytes() for path in paths]
        for priority in ('会心', None, ['守备', '', '守备'], ['未知'], [5], [''] * 6):
            invalid = {'relic_strategies': [dict(strategy, shop_relic_mark_priority=priority)]}
            with self.subTest(priority=priority):
                with self.assertRaises(ValueError):
                    sync.validate_bundle({'schema': 1, 'datasets': invalid})
                with self.assertRaises(ValueError):
                    self.apply(['relic_strategies'], invalid, 'replace')
                self.assertEqual([path.read_bytes() for path in paths], before)

    def test_server_endpoint_validates_file_and_rejects_unpublished_data(self):
        from server.battle_records_server import Handler, Service
        public = self.root / 'config_data.json'
        atomic_json(public, sync.public_bundle(self.root))
        service = Service(self.root / 'records.sqlite3', config_data_path=public)
        handler = Handler.__new__(Handler)
        handler.path = '/api/config-data'
        handler.server = Mock(service=service)
        handler._json = Mock()
        handler.do_GET()
        code, data = handler._json.call_args.args
        self.assertEqual(code, 200)
        self.assertIn('attributes', data['datasets'])
        public.write_text('invalid', encoding='utf-8')
        handler.do_GET()
        self.assertEqual(handler._json.call_args.args[0], 503)


class DataDownloadTests(unittest.TestCase):
    def test_download_limits_content_validates_schema_and_uses_get_without_local_payload(self):
        response = io.BytesIO(json.dumps({'schema': 1, 'datasets': {'attributes': {'火': 20}}}).encode())
        with patch.object(sync, 'urlopen', return_value=response) as request:
            self.assertEqual(sync.download_bundle(URL)['datasets']['attributes'], {'火': 20})
            req = request.call_args.args[0]
            self.assertIsNone(req.data)
            self.assertEqual(req.get_method(), 'GET')
        for raw in (b'x' * (sync.MAX_DATA_BYTES + 1), b'not json', b'{"schema":1,"datasets":{"account":[]}}'):
            with patch.object(sync, 'urlopen', return_value=io.BytesIO(raw)), self.assertRaises(ValueError):
                sync.download_bundle(URL)


class DataHttpTests(unittest.TestCase):
    def test_real_server_download_and_incremental_update(self):
        from http.server import ThreadingHTTPServer
        from server.battle_records_server import Handler, Service
        with tempfile.TemporaryDirectory(dir=ROOT / '.build_tmp') as directory:
            root = Path(directory)
            public = root / 'config_data.json'
            atomic_json(public, {'schema': 1, 'datasets': {'attributes': {'火': 20, '水': 30}}})
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            server.service = Service(root / 'records.sqlite3', config_data_path=public)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                source = f'http://127.0.0.1:{server.server_port}/api/config-data'
                downloaded = sync.download_bundle(source)
                old = {'attributes': {'火': 10, '水': 25}}
                atomic_json(root / 'config/role_weights.json', {'attribute_weights': {'火': 99, '水': 25}})
                atomic_json(root / 'config/data_sync_baseline.json', {'schema': 1, 'datasets': sync.seed_baseline(old)})
                expected, prior = sync.read_local(root, ['attributes']), sync.load_baseline(root, source)
                values, state, counts = sync.plan_updates(expected, downloaded['datasets'], prior, ['attributes'], 'incremental')
                sync.apply_updates(root, source, expected, values, state, prior)
                self.assertEqual(sync.read_local(root, ['attributes'])['attributes'], {'火': 99, '水': 30})
                self.assertEqual(counts['attributes']['kept'], 1)
            finally:
                server.shutdown(); server.server_close(); worker.join(3)


class DataUpdateUiTests(unittest.TestCase):
    setUp = DataPersistenceTests.setUp
    def test_background_check_mode_preview_and_apply_only_selected_pages(self):
        os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')
        import tkinter as tk
        from data_update_page import DataUpdatePage
        root = tk.Tk(); root.withdraw()
        self.addCleanup(lambda: (root.destroy(), gc.collect()))
        applied = Mock(return_value='backup')
        page = DataUpdatePage(root, app_dir=self.root, update_url=URL, prepare=Mock(), can_apply=Mock(), apply_result=applied)
        self.addCleanup(page.close)
        for key, var in page.page_vars.items():
            var.set(key == 'attributes')
        release = threading.Event()
        def download(_):
            release.wait(2)
            return {'schema': 1, 'datasets': {'attributes': {'火': 20}}}
        with patch('data_update_page.download_bundle', side_effect=download):
            page.check()
            self.assertTrue(page.busy)
            root.update()
            self.assertEqual(str(page.apply_button['state']), 'disabled')
            release.set()
            deadline = time.monotonic() + 3
            while page.busy and time.monotonic() < deadline:
                root.update(); time.sleep(.01)
        self.assertFalse(page.busy)
        self.assertEqual(page.tree.get_children(), ('attributes',))
        self.assertEqual(page.values['attributes'], {'火': 10})
        page.mode_var.set('replace'); page._preview()
        self.assertEqual(page.values['attributes'], {'火': 20})
        page.apply()
        self.assertEqual(set(applied.call_args.args[2]), {'attributes'})
        self.assertIn('已更新', page.status_var.get())


if __name__ == '__main__':
    unittest.main()
