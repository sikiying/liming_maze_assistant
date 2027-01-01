"""Real New Year/Christmas templates distinguish crop shifts without target bias."""
import json
from pathlib import Path
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import (App, DecisionEngine, cv_imread_unicode, get_role_template_map,
                                   normalize_frame, normalize_name)
from selected_portrait_match import SelectedPortraitMatcher
import tests.test_team_identity_commit as identity_harness


ROOT = Path(__file__).resolve().parents[1]


class SelectedPortraitMatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roles = json.loads((ROOT/'config/role_weights.json').read_text(encoding='utf-8'))['roles']
        cls.variants = [role for role in cls.roles if '咲恋' in role['name']]
        cls.candidates = cls.templates(cls.variants)

    @staticmethod
    def templates(roles):
        return [(role, star, str(ROOT/path)) for role in roles
                for star, path in get_role_template_map(role).items()
                if path and (ROOT/path).is_file()]

    def setUp(self):
        self.matcher = SelectedPortraitMatcher()

    def card(self, unit='133511', *, side=78, dx=4, dy=-4, brightness=1.):
        icon = cv_imread_unicode(str(ROOT/'unit'/f'icon_unit_{unit}.png'))
        image = np.clip(cv2.resize(icon, (side, side), interpolation=cv2.INTER_AREA).astype(np.float32)*brightness,
                        0, 255).astype(np.uint8)
        frame = np.full((469, 833, 3), 245, dtype=np.uint8)
        x, y = 82+dx-side//2, 396+dy-side//2
        frame[y:y+side, x:x+side] = image
        return frame

    def engine(self):
        engine = DecisionEngine.__new__(DecisionEngine)
        engine.cfg = SimpleNamespace(data={'roles': self.variants, 'monitor': {}, 'autopcr': {}},
                                     device_serial='fixture-device')
        engine.fast_role_matrix, engine.fast_role_meta = None, []
        engine.fast_role_lock, engine.logger = threading.RLock(), Mock()
        engine.role_total_score = Mock(return_value=100)
        engine.current_api_progress_context = dict(enterId=42, observedAt=time.time(), maxAgeSeconds=300)
        engine.current_api_team_roster = dict(complete=True, enterId=42, runToken='fixture-account',
            observedAt=time.time(), maxAgeSeconds=300,
            ownedUnits=[dict(unitId=role['db_unit_id'], unitType=1) for role in self.variants], decks=[])
        return engine

    def test_real_new_year_crop_that_hash_mislabels_as_christmas_is_corrected_independently(self):
        frame, engine = self.card(), self.engine()
        old = engine._match_fast_patch(engine._slot_patch(frame, (82, 396), size=82))
        self.assertEqual(normalize_name(old[0]['name']), '咲恋(圣诞节)')
        self.assertGreaterEqual(old[2], .60)
        self.assertGreaterEqual(old[2]-old[3], .020)
        new = self.matcher.match(frame, (82, 396), self.candidates, context=('fixture-account',))
        self.assertEqual(normalize_name(new[0]['name']), '咲恋(新年)')
        self.assertGreater(new[2], .90)
        self.assertGreater(new[2]-new[3], .20)

    def test_engine_uses_all_current_owned_variants_and_corrects_the_actual_bottom_name(self):
        engine = self.engine()
        members = engine.detect_selected_team_members(self.card())
        self.assertEqual([normalize_name(role.name) for role in members], ['咲恋(新年)'])

    def test_a_real_christmas_member_stays_christmas_instead_of_becoming_the_recommended_new_year(self):
        hit = self.matcher.match(self.card('114511'), (82, 396), self.candidates)
        self.assertEqual(normalize_name(hit[0]['name']), '咲恋(圣诞节)')
        engine = self.engine()
        self.assertEqual([normalize_name(role.name) for role in engine.detect_selected_team_members(
            self.card('114511'))], ['咲恋(圣诞节)'])

    def test_star_scale_shift_and_brightness_changes_do_not_change_new_year_identity(self):
        for unit in ('133511', '133531'):
            for side, dx, dy in ((78, 4, -4), (82, 0, 0), (90, -4, 8)):
                for brightness in (.75, 1.25):
                    with self.subTest(unit=unit, side=side, dx=dx, dy=dy, brightness=brightness):
                        hit = self.matcher.match(self.card(unit, side=side, dx=dx, dy=dy, brightness=brightness),
                                                 (82, 396), self.candidates)
                        self.assertIsNotNone(hit)
                        self.assertEqual(normalize_name(hit[0]['name']), '咲恋(新年)')

    def test_ambiguous_identical_templates_or_empty_slot_are_unknown(self):
        frame = self.card()
        role, star, path = next(item for item in self.candidates if item[0]['db_unit_id'] == 133501)
        duplicate = (dict(role, name='different identity with same pixels'), star, path)
        self.assertIsNone(self.matcher.match(frame, (82, 396), [(role, star, path), duplicate]))
        self.assertIsNone(self.matcher.match(np.full_like(frame, 245), (82, 396), self.candidates))
        self.assertIsNone(self.matcher.match(frame, (82, 396), []))

    def test_roi_cache_is_private_to_engine_and_saved_account_context(self):
        frame = self.card()
        self.matcher.match(frame, (82, 396), self.candidates, context=('account-a',))
        self.matcher.match(frame, (82, 396), self.candidates, context=('account-a',))
        self.assertEqual(self.matcher._rank.cache_info().hits, 1)
        self.matcher.match(frame, (82, 396), self.candidates, context=('account-b',))
        self.assertEqual(self.matcher._rank.cache_info().misses, 2)
        other = SelectedPortraitMatcher()
        self.assertEqual(other._rank.cache_info().currsize, 0)
        other.match(frame, (82, 396), self.candidates, context=('account-a',))
        self.assertEqual(other._rank.cache_info().misses, 1)
        self.assertEqual(self.matcher._rank.cache_info().misses, 2)

    def test_template_reload_context_invalidates_the_roi_result(self):
        frame = self.card()
        self.matcher.match(frame, (82, 396), self.candidates, template_context='templates-v1')
        self.matcher.match(frame, (82, 396), self.candidates, template_context='templates-v2')
        self.assertEqual(self.matcher._rank.cache_info().misses, 2)

    def test_real_wrong_variant_still_blocks_the_actual_controller(self):
        frame, engine = self.card('114511'), self.engine()
        wrong = engine.detect_selected_team_members(frame)[0]
        app, _unused = identity_harness.TeamIdentityCommitTests().app(pending=True)
        targets = ('咲恋(新年)',)
        app._auto_team_api_selection_targets = targets
        app._auto_team_committed_names = set()
        app._auto_team_selected_names = set()
        app._auto_team_pending_name = targets[0]
        app._auto_team_api_pending_names = targets
        app._auto_team_pending_before_count = app._auto_team_confirmed_slot_count = 0
        for index in range(3):
            result = dict(team_api_run_token='run-a', team_frame_stable=True,
                          team_selected_slot_count=1, team_selected_names=[wrong.name],
                          team_selected_observations=[dict(name=wrong.name, slot=1,
                              score=wrong.match_score, gap=wrong.match_gap)])
            with patch('liming_maze_assistant.time.monotonic', return_value=100+index*.2):
                App._auto_team_api_selection_step(app, 'fixture-device', frame.copy(), result, targets, False)
            if index < 2:
                self.assertFalse(app._auto_team_selection_halted)
        self.assertTrue(app._auto_team_selection_halted)
        app._auto_team_start_battle.assert_not_called()

    def test_all_ten_real_fixture_members_survive_full_colour_alignment(self):
        expected = {
            'team_setup_retry_live': ['凯露（公主）', '静流（情人节）', '雪菲（公主）', '格蕾丝', '咲恋（圣诞节）'],
            'team_setup_selected_dark': ['千歌（礼服）', '咲恋（夏日）', '深月', '克萝茜', '忍']}
        names = {name for group in expected.values() for name in group} | {role['name'] for role in self.roles[:30]}
        candidates = self.templates([role for role in self.roles if role['name'] in names])
        for fixture, wanted in expected.items():
            frame = normalize_frame(cv_imread_unicode(str(ROOT/'tests/fixtures'/f'{fixture}.png')))
            actual = [self.matcher.match(frame, (cx, 396), candidates, context=('real-fixture',))[0]['name']
                      for cx in (82, 177, 271, 366, 461)]
            self.assertEqual(actual, wanted)


if __name__ == '__main__':
    unittest.main()
