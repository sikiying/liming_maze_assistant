import copy
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from http.server import ThreadingHTTPServer

from liming_maze_assistant import App, ConfigManager
from preset_sync import apply_sync_plan, build_sync_plan, download_presets, fingerprint, team_hash, validate_presets
from server.battle_records_server import Handler, Service
from preset_sync_ui import PresetSyncBar


def team(tid='a', name='EX阵容', role='角色甲'):
    return dict(id=tid, name=name, enabled=True, kind='EX对策', ex_stage='测试Boss',
                required_roles=[role], min_required_role_count=1, profession_minimums={'坦克': 1},
                selection_groups=[{'roles': ['角色乙', '角色丙'], 'take_count': 4}])


class PresetMergeTests(unittest.TestCase):
    def test_same_content_links_ids_without_changing_manual_selection(self):
        local, remote = team('local'), team('remote')
        plan = build_sync_plan([local], [remote])
        self.assertEqual(plan[0]['status'], 'same')
        result, state, counts = apply_sync_plan([local], plan)
        self.assertEqual(result[0]['id'], 'local')
        self.assertEqual(state['remote']['local_id'], 'local')
        self.assertEqual(counts['same'], 1)

    def test_unmodified_synced_local_receives_new_server_version(self):
        old, new = team(), team(role='新角色')
        prior = {'a': {'local_id': 'a', 'hash': team_hash(old)}}
        plan = build_sync_plan([old], [new], prior)
        self.assertEqual(plan[0]['status'], 'update')
        result, state, counts = apply_sync_plan([old], plan, prior)
        self.assertEqual(result[0]['required_roles'], ['新角色'])
        self.assertEqual(counts['updated'], 1)
        self.assertEqual(state['a']['hash'], team_hash(new))

    def test_conflicting_local_change_is_kept_by_default(self):
        old, local, remote = team(), team(role='本地角色'), team(role='服务器角色')
        prior = {'a': {'local_id': 'a', 'hash': team_hash(old)}}
        plan = build_sync_plan([local], [remote], prior)
        self.assertEqual(plan[0]['status'], 'conflict')
        result, state, counts = apply_sync_plan([local], plan, prior)
        self.assertEqual(result, [local])
        self.assertEqual(state, prior)
        self.assertEqual(counts['kept'], 1)

    def test_user_can_replace_conflict_and_next_update_uses_new_baseline(self):
        local, remote = team(role='本地角色'), team(role='服务器角色')
        plan = build_sync_plan([local], [remote])
        plan[0]['choice'] = 'server'
        result, state, _ = apply_sync_plan([local], plan)
        self.assertEqual(result, [remote])
        next_plan = build_sync_plan(result, [team(role='下一版')], state)
        self.assertEqual(next_plan[0]['status'], 'update')

    def test_server_additions_do_not_delete_local_only_teams(self):
        local = [team('local', '本地专用')]
        remote = [team('server', '服务器新增')]
        result, _, counts = apply_sync_plan(local, build_sync_plan(local, remote))
        self.assertEqual([t['id'] for t in result], ['local', 'server'])
        self.assertEqual(counts['added'], 1)
        self.assertEqual(counts['kept'], 1)

    def test_user_can_skip_server_addition(self):
        plan = build_sync_plan([], [team()]); plan[0]['choice'] = 'keep'
        result, state, counts = apply_sync_plan([], plan)
        self.assertEqual(result, [])
        self.assertEqual(state, {})

    def test_duplicate_match_never_updates_same_local_twice(self):
        with self.assertRaisesRegex(ValueError, '同一本地'):
            build_sync_plan([team('local')], [team('one'), team('two')])

    def test_changes_after_preview_are_detected(self):
        old = team()
        plan = build_sync_plan([old], [team(role='远程')]); plan[0]['choice'] = 'server'
        with self.assertRaisesRegex(ValueError, '预览后已变化'):
            apply_sync_plan([team(role='新本地')], plan)

    def test_missing_zero_profession_entries_do_not_create_conflict(self):
        left, right = team(), team()
        left['profession_minimums']['输出'] = 0
        self.assertEqual(team_hash(left), team_hash(right))

    def test_invalid_server_data_rejected_before_import(self):
        invalids = [None, {'preset_teams': 'bad'}, {'preset_teams': [None]},
                    {'preset_teams': [team(), team()]}]
        for field, value in [('id', ''), ('required_roles', [f'角色{i}' for i in range(6)]), ('selection_groups', 'bad'),
                             ('profession_minimums', {'错误职业': 1}), ('min_required_role_count', 6)]:
            row = team(); row[field] = value; invalids.append({'preset_teams': [row]})
        for payload in invalids:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                validate_presets(payload)

    def test_validation_preserves_every_strategy_field_and_excludes_other_page_data(self):
        payload = {'preset_teams': [team()], 'guild_initial_profiles': ['unrelated'], 'accounts': ['private']}
        self.assertEqual(validate_presets(payload), [team()])


class PresetServerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.presets = root / 'team_presets.json'
        self.write([team()])
        service = Service(root / 'records.db', presets_path=self.presets)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.service = service
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start(); self.addCleanup(self.stop)
        self.url = f'http://127.0.0.1:{self.server.server_port}/api/presets'

    def stop(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(2)

    def write(self, teams):
        self.presets.write_text(json.dumps({'preset_teams': teams}, ensure_ascii=False), encoding='utf-8')

    def test_real_http_download_and_hot_reload_of_server_file(self):
        first = download_presets(self.url)
        self.assertEqual(first['preset_teams'], [team()])
        self.write([team(role='新版角色')])
        second = download_presets(self.url)
        self.assertEqual(second['preset_teams'][0]['required_roles'], ['新版角色'])
        self.assertNotEqual(first['revision'], second['revision'])

    def test_empty_or_invalid_server_file_never_appears_as_valid_empty_update(self):
        for payload in ([], [dict(id='bad')]):
            self.write(payload)
            with self.assertRaisesRegex(ValueError, '503'):
                download_presets(self.url)

    def test_old_server_or_wrong_url_reports_upgrade_message(self):
        with self.assertRaisesRegex(ValueError, '新版|新服务端'):
            download_presets(self.url + '-missing')

    def test_file_urls_are_not_accepted_as_server_endpoints(self):
        with self.assertRaises(ValueError):
            download_presets(self.presets.as_uri())


class PresetPersistenceTests(unittest.TestCase):
    def test_saving_run_settings_in_another_window_keeps_latest_server_presets(self):
        with tempfile.TemporaryDirectory() as directory:
            first = ConfigManager(Path(directory) / 'config.json')
            other = ConfigManager(Path(directory) / 'config.json')
            first.data['preset_teams'] = [team(role='服务器新版')]
            first.data['preset_sync'] = {'url': 'http://test/api/presets', 'sources': {}}
            first.save()
            other.data['monitor']['auto_action_wait_seconds'] = 0.8
            other.save()
            saved = ConfigManager(Path(directory) / 'config.json')
            self.assertEqual(saved.data['preset_teams'], first.data['preset_teams'])
            self.assertEqual(saved.data['preset_sync']['url'], 'http://test/api/presets')
            self.assertEqual(saved.data['monitor']['auto_action_wait_seconds'], 0.8)

    def test_conflicting_edits_in_two_windows_do_not_overwrite_latest_presets(self):
        with tempfile.TemporaryDirectory() as directory:
            first = ConfigManager(Path(directory) / 'config.json')
            other = ConfigManager(Path(directory) / 'config.json')
            first.data['preset_teams'] = [team(role='先保存的新版')]; first.save()
            other.data['preset_teams'] = [team(role='过时窗口的修改')]
            with self.assertRaisesRegex(ValueError, '另一个窗口'):
                other.save()
            self.assertEqual(ConfigManager(Path(directory) / 'config.json').data['preset_teams'], first.data['preset_teams'])

    def app(self, base, teams):
        path = base / 'team_presets.json'
        payload = {'preset_teams': teams, 'preset_team_runtime': {'manual_team_id': teams[0]['id']},
                   'guild_initial_profiles': [{'id': 'keep-me'}]}
        path.write_text(json.dumps(payload), encoding='utf-8')
        app = SimpleNamespace(cfg=SimpleNamespace(section_paths={'team_presets': path}, data=copy.deepcopy(payload)),
            preset_tree=SimpleNamespace(selection=lambda: [teams[0]['id']]), refresh_preset_tree=Mock(),
            refresh_runtime_preset_choices=Mock(), engine=SimpleNamespace(reset_team_role_scan=Mock()), log=Mock())
        return app, path, payload

    def test_apply_preserves_runtime_other_pages_and_backs_up_original(self):
        with tempfile.TemporaryDirectory() as directory:
            app, path, original = self.app(Path(directory), [team()])
            new = [team(role='服务器角色')]
            App._apply_server_presets(app, 'http://test/presets', new, {}, fingerprint(new), original['preset_teams'])
            saved = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(saved['preset_teams'], new)
            self.assertEqual(saved['preset_team_runtime'], original['preset_team_runtime'])
            self.assertEqual(saved['guild_initial_profiles'], original['guild_initial_profiles'])
            backups = list((path.parent / 'backups').glob('*.json'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(json.loads(backups[0].read_text(encoding='utf-8')), original)
            app.engine.reset_team_role_scan.assert_called_once()

    def test_other_window_update_prevents_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            app, path, original = self.app(Path(directory), [team(role='另一窗口')])
            with self.assertRaisesRegex(ValueError, '另一个窗口'):
                App._apply_server_presets(app, 'http://test/presets', [team()], {}, '', [team()])
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), original)
            self.assertFalse((path.parent / 'backups').exists())


class PresetDialogTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        root_path = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root_path / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root_path / '.build_tcl/tk8.6')
        self.root = tk.Tk(); self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.local = [team(role='本地角色')]
        self.apply = Mock()
        self.bar = PresetSyncBar(self.root, get_local=lambda: self.local,
            get_settings=lambda: {}, save_settings=Mock(), apply_result=self.apply,
            before_check=lambda: True, can_apply=lambda: True, default_url='http://test/api/presets')

    def widgets(self, parent):
        for child in parent.winfo_children():
            yield child
            yield from self.widgets(child)

    def preview(self):
        import tkinter as tk
        remote = {'preset_teams': [team(role='服务器角色')], 'revision': 'test'}
        plan = build_sync_plan(self.local, remote['preset_teams'])
        self.bar._preview('http://test/api/presets', copy.deepcopy(self.local), {}, remote, plan)
        return next(w for w in self.widgets(self.bar) if isinstance(w, tk.Toplevel))

    def click(self, dialog, title):
        from tkinter import ttk
        next(w for w in self.widgets(dialog) if isinstance(w, ttk.Button) and w.cget('text') == title).invoke()

    def test_cancel_leaves_local_untouched(self):
        dialog = self.preview()
        self.click(dialog, '取消')
        self.apply.assert_not_called()
        self.assertEqual(self.local[0]['required_roles'], ['本地角色'])

    def test_conflict_choice_reaches_apply_callback(self):
        dialog = self.preview()
        self.click(dialog, '选中项使用服务器')
        self.click(dialog, '应用本次选择')
        self.assertEqual(self.apply.call_args.args[1][0]['required_roles'], ['服务器角色'])
        self.assertIn('更新1', self.bar.status_var.get())

    def test_changed_local_during_preview_blocks_apply(self):
        dialog = self.preview()
        self.local[0]['required_roles'] = ['更改后的本地']
        self.click(dialog, '应用本次选择')
        self.apply.assert_not_called()
        self.assertTrue(dialog.winfo_exists())


if __name__ == '__main__':
    unittest.main()
