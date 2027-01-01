"""An API shelf supplies actual prices. Product selection still uses the catalogue."""
from copy import deepcopy
from types import SimpleNamespace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from liming_maze_assistant import ConfigManager, DEFAULT_CONFIG, DecisionEngine


class ShopApiPricingTests(unittest.TestCase):
    def setUp(self):
        self.strategy = {
            'id': 'score', 'mode': '凹分模式',
            'shop_product_type_selection_explicit': True,
            'shop_product_type_ids': ['character_star_1', 'relic_star_1'],
            'shop_priority': ['1星人物', '1星遗物', '2星人物'],
        }
        data = deepcopy(DEFAULT_CONFIG)
        data.update(
            database={'main_db_path': ''},
            shop_runtime={'has_discount_node_25': True, 'is_relief_center_10': True},
            relic_catalog=[{'id': '101', 'name': '测试遗物', 'star': 1, 'price': 1800}],
            shop_character_products=[
                {'id': 201, 'name': '一星角色商品', 'price': 1200},
                {'id': 202, 'name': '二星角色商品', 'price': 1800},
            ],
            relic_strategies=[self.strategy],
        )
        with patch.object(DecisionEngine, 'reload_templates'):
            self.engine = DecisionEngine(SimpleNamespace(data=data))

    def options(self, *items, gold=9665):
        self.engine.current_api_shop_state = {
            'active': True, 'lineupPresent': True, 'currencyObserved': True,
            'afterCurrencyNum': gold,
            'lineup': [dict(item, slot=i, lineup_id=i) for i, item in enumerate(items, 1)],
        }
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        with patch.object(self.engine, 'detect_state', return_value=('shop', 1.0, 'shop', [])), \
             patch.object(self.engine, 'route_current_target', return_value={'type': '商店'}):
            result = self.engine.analyze(frame)
        self.assertTrue(result['shop_api_used'])
        self.result = result
        return [(row['shop_slot'], row['price']) for row in result['shop_purchase_options']]

    def test_actual_prices_override_stale_discount_for_selected_items(self):
        # The two enabled local discounts predict 780 and 1170 instead.
        self.assertEqual(self.options(
            dict(reward_type=26, reward_id=101, price=1620),
            dict(reward_type=25, reward_id=201, price=1080),
        ), [(2, 1080), (1, 1620)])

    def test_same_price_and_old_priority_do_not_enable_unchecked_type(self):
        relic = dict(reward_type=26, reward_id=101, price=1170)
        character = dict(reward_type=25, reward_id=202, price=1170)
        self.assertEqual(self.options(character, relic), [(2, 1170)])
        self.strategy['shop_product_type_ids'] = ['character_star_2']
        self.assertEqual(self.options(character, relic), [(1, 1170)])
        self.strategy['shop_product_type_ids'] = []
        self.assertEqual(self.options(character, relic), [])
        self.assertEqual(self.result['shop_refresh_reference_price'], 0)

    def test_missing_unknown_or_unavailable_items_do_not_trigger_purchases(self):
        item = dict(reward_type=25, reward_id=201)
        self.assertEqual(self.options(
            item, dict(item, price=99999999), dict(item, price=780, reward_id=9001),
            dict(item, price=780, availability=2), dict(item, price=780, availability=-1),
            dict(item, price=-1),
        ), [])
        self.assertFalse(any(x['sold'] for x in self.result['shop_api_lineup']))

    def test_refresh_reference_uses_current_shelf_after_a_refresh(self):
        item = dict(reward_type=25, reward_id=201, price=895)
        self.assertEqual(self.options(dict(item, is_sold=1)), [])
        self.assertEqual(self.result['shop_refresh_reference_price'], 895)
        self.assertEqual(self.options(dict(item, reward_id=202, price=1439)), [])
        self.assertEqual(self.result['shop_refresh_reference_price'], 1439)
        self.assertEqual(self.options(dict(item, price=0)), [])
        self.assertEqual(self.result['shop_refresh_reference_price'], 0)

    def test_load_and_save_retire_both_old_discount_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "config/relic_catalog.json"
            file.parent.mkdir()
            file.write_text(json.dumps({"shop_runtime": {
                "purchase_list_prices": "1200|1800", "has_discount_node_25": True,
                "is_relief_center_10": True}}), encoding="utf8")
            cfg = ConfigManager(root / "config.json")
            cfg.save()
            saved = json.loads(file.read_text("utf-8-sig"))
            for source in (cfg.data, saved):
                runtime = source["shop_runtime"]
                self.assertNotIn("is_relief_center_10", runtime)
                self.assertNotIn("has_discount_node_25", runtime)
                self.assertEqual(runtime["purchase_list_prices"], "1200|1800")

    def test_visual_fallback_uses_chinese_name_and_never_reverse_guesses_from_price(self):
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        self.engine.cfg.data["shop_character_products"] = [
            dict(id=31001000, name="异服名称", price=1200)]
        layout = self.engine._shop_sell_slot_layouts(frame)[0]
        with patch.object(self.engine, "_shop_sell_slot_layouts", return_value=[layout]), \
             patch.object(self.engine.ocr, "available", return_value=True), \
             patch.object(self.engine.ocr, "read_line", side_effect=[
                 ("攻击型职能的随机印记", 1), ("1093", 1),
                 ("未知职能的随机印记", 1), ("780", 1),
                 ("测试遗物", 1), ("", 0)]):
            known, unknown, no_price = [self.engine.recognize_shop_sell_items(frame)[0] for _ in range(3)]
        self.assertEqual((known["id"], known["star"], known["price"]), ("31001000", 1, 1093))
        self.assertEqual(unknown["star"], 0)
        self.assertEqual(no_price["price"], 0)

    def test_api_price_must_be_positive_affordable_and_unsold(self):
        item = dict(reward_type=26, reward_id=101, price=1620)
        self.assertEqual(self.options(item, gold=1619), [])
        self.assertEqual(self.options(
            item, dict(item, is_sold=1), dict(item, availability=3),
            dict(item, price=0), gold=1620,
        ), [(1, 1620)])


if __name__ == '__main__':
    unittest.main()
