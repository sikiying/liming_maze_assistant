"""Portable formation export and safe installation use temporary clients only."""
import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from battle_analysis_client import install_client_presets, write_export_bundle
from preset_sync import validate_presets


UNITS = [100101, 100201, 100301, 100401, 100501, 100601, 100701, 100801]


def formation(tid="analysis_first", name="火｜物理｜测试关卡｜10.00秒", *, required=None, groups=None):
    required = UNITS[:2] if required is None else required
    groups = [(UNITS[2:7], 3)] if groups is None else groups
    team = {"id": tid, "name": name, "enabled": True, "kind": "EX对策", "ex_stage": "测试关卡",
            "required_roles": [f"服务器旧名{unit}" for unit in required],
            "min_required_role_count": len(required), "profession_minimums": {},
            "selection_groups": [{"roles": [f"服务器旧名{unit}" for unit in units], "take_count": take}
                                 for units, take in groups]}
    manifest = {"requiredUnitIds": required,
                "selectionGroups": [{"unitIds": units, "take_count": take} for units, take in groups]}
    return team, manifest


def result_for(*formations):
    if not formations:
        formations = (formation(),)
    return {"payload": {"schemaVersion": 1, "preset_teams": [team for team, _ in formations]},
            "manifest": {"schemaVersion": 1, "presets": {team["id"]: entry for team, entry in formations}},
            "rows": [{"medianSeconds": 10.0}]}


def local_team(tid="team_manual", name="人工阵容"):
    return {"id": tid, "name": name, "enabled": True, "kind": "通用", "ex_stage": "",
            "required_roles": [], "min_required_role_count": 0, "profession_minimums": {},
            "selection_groups": [{"roles": ["客户端角色1"], "take_count": 5}],
            "locally_supported_metadata": {"preserve": True}}


class ClientPresetInstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client = self.root / "client"
        self.config = self.client / "config"
        self.config.mkdir(parents=True)
        self.roles_path = self.config / "role_weights.json"
        self.path = self.config / "team_presets.json"
        self.roles = [{"db_unit_id": unit, "unit_id": str(unit // 100), "name": f"客户端角色{index}"}
                      for index, unit in enumerate(UNITS, 1)]
        self.write_roles()
        self.original = {"preset_teams": [local_team()],
                         "preset_team_runtime": {"manual_team_id": "team_manual", "current_ex_stage": "保留关卡"},
                         "preset_sync": {"sources": {"existing": {"revision": "keep"}}},
                         "guild_initial_profiles": [{"id": "guild-profile", "name": "公会队伍"}],
                         "guild_initial_runtime": {"manual_profile_id": "guild-profile"},
                         "other_local_settings": {"test": [1, 2]}}
        self.path.write_text(json.dumps(self.original, ensure_ascii=False, indent=3), encoding="utf-8")
        self.original_bytes = self.path.read_bytes()

    def write_roles(self):
        self.roles_path.write_text(json.dumps({"roles": self.roles}, ensure_ascii=False), encoding="utf-8")

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_client_names_are_remapped_by_full_unit_id_and_every_other_setting_survives(self):
        source = result_for()
        untouched = copy.deepcopy(source)
        installed = install_client_presets(source, self.client)
        saved = self.read()
        incoming = saved["preset_teams"][0]
        self.assertEqual(incoming["required_roles"], ["客户端角色1", "客户端角色2"])
        self.assertEqual(incoming["selection_groups"][0]["roles"], [f"客户端角色{i}" for i in range(3, 8)])
        self.assertEqual(saved["preset_teams"][1], self.original["preset_teams"][0])
        self.assertEqual({key: value for key, value in saved.items() if key != "preset_teams"},
                         {key: value for key, value in self.original.items() if key != "preset_teams"})
        self.assertEqual((installed["added"], installed["updated"], installed["count"], installed["total_count"]), (1, 0, 1, 2))
        self.assertTrue(installed["requires_restart"])
        self.assertEqual(installed["backup"].read_bytes(), self.original_bytes)
        self.assertEqual(installed["backup"].parent, self.config / "backups")
        self.assertEqual(source, untouched)
        self.assertFalse((self.config / "formation_manifest.json").exists())
        validate_presets(saved)

    def test_config_directory_is_accepted_and_missing_preset_file_is_created_minimally(self):
        self.path.unlink()
        installed = install_client_presets(result_for(), self.config)
        self.assertEqual(set(self.read()), {"preset_teams"})
        self.assertEqual(installed["path"], self.path)
        self.assertIsNone(installed["backup"])

    def test_repeated_install_updates_stable_id_without_duplication_and_keeps_speed_order(self):
        fast = formation("analysis_fast", "快阵容")
        slow = formation("analysis_slow", "慢阵容")
        install_client_presets(result_for(slow), self.client)
        before_second = self.path.read_bytes()
        installed = install_client_presets(result_for(fast, slow), self.client)
        self.assertEqual([team["id"] for team in self.read()["preset_teams"]],
                         ["analysis_fast", "analysis_slow", "team_manual"])
        self.assertEqual((installed["added"], installed["updated"]), (1, 1))
        self.assertEqual(installed["backup"].read_bytes(), before_second)
        self.assertEqual(len(list((self.config / "backups").glob("*.json"))), 2)

    def test_missing_nonessential_candidates_are_removed_and_reported(self):
        self.roles = [role for role in self.roles if role["db_unit_id"] != UNITS[6]]
        self.write_roles()
        installed = install_client_presets(result_for(), self.client)
        group = self.read()["preset_teams"][0]["selection_groups"][0]
        self.assertEqual((len(group["roles"]), group["take_count"]), (4, 3))
        self.assertEqual(installed["removed_candidate_count"], 1)
        self.assertEqual(installed["removed_candidates"][0]["missing_unit_ids"], [UNITS[6]])

    def test_missing_core_skips_only_that_formation_without_lowering_its_threshold(self):
        unavailable = formation("analysis_missing", "必要缺失", required=[999901, UNITS[1]])
        installed = install_client_presets(result_for(unavailable, formation()), self.client)
        self.assertEqual(installed["count"], 1)
        self.assertEqual(installed["skipped_count"], 1)
        self.assertEqual(installed["skipped"][0]["missing_unit_ids"], [999901])
        self.assertEqual(self.read()["preset_teams"][0]["min_required_role_count"], 2)
        self.assertNotIn("analysis_missing", [team["id"] for team in self.read()["preset_teams"]])

    def test_empty_core_and_multiple_selection_groups_are_supported(self):
        no_core = formation("analysis_no_core", "无必要角色", required=[], groups=[(UNITS[:6], 5)])
        many_groups = formation("analysis_groups", "两个选择框", required=UNITS[:1],
                                groups=[(UNITS[1:4], 2), (UNITS[4:7], 2)])
        installed = install_client_presets(result_for(no_core, many_groups), self.client)
        self.assertEqual(installed["count"], 2)
        self.assertEqual(self.read()["preset_teams"][0]["required_roles"], [])
        self.assertEqual([group["take_count"] for group in self.read()["preset_teams"][1]["selection_groups"]], [2, 2])

    def test_no_usable_formation_preserves_source_and_creates_no_backup(self):
        for case, source in (
            ("required missing", result_for(formation(required=[999901, UNITS[1]]))),
            ("group too small", result_for(formation(groups=[([999901, 999902, UNITS[2]], 3)]))),
            ("fixed lineup", result_for(formation(groups=[(UNITS[2:5], 3)]))),
        ):
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, "没有可直接使用"):
                install_client_presets(source, self.client)
            self.assertEqual(self.path.read_bytes(), self.original_bytes)
            self.assertFalse((self.config / "backups").exists())

    def test_pruning_cannot_reduce_flexible_formation_to_fixed_five(self):
        self.roles = [role for role in self.roles if role["db_unit_id"] not in (UNITS[5], UNITS[6])]
        self.write_roles()
        with self.assertRaisesRegex(ValueError, "退化为固定五人"):
            install_client_presets(result_for(), self.client)
        self.assertEqual(self.path.read_bytes(), self.original_bytes)

    def test_same_name_different_id_is_not_allowed_to_replace_manual_formation(self):
        with self.assertRaisesRegex(ValueError, "重名但 ID 不同"):
            install_client_presets(result_for(formation(name=" 人工阵容 ")), self.client)
        self.assertEqual(self.path.read_bytes(), self.original_bytes)
        self.assertFalse((self.config / "backups").exists())

    def test_server_directory_and_short_icon_id_fallback_are_rejected(self):
        server = self.root / "server"
        server.mkdir()
        (server / "role_weights.json").write_text(json.dumps({"roles": self.roles}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "config/role_weights.json"):
            install_client_presets(result_for(), server)
        self.roles[0].pop("db_unit_id")
        self.write_roles()
        with self.assertRaisesRegex(ValueError, "没有可直接使用"):
            install_client_presets(result_for(), self.client)
        self.assertFalse((server / "team_presets.json").exists())
        self.assertEqual(self.path.read_bytes(), self.original_bytes)

    def test_different_full_unit_variants_never_collapse_to_same_icon_id(self):
        self.roles.append({"db_unit_id": 100102, "unit_id": "1001", "name": "角色甲另一形态"})
        self.write_roles()
        item = formation(required=[100102, UNITS[1]])
        install_client_presets(result_for(item), self.client)
        self.assertEqual(self.read()["preset_teams"][0]["required_roles"][0], "角色甲另一形态")

    def test_malformed_manifest_and_invalid_existing_schema_are_rejected_before_backup(self):
        source = result_for()
        source["manifest"]["presets"]["analysis_first"]["selectionGroups"][0]["take_count"] = 2
        with self.assertRaisesRegex(ValueError, "人数与清单不一致"):
            install_client_presets(source, self.client)
        broken = copy.deepcopy(self.original)
        broken["preset_teams"][0]["kind"] = "boss"
        self.path.write_text(json.dumps(broken), encoding="utf-8")
        broken_bytes = self.path.read_bytes()
        with self.assertRaises(ValueError):
            install_client_presets(result_for(), self.client)
        self.assertEqual(self.path.read_bytes(), broken_bytes)
        self.assertFalse((self.config / "backups").exists())

    def test_duplicate_candidate_names_cannot_fake_substitution_choices(self):
        self.roles[5]["name"] = self.roles[4]["name"]
        self.roles[6]["name"] = self.roles[4]["name"]
        self.write_roles()
        with self.assertRaisesRegex(ValueError, "退化为固定五人"):
            install_client_presets(result_for(), self.client)
        self.assertEqual(self.path.read_bytes(), self.original_bytes)

    def test_replace_failure_preserves_original_exact_backup_and_cleans_temporary(self):
        with patch("battle_analysis_client.os.replace", side_effect=OSError("模拟替换失败")):
            with self.assertRaisesRegex(OSError, "模拟替换失败"):
                install_client_presets(result_for(), self.client)
        self.assertEqual(self.path.read_bytes(), self.original_bytes)
        backups = list((self.config / "backups").glob("*.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), self.original_bytes)
        self.assertEqual(list(self.config.glob("*.tmp")), [])

    def test_source_changed_during_preparation_is_not_overwritten(self):
        changed = self.original_bytes + b"\n"
        def source_changed(_descriptor):
            self.path.write_bytes(changed)
        with patch("battle_analysis_client.os.fsync", side_effect=source_changed):
            with self.assertRaisesRegex(ValueError, "导入期间已被修改"):
                install_client_presets(result_for(), self.client)
        self.assertEqual(self.path.read_bytes(), changed)
        self.assertFalse((self.config / "backups").exists())
        self.assertEqual(list(self.config.glob("*.tmp")), [])

    def test_failure_saving_backup_keeps_source_and_existing_backups(self):
        backups = self.config / "backups"
        backups.mkdir()
        prior = backups / "old.json"
        prior.write_bytes(b"previous backup")
        original_open = Path.open
        def fail_backup_open(path, *args, **kwargs):
            if path.parent == backups and path != prior:
                raise OSError("模拟备份失败")
            return original_open(path, *args, **kwargs)
        with patch("battle_analysis_client.Path.open", new=fail_backup_open):
            with self.assertRaisesRegex(OSError, "模拟备份失败"):
                install_client_presets(result_for(), self.client)
        self.assertEqual(self.path.read_bytes(), self.original_bytes)
        self.assertEqual(prior.read_bytes(), b"previous backup")
        self.assertEqual(list(self.config.glob("*.tmp")), [])

    def test_real_client_uses_common_core_and_disjoint_candidate_groups_to_select_five(self):
        from liming_maze_assistant import DecisionEngine, RoleMatch

        source = result_for(formation(required=UNITS[:1],
                                      groups=[(UNITS[1:4], 2), (UNITS[4:8], 2)]))
        install_client_presets(source, self.client)
        teams = self.read()["preset_teams"][:1]
        roles = [{**role, "profession": "输出", "weight": index}
                 for index, role in enumerate(self.roles, 1)]
        engine = object.__new__(DecisionEngine)
        engine.cfg = SimpleNamespace(data={"roles": roles, "preset_teams": teams,
            "preset_team_runtime": {"current_ex_stage": "测试关卡", "manual_team_id": ""}})
        engine.role_total_score = lambda role: role["weight"]
        available = [RoleMatch(role["name"], "火", "输出", role["weight"], role["weight"], .99, (0, 0))
                     for role in roles]
        matched = engine.get_matching_ex_counter_team("测试关卡", available)
        self.assertIs(matched, teams[0])
        self.assertIs(engine.get_active_preset_team(available), teams[0])
        selected = engine.select_preset_lineup(available, matched)
        self.assertEqual([item["role"].name for item in selected],
                         ["客户端角色1", "客户端角色4", "客户端角色3", "客户端角色8", "客户端角色7"])
        self.assertEqual(len({item["role"].name for item in selected}), 5)
        # Owning a different pool can choose alternatives without changing the
        # file, while always retaining its common core.
        alternate = [role for role in available if role.name not in ("客户端角色4", "客户端角色8")]
        selected_alternate = engine.select_preset_lineup(alternate, matched)
        self.assertEqual(len(selected_alternate), 5)
        self.assertEqual(selected_alternate[0]["role"].name, "客户端角色1")
        self.assertNotEqual([item["role"].name for item in selected],
                            [item["role"].name for item in selected_alternate])
        self.assertIsNone(engine.get_matching_ex_counter_team("其他关卡", available))
        self.assertIsNone(engine.get_matching_ex_counter_team("测试关卡", available[1:]))
        self.assertIsNone(engine.get_active_preset_team(available[1:]))


class ExportBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.destination = self.root / "export"

    def test_bundle_contains_valid_client_payload_and_separate_unit_manifest(self):
        source = result_for()
        exported = write_export_bundle(source, self.destination)
        payload = json.loads(exported["path"].read_text(encoding="utf-8"))
        manifest = json.loads(exported["manifest_path"].read_text(encoding="utf-8"))
        self.assertEqual(validate_presets(payload), source["payload"]["preset_teams"])
        self.assertEqual(manifest, source["manifest"])
        self.assertEqual(exported["count"], 1)
        self.assertEqual(exported["backups"], [])
        self.assertNotIn("rows", payload)

    def test_existing_bundle_files_have_exact_unique_backups(self):
        first = write_export_bundle(result_for(), self.destination)
        old_files = {key: first[key].read_bytes() for key in ("path", "manifest_path")}
        second = write_export_bundle(result_for(formation(name="更新")), self.destination)
        self.assertEqual(len(second["backups"]), 2)
        self.assertEqual({path.read_bytes() for path in second["backups"]}, set(old_files.values()))
        write_export_bundle(result_for(), self.destination)
        self.assertEqual(len(list((self.destination / "backups").glob("*.json"))), 4)

    def test_bad_payload_or_nonfinite_manifest_creates_no_output_directory(self):
        source = result_for()
        source["payload"]["preset_teams"][0]["selection_groups"] = "bad"
        with self.assertRaises(ValueError):
            write_export_bundle(source, self.destination)
        self.assertFalse(self.destination.exists())
        source = result_for()
        source["manifest"]["invalid"] = float("nan")
        with self.assertRaisesRegex(ValueError, "有效的 JSON"):
            write_export_bundle(source, self.destination)
        self.assertFalse(self.destination.exists())

    def test_single_file_replace_failure_leaves_existing_file_whole(self):
        existing = write_export_bundle(result_for(), self.destination)
        original = existing["path"].read_bytes()
        original_manifest = existing["manifest_path"].read_bytes()
        with patch("battle_analysis_client.os.replace", side_effect=OSError("替换失败")):
            with self.assertRaises(OSError):
                write_export_bundle(result_for(formation(name="新版")), self.destination)
        self.assertEqual(existing["path"].read_bytes(), original)
        self.assertEqual(existing["manifest_path"].read_bytes(), original_manifest)
        self.assertEqual(list(self.destination.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
