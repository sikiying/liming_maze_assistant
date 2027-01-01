"""Fast equipment sampling must never authorize inputs on its own."""
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import App
from tests.test_verified_actions import guard_app


class EquipmentSpeedTests(unittest.TestCase):
    def setUp(self):
        engine = SimpleNamespace(
            special_equipment_phase='need_auto',
            _special_equipment_title_visual=Mock(return_value=(True, 2, .93)),
            _auto_special_equipment_title_visual=Mock(return_value=(False, 16, .9)),
            _team_setup_title_visual=Mock(return_value=(False, 23, .9)),
        )
        self.app = guard_app(SimpleNamespace(
            cfg=SimpleNamespace(data={'monitor': {}}), engine=engine,
            _auto_ready=Mock(return_value=True), _active_serial='a', _recognition_pause_generation=3,
            _auto_last_action_at=10., stop_event=threading.Event(),
            _configured_click_point=lambda _: (510, 412),
            _auto_tap_base=Mock(), _send_automatic_input=Mock(return_value=True),
            _base_to_device=lambda f, x, y: (x, y), _invalidate_fast_reuse=Mock(),
            _reset_team_frame_stability=Mock(), _auto_current_state_for_action='team_setup',
        ))
        self.image = np.zeros((469, 833, 3), np.uint8)
        cv2.rectangle(self.image, (430,399), (600,432), (247,247,247), -1)
        self.app._equipment_follow = ('a', 3, 10., 'open')

    def check(self, frame=None, **kw):
        return self.app._apply_auto_action_guard(self.image.copy() if frame is None else frame,
            dict(state='special_equipment_setup',state_score=.99,**kw))

    def test_white_control_requires_two_new_frames_and_does_not_clear_cooldown(self):
        self.app._auto_ready.return_value=False
        self.assertFalse(self.check(self.image)['auto_state_confirmed'])
        self.assertFalse(self.check(self.image)['auto_state_confirmed'])
        confirmed=self.check()
        self.assertTrue(confirmed['fast_verified_action'])
        self.assertFalse(confirmed['auto_wait_ready'])
        self.app._send_automatic_input.assert_not_called()

    def test_wrong_title_checkbox_page_missing_or_off_center_button(self):
        for case in ['heading','dialog','partial','cancel','reused','disabled']:
            with self.subTest(case=case):
                self.app._reset_auto_action_guard()
                self.app.engine._special_equipment_title_visual.return_value=(case!='heading', 2, .9)
                self.app.engine._auto_special_equipment_title_visual.return_value=(case=='dialog', 2, .9)
                self.app.cfg.data['monitor']['fast_verified_actions']=case!='disabled'
                img=self.image.copy()
                if case=='partial':
                    img[:,520:]=0
                if case=='cancel':
                    img=np.roll(img,-380,axis=1)
                    self.app._configured_click_point=lambda _: (130,412)
                else:
                    self.app._configured_click_point=lambda _: (510,412)
                for _ in range(2):
                    self.assertFalse(self.check(img.copy(),reused=case=='reused')['auto_state_confirmed'])

    def test_gray_confirm_keeps_full_wait_until_two_enabled_observations(self):
        self.app.engine.special_equipment_phase='post_auto'
        self.app.engine.special_equipment_confirm_enabled=Mock(return_value=(False, 165))
        self.assertFalse(self.check()['auto_state_confirmed'])
        self.app.engine.special_equipment_confirm_enabled.return_value=(True,240)
        self.assertFalse(self.check()['auto_state_confirmed'])
        self.assertTrue(self.check()['fast_verified_action'])

    def test_transition_can_only_defer_until_expected_title_or_deadline(self):
        check=App._equipment_transition_pending
        self.assertFalse(check(self.app,self.image,('open', .09)))
        self.assertTrue(check(self.app,self.image,('dialog', .15)))
        self.assertTrue(check(self.app,self.image,('return', .54)))
        self.assertFalse(check(self.app,self.image,('return', .55)))
        self.assertFalse(check(self.app,self.image,('tab', .1)))
        self.app.engine._special_equipment_title_visual.return_value=(False, 26, 0)
        self.assertTrue(check(self.app,self.image,('apply', .1)))
        self.app._send_automatic_input.assert_not_called()

    def test_expiry_pause_device_or_user_settings_cancel_capture(self):
        with patch('liming_maze_assistant.time.monotonic',return_value=10.25):
            self.assertEqual(App._equipment_observation(self.app,'a',250),('open',.25))
            self.assertIsNone(App._equipment_observation(self.app,'a',500))
            self.assertIsNone(App._equipment_observation(self.app,'b',250))
            for field,value in [('_recognition_pause_generation',4),('_auto_last_action_at',10.1),
                                ('_recognition_paused',True),('_auto_battle_running_lock',True),
                                ('_auto_shop_pending_purchase',True),('_auto_end_dialog_input_blocked',True)]:
                self.app._equipment_follow=('a',3,10.,'open')
                with patch.object(self.app,field,value,create=True):
                    self.assertIsNone(App._equipment_observation(self.app,'a',250))
            for key in ('fast_verified_actions','auto_special_equipment'):
                self.app._equipment_follow=('a',3,10.,'open')
                with patch.dict(self.app.cfg.data['monitor'],{key:False}):
                    self.assertIsNone(App._equipment_observation(self.app,'a',250))
        self.app._equipment_follow=('a',3,10.,'open')
        with patch('liming_maze_assistant.time.monotonic',return_value=12.):
            self.assertIsNone(App._equipment_observation(self.app,'a',250))

    def test_only_dispatched_taps_arm_sampling_and_non_equipment_revokes_it(self):
        self.app._equipment_follow=None
        label='特别装备按钮(模板=0.77)'
        self.app._send_automatic_input.return_value=False
        self.assertFalse(App._auto_tap_base(self.app,'a',self.image,534,394,label))
        self.assertIsNone(self.app._equipment_follow)
        self.app._send_automatic_input.return_value=True
        self.app.log=Mock()
        App._auto_tap_base(self.app,'a',self.image,534,394,label)
        self.assertEqual(self.app._equipment_follow[-1],'open')
        App._auto_tap_base(self.app,'a',self.image,100,200,'接口编队同屏选人')
        self.assertIsNone(self.app._equipment_follow)

    def test_expected_page_sequence(self):
        for state,label,phase in [
            ('team_setup','Boss队伍1：特别装备(模板=0.77)','open'),
            ('team_setup','Boss多队已配置：切到队伍3开始战斗','tab'),
            ('special_equipment_setup','自动装备','dialog'),
            ('auto_special_equipment_dialog','自动特别装备确认','apply'),
            ('special_equipment_setup','装备确定(V=239.2)','return'),
            ('special_equipment_setup','取消(V=162.2)','return'),
            ('team_setup','特别装备完成：开始战斗',None),
            ('auto_special_equipment_dialog','切换其他角色特别装备复选框',None)]:
            self.assertEqual(App._equipment_next_page(state,label),phase)
