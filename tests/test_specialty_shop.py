"""A single 4/5-star product must activate the existing specialty policy."""
from contextlib import ExitStack
import unittest
from unittest.mock import Mock, patch

import numpy as np

from liming_maze_assistant import CONFIG_PATH, ConfigManager, DecisionEngine


class SpecialtyShopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        cfg.save = Mock()
        cls.engine = DecisionEngine(cfg)
        cls.frame = np.zeros((469, 833, 3), dtype=np.uint8)

    @staticmethod
    def item(star, sold=False):
        return {'id': 'test', 'name': 'test product', 'kind': '遗物', 'star': star,
                'price': 1800, 'list_price': 2400, 'reward_type': 26,
                'matched_catalog': True, 'shop_slot': 1, 'lineup_id': 1,
                'sold': sold, 'button_visible': not sold}

    def analyze_shop(self, items, api=True):
        snapshot = {'active': True, 'lineupPresent': True, 'lineup': [],
                    'currencyObserved': True, 'afterCurrencyNum': 10000} if api else None
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.engine, 'detect_state', return_value=('shop', .999, 'shop', [])))
            stack.enter_context(patch.object(self.engine, '_api_shop_snapshot', return_value=snapshot))
            stack.enter_context(patch.object(self.engine, '_api_shop_sell_items', return_value=items))
            stack.enter_context(patch.object(self.engine, 'route_current_target', return_value={'type': '商店'}))
            stack.enter_context(patch.object(self.engine, 'get_active_relic_strategy', return_value={
                'name': 'test', 'skip_four_star_shop': True, 'refresh_enabled': True}))
            stack.enter_context(patch.object(self.engine, 'recognize_shop_current_gold', return_value={
                'value': 10000, 'recognized': True, 'raw': '10000'}))
            stack.enter_context(patch.object(self.engine, 'recognize_shop_relics', side_effect=AssertionError('No rescan')))
            if api:
                stack.enter_context(patch.object(self.engine, 'recognize_shop_sell_items', side_effect=AssertionError('API first')))
                stack.enter_context(patch.object(self.engine, 'detect_shop_page', side_effect=AssertionError('API first')))
            else:
                stack.enter_context(patch.object(self.engine, 'recognize_shop_sell_items', return_value=items))
                stack.enter_context(patch.object(self.engine, 'detect_shop_page', return_value={'visible': True, 'special': False}))
            return self.engine.analyze(self.frame)

    def test_one_discounted_four_star_from_api_is_specialty_and_skipped(self):
        result = self.analyze_shop([self.item(4)])
        self.assertTrue(result['shop_special_four_star'])
        self.assertFalse(result['shop_bottom_scroll_needed'])
        self.assertIn('不购买、不刷新', result['operation'])

    def test_one_five_star_from_api_is_specialty_and_skipped(self):
        result = self.analyze_shop([self.item(5)])
        self.assertTrue(result['shop_special_four_star'])
        self.assertIn('不购买、不刷新', result['operation'])

    def test_already_sold_high_star_still_identifies_the_same_shop(self):
        self.assertTrue(self.analyze_shop([self.item(5, sold=True)])['shop_special_four_star'])

    def test_four_or_five_star_visual_fallback_uses_same_rule(self):
        for star in (4, 5):
            with self.subTest(star=star):
                self.assertTrue(self.analyze_shop([self.item(star)], api=False)['shop_special_four_star'])

    def test_normal_api_lineup_is_not_overridden_by_image_or_previous_shop(self):
        self.analyze_shop([self.item(4)])
        self.assertFalse(self.analyze_shop([self.item(3)])['shop_special_four_star'])
        self.assertFalse(self.analyze_shop([])['shop_special_four_star'])


if __name__ == '__main__':
    unittest.main()
