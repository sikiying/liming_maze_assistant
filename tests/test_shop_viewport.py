"""API inventory must survive scrolling; clicks use the current viewport."""
from contextlib import ExitStack
from pathlib import Path
from types import MethodType, SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import (
    App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode,
)


class ShopViewportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        cfg.save = Mock(side_effect=AssertionError('Tests must not change user settings'))
        cls.engine = DecisionEngine(cfg)
        fixture = Path(__file__).parent / 'fixtures/shop_hidden_second_row.png'
        if fixture.is_file():
            cls.top = cv_imread_unicode(str(fixture))
        else:
            # The public source tree omits screenshots. Reproduce the visible controls only.
            cls.top = np.zeros((469, 833, 3), dtype=np.uint8)
            for cx in (213, 463, 713):
                cv2.rectangle(cls.top, (cx - 50, 216), (cx + 50, 238), (240, 130, 25), -1)

    def setUp(self):
        self.engine.reset_shop_session()
        self.snapshot = {
            'active': True, 'lineupPresent': True, 'currencyObserved': True,
            'afterCurrencyNum': 4685, 'shopResetCount': 1, 'refreshCost': 600,
            'lineup': [
                {'slot': slot, 'lineup_id': slot + 10, 'reward_type': 26,
                 'reward_id': 900000 + slot, 'reward_count': 1,
                 'price': 1820 if slot <= 3 else 780,
                 'is_sold': int(slot == 6), 'availability': 3 if slot == 6 else 1}
                for slot in range(1, 7)
            ],
        }
        self.engine.current_api_shop_state = self.snapshot
        self.strategy = {'name': 'test', 'mode': '凹分模式', 'shop_priority': ['2星遗物'],
                         'skip_four_star_shop': True, 'refresh_if_affordable': True}
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name, value in (
            ('detect_state', ('shop', .999, '接口商店', [])),
            ('_api_shop_snapshot', self.snapshot),
            ('route_current_target', {'type': '商店'}),
            ('get_active_relic_strategy', self.strategy),
            ('_relic_catalog_items_for_recognition', [
                {'id': str(900000 + slot), 'name': f'接口商品{slot}', 'star': 3 if slot <= 3 else 2,
                 'price': 2800 if slot <= 3 else 1200, 'kind': '遗物'} for slot in range(1, 7)]),
        ):
            self.stack.enter_context(patch.object(self.engine, name, return_value=value))
        # This regression may inspect controls, but cannot rescan identities,
        # prices, gold or shop type when the API has already supplied them.
        for name in ('recognize_shop_sell_items', 'recognize_shop_relics',
                     'recognize_shop_current_gold', 'detect_shop_page'):
            self.stack.enter_context(patch.object(self.engine, name, side_effect=AssertionError(name)))
        self.app = SimpleNamespace(
            cfg=self.engine.cfg, engine=self.engine, stop_event=threading.Event(),
            _handle_autopcr_recovery=lambda *_: (False, None),
            _auto_ready=lambda: True, _auto_click_retry_seconds=lambda: .5,
            _configured_click_point=Mock(return_value=(790, 330)),
            _auto_swipe_base=Mock(), _auto_tap_base=Mock(), log=Mock(),
            _shop_refresh_button_point=lambda _: ((293, 420), 1.0, 'test-refresh'),
            _shop_close_button_point=lambda _: ((715, 417), 1.0, 'test-close'),
        )
        self.app._find_shop_buy_button = MethodType(App._find_shop_buy_button, self.app)

    def analyze(self, frame=None):
        result = self.engine.analyze(self.top if frame is None else frame)
        result.update(auto_page_stable=True, auto_state_confirmed=True, auto_wait_ready=True)
        return result

    def control(self, result, frame=None, now=100.0):
        with patch('liming_maze_assistant.time.monotonic', return_value=now):
            return App._auto_control(self.app, 'fake-device', self.top if frame is None else frame, result)

    @staticmethod
    def bottom():
        # Deterministic geometry of the same two-row layout after scrolling.
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        for slot in range(1, 6):
            cx = (213, 463, 713)[(slot - 1) % 3]
            cy = 181 if slot <= 3 else 355
            cv2.rectangle(frame, (cx - 50, cy - 11), (cx + 50, cy + 11), (240, 130, 25), -1)
        return frame

    def test_top_view_has_three_buttons_but_two_hidden_purchase_candidates(self):
        self.engine.last_shop_scroll_offset = -46
        result = self.analyze()
        self.assertEqual(result['shop_scroll_offset'], 0)
        self.assertTrue(result['shop_scroll_position_observed'])
        self.assertTrue(result['shop_bottom_scroll_needed'])
        self.assertEqual(result['shop_visible_buy_button_count'], 3)
        self.assertEqual([x['shop_slot'] for x in result['shop_purchase_options']], [4, 5])
        self.assertTrue(all(not x['button_visible'] for x in result['shop_purchase_options']))
        self.assertIn('购买按钮尚未显示', result['operation'])

    def test_api_availability_alone_does_not_claim_button_visibility(self):
        items = self.engine._api_shop_sell_items(self.snapshot)
        self.assertEqual(sum(not x['sold'] for x in items), 5)
        self.assertFalse(any(x['button_visible'] for x in items))

    def test_stale_scroll_done_cannot_block_hidden_slot_then_correct_button_is_clicked(self):
        self.app._auto_shop_scroll_done = True
        self.engine.last_shop_scroll_offset = -46
        status = self.control(self.analyze())
        self.assertIn('向第二排滚动', status)
        self.assertFalse(self.app._auto_shop_scroll_done)
        self.app._auto_swipe_base.assert_called_once()
        self.app._auto_tap_base.assert_not_called()
        bottom = self.bottom()
        result = self.analyze(bottom)
        self.assertTrue(result['shop_purchase_options'][0]['button_visible'])
        status = self.control(result, bottom, now=102)
        self.assertIn('已点击槽4', status)
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (213, 355))
        self.assertEqual(self.app._auto_shop_pending_purchase['key'], (14, 26, '900004'))
        self.assertTrue(self.app._auto_shop_scroll_done)

    def test_ineffective_swipe_is_retried_with_delay_and_bounded(self):
        self.control(self.analyze(), now=100)
        waiting = self.analyze()
        self.assertIsNone(self.control(waiting, now=100.6))
        self.assertIn('等待商店滚动完成', waiting['operation'])
        for now in (102, 104):
            self.assertIn('向第二排滚动', self.control(self.analyze(), now=now))
        result = self.analyze()
        self.assertIsNone(self.control(result, now=106))
        self.assertIn('滚动3次仍未生效', result['operation'])
        self.assertEqual(self.app._auto_swipe_base.call_count, 3)
        self.app._auto_tap_base.assert_not_called()
        self.assertFalse(self.app._auto_shop_scroll_done)

    def test_only_one_remaining_visible_button_updates_old_offset(self):
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        cv2.rectangle(frame, (163, 216), (263, 238), (240, 130, 25), -1)
        self.engine.last_shop_scroll_offset = -46
        self.assertEqual(self.engine._detect_shop_scroll_offset(frame), 0)
        self.assertTrue(self.engine.last_shop_scroll_observed)

    def test_blank_transition_is_not_treated_as_confirmed_scrolling(self):
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        result = self.analyze(frame)
        self.assertFalse(result['shop_scroll_position_observed'])
        self.assertIsNone(self.control(result, frame))
        self.app._auto_swipe_base.assert_not_called()
        self.app._auto_tap_base.assert_not_called()
        self.assertIn('等待商店控件', result['operation'])

    def test_sold_api_card_with_blue_pixels_is_never_purchased(self):
        self.snapshot['lineup'][3]['is_sold'] = 1
        result = self.analyze(self.bottom())
        self.assertEqual([x['shop_slot'] for x in result['shop_purchase_options']], [5])

    def test_api_no_candidates_uses_second_refresh_price_without_unnecessary_scroll(self):
        for row in self.snapshot['lineup']:
            row['is_sold'] = 1
        result = self.analyze()
        self.assertFalse(result['shop_purchase_options'])
        status = self.control(result)
        self.assertIn('第2次刷新费600', status)
        self.app._auto_swipe_base.assert_not_called()
        self.assertEqual(self.app._auto_shop_refresh_pending['refresh_cost'], 600)
        self.assertEqual(self.app._auto_shop_refresh_pending['refresh_no'], 2)

    def test_action_still_waits_for_existing_safety_gates(self):
        for gate in ('auto_page_stable', 'auto_state_confirmed', 'auto_wait_ready', 'auto_click_retry_ready'):
            with self.subTest(gate=gate):
                result = self.analyze()
                result[gate] = False
                self.assertIsNone(self.control(result))
        self.app._auto_swipe_base.assert_not_called()
        self.app._auto_tap_base.assert_not_called()

    def enable_visual_inventory_fallback(self, frame):
        # Only product identity falls back when the purchase response omits
        # the list. Retain the independently observed API balance/reset count.
        items = self.engine._locate_api_shop_buttons(frame, self.engine._api_shop_sell_items(self.snapshot))
        self.snapshot['lineupPresent'] = False
        self.engine._api_shop_snapshot.return_value = None
        self.engine.recognize_shop_sell_items.side_effect = None
        self.engine.recognize_shop_sell_items.return_value = items
        self.engine.detect_shop_page.side_effect = None
        self.engine.detect_shop_page.return_value = {'visible': True, 'special': False}

    def test_balance_only_api_10295_overrides_bad_ocr_295_and_still_buys(self):
        self.snapshot.update(afterCurrencyNum=10295, currencySource='after_currency_num')
        frame = self.bottom()
        self.enable_visual_inventory_fallback(frame)
        self.engine.recognize_shop_current_gold.side_effect = None
        self.engine.recognize_shop_current_gold.return_value = {'value': 295, 'recognized': True}
        result = self.analyze(frame)
        self.assertFalse(result['shop_api_used'])
        self.assertTrue(result['shop_api_metadata_used'])
        self.assertEqual(result['shop_current_gold'], 10295)
        self.assertEqual(result['shop_current_gold_source'], '接口 after_currency_num')
        self.assertTrue(result['shop_purchase_options'])
        self.engine.recognize_shop_current_gold.assert_not_called()
        status = self.control(result, frame)
        self.assertIn('已点击槽4', status)
        self.assertFalse(getattr(self.app, '_auto_shop_close_pending', False))

    def test_refresh_count_is_used_even_when_api_product_list_is_missing(self):
        # Exactly enough for the second refresh and the cheapest chosen item.
        self.snapshot.update(afterCurrencyNum=1380, shopResetCount=1)
        for item in self.snapshot['lineup']:
            item['is_sold'] = 1
        self.enable_visual_inventory_fallback(self.bottom())
        result = self.analyze(self.bottom())
        self.assertFalse(result['shop_api_used'])
        result['shop_scroll_offset'] = -46
        result['shop_scroll_position_observed'] = True
        status = self.control(result, self.bottom())
        self.assertIn('第2次刷新费600', status)
        self.assertEqual(self.app._auto_shop_refresh_count, 2)

    def test_unknown_balance_never_becomes_insufficient_gold_after_three_frames(self):
        self.snapshot.update(currencyObserved=False, afterCurrencyNum=None)
        self.engine.recognize_shop_current_gold.side_effect = None
        self.engine.recognize_shop_current_gold.return_value = {'value': 0, 'recognized': False}
        for i in range(6):
            result = self.analyze()
            self.assertIsNone(self.control(result, now=100 + i))
            self.assertIn('等待可靠商店余额', result['operation'])
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_swipe_base.assert_not_called()

    def test_refresh_success_uses_api_count_even_without_replacement_inventory(self):
        self.snapshot.update(afterCurrencyNum=1380, shopResetCount=1)
        for item in self.snapshot['lineup']:
            item['is_sold'] = 1
        self.enable_visual_inventory_fallback(self.bottom())
        self.app._auto_shop_refresh_pending = {
            'api_reset_count': 0, 'refresh_no': 1, 'started_at': 95, 'last_at': 95,
            'confirmed': True, 'confirmed_at': 96,
        }
        result = self.analyze(self.bottom())
        result.update(shop_scroll_offset=-46, shop_scroll_position_observed=True)
        status = self.control(result, self.bottom())
        self.assertIn('第2次刷新费600', status)
        self.assertTrue(any('第1次刷新已确认' in str(call) for call in self.app.log.call_args_list))
        self.assertEqual(self.app._auto_shop_refresh_pending['refresh_no'], 2)

    def test_confirmed_zero_balance_still_closes_shop(self):
        self.snapshot['afterCurrencyNum'] = 0
        result = self.analyze()
        self.assertTrue(result['shop_current_gold_recognized'])
        self.assertIn('已点击关闭商店', self.control(result))
        self.assertTrue(self.app._auto_shop_close_pending)

    def test_shop_role_reward_keeps_refresh_counter_and_purchase_session(self):
        self.app._auto_shop_refresh_count = 1
        self.app._auto_shop_session_last_seen_at = 90
        self.app._auto_shop_purchased_keys = {(15, 25, '31002000')}
        pending = {'stage': 'result_confirm_clicked', 'key': (15, 25, '31002000')}
        self.app._auto_shop_pending_purchase = pending
        for index, state in enumerate(('event_role_select', 'role_joined_popup', 'attribute_3_choice')):
            result = {'state': state, 'auto_page_stable': False}
            self.control(result, now=100 + 20 * index)
            self.assertEqual(self.app._auto_shop_refresh_count, 1)
            self.assertIs(self.app._auto_shop_pending_purchase, pending)
            self.assertEqual(self.app._auto_shop_purchased_keys, {(15, 25, '31002000')})
        # An unrelated, confirmed departure starts the next shop afresh.
        self.control({'state': 'battle_not_started', 'auto_page_stable': False}, now=200)
        self.assertEqual(self.app._auto_shop_refresh_count, 0)
        self.assertIsNone(self.app._auto_shop_pending_purchase)


class ShopGoldFallbackTests(unittest.TestCase):
    def test_ocr_requires_two_complete_matching_amounts(self):
        engine = object.__new__(DecisionEngine)
        engine.ocr = Mock()
        engine.ocr.available.return_value = True
        cases = [
            ([('10,295', .99), ('10,295', .98)], True, 10295),
            ([('0', .99), ('0', .99)], True, 0),
            ([('10,295', .99), ('295', .99)], False, None),
            ([('币10,295', .99), ('10,295', .99)], False, None),
            ([('1,0295', .99), ('1,0295', .99)], False, None),
            ([('295', .5), ('295', .5)], False, None),
        ]
        for readings, recognized, value in cases:
            with self.subTest(readings=readings):
                engine.ocr.read_line.side_effect = readings
                result = engine.recognize_shop_current_gold(np.zeros((469, 833, 3), dtype=np.uint8))
                self.assertEqual(result['recognized'], recognized)
                if recognized:
                    self.assertEqual(result['value'], value)


if __name__ == '__main__':
    unittest.main()
