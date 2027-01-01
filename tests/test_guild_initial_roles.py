"""Fixed guild pools, legacy preset migration and runtime identity helpers."""
import copy
import unittest
from labyrinth_guilds import DEFAULT_GUILD_OPTIONS

from guild_initial_roles import (
    INITIAL_TICKET_GUILD_IDS,
    ensure_guild_initial_profiles,
    guild_initial_roles,
    infer_initial_guild,
)


class GuildInitialRolesTests(unittest.TestCase):
    def test_orphanage_pool_matches_portraits_including_other_costumes(self):
        roles = guild_initial_roles(3, [])
        self.assertEqual(len(roles), 15)
        by_name = {role["name"]: role for role in roles}
        for name in ("胡桃（圣诞节）", "胡桃（舞台）", "铃莓（新年）", "铃莓（春日）",
                     "绫音（探索者）", "咲恋（夏日）", "咲恋（新年）"):
            self.assertIn(name, by_name)
        self.assertNotIn("铃", by_name)
        self.assertNotIn("凯露（新年）", by_name)
        self.assertEqual(by_name["咲恋（夏日）"]["unit_id"], "1103")
        self.assertEqual(by_name["咲恋（夏日）"]["templates"]["3"], "unit/icon_unit_110331.png")

    def test_custom_names_and_portraits_are_preserved_without_changing_config(self):
        custom = {"unit_id": "1103", "name": "水电", "templates": {"3": "custom.png"}}
        original = copy.deepcopy(custom)
        result = next(role for role in guild_initial_roles(3, [custom]) if role["unit_id"] == "1103")
        self.assertEqual(result["name"], "水电")
        self.assertEqual(result["templates"]["3"], "custom.png")
        self.assertEqual(custom, original)
        result["templates"]["3"] = "changed.png"
        self.assertEqual(custom, original)

    def test_existing_generic_profile_is_migrated_to_its_actual_pool(self):
        legacy = {"id": "old", "name": "公会1", "enabled": False,
                  "roles": ["佩可莉姆（夏日）", "可可萝（夏日）", "可可萝（新年）"]}
        data = {"guild_initial_profiles": [copy.deepcopy(legacy)],
                "guild_initial_runtime": {"active_profile_id": "old"}}
        result = ensure_guild_initial_profiles(data)
        self.assertEqual(len(result), len(DEFAULT_GUILD_OPTIONS))
        self.assertEqual([profile["guild_id"] for profile in result], [gid for gid, _ in DEFAULT_GUILD_OPTIONS])
        self.assertEqual(result[0]["roles"], legacy["roles"])
        self.assertFalse(result[0]["enabled"])
        self.assertTrue(all(profile["roles"] == ["", "", ""] for profile in result[1:]))
        self.assertIn(legacy, data["guild_initial_runtime"]["legacy_profiles"])
        self.assertNotIn("active_profile_id", data["guild_initial_runtime"])

    def test_unmatched_and_conflicting_presets_are_retained_in_backup(self):
        mixed = {"id": "unknown", "name": "我的公会", "roles": ["佩可莉姆", "胡桃", "未知"]}
        orphanage = {"id": "named", "name": "咲恋救济院", "roles": ["胡桃", "未知", "胡桃"]}
        conflict = {"id": "second", "name": "咲恋救济院", "roles": ["咲恋"]}
        data = {"guild_initial_profiles": [copy.deepcopy(row) for row in (mixed, orphanage, conflict)]}
        result = ensure_guild_initial_profiles(data)
        self.assertEqual(result[2]["roles"], ["胡桃", "", ""])
        backups = data["guild_initial_runtime"]["legacy_profiles"]
        for old in (mixed, orphanage, conflict):
            self.assertIn(old, backups)
        before = copy.deepcopy(data)
        second = ensure_guild_initial_profiles(data)
        self.assertEqual(data, before)
        self.assertIs(result[2], second[2])

    def test_fixed_profile_wins_over_inferred_profile_and_keeps_disabled_flag(self):
        fixed = {"id": "guild_3", "guild_id": 3, "name": "咲恋救济院", "enabled": False,
                 "roles": ["咲恋（夏日）", "胡桃", "绫音"]}
        old = {"id": "old", "name": "公会A", "roles": ["铃莓"]}
        data = {"guild_initial_profiles": [old, fixed]}
        result = ensure_guild_initial_profiles(data)
        self.assertIs(result[2], fixed)
        self.assertFalse(result[2]["enabled"])
        self.assertEqual(result[2]["roles"], ["咲恋（夏日）", "胡桃", "绫音"])

    def test_old_names_follow_configured_character_rename(self):
        data = {"roles": [{"unit_id": "1103", "name": "水电", "aliases": "咲恋（夏日）"}],
                "guild_initial_profiles": [{"id": "old", "name": "公会A", "roles": ["咲恋（夏日）"]}]}
        self.assertEqual(ensure_guild_initial_profiles(data)[2]["roles"], ["水电", "", ""])

    def test_partial_api_ids_or_names_infer_one_pool_and_reject_mixed_rosters(self):
        self.assertEqual(infer_initial_guild([102101, {"unitId": 110301}]), 3)
        self.assertEqual(infer_initial_guild(["佩可莉姆（夏日）", "可可萝"]), 1)
        self.assertEqual(infer_initial_guild(["水电"], [{"unit_id": "1103", "name": "水电"}]), 3)
        for values in ([], ["未知"], ["胡桃", "佩可莉姆"], ["胡桃", "未知"]):
            with self.subTest(values=values):
                self.assertIsNone(infer_initial_guild(values))
        self.assertEqual(INITIAL_TICKET_GUILD_IDS[13000009], 3)


if __name__ == "__main__":
    unittest.main()
