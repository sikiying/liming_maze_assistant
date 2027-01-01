"""Exercise double-click startup without launching a real manager or emulator."""
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from app_update import version_key
import multi_account_manager_app as manager


ASSISTANT = Path(__file__).resolve().parents[1] / 'liming_maze_assistant.py'


class DefaultManagerEntryTests(unittest.TestCase):
    def test_assistant_double_click_runs_only_the_standalone_manager(self):
        with patch.object(sys, 'argv', [str(ASSISTANT)]), \
             patch('runtime_support.install_runtime_diagnostics') as diagnostic, \
             patch.object(manager, 'run_manager', return_value=False) as run, \
             patch('multiprocessing.freeze_support') as freeze, \
             patch('subprocess.Popen') as child, self.assertRaises(SystemExit) as exit_result:
            runpy.run_path(str(ASSISTANT), run_name='__main__')
        freeze.assert_called_once()
        self.assertEqual(exit_result.exception.code, 0)
        self.assertEqual(diagnostic.call_args.args[1], 'manager')
        run.assert_called_once_with()
        child.assert_not_called()

    def test_explicit_workers_and_device_launches_keep_their_original_entry(self):
        for args, kind in [
            (['--managed-profile', '123', '--serial', 'offline'], 'client'),
            (['--managed-profile', '123', '--managed-start', '--managed-hidden'], 'client'),
            (['--serial', 'offline'], 'client'),
            (['--runtime-check'], 'client'),
            (['--mitmdump-child'], 'proxy'),
        ]:
            with self.subTest(args=args), patch.object(sys, 'argv', [str(ASSISTANT), *args]), \
                 patch.object(manager, 'run_entry') as entry, \
                 patch('runtime_support.install_runtime_diagnostics', side_effect=SystemExit(0)) as diagnostic, \
                 self.assertRaises(SystemExit):
                runpy.run_path(str(ASSISTANT), run_name='__main__')
            entry.assert_not_called()
            self.assertEqual(diagnostic.call_args.args[1], kind)

    def test_release_numbers_are_single_digits_with_legacy_comparison(self):
        for version in ('5.0.10', '5.10.0', '10.0.0', '5.00.1', '05.0.0', '5.0', '5.0.1.0'):
            with self.subTest(version=version), self.assertRaises(ValueError):
                version_key(version)
        ordered = ['4.45', '4.46.45', '5.0.0', '5.0.9', '5.1.0', '5.9.9', '6.0.0', '9.9.9']
        self.assertEqual(sorted(reversed(ordered), key=version_key), ordered)
