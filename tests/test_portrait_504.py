"""Overlay-specific recovery uses synthetic bottom cards and no account data."""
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
from selected_portrait_match import SelectedPortraitMatcher, _candidate_keys, match_selected_portrait


ROOT = Path(__file__).resolve().parents[1]
SLOT = (82, 396)


class BadgeOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ids = {102501, 110301, 121001, 129701, 132301, 133601, 135501}
        catalog = json.loads((ROOT/'config/role_weights.json').read_text('utf-8-sig'))
        cls.roles = [r for r in catalog['roles'] if r['db_unit_id'] in ids]
        cls.pool = [(role, star, str(ROOT/path)) for role in cls.roles
                    for star, path in get_role_template_map(role).items() if path and (ROOT/path).is_file()]
        cls.target = next(item for item in cls.pool if item[0]['db_unit_id'] == 129701 and item[1] == '3')
        cls.icon = cv2.resize(cv_imread_unicode(cls.target[2]), (82, 82), interpolation=cv2.INTER_AREA)

    def card(self, kind='badges'):
        tile = self.icon.copy()
        if kind == 'badges':
            tile[:15, :41] = tile[-15:, 41:] = 230
        elif kind == 'opposite':
            tile[:14, 41:] = tile[-14:, :41] = 220
        elif kind == 'top':
            tile[:14] = 195
        elif kind == 'bars':
            tile[:14] = tile[-14:] = 175
        elif kind == 'recoloured':
            tile[:14, :41] = tile[-14:, 41:] = 250
            tile[16:-16, 41:] = cv2.add(tile[16:-16, 41:], (27, 27, 27, 0))
        frame = np.full((469, 833, 3), 242, dtype=np.uint8)
        frame[353:435, 41:123] = tile
        return frame

    def test_both_badges_allow_high_confidence_central_match_of_same_star(self):
        matcher = SelectedPortraitMatcher()
        frame = self.card()
        raw = matcher.match(frame, SLOT, self.pool, min_score=0.)
        self.assertTrue(.45 <= raw[2] < .52)
        hit = matcher.match(frame, SLOT, self.pool)
        self.assertEqual(hit[:2], self.target[:2])
        self.assertEqual(raw[:2], hit[:2])
        self.assertGreater(hit[2], .87)
        self.assertGreater(hit[2] - hit[3], .20)
        self.assertIsNone(matcher.match(frame, SLOT, self.pool, min_score=.61))
        self.assertIsNone(matcher.match(frame, SLOT, self.pool, min_gap=.4))

    def test_reject_wrong_corners_bands_or_different_face_colours(self):
        matcher = SelectedPortraitMatcher()
        for kind in ('opposite', 'top', 'bars', 'recoloured'):
            with self.subTest(kind=kind):
                frame = self.card(kind)
                raw = matcher.match(frame, SLOT, self.pool, min_score=0.)
                self.assertEqual(raw[:2], self.target[:2])
                self.assertTrue(.45 <= raw[2] < .52)
                self.assertGreater(raw[2] - raw[3], .10)
                self.assertIsNone(matcher.match(frame, SLOT, self.pool))

    def test_one_role_missing_role_and_ties_never_authorize_the_card(self):
        role, star, path = self.target
        duplicate = (dict(role, name='other', db_unit_id=999901), star, path)
        for pool in ([self.target], [x for x in self.pool if x[0] != role], self.pool+[duplicate]):
            with self.subTest(pool_size=len(pool)):
                self.assertIsNone(match_selected_portrait(self.card(), SLOT, pool))

    def test_second_check_requires_same_variant_and_extra_margin_in_full_pool(self):
        frame = self.card()
        prepared = _candidate_keys(self.pool)
        keys, owners = prepared
        winner = next(k for k in keys if owners[k] == self.target[0] and k[1] == self.target[1])
        different = next(k for k in keys if owners[k] != self.target[0])
        star = next(k for k in keys if owners[k] == self.target[0] and k != winner)
        raw = match_selected_portrait(frame, SLOT, self.pool, min_score=0.)
        for second in (None, (different, .99, .2), (star, .99, .2), (winner, .86, .2), (winner, .97, .79)):
            with self.subTest(second=second):
                rank = Mock(side_effect=[(winner, raw[2], raw[3]), second])
                self.assertIsNone(match_selected_portrait(frame, SLOT, self.pool, _prepared=prepared, _ranker=rank))
                self.assertEqual(rank.call_count, 2)
                self.assertEqual(rank.call_args.args[1], keys)

    def test_actual_identity_still_blocks_a_wrong_or_disabled_choice(self):
        eng = DecisionEngine.__new__(DecisionEngine)
        cfg = eng.cfg = SimpleNamespace(data={'roles': self.roles, 'monitor': {}, 'autopcr': {}},
                                      _managed_play_profile={'disabled_role_ids': [110301]}, device_serial='offline')
        eng.fast_role_matrix, eng.fast_role_meta = None, []
        eng.fast_role_lock, eng.logger = threading.RLock(), Mock()
        eng.role_total_score = Mock(return_value=100)
        eng.current_api_progress_context = dict(enterId=9, observedAt=time.time(), maxAgeSeconds=300)
        eng.current_api_team_roster = dict(complete=True, enterId=9, runToken='offline', observedAt=time.time(),
            maxAgeSeconds=300, ownedUnits=[dict(unitId=r['db_unit_id'], unitType=1) for r in self.roles], decks=[])
        app = SimpleNamespace(cfg=cfg, engine=eng)
        target = [self.target[0]['name']]
        self.assertTrue(App._battle_party_matches(app, self.card(), target))
        self.assertFalse(App._battle_party_matches(app, self.card(), ['美杜莎']))
        cfg._managed_play_profile['disabled_role_ids'] = [129701]
        self.assertFalse(App._battle_party_matches(app, self.card(), target))
        self.assertEqual([r.name for r in eng.detect_selected_team_members(self.card())], target)
