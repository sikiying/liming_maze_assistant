import os
from pathlib import Path
import sys
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App
from page_navigation import PAGE_GROUPS


class PageNavigationTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root / '.build_tcl/tk8.6')
        self.app = app = App.__new__(App)
        tk.Tk.__init__(app)
        app.attributes('-alpha', 0.0)
        self.addCleanup(app.destroy)
        app.cfg = SimpleNamespace(path=Path('fixture/config.json'), data={'menu_visibility': {}}, save=Mock())
        app._managed_profile = {'id': 'example'}
        app.latest_frame = None
        for name in dir(App):
            if name.startswith('_build_') and name != '_build_menu_visibility_tab':
                setattr(app, name, Mock())
        with patch.object(sys, 'argv', ['fixture', '--runtime-check']):
            App._build_ui(app)
        app.update()
        self.nav = app.page_navigation

    def test_group_coverage_geometry_and_common_pages(self):
        app, nav = self.app, self.nav
        keys = [key for group in PAGE_GROUPS.values() for key in group]
        self.assertCountEqual(keys, app._tab_keys)
        for width in (1280, 820, 620):
            app.geometry(f'{width}x580+0+0')
            app.update()
            self.assertLess(app._tab_pages['roles'].winfo_y(), 8)
            for button in [nav.search_button, *nav.actions.winfo_children(),
                           *(pair[0] for pair in nav.group_buttons.values())]:
                self.assertTrue(button.winfo_ismapped(), (width, button['text']))
                self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth() - 1, (width, button['text']))
                self.assertLessEqual(button.winfo_rootx()+button.winfo_width(), app.winfo_rootx()+width)
        nav.quick_buttons['monitor'].invoke()
        app.update()
        self.assertEqual(nav.heading.get(), app._tab_labels['monitor'])
        self.assertEqual(app.notebook.select(), str(app._tab_pages['monitor']))

    def test_keywords_numbers_group_menu_and_hidden_pages(self):
        app, nav = self.app, self.nav
        nav.open_search()
        for query in ('第28页', '等待时间', '校验次数', '确认帧数', '重试次数', '返回标题', '识别间隔'):
            nav.query.set(query)
            self.assertEqual(nav.match_keys, ['timing_settings'])
        for query in ('保留票数', '目标分数', '第8页', '8'):
            nav.query.set(query)
            self.assertEqual(nav.match_keys, ['monitor'])
        nav._open_match()
        self.assertEqual(app.notebook.select(), str(app._tab_pages['monitor']))
        nav.group_buttons['运行与账号'][1].invoke(1)
        self.assertEqual(app.notebook.select(), str(app._tab_pages['autopcr']))
        app.cfg.data['menu_visibility']['hidden_tabs'] = ['monitor', 'login_test', 'menu_visibility']
        App._apply_menu_visibility(app)
        self.assertNotIn('monitor', nav.visible)
        self.assertIn('menu_visibility', nav.visible)
        nav.open_search()
        nav.query.set('通行证')
        self.assertEqual(nav.match_keys, [])
        self.assertTrue(nav.quick_buttons['monitor'].instate(['disabled']))
        nav._close_search()
        app._show_login_test()
        app.update()
        self.assertIn('login_test', nav.visible)

    def test_menu_applies_only_changed_pages_and_preserves_numbered_order(self):
        app, nav = self.app, self.nav
        app._select_tab('monitor')
        app.update()
        with patch.object(app.notebook, 'forget', wraps=app.notebook.forget) as forget, \
                patch.object(app.notebook, 'insert', wraps=app.notebook.insert) as insert:
            app.save_menu_visibility()
            app.cfg.save.assert_not_called()
            app.menu_visibility_vars['roles'].set(False)
            app.menu_visibility_vars['login_test'].set(False)
            app.save_menu_visibility()
            self.assertEqual(forget.call_count, 2)
            self.assertEqual(insert.call_count, 0)
            self.assertEqual(app.notebook.select(), str(app._tab_pages['monitor']))
            app._show_login_test()
            app.update()
            self.assertIn('login_test', nav.visible)
            app.show_all_menu_tabs()
            self.assertEqual(nav.visible, tuple(app._tab_keys))
            self.assertEqual(app.notebook.select(), str(app._tab_pages['login_test']))
            self.assertEqual(forget.call_count, 2)
            self.assertEqual(insert.call_count, 2)
            app.menu_visibility_vars['login_test'].set(False)
            app.save_menu_visibility()
            self.assertEqual(app.notebook.select(), str(app._tab_pages['menu_visibility']))

    def test_failed_menu_save_can_be_retried(self):
        app = self.app
        app.menu_visibility_vars['roles'].set(False)
        app.cfg.save.side_effect = [OSError('写入失败'), None]
        with self.assertRaises(OSError):
            app.save_menu_visibility()
        self.assertIn('roles', app.page_navigation.visible)
        app.save_menu_visibility()
        self.assertNotIn('roles', app.page_navigation.visible)

    def test_delayed_refresh_runs_once_for_the_page_still_selected(self):
        app = self.app
        app.latest_frame = object()
        app._event_click_use_latest_frame = Mock()
        app._refresh_event_click_types = Mock()
        app.refresh_shop_product_type_tree = Mock()
        app.refresh_click_point_preview = Mock()
        for key in ('click_settings', 'event_click_settings', 'relic_strategy', 'monitor', 'event_click_settings'):
            app._select_tab(key)
            App._on_notebook_tab_changed(app)
        for _ in range(5):
            app.notebook.event_generate('<<NotebookTabChanged>>', when='tail')
        app.after(70, app.quit)
        app.mainloop()
        app.refresh_shop_product_type_tree.assert_not_called()
        app.refresh_click_point_preview.assert_not_called()
        app._refresh_event_click_types.assert_called_once_with()
        app._event_click_use_latest_frame.assert_called_once_with()

        app._select_tab('relic_strategy')
        app.after(70, app.quit)
        app.mainloop()
        app.refresh_shop_product_type_tree.assert_called_once_with()

    def test_lanly_toolbar_reloads_once_and_still_refreshes_when_already_open(self):
        app = self.app
        app.lanly_settings_page = Mock()
        app._show_lanly_settings()
        app.update()
        app.lanly_settings_page.refresh_if_clean.assert_called_once_with()
        app._show_lanly_settings()
        self.assertEqual(app.lanly_settings_page.refresh_if_clean.call_count, 2)
