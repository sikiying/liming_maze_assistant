"""Final-shop score, target boundaries, fresh inventories and logged retreat."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from labyrinth_progress import LabyrinthProgressStore, LabyrinthProgressProvider
from labyrinth_score import estimate_final_score, is_final_shop_map, target_score
from liming_maze_assistant import App, ConfigManager


FIXTURE = Path(__file__).parent / 'fixtures/final_shop_inventory_20261019.json'


def payload():
    return json.loads(FIXTURE.read_text(encoding='utf-8'))


def snapshot():
    return LabyrinthProgressStore().ingest({'response': payload(), 'request': {'enter_id': 42}}, observed_at=100)


def application(*, enabled=True, target=50000):
    app = SimpleNamespace(cfg=SimpleNamespace(data={'monitor': {
        'target_score_enabled': enabled, 'target_score': target}}),
        engine=SimpleNamespace(), log=Mock(), _queue_operation_status=Mock())
    app._check_final_shop_score = MethodType(App._check_final_shop_score, app)
    return app


class InventoryScoreTests(unittest.TestCase):
    def test_real_captured_inventory_matches_requested_formula(self):
        state = snapshot()
        self.assertTrue(is_final_shop_map(state))
        self.assertEqual((state.owned_unit_count, state.owned_relic_count), (45, 26))
        self.assertEqual(estimate_final_score(state, fresh_after=99), 49800)
        published = state.to_public_dict()
        loaded = LabyrinthProgressStore().ingest(published)
        self.assertEqual(loaded.inventory_observed_at, 100)
        self.assertEqual(estimate_final_score(loaded, fresh_after=99), 49800)
        self.assertNotIn('unit_list', published)
        self.assertNotIn('relic_list', published)

    def test_proxy_publication_retains_counts_and_clears_them_on_move(self):
        from labyrinth_mitm_addon import LabyrinthMitmAddon
        from tests.test_labyrinth_proxy_binary import flow
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'progress.json'
            addon = LabyrinthMitmAddon(progress_path=path)
            self.addCleanup(addon.done)
            addon.response(flow('/labyrinth/resume', {'enter_id': 42}, payload()))
            provider = LabyrinthProgressProvider(file_path=path)
            state = provider.read()
            self.assertEqual(estimate_final_score(state, fresh_after=state.observed_at-.5), 49800)
            addon.response(flow('/labyrinth/move', {'enter_id': 42, 'block_id': 50801},
                                {'data': {'status': {'type': 5}}}))
            state = provider.read()
            self.assertIsNone(state.owned_unit_count)
            self.assertIsNone(state.inventory_observed_at)

    def test_missing_malformed_or_candidate_lists_are_not_zero_owned_inventory(self):
        for change in ('missing', 'candidate', 'request', 'boolean', 'decimal'):
            body = payload()
            if change in ('missing', 'candidate', 'request'):
                units = body['data'].pop('unit_list')
                if change == 'candidate':
                    body['data']['status']['candidate_unit_list'] = units
                if change == 'request':
                    body = {'response': body, 'request': {'unit_list': units, 'relic_list': []}}
            else:
                body['data']['unit_list'][0]['unit_id'] = True if change == 'boolean' else 1.2
            with self.subTest(change=change):
                state = LabyrinthProgressStore().ingest(body, observed_at=100)
                self.assertIsNone(estimate_final_score(state, fresh_after=99))
        empty = payload()
        empty['data'].update(unit_list=[], relic_list=[])
        state = LabyrinthProgressStore().ingest(empty, observed_at=100)
        self.assertEqual(estimate_final_score(state, fresh_after=99), 30400)

    def test_unique_owned_ids_not_effect_counts_or_enabled_counts(self):
        body = payload()
        body['data']['unit_list'] = [{'unit_id': 1}, {'unit_id': '1'}, {'unit_id': 2}]
        body['data']['relic_list'] = [{'relic_id': 1, 'enable': 0, 'effected_count': 500}, {'relic_id': 1}]
        state = LabyrinthProgressStore().ingest(body, observed_at=100)
        self.assertEqual((state.owned_unit_count, state.owned_relic_count), (2, 1))

    def test_position_requires_fifth_area_penultimate_shop_then_boss_and_idle(self):
        state = snapshot()
        for changed in (replace(state, area=4), replace(state, current_block_id=50601),
                        replace(state, current_block_id=50801), replace(state, current_status_type=7),
                        replace(state, current_status_type=None)):
            self.assertIsNone(estimate_final_score(changed, fresh_after=99))
        nodes = tuple(replace(n, block_id=n.block_id*3+17,
                              next_block_id_list=tuple(i*3+17 for i in n.next_block_id_list)) for n in state.map_nodes)
        opaque = replace(state, current_block_id=state.current_block_id*3+17, map_nodes=nodes)
        self.assertEqual(estimate_final_score(opaque, fresh_after=99), 49800)

    def test_status_updates_do_not_freshen_inventory(self):
        store = LabyrinthProgressStore()
        store.ingest(payload(), observed_at=100)
        with patch('labyrinth_progress.time.time', return_value=200):
            state = store.update_status({'data': {'status': {'type': 0}}})
        self.assertEqual(state.observed_at, 200)
        self.assertEqual(state.inventory_observed_at, 100)
        self.assertIsNone(estimate_final_score(state, fresh_after=199))

    def test_threshold_below_equal_above_and_disabled(self):
        for enabled, target, proceeds in ((True, 49799, True), (True, 49800, True),
                                          (True, 49801, False), (False, 50000, True)):
            with self.subTest(enabled=enabled, target=target):
                app = application(enabled=enabled, target=target)
                self.assertEqual(app._check_final_shop_score('device', snapshot(), fresh_after=99), proceeds)
                self.assertEqual(bool(getattr(app, '_score_retreat_context', None)), not proceeds)
                output = '\n'.join(c.args[0] for c in app.log.call_args_list)
                self.assertIn('(45 × 100 + 26 × 200 + 15200) × 2 = 49800', output)
                if enabled and proceeds:
                    self.assertIn('>=', output)

    def test_missing_or_invalid_target_holds_without_retreat_and_success_can_retry(self):
        for state, target in ((replace(snapshot(), owned_relic_count=None), 50000), (snapshot(), 0),
                              (replace(snapshot(), inventory_observed_at=90), 50000)):
            app = application(target=target)
            self.assertFalse(app._check_final_shop_score('device', state, fresh_after=99))
            self.assertFalse(getattr(app, '_score_retreat_context', None))
            self.assertEqual(app._auto_route_cycle_phase, 'hold_main')

    def test_logs_are_deduplicated_but_new_run_and_target_changes_are_recorded(self):
        app = application(target=49800)
        state = snapshot()
        for _ in range(3):
            app._check_final_shop_score('device', state, fresh_after=99)
        self.assertEqual(app.log.call_count, 2)
        app._check_final_shop_score('device', replace(state, enter_id=43), fresh_after=99)
        self.assertEqual(app.log.call_count, 4)
        app.cfg.data['monitor']['target_score'] = 50000
        app._check_final_shop_score('device', replace(state, enter_id=43), fresh_after=99)
        self.assertEqual(app.log.call_count, 6)

    def test_score_and_decision_are_written_to_existing_session_log(self):
        with tempfile.TemporaryDirectory() as directory:
            app = application()
            app._session_log_path = Path(directory) / 'run.log'
            app._log_file_lock = threading.Lock()
            app.log = MethodType(App.log, app)
            app._check_final_shop_score('device', snapshot(), fresh_after=99)
            log = app._session_log_path.read_text(encoding='utf-8')
            self.assertIn('= 49800', log)
            self.assertIn('49800 < 50000', log)
            self.assertIn('自动撤退并重新刷开局', log)

    def test_route_worker_checks_score_before_any_boss_click(self):
        for target, expected_clicks in ((49800, 1), (49801, 0)):
            app = application(target=target)
            app.cfg.data['route_plan'] = {'text': 'fixture'}
            app.stop_event = threading.Event()
            frame = object()
            app.capture = SimpleNamespace(screenshot=Mock(return_value=(frame, 'fixture')))
            app._runtime_recenter_map_for_position_check = Mock(return_value=(frame, 'fixture'))
            provider = SimpleNamespace(read=Mock(return_value=snapshot()), file_path=Path('fixture.json'))
            app._get_route_progress_provider = Mock(return_value=provider)
            app.engine = SimpleNamespace(detect_route_map_by_retreat=Mock(return_value=(True, 'map')),
                detect_region_from_top=Mock(return_value=5),
                route_plan=lambda: {5: [{'step': 7, 'type': '商店'}, {'step': 8, 'type': 'Boss'}]},
                _route_step_index=lambda plan, no: 0, set_route_player_step=Mock(), set_route_step_number=Mock())
            app._test_select_next_route_from_centered_map = Mock(return_value=dict(kind='selected', x=1, y=2))
            app._tap_move_target_confirm_without_validation = Mock()
            with patch('liming_maze_assistant.time.time', return_value=100), \
                 patch('liming_maze_assistant.confirm_handoff', return_value=(True, '无待交接会话')):
                App._runtime_verify_route_position_worker(app, 'device')
            self.assertEqual(app._test_select_next_route_from_centered_map.call_count, expected_clicks)
            self.assertEqual(app._tap_move_target_confirm_without_validation.call_count, expected_clicks)
            self.assertFalse(app._auto_route_runtime_busy)


class TargetScoreUiTests(unittest.TestCase):
    def test_reserve_defaults_to_zero_and_survives_device_switch_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            model = ConfigManager(path)
            model.bind_device('a')
            self.assertEqual(model.data['monitor']['reserved_tickets'], 0)
            model.data['monitor']['reserved_tickets'] = 3
            model.bind_device('b')
            self.assertEqual(model.data['monitor']['reserved_tickets'], 0)
            model.data['monitor']['reserved_tickets'] = 8
            model.save()
            restored = ConfigManager(path)
            self.assertEqual(restored.data['monitor']['reserved_tickets'], 0)
            for serial, expected in [('b', 8), ('a', 3)]:
                restored.bind_device(serial)
                self.assertEqual(restored.data['monitor']['reserved_tickets'], expected)

    def test_top_row_toggle_numeric_input_and_saved_settings(self):
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
        root.withdraw()
        try:
            app = SimpleNamespace(cfg=SimpleNamespace(data={'monitor': {}}, save=Mock()), log=Mock(),
                target_score_enabled_var=tk.BooleanVar(master=root, value=False),
                target_score_var=tk.StringVar(master=root, value=''),
                reserved_tickets_var=tk.StringVar(master=root, value='0'))
            app._save_target_score_settings = MethodType(App._save_target_score_settings, app)
            row = ttk.Frame(root)
            row.pack()
            App._build_target_score_controls(app, row)
            self.assertEqual(str(app.target_score_entry['state']), 'disabled')
            app.target_score_checkbox.invoke()
            self.assertEqual(str(app.target_score_entry['state']), 'normal')
            self.assertTrue(app.cfg.data['monitor']['target_score_enabled'])
            app.target_score_var.set('50000')
            app._save_target_score_settings()
            self.assertEqual(app.cfg.data['monitor']['target_score'], 50000)
            app._score_retreat_context = dict(score=49800, target=50000)
            app.target_score_checkbox.invoke()
            self.assertFalse(app.cfg.data['monitor']['target_score_enabled'])
            self.assertEqual(app.cfg.data['monitor']['target_score'], 50000)
            self.assertIsNone(app._score_retreat_context)
            self.assertEqual(app.cfg.save.call_count, 3)
            self.assertIn('50000', '\n'.join(c.args[0] for c in app.log.call_args_list))
            self.assertEqual(str(app.reserved_tickets_entry['state']), 'normal')
            self.assertLess(app.target_score_entry.master.pack_slaves().index(app.target_score_entry),
                            app.target_score_entry.master.pack_slaves().index(app.reserved_tickets_entry))
            app.reserved_tickets_var.set('7')
            app._save_target_score_settings()
            self.assertEqual(app.cfg.data['monitor']['reserved_tickets'], 7)
            for invalid in ('', '-3', '3.5', 'abc'):
                app.reserved_tickets_var.set(invalid)
                app._save_target_score_settings()
                self.assertEqual(app.cfg.data['monitor']['reserved_tickets'], 7)
                self.assertEqual(app.reserved_tickets_var.get(), '7')
        finally:
            root.destroy()

    def test_invalid_numeric_inputs_do_not_create_a_target(self):
        for value in ('', 0, -1, True, '50000.5', 'nan', '1e5', '9999999999'):
            self.assertEqual(target_score(value), 0)
        self.assertEqual(target_score(' 50000 '), 50000)


class ScoreRetreatFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tests.test_battle_retreat_flow as harness
        harness.BattleRetreatFlowTests.setUpClass()
        cls.harness = harness

    def setUp(self):
        self.base = self.harness.BattleRetreatFlowTests()
        self.base.setUp()
        self.app, self.engine = self.base.app, self.base.engine
        self.app.cfg.data['monitor'].update(target_score_enabled=True, target_score=50000)
        self.app._handle_score_retreat = MethodType(App._handle_score_retreat, self.app)
        self.app._score_retreat_context = dict(serial='mock-device', score=49800, target=50000)

    def test_map_both_confirmations_then_main_rerolls_only_after_acknowledgement(self):
        frame = self.base.frames['battle_end_confirm']
        with patch.object(self.engine, 'detect_route_map_by_retreat', return_value=(True, 'confirmed map')), \
             patch.object(self.engine, 'find_route_retreat_button', return_value=((595, 420), .99, 'fixture')):
            action = self.base.control(frame, self.base.ready('route_map'))
        self.assertIn('地图撤退', action)
        self.assertEqual(self.app._auto_pending_click['state'], 'route_map')
        self.app._auto_reroll_unstarted_maze.assert_not_called()
        for state in ('battle_end_confirm', 'battle_end_ticket_confirm'):
            action, _ = self.base.drive(state, animate=True)
            self.assertIsNotNone(action)
            self.assertIsNotNone(self.app._score_retreat_context)
            self.app._auto_reroll_unstarted_maze.assert_not_called()
        points = [c.args[2:4] for c in self.app._auto_tap_base.call_args_list]
        self.assertEqual(points, [(595, 420), (417, 322), (512, 322)])
        with patch.object(self.engine, 'detect_limimg_main_screen', return_value=(True, .9, 'main')), \
             patch.object(self.engine, 'detect_limimg_challenge_active', return_value=(False, 0, 'none')):
            action = self.base.control(frame, self.base.ready('liming_main'))
        self.assertEqual(action, '已启动刷开局')
        self.assertIsNone(self.app._score_retreat_context)
        self.app._auto_reroll_unstarted_maze.assert_called_once()
        logs = '\n'.join(c.args[0] for c in self.app.log.call_args_list)
        for text in ('49800<50000', '结束确认', '返还迷宫通行证', '已确认返回黎明界主界面', '重新刷开局'):
            self.assertIn(text, logs)

    def test_wrong_device_stop_pause_or_boss_cannot_trigger_input(self):
        frame = self.base.frames['battle_end_confirm']
        for kind in ('other_device', 'stopped', 'paused', 'boss'):
            with self.subTest(kind=kind):
                self.app.stop_event.clear()
                self.app._recognition_paused = kind == 'paused'
                if kind == 'stopped':
                    self.app.stop_event.set()
                serial = 'other-device' if kind == 'other_device' else 'mock-device'
                result = self.base.ready('boss' if kind == 'boss' else 'battle_end_confirm')
                App._auto_control(self.app, serial, frame, result)
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_reroll_unstarted_maze.assert_not_called()

    def test_active_challenge_or_ambiguous_main_never_restarts(self):
        frame = self.base.frames['battle_end_confirm']
        for active, main in ((True, True), (False, False)):
            with patch.object(self.engine, 'detect_limimg_main_screen', return_value=(main, .9, 'main')), \
                 patch.object(self.engine, 'detect_limimg_challenge_active', return_value=(active, .9, 'challenge')):
                self.base.control(frame, self.base.ready('liming_main'))
        self.assertIsNotNone(self.app._score_retreat_context)
        self.app._auto_reroll_unstarted_maze.assert_not_called()

    def test_rejected_click_is_not_logged_as_completed_retreat(self):
        frame = self.base.frames['battle_end_confirm']
        self.app._auto_tap_base = Mock(return_value=False)
        with patch.object(self.engine, 'detect_route_map_by_retreat', return_value=(True, 'map')), \
             patch.object(self.engine, 'find_route_retreat_button', return_value=((595, 420), .99, 'fixture')):
            self.assertIsNone(self.base.control(frame, self.base.ready('route_map')))
        self.assertIsNotNone(self.app._score_retreat_context)
        self.app.log.assert_not_called()
        self.app._auto_reroll_unstarted_maze.assert_not_called()

    def test_new_run_or_changed_map_node_cancels_old_retreat(self):
        frame = self.base.frames['battle_end_confirm']
        self.app._score_retreat_context.update(block_id=50701, enter_id=42)
        self.assertIsNone(self.base.control(frame, self.base.ready('route_map')))
        self.assertIsNone(self.app._score_retreat_context)
        self.assertTrue(self.app._auto_route_verify_needed)
        self.app._auto_tap_base.assert_not_called()
        self.assertIn('对局或节点已改变', self.app.log.call_args.args[0])

    def test_settings_changed_after_worker_decision_cannot_retreat(self):
        frame = self.base.frames['battle_end_confirm']
        self.app.cfg.data['monitor']['target_score_enabled'] = False
        self.assertIsNone(self.base.control(frame, self.base.ready('battle_end_confirm')))
        self.assertIsNone(self.app._score_retreat_context)
        self.app._auto_tap_base.assert_not_called()


if __name__ == '__main__':
    unittest.main()
