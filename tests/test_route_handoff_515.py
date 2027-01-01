"""Offline coverage for resuming a different branch of the same map."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import labyrinth_handoff as handoff
from labyrinth_progress import LabyrinthMapNode, LabyrinthProgressSnapshot
from native_game_session import NativeGameError
from native_opening import AREA_TYPES, OpeningConfig, find_routes, route_text


def forked_map():
    """Two paths diverge at column 2 and only converge again at column 4."""
    nodes = []
    for area, kinds in AREA_TYPES.items():
        for column, kind in enumerate(kinds, 1):
            block = area * 10000 + column * 100 + 1
            nodes.append(dict(block_id=block, area=area, column=column, row=1, block_type=kind,
                              quest_id=(7700 + area) * 100000 + 101 if kind == 8 else 0,
                              next_block_id_list=[block + 100] if column < len(kinds) else []))
    nodes[0]['next_block_id_list'].append(10202)
    nodes.append(dict(nodes[1], block_id=10202, row=2, block_type=5, next_block_id_list=[10302]))
    nodes.append(dict(nodes[2], block_id=10302, row=2))
    return nodes


def snapshot(nodes):
    return LabyrinthProgressSnapshot(
        current_block_id=10202, enter_id=42, area=1, column=2, row=2,
        observed_at=205, source='fixture', guild_id=3,
        map_nodes=tuple(LabyrinthMapNode(**dict(n, next_block_id_list=tuple(n['next_block_id_list'])))
                        for n in nodes))


class LiveRouteTests(unittest.TestCase):
    def setUp(self):
        self.nodes = forked_map()
        self.cfg = OpeningConfig(3, 5, 1, perfect_start=True, third_type='遗物')

    def test_missing_sibling_on_unselected_branch_cannot_shift_labels(self):
        self.nodes[-1].update(block_id=10303, row=3)
        self.nodes[-2]['next_block_id_list'] = [10303]
        with self.assertRaisesRegex(NativeGameError, '行号'):
            find_routes(self.nodes, self.cfg, current_block_id=10201)

    def test_post_login_route_change_requires_confirmed_map_and_new_worker_check(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from liming_maze_assistant import App
        from tests.test_native_opening import RecoveryTests
        app = RecoveryTests().waiting_app()
        app.engine = SimpleNamespace(detect_route_map_by_retreat=Mock(side_effect=[(False, ''), (True, '')]))
        with patch('liming_maze_assistant.time.monotonic', return_value=405), \
                patch('liming_maze_assistant.confirm_handoff', return_value=(False, handoff.ROUTE_CHANGED)):
            App._handle_autopcr_recovery(app, 'device', None, dict(state='route_map'))
            self.assertEqual(app._autopcr_recovery_phase, 'await_resume')
            handled, _ = App._handle_autopcr_recovery(app, 'device', None, dict(state='route_map'))
        self.assertTrue(handled)
        self.assertEqual(app._autopcr_recovery_phase, 'none')
        self.assertEqual(app._auto_route_cycle_phase, 'need_verify')
        self.assertTrue(app.engine.route_progress_pending)
        app._auto_tap_base.assert_not_called()
        app._request_game_restart_on_monitor_start.assert_not_called()

    def test_live_block_overrides_exact_route_and_forces_its_own_reachable_child(self):
        initial = find_routes(self.nodes, self.cfg)
        live = find_routes(self.nodes, self.cfg, current_block_id=10202)
        self.assertEqual([n['block_id'] for n in initial[1][1:3]], [10201, 10301])
        self.assertEqual([n['block_id'] for n in live[1][1:3]], [10202, 10302])
        self.assertIn('2上【事件】-3上【角色】', route_text(live, self.nodes))
        self.assertEqual(live[5], initial[5])

    def test_future_branch_prefers_fewer_deviations_even_if_it_is_the_upper_row(self):
        self.nodes[-2]['next_block_id_list'] = [10301, 10302]
        self.nodes[2]['block_type'] = 5
        self.assertIsNone(find_routes(self.nodes, self.cfg))
        live = find_routes(self.nodes, self.cfg, current_block_id=10202)
        self.assertEqual(live[1][2]['block_id'], 10302)

    def test_dead_end_must_not_fall_back_to_an_unrelated_reachable_branch(self):
        self.nodes[-2]['next_block_id_list'] = []
        self.assertIsNotNone(find_routes(self.nodes, self.cfg))
        self.assertIsNone(find_routes(self.nodes, self.cfg, current_block_id=10202))

    def test_invalid_id_or_inconsistent_sibling_number_rejected(self):
        with self.assertRaises(NativeGameError):
            find_routes(self.nodes, self.cfg, current_block_id=99999)
        self.nodes[-2]['row'] = 1
        with self.assertRaises(NativeGameError):
            find_routes(self.nodes, self.cfg, current_block_id=10202)

    def test_completed_boss_filter_does_not_relax_future_boss_filter(self):
        cfg = replace(self.cfg, area3_bosses=(319604,))
        self.assertIsNone(find_routes(self.nodes, cfg, current_block_id=10202))
        self.assertIsNotNone(find_routes(self.nodes, cfg, current_block_id=40101))
        self.assertIsNone(find_routes(self.nodes, replace(cfg, area5_bosses=(310103,)), current_block_id=40101))

    def test_replan_trigger_checks_both_current_row_and_outgoing_edge(self):
        from liming_maze_assistant import App, parse_route_plan
        current = snapshot(self.nodes)
        plan = parse_route_plan(route_text(find_routes(self.nodes, self.cfg), self.nodes))[1]
        self.assertTrue(App._route_needs_replan(current, plan))
        plan[1]['direction'] = '上'
        self.assertTrue(App._route_needs_replan(current, plan))
        plan[2]['direction'] = '上'
        self.assertFalse(App._route_needs_replan(current, plan))
        self.assertTrue(App._route_needs_replan(current, plan[:2]))
        self.assertFalse(App._route_needs_replan(replace(current, map_nodes=()), plan[:2]))


class ReplanHandoffTests(unittest.TestCase):
    def setUp(self):
        self.progress = Path(self.enterContext(TemporaryDirectory())) / 'labyrinth_progress.json'
        self.state = handoff.handoff_path(self.progress)
        self.selected = self.progress.with_name('labyrinth_selected_opening.json')
        self.nodes = forked_map()
        self.current = snapshot(self.nodes)
        cfg = OpeningConfig(3, 5, 1)
        self.old = route_text(find_routes(self.nodes, cfg), self.nodes)
        self.new = route_text(find_routes(self.nodes, cfg, current_block_id=10202), self.nodes)
        handoff.record_opening(self.progress, {'map_list': self.nodes, 'guild_id': 3, 'block_id': 10202},
                               endpoint='/labyrinth/resume', request={'enter_id': 42}, observed_at=205)

    def begin(self):
        handoff.begin_handoff(self.progress, self.old, account_alias='original', expected_enter_id=42,
                              expected_map_nodes=self.nodes, started_at=180)

    def replan(self, current=None, alias='original', scope='original', fresh_after=200):
        return handoff.replan_handoff(self.progress, self.new, current or self.current,
                                      account_alias=alias, account_scope=scope, fresh_after=fresh_after)

    def saved(self):
        return tuple(json.loads(p.read_text(encoding='utf-8')) if p.exists() else None
                     for p in (self.state, self.selected))

    def test_active_same_game_after_rename_updates_both_records_and_rejects_old_route(self):
        self.begin()
        self.assertTrue(handoff.confirm_handoff(self.progress, self.old, self.current)[0])
        with self.replan(alias='renamed'):
            pass
        state, selected = self.saved()
        self.assertEqual(state['state'], 'active')
        self.assertEqual(state['replannedAtBlock'], 10202)
        self.assertEqual(state['confirmedEnterId'], 42)
        self.assertEqual(selected['mapSignature'], state['confirmedMapSignature'])
        self.assertEqual(selected['routeText'], self.new)
        self.assertTrue(handoff.confirm_handoff(self.progress, self.new, self.current)[0])
        self.assertFalse(handoff.confirm_handoff(self.progress, self.old, self.current)[0])

    def test_missing_handoff_requires_both_account_and_enter_id(self):
        for invalid in (dict(alias='', scope=''), dict(current=replace(self.current, enter_id=None))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError), self.replan(**invalid):
                self.fail('invalid run was accepted')
            self.assertEqual(self.saved(), (None, None))
        with self.replan():
            pass
        self.assertTrue(handoff.confirm_handoff(self.progress, self.new, self.current)[0])

    def test_mismatch_or_stale_resume_never_overwrites_prior_route(self):
        self.begin()
        before = self.saved()
        changed = self.current.map_nodes[:-1] + (replace(self.current.map_nodes[-1], block_type=7),)
        for invalid in (dict(alias='other', scope='other'), dict(fresh_after=206),
                        dict(current=replace(self.current, observed_at=199)),
                        dict(current=replace(self.current, enter_id=43)),
                        dict(current=replace(self.current, guild_id=4)),
                        dict(current=replace(self.current, current_block_id=10201)),
                        dict(current=replace(self.current, map_nodes=changed))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError), self.replan(**invalid):
                self.fail('mismatch was accepted')
            self.assertEqual(self.saved(), before)

    def test_missing_map_and_damaged_handoff_cannot_be_rebuilt_from_snapshot_alone(self):
        self.state.write_text('[]', encoding='utf-8')
        with self.assertRaises(ValueError), self.replan():
            self.fail('malformed handoff was accepted')
        self.begin()
        before = self.saved()
        handoff.opening_path(self.progress).unlink()
        with self.assertRaises((OSError, ValueError)), self.replan():
            self.fail('missing resume was accepted')
        self.assertEqual(self.saved(), before)

    def test_runtime_save_failure_restores_existing_files_or_removes_new_files(self):
        for existing in (False, True):
            if existing:
                self.begin()
            before = self.saved()
            with self.subTest(existing=existing), self.assertRaisesRegex(OSError, 'runtime save'):
                with self.replan():
                    self.assertEqual(self.saved()[1]['routeText'], self.new)
                    raise OSError('runtime save')
            self.assertEqual(self.saved(), before)

    def test_handoff_write_failure_rolls_back_selected_opening(self):
        self.begin()
        before = self.saved()
        write = handoff._write_json

        def fail_state(path, data):
            if path == self.state:
                raise OSError('handoff save')
            write(path, data)

        with patch.object(handoff, '_write_json', side_effect=fail_state):
            with self.assertRaisesRegex(OSError, 'handoff save'), self.replan():
                self.fail('write failure was ignored')
        self.assertEqual(self.saved(), before)
