"""A rejected input must not become a pending game request or consume retries."""
from copy import deepcopy
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from labyrinth_events import EVENT_BATTLE_CHOICES
from liming_maze_assistant import App
import tests.test_shop_viewport as shop_harness


class CancelledRoleAndEventActionsTests(unittest.TestCase):
    def test_pause_and_resume_during_api_batch_drops_old_frame_coordinates(self):
        app = SimpleNamespace(stop_event=threading.Event(), _recognition_pause_generation=0,
                              _auto_team_api_click_attempts={})
        def first_tap(*_args):
            # Pause and resume happened before the next tap. The pause flag
            # alone is already false; the frame's generation is still stale.
            app._recognition_pause_generation += 2
            return True
        app._auto_tap_base = Mock(side_effect=first_tap)
        with patch('liming_maze_assistant.time.sleep'):
            clicked = App._auto_team_api_tap_batch(app, 'device-a', np.zeros((469,833,3),np.uint8),
                [('first',(100,200)),('second',(200,200))])
        self.assertEqual(clicked, ('first',))
        app._auto_tap_base.assert_called_once()
        self.assertEqual(app._auto_team_api_click_attempts, {'first': 1})

    def setUp(self):
        self.frame = np.zeros((469,833,3),np.uint8)
        self.app = SimpleNamespace(_auto_ready=lambda:True, _auto_tap_base=Mock(return_value=False),
            _auto_swipe_base=Mock(return_value=False),
            _find_initial_confirm_button=Mock(return_value=((720,430),1,'synthetic')))
        self.result = dict(role_selection_required_count=1,role_selection_target_names=['目标'],
            role_selection_signature='synthetic-selection',role_selection_counter=[0,1],
            role_selection_visible_roles=[{'name':'目标','center':[200,200]}])

    def choose(self, at=100):
        with patch('liming_maze_assistant.time.monotonic',return_value=at):
            return App._auto_role_grid_selection(self.app,'synthetic-device',self.frame,self.result)

    def ready_position(self):
        for _ in range(3):
            self.choose()

    def test_cancelled_initial_role_tap_never_waits_for_an_unsent_selection(self):
        self.ready_position()
        session = self.app._auto_role_grid_session
        self.app._auto_tap_base.assert_called_once()
        self.assertIsNone(session['pending'])
        self.assertEqual(session['selected'],set())
        self.assertEqual(session['halt'],'')
        self.app._auto_tap_base.return_value = True
        self.choose(at=102)
        self.assertEqual(session['pending']['attempts'],1)
        self.assertEqual(session['pending']['started'],102)

    def test_cancelled_selection_retries_preserve_the_previous_sent_attempt(self):
        self.app._auto_tap_base.return_value = True
        self.ready_position()
        session = self.app._auto_role_grid_session
        before = deepcopy(session['pending'])
        self.app._auto_tap_base.return_value = False
        for now in (103,105,107,109):
            self.assertIsNone(self.choose(at=now))
            self.assertEqual(session['pending'],before)
            self.assertEqual(session['halt'],'')
        self.app._auto_tap_base.return_value = True
        self.choose(at=111)
        self.assertEqual(session['pending']['attempts'],2)

    def test_cancelled_submit_preserves_confirmed_members_without_spending_submit_budget(self):
        self.app._auto_tap_base.return_value = True
        self.ready_position()
        session = self.app._auto_role_grid_session
        self.result['role_selection_counter'] = [1,1]
        self.app._auto_tap_base.return_value = False
        self.choose(at=102)
        self.choose(at=103)
        self.assertEqual(session['selected'],{'目标'})
        self.assertIsNone(session['pending'])
        self.assertEqual(session['submit_count'],0)
        self.assertEqual(session['submit_at'],0)
        self.app._auto_tap_base.return_value = True
        self.choose(at=104)
        self.assertEqual(session['submit_count'],1)
        self.assertEqual(session['submit_at'],104)

    def test_cancelled_role_search_does_not_consume_scroll_budget(self):
        self.result['role_selection_visible_roles'] = []
        for now in (100,102,104,106):
            self.choose(at=now)
        session = self.app._auto_role_grid_session
        self.assertEqual(session['swipes'],0)
        self.assertEqual(session['halt'],'')
        self.app._auto_swipe_base.return_value = True
        self.choose(at=108)
        self.assertEqual(session['swipes'],1)

    def test_cancelled_api_event_creates_neither_attempt_nor_pending_battle(self):
        choice = next(iter(EVENT_BATTLE_CHOICES))
        target = {'key':('synthetic-event',choice),'point':(312,310),
            'api_id':choice//10,'row':{'name':'synthetic'},
            'option':{'choice_id':choice,'text':'synthetic battle'}}
        self.app._api_event_choice_target = Mock(return_value=target)
        self.app.engine = SimpleNamespace(_event_choice_button_rect=Mock(return_value=(250,280,380,330)),
            current_api_progress_context={'blockId':10101,'observedAt':100,'maxAgeSeconds':300},
            pending_api_event_battle=None)
        result = {'auto_event_button_stable':True,'auto_event_button_key':target['key']}
        with patch('liming_maze_assistant.time.monotonic',return_value=100):
            for _ in range(5):
                self.assertIsNone(App._auto_api_event_choice(self.app,'synthetic-device',self.frame,result))
        self.assertEqual(self.app._auto_event_choice_session['attempts'],0)
        self.assertEqual(self.app._auto_event_choice_session['last_at'],0)
        self.assertIsNone(self.app.engine.pending_api_event_battle)
        self.app._auto_tap_base.return_value = True
        with patch('liming_maze_assistant.time.monotonic',return_value=102):
            self.assertIsNotNone(App._auto_api_event_choice(self.app,'synthetic-device',self.frame,result))
        self.assertEqual(self.app._auto_event_choice_session['attempts'],1)
        self.assertEqual(self.app.engine.pending_api_event_battle['choiceId'],choice)


class CancelledShopActionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shop_harness.ShopViewportTests.setUpClass()

    def setUp(self):
        self.fixture = shop_harness.ShopViewportTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app,self.engine = self.fixture.app,self.fixture.engine
        self.app._auto_tap_base.return_value = False
        self.app._auto_swipe_base.return_value = False

    @staticmethod
    def ready(state,**kwargs):
        return dict(state=state,auto_page_stable=True,auto_state_confirmed=True,
                    auto_wait_ready=True,auto_click_retry_ready=True,**kwargs)

    def purchase(self,stage='awaiting_order_confirm'):
        pending = dict(key=(14,26,'900004'),slot=4,price=780,stage=stage,started_at=90,
                       last_progress_at=90,order_confirm_clicked_at=0,result_confirm_clicked_at=0)
        self.app._auto_shop_pending_purchase = pending
        self.app._auto_shop_purchased_keys = set()
        return pending

    def test_orphan_centered_dialog_needs_purchase_text_even_on_shop_route(self):
        self.app._auto_shop_pending_purchase = None
        info = {'visible': True, 'dialog_kind': 'result', 'confirm_center': (416, 322), 'ocr_text': ''}
        result = self.ready('shop_purchase_confirm')
        with patch.object(self.engine, 'detect_shop_purchase_confirm', return_value=info), \
                patch.object(self.engine, 'route_current_target', return_value={'type': '商店'}):
            for now in (100, 110):
                self.assertIsNone(self.fixture.control(result, now=now))
            self.app._auto_tap_base.assert_not_called()
            self.app._auto_tap_base.return_value = True
            info['ocr_text'] = '购买完毕 确认'
            self.assertIsNotNone(self.fixture.control(result, now=120))
            self.app._auto_tap_base.assert_called_once()

    def test_cancelled_order_confirmation_does_not_mark_purchase_or_advance_stage(self):
        pending = self.purchase()
        before = deepcopy(pending)
        result = self.ready('shop_purchase_confirm')
        with patch.object(self.engine,'detect_shop_purchase_confirm',return_value={
                'visible':True,'dialog_kind':'order','confirm_center':(507,399)}):
            self.assertIsNone(self.fixture.control(result))
            self.assertEqual(pending,before)
            self.assertEqual(self.app._auto_shop_purchased_keys,set())
            self.app._auto_tap_base.return_value = True
            self.assertIsNotNone(self.fixture.control(result,now=102))
        self.assertEqual(pending['stage'],'awaiting_result_confirm')
        self.assertIn(pending['key'],self.app._auto_shop_purchased_keys)

    def test_cancelled_result_confirmation_preserves_the_result_wait(self):
        pending = self.purchase('awaiting_result_confirm')
        before = deepcopy(pending)
        result = self.ready('shop_purchase_confirm')
        with patch.object(self.engine,'detect_shop_purchase_confirm',return_value={
                'visible':True,'dialog_kind':'result','confirm_center':(417,350),'result_title_distance':10}):
            self.assertIsNone(self.fixture.control(result))
            self.app._auto_tap_base.assert_called_once()
            self.assertEqual(pending,before)
            self.assertEqual(self.app._auto_shop_purchased_keys,set())
            self.app._auto_tap_base.return_value = True
            self.assertIsNotNone(self.fixture.control(result,now=102))
        self.assertEqual(pending['stage'],'result_confirm_clicked')

    def test_cancelled_refresh_confirmation_does_not_set_confirmed_or_consume_retry(self):
        pending = dict(started_at=90,last_at=90,attempts=1,confirmed=False,confirm_attempts=0,confirmed_at=0)
        self.app._auto_shop_refresh_pending = pending
        before = deepcopy(pending)
        result = self.ready('shop_refresh_confirm')
        with patch.object(self.engine,'detect_shop_refresh_confirm',return_value={'visible':True,'confirm_center':(500,320)}):
            self.assertIsNone(self.fixture.control(result))
            self.assertEqual(pending,before)
            self.app._auto_tap_base.return_value = True
            self.assertIsNotNone(self.fixture.control(result,now=102))
        self.assertTrue(pending['confirmed'])
        self.assertEqual(pending['confirm_attempts'],1)

    def test_cancelled_close_confirmation_preserves_live_shop_and_pending_request(self):
        self.app._auto_shop_close_pending = True
        self.app._auto_shop_close_attempts = 1
        refresh = self.app._auto_shop_refresh_pending = {'started_at':90,'last_at':90}
        snapshot = self.engine.current_api_shop_state
        result = self.ready('shop_close_confirm')
        with patch.object(self.engine,'detect_shop_close_confirm',return_value={'visible':True,'confirm_center':(500,320)}):
            self.assertIsNone(self.fixture.control(result))
            self.assertTrue(self.app._auto_shop_close_pending)
            self.assertEqual(self.app._auto_shop_close_attempts,1)
            self.assertIs(self.app._auto_shop_refresh_pending,refresh)
            self.assertIs(self.engine.current_api_shop_state,snapshot)
            self.app._auto_tap_base.return_value = True
            self.assertIsNotNone(self.fixture.control(result,now=102))
        self.assertFalse(self.app._auto_shop_close_pending)
        self.assertIsNone(self.engine.current_api_shop_state)

    def test_cancelled_buy_button_does_not_create_an_order_wait(self):
        frame = self.fixture.bottom()
        result = self.fixture.analyze(frame)
        self.assertIsNone(self.fixture.control(result,frame))
        self.app._auto_tap_base.assert_called_once()
        self.assertIsNone(getattr(self.app,'_auto_shop_pending_purchase',None))
        self.app._auto_tap_base.return_value = True
        self.assertIsNotNone(self.fixture.control(result,frame,now=102))
        self.assertEqual(self.app._auto_shop_pending_purchase['stage'],'awaiting_order_confirm')

    def test_cancelled_shop_scroll_does_not_consume_scroll_retry(self):
        result = self.fixture.analyze()
        self.assertIsNone(self.fixture.control(result))
        self.app._auto_swipe_base.assert_called_once()
        self.assertEqual(getattr(self.app,'_auto_shop_scroll_attempts',0),0)
        self.assertFalse(getattr(self.app,'_auto_shop_scroll_done',False))
        self.app._auto_swipe_base.return_value = True
        self.assertIsNotNone(self.fixture.control(result,now=102))
        self.assertEqual(self.app._auto_shop_scroll_attempts,1)

    def test_cancelled_refresh_keeps_existing_inventory_and_refresh_budget(self):
        for row in self.fixture.snapshot['lineup']:
            row['is_sold'] = 1
        result = self.fixture.analyze()
        self.app._auto_shop_refresh_count = 1
        self.app._auto_shop_purchased_keys = {(14,26,'900004')}
        self.app._auto_shop_refreshed = False
        with patch.object(self.engine,'reset_shop_session',wraps=self.engine.reset_shop_session) as reset:
            self.assertIsNone(self.fixture.control(result))
            self.app._auto_tap_base.assert_called_once()
            self.assertEqual(self.app._auto_shop_refresh_count,1)
            self.assertFalse(self.app._auto_shop_refreshed)
            self.assertIsNone(getattr(self.app,'_auto_shop_refresh_pending',None))
            self.assertEqual(self.app._auto_shop_purchased_keys,{(14,26,'900004')})
            reset.assert_not_called()
            self.app._auto_tap_base.return_value = True
            self.assertIsNotNone(self.fixture.control(result,now=102))
        self.assertEqual(self.app._auto_shop_refresh_count,2)
        self.assertIsInstance(self.app._auto_shop_refresh_pending,dict)

    def test_cancelled_close_does_not_claim_a_request_or_skip_the_shop(self):
        result = self.fixture.analyze()
        result['shop_special_four_star'] = True
        self.assertIsNone(self.fixture.control(result))
        self.app._auto_tap_base.assert_called_once()
        self.assertFalse(getattr(self.app,'_auto_shop_close_pending',False))
        self.assertFalse(getattr(self.app,'_auto_shop_skip_pending',False))
        self.assertEqual(getattr(self.app,'_auto_shop_close_attempts',0),0)
        self.app._auto_tap_base.return_value = True
        self.assertIsNotNone(self.fixture.control(result,now=102))
        self.assertTrue(self.app._auto_shop_close_pending)
        self.assertTrue(self.app._auto_shop_skip_pending)

    def test_cancelled_close_retry_preserves_sent_request_and_retry_clock(self):
        result = self.fixture.analyze()
        result['auto_click_retry_due'] = True
        self.app._auto_shop_close_pending = True
        self.app._auto_shop_close_attempts = 1
        self.app._auto_shop_close_last_at = 90
        self.assertIsNone(self.fixture.control(result))
        self.assertEqual(self.app._auto_shop_close_attempts,1)
        self.assertEqual(self.app._auto_shop_close_last_at,90)
        self.app._auto_tap_base.return_value = True
        self.assertIsNotNone(self.fixture.control(result,now=102))
        self.assertEqual(self.app._auto_shop_close_attempts,2)


if __name__ == '__main__':
    unittest.main()
