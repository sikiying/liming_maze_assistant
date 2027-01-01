"""Offline checks for lost battle-start transitions, distinct from retries after a real loss."""
from unittest import TestCase
import threading
from unittest.mock import Mock, patch
from tests import test_stall_recovery_502 as stalls, test_battle_retreat_flow as battle
from tests.test_team_sort_controls_41 import sample
from liming_maze_assistant import App


class BattleStartTests(TestCase):
    @classmethod
    def setUpClass(cls):
        battle.BattleRetreatFlowTests.setUpClass()
        cls.frame = sample('team_setup_retry_live.png')

    def setUp(self):
        self.trace = stalls.TeamStallRecoveryTests()
        self.addCleanup(self.trace.doCleanups)
        self.trace.setUp()
        self.sim = battle.BattleRetreatFlowTests()
        self.addCleanup(self.sim.doCleanups)
        self.sim.setUp()
        app = self.app = self.sim.app
        self.trace.serial = app._active_serial = app.cfg.device_serial = 'mock-device'
        self.trace.app = app
        app.cfg.data['monitor'].update(auto_login_enabled=True, auto_team_operation=True,
                                      auto_no_change_retry_seconds=2.5)
        app.cfg.data['autopcr'] = dict(account_alias='fixture', native_server_id='bilibili')
        app._find_team_start_battle_button = Mock(return_value=((738,393),.94,'fixture'))
        app._auto_tap_base = Mock(return_value=True)
        app._prepare_retry_reteam = Mock()
        app._auto_initial_session_active = False
        app.engine.special_equipment_done = True
        self.enterContext(patch.object(app.engine, 'route_current_target', return_value=None))
        self.enterContext(patch.object(app.engine, '_shop_page_visual_dual_anchor', return_value=(False,0,0,'')))
        for name in ('_sync_team_portrait_check', '_sync_disabled_roles', '_note_party_check'):
            self.enterContext(patch.object(App, name, return_value=None))
        self.valid = self.enterContext(patch.object(App, '_battle_roles_verified', return_value=True))

    def tap(self):
        return App._auto_team_start_battle(self.app, self.trace.serial, self.frame, '特别装备完成：开始战斗')

    def cap(self):
        for i in range(3):
            self.assertTrue(self.tap())
            self.app._auto_battle_running_lock = False
        self.assertIsNone(self.tap())
        self.assertTrue(App._blocked_battle_start(self.app, self.trace.serial))

    def test_equipment_done_timeout_loop_for_55_seconds(self):
        for tick in range(111):
            self.trace.clock.return_value = 100 + tick / 2
            row = self.sim.ready('team_setup', team_frame_stable=True)
            self.sim.control(self.frame, row)
        self.assertEqual(self.app._auto_tap_base.call_count, 3)
        self.assertIn('3 次', row['operation'])
        self.assertEqual(self.app._prepare_retry_reteam.call_count, 3)

    def test_rejected_taps_failed_verification_and_boss_tab_switch_do_not_consume_attempts(self):
        self.valid.return_value = False
        self.assertIsNone(self.tap())
        self.app._auto_tap_base.assert_not_called()
        self.valid.return_value = True
        self.app._auto_tap_base.return_value = False
        self.assertIsNone(self.tap())
        self.app._auto_tap_base.return_value = True
        self.app._auto_boss_tab_team = 2
        self.app._auto_boss_tab_hits = 2
        self.app._boss_team_tab_point = Mock(return_value=(365,150))
        self.assertIsNone(App._auto_team_start_battle(self.app, self.trace.serial,
                                                     sample('boss_team2_selected.png'), 'Boss'))
        self.app._boss_team_tab_point.assert_called_once_with(3)
        self.assertEqual(self.app._pending_battle_start['count'], 0)
        self.cap()

    def test_incomplete_identity_preserved_new_battle_account_or_device_releases(self):
        app = self.app
        self.cap()
        battle_id = app._battle_api_identity()
        with patch.object(app, '_battle_api_identity', return_value={}):
            self.assertIsNone(self.tap())
        self.assertEqual(app._pending_battle_start['battle'], battle_id)
        for key in ('blockId','enterId','questId'):
            battle_id[key] += 1
            with patch.object(app, '_battle_api_identity', return_value=dict(battle_id)):
                self.cap()
        self.cap()
        for key in ('account_alias','native_server_id'):
            app.cfg.data['autopcr'][key] = 'other'
            self.cap()
        self.trace.serial = 'other-device'
        self.cap()

    def test_only_stable_team_frames_allow_one_reconnect(self):
        self.cap()
        see = self.trace.observe
        see(100)
        see(111.9)
        see(112, team_frame_stable=False)
        see(113, reused=True)
        see(114, auto_state_confirmed=False)
        see(115, state='unknown', auto_state_confirmed=False)
        self.trace.restart.assert_not_called()
        row = see(116)
        self.assertEqual(row['stall_seconds'],16)
        self.trace.restart.assert_called_once()
        self.assertIn('3 次', self.trace.restart.call_args.args[-1])
        see(117)
        self.assertTrue(see(131)['needs_attention'])
        self.trace.restart.assert_called_once()

    def test_context_change_during_diagnostic_cancels_reconnect(self):
        self.cap()
        def move(*args):
            self.app.engine.current_api_progress_context['blockId'] += 1
            return True
        self.trace.record.side_effect = move
        self.trace.observe(100)
        self.trace.observe(113)
        self.trace.record.assert_called_once()
        self.trace.restart.assert_not_called()
        self.assertTrue(self.tap())

    def test_manual_or_unknown_foreground_keeps_team_and_never_restarts(self):
        self.cap()
        self.app.cfg.data['monitor']['auto_login_enabled'] = False
        self.trace.observe(100)
        self.assertTrue(self.trace.observe(112)['needs_attention'])
        self.app.cfg.data['monitor']['auto_login_enabled'] = True
        self.app._navigation_stall_watch = None
        self.trace.record.return_value = False
        self.trace.observe(120)
        self.assertTrue(self.trace.observe(133)['needs_attention'])
        self.trace.restart.assert_not_called()
        self.assertIsNone(self.tap())

    def test_delayed_running_needs_two_button_frames_before_reset(self):
        self.cap()
        with patch.object(App, '_auto_battle_enable_controls', return_value=None):
            self.sim.control(self.frame, self.sim.ready('battle_running'))
            self.assertIsNone(self.tap())
            self.sim.control(self.frame, self.sim.ready('battle_running'))
        self.assertIsNone(self.app._pending_battle_start)
        self.assertTrue(self.tap())

    def test_missing_foreground_observation_cannot_authorize_quick_restart(self):
        self.cap()
        self.trace.record.return_value = None
        self.trace.observe(100)
        self.assertTrue(self.trace.observe(113)['needs_attention'])
        self.trace.restart.assert_not_called()
        self.assertIsNone(self.tap())

    def test_real_loss_still_permits_same_team_retry(self):
        self.cap()
        self.sim.drive('battle_failure')
        self.assertIsNone(self.app._pending_battle_start)
        self.assertTrue(self.tap())

    def test_team_controls_exclude_home_even_if_depart_card_shape_matches(self):
        engine = self.app.engine
        for name in ('team_setup_retry_live.png', 'boss_team2_selected.png'):
            with self.subTest(name=name):
                hit, _, note = engine.detect_limimg_main_screen(sample(name))
                self.assertFalse(hit)
                self.assertIn('编队控件', note)

    def test_role_detail_interrupts_startup_main_confirmation_and_real_home_still_works(self):
        app = self.app
        app._auto_input_lock = threading.RLock()
        app._recognition_frame_current = Mock(return_value=True)
        app._stop_startup_click_spam = Mock()
        app._startup_liming_confirm_hits = 2
        for _ in range(3):
            hit, _, note = App._confirm_startup_liming_main(app, sample('team_role_detail_508.png'))
            self.assertFalse(hit)
            self.assertIn('角色详情', note)
            self.assertEqual(app._startup_liming_confirm_hits, 0)
        app._stop_startup_click_spam.assert_not_called()
        main = sample('liming_main_no_challenge_live.png')
        self.assertEqual([App._confirm_startup_liming_main(app, main)[0] for _ in range(3)],
                         [False, False, True])
