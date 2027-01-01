"""Catalog-based team classification without requiring game or server data."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from battle_analysis import AnalysisStore


def unit(attribute="火", attack="physical", profession="输出"):
    return {"name": "测试角色", "attribute": attribute,
            "attackType": attack, "profession": profession}


def battle(key, units, *, quest=990001, machine="a", success=True, seconds=10):
    return {"recordId": key, "kind": "ex", "questId": quest,
            "stageName": "同名测试关卡", "machineId": machine,
            "success": success, "durationSeconds": seconds,
            "team": [{"unitId": identifier} for identifier in units]}


class BattleAnalysisClassificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.catalog_path = self.base / "units.json"
        self.catalog = {
            910001: unit(),
            910002: unit(profession="破防"),
            910003: unit(profession="增益"),
            910004: unit("水", "unknown", "坦克"),
            910005: unit("风", "unknown", "治疗"),
            920001: unit("水", "magic"),
            920002: unit("水", "magic", "充能"),
            920003: unit("水", "magic", "弱体"),
            920004: unit("光", "physical", "坦克"),
            920005: unit("暗", "physical", "治疗"),
        }
        self.physical = [910001, 910002, 910003, 910004, 910005]
        self.magic = [920001, 920002, 920003, 920004, 920005]
        self.write_catalog()
        self.store = AnalysisStore(self.base / "cache.sqlite3", self.catalog_path)
        self.addCleanup(self.store.close)

    def write_catalog(self):
        self.catalog_path.write_text(json.dumps({"schemaVersion": 1, "units": self.catalog}), encoding="utf-8")

    def reload_store(self):
        self.write_catalog()
        self.store = AnalysisStore(self.base / "cache.sqlite3", self.catalog_path)
        return self.store

    def test_only_tank_and_healer_are_excluded_from_damage(self):
        self.assertEqual(self.store.classify_team(self.physical, True), ("火", "物理"))
        self.assertEqual(self.store.classify_team(self.magic, True), ("水", "法术"))
        # Every other profession, including all support professions, takes part.
        for profession in ("输出", "破防", "增益", "弱体", "充能", "干扰"):
            with self.subTest(profession=profession):
                self.catalog[910003] = unit(attack="magic", profession=profession)
                store = self.reload_store()
                self.assertEqual(store.classify_team(self.physical, True), ("火", "混合"))
        self.catalog[910003] = unit(attack="unknown", profession="增益")
        self.assertEqual(self.reload_store().classify_team(self.physical, True), ("火", "未知类型"))

    def test_attribute_majority_requires_at_least_three_of_five(self):
        self.assertEqual(self.store.classify_team(self.physical, True)[0], "火")
        self.catalog[910003]["attribute"] = "水"
        self.assertEqual(self.reload_store().classify_team(self.physical, True)[0], "混合属性")
        self.catalog[910005]["attribute"] = "水"
        self.assertEqual(self.reload_store().classify_team(self.physical, True)[0], "水")
        self.catalog[910004]["attribute"] = "火"
        self.catalog[910005]["attribute"] = "火"
        self.catalog[910003]["attribute"] = "火"
        self.assertEqual(self.reload_store().classify_team(self.physical, True)[0], "火")

    def test_missing_attribute_and_attack_metadata_are_independent(self):
        self.catalog[910005].pop("attribute")
        self.assertEqual(self.reload_store().classify_team(self.physical, True), ("未知属性", "物理"))
        self.catalog[910001]["attackType"] = "unknown"
        self.assertEqual(self.reload_store().classify_team(self.physical, True), ("未知属性", "未知类型"))

    def test_unknown_profession_blocks_damage_even_for_other_known_members(self):
        self.catalog[910005]["profession"] = ""
        self.assertEqual(self.reload_store().classify_team(self.physical, True), ("火", "未知类型"))
        self.catalog[910005]["profession"] = "新职业"
        self.assertEqual(self.reload_store().classify_team(self.physical, True), ("火", "未知类型"))

    def test_incomplete_duplicate_or_missing_units_do_not_become_known(self):
        cases = [(self.physical, False), (self.physical[:4], True),
                 (self.physical + [920001], True), ([910001] * 5, True),
                 (self.physical[:4] + [None], True), ([], False)]
        for team, complete in cases:
            with self.subTest(team=team, complete=complete):
                self.assertEqual(self.store.classify_team(team, complete), ("未知属性", "未知类型"))
        self.assertEqual(self.store.classify_team(self.physical[:4] + [999999], True),
                         ("未知属性", "未知类型"))

    def test_all_tank_healer_team_has_no_participants(self):
        for index, identifier in enumerate(self.physical):
            self.catalog[identifier]["profession"] = "坦克" if index % 2 else "治疗"
            self.catalog[identifier].pop("attackType")
        self.assertEqual(self.reload_store().classify_team(self.physical, True), ("火", "无参判角色"))

    def test_missing_or_invalid_catalog_never_infers_values(self):
        self.store.import_records([battle("one", self.physical)])
        for content in (None, "not json", '{"schemaVersion":2,"units":{}}', '[]'):
            with self.subTest(content=content):
                if self.catalog_path.exists():
                    self.catalog_path.unlink()
                if content is not None:
                    self.catalog_path.write_text(content, encoding="utf-8")
                store = AnalysisStore(self.store.path, self.catalog_path)
                self.assertEqual(store.classify_team(self.physical, True), ("未知属性", "未知类型"))
                result = store.analyze(min_count=1)
                self.assertEqual(result["summary"]["withTeam"], 1)
                self.assertEqual(result["classifications"][0]["attribute"], "未知属性")

    def test_existing_cache_uses_catalog_when_reopened_without_reimport(self):
        empty_path = self.base / "not-yet-present.json"
        original = AnalysisStore(self.store.path, empty_path)
        original.import_records([battle("one", self.physical)])
        self.assertEqual(original.analyze(min_count=1)["classifications"][0]["damageType"], "未知类型")
        reopened = AnalysisStore(original.path, self.catalog_path)
        self.assertEqual(reopened.count(), 1)
        self.assertEqual(reopened.analyze(min_count=1)["classifications"][0]["damageType"], "物理")
        self.catalog[910003]["attackType"] = "magic"
        self.assertEqual(self.reload_store().analyze(min_count=1)["classifications"][0]["damageType"], "混合")

    def test_packaged_catalog_precedes_source_fallback(self):
        packaged = self.base / "packaged"
        (packaged / "config").mkdir(parents=True)
        packaged_path = packaged / "config" / "battle_analysis_units.json"
        alternate = {str(identifier): dict(entry, attribute="暗") for identifier, entry in self.catalog.items()}
        packaged_path.write_text(json.dumps({"schemaVersion": 1, "units": alternate}), encoding="utf-8")
        with patch("battle_analysis.sys.frozen", True, create=True), patch("battle_analysis.sys.executable", str(packaged / "program.exe")):
            store = AnalysisStore(self.base / "packaged-cache.sqlite3")
            self.assertEqual(store.classify_team(self.physical, True), ("暗", "物理"))

    def test_filters_recalculate_all_statistics_and_denominators(self):
        self.store.import_records([
            battle("fire-a", self.physical, seconds=10),
            battle("fire-b", self.physical, quest=990002, machine="b", seconds=20),
            battle("fire-failed", self.physical, success=False),
            battle("fire-pending", self.physical, success=None),
            battle("water", self.magic, machine="c"),
            battle("partial", self.physical[:3]),
            battle("empty", []),
        ])
        result = self.store.analyze(min_count=1, attribute="火", damage_type="物理")
        self.assertEqual(result["summary"], {
            "total": 4, "success": 2, "failed": 1, "unknown": 1,
            "withTeam": 2, "completeTeams": 2, "missingTeam": 0, "machines": 2, "stages": 2})
        for key in ("roles", "pairs", "triples", "teams"):
            self.assertTrue(result[key])
            self.assertTrue(all(row["count"] == 2 and row["share"] == 1 for row in result[key]))
        self.assertTrue(result["crossStage"])
        self.assertTrue(all(row["share"] == 1 for row in result["crossStage"]))
        self.assertEqual([row["share"] for row in result["classifications"]], [0.5, 0.5])
        by_stage = self.store.analyze(min_count=1, attribute="火", damage_type="物理", stage="ex:quest:990002")
        self.assertEqual(by_stage["summary"]["total"], 1)
        self.assertEqual(by_stage["roles"][0]["share"], 1)
        self.assertEqual(by_stage["classifications"][0]["share"], 1)
        self.assertEqual(self.store.analyze(min_count=1, attribute="水", damage_type="物理")["summary"]["total"], 0)

    def test_classification_groups_are_exclusive_and_keep_quest_ids(self):
        # A changed tank creates a second full lineup with the same category.
        other_physical = self.physical[:-1] + [920005]
        self.store.import_records([
            battle("one", self.physical, seconds=10),
            battle("two", self.physical, machine="b", seconds=30),
            battle("three", other_physical, seconds=20),
            battle("other-quest", self.physical, quest=990002, seconds=40),
            battle("water", self.magic),
            battle("partial", self.physical[:2]),
            battle("failed", self.physical, success=False),
            battle("empty", []),
        ])
        result = self.store.analyze(min_count=1)
        rows = result["classifications"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(row["count"] for row in rows), result["summary"]["withTeam"])
        self.assertAlmostEqual(sum(row["share"] for row in rows), 1)
        self.assertEqual([(row["attribute"], row["damageType"], row["stage"]) for row in rows], [
            ("火", "物理", "ex:quest:990001"), ("火", "物理", "ex:quest:990002"),
            ("水", "法术", "ex:quest:990001"), ("未知属性", "未知类型", "ex:quest:990001")])
        first = rows[0]
        self.assertEqual((first["count"], first["teams"], first["machines"], first["stages"]), (3, 2, 2, 1))
        self.assertEqual(first["medianSeconds"], 20)
        self.assertEqual(first["label"], first["stageLabel"])
        self.assertEqual(rows[1]["count"], 1)
        self.assertEqual(rows[-1]["teams"], 0)

    def test_classification_thresholds_use_filtered_successful_team_total(self):
        self.store.import_records([battle("one", self.physical), battle("two", self.physical),
                                   battle("three", self.magic)])
        self.assertEqual(len(self.store.analyze(min_count=2)["classifications"]), 1)
        self.assertEqual(self.store.analyze(min_count=1, min_share=0.7)["classifications"], [])
        result = self.store.analyze(min_count=1, min_share=0.7, attribute="水")
        self.assertEqual(len(result["classifications"]), 1)
        self.assertEqual(result["classifications"][0]["share"], 1)


if __name__ == "__main__":
    unittest.main()
