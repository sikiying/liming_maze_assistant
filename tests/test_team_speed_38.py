"""Offline multi-party editor. No saved portrait coordinates or physical input."""
import unittest
from types import MethodType
from unittest.mock import patch

from liming_maze_assistant import App
from tests import test_api_team_roster as harness
from tests import test_boss_team_tabs as tabs


class TeamSpeed38Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.ApiFormationTests.setUpClass()

    def setUp(self):
        h = self.h = harness.ApiFormationTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.app, self.engine = h.app, h.engine
        h.ready_to_pick()
        h.cfg.data['monitor']['fast_verified_actions'] = True
        h.roles.extend(dict(h.roles[-1], name=f'角色{i}', db_unit_id=100001+100*i,
                            weight=100-i*10) for i in range(6, 32))
        self.engine.current_api_team_roster['ownedUnits'] = [
            dict(unitId=r['db_unit_id'], unitType=1) for r in h.roles]
        self.names = [r['name'] for r in h.roles]
        self.groups = [self.names[i:i+5] for i in (0, 5, 10)]
        self.engine.current_api_battle_quest['kind'] = 'boss'
        self.engine.route_current_target.return_value = {'type': 'boss'}
        self.app._auto_team_boss_layout = self.app._auto_team_multi_boss_mode = True
        self.app._auto_team_multi_boss_active_team = 1
        self.app._auto_team_multi_boss_pending_team = 2
        self.app._auto_team_multi_boss_targets = self.groups
        self.app._auto_team_is_boss_room = lambda *_: True
        self.app._auto_team_is_multi_boss_room = lambda *_: True
        self.app._boss_team_tab_observation = App._boss_team_tab_observation
        self.app._detect_boss_active_team = App._detect_boss_active_team
        for method in ('_confirmed_boss_active_team', '_boss_team_tab_point', '_auto_multi_boss_finish_formation'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.h.scroll_metrics.update(at_top=False, ratio=.8)
        self.h.visible = self.groups[1]
        self.now = 100.
        self.enterContext(patch('liming_maze_assistant.time.sleep'))
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.now))

    def capture(self, team=2, *, frame=None, dx=0, complete=True, overlap=False, act=True):
        self.now += .25
        self.h.frame = frame if frame is not None else tabs.BossTeamTabTests.frame(team)
        result = self.h.result()
        if team:
            result['team_decision_parties'] = self.groups
            result['team_api_visible_rows'] = [dict(top=164, bottom=246, count=8, complete=complete)]
            for i, item in enumerate(result['team_visible_targets']):
                item['center'] = [95 + dx + (0 if overlap else 91*i), 205]
            for item, x in zip(result['team_selected_observations'], (82, 177, 271, 366, 461)):
                item.update(center=[x, 396], gap=.10)
        App._observe_team_api_view(self.app, 'mock-device', self.h.frame, result)
        App._apply_boss_team_tab_guard(self.app, self.h.frame, result)
        action = App._auto_control(self.app, 'mock-device', self.h.frame, result) if act else None
        return action, result

    def test_both_switches_pick_from_new_tab_without_a_single_scroll(self):
        for team in (2, 3):
            self.h.selected = []
            self.h.visible = self.groups[team-1]
            self.assertEqual(self.app._auto_team_multi_boss_pending_team, team)
            self.capture(team)
            action, result = self.capture(team, dx=4)
            self.assertTrue(result.get('team_api_boss_verified'), result['operation'])
            self.assertNotIn('team_api_verified_slots', result)
            self.assertIn('同屏5个', action)
            self.assertEqual(list(self.app._auto_team_api_pending_names), self.groups[team-1])
            self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (463, 205))
            self.h.selected = self.h.visible.copy()
            self.capture(team)  # Input invalidated the previous tab confirmation.
            self.capture(team)
            self.assertEqual(self.app._auto_team_confirmed_slot_count, 5)
            self.capture(team)
        self.app._auto_team_api_scroll_page.assert_not_called()
        self.app._start_team_preclear_burst.assert_not_called()

    def test_pick_two_then_three_on_way_up_without_returning_down(self):
        self.h.visible = self.groups[1][:2]
        self.capture()
        self.assertIn('同屏2个', self.capture()[0])
        self.assertEqual(self.app._auto_team_confirmed_slot_count, 0)
        self.h.selected = self.h.visible.copy()
        self.capture()
        self.capture()
        self.capture()
        drag = self.app._auto_team_api_scroll_page
        self.assertTrue(drag.call_args.kwargs['toward_top'])
        self.assertEqual(drag.call_args.kwargs['distance'], 96)
        self.h.visible = self.groups[1][2:]
        self.capture()
        action, result = self.capture()
        self.assertIn('同屏3个', action)
        self.assertFalse(result['team_api_coverage_complete'])
        self.assertFalse(self.app._auto_team_api_top_done)
        self.h.selected = self.groups[1].copy()
        self.capture()
        self.capture()
        self.assertEqual(self.app._auto_team_committed_names, set(self.groups[1]))
        self.assertEqual(drag.call_count, 1)

    def test_wrong_tab_old_frame_and_pause_cannot_supply_second_vote(self):
        frame = tabs.BossTeamTabTests.frame(2)
        self.capture(frame=frame, act=False)
        self.assertFalse(self.capture(frame=frame, act=False)[1].get('team_api_boss_verified'))
        self.app._recognition_pause_generation = 42
        self.assertFalse(self.capture(act=False)[1].get('team_api_boss_verified'))
        self.assertNotIn('team_api_boss_candidate', self.capture(3, act=False)[1])
        self.assertFalse(self.capture()[1].get('team_api_boss_verified'))
        self.app._auto_tap_base.assert_not_called()

    def test_unreliable_evidence_reverts_to_top_without_tapping(self):
        for case in ('overlap', 'clipped', 'disabled', 'forced', 'incomplete_clear', 'duplicate'):
            with self.subTest(case=case):
                self.h.cfg.data['monitor']['fast_verified_actions'] = case != 'disabled'
                self.app._auto_team_force_reteam = case == 'forced'
                self.app._auto_team_boss_preclear_all_completed = case != 'incomplete_clear'
                self.h.visible = self.groups[1] + (self.groups[1][:1] if case == 'duplicate' else [])
                opts = dict(overlap=case == 'overlap', complete=case != 'clipped')
                self.capture(act=False, **opts)
                _, result = self.capture(**opts)
                self.assertNotIn('team_api_boss_candidate', result)
                self.app._auto_tap_base.assert_not_called()
                self.assertEqual(self.app._auto_team_api_scroll_page.call_args.kwargs['distance'], 132)
                self.app._auto_team_api_top_attempts = 0

    def test_normal_and_ex_can_pick_a_verified_subset_after_clear(self):
        self.app._auto_team_boss_layout = self.app._auto_team_multi_boss_mode = False
        self.app._auto_team_multi_boss_pending_team = 0
        self.app._auto_team_is_boss_room = lambda *_: False
        self.app._auto_team_is_multi_boss_room = lambda *_: False
        self.h.visible = self.names[:2]
        for kind in ('normal', 'ex'):
            with self.subTest(kind=kind):
                self.engine.current_api_battle_quest['kind'] = kind
                self.engine.route_current_target.return_value = {'type': kind}
                self.app._auto_team_api_selection_started = False
                self.app._auto_team_pending_name = ''
                self.capture(0, act=False)
                action, result = self.capture(0)
                self.assertTrue(result.get('team_api_verified_view'))
                self.assertIn('同屏2个', action)
                self.app._auto_team_api_scroll_page.assert_not_called()
