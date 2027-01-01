import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from result_duration_logs import legacy_result_durations


LOGIN = '已同意自动登录，正在为当前设备准备账号 测试甲。'
DEVICE = '本轮游戏客户端：测试；应用；设备=one'
DEPART = '自动点击：会话交接：出发读取新开局接口  base=(1,2)'
RESUME = '内置代理已更新初始地图：source=resume enterId=17 nodes=75'
START = [('23:59:40', LOGIN), ('23:59:41', DEVICE), ('23:59:58', DEPART), ('00:00:02', RESUME)]


class LegacyDurationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.start = datetime(2025, 1, 2, 0, 0, 2).timestamp()
        self.row = dict(id='run-17', time=self.start+152.8, score=0)

    def log(self, events, pid=1):
        path = self.root / 'logs' / f'run_20250101_235930_{pid}.log'
        path.parent.mkdir(exist_ok=True)
        path.write_text(''.join(f'[{clock}] {msg}\n' for clock, msg in events), encoding='utf-8')
        os.utime(path, (self.start+500, self.start+500))
        return path

    def read(self, *rows, alias='测试甲'):
        return legacy_result_durations(self.root, alias, list(rows) or [self.row])

    def test_midnight_reconnect_and_cache_no_log_writes(self):
        path = self.log(START + [('00:01:59', RESUME)])
        original = path.read_bytes()
        expected = [dict(self.row, duration_seconds=152, duration_from_log=True)]
        self.assertEqual(self.read(), expected)
        self.assertNotIn('duration_seconds', self.row)
        self.assertEqual(path.read_bytes(), original)
        with patch.object(Path, 'open', side_effect=AssertionError('log reopened')):
            self.assertEqual(self.read(), expected)
        for alias in ('', '测试', '测试乙'):
            self.assertEqual(self.read(alias=alias), [self.row])

    def test_failure_exact_limit_and_opaque_or_native_rows(self):
        self.log(START[:-1]+[('00:00:18', RESUME)])
        failed = dict(id='run-17', time=self.start+16+7200, reason='撤退')
        direct = dict(self.row, duration_seconds=0)
        opaque = dict(self.row, id='response-17')
        other = dict(self.row, id='run-170')
        self.assertEqual(self.read(failed, direct, opaque, other), [
            dict(failed, duration_seconds=7200, duration_from_log=True), direct, opaque, other])
        for finish in (self.start, failed['time']+1):
            test = dict(failed, time=finish)
            self.assertEqual(self.read(test), [test])

    def test_unproven_or_ambiguous_start(self):
        cases = [
            START[:2]+START[-1:],  # Login alone cannot prove a new run.
            START[1:],
            START[:-1]+[('00:00:19', RESUME)],
            START[:-1]+[('00:00:02', RESUME.replace('resume', 'enter'))],
            START[:2]+[('23:59:56', RESUME)]+START[2:],
            START[:-1]+[('23:59:59', LOGIN.replace('甲','乙'))]+START[-1:],
            START[:-1]+[('23:59:59', DEVICE.replace('one','two'))]+START[-1:],
            START+[('00:01:02', DEPART), ('00:01:04', RESUME)],
        ]
        base = self.root
        for i, events in enumerate(cases):
            with self.subTest(case=i):
                self.root = base / f'case{i}'
                self.root.mkdir()
                self.log(events)
                self.assertEqual(self.read(), [self.row])

    def test_conflicting_files(self):
        self.log(START)
        self.log(START, pid=2)
        self.assertEqual(self.read(), [self.row])

    def test_absent_or_unreadable_logs(self):
        self.assertEqual(self.read(), [self.row])
        self.root = self.root / 'other'
        self.root.mkdir()
        self.log(START)
        with patch.object(Path, 'open', side_effect=PermissionError):
            self.assertEqual(self.read(), [self.row])
