import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from labyrinth_mitm_addon import LabyrinthMitmAddon
from multi_instance import MultiInstanceManager, ProfileStore
from settlement_history import history_path, read_settlements, record_failure, record_settlement
from tests.test_labyrinth_proxy_binary import flow


class SettlementHistoryTests(unittest.TestCase):
    def test_proxy_only_records_successful_exit_settlements_and_keeps_last_twenty(self):
        with tempfile.TemporaryDirectory() as directory:
            path = history_path(directory, account={'username': 'first'})
            with patch.dict('os.environ', LIMING_MAZE_SCORE_HISTORY_PATH=str(path)):
                addon = LabyrinthMitmAddon(progress_path=Path(directory) / 'progress.json')
            self.addCleanup(addon.done)
            result = {'data_headers': {'result_code': 1}, 'data': {'result_score': 47200}}
            for i in range(22):
                addon.response(flow('/labyrinth/exit', {'enter_id': i + 1}, result))
            addon.response(flow('/labyrinth/exit', {'enter_id': 22}, result))
            addon.response(flow('/labyrinth/exit', {'enter_id': 23}, {'data_headers': {'result_code': 5},
                                                                      'data': {'result_score': 0}}))
            addon.response(flow('/labyrinth/exit', {'enter_id': 23}, {'data': {'result_score': False}}))
            addon.response(flow('/labyrinth/boss_battle_finish', {'enter_id': 23}, result))
            rows = read_settlements(path)
            self.assertEqual(len(rows), 20)
            self.assertEqual([i['id'] for i in rows], [f'run-{i}' for i in range(22, 2, -1)])
            self.assertEqual({i['score'] for i in rows}, {47200})
            addon.response(flow('/labyrinth/exit', {}, {'data': {'result_score': 0}}))
            addon.response(flow('/labyrinth/exit', {}, {'data': {'result_score': 0}}))
            self.assertEqual([i['score'] for i in read_settlements(path)][:2], [0, 47200])

    def test_manager_tab_switches_between_account_histories_and_refreshes(self):
        with tempfile.TemporaryDirectory() as directory, patch('multi_instance.load_credentials') as credentials:
            credentials.return_value = {a: {'username': a} for a in ('A', 'B')}
            store = ProfileStore(directory)
            first, second = [store.save(name=a, serial='device-' + a, account_alias=a, auto_login=False)
                             for a in ('A', 'B')]
            path = history_path(directory, account=credentials.return_value['A'])
            record_settlement(path, {'enter_id': 1}, {'data': {'result_score': 47600}}, b'packet')
            root = tk.Tk()
            root.withdraw()
            try:
                window = MultiInstanceManager(root, directory, check_updates=False)
                try:
                    self.assertEqual(window.editor.tabs()[1:3], (str(window.activity_page), str(window.scores_page)))
                    self.assertEqual(window.editor.tab(window.scores_page, 'text'), '最新20场结果')
                    self.assertEqual(window.score_table.heading('score', 'text'), '结算分数 / 失败原因')
                    window.tabs.selection_set(first['id'])
                    window._selected()
                    window.editor.select(window.scores_page)
                    root.update()
                    def scores():
                        return [window.score_table.set(i, 'score') for i in window.score_table.get_children()]
                    deadline = time.monotonic() + 3
                    while not scores() and time.monotonic() < deadline:
                        root.update()
                        time.sleep(.005)
                    self.assertEqual(scores(), ['47600'])
                    reason = '第4层EX战败4次，重试次数用尽'
                    record_failure(path, 2, reason)
                    window._refresh_ticket_counts()
                    self.assertEqual(scores(), [reason, '47600'])
                    items = window.score_table.get_children()
                    self.assertTrue(window.score_table.tag_has('failure', items[0]))
                    self.assertFalse(window.score_table.tag_has('failure', items[1]))
                    record_settlement(path, {'enter_id': 3}, {'data': {'result_score': 0}}, b'packet')
                    window._refresh_ticket_counts()
                    self.assertEqual(scores(), ['0', reason, '47600'])
                    window.tabs.selection_set(second['id'])
                    window._selected()
                    self.assertEqual(window.editor.select(), str(window.scores_page))
                    self.assertEqual(scores(), [])
                    path = history_path(directory, account=credentials.return_value['B'])
                    record_settlement(path, {'enter_id': 1}, {'data': {'result_score': 50200}}, b'packet')
                    window._refresh_ticket_counts()
                    self.assertEqual(scores(), ['50200'])
                    credentials.return_value['B']['server_id'] = 'removed-channel'
                    window._refresh_ticket_counts()
                    self.assertEqual(scores(), [])
                    self.assertIn('读取结算记录失败', window.scores_caption.get())
                    window.new_profile()
                    self.assertEqual(scores(), [])
                finally:
                    window._dispose()
            finally:
                root.update_idletasks()
                root.destroy()
