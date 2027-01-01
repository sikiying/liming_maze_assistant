"""Page 7 selections survive stale windows, migration and release relocation."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import liming_maze_assistant as app
from guild_initial_roles import (
    GUILD_INITIAL_CONFIG_FILE, ensure_guild_initial_profiles, guild_initial_roles,
)
from release_config import export_release_config, materialize_release_settings, validate_release_config


class GuildInitialPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.path = self.base / "liming_maze_config.json"
        self.roles = [row["name"] for row in guild_initial_roles(3)[:3]]
        self.enterContext(patch.object(app.messagebox, "showwarning", side_effect=AssertionError))

    def config(self):
        return app.ConfigManager(self.path)

    def test_legacy_shared_file_migrates_without_changing_existing_formations(self):
        directory = self.base / "config"
        directory.mkdir()
        legacy = {"id": "old", "name": "公会1", "enabled": False, "roles": self.roles}
        shared = directory / "team_presets.json"
        shared.write_text(json.dumps({"preset_teams": [{"id": "keep"}],
                                     "guild_initial_profiles": [legacy]}), encoding="utf-8-sig")
        (directory / "system.json").write_text(json.dumps({"monitor": {
            "ocr_default_enabled_version": 1}}), encoding="utf-8")
        original = shared.read_bytes()
        config = self.config()
        self.assertEqual(shared.read_bytes(), original)
        saved = json.loads(config.section_paths["guild_initial"].read_text(encoding="utf-8"))
        self.assertEqual(saved["guild_initial_profiles"][2]["roles"], self.roles)
        self.assertFalse(saved["guild_initial_profiles"][2]["enabled"])
        self.assertIn(legacy, saved["guild_initial_runtime"]["legacy_profiles"])
        config.save()
        shared_data = json.loads(shared.read_text(encoding="utf-8"))
        self.assertNotIn("guild_initial_profiles", shared_data)
        self.assertEqual(shared_data["preset_teams"], [{"id": "keep"}])
        self.assertEqual(self.config().data["guild_initial_profiles"], saved["guild_initial_profiles"])

    def test_single_legacy_config_migrates_selections_to_dedicated_json(self):
        self.path.write_text(json.dumps({"guild_initial_profiles": [{
            "id": "old", "name": "咲恋救济院", "roles": self.roles}]}), encoding="utf-8")
        original = self.path.read_bytes()
        config = self.config()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(config.data["guild_initial_profiles"][2]["roles"], self.roles)
        self.assertTrue((self.base / "config" / GUILD_INITIAL_CONFIG_FILE).is_file())
        self.assertEqual(self.config().data["guild_initial_profiles"][2]["roles"], self.roles)

    def test_normalizing_imported_dedicated_file_keeps_legacy_backup_when_saving(self):
        config = self.config()
        target = config.section_paths["guild_initial"]
        legacy = {"id": "imported", "name": "公会1", "roles": self.roles}
        target.write_text(json.dumps({"guild_initial_profiles": [legacy],
                                      "guild_initial_runtime": {}}), encoding="utf-8")
        reopened = self.config()
        reopened.data["guild_initial_profiles"][2]["enabled"] = False
        reopened.save_guild_initial_profiles()
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertIn(legacy, payload["guild_initial_runtime"]["legacy_profiles"])
        self.assertEqual(payload["guild_initial_profiles"][2]["roles"], self.roles)

    def test_old_window_saving_run_settings_cannot_clear_saved_guild_choices(self):
        first, other = self.config(), self.config()
        first.data["guild_initial_profiles"][2].update(roles=self.roles, enabled=False)
        first.save_guild_initial_profiles()
        target = first.section_paths["guild_initial"]
        original = target.read_bytes()
        other.data["monitor"]["interval_ms"] = 937
        other.save()
        self.assertEqual(target.read_bytes(), original)
        reopened = self.config()
        self.assertEqual(reopened.data["guild_initial_profiles"][2]["roles"], self.roles)
        self.assertFalse(reopened.data["guild_initial_profiles"][2]["enabled"])
        self.assertEqual(reopened.data["monitor"]["interval_ms"], 937)

    def test_conflicting_page_seven_edits_do_not_overwrite_saved_choices(self):
        first, other = self.config(), self.config()
        first.data["guild_initial_profiles"][2]["roles"] = self.roles
        first.save_guild_initial_profiles()
        target = first.section_paths["guild_initial"]
        original = target.read_bytes()
        other.data["guild_initial_profiles"][2]["roles"] = [self.roles[-1], "", ""]
        with self.assertRaisesRegex(ValueError, "另一个窗口"):
            other.save_guild_initial_profiles()
        self.assertEqual(target.read_bytes(), original)

    def test_dedicated_empty_selection_wins_over_stale_legacy_shared_file(self):
        config = self.config()
        shared = config.section_paths["team_presets"]
        data = json.loads(shared.read_text(encoding="utf-8"))
        profiles = copy.deepcopy(config.data["guild_initial_profiles"])
        profiles[2]["roles"] = self.roles
        data.update(guild_initial_profiles=profiles, guild_initial_runtime={"stale": True})
        shared.write_text(json.dumps(data), encoding="utf-8")
        reopened = self.config()
        self.assertEqual(reopened.data["guild_initial_profiles"][2]["roles"], ["", "", ""])
        self.assertNotIn("stale", reopened.data["guild_initial_runtime"])


class GuildInitialReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.profiles = ensure_guild_initial_profiles({})
        self.profiles[2].update(roles=[row["name"] for row in guild_initial_roles(3)[:3]], enabled=False)

    def test_release_migrates_old_shared_settings_and_preserves_new_file_precedence(self):
        for dedicated in (False, True):
            with self.subTest(dedicated=dedicated):
                old = copy.deepcopy(self.profiles)
                payloads = {"team_presets.json": {"guild_initial_profiles": old}}
                if dedicated:
                    # A stale team file must not undo an intentional clear.
                    current = copy.deepcopy(self.profiles)
                    current[2]["roles"] = ["", "", ""]
                    payloads[GUILD_INITIAL_CONFIG_FILE] = {"guild_initial_profiles": current}
                before = copy.deepcopy(payloads)
                result, _ = materialize_release_settings(payloads, self.base)
                self.assertEqual(payloads, before)
                expected = current if dedicated else old
                self.assertEqual(result[GUILD_INITIAL_CONFIG_FILE]["guild_initial_profiles"], expected)
                self.assertNotIn("guild_initial_profiles", result["team_presets.json"])

    def test_save_export_relocate_and_reopen_keeps_choices_and_detects_package_loss(self):
        source = self.base / "source"
        source.mkdir()
        config = app.ConfigManager(source / "liming_maze_config.json")
        config.data["guild_initial_profiles"] = copy.deepcopy(self.profiles)
        config.save_guild_initial_profiles()
        originals = {file: file.read_bytes() for file in (source / "config").glob("*.json")}
        client = self.base / "moved client"
        for name in ("adb/adb.exe", "priwiki_character_names.json"):
            resource = client / name
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.touch()
        # The empty test source has no image references or live database.
        report = export_release_config(source, client)
        self.assertEqual(report["guild_initial_selected_roles"], 3)
        for file, content in originals.items():
            self.assertEqual(file.read_bytes(), content)
        reopened = app.ConfigManager(client / "liming_maze_config.json")
        self.assertEqual(reopened.data["guild_initial_profiles"], self.profiles)
        target = client / "config" / GUILD_INITIAL_CONFIG_FILE
        payload = json.loads(target.read_text(encoding="utf-8"))
        payload["guild_initial_profiles"][2]["roles"] = ["", "", ""]
        target.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "第7页.*不一致"):
            validate_release_config(client)
        target.unlink()
        with self.assertRaisesRegex(ValueError, "缺少第7页"):
            validate_release_config(client)

    def test_release_keeps_custom_character_names_in_guild_selections(self):
        source = self.base / "source"
        directory = source / "config"
        directory.mkdir(parents=True)
        self.profiles[2]["roles"][0] = "自定义胡桃"
        (directory / "role_weights.json").write_text(json.dumps({
            "roles": [{"unit_id": "1021", "name": "自定义胡桃"}]}), encoding="utf-8")
        (directory / GUILD_INITIAL_CONFIG_FILE).write_text(json.dumps({
            "guild_initial_profiles": self.profiles}), encoding="utf-8")
        client = self.base / "client"
        for name in ("adb/adb.exe", "priwiki_character_names.json"):
            resource = client / name
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.touch()
        self.assertEqual(export_release_config(source, client)["guild_initial_selected_roles"], 3)
        target = client / "config" / GUILD_INITIAL_CONFIG_FILE
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["guild_initial_profiles"], self.profiles)
        # Exporting again records the new choice rather than treating the old
        # export manifest as the authoritative source for this new build.
        self.profiles[2]["roles"] = ["", "", ""]
        (directory / GUILD_INITIAL_CONFIG_FILE).write_text(json.dumps({
            "guild_initial_profiles": self.profiles}), encoding="utf-8")
        self.assertEqual(export_release_config(source, client)["guild_initial_selected_roles"], 0)
        self.assertEqual(validate_release_config(client)["guild_initial_selected_roles"], 0)


if __name__ == "__main__":
    unittest.main()
