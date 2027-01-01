"""Validate the portable public catalog without requiring the game database."""
import json
from pathlib import Path
import unittest

from role_professions import normalize_role_profession


ROOT = Path(__file__).resolve().parents[1]


class BattleAnalysisCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(
            (ROOT / "config" / "battle_analysis_units.json").read_text(encoding="utf-8")
        )
        cls.units = cls.catalog["units"]

    def test_catalog_schema_and_public_source(self):
        self.assertEqual(self.catalog["schemaVersion"], 1)
        source = self.catalog["source"]
        self.assertEqual(source["database"], "jp10065700.db")
        self.assertNotIn("/", source["database"])
        self.assertNotIn("\\", source["database"])
        self.assertTrue({"unit_data", "unit_talent", "unit_role_data", "unit_rarity"}
                        .issubset(source["tables"]))
        self.assertEqual(set(source["fields"]),
                         {"unitId", "name", "attribute", "attackType", "profession"})
        professions = {"输出", "破防", "增益", "弱体", "充能", "治疗", "坦克", "干扰", "unknown"}
        for key, unit in self.units.items():
            with self.subTest(unit=key):
                self.assertTrue(key.isdigit())
                self.assertTrue(100000 <= int(key) < 200000)
                self.assertEqual(set(unit), {"name", "attribute", "attackType", "profession"})
                self.assertTrue(isinstance(unit["name"], str) and unit["name"].strip())
                self.assertIn(unit["attribute"], {"火", "水", "风", "光", "暗", "unknown"})
                self.assertIn(unit["attackType"], {"physical", "magic", "unknown"})
                self.assertIn(unit["profession"], professions)

    def test_all_five_attributes_follow_main_assistant_mapping(self):
        self.assertEqual(self.catalog["source"]["attributeMap"],
                         {"1": "火", "2": "水", "3": "风", "4": "光", "5": "暗"})
        expected = {"100101": "火", "181201": "水", "100301": "风",
                    "100201": "光", "100601": "暗"}
        for key, attribute in expected.items():
            with self.subTest(unit=key):
                self.assertEqual(self.units[key]["attribute"], attribute)

    def test_attack_type_and_excluded_profession_examples(self):
        self.assertEqual(self.catalog["source"]["attackTypeMap"],
                         {"1": "physical", "2": "magic"})
        expected = {
            "100101": ("physical", "输出"),
            "100301": ("physical", "破防"),
            "100201": ("magic", "治疗"),
            "100601": ("magic", "弱体"),
            "100701": ("physical", "坦克"),
        }
        for key, values in expected.items():
            with self.subTest(unit=key):
                unit = self.units[key]
                self.assertEqual((unit["attackType"], unit["profession"]), values)

    def test_configured_roles_are_covered_without_guessing_variants(self):
        roles = json.loads((ROOT / "config" / "role_weights.json").read_text(encoding="utf-8-sig"))["roles"]
        self.assertGreaterEqual(len(self.units), len(roles))
        for role in roles:
            key = str(role["db_unit_id"])
            with self.subTest(unit=key):
                self.assertIn(key, self.units)
                self.assertEqual(self.units[key]["attribute"], role["attr"])
                self.assertEqual(self.units[key]["profession"], normalize_role_profession(role["profession"]))
        self.assertIn("100101", self.units)
        self.assertNotIn("1001", self.units)
        self.assertNotIn("100111", self.units)
        # Summons, story NPCs and the special Djeeta row lack playable rarity data.
        self.assertNotIn("407001", self.units)
        self.assertNotIn("900201", self.units)
        self.assertNotIn("170101", self.units)

    def test_new_units_keep_exact_supplemental_database_provenance(self):
        source = self.catalog['source']['supplementalSources'][0]
        self.assertEqual(source['database'], 'jp10066500.db')
        self.assertEqual(source['unitIds'], [136001, 136201, 137401])
        expected = {
            '136001': ('火', 'physical', '充能'),
            '136201': ('火', 'physical', '增益'),
            '137401': ('光', 'magic', '破防'),
        }
        for key, values in expected.items():
            with self.subTest(unit=key):
                row = self.units[key]
                self.assertEqual((row['attribute'], row['attackType'], row['profession']), values)


if __name__ == "__main__":
    unittest.main()
