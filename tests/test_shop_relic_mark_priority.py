"""Shop mark preferences resolve ties only after product type and safety gates."""
import copy
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
import unittest

from liming_maze_assistant import ConfigManager, DecisionEngine, DEFAULT_RELIC_STRATEGIES, DEFAULT_SHOP_RELIC_MARK_PRIORITY
from tests import test_shop_viewport as viewport


class ShopRelicMarkPriorityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        viewport.ShopViewportTests.setUpClass()

    def setUp(self):
        # Reuse the real screenshot/API/button/controller harness without
        # subclassing it and running its whole test suite a second time.
        self.harness = viewport.ShopViewportTests(methodName='runTest')
        self.addCleanup(self.harness.doCleanups)
        self.harness.setUp()
        self.engine = self.harness.engine
        self.strategy = self.harness.strategy
        self.strategy.update(shop_priority=['2星遗物', '1星遗物'], refresh_if_affordable=False,
            shop_relic_mark_priority=['弱体', '会心', '加速', '强化', '守备'])

    def inventory(self, descriptions):
        catalog, lineup = [], []
        for slot, description in enumerate(descriptions, start=1):
            mark, star, price = description[:3]
            sold = bool(description[3]) if len(description) > 3 else False
            rid = 900000 + slot
            catalog.append({'id': str(rid), 'name': f'商品{slot}', 'mark': mark,
                'star': star, 'price': 1200, 'kind': '遗物'})
            lineup.append({'slot': slot, 'lineup_id': slot + 10, 'reward_type': 26,
                'reward_id': rid, 'reward_count': 1, 'price': price,
                'is_sold': int(sold), 'availability': 3 if sold else 1})
        self.harness.snapshot.update(lineup=lineup, afterCurrencyNum=10000)
        self.engine._relic_catalog_items_for_recognition.return_value = catalog

    @staticmethod
    def slots(result):
        return [row['shop_slot'] for row in result['shop_purchase_options']]

    def test_api_type_rank_precedes_mark_rank_which_precedes_price_and_slot(self):
        self.inventory([('弱体', 1, 780), ('守备', 2, 780), ('弱体', 2, 1170),
                        ('弱体', 2, 910), ('弱体', 2, 910)])
        result = self.harness.analyze()
        self.assertEqual(self.slots(result), [4, 5, 3, 2, 1])
        self.assertTrue(result['shop_api_used'])

    def test_visual_inventory_uses_the_same_type_mark_price_slot_order(self):
        self.inventory([('弱体', 1, 780), ('守备', 2, 780), ('弱体', 2, 1170),
                        ('弱体', 2, 910), ('弱体', 2, 910)])
        frame = self.harness.bottom()
        expected = self.slots(self.harness.analyze(frame))
        self.harness.enable_visual_inventory_fallback(frame)
        result = self.harness.analyze(frame)
        self.assertFalse(result['shop_api_used'])
        self.assertEqual(self.slots(result), expected)
        self.assertEqual(expected, [4, 5, 3, 2, 1])

    def test_missing_preferences_use_the_default_mark_order_before_price(self):
        self.inventory([('守备', 2, 780), ('加速', 2, 780), ('会心', 2, 780),
                        ('强化', 2, 1170), ('弱体', 2, 1170)])
        self.strategy.pop('shop_relic_mark_priority')
        self.assertEqual(self.slots(self.harness.analyze()), [5, 4, 3, 2, 1])

    def test_explicit_empty_or_all_blank_preferences_keep_existing_price_slot_tiebreakers(self):
        self.inventory([('弱体', 2, 1170), ('守备', 2, 780), ('会心', 2, 780)])
        for priority in ([], ['', '', '', '', '']):
            with self.subTest(priority=priority):
                self.strategy['shop_relic_mark_priority'] = priority
                self.assertEqual(self.slots(self.harness.analyze()), [2, 3, 1])

    def test_saved_empty_override_replaces_the_implicit_default_on_the_same_shop(self):
        self.inventory([('守备', 2, 780), ('加速', 2, 780), ('会心', 2, 780),
                        ('强化', 2, 1170), ('弱体', 2, 1170)])
        self.strategy.pop('shop_relic_mark_priority')
        self.assertEqual(self.slots(self.harness.analyze()), [5, 4, 3, 2, 1])
        self.strategy['shop_relic_mark_priority'] = []
        self.assertEqual(self.slots(self.harness.analyze()), [1, 2, 3, 4, 5])
        self.strategy['shop_relic_mark_priority'] = ['加速', '', '', '', '']
        self.assertEqual(self.slots(self.harness.analyze()), [2, 1, 3, 4, 5])

    def test_invalid_duplicate_or_out_of_range_preferences_do_not_promote_unknown_marks(self):
        rank = DecisionEngine._shop_relic_mark_rank
        self.strategy['shop_relic_mark_priority'] = ['非法印记', '', '会心', '会心', '弱体', '守备']
        self.assertEqual(rank({'kind': '遗物', 'mark': '会心'}, self.strategy), 2)
        self.assertEqual(rank({'kind': '遗物', 'mark': '弱体'}, self.strategy), 4)
        self.assertEqual(rank({'kind': '遗物', 'mark': '守备'}, self.strategy), 5)
        for mark in ('', '非法印记', '未知'):
            self.assertEqual(rank({'kind': '遗物', 'mark': mark}, self.strategy), 5)
        for malformed in (None, '弱体', {'0': '弱体'}):
            with self.subTest(malformed=malformed):
                self.strategy['shop_relic_mark_priority'] = malformed
                self.assertEqual(rank({'kind': '遗物', 'mark': '弱体'}, self.strategy), 5)

    def test_character_products_do_not_inherit_relic_mark_priority(self):
        for kind in ('人物', '角色', '角色招募', '召唤角色'):
            with self.subTest(kind=kind):
                item = {'id': '900001', 'kind': kind, 'mark': '弱体', 'star': 1}
                self.assertEqual(DecisionEngine._shop_relic_mark_rank(item, self.strategy), 5)
        self.assertEqual(DecisionEngine._shop_relic_mark_rank(
            {'reward_type': 25, 'mark': '弱体'}, self.strategy), 5)

    def test_preferred_marks_do_not_bypass_sold_type_or_four_star_restrictions(self):
        self.strategy.update(forbid_four_star=True, skip_four_star_shop=False)
        self.inventory([('弱体', 2, 780, True), ('弱体', 3, 780),
                        ('弱体', 4, 780), ('守备', 2, 780)])
        # API specialty paths consume the normalized matched catalog rows too.
        result = self.harness.analyze()
        self.assertEqual(self.slots(result), [4])

    def test_preferred_but_unaffordable_item_is_excluded_before_mark_sorting(self):
        self.inventory([('弱体', 2, 1170), ('守备', 2, 780)])
        self.harness.snapshot['afterCurrencyNum'] = 800
        self.assertEqual(self.slots(self.harness.analyze()), [2])

    def test_actual_price_preserves_mark_priority_and_explicit_empty_selection(self):
        self.inventory([('弱体', 2, 1234), ('守备', 2, 780)])
        self.assertEqual(self.slots(self.harness.analyze()), [1, 2])
        self.strategy.update(shop_product_type_ids=[], shop_product_type_selection_explicit=True)
        self.assertEqual(self.slots(self.harness.analyze()), [])

    def test_unknown_balance_still_blocks_purchase_of_all_preferred_marks(self):
        self.inventory([('弱体', 2, 780), ('会心', 2, 780)])
        self.harness.snapshot.update(currencyObserved=False, afterCurrencyNum=None)
        self.engine.recognize_shop_current_gold.side_effect = None
        self.engine.recognize_shop_current_gold.return_value = {'value': 0, 'recognized': False}
        result = self.harness.analyze()
        self.assertEqual(self.slots(result), [])
        self.assertIsNone(self.harness.control(result))
        self.harness.app._auto_tap_base.assert_not_called()
        self.harness.app._auto_swipe_base.assert_not_called()

    def test_hidden_preferred_api_product_is_located_before_buying_visible_lower_rank(self):
        self.inventory([('守备', 2, 780), ('加速', 2, 780), ('会心', 2, 780),
                        ('弱体', 2, 910), ('强化', 2, 780)])
        result = self.harness.analyze()
        self.assertEqual(self.slots(result)[0], 4)
        self.assertFalse(result['shop_purchase_options'][0]['button_visible'])
        status = self.harness.control(result)
        self.assertIn('向第二排滚动', status)
        self.harness.app._auto_tap_base.assert_not_called()
        self.harness.app._auto_swipe_base.assert_called_once()
        frame = self.harness.bottom()
        status = self.harness.control(self.harness.analyze(frame), frame=frame, now=102)
        self.assertIn('已点击槽4', status)
        self.assertEqual(self.harness.app._auto_shop_pending_purchase['key'], (14, 26, '900004'))

    def test_plan_matches_live_custom_order_and_leaves_type_rank_unchanged(self):
        self.inventory([('弱体', 1, 780), ('守备', 2, 780), ('弱体', 2, 1170),
                        ('会心', 2, 780), ('弱体', 2, 910)])
        candidates = self.engine._api_shop_sell_items(self.harness.snapshot)
        planned = self.engine.plan_shop_strategy(candidates, 10000, self.strategy)
        self.assertEqual([row['shop_slot'] for row in planned['buy']], [5, 3, 4, 2, 1])
        self.assertEqual([row['shop_slot'] for row in planned['buy']], self.slots(self.harness.analyze()))
        self.assertEqual(self.engine.shop_partial_buy_priority(candidates[0], self.strategy)[1], 1)
        self.assertEqual(self.engine.shop_partial_buy_priority(candidates[2], self.strategy)[1], 0)

    def test_stable_plan_keeps_star_and_target_mark_rules_above_shop_mark_preferences(self):
        self.inventory([('弱体', 1, 780), ('弱体', 3, 1170), ('守备', 3, 780)])
        self.strategy.update(mode='稳定模式', target_mark='弱体', reserve_before_special_shop=False,
                             shop_relic_mark_priority=['守备', '弱体', '', '', ''])
        plan = self.engine.plan_shop_strategy(self.engine._api_shop_sell_items(self.harness.snapshot),
                                             10000, self.strategy)
        self.assertEqual([row['shop_slot'] for row in plan['buy']], [2, 1])

    def test_shop_preferences_do_not_change_free_relic_choice(self):
        self.strategy.update(free_choice_mode='最高星级', target_mark='弱体',
                             free_choice_secondary_mark='会心', shop_relic_mark_priority=['守备'])
        weak = {'id': 'weak', 'kind': '遗物', 'star': 2, 'mark': '弱体', 'price': 1170}
        guard = {'id': 'guard', 'kind': '遗物', 'star': 2, 'mark': '守备', 'price': 780}
        self.assertIs(self.engine.choose_free_relic([guard, weak], self.strategy), weak)

    def test_release_materialization_preserves_five_positions_including_blanks(self):
        from release_config import materialize_release_settings, shop_configuration_signature
        order = ['', '会心', '', '弱体', '守备']
        payload = {'relic_catalog.json': {
            'relic_catalog': [{'id': '900001', 'star': 2, 'price': 1200, 'mark': '弱体'}],
            'relic_strategies': [{'id': 'score', 'shop_product_type_ids': ['relic_star_2'],
                'shop_product_type_selection_explicit': True, 'shop_relic_mark_priority': order}],
        }}
        before = copy.deepcopy(payload)
        exported, signature = materialize_release_settings(payload, Path(__file__).parent)
        restored = json.loads(json.dumps(exported['relic_catalog.json'], ensure_ascii=False))
        self.assertEqual(payload, before)
        self.assertEqual(restored['relic_strategies'][0]['shop_relic_mark_priority'], order)
        self.assertEqual(signature['strategies'][0]['relic_mark_priority'], order)
        self.assertEqual(shop_configuration_signature(restored)['strategies'][0]['relic_mark_priority'], order)

    def test_legacy_config_initializes_only_missing_priorities_and_saved_values_survive_reload(self):
        default = ['弱体', '强化', '会心', '加速', '守备']
        custom = ['守备', '', '加速', '', '弱体']
        strategies = [dict(id='missing-a'), dict(id='missing-b'),
            dict(id='custom', shop_relic_mark_priority=custom.copy()),
            dict(id='empty', shop_relic_mark_priority=[]),
            dict(id='blank', shop_relic_mark_priority=[''] * 5)]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'config').mkdir()
            (base / 'config/relic_catalog.json').write_text(json.dumps(
                {'relic_strategies': strategies}, ensure_ascii=False), encoding='utf-8')
            cfg = ConfigManager(base / 'config.json')
            rows = cfg.data['relic_strategies']
            self.assertEqual(rows[0]['shop_relic_mark_priority'], default)
            self.assertEqual(rows[1]['shop_relic_mark_priority'], default)
            self.assertIsNot(rows[0]['shop_relic_mark_priority'], rows[1]['shop_relic_mark_priority'])
            self.assertEqual([row['shop_relic_mark_priority'] for row in rows[2:]], [custom, [], [''] * 5])
            rows[0]['shop_relic_mark_priority'].reverse()
            self.assertEqual(rows[1]['shop_relic_mark_priority'], default)
            cfg.save()
            restored = ConfigManager(base / 'config.json')
            self.assertEqual([row['shop_relic_mark_priority'] for row in restored.data['relic_strategies']],
                             [list(reversed(default)), default, custom, [], [''] * 5])
        self.assertEqual(list(DEFAULT_SHOP_RELIC_MARK_PRIORITY), default)
        self.assertEqual(DEFAULT_RELIC_STRATEGIES[0]['shop_relic_mark_priority'], default)
        self.assertEqual(DEFAULT_RELIC_STRATEGIES[1]['shop_relic_mark_priority'], default)
        self.assertIsNot(DEFAULT_RELIC_STRATEGIES[0]['shop_relic_mark_priority'],
                         DEFAULT_RELIC_STRATEGIES[1]['shop_relic_mark_priority'])

    def test_release_signature_uses_default_only_for_an_absent_key(self):
        from release_config import shop_configuration_signature
        custom = ['会心', '', '强化', '加速', '']
        payload = {'relic_strategies': [dict(id='missing'),
            dict(id='empty', shop_relic_mark_priority=[]),
            dict(id='blank', shop_relic_mark_priority=[''] * 5),
            dict(id='custom', shop_relic_mark_priority=custom.copy())]}
        before = copy.deepcopy(payload)
        rows = shop_configuration_signature(payload)['strategies']
        self.assertEqual([row['relic_mark_priority'] for row in rows],
                         [list(DEFAULT_SHOP_RELIC_MARK_PRIORITY), [], [''] * 5, custom])
        self.assertEqual(payload, before)


if __name__ == '__main__':
    unittest.main()
