"""EX/Boss records stay local, including on upgrades with a legacy queue."""
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from battle_analysis import AnalysisStore
import labyrinth_battle_records as records
from labyrinth_mitm_addon import LabyrinthMitmAddon
from labyrinth_proxy import LabyrinthProxyProcess
from tests.test_labyrinth_proxy_binary import flow


class LocalBattleRecordTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.progress = self.base / 'progress.json'
        self.history = self.base / 'ex_boss_battle_records.jsonl'
        self.pending = self.base / 'ex_boss_battle_records.pending.jsonl'
        self.marker = self.base / 'ex_boss_battle_records.upload-state.json'
        self.logs = []
        self.enterContext(patch.dict(os.environ, LIMING_MAZE_USER_DATA_DIR=str(self.base),
                                     LIMING_MAZE_LOGIN_IMPORT_ONLY='0'))
        for name in ('RECORDS_PATH', 'RECORD_URL', 'RECORD_CONFIG', 'RECORD_TOKEN'):
            os.environ.pop('LIMING_MAZE_BATTLE_' + name, None)
        self.enterContext(patch.object(records, '_BATTLE_QUEST_INFO',
                                       {770120101: {'kind': 'ex', 'name': '幽灵领主'}}))

    def proxy(self):
        addon = LabyrinthMitmAddon(progress_path=self.progress, record_logger=self.logs.append)
        self.addCleanup(addon.done)
        return addon

    def rows(self):
        return [json.loads(line) for line in self.history.read_text(encoding='utf-8').splitlines()]

    def test_old_config_and_environment_cannot_trigger_upload_or_replay_on_restart(self):
        config = self.base / 'config' / 'battle_records.json'
        config.parent.mkdir()
        config.write_text('{"uploadUrl":"https://example.invalid/api/records","token":"old"}', encoding='utf-8')
        self.history.write_text('{"recordId":"old","success":true}\n', encoding='utf-8')
        self.pending.write_bytes(b'{"recordId":"queued","success":true}\n')
        self.marker.write_bytes(b'{"version":1}\n')
        protected = {p: p.read_bytes() for p in (config, self.pending, self.marker)}
        accesses = []
        original_open = Path.open

        def watch_open(path, *args, **kwargs):
            if path in protected or path == self.history:
                accesses.append((path, args[0] if args else kwargs.get('mode', 'r')))
            return original_open(path, *args, **kwargs)

        with patch('threading.Thread.start') as start, patch('urllib.request.urlopen') as urlopen, \
                patch('socket.socket.connect') as connect, patch.object(Path, 'open', watch_open):
            for env in ({}, {'LIMING_MAZE_BATTLE_RECORD_CONFIG': str(config),
                             'LIMING_MAZE_BATTLE_RECORD_URL': 'https://example.invalid/api/records',
                             'LIMING_MAZE_BATTLE_RECORD_TOKEN': 'legacy'}):
                with patch.dict(os.environ, env):
                    addon = self.proxy()
                    addon.response(flow('/labyrinth/boss_battle_finish', {}, {'data': {'result_type': 2}}))
                    addon.done()
        start.assert_not_called()
        urlopen.assert_not_called()
        connect.assert_not_called()
        self.assertEqual(accesses, [(self.history, 'a')] * 2)
        self.assertEqual({p: p.read_bytes() for p in protected}, protected)
        old, first, second = self.rows()
        self.assertEqual(old, {'recordId': 'old', 'success': True})
        self.assertTrue(first['success'] and second['success'])
        self.assertNotEqual(first['recordId'], second['recordId'])
        self.assertEqual(self.logs, [])

    def test_wins_and_losses_share_local_history_without_queue_or_marker(self):
        collector = self.proxy().battle_records
        for result_type in (2, 1):
            collector.observe('/labyrinth/boss_battle_start', {'unit_id_list': [100101]}, {})
            collector.observe('/labyrinth/boss_battle_finish', {}, {'data': {'result_type': result_type}})
        rows = self.rows()
        self.assertEqual([(r['kind'], r['success']) for r in rows], [('boss', True), ('boss', False)])
        self.assertEqual(rows[1]['team'], [{'slot': 1, 'unitId': 100101}])
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.marker.exists())

    def test_ex_pairs_scrub_private_data_and_remain_importable(self):
        for computer in ('computer-a', 'computer-b'):
            collector = records.BattleRecordCollector(self.history, machine_id='emulator-5554', machine_name=computer)
            request = {'quest_id': 770120101, 'unit_id_list': [100101, 100201], 'viewer_id': 'private'}
            collector.observe('/labyrinth/battle_start', request, {'data': {'battle_log_id': 123}})
            result = collector.observe('/labyrinth/battle_finish', {'battle_log_id': 123},
                                       {'data': {'result_type': 2, 'sid': 'private'}})
            self.assertEqual(result['kind'], 'ex')
            self.assertEqual(result['stageName'], '幽灵领主')
            self.assertIn('durationSeconds', result)
            self.assertEqual(result, self.rows()[-1])
        self.assertNotIn('private', self.history.read_text(encoding='utf-8'))
        self.assertEqual({r['machineName'] for r in self.rows()}, {'computer-a', 'computer-b'})
        store = AnalysisStore(self.base / 'analysis.sqlite3')
        self.assertEqual(store.import_path(self.history)['imported'], 2)
        self.assertEqual(store.import_path(self.base)['duplicates'], 2)

    def test_local_path_override_cannot_append_to_old_queue_or_marker(self):
        for path in (self.pending, self.marker):
            path.write_bytes(b'old')
            with patch.dict(os.environ, LIMING_MAZE_BATTLE_RECORDS_PATH=str(path)):
                self.proxy().battle_records.observe('/labyrinth/boss_battle_finish', {}, {'result_type': 2})
            self.assertEqual(path.read_bytes(), b'old')
        self.assertEqual(len(self.rows()), 2)

    def test_normal_fights_and_incomplete_ex_pairs_are_not_written(self):
        addon = self.proxy()
        collector = addon.battle_records
        collector.observe('/labyrinth/battle_start', {'quest_id': 1}, {})
        collector.observe('/labyrinth/battle_finish', {}, {'result_type': 2})
        collector.observe('/labyrinth/battle_start', {'quest_id': 770120101}, {})
        addon.done()
        collector.observe('/labyrinth/battle_finish', {}, {'result_type': 2})
        self.assertFalse(self.history.exists())

    def test_proxy_keeps_processing_after_local_write_error(self):
        self.history.mkdir()
        addon = self.proxy()
        addon.response(flow('/labyrinth/boss_battle_finish', {}, {'data': {'result_type': 2}}))
        self.assertIn('本地战斗记录保存失败', self.logs[0])
        self.history.rmdir()
        addon.response(flow('/labyrinth/boss_battle_finish', {}, {'data': {'result_type': 2}}))
        self.assertEqual(len(self.rows()), 1)

    def test_proxy_forwards_local_record_messages(self):
        logs = []
        proxy = LabyrinthProxyProcess(progress_path=self.progress, raw_capture_path=self.base / 'raw',
                                      addon_path=self.base / 'addon.py', confdir=self.base / 'ca', logger=logs.append)
        lines = ['EX/Boss本地战斗记录保存失败：磁盘空间不足', '保存结算分数失败：文件不可写']
        process = SimpleNamespace(stdout=io.StringIO(''.join('LIMING_PROXY_RECORD ' + line + '\n' for line in lines)),
                                  poll=lambda: None)
        proxy._read_output(process)
        self.assertEqual(logs, lines)


if __name__ == '__main__':
    unittest.main()
