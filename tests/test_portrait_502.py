"""Independent check of a partly occluded selected portrait. No device access."""
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from liming_maze_assistant import App, DecisionEngine, cv_imread_unicode, get_role_template_map
from selected_portrait_match import SelectedPortraitMatcher, match_selected_portrait


ROOT = Path(__file__).resolve().parents[1]
SLOT = (82, 396)


class SelectedPortraitRecheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ids = {102501, 110301, 118101, 129801, 132301, 133601, 133801, 135601, 180201, 180501}
        catalog = json.loads((ROOT / 'config/role_weights.json').read_text('utf-8-sig'))
        cls.roles = [role for role in catalog['roles'] if role['db_unit_id'] in ids]
        cls.pool = [(role, star, str(ROOT / path)) for role in cls.roles
                    for star, path in get_role_template_map(role).items() if path and (ROOT / path).is_file()]
        cls.target = next(item for item in cls.pool if item[0]['db_unit_id'] == 132301 and str(item[1]) == '3')
        # Use the shipped artwork and synthetic label strips, no screenshot or
        # real user data. Both edges are hidden, the centre stays untouched.
        cls.frame = np.full((469, 833, 3), 242, dtype=np.uint8)
        icon = cv2.resize(cv_imread_unicode(cls.target[2]), (82, 82), interpolation=cv2.INTER_AREA)
        icon[:12] = icon[-12:] = 245
        cls.frame[355:437, 41:123] = icon

    def test_low_full_card_score_rechecks_the_same_template_in_the_entire_pool(self):
        matcher = SelectedPortraitMatcher()
        raw = matcher.match(self.frame, SLOT, self.pool, min_score=0.)
        self.assertLess(raw[2], .60)
        self.assertGreater(raw[2], .52)
        verified = matcher.match(self.frame, SLOT, self.pool)
        self.assertEqual(verified[:2], self.target[:2])
        self.assertEqual(raw[:2], verified[:2])
        self.assertGreater(verified[2], .85)
        self.assertGreater(verified[2] - verified[3], .12)
        self.assertGreater(verified[3], 0)
        self.assertIsNone(matcher.match(self.frame, SLOT, self.pool, min_score=.61))

    def test_both_scores_are_cached_per_context_and_recomputed_for_another_run(self):
        matcher = SelectedPortraitMatcher()
        for context in [('run1',), ('run1',), ('run2',)]:
            self.assertIsNotNone(matcher.match(self.frame, SLOT, self.pool, context=context))
        info = matcher._rank.cache_info()
        self.assertEqual((info.hits, info.misses), (2, 4))

    def test_duplicate_pixels_and_lone_candidate_are_not_rescued(self):
        role, star, path = self.target
        copy = (dict(role, name='another identity', db_unit_id=999901), star, path)
        for pool in [self.pool + [copy], [self.target]]:
            with self.subTest(templates=len(pool)):
                self.assertIsNone(match_selected_portrait(self.frame, SLOT, pool))

    def test_good_full_score_no_recheck_and_uncertain_lead_not_rescued(self):
        key = ('A', '3')
        prepared = ((key,), {key: {'name': 'A'}})
        for score, rival, expected in [(.92, .54, True), (.57, .53, False), (.55, .48, False),
                                       (.49, .25, False), (.55, -1., False)]:
            with self.subTest(score=score, rival=rival):
                rank = Mock(return_value=(key, score, rival))
                result = match_selected_portrait(self.frame, SLOT, [], _prepared=prepared, _ranker=rank)
                self.assertEqual(bool(result), expected)
                rank.assert_called_once()

    def test_new_winner_variant_weak_or_ambiguous_center_is_rejected(self):
        key = ('A', '3')
        other = ('B', '3')
        prepared = ((key, other), {key: {'name': 'A'}, other: {'name': 'B'}})
        for second in [None, (other, .96, .5), (('A', '1'), .97, .52), (key, .82, .4),
                       (key, .95, .85), (key, .92, -1.)]:
            with self.subTest(second=second):
                rank = Mock(side_effect=[(key, .56, .39), second])
                self.assertIsNone(match_selected_portrait(
                    self.frame, SLOT, [], _prepared=prepared, _ranker=rank))
                self.assertEqual(rank.call_count, 2)
                self.assertEqual(rank.call_args_list[0].args, rank.call_args_list[1].args[:3])

    def test_matching_does_not_hide_disabled_member_or_authorize_a_wrong_party(self):
        engine = DecisionEngine.__new__(DecisionEngine)
        cfg = engine.cfg = SimpleNamespace(
            data={'roles': self.roles, 'monitor': {}, 'autopcr': {}},
            _managed_play_profile={'disabled_role_ids': [180201]}, device_serial='fixture')
        engine.fast_role_matrix, engine.fast_role_meta = None, []
        engine.fast_role_lock, engine.logger = threading.RLock(), Mock()
        engine.role_total_score = Mock(return_value=100)
        engine.current_api_progress_context = dict(enterId=17, observedAt=time.time(), maxAgeSeconds=300)
        engine.current_api_team_roster = dict(
            complete=True, enterId=17, runToken='offline', observedAt=time.time(), maxAgeSeconds=300,
            ownedUnits=[dict(unitId=role['db_unit_id'], unitType=1) for role in self.roles], decks=[])
        app = SimpleNamespace(engine=engine, cfg=cfg)
        target = [self.target[0]['name']]
        self.assertTrue(App._battle_party_matches(app, self.frame, target))
        self.assertFalse(App._battle_party_matches(app, self.frame, ['美杜莎']))
        cfg._managed_play_profile['disabled_role_ids'] = [132301]
        self.assertFalse(App._battle_party_matches(app, self.frame, target))
        self.assertEqual([m.name for m in engine.detect_selected_team_members(self.frame)], target)


if __name__ == '__main__':
    unittest.main()
