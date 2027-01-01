"""The result clock follows a single run in one account, across processes."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from labyrinth_handoff import begin_handoff
from labyrinth_mitm_addon import LabyrinthMitmAddon
from settlement_history import (history_path, read_settlements, record_failure,
                                record_run_start, record_settlement)
from tests.test_labyrinth_proxy_binary import flow


NODES = [dict(block_id=100 + area, area=area, column=1, row=1) for area in range(1, 6)]
NODES.append(dict(block_id=111, area=1, column=2, row=1))
ROUTE = '\n'.join(f'区域{i}：1合流【起点】-2中【普通怪物】' for i in range(1, 6))


class ResultDurationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = history_path(self.root, alias='A')
        self.progress = self.root / 'progress.json'
        self.enterContext(patch.dict(os.environ, LIMING_MAZE_SCORE_HISTORY_PATH=str(self.path),
                                     LIMING_MAZE_BATTLE_RECORDS_PATH=str(self.root / 'records.jsonl')))

    def proxy(self):
        proxy = LabyrinthMitmAddon(progress_path=self.progress)
        self.addCleanup(proxy.done)
        return proxy

    def opening(self, proxy, stamp, run_id=42, block=0, endpoint='resume', result=1, nodes=NODES):
        data = {'block_id': block, 'map_list': nodes}
        req = {} if run_id is None else {'enter_id': run_id}
        if endpoint == 'enter':
            data.update(req)
            req = {}
        with patch('time.time', return_value=stamp):
            proxy.response(flow('/labyrinth/' + endpoint, req, {
                'data_headers': {'result_code': result}, 'data': data}))

    def test_native_opening_excludes_reroll_and_login_and_survives_restart(self):
        begin_handoff(self.progress, ROUTE, started_at=500, expected_enter_id=42, expected_map_nodes=NODES)
        self.opening(self.proxy(), 600)
        self.assertEqual(read_settlements(self.path), [])
        proxy = self.proxy()
        self.opening(proxy, 620, block=101)
        self.opening(proxy, 1000, block=111)
        for stamp in (2107.98, 2300):
            with patch('time.time', return_value=stamp):
                proxy.response(flow('/labyrinth/exit', {'data': {'enter_id': '0042'}},
                                    {'data': {'result_score': 0}}))
        self.assertEqual(read_settlements(self.path), [
            dict(id='run-42', time=2107.98, score=0, duration_seconds=1507)])

    def test_manual_enter_start_and_confirmed_failure(self):
        proxy = self.proxy()
        self.opening(proxy, 100, endpoint='enter')
        self.opening(proxy, 300, block=101)
        self.assertTrue(record_failure(self.path, 42, '战败', occurred_at=3820))
        self.assertFalse(record_failure(self.path, 42, '重复', occurred_at=4000))
        self.assertEqual(read_settlements(self.path), [
            dict(id='run-42', time=3820, reason='战败', duration_seconds=3720)])

    def test_missing_request_id_needs_selected_map_match(self):
        begin_handoff(self.progress, ROUTE, started_at=90, expected_enter_id=42, expected_map_nodes=NODES)
        proxy = self.proxy()
        self.opening(proxy, 100, run_id=None, nodes=[dict(n, quest_id=100) for n in NODES])
        self.opening(proxy, 110, run_id=None)
        record_failure(self.path, 42, '战败', occurred_at=210)
        self.assertEqual(read_settlements(self.path)[0]['duration_seconds'], 100)

    def test_first_column_start_same_id_in_two_accounts_is_independent(self):
        other = history_path(self.root, alias='B')
        self.opening(self.proxy(), 120, block=101)
        record_run_start(other, '00042', 270)
        for path, duration in [(self.path, 180), (other, 30)]:
            record_failure(path, 42, '分数未达标', occurred_at=300)
            self.assertEqual(read_settlements(path)[0]['duration_seconds'], duration)

    def test_mid_run_failed_and_incomplete_maps_cannot_start_a_timer(self):
        proxy = self.proxy()
        self.opening(proxy, 80, result=6002)
        self.opening(proxy, 90, nodes=NODES[:2])
        self.opening(proxy, 100, block=111)
        self.opening(proxy, 110, block=102)
        self.opening(proxy, 120, block=None)
        record_failure(self.path, 42, '战败', occurred_at=1500)
        self.assertNotIn('duration_seconds', read_settlements(self.path)[0])

    def test_fallbacks_do_not_lose_a_real_score_or_guess_a_duration(self):
        for stamp in (0, None, True, -10, float('nan'), float('inf'), '900'):
            record_run_start(self.path, 42, stamp)
        record_run_start(self.path, 43, 200)
        record_run_start(self.path, None, 150)
        with patch('time.time', return_value=190):
            for index, req in enumerate([{}, {'enter_id': 42}, {'enter_id': 43}]):
                record_settlement(self.path, req, {'data': {'result_score': 100}}, bytes([index]))
        rows = read_settlements(self.path)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all('duration_seconds' not in row for row in rows))

    def test_start_cache_is_bounded_and_damage_never_blocks_a_result(self):
        for i in range(1, 40):
            record_run_start(self.path, i, i)
        cache = self.path.parent / 'starts' / self.path.name
        self.assertEqual(len(json.loads(cache.read_text('utf-8'))), 20)
        cache.write_text('[', encoding='utf-8')
        record_failure(self.path, 39, '战败', occurred_at=100)
        record_settlement(self.path, {'enter_id': 38}, {'data': {'result_score': 1}}, b'abc')
        self.assertEqual(len(read_settlements(self.path)), 2)
        self.assertFalse(any('duration_seconds' in r for r in read_settlements(self.path)))

    def test_start_write_error_does_not_block_progress(self):
        with patch('settlement_history.atomic_json', side_effect=OSError('read only')):
            self.opening(self.proxy(), 100, block=101)
        self.assertEqual(json.loads(self.progress.read_text('utf8'))['currentBlockId'], 101)

    def test_equal_start_and_end_is_zero_and_score_wins(self):
        record_run_start(self.path, 42, 500)
        record_failure(self.path, 42, '战败', occurred_at=500)
        self.assertEqual(read_settlements(self.path)[0]['duration_seconds'], 0)
        with patch('time.time', return_value=502):
            record_settlement(self.path, {'enter_id': 42}, {'data': {'result_score': 123}}, b'abc')
        self.assertEqual(read_settlements(self.path), [
            dict(id='run-42', time=502, score=123, duration_seconds=2)])
