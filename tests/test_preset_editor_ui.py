from contextlib import ExitStack
import gc
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')

import liming_maze_assistant as module
from config_data_sync import load_baseline, plan_updates, read_local
from release_config import portable_config


class PresetEditorUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stack = ExitStack()
        cls.stack.enter_context(patch('update_page.latest_release_version', return_value=module.APP_VERSION))
        cls.directory = cls.stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / '.build_tmp'))
        cls.base = Path(cls.directory)
        (cls.base / 'config').mkdir()
        for path in (ROOT / 'config').glob('*.json'):
            if path.name.startswith('data_'):
                continue
            payload = portable_config(path.name, json.loads(path.read_text(encoding='utf-8-sig')))
            (cls.base / 'config' / path.name).write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        cls.stack.enter_context(patch.object(module, 'CONFIG_PATH', cls.base / 'config.json'))
        cls.stack.enter_context(patch.object(module, 'LOG_DIR', cls.base / 'logs'))
        cls.stack.enter_context(patch('native_opening_page.load_credentials', return_value={}))
        for method in ('refresh_devices_safe', 'warm_fast_role_index_async',
                       '_auto_import_local_priwiki_html', '_auto_import_hoshino_names'):
            cls.stack.enter_context(patch.object(module.App, method))
        import tkinter as tk
        original = tk.Tk.__init__
        def hidden(root, *args, **kwargs):
            original(root, *args, **kwargs)
            root.withdraw()
        with patch.object(tk.Tk, '__init__', hidden):
            cls.app = module.App()
        cls.app.update_idletasks()

    @classmethod
    def tearDownClass(cls):
        cls.app.update_notice.close()
        cls.app.update_page.close()
        cls.app.preset_sync_bar.destroy()
        cls.app.destroy()
        cls.app = None
        cls.stack.close()
        gc.collect()

    def test_01_editors_begin_hidden_and_open_only_for_new_or_selection(self):
        app = self.app
        for key, (frame, _manager, _layout) in app._config_editors.items():
            self.assertEqual(frame.winfo_manager(), '', key)
        self.assertEqual(app.preset_editor_frame.winfo_manager(), '')
        self.assertEqual(app.relic_strategy_tree.selection(), ())
        app.relic_strategy_tree.selection_set(app.relic_strategy_tree.get_children()[0])
        app.load_selected_relic_strategy()
        self.assertEqual(app._config_editors['relic_strategies'][0].winfo_manager(), 'pack')
        for key, method in [('relic_catalog', app.new_relic_catalog_item),
                            ('shop_character_products', app.new_shop_character_product),
                            ('battle_quests', app._new_battle_quest)]:
            method()
            self.assertNotEqual(app._config_editors[key][0].winfo_manager(), '')

    def test_02_team_switch_does_not_eagerly_decode_portraits_and_duplicate_selection_keeps_edits(self):
        app = self.app
        app.preset_tree.selection_set(app.preset_tree.get_children()[0])
        with patch.object(module, 'load_tk_thumbnail', wraps=module.load_tk_thumbnail) as load:
            app.load_selected_preset_team()
            self.assertEqual(load.call_count, 0)
            app.preset_name_var.set('尚未保存的修改')
            app.load_selected_preset_team()
            self.assertEqual(app.preset_name_var.get(), '尚未保存的修改')
            trees = (app.preset_required_available_tree, app.preset_required_selected_tree,
                     app.preset_group_available_tree, app.preset_group_selected_tree)
            with ExitStack() as viewport:
                for tree in trees:
                    viewport.enter_context(patch.object(tree, 'winfo_ismapped', return_value=True))
                    viewport.enter_context(patch.object(tree, 'yview', return_value=(0, .01)))
                app._load_visible_preset_photos()
                self.assertGreater(load.call_count, 0)
                self.assertLess(load.call_count, 80)
                initial = load.call_count
                app._load_visible_preset_photos()
                self.assertEqual(load.call_count, initial)
        app.preset_name_var.set(app._preset_loaded_team['name'])

    def test_03_applied_data_refreshes_forms_without_touching_account_or_device(self):
        app = self.app
        old_serial = app.serial_var.get()
        old_autopcr = json.loads(json.dumps(app.cfg.data['autopcr']))
        expected = read_local(self.base, ['attributes', 'runtime'])
        remote = json.loads(json.dumps(expected))
        remote['attributes']['火'] = 321
        remote['runtime']['interval_ms'] = 1100
        source = 'https://example.invalid/api/config-data'
        prior = load_baseline(self.base, source)
        values, state, _ = plan_updates(expected, remote, prior, list(expected), 'replace')
        backup = app._apply_page_data_update(source, expected, values, state, prior)
        self.assertTrue(backup.is_dir())
        self.assertEqual(float(app.attr_weight_vars['火'].get()), 321)
        self.assertEqual(int(app.interval_var.get()), 1100)
        self.assertEqual(app.serial_var.get(), old_serial)
        self.assertEqual(app.cfg.data['autopcr'], old_autopcr)


if __name__ == '__main__':
    unittest.main()
