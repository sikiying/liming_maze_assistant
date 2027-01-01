"""Replay a resumed Boss editor, an animated pinned end, and guarded recovery."""
import unittest
from unittest.mock import patch

import liming_maze_assistant as main
from tests import test_first_sort_41 as first
from tests import test_api_unknown_motion_recovery as motion
from tests import test_stall_recovery_502 as stalls


class ResumedBossSortTests(unittest.TestCase):
    def setUp(self):
        h = self.h = first.FirstTeamSortTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        h.progress.update(area=5, column=8, row=1, blockId=50801, statusType=6, questId=770531601)
        h.quest.update(kind='boss', quest_id=770531601, statusType=6)
        h.app._first_sort_done = (first.DEVICE, 'offline', 'cn-bilibili', 42)
        self.tab = 2
        self.enterContext(patch.object(main.App, '_detect_boss_active_team', side_effect=lambda _: self.tab))
        self.entry = self.enterContext(patch.object(main, 'boss_sort_entry', return_value=True))
        self.enterContext(patch.object(main, 'boss_formation_descending', side_effect=lambda _: h.applied))
        tick = h.tick
        h.tick = lambda **fields: tick(boss_active_team_confirmed=2, **fields)

    def test_level_sort_is_corrected_once_with_boss_coordinates(self):
        h = self.h
        h.expect_tap((655, 135))
        h.editor = False
        h.options = dict(descending=True, formation=False, confirm=True)
        h.expect_tap(first.FORMATION)
        h.finish()
        h.applied = False
        for _ in range(4):
            h.tick()
        self.assertEqual(h.taps, [(655, 135), first.FORMATION, first.CONFIRM])

    def test_already_sorted_or_untrusted_editor_is_not_clicked(self):
        h = self.h
        h.applied = True
        self.assertFalse(h.tick()[0])
        h.applied = False
        self.tab = 3
        for _ in range(3):
            h.tick()
        self.tab = 2
        for _ in range(3):
            h.tick(team_api_run_token='other')
        self.entry.return_value = False
        for _ in range(3):
            h.tick()
        self.entry.return_value = True
        h.roster['complete'] = False
        for _ in range(3):
            h.tick()
        self.assertEqual(h.taps, [])

    def test_unknown_dialog_and_changed_quest_are_never_confirmed(self):
        h = self.h
        h.editor = False
        h.options = dict(descending=True, formation=True, confirm=True)
        for _ in range(3):
            h.tick()
        h.editor = True
        h.expect_tap((655, 135))
        h.editor = False
        h.progress['questId'] += 1
        for _ in range(3):
            h.tick()
        self.assertEqual(h.taps, [(655, 135)])


class EndOfRailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        motion.base.ApiFormationTests.setUpClass()

    def test_unconfirmed_animated_end_is_never_credited_and_only_relocated_once(self):
        replay = motion.UnknownBossRecoveryReplay(self, missing_visible=False)
        original = replay.metrics
        def metrics():
            m = original()
            if replay.offset == replay.max_offset:
                m.update(at_bottom=True, ratio=1., thumb_y=251, thumb_bottom=316)
            return m
        replay.metrics = metrics
        with patch.object(main.App, '_auto_team_api_scroll_unchanged', return_value=False):
            for _ in range(160):
                replay.tick()
                if replay.app._auto_team_selection_halted:
                    break
        app = replay.app
        self.assertTrue(app._auto_team_selection_halted)
        self.assertEqual(app._team_search_halt, app._auto_team_selection_halt_reason)
        self.assertEqual(app._auto_team_api_row_relocations, 1)
        last = [g for g in replay.gestures if g['before'] == replay.max_offset and not g['toward_top']]
        self.assertGreater(len(last), 0)
        self.assertLessEqual(len(last), 4)
        self.assertEqual(app._auto_team_committed_names, replay.initial_selected)


class HaltRecoveryTests(unittest.TestCase):
    def setUp(self):
        h = self.h = stalls.TeamStallRecoveryTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        h.app._auto_team_selection_halted = True
        h.app._team_search_halt = h.app._auto_team_selection_halt_reason = '列表定位失败'

    def test_search_halt_uses_one_recovery_after_stable_wait(self):
        h = self.h
        h.observe(100)
        h.observe(111.99)
        h.observe(112, reused=True)
        h.observe(113, auto_state_confirmed=False)
        h.restart.assert_not_called()
        h.observe(114)
        h.restart.assert_called_once()
        self.assertIn('列表定位失败', h.restart.call_args.args[-1])
        h.observe(126)
        h.observe(138)
        h.restart.assert_called_once()

    def test_safety_halt_and_disabled_automation_are_left_alone(self):
        h = self.h
        h.app._auto_team_selection_halt_reason = '成员身份冲突'
        for t in range(100, 210, 10):
            h.observe(t)
        h.app._auto_team_selection_halt_reason = h.app._team_search_halt
        h.app.cfg.data['monitor']['auto_team_operation'] = False
        for t in range(210, 330, 10):
            h.observe(t)
        h.restart.assert_not_called()

    def test_capture_race_cannot_restart_a_different_halt(self):
        h = self.h
        h.record.side_effect = lambda *_: setattr(h.app, '_auto_team_selection_halt_reason', '其他保护')
        h.observe(100)
        h.observe(112)
        h.restart.assert_not_called()
