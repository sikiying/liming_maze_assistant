"""Offline replay of the roster scroll and the first verified taps after landing."""
from types import MethodType
import unittest
from unittest.mock import call, patch

from liming_maze_assistant import App
from team_grid_view import prepare_grid
from tests import test_api_team_roster as roster
from tests import test_api_team_gesture_list_model as gestures
from tests.test_team_preposition_39 import TOP, LOW


class TeamGestureSpeedTests(unittest.TestCase):
    def setUp(self):
        self.app, self.model, self.frame = gestures.ApiGestureDistanceTests().app()
        self.app._auto_team_preclear_done = self.app._auto_team_session_active = True
        self.monitor = self.app.cfg.data['monitor']
        self.app._auto_team_api_click_attempts = {}
        self.clock = 100.
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.clock))
        self.sleep = self.enterContext(patch('liming_maze_assistant.time.sleep'))
        self.page = dict(state='team_setup')

    def scroll(self, distance=80, **kwargs):
        return self.app._auto_team_api_scroll_page('mock-device', self.frame, boss_mode=True,
                                                   distance=distance, **kwargs)

    def observed(self):
        return App._team_after_input(self.app, 'mock-device', self.page, interval_ms=250)

    def test_distance_controls_duration_and_preserves_endpoints_and_slow_recovery(self):
        for distance, expected in [(30, 240), (80, 280), (128, 448), (136, 476)]:
            self.assertTrue(self.scroll(distance))
            event = self.model.events[-1]
            self.assertEqual(event['finger_base_distance'], distance)
            self.assertEqual(event['duration'], expected)
        self.assertTrue(self.scroll(recovery=True))
        self.assertIsNone(self.observed())
        self.assertEqual(self.model.events[-1]['duration'], 520)
        self.monitor['fast_verified_actions'] = False
        self.assertTrue(self.scroll(30))
        self.assertEqual(self.model.events[-1]['duration'], 520)
        self.assertIsNone(self.observed())

    def test_only_accepted_input_begins_short_capture_window(self):
        self.app._recognition_paused = True
        self.assertFalse(self.scroll())
        self.assertIsNone(self.observed())
        self.app._recognition_paused = False
        self.assertTrue(self.scroll())
        self.assertEqual(self.observed(), 'swipe')
        self.clock += 1.7
        self.assertIsNone(self.observed())

    def test_capture_is_cancelled_by_pause_change_settings_and_departure(self):
        for field, value in [('_recognition_pause_generation', 7), ('_active_serial', 'other'),
                             ('_team_decision_generation', 9), ('_auto_battle_running_lock', True),
                             ('_auto_team_preclear_done', False), ('_auto_last_action_at', 102.)]:
            with self.subTest(field=field):
                self.scroll()
                with patch.object(self.app, field, value, create=True):
                    self.assertIsNone(self.observed())
                self.assertIsNone(self.observed())
        self.scroll()
        self.assertIsNone(App._team_after_input(self.app, 'mock-device', self.page, interval_ms=500))
        self.scroll()
        self.page['state'] = 'shop'
        self.assertIsNone(self.observed())

    def test_batch_uses_short_spacing_only_for_new_picks_and_records_real_elapsed_time(self):
        def tap(*args):
            self.app._auto_last_action_at = self.clock
            return True
        self.app._auto_tap_base = tap
        self.scroll()
        self.clock += .51
        names = ['first', 'second', 'third']
        def choose():
            return App._auto_team_api_tap_batch(self.app, 'mock-device', self.frame,
                                                [(n, (95 + i * 92, 128)) for i, n in enumerate(names)])
        self.assertEqual(choose(), tuple(names))
        self.assertEqual(self.sleep.call_args_list, [call(.085), call(.085)])
        self.assertEqual(self.observed(), 'batch')
        self.app.log.assert_any_call('接口编队：滑动结束至首个选人点击完成 510ms')
        self.sleep.reset_mock()
        choose()
        self.assertEqual(self.sleep.call_args_list, [call(.16), call(.16)])
        self.app._auto_team_api_click_attempts.clear()
        self.monitor['fast_verified_actions'] = False
        self.sleep.reset_mock()
        choose()
        self.assertEqual(self.sleep.call_args_list, [call(.16), call(.16)])

    def test_pause_and_resume_during_swipe_does_not_arm_a_new_session(self):
        def after_dispatch(*args):
            self.app._recognition_pause_generation = 2
        self.app.adb.swipe.side_effect = after_dispatch
        self.assertTrue(self.scroll())
        self.assertIsNone(self.observed())

    def test_rejected_role_not_committed_or_counted(self):
        self.app._auto_tap_base = lambda *_: False
        self.assertEqual(App._auto_team_api_tap_batch(self.app, 'mock-device', self.frame,
                                                      [('first', (95, 128))]), ())
        self.assertEqual(self.app._auto_team_api_click_attempts, {})
        self.assertIsNone(self.observed())


class TeamLandingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        roster.ApiFormationTests.setUpClass()

    def setUp(self):
        h = self.h = roster.ApiFormationTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        h.ready_to_pick()
        self.a = a = h.app
        self.clock = 100.
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.clock))
        self.enterContext(patch('liming_maze_assistant.time.sleep'))
        a.cfg.data['monitor'].update(fast_verified_actions=True, team_static_frames_before_recognition=2,
            auto_action_wait_seconds=.2, auto_state_confirm_frames=4, auto_global_static_frames_before_action=4)
        self.serial = a._active_serial = 'mock-device'
        self.targets = tuple(r['name'] for r in h.roles[:5])
        self.grid_pool = prepare_grid(dict(complete=True,
            ownedUnits=[dict(unitId=i, unitType=1) for i in TOP+LOW]))[0]
        state = h.engine.current_api_team_roster
        state['ownedUnits'] = [dict(unitId=i, unitType=t) for i, t in self.grid_pool]
        self.context = ('test-run', (54826, 33, 777), 777, self.grid_pool, (self.targets,), 1)
        a._auto_team_api_coverage = object()
        a._auto_team_api_selection_started = True
        a._auto_team_api_selection_targets = self.targets
        a._auto_team_api_run_token = 'test-run'
        a._auto_team_api_click_attempts = {}
        a._auto_team_target_signature = self.targets
        a._team_grid_logged = True
        a._auto_team_confirmed_slot_count = 0
        a._auto_ready = MethodType(App._auto_ready, a)
        a._auto_last_action_at = self.clock
        a._team_grid_last_drag = dict(context=self.context, members=frozenset(), serial=self.serial,
            tracker=a._auto_team_api_coverage, source='native', kind='normal')
        App._arm_team_input(a, App._team_input_scope(a, self.serial), 'swipe')
        a._reset_team_frame_stability()
        a._reset_auto_action_guard()

    def tick(self):
        self.clock += .125
        f = self.h.frame.copy()
        stable, diff, count = self.a._team_frame_stability(f)
        result = dict(state='team_setup', state_score=.99, team_frame_stable=stable,
                      team_motion_diff=diff, team_static_frame_count=count)
        if stable:
            p = {self.targets[0]: (95, 147)}
            result.update(team_api_roster=True, team_api_roster_complete=True, team_api_run_token='test-run',
                team_api_battle_key=self.context[1], team_api_quest_id=777, team_decision_source='native',
                team_api_quest_kind='normal', team_selected_names=[], team_selected_observations=[],
                team_selected_occupied_slots=[], team_selected_slot_count=0, team_target_names=list(self.targets),
                team_visible_targets=[dict(name=self.targets[0], center=(95, 147))],
                team_grid=dict(order='编组顺序', targets=self.targets, context=self.context, pool=self.grid_pool,
                    anchors=(('left', 3, 1), ('right', 3, 8)), rows=((3, 147),), points=p, tab=1,
                    positions={n: ((3, i),) for i, n in enumerate(self.targets, 1)}))
            App._observe_team_grid(self.a, self.serial, f, result)
        self.a._apply_auto_action_guard(f, result)
        self.a._apply_auto_click_retry_guard(f, result)
        return f, result

    def confirmed(self):
        for _ in range(3):
            f, r = self.tick()
            self.assertFalse(App._verified_pick_after_scroll(self.a, self.serial, f, r))
        f, r = self.tick()
        self.assertFalse(r['auto_page_stable'])
        self.assertEqual(r['auto_guard_static_count'], 3)
        self.assertTrue(r['team_grid']['confirmed'])
        self.assertTrue(App._verified_pick_after_scroll(self.a, self.serial, f, r))
        return f, r

    def test_preordered_pick_after_two_matching_positions_before_global_wait(self):
        f, r = self.confirmed()
        a = self.a
        # Exercise the whole control gate with the same coverage identity.
        a.engine.team_seen_roles = {n: object() for n in self.targets}
        a.engine.team_scan_completed = True
        a._auto_team_page11_scan_done = True
        coverage = (a._auto_team_api_coverage, {}, {}, {}, False)
        with patch.object(App, '_auto_team_api_observe_coverage', return_value=coverage):
            message = App._auto_control(a, self.serial, f, r)
        self.assertIn('同屏1个', message)
        a._auto_tap_base.assert_called_once()
        self.assertEqual(a._auto_tap_base.call_args.args[2:4], (95, 147))
        self.assertEqual(a._auto_team_api_pending_names, self.targets[:1])
        self.assertEqual(a._auto_team_confirmed_slot_count, 0)
        a._find_special_equipment_button.assert_not_called()
        a._find_team_start_battle_button.assert_not_called()

    def test_cooldown_and_retry_gate_never_relaxed(self):
        f, r = self.confirmed()
        for key in ('auto_wait_ready', 'auto_click_retry_ready', 'auto_state_confirmed', 'team_frame_stable'):
            self.assertFalse(App._verified_pick_after_scroll(self.a, self.serial, f, dict(r, **{key: False})))
        self.a.cfg.data['monitor']['auto_action_wait_seconds'] = 1.
        self.a._apply_auto_action_guard(f, r)
        self.assertFalse(r['auto_wait_ready'])
        self.assertFalse(App._verified_pick_after_scroll(self.a, self.serial, f, r))
        self.a._auto_tap_base.assert_not_called()

    def test_unconfirmed_slots_or_stale_evidence_cannot_authorize_pick(self):
        f, r = self.confirmed()
        for extra in [dict(team_selected_slot_count=1), dict(team_selected_names=['other']),
                      dict(team_decision_source='other'), dict(team_grid=dict(r['team_grid'], confirmed=False)),
                      dict(team_grid=dict(r['team_grid'], points={})), dict(team_grid=dict(r['team_grid'], positions={})),
                      dict(team_grid=dict(r['team_grid'], order='等级'))]:
            self.assertFalse(App._verified_pick_after_scroll(self.a, self.serial, f, dict(r, **extra)))
        self.assertFalse(App._verified_pick_after_scroll(self.a, self.serial, f.copy(), r))
        self.a._recognition_pause_generation = 1
        self.assertFalse(App._verified_pick_after_scroll(self.a, self.serial, f, r))
        self.a._auto_tap_base.assert_not_called()

    def test_boss_tab_must_have_been_confirmed_for_this_party(self):
        f, r = self.confirmed()
        a = self.a
        a._team_grid_last_drag['kind'] = r['team_api_quest_kind'] = 'boss'
        a._auto_team_multi_boss_mode = True
        a._auto_team_multi_boss_active_team = 1
        r['boss_active_team_confirmed'] = 2
        self.assertFalse(App._verified_pick_after_scroll(a, self.serial, f, r))
        r['boss_active_team_confirmed'] = 1
        a._auto_team_boss_preclear_all_completed = False
        self.assertFalse(App._verified_pick_after_scroll(a, self.serial, f, r))
        a._auto_team_boss_preclear_all_completed = True
        a._auto_team_multi_boss_pending_team = 2
        self.assertFalse(App._verified_pick_after_scroll(a, self.serial, f, r))
        a._auto_tap_base.assert_not_called()
