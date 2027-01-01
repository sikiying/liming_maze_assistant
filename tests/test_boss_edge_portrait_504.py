"""A partly hidden Boss target can justify a single reveal drag, never a tap."""
import json
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from boss_edge_portrait import boss_edge_hint
from tests.test_team_sort_controls_41 import sample


ROOT = Path(__file__).resolve().parents[1]


def norm(name):
    return name.replace('（', '(').replace('）', ')')


class EdgeHintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = json.loads((ROOT / 'config/role_weights.json').read_text('utf-8-sig'))['roles']
        cls.roles = {r['db_unit_id']: r for r in catalog
                     if r['db_unit_id'] in {109101, 120001} or r['db_unit_id'] <= 101301}
        cls.meta = [(role, star, str(ROOT/path)) for role in cls.roles.values()
                    for star, path in role['templates'].items() if path]

    def place(self, uid, x=738):
        filename = ROOT / self.roles[uid]['templates']['3']
        image = cv2.imdecode(np.fromfile(filename, np.uint8), cv2.IMREAD_COLOR)
        icon = cv2.resize(image, (82,82), interpolation=cv2.INTER_AREA)
        self.frame[156:219, x-41:x+41] = icon[19:]

    def setUp(self):
        self.frame = sample('boss_team2_selected.png')
        self.frame[156:219, 53:779] = 240
        self.place(109101)
        self.name = '静流(情人节)'
        self.units = [dict(unitId=uid, unitType=1) for uid in self.roles]
        names = [role['name'] for role in self.roles.values() if role['db_unit_id'] != 109101]
        targets = [self.name, *names[:4]]
        self.engine = SimpleNamespace(
            _api_progress_snapshot=lambda: dict(enterId=10, blockId=50801, questId=123),
            _api_battle_quest_snapshot=lambda: dict(kind='boss', questId=123),
            current_api_team_roster=dict(complete=True, runToken='current', enterId=10,
                                         observedAt=time.time(), ownedUnits=self.units),
            _role_configs_by_id=lambda: self.roles,
            team_marker_confirmed=set(), api_marked_role_names=set(), fast_role_meta=self.meta,
            _role_has_excluded_marker=Mock(return_value=(True, .95)))
        self.result = dict(state='team_setup', reused=False, team_frame_stable=True,
                           team_api_roster_complete=True, team_api_run_token='current',
                           team_api_quest_kind='boss', team_api_battle_key=(10,50801,123), team_api_quest_id=123,
                           team_multi_boss_team=2, boss_active_team_confirmed=2, team_target_names=targets,
                           team_decision_parties=[names[4:9], targets, names[9:14]],
                           team_selected_names=targets[1:], team_selected_slot_count=4,
                           team_api_total_role_count=len(self.units),
                           team_api_visible_rows=[dict(top=231, bottom=317, complete=True, count=7)])
        self.metrics = dict(detected=True, at_bottom=True)

    def hint(self, disabled=(), **changes):
        return boss_edge_hint(self.frame, self.engine, dict(self.result, **changes), [self.name],
                              normalize=norm, disabled=disabled, metrics=self.metrics)

    def test_last_column_produces_only_a_name_and_no_coordinates(self):
        self.assertEqual(self.hint(), self.name)
        self.frame = np.roll(self.frame, (1,-2), axis=(0,1))
        self.assertEqual(self.hint(), self.name)

    def test_no_hint_for_other_skin_duplicate_or_ambiguous_portrait(self):
        self.place(120001)
        self.assertIsNone(self.hint())
        self.place(109101)
        self.place(109101, 646)
        self.assertIsNone(self.hint())
        self.place(120001, 646)
        self.engine.fast_role_meta = self.meta + [
            (self.roles[120001], star, path) for role, star, path in self.meta if role['db_unit_id']==109101]
        self.assertIsNone(self.hint())

    def test_current_roster_ignores_stale_visual_markers_and_never_reads_clipped_corner(self):
        self.engine.team_marker_confirmed.update(self.result['team_target_names'])
        self.assertEqual(self.hint(), self.name)
        self.engine._role_has_excluded_marker.assert_not_called()

    def test_disabled_npc_or_api_marked_member_blocks_hint_for_the_whole_party(self):
        self.assertIsNone(self.hint(disabled={self.name}))
        self.assertEqual(self.hint(disabled={'静流(黑暗)'}), self.name)
        for name in (self.name, norm(self.result['team_selected_names'][0])):
            with self.subTest(name=name):
                target = next(u for u in self.units if norm(self.roles[u['unitId']]['name']) == name)
                with patch.dict(target, unitType=2):
                    self.assertIsNone(self.hint())
                with patch.object(self.engine, 'api_marked_role_names', {name}):
                    self.assertIsNone(self.hint())
                self.assertIsNone(self.hint(disabled={name}))
        self.assertEqual(self.hint(), self.name)

    def test_missing_or_expired_roster_cannot_authorize_a_reveal(self):
        roster = self.engine.current_api_team_roster
        for changes in (dict(observedAt=None), dict(observedAt=time.time()-600),
                        dict(complete=False), dict(enterId=11), dict(runToken='another-run')):
            with self.subTest(changes=changes), patch.dict(roster, changes):
                self.assertIsNone(self.hint())
        with patch.object(self.engine, 'current_api_team_roster', None):
            self.assertIsNone(self.hint())
        self.assertEqual(self.hint(), self.name)

    def test_missing_competing_template_still_blocks_hint(self):
        self.engine.fast_role_meta = [r for r in self.meta if r[0]['db_unit_id'] != 120001]
        self.assertIsNone(self.hint())

    def test_only_on_the_current_full_plan_and_active_tab(self):
        for field, value in [('reused',True), ('team_frame_stable',False), ('team_api_quest_kind','ex'),
                             ('team_api_roster_complete',False), ('team_api_run_token','old'),
                             ('team_api_battle_key',(10,50701,123)), ('team_api_quest_id',124),
                             ('team_target_names',[]), ('team_selected_names',[]), ('team_selected_slot_count',3),
                             ('boss_active_team_confirmed',1), ('team_multi_boss_team',3),
                             ('team_api_visible_rows',[]), ('team_decision_parties',[[],[],[]])]:
            with self.subTest(field=field):
                self.assertIsNone(self.hint(**{field:value}))
        self.metrics['at_bottom'] = False
        self.assertIsNone(self.hint())
        self.metrics['at_bottom'] = True
        self.frame[63:90,146:225] = 245
        self.assertIsNone(self.hint())
