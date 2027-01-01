"""Bottom-slot classification must use the current account's usable API pool.

The portrait bits are controlled so the real Hamming matcher has deterministic
lookalike scores. No screenshot, account, configuration, or ADB is read live.
"""
import json
from pathlib import Path
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock

import numpy as np

from liming_maze_assistant import DecisionEngine, cv_imread_unicode, normalize_frame


class SelectedTeamOwnedIdentityTests(unittest.TestCase):
    def engine(self, differences, *, owned=(0,), marked=(), valid_pool=True):
        roles = [dict(name=name, db_unit_id=100101 + index * 100,
                      attr="火", profession="攻击型", weight=100)
                 for index, name in enumerate(("目标角色", "克罗依", "另一持有角色"))]
        engine = DecisionEngine.__new__(DecisionEngine)
        engine.cfg = SimpleNamespace(data={"roles": roles, "monitor": {}})
        engine.role_total_score = Mock(return_value=100)
        engine.fast_role_matrix = np.zeros((len(differences), 768), dtype=np.uint8)
        for index, difference in enumerate(differences):
            engine.fast_role_matrix[index, :difference] = 1
        engine.fast_role_meta = [(roles[index], "3", "")
                                 for index in range(len(differences))]
        # Isolate pool/threshold semantics with the deterministic real Hamming
        # features; full-colour alignment has separate real-template tests.
        engine._selected_portrait_matcher = SimpleNamespace(match=lambda frame, center, candidates, **_kwargs:
            engine._match_fast_patch(engine._slot_patch(frame, center, size=82),
                                    {str(item[0]['name']) for item in candidates}))
        engine._hoshino_hash_feature = Mock(return_value=np.zeros(768, dtype=np.uint8))
        engine.current_api_progress_context = dict(enterId=77, observedAt=time.time(), maxAgeSeconds=300)
        engine.current_api_team_roster = dict(
            complete=True, runToken="fixture-account-a", enterId=77,
            observedAt=time.time() if valid_pool else time.time() - 400,
            maxAgeSeconds=300,
            ownedUnits=[dict(unitId=roles[index]["db_unit_id"], unitType=1) for index in owned]
            + [dict(unitId=roles[index]["db_unit_id"], unitType=2) for index in marked],
            decks=[])
        frame = np.full((469, 833, 3), 255, dtype=np.uint8)
        # Real fixed-slot crop and empty-slot rejection remain in the path.
        frame[350:430, 42:122] = np.random.default_rng(123).integers(
            0, 255, size=(80, 80, 3), dtype=np.uint8)
        return engine, frame

    def names(self, engine, frame):
        return [role.name for role in engine.detect_selected_team_members(frame)]

    def test_unowned_chloe_cannot_steal_an_owned_bottom_slot_identity(self):
        engine, frame = self.engine((46, 15))
        unrestricted = engine._match_fast_patch(frame[350:430, 42:122])
        self.assertEqual(unrestricted[0]["name"], "克罗依")
        self.assertGreater(unrestricted[2] - unrestricted[3], .015)
        self.assertEqual(self.names(engine, frame), ["目标角色"])

    def test_pool_includes_other_owned_roles_rather_than_only_the_desired_target(self):
        engine, frame = self.engine((46, 15, 0), owned=(0, 2))
        self.assertEqual(self.names(engine, frame), ["另一持有角色"])

    def test_marked_npc_remains_a_competitor_so_it_is_not_renamed_as_the_target(self):
        engine, frame = self.engine((46, 15), marked=(1,))
        self.assertEqual(self.names(engine, frame), ["克罗依"])

    def test_an_empty_but_complete_owned_pool_does_not_use_every_template(self):
        engine, frame = self.engine((46, 15), owned=())
        self.assertEqual(self.names(engine, frame), [])

    def test_expired_pool_keeps_visual_identity_detection_available(self):
        engine, frame = self.engine((46, 15), valid_pool=False)
        self.assertEqual(self.names(engine, frame), ["克罗依"])

    def test_single_remaining_owned_candidate_is_not_forced_when_score_is_weak(self):
        engine, frame = self.engine((323,))
        # 1 - 323 / 768 = .5794: old bottom .52 threshold accepted this.
        self.assertEqual(self.names(engine, frame), [])

    def test_two_close_owned_candidates_are_unknown_instead_of_a_false_conflict(self):
        engine, frame = self.engine((207, 219), owned=(0, 1))
        # .7305 versus .7148: old .015 gap accepted this ambiguous identity.
        self.assertEqual(self.names(engine, frame), [])

    def test_two_account_engines_do_not_share_the_owned_identity_filter(self):
        first, frame = self.engine((46, 15), owned=(0,))
        second, _ = self.engine((46, 15), owned=(1,))
        self.assertEqual(self.names(first, frame), ["目标角色"])
        self.assertEqual(self.names(second, frame), ["克罗依"])
        self.assertEqual(self.names(first, frame), ["目标角色"])


class SelectedTeamRealFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.engine = DecisionEngine.__new__(DecisionEngine)
        cls.engine.cfg = SimpleNamespace(data={
            "roles": json.loads((root / "config/role_weights.json").read_text(encoding="utf-8"))["roles"],
            "monitor": {}})
        cls.engine.role_total_score = Mock(return_value=100)
        cls.engine.fast_role_matrix = None
        cls.engine.fast_role_meta = []
        cls.engine.fast_role_lock = threading.RLock()
        cls.engine.logger = lambda *_: None
        cls.engine.current_api_team_roster = None
        cls.engine.current_api_progress_context = None
        cls.frames = {name: normalize_frame(cv_imread_unicode(str(
            root / "tests/fixtures" / (name + ".png"))))
            for name in ("team_setup_selected_dark", "team_setup_retry_live", "boss_team2_selected")}

    def test_dark_selected_five_members_are_identified_from_the_full_portrait(self):
        self.assertEqual([role.name for role in self.engine.detect_selected_team_members(
            self.frames["team_setup_selected_dark"])],
            ["千歌（礼服）", "咲恋（夏日）", "深月", "克萝茜", "忍"])

    def test_retry_five_members_are_identified_including_previously_ambiguous_last_two(self):
        frame = self.frames["team_setup_retry_live"]
        self.assertEqual([role.name for role in self.engine.detect_selected_team_members(frame)],
                         ["凯露（公主）", "静流（情人节）", "雪菲（公主）", "格蕾丝", "咲恋（圣诞节）"])
        # Preserve the evidence that the earlier crop lost the final two slots.
        old_names = []
        for x in (82, 177, 271, 366, 461):
            hit = self.engine._match_fast_patch(self.engine._slot_patch(frame, (x, 390), size=80))
            if hit[2] >= .60 and hit[2] - hit[3] >= .020:
                old_names.append(hit[0]["name"])
        self.assertEqual(old_names, ["凯露（公主）", "静流（情人节）", "雪菲（公主）"])

    def test_empty_boss_slots_are_not_renamed_as_any_role(self):
        self.assertEqual(self.engine.detect_selected_team_members(self.frames["boss_team2_selected"]), [])


if __name__ == "__main__":
    unittest.main()
