"""First regular fight sort setup. No Tk window, model launch or actual input."""
from threading import Event, RLock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

import liming_maze_assistant as assistant
from liming_maze_assistant import App, DecisionEngine


DEVICE = 'offline-first-sort'
# Normal quest observed on both move and resume at first-floor block 10202.
QUEST = 770110301
OPEN, DESC, FORMATION, CONFIRM = (658, 76), (67, 113), (644, 352), (514, 416)


class FirstTeamSortTests(unittest.TestCase):
    def setUp(self):
        self.clock = 100.
        self.frame = np.full((469, 833, 3), 127, dtype=np.uint8)
        self.enterContext(patch.object(assistant, 'time', SimpleNamespace(
            monotonic=lambda: self.clock, time=lambda: 1_800_000_000 + self.clock)))
        self.entry = self.enterContext(patch.object(assistant, 'team_sort_entry',
                                                    side_effect=lambda img: self.editor))
        self.dialog = self.enterContext(patch.object(assistant, 'team_sort_dialog',
                                                     side_effect=lambda img: self.options))
        self.descending = self.enterContext(patch.object(assistant, 'team_formation_descending',
                                                        side_effect=lambda img: self.applied))
        self.reset()

    def reset(self):
        self.app = app = App.__new__(App)
        # getattr on an uninitialized Tk object otherwise recurses into self.tk.
        app.tk = None
        app.cfg = SimpleNamespace(device_serial=DEVICE, data={
            'monitor': dict(auto_team_operation=True, fast_verified_actions=True,
                            auto_no_change_retry_seconds=1., team_decision_source='native'),
            'autopcr': dict(account_alias='offline', native_server_id='cn-bilibili')})
        app.stop_event = Event()
        app._active_serial = DEVICE
        app._recognition_paused = False
        app._recognition_pause_generation = 0
        app._team_decision_generation = 0
        app._auto_input_lock = RLock()
        app._auto_ready = Mock(return_value=True)
        app._auto_tap_base = Mock(return_value=True)
        app.adb = Mock(spec=[])
        app.log = Mock()
        app._queue_log_line = Mock()
        app._queue_operation_status = Mock()
        app._monitor_liming_main_seen = True
        app._autopcr_recovery_phase = 'none'
        self.engine = eng = app.engine = DecisionEngine.__new__(DecisionEngine)
        eng.cfg = app.cfg
        eng._api_roster_owner_scope = (DEVICE, 'offline', 'fixture/progress.json', 'cn-bilibili')
        eng.special_equipment_done = eng.special_equipment_flow_active = False
        eng._battle_end_dialog_safety = Mock(return_value={})
        eng.detect_shop_purchase_confirm = Mock(return_value={})
        eng._shop_page_visual_dual_anchor = Mock(return_value=(False, 0., 0., ''))
        eng.route_current_target = Mock(return_value={'type': '普通怪物', 'step': 2})
        eng.reset_team_visible_confirmation = Mock()
        self.new_run(42)

    def new_run(self, enter, row=1):
        eng = self.engine
        now = assistant.time.time()
        token = f'run-{enter}'
        self.progress = eng.current_api_progress_context = dict(
            area=1, column=2, row=row, enterId=enter, blockId=10200 + row,
            statusType=5, questId=QUEST, observedAt=now, maxAgeSeconds=120)
        self.quest = eng.current_api_battle_quest = dict(
            kind='normal', quest_id=QUEST, statusType=5, observedAt=now, maxAgeSeconds=120)
        self.roster = eng.current_api_team_roster = dict(
            complete=True, runToken=token, enterId=enter, observedAt=now,
            ownedUnits=[dict(unitId=uid, unitType=1) for uid in (100101, 100201, 100301)])
        eng._api_roster_lease = dict(scope=eng._api_roster_owner_scope, run_token=token, enter_id=enter)
        self.editor = True
        self.applied = False
        self.options = None

    @property
    def taps(self):
        return [call.args[2:4] for call in self.app._auto_tap_base.call_args_list]

    def tick(self, frame=None, **fields):
        self.clock += .5
        result = dict(state='team_setup' if self.editor else 'team_sort_dialog',
                      team_frame_stable=True, reused=False, auto_page_stable=True,
                      auto_wait_ready=True, auto_state_confirmed=True, auto_click_retry_ready=True,
                      team_api_roster=True, team_api_roster_complete=True,
                      team_api_quest_kind=self.quest['kind'], team_api_quest_id=self.quest['quest_id'],
                      team_api_run_token=self.roster['runToken'],
                      team_api_battle_key=tuple(self.progress[k] for k in ('enterId', 'blockId', 'questId')))
        result.update(fields)
        image = self.frame.copy() if frame is None else frame
        return self.app._first_team_sort(DEVICE, image, result)

    def expect_tap(self, point):
        before = self.taps
        handled, _ = self.tick()
        self.assertTrue(handled)
        self.assertEqual(self.taps, before, 'one new frame is insufficient')
        for _ in range(5):
            handled, action = self.tick()
            if self.taps != before:
                self.assertTrue(handled)
                self.assertIsInstance(action, str)
                break
        self.assertEqual(self.taps, before + [point])

    def open_dialog(self, descending=True, formation=False, confirm=True):
        self.expect_tap(OPEN)
        self.editor = False
        self.options = dict(descending=descending, formation=formation, confirm=confirm)

    def finish(self):
        self.options['formation'] = True
        self.expect_tap(CONFIRM)
        self.editor = self.applied = True
        self.options = None
        for _ in range(6):
            if not self.tick()[0]:
                break
        self.assertFalse(self.tick()[0], 'normal formation must resume')

    def test_ascending_changes_direction_before_selecting_and_confirming(self):
        self.open_dialog(descending=False)
        self.expect_tap(DESC)
        self.options['descending'] = True
        self.expect_tap(FORMATION)
        self.finish()
        self.assertEqual(self.taps, [OPEN, DESC, FORMATION, CONFIRM])

    def test_already_checked_still_selects_formation_once_for_each_first_node_row(self):
        for row in (1, 2, 3):
            with self.subTest(row=row):
                self.reset()
                self.new_run(43, row)
                self.applied = True
                self.open_dialog(formation=True)
                self.expect_tap(FORMATION)
                self.finish()
                self.assertEqual(self.taps, [OPEN, FORMATION, CONFIRM])

    def test_same_enter_never_repeats_and_new_run_is_configured_again(self):
        self.open_dialog()
        self.expect_tap(FORMATION)
        self.finish()
        self.new_run(42)
        for _ in range(6):
            self.tick()
        self.assertEqual(self.taps, [OPEN, FORMATION, CONFIRM])
        self.new_run(62, row=2)
        self.open_dialog()
        self.expect_tap(FORMATION)
        self.finish()
        self.assertEqual(self.taps, [OPEN, FORMATION, CONFIRM] * 2)

    def test_wrong_floor_column_row_or_battle_never_opens(self):
        for change in (dict(area=2, blockId=20201), dict(column=3, blockId=10301),
                       dict(row=4, blockId=10204), dict(blockId=10202), dict(enterId=0),
                       dict(questId=770110401), dict(observedAt=0), dict(statusType=1, questId=None)):
            with self.subTest(change=change):
                self.reset()
                self.progress.update(change)
                for _ in range(4):
                    self.tick()
                self.assertEqual(self.taps, [])
        for kind in ('boss', 'ex'):
            self.reset()
            self.quest['kind'] = kind
            for _ in range(4):
                self.tick()
            self.assertEqual(self.taps, [])

    def test_wrong_run_or_paused_input_is_ineligible(self):
        for mode in ('roster', 'pause', 'disabled', 'device'):
            with self.subTest(mode=mode):
                self.reset()
                if mode == 'roster':
                    self.roster['enterId'] += 1
                elif mode == 'pause':
                    self.app._recognition_paused = True
                elif mode == 'disabled':
                    self.app.cfg.data['monitor']['auto_team_operation'] = False
                else:
                    self.app._active_serial = 'other'
                for _ in range(4):
                    self.tick()
                self.assertEqual(self.taps, [])

    def test_same_capture_cannot_authorize_open_or_selection(self):
        for _ in range(4):
            self.tick(frame=self.frame)
        self.assertEqual(self.taps, [])
        self.reset()
        self.open_dialog()
        for _ in range(4):
            self.tick(frame=self.frame)
        self.assertEqual(self.taps, [OPEN])

    def test_open_retry_budget_and_click_guard_apply_before_fallback(self):
        self.expect_tap(OPEN)
        for _ in range(5):
            self.tick(auto_click_retry_ready=False)
        self.assertEqual(self.taps, [OPEN])
        self.expect_tap(OPEN)
        for _ in range(6):
            handled, _ = self.tick()
        self.assertFalse(handled)
        self.assertEqual(self.taps, [OPEN, OPEN])

    def test_failed_selection_can_only_cancel_with_a_real_button_once(self):
        self.open_dialog()
        self.expect_tap(FORMATION)
        self.expect_tap(FORMATION)
        with patch.object(DecisionEngine, '_action_button_rect', return_value=None):
            for _ in range(5):
                self.tick()
        self.assertEqual(self.taps, [OPEN, FORMATION, FORMATION])
        with patch.object(DecisionEngine, '_action_button_rect', return_value=(235,399,412,436)):
            for _ in range(6):
                self.tick()
        self.assertEqual(self.taps, [OPEN, FORMATION, FORMATION, (322,416)])
        self.editor = True
        self.options = None
        for _ in range(4):
            handled, _ = self.tick()
        self.assertFalse(handled)
        self.assertEqual(len(self.taps), 4)

    def test_disabled_confirm_never_gets_a_blind_tap(self):
        self.open_dialog(formation=True)
        self.expect_tap(FORMATION)
        self.options['confirm'] = False
        with patch.object(DecisionEngine, '_action_button_rect', return_value=(235,399,412,436)):
            for _ in range(10):
                self.tick()
            self.assertEqual(self.taps, [OPEN, FORMATION])
            for _ in range(5):
                self.tick()
        self.assertEqual(self.taps, [OPEN, FORMATION, (322,416)])

    def test_unreadable_radio_needs_all_sort_labels_and_cancel_button_to_escape(self):
        self.open_dialog()
        self.options = None
        with patch.object(assistant, 'team_sort_labels', return_value=False) as labels, \
                patch.object(DecisionEngine, '_action_button_rect', return_value=(235,399,412,436)):
            for _ in range(15):
                self.tick()
            self.assertEqual(self.taps, [OPEN])
            labels.return_value = True
            self.expect_tap((322, 416))
        self.assertEqual(self.taps, [OPEN, (322,416)])

    def test_rejected_open_cannot_take_over_an_unrelated_dialog(self):
        self.app._auto_tap_base.return_value = False
        self.tick()
        self.tick()
        self.assertEqual(self.taps, [OPEN])
        self.app._auto_tap_base.return_value = True
        self.editor = False
        self.options = dict(descending=True, formation=False, confirm=True)
        for _ in range(6):
            self.tick()
        self.assertEqual(self.taps, [OPEN])

    def test_foreign_dialog_and_unverified_editor_never_receive_input(self):
        self.editor = False
        self.options = dict(descending=True, formation=True, confirm=True)
        for _ in range(5):
            self.tick()
        self.options = None
        for _ in range(5):
            self.tick(state='team_setup')
        self.assertEqual(self.taps, [])

    def test_unselected_formation_or_unrecognized_confirm_never_confirms(self):
        for formation in (False, True):
            with self.subTest(formation=formation):
                self.reset()
                self.open_dialog()
                self.expect_tap(FORMATION)
                self.options.update(formation=formation, confirm=not formation)
                for _ in range(5):
                    self.tick()
                self.assertNotIn(CONFIRM, self.taps)

    def test_new_owner_or_paused_session_cannot_finish_old_dialog(self):
        for mode in ('new_run', 'pause', 'generation', 'decision'):
            with self.subTest(mode=mode):
                self.reset()
                self.open_dialog()
                self.expect_tap(FORMATION)
                if mode == 'new_run':
                    self.new_run(99)
                    self.editor = False
                    self.options = dict(descending=True, formation=True, confirm=True)
                else:
                    self.options['formation'] = True
                    if mode == 'pause':
                        self.app._recognition_paused = True
                    elif mode == 'generation':
                        self.app._recognition_pause_generation += 1
                    else:
                        self.app._team_decision_generation += 1
                for _ in range(4):
                    self.tick()
                self.assertEqual(self.taps, [OPEN, FORMATION])


if __name__ == '__main__':
    unittest.main()
