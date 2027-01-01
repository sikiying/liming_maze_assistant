"""Replay shop transitions without a device, including a delayed shop_buy."""
import unittest
from unittest.mock import patch

from labyrinth_shop import extract_shop_snapshot
from liming_maze_assistant import App
import tests.test_shop_viewport as shop


class ShopPurchaseRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shop.ShopViewportTests.setUpClass()

    def setUp(self):
        self.case = shop.ShopViewportTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.app, self.engine = self.case.app, self.case.engine
        self.frame = self.case.bottom()
        self.snapshot = self.case.snapshot
        self.snapshot.update(observedAt=90, shopGroupId=7, afterCurrencyNum=9155,
                             source='test /labyrinth/move')
        self.shop(99)
        self.pending = self.app._auto_shop_pending_purchase
        self.assertEqual(self.pending['key'], (14, 26, '900004'))
        self.app._auto_tap_base.reset_mock()

    def shop(self, now, **overrides):
        result = self.case.analyze(self.frame)
        result.update(overrides)
        self.case.control(result, self.frame, now=now)
        return result

    def dialog(self, kind, now, **overrides):
        result = dict(state='shop_purchase_confirm', state_score=.99, auto_wait_ready=True)
        info = dict(visible=True, dialog_kind=kind, ocr_text='', result_title_distance=10,
                    confirm_center=(416, 322) if kind == 'result' else (510, 376))
        info.update(overrides)
        with patch.object(self.engine, 'detect_shop_purchase_confirm', return_value=info):
            self.case.control(result, self.frame, now=now)
        return result

    def submit(self):
        self.dialog('order', 100)
        self.assertEqual(self.pending['stage'], 'awaiting_result_confirm')
        self.app._auto_tap_base.assert_called_once()
        self.app._auto_tap_base.reset_mock()

    def receipt(self, now=115, slot=4):
        rows = self.snapshot['lineup']
        rows[slot - 1].update(is_sold=1, availability=3)
        updated = extract_shop_snapshot(
            {'data': {'shop_lineup_list': rows, 'after_currency_num': 8375,
                      'shop_group_id': 7, 'shop_reset_count': 1}},
            source='test /labyrinth/shop_buy', observed_at=now,
        )
        self.snapshot.update(updated.to_public_dict())

    def test_fifteen_second_reply_cannot_start_a_second_order(self):
        self.submit()
        self.shop(101)
        for now in (112, 114):
            self.assertTrue(self.shop(now).get('shop_stall_reason'))
            self.assertIs(self.pending, self.app._auto_shop_pending_purchase)
        self.receipt()
        self.shop(115)
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_swipe_base.assert_not_called()
        self.assertNotIn('shop_stall_reason', self.dialog('result', 116))
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (416, 322))
        self.shop(117)
        # The old fifth item is now fourth. A new order uses the new inventory.
        self.assertEqual(self.app._auto_shop_pending_purchase['key'], (15, 26, '900005'))
        self.assertEqual(self.app._auto_shop_pending_purchase['slot'], 4)

    def test_wrong_server_debit_blocks_even_a_readable_result(self):
        self.submit()
        self.receipt()
        self.assertEqual(self.pending['api_balance_before'], 9155)
        self.assertEqual(self.pending['api_prices'][self.pending['key']], 780)
        self.snapshot['afterCurrencyNum'] = 9100
        self.assertTrue(self.dialog('result', 116, ocr_text='购买完毕').get('shop_stall_reason'))
        self.shop(117)
        self.app._auto_tap_base.assert_not_called()
        self.snapshot['afterCurrencyNum'] = 8375
        self.dialog('result', 118)
        self.app._auto_tap_base.assert_called_once()

    def test_long_background_and_unrelated_dialogs_keep_lock(self):
        self.submit()
        for state in ('unknown', 'battle_not_started', 'reward_pending',
                      'shop_refresh_confirm', 'shop_close_confirm'):
            result = dict(state=state, auto_wait_ready=True, auto_page_stable=True)
            self.case.control(result, self.frame, now=120)
            self.assertTrue(result.get('shop_stall_reason'), state)
            self.assertIs(self.app._auto_shop_pending_purchase, self.pending)
        self.shop(121, shop_special_four_star=True)
        self.shop(122, shop_current_gold=0)
        self.dialog('order', 123)
        self.shop(124, shop_purchase_options=[])
        self.app._auto_tap_base.assert_not_called()
        self.app._auto_swipe_base.assert_not_called()
        self.assertEqual(self.pending['stage'], 'awaiting_result_confirm')

    def test_stale_inventory_after_result_click_must_not_advance(self):
        self.submit()
        self.dialog('result', 101, ocr_text='购买完毕')
        self.assertEqual(self.pending['stage'], 'result_confirm_clicked')
        self.app._auto_tap_base.reset_mock()
        self.shop(102)
        for state in ('unknown', 'battle_not_started'):
            result = dict(state=state, auto_wait_ready=True)
            self.case.control(result, self.frame, now=113.5)
            self.assertIs(self.app._auto_shop_pending_purchase, self.pending)
            self.assertTrue(result.get('shop_stall_reason'))
        self.assertTrue(self.shop(114).get('shop_stall_reason'))
        self.app._auto_tap_base.assert_not_called()
        self.receipt()
        self.shop(116)
        self.app._auto_tap_base.assert_called_once()

    def test_title_match_with_no_ocr_cannot_replace_the_receipt(self):
        self.submit()
        self.assertTrue(self.dialog('result', 114).get('shop_stall_reason'))
        self.receipt(slot=5)
        self.assertTrue(self.dialog('result', 115).get('shop_stall_reason'))
        self.app._auto_tap_base.assert_not_called()
        self.assertEqual(self.pending['stage'], 'awaiting_result_confirm')

    def test_shop_behind_fading_dialog_is_not_ready_for_next_order(self):
        self.submit()
        self.receipt()
        self.dialog('result', 116)
        self.app._auto_tap_base.reset_mock()
        with patch.object(self.engine, 'detect_shop_purchase_confirm',
                          return_value={'centered_dialog_present': True}):
            self.shop(118)
        self.app._auto_tap_base.assert_not_called()
        self.assertIs(self.app._auto_shop_pending_purchase, self.pending)
        self.snapshot.update(source='test /labyrinth/summon_unit', observedAt=119)
        self.shop(120)
        self.app._auto_tap_base.assert_called_once()

    def test_unsubmitted_new_item_never_receives_an_old_items_receipt(self):
        self.shop(111)
        self.receipt(slot=5)
        self.assertTrue(self.dialog('order', 115).get('shop_stall_reason'))
        self.app._auto_tap_base.assert_not_called()
        self.dialog('result', 116)
        self.app._auto_tap_base.assert_called_once()
        self.assertEqual(self.app._auto_tap_base.call_args.args[2:4], (416, 322))
        self.assertEqual(self.app._auto_shop_purchased_keys, {(15, 26, '900005')})
        self.assertEqual(self.pending['key'], (15, 26, '900005'))

    def test_unrelated_center_dialog_and_unproven_receipts_are_never_tapped(self):
        self.assertTrue(self.dialog('result', 110).get('shop_stall_reason'))
        self.receipt()
        for changes in (dict(observedAt=90), dict(shopGroupId=8), dict(shopResetCount=2),
                        dict(source='/labyrinth/shop_reset'), dict(lineupPresent=False),
                        dict(lineup=[]), dict(active=False)):
            with patch.dict(self.snapshot, changes):
                self.assertIsNone(App._shop_purchase_receipt(self.pending, self.snapshot))
                self.assertTrue(self.dialog('result', 116).get('shop_stall_reason'))
        for changes in (dict(ocr_text='返回标题'), dict(result_title_distance=32),
                        dict(ssl_error=True), dict(autopcr_error=True)):
            self.dialog('result', 117, **changes)
        self.app._auto_tap_base.assert_not_called()
        self.assertEqual(self.pending['stage'], 'awaiting_order_confirm')

    def test_receipt_alone_needs_sustained_clear_shop_if_modal_was_dismissed(self):
        self.submit()
        self.receipt()
        with patch.object(self.engine, '_shop_page_visual_dual_anchor', return_value=(True,)), \
                patch.object(self.engine, 'detect_shop_purchase_confirm', return_value={}) as detect:
            self.shop(115)
            detect.return_value = dict(centered_dialog_present=True)
            self.shop(117)
            detect.return_value = {}
            self.shop(118)
            self.assertIs(self.pending, self.app._auto_shop_pending_purchase)
            self.shop(120)
        self.assertIsNone(self.app._auto_shop_pending_purchase)
        self.app._auto_tap_base.assert_not_called()
        self.shop(121)
        self.app._auto_tap_base.assert_called_once()

    def test_result_taps_are_bounded(self):
        self.submit()
        self.receipt()
        for now in (115, 117, 119):
            self.dialog('result', now)
        self.assertTrue(self.dialog('result', 121).get('shop_stall_reason'))
        self.assertEqual(self.app._auto_tap_base.call_count, 3)
