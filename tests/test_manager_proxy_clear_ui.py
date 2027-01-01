"""Manager proxy cleanup control placement and selected-profile safeguards."""
import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from multi_instance import MultiInstanceManager, ProfileStore


class ManagerProxyClearUiTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root / '.build_tcl/tk8.6')
        self.owner = tk.Tk()
        self.owner.withdraw()
        self.addCleanup(self.owner.destroy)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = ProfileStore(self.directory.name)
        self.first = self.store.save(name='A', serial='device-a')
        self.second = self.store.save(name='B', serial='device-b')
        self.store.set_decision_source(self.first['id'], 'lanly109')
        self.enterContext(patch('multi_instance.load_credentials', return_value={}))
        self.launcher = Mock()
        self.window = MultiInstanceManager(self.owner, self.directory.name,
                                           launcher=self.launcher, check_updates=False)
        self.window.withdraw()
        self.addCleanup(self.window._dispose)
        self.select(self.first)

    def select(self, row):
        self.window.tabs.selection_set(row['id'])
        self.window._selected()

    def test_clear_proxy_is_immediately_left_of_open_assistant_on_both_tabs(self):
        expected = ['start', 'stop', 'toggle_pause', 'clear_proxy', 'toggle_window', 'toggle_decision_source']
        self.window.operate = Mock()
        for group in self.window._account_controls:
            self.assertEqual(list(group), expected)
            self.assertEqual(group['clear_proxy'].cget('text'), '清除所有代理')
            group['clear_proxy'].invoke()
        self.assertEqual(self.window.operate.call_count, 2)
        self.window.operate.assert_called_with('clear_proxy')
        self.launcher.assert_not_called()

    def test_saved_idle_profile_enabled_but_unsaved_edits_new_profile_and_pending_are_disabled(self):
        for group in self.window._account_controls:
            self.assertTrue(group['clear_proxy'].instate(['!disabled']))
        self.window.serial_var.set('unconfirmed-other-device')
        for group in self.window._account_controls:
            self.assertTrue(group['clear_proxy'].instate(['disabled']))
        self.select(self.first)
        self.window._proxy_clear_pending = {self.first['id']}
        self.window._update_account_controls(None)
        for group in self.window._account_controls:
            self.assertTrue(group['clear_proxy'].instate(['disabled']))
            self.assertTrue(group['start'].instate(['disabled']))
            self.assertTrue(group['toggle_window'].instate(['disabled']))
        self.select(self.second)
        for group in self.window._account_controls:
            self.assertTrue(group['clear_proxy'].instate(['!disabled']))
        self.window.new_profile()
        for group in self.window._account_controls:
            self.assertTrue(group['clear_proxy'].instate(['disabled']))

    def test_six_controls_fit_default_width_with_long_lanly_label(self):
        self.window.geometry('960x680+0+0')
        self.window.deiconify()
        self.owner.update()
        window_right = self.window.winfo_rootx() + self.window.winfo_width()
        for index, page in enumerate((self.window.activity_page, self.window.config_page)):
            self.window.editor.select(page)
            self.owner.update()
            for button in self.window._account_controls[index].values():
                self.assertTrue(button.winfo_ismapped())
                self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth(), button.cget('text'))
                self.assertLessEqual(button.winfo_rootx() + button.winfo_width(), window_right)


if __name__ == '__main__':
    unittest.main()
