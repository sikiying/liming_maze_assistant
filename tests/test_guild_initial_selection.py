"""Starting presets follow the actual guild without a manual runtime selector."""
import time
import unittest
from types import SimpleNamespace

from guild_initial_roles import ensure_guild_initial_profiles, guild_initial_roles
from labyrinth_guilds import GUILD_IDS
from liming_maze_assistant import DecisionEngine, RoleMatch


class InitialGuildSelectionTests(unittest.TestCase):
    def setUp(self):
        self.data = {"roles": [], "autopcr": {"guild_id": "1"}}
        self.profiles = ensure_guild_initial_profiles(self.data)
        self.engine = object.__new__(DecisionEngine)
        self.engine.cfg = SimpleNamespace(data=self.data)
        self.engine.current_api_progress_context = None
        self.engine.current_api_choice_selection = None

    def matches(self, guild_id):
        roles = guild_initial_roles(guild_id, [])
        return [RoleMatch(role["name"], "", "", 50, 100 - i, .99, (0, 0))
                for i, role in enumerate(roles)]

    def test_each_candidate_pool_selects_its_guild_and_preferred_three(self):
        for guild_id in sorted(GUILD_IDS):
            with self.subTest(guild_id=guild_id):
                matches = self.matches(guild_id)
                wanted = [role.name for role in matches[-3:]]
                self.profiles[guild_id - 1]["roles"] = wanted
                picked, profile, _sources = self.engine.choose_initial_roles(matches)
                self.assertEqual(profile["guild_id"], guild_id)
                self.assertEqual([role.name for role in picked], wanted)

    def test_initial_ticket_overrides_target_setting_and_progress(self):
        self.engine.current_api_progress_context = {"guildId": 1, "observedAt": time.time()}
        self.engine.current_api_choice_selection = {
            "active": True, "observedAt": time.time(), "selectionKind": "role_selection",
            "itemId": 13000009, "candidateUnits": [{"unitId": 102801}]}
        self.assertEqual(self.engine.active_guild_initial_profile()["guild_id"], 3)

    def test_fresh_progress_guild_overrides_target_setting(self):
        self.engine.current_api_progress_context = {"guildId": 4, "observedAt": time.time()}
        self.assertEqual(self.engine.active_guild_initial_profile()["guild_id"], 4)

    def test_stale_api_cannot_override_current_candidates(self):
        self.engine.current_api_progress_context = {"guildId": 1, "observedAt": time.time() - 300}
        self.engine.current_api_choice_selection = {
            "active": True, "observedAt": time.time() - 300, "selectionKind": "role_selection",
            "itemId": 13000001, "candidateUnits": [{"unitId": 105801}]}
        self.assertEqual(self.engine.active_guild_initial_profile(self.matches(3))["guild_id"], 3)

    def test_target_setting_used_before_candidates_available(self):
        self.data["autopcr"]["guild_id"] = "5"
        self.assertEqual(self.engine.active_guild_initial_profile()["guild_id"], 5)

    def test_disabled_actual_guild_uses_scores_without_another_preset(self):
        self.profiles[2]["enabled"] = False
        matches = self.matches(3)
        picked, profile, _sources = self.engine.choose_initial_roles(matches)
        self.assertIsNone(profile)
        self.assertEqual(picked, matches[:3])

    def test_missing_preferred_roles_are_filled_by_score(self):
        matches = self.matches(3)
        self.profiles[2]["roles"] = [matches[-1].name, "不可选角色", ""]
        picked, profile, _sources = self.engine.choose_initial_roles(matches)
        self.assertEqual(profile["guild_id"], 3)
        self.assertEqual(picked, [matches[-1], matches[0], matches[1]])


if __name__ == "__main__":
    unittest.main()
