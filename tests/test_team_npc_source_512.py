"""Formation NPC authority with actual portrait pixels and the live roster validator."""
from copy import deepcopy
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from liming_maze_assistant import App, normalize_name, normalize_frame, cv_imread_unicode
from tests.test_boss_real_fixture_api import real_engine


class FormationNpcSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.engine, _ = real_engine()
        cls.cfg.data['monitor'].update(team_excluded_marker_confirm_frames=2, fast_verified_actions=False)
        cls.name = normalize_name('祈梨（新年）')
        cls.npc = normalize_name('莱拉耶尔（圣诞节）')
        # A plain portrait with a real template response above 0.60. No NPC badge is added.
        image = cv_imread_unicode(str(Path(__file__).resolve().parents[1] / 'unit/icon_unit_128331.png'))
        cls.frame = np.full((900, 1600, 3), 240, np.uint8)
        cls.frame[364:536, 714:886] = cv2.resize(image[:, :, :3], (172, 172), interpolation=cv2.INTER_LINEAR)
        cls.img = normalize_frame(cls.frame)

    def setUp(self):
        e = self.engine
        e.reset_team_role_scan()
        e.api_marked_role_names.clear()
        e._api_roster_lease = None
        e.current_api_progress_context = dict(enterId=1, blockId=30701, area=3, observedAt=time.time())
        e.current_api_battle_quest = dict(questId=770331801, kind='boss', observedAt=time.time())
        self.roster = e.current_api_team_roster = dict(
            complete=True, enterId=1, runToken='test', observedAt=time.time(), maxAgeSeconds=300,
            ownedUnits=[dict(unitId=128301, unitType=1), dict(unitId=132801, unitType=2)], decks=[])
        self.app = SimpleNamespace(engine=e, cfg=self.cfg)

    def scan(self):
        roles = self.engine.detect_roles_on_fixed_grid(self.frame, 'team')
        self.assertEqual([normalize_name(r.name) for r in roles], [self.name])
        self.assertEqual(roles[0].center, (416, 234))
        return roles[0]

    def test_plain_portrait_can_trigger_the_visual_fallback_but_never_overrule_api(self):
        e = self.engine
        with patch.object(e, 'current_api_team_roster', None):
            first = self.scan()
            self.assertTrue(first.marker_raw)
            self.assertFalse(first.excluded)
            self.assertTrue(self.scan().excluded)
            self.assertIn(self.name, App._excluded_team_members(self.app))
        before = deepcopy(self.roster)
        with patch.object(e, '_role_has_excluded_marker', side_effect=AssertionError('visual NPC check')), \
                patch.object(e, '_apply_team_marker_confirmation', side_effect=AssertionError('marker latch')):
            role = self.scan()
            self.assertFalse(role.excluded or role.marker_raw)
            result = e.analyze_api_team_setup(self.frame)
            self.assertEqual([normalize_name(i['name']) for i in result['team_visible_targets']], [self.name])
            self.assertEqual(result['team_api_total_role_count'], 2)
            self.assertEqual(result['team_accumulated_excluded_count'], 1)
            self.assertEqual(App._excluded_team_members(self.app), {self.npc})
            self.assertFalse(e.team_marker_confirmed or e.team_marker_streaks)
        self.assertEqual(before, self.roster)

    def test_invalid_roster_uses_fresh_visual_votes_and_recovers(self):
        e = self.engine
        for changes in (dict(complete=False), dict(observedAt=time.time()-400), dict(enterId=2),
                        dict(runToken=''), dict(ownedUnits=[dict(unitId=128301, unitType=9)])):
            with self.subTest(changes=changes):
                result = e.analyze_api_team_setup(self.frame, include_visible=False)
                self.assertTrue(result['team_api_roster'])
                with patch.dict(self.roster, changes):
                    self.assertFalse(self.scan().excluded)
                    self.assertFalse(e.team_scan_completed)
                    self.assertTrue(self.scan().excluded)
                    self.assertIn(self.name, App._excluded_team_members(self.app))
                self.assertFalse(self.scan().excluded)
                self.assertNotIn(self.name, App._excluded_team_members(self.app))

    def test_matching_lease_retains_roster_but_changed_owner_revokes_it(self):
        e = self.engine
        self.roster['observedAt'] -= 600
        scope = (self.cfg.device_serial, self.cfg.data.get('autopcr', {}).get('account_alias', ''), 'fixture')
        e._api_roster_lease = dict(scope=scope, run_token='test', enter_id=1)
        with patch.object(e, '_role_has_excluded_marker', side_effect=AssertionError('still valid')):
            self.assertFalse(self.scan().excluded)
        e._api_roster_lease['scope'] = ('different', *scope[1:])
        self.assertTrue(self.scan().marker_raw)
        self.assertTrue(self.scan().excluded)

    def test_real_npc_and_api_white_marker_do_not_need_visual_votes(self):
        e = self.engine
        with patch.object(e, '_role_has_excluded_marker', side_effect=AssertionError('visual NPC check')):
            self.roster['ownedUnits'][0]['unitType'] = 2
            self.assertTrue(self.scan().excluded)
            self.assertEqual(App._excluded_team_members(self.app), {self.name, self.npc})
            self.assertTrue(e.analyze_api_team_setup(self.frame)['team_decision_blocked'])
            self.roster['ownedUnits'][0]['unitType'] = 1
            e.api_marked_role_names.add(self.name)
            self.assertTrue(self.scan().excluded)
            self.assertIn(self.name, App._excluded_team_members(self.app))

    def test_empty_complete_roster_does_not_allow_unowned_portraits(self):
        self.roster['ownedUnits'] = []
        with patch.object(self.engine, '_role_has_excluded_marker', side_effect=AssertionError('empty roster')):
            self.assertEqual(self.engine.detect_roles_on_fixed_grid(self.frame, 'team'), [])
            self.assertTrue(self.engine.analyze_api_team_setup(self.frame)['team_decision_blocked'])

    def test_missing_local_portrait_does_not_downgrade_known_eligibility(self):
        self.roster['ownedUnits'].append(dict(unitId=999901, unitType=1))
        with patch.object(self.engine, '_role_has_excluded_marker', side_effect=AssertionError('valid roster')):
            self.assertIsNone(self.engine._api_owned_team_roles())
            self.assertFalse(self.scan().excluded)
            self.assertIn(self.npc, App._excluded_team_members(self.app))

    def test_fast_grid_uses_api_types_and_identity_even_for_cached_portraits(self):
        e = self.engine
        point = (416, 234)
        square = (point, self.img[189:279,371:461], (371,189,90,90))
        def locate(plan, tab, rows, squares, probe, **kw):
            self.assertEqual(probe(point)[0], self.name)
            return {'points': {self.name: point}}
        def grid():
            return e._locate_team_grid(self.img, {'order':'width'}, 1, [], [square], set(),
                                       e._api_owned_team_roles(), 'test')
        e.team_marker_confirmed.add(self.name)
        with patch('liming_maze_assistant.locate_grid', side_effect=locate), \
                patch.object(e, '_role_has_excluded_marker', side_effect=AssertionError('visual NPC check')):
            self.assertEqual(grid()[1][0].center, point)
            self.assertEqual(grid()[0]['reused_patches'], 1)
            self.roster['ownedUnits'][0]['unitType'] = 2
            self.assertEqual(grid(), (None, None))
