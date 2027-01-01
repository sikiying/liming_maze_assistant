import sys
import unittest
from unittest.mock import patch

import desktop_entry
from liming_maze_assistant import MuMuIpcPending


class DesktopDispatchTests(unittest.TestCase):
    def check_route(self, args, *, manager):
        sequence = []
        with patch.object(sys, 'argv', ['多开账户管理.exe', *args]), \
                patch('desktop_entry.multiprocessing.freeze_support', side_effect=lambda: sequence.append('spawn')), \
                patch('multi_account_manager_app.run_entry', side_effect=lambda: sequence.append('manager') or 0) as gui, \
                patch('desktop_entry.runpy.run_module', side_effect=lambda *a, **kw: sequence.append('worker')) as worker:
            self.assertEqual(desktop_entry.dispatch(), 0)
            if manager:
                gui.assert_called_once_with()
                worker.assert_not_called()
                self.assertEqual(sequence, ['spawn', 'manager'])
                self.assertEqual(sys.argv[1:], ['--runtime-check'] if args else [])
            else:
                gui.assert_not_called()
                worker.assert_called_once_with('liming_maze_assistant', run_name='__main__', alter_sys=True)
                self.assertEqual(sequence, ['spawn', 'worker'])
                self.assertEqual(sys.argv[1:], args)

    def test_double_click_and_manager_diagnostic_only_load_manager(self):
        self.check_route([], manager=True)
        self.check_route(['--manager-runtime-check'], manager=True)

    def test_account_proxy_and_assistant_diagnostics_keep_arguments(self):
        for args in (['--serial', '127.0.0.1:16480'], ['--runtime-check'],
                     ['--managed-profile', 'p', '--serial', 'emulator-5554', '--managed-start', '--managed-hidden'],
                     ['--mitmdump-child', '-s', 'labyrinth_mitm_addon.py']):
            with self.subTest(args=args):
                self.check_route(args, manager=False)

    def test_mumu_wait_messages_preserve_the_observed_reason(self):
        for reason, hint in (('ADB 画面接近空白', '画面稳定'), ('MuMu 绑定核验期间画面已变化', '画面稳定'),
                             ('MuMu 实例画面无法唯一匹配', '不同画面'), ('ret=1', '自动重连')):
            with self.subTest(reason=reason):
                message = MuMuIpcPending(reason).notice()
                self.assertIn(reason, message)
                self.assertIn(hint, message)
