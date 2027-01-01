# -*- coding: utf-8 -*-
"""商店接口优先级的最小回归测试。"""

import unittest
import json
from pathlib import Path
import tempfile

from labyrinth_shop import extract_shop_snapshot
from labyrinth_mitm_addon import LabyrinthMitmAddon
from liming_maze_assistant import DecisionEngine
from tests.test_labyrinth_proxy_binary import flow


class ShopApiPriorityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.responses = json.loads((Path(__file__).parent / 'fixtures/shop_character_purchase_responses.json')
                                   .read_text(encoding='utf-8'))['responses']

    def replay(self, index, **kwargs):
        item = self.responses[index]
        return extract_shop_snapshot({'data': item['responseData']}, source=item['endpoint'], **kwargs)

    def test_explicit_empty_lineup_is_valid_api_shop(self):
        snapshot = extract_shop_snapshot(
            {
                "data": {
                    "status": {
                        "type": 7,
                        "shop_lineup_list": [],
                        "shop_reset_count": 1,
                        "refresh_cost": 600,
                    }
                }
            },
            source="接口 /labyrinth/shop_reset",
        )
        self.assertTrue(snapshot.active)
        self.assertTrue(snapshot.lineup_present)
        self.assertEqual(snapshot.lineup, ())
        self.assertEqual(snapshot.shop_reset_count, 1)
        self.assertEqual(snapshot.refresh_cost, 600)

        engine = object.__new__(DecisionEngine)
        engine.current_api_shop_state = snapshot.to_public_dict()
        self.assertIsNotNone(engine._api_shop_snapshot())

    def test_missing_lineup_is_api_failure_for_item_decisions(self):
        snapshot = extract_shop_snapshot(
            {"data": {"status": {"type": 7}}},
            source="接口 /labyrinth/move",
        )
        self.assertTrue(snapshot.active)
        self.assertFalse(snapshot.lineup_present)

        engine = object.__new__(DecisionEngine)
        engine.current_api_shop_state = snapshot.to_public_dict()
        self.assertIsNone(engine._api_shop_snapshot())

    def test_malformed_nonempty_lineup_is_not_valid_api_data(self):
        snapshot = extract_shop_snapshot(
            {"data": {"status": {"type": 7, "shop_lineup_list": [None]}}},
            source="接口 /labyrinth/move",
        )
        self.assertFalse(snapshot.lineup_present)

    def test_cached_currency_does_not_suppress_visual_fallback(self):
        snapshot = extract_shop_snapshot(
            {"data": {"status": {"type": 7, "shop_lineup_list": []}}},
            source="接口 /labyrinth/move",
            currency_override=1234,
        )
        self.assertEqual(snapshot.after_currency_num, 1234)
        self.assertFalse(snapshot.currency_observed)
        self.assertEqual(snapshot.currency_source, "cached_alpha_rupee")

    def test_payload_currency_is_authoritative(self):
        snapshot = extract_shop_snapshot(
            {
                "data": {
                    "alpha_rupee": 777,
                    "status": {"type": 7, "shop_lineup_list": []},
                }
            },
            source="接口 /labyrinth/move",
            currency_override=1234,
        )
        self.assertEqual(snapshot.after_currency_num, 777)
        self.assertTrue(snapshot.currency_observed)
        self.assertEqual(snapshot.currency_source, "alpha_rupee")

    def test_nested_post_purchase_currency_is_authoritative(self):
        snapshot = extract_shop_snapshot(
            {
                "data": {
                    "status": {
                        "type": 7,
                        "shop_lineup_list": [],
                        "after_currency_num": 321,
                    }
                }
            },
            source="接口 /labyrinth/shop_buy",
            currency_override=999,
        )
        self.assertEqual(snapshot.after_currency_num, 321)
        self.assertTrue(snapshot.currency_observed)

    def test_character_purchase_without_inventory_still_supplies_balance(self):
        previous = self.replay(0)
        # Two identical products: absent a request ID, do not guess which sold.
        snapshot = self.replay(1, previous=previous)
        engine = object.__new__(DecisionEngine)
        engine.current_api_shop_state = snapshot.to_public_dict()
        self.assertIsNone(engine._api_shop_snapshot())
        self.assertEqual(engine._api_shop_metadata()['afterCurrencyNum'], 3530)
        self.assertTrue(engine._api_shop_metadata()['currencyObserved'])
        self.assertEqual(snapshot.shop_reset_count, 0)

    def test_purchase_request_disambiguates_duplicate_products_and_keeps_other_slots(self):
        snapshot = self.replay(0)
        for index, slot, balance in ((1, 5, 3530), (2, 6, 2750)):
            snapshot = self.replay(index, previous=snapshot, purchase_request={'slot_id': slot})
            self.assertTrue(snapshot.lineup_present)
            self.assertEqual(snapshot.after_currency_num, balance)
            self.assertEqual([x['lineup_id'] for x in snapshot.lineup if not x['is_sold']],
                             [4, 6] if slot == 5 else [4])
            self.assertEqual(snapshot.lineup[0]['slot'], 1)
            returned = extract_shop_snapshot({'data': {'status': {'type': 7}}},
                source='/labyrinth/summon_unit', previous=snapshot)
            self.assertTrue(returned.lineup_present)
            self.assertEqual(returned.lineup, snapshot.lineup)
            self.assertEqual(returned.after_currency_num, balance)
            self.assertTrue(returned.currency_observed)
            snapshot = returned
        refreshed = self.replay(3, previous=snapshot)
        self.assertEqual(refreshed.shop_reset_count, 1)
        self.assertEqual(refreshed.after_currency_num, 2450)
        self.assertEqual(len([x for x in refreshed.lineup if not x['is_sold']]), 6)
        second = extract_shop_snapshot({'data': {'after_currency_num': 1850,
            'shop_lineup_list': list(refreshed.lineup)}}, source='/labyrinth/shop_reset', previous=refreshed)
        self.assertEqual(second.shop_reset_count, 2)
        new_shop = extract_shop_snapshot({'data': {'status': {'type': 7, 'shop_group_id': 999,
            'shop_lineup_list': []}}}, source='/labyrinth/move', previous=second)
        self.assertEqual(new_shop.shop_reset_count, 0)
        self.assertIsNone(new_shop.after_currency_num)

    def test_wrong_request_does_not_mark_an_unrelated_product_as_sold(self):
        previous = self.replay(0)
        for request in ({'slot_id': 4}, {'slot_id': 99}):
            with self.subTest(request=request):
                snapshot = self.replay(1, previous=previous, purchase_request=request)
                self.assertFalse(snapshot.lineup_present)
                self.assertEqual(snapshot.after_currency_num, 3530)
                self.assertTrue(snapshot.currency_observed)

    def test_refresh_without_lineup_cannot_reuse_old_products(self):
        previous = self.replay(0)
        snapshot = extract_shop_snapshot({'data': {'after_currency_num': 4010}},
            source='/labyrinth/shop_reset', previous=previous)
        self.assertFalse(snapshot.lineup_present)
        self.assertFalse(snapshot.lineup)
        self.assertEqual(snapshot.shop_reset_count, 1)
        self.assertTrue(snapshot.currency_observed)

    def test_failed_purchase_does_not_publish_or_change_balance(self):
        with tempfile.TemporaryDirectory() as directory:
            addon = LabyrinthMitmAddon(progress_path=Path(directory) / 'progress.json')
            addon.response(flow('/labyrinth/shop_buy', {}, {'data': self.responses[0]['responseData'], 'data_headers': {'result_code': 1}}))
            before = addon.shop_state_path.read_bytes()
            addon.response(flow('/labyrinth/shop_buy', {'slot_id': 5}, {'data': {'after_currency_num': 0}, 'data_headers': {'result_code': 999}}))
            self.assertEqual(addon.shop_state_path.read_bytes(), before)
            self.assertEqual(addon.alpha_rupee, 4310)

    def test_encrypted_proxy_replays_purchase_summon_refresh_and_balance_only_response(self):
        with tempfile.TemporaryDirectory() as directory:
            addon = LabyrinthMitmAddon(progress_path=Path(directory) / 'progress.json')
            for index, request in ((0, {}), (1, {'slot_id': 5}), (2, {'slot_id': 6}), (3, {})):
                item = self.responses[index]
                addon.response(flow(item['endpoint'], request, {'data': item['responseData'], 'data_headers': {'result_code': 1}}))
                published = json.loads(addon.shop_state_path.read_text(encoding='utf-8'))
                self.assertEqual(published['afterCurrencyNum'], (4310, 3530, 2750, 2450)[index])
                self.assertTrue(published['currencyObserved'])
                self.assertTrue(published['lineupPresent'])
                if index in (1, 2):
                    addon.response(flow('/labyrinth/summon_unit', {}, {'data': {'status': {'type': 7}}, 'data_headers': {'result_code': 1}}))
                    returned = json.loads(addon.shop_state_path.read_text(encoding='utf-8'))
                    self.assertEqual(returned['afterCurrencyNum'], published['afterCurrencyNum'])
                    self.assertTrue(returned['currencyObserved'])
                    self.assertEqual(returned['lineup'], published['lineup'])
                    self.assertEqual(returned['shopResetCount'], 0)
            # Reproduce the exact logged balance; no inventory and unknown request
            # format must not discard an explicit amount from a successful response.
            packet = flow('/labyrinth/shop_buy', {}, {'data': {'after_currency_num': 10295,
                'status': {'type': 1, 'item_id': 31002000}}, 'data_headers': {'result_code': 1}})
            packet.request.content = b'unsupported request encoding'
            addon.response(packet)
            published = json.loads(addon.shop_state_path.read_text(encoding='utf-8'))
            self.assertEqual(published['afterCurrencyNum'], 10295)
            self.assertTrue(published['currencyObserved'])
            self.assertFalse(published['lineupPresent'])
            self.assertEqual(published['shopResetCount'], 1)

    def test_stale_currency_is_not_reused_after_unpriced_game_action(self):
        with tempfile.TemporaryDirectory() as directory:
            addon = LabyrinthMitmAddon(progress_path=Path(directory) / 'progress.json')
            nodes = [{'block_id': 100 + area, 'area': area, 'column': 1, 'row': 1, 'block_type': 1}
                     for area in range(1, 6)]
            nodes.append({'block_id': 111, 'area': 1, 'column': 2, 'row': 1, 'block_type': 7})
            addon.response(flow('/labyrinth/resume', {'enter_id': 42}, {'data': {
                'alpha_rupee': 10295, 'block_id': 101, 'map_list': nodes}, 'data_headers': {'result_code': 1}}))
            self.assertEqual(addon.alpha_rupee, 10295)
            addon.response(flow('/labyrinth/move', {'enter_id': 42, 'block_id': 111},
                {'data': {'status': {'type': 7, 'shop_lineup_list': []}}, 'data_headers': {'result_code': 1}}))
            self.assertTrue(addon.shop_snapshot.currency_observed)
            addon.response(flow('/labyrinth/choice_reward', {}, {'data': {}, 'data_headers': {'result_code': 1}}))
            addon.response(flow('/labyrinth/move', {'enter_id': 42, 'block_id': 111},
                {'data': {'status': {'type': 7, 'shop_lineup_list': []}}, 'data_headers': {'result_code': 1}}))
            self.assertFalse(addon.shop_snapshot.currency_observed)


if __name__ == "__main__":
    unittest.main()
