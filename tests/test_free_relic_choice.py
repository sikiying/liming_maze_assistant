"""Free relics use mark preferences to resolve equal-star choices."""
from itertools import permutations
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from liming_maze_assistant import ConfigManager, DecisionEngine


class FreeRelicChoiceTests(unittest.TestCase):
    def setUp(self):
        self.strategy = {
            'id': 'score', 'enabled': True,
            'free_choice_mode': '最高星级',
            'free_choice_fallback': '最高星级',
            'target_mark': '弱体',
            'free_choice_secondary_mark': '会心',
        }
        self.engine = object.__new__(DecisionEngine)
        self.engine.cfg = SimpleNamespace(data={
            'relic_strategies': [self.strategy],
            'relic_strategy_runtime': {'active_strategy_id': 'score'},
        })

    @staticmethod
    def relic(rid, star, mark, price=2800):
        return {'id': rid, 'star': star, 'mark': mark, 'price': price}

    def assert_choice_in_any_order(self, candidates, expected):
        for rows in permutations(candidates):
            with self.subTest(order=[row['id'] for row in rows]):
                self.assertIs(self.engine.choose_free_relic(list(rows)), expected)

    def test_two_two_one_prefers_primary_mark_among_two_star_relics(self):
        preferred = self.relic('preferred', 2, '弱体', price=3200)
        other = self.relic('other', 2, '会心')
        low = self.relic('low', 1, '弱体', price=1800)
        self.assert_choice_in_any_order([other, preferred, low], preferred)

    def test_secondary_mark_wins_when_primary_only_exists_at_lower_star(self):
        secondary = self.relic('secondary', 2, '会心', price=3200)
        other = self.relic('other', 2, '守备')
        low = self.relic('low', 1, '弱体', price=1800)
        self.assert_choice_in_any_order([other, low, secondary], secondary)

    def test_primary_mark_always_precedes_secondary_at_same_star(self):
        primary = self.relic('primary', 2, '弱体', price=3200)
        secondary = self.relic('secondary', 2, '会心', price=1800)
        self.assert_choice_in_any_order([secondary, primary], primary)

    def test_single_highest_star_wins_over_both_preferred_marks(self):
        highest = self.relic('highest', 3, '守备')
        primary = self.relic('primary', 2, '弱体')
        secondary = self.relic('secondary', 2, '会心')
        self.assert_choice_in_any_order([primary, secondary, highest], highest)

    def test_no_matching_marks_retains_existing_price_tiebreaker(self):
        expensive = self.relic('expensive', 2, '加速', price=3200)
        cheaper = self.relic('cheaper', 2, '守备')
        self.assert_choice_in_any_order([expensive, cheaper], cheaper)

    def test_legacy_strategy_without_secondary_still_uses_primary(self):
        self.strategy.pop('free_choice_secondary_mark')
        primary = self.relic('primary', 2, '弱体', price=3200)
        other = self.relic('other', 2, '会心')
        self.assert_choice_in_any_order([other, primary], primary)

    def test_blank_primary_does_not_prefer_relics_without_a_mark(self):
        self.strategy['target_mark'] = ''
        secondary = self.relic('secondary', 2, '会心', price=3200)
        unmarked = self.relic('unmarked', 2, '', price=1800)
        self.assert_choice_in_any_order([unmarked, secondary], secondary)

    def test_duplicate_preferences_do_not_change_primary_priority(self):
        self.strategy['free_choice_secondary_mark'] = '弱体'
        primary = self.relic('primary', 2, '弱体', price=3200)
        other = self.relic('other', 2, '会心')
        self.assert_choice_in_any_order([other, primary], primary)

    def test_legacy_candidate_star_and_mark_field_names_are_supported(self):
        preferred = {'id': 'preferred', 'rarity': 2, 'relic_mark': '弱体', 'price': 3200}
        other = self.relic('other', 2, '守备')
        self.assert_choice_in_any_order([other, preferred], preferred)

    def test_mark_first_modes_keep_their_existing_primary_preference(self):
        primary = self.relic('primary', 1, '弱体')
        secondary = self.relic('secondary', 3, '会心')
        for mode in ('弱体优先', '目标印记优先'):
            with self.subTest(mode=mode):
                self.strategy['free_choice_mode'] = mode
                self.assert_choice_in_any_order([secondary, primary], primary)

    def test_mark_first_modes_try_secondary_before_unspecified_fallback(self):
        self.strategy['free_choice_fallback'] = '不指定'
        secondary = self.relic('secondary', 1, '会心')
        other = self.relic('other', 3, '守备')
        for mode in ('弱体优先', '目标印记优先'):
            with self.subTest(mode=mode):
                self.strategy['free_choice_mode'] = mode
                self.assert_choice_in_any_order([other, secondary], secondary)
                self.assertIsNone(self.engine.choose_free_relic([other]))

    def test_disabled_strategy_keeps_highest_star_default(self):
        self.strategy['enabled'] = False
        highest = self.relic('highest', 3, '守备')
        preferred = self.relic('preferred', 1, '弱体')
        self.assert_choice_in_any_order([preferred, highest], highest)

    def test_no_valid_candidates_returns_none(self):
        self.assertIsNone(self.engine.choose_free_relic([]))
        self.assertIsNone(self.engine.choose_free_relic([None, 'unknown']))

    def test_legacy_config_loads_and_preserves_saved_secondary_mark(self):
        legacy = dict(self.strategy)
        legacy.pop('free_choice_secondary_mark')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir = root / 'config'
            config_dir.mkdir()
            (config_dir / 'relic_catalog.json').write_text(json.dumps({
                'relic_strategies': [legacy],
                'relic_strategy_runtime': {'active_strategy_id': 'score'},
            }), encoding='utf-8')
            with patch('liming_maze_assistant.messagebox.showwarning',
                       side_effect=AssertionError('Config load must succeed')):
                cfg = ConfigManager(root / 'config.json')
                strategy = cfg.data['relic_strategies'][0]
                self.assertEqual(strategy['target_mark'], '弱体')
                self.assertEqual(strategy['free_choice_secondary_mark'], '')
                strategy['free_choice_secondary_mark'] = '会心'
                cfg.save()
                restored = ConfigManager(root / 'config.json')
            self.engine.cfg = restored
            secondary = self.relic('secondary', 2, '会心', price=3200)
            other = self.relic('other', 2, '守备')
            low = self.relic('low', 1, '弱体')
            self.assertEqual(restored.data['relic_strategies'][0]['free_choice_secondary_mark'], '会心')
            self.assert_choice_in_any_order([other, secondary, low], secondary)


if __name__ == '__main__':
    unittest.main()
