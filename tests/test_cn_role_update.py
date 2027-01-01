"""The CN roster update reaches old installs without replacing their role settings."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import battle_analysis
from cn_role_updates import CN_ANALYSIS_UNITS, CN_ROLE_CATALOG_VERSION, merge_cn_role_update
from guild_initial_roles import guild_initial_roles
from liming_maze_assistant import ConfigManager, DecisionEngine


ROOT = Path(__file__).resolve().parents[1]


class CnRoleUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "liming_maze_config.json"
        self.weights = self.root / "config" / "role_weights.json"

    def test_old_split_config_gains_new_cn_roles_and_can_remove_them(self):
        initial = ConfigManager(self.path)
        custom = dict(unit_id="1002", db_unit_id=100201, name="我的优衣", weight=0, templates={"3": "custom.png"})
        payload = json.loads(self.weights.read_bytes())
        del payload["cn_role_catalog_version"]
        payload["roles"] = [custom]
        self.weights.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        guild_file = initial.section_paths["guild_initial"]
        guild_before = guild_file.read_bytes()
        with ThreadPoolExecutor(2) as pool:
            windows = list(pool.map(lambda _: ConfigManager(self.path), range(2)))
        for cfg in windows:
            self.assertEqual(cfg.data["roles"][0], custom)
            self.assertEqual([row["db_unit_id"] for row in cfg.data["roles"]],
                             [100201, 136401, 136301, 137601, 136501])
            engine = object.__new__(DecisionEngine)
            engine.cfg = cfg
            self.assertEqual(engine._role_configs_by_id()[136401]["attr"], "火")
            self.assertEqual(engine._role_configs_by_id()[136301]["attr"], "水")
            for uid in (137601, 136501):
                self.assertEqual(engine._role_configs_by_id()[uid]["attr"], "风")
        saved = json.loads(self.weights.read_bytes())
        seed = json.loads((ROOT / "config/role_weights.json").read_bytes())
        indexed = {r["db_unit_id"]: r for r in seed["roles"]}
        additions = [indexed[uid] for uid in (136401, 136301, 137601, 136501)]
        self.assertEqual(saved, {**payload, "roles": [custom, *additions], "cn_role_catalog_version": CN_ROLE_CATALOG_VERSION})
        self.assertEqual(guild_file.read_bytes(), guild_before)
        for role in additions:
            for star in ("1", "3"):
                self.assertTrue((ROOT / role["templates"][star].replace("\\", "/")).is_file())
        del windows[0].data["roles"][1:]
        windows[0].save()
        self.assertEqual(ConfigManager(self.path).data["roles"], [custom])

    def test_previous_catalog_does_not_restore_removed_yui_or_override_custom_misora(self):
        for custom in (False, True):
            rows = [dict(db_unit_id=100201, name="常服优衣")]
            if custom:
                rows.append(dict(unit_id="1363", name="自定义美空", weight=0))
            payload = {"roles": rows, "cn_role_catalog_version": 202611301950}
            self.assertTrue(merge_cn_role_update(payload))
            self.assertFalse(merge_cn_role_update(payload))
            self.assertEqual([r["db_unit_id"] for r in rows], [100201, 136301, 137601, 136501])
            self.assertEqual(rows[1]["name"], "自定义美空" if custom else "美空（圣诞节）")
            self.assertEqual(rows[1]["weight"], 0 if custom else 50)
            self.assertEqual(rows[1]["profession"], "增益")
            for guild in range(1, 11):
                self.assertNotIn("1363", {r["unit_id"] for r in guild_initial_roles(guild, rows)})

    def test_december_upgrade_only_adds_new_units_and_respects_existing_customization(self):
        custom = dict(unit_id="1376", name="自定义向导", weight=0, templates={"3": "guide.png"})
        rows = [dict(db_unit_id=100201), custom.copy()]
        payload = {"roles": rows, "cn_role_catalog_version": 202612111851}
        self.assertTrue(merge_cn_role_update(payload))
        self.assertEqual(payload["cn_role_catalog_version"], 202612311604)
        self.assertEqual([row["db_unit_id"] for row in rows], [100201, 137601, 136501])
        self.assertEqual({key: rows[1][key] for key in custom}, custom)
        self.assertEqual(rows[1]["profession"], "增益")
        self.assertEqual(rows[2]["profession"], "坦克")
        rows.pop()
        self.assertFalse(merge_cn_role_update(payload))
        self.assertEqual(len(rows), 2)

    def test_new_units_are_in_their_cn_initial_guild_pools(self):
        for uid, name, expected in ((137601, "可可萝（向导幼君）", 1), (136501, "静流（新年）", 5)):
            pools = [guild for guild in range(1, 11) for r in guild_initial_roles(guild, [])
                     if r["db_unit_id"] == uid and r["name"] == name]
            self.assertEqual(pools, [expected])

    def test_legacy_existing_variant_retains_name_weight_and_templates(self):
        custom = dict(unit_id="1364", name="我的圣优", weight=0,
                      profession="辅助", aliases="圣优", templates={"3": "my-yui.png"})
        self.path.write_text(json.dumps({"roles": [custom]}, ensure_ascii=False), encoding="utf-8")
        cfg = ConfigManager(self.path)
        self.assertEqual(len(cfg.data["roles"]), 1)
        row = cfg.data["roles"][0]
        self.assertEqual(row["db_unit_id"], 136401)
        for key, expected in custom.items():
            self.assertEqual(row[key], expected)
        self.assertEqual(json.loads(self.weights.read_bytes())["cn_role_catalog_version"], CN_ROLE_CATALOG_VERSION)
        for guild in range(1, 11):
            members = {r["unit_id"]: r["name"] for r in guild_initial_roles(guild, cfg.data["roles"])}
            self.assertEqual("1364" in members, guild == 2)
            self.assertNotIn("1363", members)
            if guild == 2:
                self.assertEqual(members["1364"], custom["name"])

    def test_custom_name_only_record_is_recognized_as_the_existing_variant(self):
        payload = {"roles": [{"name": "优衣(圣诞节)", "weight": 85}]}
        self.assertTrue(merge_cn_role_update(payload))
        self.assertFalse(merge_cn_role_update(payload))
        self.assertEqual(len(payload["roles"]), 1)
        self.assertEqual(payload["roles"][0]["name"], "优衣(圣诞节)")
        self.assertEqual(payload["roles"][0]["weight"], 85)
        self.assertEqual(payload["roles"][0]["db_unit_id"], 136401)

    def test_empty_and_handbuilt_rosters_remain_intact_on_upgrade(self):
        initial = ConfigManager(self.path)
        for rows in ([], [{"name": "自选角色", "unit_id": "1002", "weight": 80}]):
            with self.subTest(rows=rows):
                self.weights.write_text(json.dumps({"roles": rows}), encoding="utf-8")
                before = self.weights.read_bytes()
                self.assertEqual(ConfigManager(initial.path).data["roles"], rows)
                self.assertEqual(self.weights.read_bytes(), before)

    def test_analysis_adds_missing_cn_data_to_old_default_catalog_and_preserves_custom_entry(self):
        catalog_file = self.root / "config/battle_analysis_units.json"
        catalog_file.parent.mkdir()
        units = {"100201": {"name": "常服优衣", "attribute": "光", "attackType": "magic", "profession": "治疗"}}
        with patch.object(battle_analysis, "__file__", str(self.root / "battle_analysis.py")):
            for existing in (False, True):
                if existing:
                    units["136401"] = dict(name="自定义名称", attribute="光", attackType="magic", profession="治疗")
                catalog_file.write_text(json.dumps({"schemaVersion": 1, "units": units}), encoding="utf-8")
                store = battle_analysis.AnalysisStore(self.root / "records.db")
                expected = units.get("136401", CN_ANALYSIS_UNITS[136401])
                self.assertEqual(store.names[136401], expected["name"])
                self.assertEqual(store.unit_catalog[136401], {k: v for k, v in expected.items() if k != "name"})
                self.assertEqual(store.names[136301], "美空（圣诞节）")
                self.assertEqual(store.unit_catalog[136301], dict(attribute="水", attackType="magic", profession="增益"))
                self.assertEqual(store.unit_catalog[137601], dict(attribute="风", attackType="magic", profession="增益"))
                self.assertEqual(store.unit_catalog[136501], dict(attribute="风", attackType="physical", profession="坦克"))
                self.assertEqual(json.loads(catalog_file.read_bytes())["units"], units)
        portable = json.loads((ROOT / "config/battle_analysis_units.json").read_bytes())
        self.assertEqual(portable["units"]["136401"], CN_ANALYSIS_UNITS[136401])
        self.assertEqual(portable["units"]["136301"], CN_ANALYSIS_UNITS[136301])
        for uid in (137601, 136501):
            self.assertEqual(portable["units"][str(uid)], CN_ANALYSIS_UNITS[uid])
        latest = next(item for item in portable["source"]["supplementalSources"] if 137601 in item["unitIds"])
        self.assertEqual(latest["unitIds"], [137601, 136501])
        self.assertEqual(latest["database"], "priconne_cn_202612311604.db")
        added = next(item for item in portable["source"]["supplementalSources"] if 136301 in item["unitIds"])
        self.assertEqual(added["database"], "priconne_cn_202612111851.db")
        source = next(item for item in portable["source"]["supplementalSources"] if item.get("region") == "cn")
        self.assertEqual(source["database"], "priconne_cn_202611301950.db")
        self.assertEqual(source["unitIds"], [136401])


if __name__ == "__main__":
    unittest.main()
