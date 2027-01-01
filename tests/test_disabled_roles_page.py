"""Offline checks for the independent account manager's battle exclusions."""
import json
import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from cn_role_updates import CN_ROLE_CATALOG_VERSION
from disabled_roles_page import DisabledRolesPage
from multi_instance import MultiInstanceManager


class DisabledRolesPageTests(unittest.TestCase):
    def setUp(self):
        repo = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(repo / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(repo / '.build_tcl/tk8.6')
        self.owner = tk.Tk()
        self.owner.attributes('-alpha', 0.0)
        self.owner.geometry('520x430+0+0')
        self.addCleanup(self.owner.destroy)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.program = self.root / 'client'
        self.catalog = self.root / 'config/role_weights.json'
        self.catalog.parent.mkdir()
        self.write_roles([
            dict(name='优衣', unit_id='1002', aliases='Yui', profession='治疗型', attr='光'),
            dict(name='优衣（圣诞节）', db_unit_id=136401, hoshino_names='圣优衣', attr='火'),
            dict(name='怜', db_unit_id=100301),
        ])
        self.changed = Mock()
        self.saved = Mock()
        self.page = DisabledRolesPage(self.owner, self.root, self.program, self.changed, self.saved)
        self.page.pack(fill='both', expand=True)

    def write_roles(self, rows):
        self.catalog.write_text(json.dumps(dict(roles=rows, cn_role_catalog_version=CN_ROLE_CATALOG_VERSION)),
                                encoding='utf-8')

    def click(self, page, uid):
        self.owner.update()
        x, y, w, h = page.tree.bbox(str(uid), '#0')
        page.tree.event_generate('<Button-1>', x=x + w // 2, y=y + h // 2)

    def test_new_account_edits_exact_variant_and_saves_only_on_request(self):
        page = self.page
        page.set_profile('', [])
        page.refresh()
        self.click(page, 136401)
        page.set_display_name('测试账号')
        self.assertIn('请保存', page.status_var.get())
        self.assertEqual(page.disabled_ids, [136401])
        self.assertEqual(page.tree.set('136401', 'state'), '已禁用')
        self.assertEqual(page.tree.set('100201', 'state'), '允许')
        self.changed.assert_called_once_with()
        self.saved.assert_not_called()
        page.save_button.invoke()
        self.saved.assert_called_once_with()
        page.set_profile('测试账号', [136401])
        self.click(page, 136401)
        self.assertEqual(page.disabled_ids, [])
        self.assertTrue(page.clear_button.instate(['disabled']))

    def test_search_and_disabled_filter_do_not_mutate_selections_or_cross_accounts(self):
        page = self.page
        page.set_profile('一', [136401, 100301, 136401])
        page.refresh()
        for term, expected in (('ＹＵＩ', '100201'), ('优衣(圣诞节)', '136401'), ('圣优衣', '136401'),
                               ('优衣 光 治疗', '100201'), ('1003', '100301')):
            page.query_var.set(term)
            self.assertEqual(page.tree.get_children(), (expected,))
        page.query_var.set('优衣')
        page.only_disabled.invoke()
        self.assertEqual(page.tree.get_children(), ('136401',))
        self.assertEqual(page.disabled_ids, [100301, 136401])
        page.set_profile('二', [100201])
        self.assertEqual(page.disabled_ids, [100201])
        self.assertEqual(len(page.tree.get_children()), 3)
        self.changed.assert_not_called()
        page.clear_button.invoke()
        self.changed.assert_called_once_with()
        self.assertEqual(page.disabled_ids, [])
        self.saved.assert_not_called()

    def test_catalog_refresh_keeps_unsaved_and_missing_entries_even_when_damaged(self):
        page = self.page
        page.set_profile('一', [999901])
        page.refresh()
        self.click(page, 100201)
        self.catalog.write_text('{broken', encoding='utf-8')
        page.refresh()
        self.assertEqual(page.disabled_ids, [100201, 999901])
        self.assertTrue(page.warning.winfo_manager())
        self.assertEqual(self.catalog.read_text(encoding='utf-8'), '{broken')
        self.write_roles([dict(name='优衣', unit_id='1002')])
        page.refresh()
        self.assertFalse(page.warning.winfo_manager())
        self.click(page, 999901)
        self.assertEqual(page.disabled_ids, [100201])
        self.assertFalse(page.tree.exists('999901'))

    def test_portraits_load_only_visible_rows_and_broken_images_are_optional(self):
        self.write_roles([dict(name=f'角色{i}', unit_id=str(i)) for i in range(1001, 1071)])
        icons = self.program / 'unit'
        icons.mkdir(parents=True)
        photo = tk.PhotoImage(master=self.owner, width=128, height=128)
        photo.write(str(icons / 'icon_unit_100131.png'), format='png')
        (icons / 'icon_unit_100161.png').write_text('broken', encoding='utf-8')
        page = self.page
        page.set_profile('一', [])
        page.refresh()
        self.owner.update()
        self.assertEqual(page._photos[100101].width(), 32)
        self.assertNotIn(107001, page._photos)
        page.tree.yview_moveto(1)
        self.owner.update_idletasks()
        self.assertIn(107001, page._photos)
        self.click(page, 107001)
        self.assertEqual(page.disabled_ids, [107001])
        self.assertTrue(page.tree.bbox('107001'))

    def make_manager(self):
        self.enterContext(patch('multi_instance.load_credentials', return_value={}))
        manager = MultiInstanceManager(self.owner, self.root, launcher=Mock(), program_dir=self.program,
                                       check_updates=False)
        manager.attributes('-alpha', 0.0)
        manager.geometry('780x600+0+0')
        self.addCleanup(manager._dispose)
        return manager

    def test_sync_reads_selected_saved_list_as_an_independent_draft(self):
        manager = self.make_manager()
        store = manager.store
        target = store.save(name='B', account_alias='B', serial='d2', reserved_tickets=3,
                            disabled_role_ids=[100201])
        store.save(name='A', account_alias='A', serial='d1', disabled_role_ids=[100301])
        source = store.save(name='C', account_alias='C', serial='d3', disabled_role_ids=[100201])
        manager.refresh_profiles(select=target['id'])
        page = manager.disabled_roles_page
        manager.editor.select(page)
        self.owner.update()
        self.assertEqual(tuple(page.source_combo['values']), ('A · d1', 'C · d3'))
        page.source_combo.current(1)
        store.save(identity=source['id'], name='C', account_alias='C', serial='d3',
                   disabled_role_ids=[136401, 999901])
        page.query_var.set('怜')
        page.sync_button.invoke()
        self.assertEqual(page.disabled_ids, [136401, 999901])
        self.assertEqual(page.tree.get_children(), ('136401', '999901'))
        self.assertTrue(manager._has_unsaved_changes())
        self.assertTrue(manager.start_all_button.instate(['disabled']))
        self.assertEqual(store.get(target['id']), target)
        self.assertIn('请保存', page.status_var.get())
        page.save_button.invoke()
        self.assertEqual(store.get(target['id']), dict(target, disabled_role_ids=[136401, 999901]))
        self.assertEqual(manager.editor.select(), str(page))
        self.assertFalse(manager._has_unsaved_changes())
        store.save(identity=source['id'], name='C', account_alias='C', serial='d3', disabled_role_ids=[])
        self.assertEqual(store.get(target['id'])['disabled_role_ids'], [136401, 999901])

    def test_empty_and_removed_source_do_not_silently_erase_saved_roles(self):
        manager = self.make_manager()
        target = manager.store.save(name='A', account_alias='A', serial='d1', disabled_role_ids=[100201])
        manager.refresh_profiles(select=target['id'])
        page = manager.disabled_roles_page
        manager.editor.select(page)
        self.owner.update()
        self.assertTrue(page.sync_button.instate(['disabled']))
        self.assertTrue(manager.copy_disabled_roles_check.instate(['disabled']))
        empty = manager.store.save(name='B', serial='d2')
        manager.refresh_profiles(select=target['id'])
        page.sync_button.invoke()
        self.assertIn('清空', page.status_var.get())
        self.assertEqual(page.disabled_ids, [])
        self.assertEqual(manager.store.get(target['id'])['disabled_role_ids'], [100201])
        page.save_button.invoke()
        self.assertEqual(manager.store.get(target['id'])['disabled_role_ids'], [])
        self.click(page, 100301)
        manager.store.delete(empty['id'])
        page.sync_button.invoke()
        self.assertIn('失效', page.status_var.get())
        self.assertEqual(page.disabled_ids, [100301])
        self.assertTrue(manager._has_unsaved_changes())

    def test_copy_settings_requires_opt_in_for_roles_and_resets_after_copy(self):
        manager = self.make_manager()
        store = manager.store
        source = store.save(name='A', account_alias='A', serial='d1', disabled_role_ids=[100201])
        target = store.save(name='B', account_alias='B', serial='d2', disabled_role_ids=[100301])
        manager.refresh_profiles(select=target['id'])
        self.assertFalse(manager.copy_disabled_roles_var.get())
        manager.copy_button.invoke()
        self.assertEqual(store.get(target['id'])['disabled_role_ids'], [100301])
        manager.copy_disabled_roles_check.invoke()
        manager.copy_button.invoke()
        self.assertEqual(store.get(target['id'])['disabled_role_ids'], [100201])
        self.assertEqual(store.get(source['id']), source)
        self.assertFalse(manager.copy_disabled_roles_var.get())
        self.assertEqual(manager.disabled_roles_page.disabled_ids, [100201])

    def test_manager_switches_accounts_saves_draft_and_keeps_tab(self):
        self.enterContext(patch('multi_instance.load_credentials', return_value={}))
        launcher = Mock()
        manager = MultiInstanceManager(self.owner, self.root, launcher=launcher, program_dir=self.program,
                                       check_updates=False)
        manager.attributes('-alpha', 0.0)
        manager.geometry('780x600+0+0')
        self.addCleanup(manager._dispose)
        manager.new_profile()
        manager.serial_var.set('test-device')
        manager.alias_var.set('test-account')
        page = manager.disabled_roles_page
        manager.editor.select(page)
        self.owner.update()
        self.click(page, 100201)
        page.save_button.invoke()
        first = manager.current_id
        self.assertEqual(manager.store.get(first)['disabled_role_ids'], [100201])
        self.assertEqual(manager.editor.select(), str(page))
        self.assertFalse(manager._has_unsaved_changes())
        other = manager.store.save(name='other', serial='other-device', disabled_role_ids=[100301])
        manager.refresh_profiles(select=other['id'])
        self.assertEqual(page.disabled_ids, [100301])
        self.click(page, 136401)
        self.assertTrue(manager._has_unsaved_changes())
        self.assertTrue(manager.start_all_button.instate(['disabled']))
        page.save_button.invoke()
        self.assertEqual(manager.store.get(other['id'])['disabled_role_ids'], [100301, 136401])
        self.assertEqual(manager.store.get(first)['disabled_role_ids'], [100201])
        launcher.assert_not_called()
