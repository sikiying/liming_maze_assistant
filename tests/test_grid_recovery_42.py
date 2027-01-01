"""Replay failed seeks using controlled cards, real tab checks and mock input."""
import unittest

from liming_maze_assistant import App, normalize_name
from tests import test_boss_team_tabs as tabs
from tests import test_team_grid_recovery as previous
from tests import test_team_preposition_39 as editor


class LandingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        previous.BossGridRecoveryTests.setUpClass()

    def setUp(self):
        self.case = previous.BossGridRecoveryTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.app, self.h = self.case.app, self.case.h
        self.drag, self.tap = self.case.drag, self.app._auto_tap_base

    def attempt(self, kind='boss', tab=1, *, no_grid=False):
        self.case.use_team(tab, 4)
        self.h.kind = kind
        self.app._auto_team_multi_boss_mode = self.app._auto_team_boss_layout = kind == 'boss'
        if kind != 'boss':
            self.h.parties = self.h.parties[:1]
        self.groups = self.case.groups[:len(self.h.parties)]
        self.context = (*self.case.context[:4], self.groups, tab)
        self.h.engine._team_grid_disabled = None
        self.target = self.case.targets[-1]
        self.drag.reset_mock()
        self.tap.reset_mock()
        self.capture(row=4)
        self.assertIn('按预排定位第6行', self.capture(row=4))
        if no_grid:
            action = self.capture()
        else:
            self.assertIn('等待本屏行列复核', self.capture(row=6))
            self.app._team_stability_generation += 1
            action = self.capture(row=6)
        self.assertIn('预排转常规', action)
        self.assertEqual(self.h.engine._team_grid_disabled, self.context)
        self.assertEqual(self.drag.call_count, 1)
        self.tap.assert_not_called()

    def capture(self, *, row=None, x=737, frame=None, reused=False, clipped=False, bad_slot=False,
                duplicate=False, serial='offline', confirmed=True, full_scan=False):
        self.h.clock += .25
        tab = self.case.tab
        if frame is None:
            frame = tabs.BossTeamTabTests.frame(tab if self.h.kind == 'boss' else 0)
        ratio = .7 if row == 4 else .93
        self.case.metrics.return_value = dict(detected=True, ratio=ratio, at_top=False, at_bottom=False,
                                               thumb_y=164+round(100*ratio))
        result = self.h.engine.analyze_api_team_setup(frame, include_visible=full_scan)
        slots = [dict(slot=i, center=[cx,396], name=n, score=.95, gap=.01 if bad_slot else .10)
                 for i, (n,cx) in enumerate(zip(self.case.selected, (82,177,271,366,461)), 1)]
        points = {} if row or x is None else {self.target: (x,233)}
        cards = [dict(name=n, center=p) for n,p in points.items()]
        if duplicate:
            cards.append(dict(name=self.target, center=(95,233)))
        result.update(team_frame_stable=True, reused=reused, team_selected_names=self.case.selected,
                      team_selected_observations=slots, team_selected_slot_count=len(slots),
                      team_selected_occupied_slots=[s['slot'] for s in slots])
        if not full_scan:
            result.update(team_api_visible_rows=[dict(top=192, bottom=274, count=8, complete=not clipped)],
                          team_visible_targets=cards)
        else:
            self.assertIsNone(result['team_grid'])
        if self.h.kind == 'boss':
            result.update(team_multi_boss_team=tab, boss_active_team_confirmed=tab if confirmed else 0)
        if row:
            result['team_grid'] = dict(context=self.context, order='编组顺序', pool=self.case.pool,
                targets=self.case.targets, tab=tab, checked=3, available=8,
                anchors=(('left', row, 1), ('right', row, 8)), points=points, rows=((row, 233),),
                positions={n: ((6, i),) for i, n in enumerate(self.case.targets, 1)})
        App._observe_team_api_view(self.app, serial, frame, result)
        _, message = App._auto_team_api_selection_step(self.app, serial, frame, result, self.case.targets, True)
        return message or result['operation']

    def test_last_member_at_93_percent_after_unconfirmed_sixth_row(self):
        for tab in (1, 2, 3):
            with self.subTest(tab=tab):
                self.attempt(tab=tab)
                self.assertIn('复核预排落点', self.capture(x=735))
                self.tap.assert_not_called()
                self.app._team_stability_generation += 1  # loading pulse between stable views
                self.assertIn('同屏1个', self.capture())
                self.assertEqual(self.tap.call_args.args[2:4], (737,233))
                self.assertEqual(self.app._auto_team_api_pending_names, (self.target,))
                self.assertEqual(self.app._auto_team_confirmed_slot_count, 4)
                self.assertEqual(self.drag.call_count, 1)
                self.assertFalse(self.app._auto_team_api_coverage.status()['coverage_complete'])
                self.case.selected = self.case.targets
                self.assertIn('5/5', self.capture(x=None))

    def test_normal_and_ex_after_empty_first_landing(self):
        for kind in ('normal', 'ex'):
            with self.subTest(kind=kind):
                self.attempt(kind=kind, no_grid=True)
                self.capture(x=None)
                self.capture()
                self.tap.assert_not_called()
                self.assertIn('同屏1个', self.capture())
                self.assertEqual(self.drag.call_count, 1)

    def test_real_boss_full_scan_supplies_both_actual_tap_points(self):
        self.h.parties[1] = self.h.names(editor.LOW[:5])
        self.case.groups = tuple(tuple(map(normalize_name, group)) for group in self.h.parties)
        self.app._auto_team_multi_boss_targets = self.case.groups
        self.attempt(tab=2)
        frame = self.h.frames['boss_team2_selected.png']
        self.capture(frame=frame.copy(), full_scan=True)
        self.tap.assert_not_called()
        self.assertIn('同屏1个', self.capture(frame=frame.copy(), full_scan=True))
        self.assertEqual(self.h.engine.detect_roles_on_fixed_grid.call_count, 2)
        self.assertEqual(self.tap.call_args.args[2:4], (462, 199))
        self.assertEqual(self.drag.call_count, 1)

    def test_reject_cross_tab_replay_pause_and_new_device(self):
        for reason in ('tab', 'unconfirmed', 'pending', 'pause', 'device', 'decision', 'reused', 'reset'):
            with self.subTest(reason=reason):
                self.app._auto_team_multi_boss_pending_team = 0
                self.attempt()
                self.capture()
                opts = {}
                if reason == 'tab':
                    opts['frame'] = tabs.BossTeamTabTests.frame(2)
                if reason == 'unconfirmed':
                    opts['confirmed'] = False
                if reason == 'pending':
                    self.app._auto_team_multi_boss_pending_team = 2
                if reason == 'pause':
                    self.app._recognition_pause_generation = 2
                if reason == 'device':
                    opts['serial'] = 'different'
                if reason == 'decision':
                    self.app._team_decision_generation = 4
                if reason == 'reused':
                    opts['reused'] = True
                if reason == 'reset':
                    self.app._reset_team_frame_stability()
                self.capture(**opts)
                self.tap.assert_not_called()
                self.assertIsNone(self.app._team_grid_landing)

    def test_bad_evidence_never_taps_and_falls_back_to_bounded_return(self):
        for reason in ('absent', 'duplicate', 'bad_slot', 'clipped', 'same_frame', 'jitter', 'old'):
            with self.subTest(reason=reason):
                self.attempt(no_grid=True)
                frame = tabs.BossTeamTabTests.frame(1)
                for i in range(3):
                    opts = {}
                    if reason in ('duplicate','bad_slot','clipped'):
                        opts[reason] = True
                    if reason == 'absent':
                        opts['x'] = None
                    if reason == 'same_frame':
                        opts['frame'] = frame
                    if reason == 'jitter':
                        opts['x'] = 737 if i % 2 else 729
                    if reason == 'old':
                        self.h.clock += 3
                    self.capture(**opts)
                    if self.drag.call_count > 1:
                        break
                self.tap.assert_not_called()
                self.assertIsNone(self.app._team_grid_landing)
                self.assertTrue(self.drag.call_args.kwargs['toward_top'])
                self.assertEqual(self.app._auto_team_api_coverage.status()['accepted_drags'], 2)
                self.assertEqual(self.app._auto_team_committed_names, set(self.case.selected))
                self.assertTrue(self.app._team_grid_regular_only)
