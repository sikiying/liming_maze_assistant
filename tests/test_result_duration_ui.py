import os
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from multi_instance import MultiInstanceManager, ProfileStore, _format_result_duration
from settlement_history import history_path


class ResultDurationUiTests(unittest.TestCase):
    def test_duration_uses_whole_seconds_and_distinguishes_missing_from_zero(self):
        for seconds, expected in ((0, '00:00'), (61.9, '01:01'), (3599.99, '59:59'),
                                  (3600, '1:00:00'), (90061, '25:01:01')):
            with self.subTest(seconds=seconds):
                self.assertEqual(_format_result_duration(seconds), expected)
        for seconds in (None, False, True, '123', -1, -0.1, float('nan'), float('inf'), float('-inf')):
            with self.subTest(seconds=seconds):
                self.assertEqual(_format_result_duration(seconds), '—')

    def test_small_window_displays_durations_for_success_failure_and_legacy_rows(self):
        libraries = Path(__file__).resolve().parents[1] / '.build_tcl'
        if libraries.is_dir():
            self.enterContext(patch.dict(os.environ, TCL_LIBRARY=str(libraries / 'tcl8.6'),
                                          TK_LIBRARY=str(libraries / 'tk8.6')))
        directory = self.enterContext(tempfile.TemporaryDirectory())
        accounts = {name: {'username': name} for name in ('A', 'B')}
        self.enterContext(patch('multi_instance.load_credentials', return_value=accounts))
        self.enterContext(patch.object(MultiInstanceManager, '_request_scores'))
        store = ProfileStore(directory)
        first, second = [store.save(name=name, serial=name, account_alias=name) for name in accounts]
        stamp = 1700000000
        rows = {
            history_path(directory, account=accounts['A']): [
                dict(time=stamp, score=0, duration_seconds=0),
                dict(time=stamp - 1, reason='首领战失败', duration_seconds=3723),
                dict(time=stamp - 2, score=48000),
            ],
            history_path(directory, account=accounts['B']): [dict(time=stamp, score=1, duration_seconds=123)],
        }
        self.enterContext(patch('multi_instance.read_settlements', side_effect=rows.__getitem__))
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        window = MultiInstanceManager(root, directory, check_updates=False)
        self.addCleanup(window._dispose)
        window.geometry('780x600+0+0')
        window.attributes('-alpha', 0)
        table = window.score_table

        def select(row):
            window.tabs.selection_set(row['id'])
            window._selected()
            window.editor.select(window.scores_page)
            window._refresh_score_history(accounts)
            root.update()
            return table.get_children()

        success, failure, old = select(first)
        self.assertEqual(table.heading('duration', 'text'), '耗时')
        self.assertEqual(table.set(success, 'time'), time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(stamp)))
        self.assertEqual(table.set(success, 'score'), '0')
        self.assertFalse(table.tag_has('failure', success))
        self.assertEqual(table.set(failure, 'score'), '首领战失败')
        self.assertTrue(table.tag_has('failure', failure))
        self.assertTrue(table.tag_has('alternate', failure))
        self.assertEqual([table.set(item, 'duration') for item in (success, failure, old)], ['00:00', '1:02:03', '—'])
        self.assertIn('不含刷开局', window.scores_caption.get())
        self.assertTrue(table.bbox(failure, 'duration'))
        for column in ('time', 'duration', 'score'):
            self.assertGreaterEqual(table.column(column, 'width'), window._result_font.measure(table.set(failure, column)))
        widths = sum(table.column(name, 'minwidth') for name in table['columns'])
        if widths + 8 <= table.winfo_width():
            self.assertEqual(table.xview(), (0.0, 1.0))
        estimated = dict(time=stamp, score=48000, duration_seconds=3720, duration_from_log=True)
        with patch('multi_instance.legacy_result_durations', return_value=[estimated]) as recover:
            select(first)
            recover.assert_not_called()
            window._display_scores(window._read_scores(window.store.root, first, accounts, include_logs=True))
            recover.assert_called_once()
        item, = table.get_children()
        self.assertEqual(table.set(item, 'duration'), '约1:02:00')
        self.assertIn('旧日志估算', window.scores_caption.get())
        long_reason = '首领战失败' * 20
        rows[history_path(directory, account=accounts['A'])] = [dict(time=stamp, reason=long_reason)]
        select(first)
        self.assertGreaterEqual(table.column('score', 'width'), window._result_font.measure(long_reason))
        self.assertLess(table.xview()[1], 1)
        other, = select(second)
        self.assertEqual(table.set(other, 'duration'), '02:03')
        self.assertEqual(widths, sum(table.column(name, 'minwidth') for name in table['columns']))
