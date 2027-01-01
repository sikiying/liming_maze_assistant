"""Page 5 edits shop mark priorities independently from free relic choices."""
from copy import deepcopy
import gc
import json
import os
from pathlib import Path
import tempfile
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')

import tkinter as tk
from tkinter import ttk

from liming_maze_assistant import App, ConfigManager, DEFAULT_SHOP_RELIC_MARK_PRIORITY, RELIC_MARKS


class ShopRelicMarkPriorityUiTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.rows = [dict(id='legacy', name='旧策略', enabled=True, mode='自定义',
            target_mark='弱体', free_choice_secondary_mark='会心', free_choice_mode='最高星级'),
            dict(id='other', name='另一策略', shop_relic_mark_priority=['守备', '', '加速', '', ''])]
        self.app = SimpleNamespace(tab_relic_strategy=ttk.Frame(self.root),
            cfg=SimpleNamespace(data={'relic_strategies': self.rows}, save=Mock()),
            load_relic_reference_prices_from_db=Mock(), load_selected_shop_product_type=Mock(),
            save_relic_strategy_runtime=Mock(), engine=SimpleNamespace())
        for name in ('_register_config_editor', '_relic_strategies', '_get_relic_strategy_by_id',
                     '_selected_strategy_product_type_ids', '_refresh_strategy_product_type_list',
                     '_render_strategy_product_type_list', 'refresh_shop_product_type_tree',
                     'refresh_relic_strategy_tree', 'refresh_relic_runtime_choices',
                     'load_selected_relic_strategy', 'save_current_relic_strategy',
                     'new_relic_strategy', 'clone_relic_strategy', 'delete_relic_strategy',
                     'move_strategy_product_type_priority'):
            setattr(self.app, name, MethodType(getattr(App, name), self.app))
        self.app._new_relic_strategy_id = Mock(side_effect=['new-id', 'cloned-id'])
        App._build_relic_strategy_tab(self.app)
        self.select('legacy')

    def tearDown(self):
        self.root.destroy()
        self.app = None
        self.root = None
        gc.collect()

    def select(self, identifier):
        self.app.relic_strategy_tree.selection_set(identifier)
        self.app.load_selected_relic_strategy()

    def marks(self):
        return [variable.get() for variable in self.app.relic_shop_mark_priority_vars]

    def set_marks(self, values):
        for variable, mark in zip(self.app.relic_shop_mark_priority_vars, values):
            variable.set(mark)

    def descendants(self, widget):
        for child in widget.winfo_children():
            yield child
            yield from self.descendants(child)

    def test_five_readonly_choices_match_the_free_relic_mark_options(self):
        variables = {str(variable) for variable in self.app.relic_shop_mark_priority_vars}
        choices = [widget for widget in self.descendants(self.app.tab_relic_strategy)
                   if isinstance(widget, ttk.Combobox) and str(widget.cget('textvariable')) in variables]
        self.assertEqual(len(choices), 5)
        for index, choice in enumerate(choices):
            self.assertEqual(str(choice.cget('state')), 'readonly')
            self.assertEqual(tuple(choice.cget('values')), ('', *RELIC_MARKS))
            self.assertEqual(int(choice.grid_info()['column']), index)
        self.assertEqual(tuple(DEFAULT_SHOP_RELIC_MARK_PRIORITY), ('弱体', '强化', '会心', '加速', '守备'))
        self.assertEqual(self.marks(), list(DEFAULT_SHOP_RELIC_MARK_PRIORITY))

    def test_switching_strategies_reloads_all_five_slots_and_legacy_uses_the_default(self):
        self.set_marks(RELIC_MARKS)
        self.select('other')
        self.assertEqual(self.marks(), ['守备', '', '加速', '', ''])
        self.select('legacy')
        self.assertEqual(self.marks(), list(DEFAULT_SHOP_RELIC_MARK_PRIORITY))
        self.assertNotIn('shop_relic_mark_priority', self.rows[0])

    def test_explicit_empty_priority_is_shown_blank_without_initializing_it_to_the_default(self):
        for priority in ([], ['', '', '', '', '']):
            with self.subTest(priority=priority):
                self.rows[0]['shop_relic_mark_priority'] = priority.copy()
                self.set_marks(DEFAULT_SHOP_RELIC_MARK_PRIORITY)
                self.select('legacy')
                self.assertEqual(self.marks(), [''] * 5)
                self.assertEqual(self.rows[0]['shop_relic_mark_priority'], priority)
                self.app.cfg.save.assert_not_called()

    def test_save_preserves_blank_positions_type_order_and_free_choice_preferences(self):
        priority = ['会心', '', '弱体', '', '守备']
        app = self.app
        type_order = list(app._strategy_product_type_ids)
        selected = app._selected_strategy_product_type_ids()
        self.set_marks(priority)
        app.save_current_relic_strategy(silent=True)
        self.assertEqual(self.rows[0]['shop_relic_mark_priority'], priority)
        self.assertEqual(self.rows[0]['shop_product_type_order'], type_order)
        self.assertEqual(self.rows[0]['shop_product_type_ids'], selected)
        self.assertEqual(self.rows[0]['target_mark'], '弱体')
        self.assertEqual(self.rows[0]['free_choice_secondary_mark'], '会心')
        self.assertEqual(self.rows[0]['free_choice_mode'], '最高星级')
        app.cfg.save.assert_called_once()
        self.select('other')
        self.select('legacy')
        self.assertEqual(self.marks(), priority)

    def test_invalid_or_repeated_marks_do_not_save_and_silent_validation_has_no_popup(self):
        for values in (['弱体', '', '弱体', '', ''], ['unknown', '', '', '', '']):
            for silent in (False, True):
                with self.subTest(values=values, silent=silent):
                    before = deepcopy(self.rows[0])
                    self.set_marks(values)
                    with patch('liming_maze_assistant.messagebox.showwarning') as warning:
                        self.assertIs(self.app.save_current_relic_strategy(silent=silent), False)
                    self.assertEqual(warning.call_count, 0 if silent else 1)
                    self.assertEqual(self.rows[0], before)
                    self.app.cfg.save.assert_not_called()

    def test_new_strategy_uses_the_default_and_clone_keeps_independent_saved_priorities(self):
        priority = ['强化', '', '弱体', '会心', '']
        self.set_marks(priority)
        self.app.save_current_relic_strategy(silent=True)
        self.app.new_relic_strategy()
        self.assertEqual(self.marks(), list(DEFAULT_SHOP_RELIC_MARK_PRIORITY))
        new_strategy = self.rows[-1]
        self.assertEqual(new_strategy['shop_relic_mark_priority'], list(DEFAULT_SHOP_RELIC_MARK_PRIORITY))
        self.select('legacy')
        self.app.clone_relic_strategy()
        cloned = self.rows[-1]
        self.assertEqual(self.marks(), priority)
        self.assertEqual(cloned['shop_relic_mark_priority'], priority)
        cloned['shop_relic_mark_priority'][0] = '守备'
        self.assertEqual(self.rows[0]['shop_relic_mark_priority'], priority)
        self.assertEqual(new_strategy['shop_relic_mark_priority'], list(DEFAULT_SHOP_RELIC_MARK_PRIORITY))

    def test_page_data_update_stops_if_the_current_form_has_duplicate_marks(self):
        self.set_marks(['弱体', '', '弱体', '', ''])
        with patch('liming_maze_assistant.messagebox.showwarning') as warning:
            with self.assertRaisesRegex(ValueError, '第5页'):
                App._prepare_page_data_update(self.app, ['relic_strategies'])
        warning.assert_not_called()
        self.app.cfg.save.assert_not_called()

    def test_saved_ui_priority_survives_split_config_reload(self):
        priority = ['', '加速', '', '守备', '会心']
        self.set_marks(priority)
        self.app.save_current_relic_strategy(silent=True)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'config').mkdir()
            (base / 'config/relic_catalog.json').write_text(json.dumps(
                {'relic_strategies': self.rows}, ensure_ascii=False), encoding='utf-8')
            cfg = ConfigManager(base / 'config.json')
            cfg.save()
            restored = ConfigManager(base / 'config.json')
            self.assertEqual(restored.data['relic_strategies'][0]['shop_relic_mark_priority'], priority)

    def test_short_or_invalid_saved_values_cannot_leave_previous_strategy_in_the_form(self):
        for saved, expected in ((['会心'], ['会心', '', '', '', '']),
                                ('弱体', [''] * 5), (None, [''] * 5),
                                (['unknown', '', '加速'], ['', '', '加速', '', ''])):
            with self.subTest(saved=saved):
                self.set_marks(RELIC_MARKS)
                self.rows[0]['shop_relic_mark_priority'] = saved
                self.select('legacy')
                self.assertEqual(self.marks(), expected)


if __name__ == '__main__':
    unittest.main()
