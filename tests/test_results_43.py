"""Only finished runs belong in the per-account results view."""
import json
import tempfile
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import patch

from liming_maze_assistant import App
from settlement_history import history_path, read_settlements, record_failure, record_settlement
from tests import test_battle_retreat_flow as battle
from tests import test_labyrinth_score as scores


class ResultFiles(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = history_path(root.name, alias='A')
        self.other = history_path(root.name, alias='B')

    def score(self, number, value):
        with patch('settlement_history.time.time', return_value=number):
            record_settlement(self.path, {'enter_id': number}, {'data': {'result_score': value}}, b'body')

    def test_merge_before_limit_and_keep_legacy_scores_intact(self):
        for i in range(1, 42, 2):
            self.score(i, 40000 + i)
        original = self.path.read_bytes()
        for i in range(40, 0, -2):
            record_failure(self.path, i, '战斗失败', occurred_at=i)
        self.assertEqual(self.path.read_bytes(), original)
        rows = read_settlements(self.path)
        self.assertEqual([r['time'] for r in rows], list(range(41, 21, -1)))
        self.assertEqual([r.get('reason') for r in rows], [None, '战斗失败'] * 10)
        self.assertFalse(record_failure(self.path, 2, '太早', occurred_at=2))
        self.assertEqual(read_settlements(self.other), [])

    def test_zero_score_supersedes_failure_without_duplication_in_either_order(self):
        self.assertTrue(record_failure(self.path, '0012', '失败', occurred_at=11))
        self.assertFalse(record_failure(self.path, 12, '重复'))
        self.score(12, 0)
        self.assertFalse(record_failure(self.path, 12, '延迟的失败'))
        self.assertEqual(read_settlements(self.path), [dict(id='run-12', time=12, score=0)])
        self.assertTrue(record_failure(self.other, 12, '战败'))
        self.assertEqual(read_settlements(self.other)[0]['reason'], '战败')

    def test_only_failures_and_no_game_id(self):
        for i in range(1, 25):
            self.assertTrue(record_failure(self.path, i, '战败', occurred_at=i))
        self.assertFalse(self.path.exists())
        self.assertTrue(record_failure(self.path, None, '分数未达标'))
        self.assertFalse(record_failure(self.path, None, '缺少旧对局编号', occurred_at=40))
        self.assertFalse(record_failure(self.path, 27, '   '))
        rows = read_settlements(self.path)
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0]['reason'], '分数未达标')
        self.assertEqual(rows[-1]['id'], 'run-6')

    def test_corrupted_failure_file_cannot_block_normal_scores(self):
        record_failure(self.path, 1, '战败')
        failed = self.path.parent / 'failures' / self.path.name
        failed.write_text('[{}]', encoding='utf8')
        self.score(2, 47500)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf8'))[0]['score'], 47500)
        with self.assertRaises(ValueError):
            read_settlements(self.path)


class ResultFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        battle.BattleRetreatFlowTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        battle.BattleRetreatFlowTests.engine.ocr.close()

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = history_path(root.name, alias='A')
        self.other = history_path(root.name, alias='B')
        self.base = battle.BattleRetreatFlowTests()
        self.base.setUp()
        self.app = self.base.app
        self.app._labyrinth_proxy_serial = 'mock-device'
        self.app._labyrinth_proxy = SimpleNamespace(score_history_path=self.path)
        self.frame = self.base.frames['battle_failure']

    def menu(self, active=False):
        with patch.object(self.app.engine, 'detect_limimg_main_screen', return_value=(True, .9, 'main')), \
             patch.object(self.app.engine, 'detect_limimg_challenge_active', return_value=(active, 0, 'check')):
            return self.base.control(self.frame, self.base.ready('liming_main'))

    def lose(self):
        with patch.object(self.app, '_battle_action_button_ready', return_value=True):
            return self.base.control(self.frame, self.base.ready('battle_failure'))

    def test_one_loss_and_retry_are_not_a_finished_run(self):
        self.assertIn('重新挑战', self.lose())
        self.assertIsNone(getattr(self.app, '_pending_battle_result', None))
        self.assertEqual(read_settlements(self.path), [])

    def test_terminal_loss_only_once_after_menu(self):
        self.app._auto_battle_failure_count = 10
        self.assertIn('结束', self.lose())
        self.assertEqual(read_settlements(self.path), [])
        self.assertEqual(self.menu(), '已启动刷开局')
        self.menu()
        rows = read_settlements(self.path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], 'run-54826')
        self.assertEqual(rows[0]['reason'], '第4层EX战败11次，重试次数用尽')

    def test_restart_policy_includes_specific_reason_or_known_fallback(self):
        for decision, reason in [
            ({'defeat_count': 1, 'max_retries': 3}, '无可用新阵容'),
            ({'defeat_count': 4, 'max_retries': 3}, '重试次数用尽'),
            ({}, 'Lanly 决定重开'),
        ]:
            with self.subTest(decision=decision):
                self.app._pending_battle_result = None
                App._remember_battle_retreat(self.app, 'mock-device', 1, dict(action='retry_run', **decision))
                self.assertIn(reason, self.app._pending_battle_result['reason'])

    def test_changed_account_does_not_receive_pending_loss(self):
        self.app._auto_battle_failure_count = 10
        self.lose()
        self.app._labyrinth_proxy.score_history_path = self.other
        self.menu()
        self.assertEqual(read_settlements(self.other), [])
        self.assertEqual(read_settlements(self.path), [])

    def test_below_target_waits_for_inactive_challenge_and_uses_final_target(self):
        app = self.app
        app._queue_operation_status = lambda *a: None
        app._handle_score_retreat = MethodType(App._handle_score_retreat, app)
        app.cfg.data['monitor'].update(target_score_enabled=True, target_score=50000)
        self.assertFalse(App._check_final_shop_score(app, 'mock-device', scores.snapshot(), fresh_after=99))
        self.assertEqual(read_settlements(self.path), [])
        app.cfg.data['monitor']['target_score'] = 51000
        with patch.object(app.engine, 'detect_limimg_main_screen', return_value=(True, .9)), \
             patch.object(app.engine, 'detect_limimg_challenge_active', return_value=(True, .9)):
            app._handle_score_retreat('mock-device', self.frame, self.base.ready('liming_main'))
        self.assertEqual(read_settlements(self.path), [])
        self.assertEqual(self.menu(), '已启动刷开局')
        row, = read_settlements(self.path)
        self.assertEqual((row['id'], row['reason']), ('run-42', '分数未达标（49800 < 51000）'))

    def test_history_io_error_does_not_prevent_reroll(self):
        self.app._auto_battle_failure_count = 10
        self.lose()
        with patch('liming_maze_assistant.record_failure', side_effect=OSError('write error')):
            self.assertEqual(self.menu(), '已启动刷开局')
        self.assertFalse(self.app._auto_retreat_after_failures)
        self.assertTrue(any('write error' in c.args[0] for c in self.app.log.call_args_list))
