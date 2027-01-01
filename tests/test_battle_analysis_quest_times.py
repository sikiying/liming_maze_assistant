"""Validate portable battle limits without requiring the game database."""
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class BattleAnalysisQuestTimesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(
            (ROOT / "config" / "battle_analysis_quest_times.json").read_text(encoding="utf-8")
        )
        cls.limits = cls.catalog["questLimitSeconds"]

    def test_public_source_and_explicit_time_units(self):
        self.assertEqual(self.catalog["schemaVersion"], 1)
        self.assertEqual(self.catalog["source"], {
            "database": "jp10065700.db",
            "table": "labyrinth_quest_data",
            "fields": ["quest_id", "limit_time"],
            "limitTimeUnit": "seconds",
            "remainTimeUnit": "milliseconds",
        })

    def test_every_limit_has_an_exact_positive_quest_id_and_seconds(self):
        self.assertEqual(len(self.limits), 289)
        for quest_id, limit in self.limits.items():
            with self.subTest(quest=quest_id):
                self.assertTrue(quest_id.isdigit())
                self.assertGreater(int(quest_id), 0)
                self.assertIs(type(limit), int)
                self.assertGreater(limit, 0)
                self.assertLessEqual(limit, 3600)

    def test_all_configured_battle_quests_have_public_limits(self):
        mappings = json.loads(
            (ROOT / "config" / "battle_quests.json").read_text(encoding="utf-8-sig")
        )["battle_quest_mappings"]
        for mapping in mappings:
            for quest_id in mapping.get("quest_ids", []):
                with self.subTest(quest=quest_id):
                    self.assertIn(str(quest_id), self.limits)

    def test_ex_and_boss_examples_use_ninety_second_limit(self):
        for quest_id in (770120101, 770220601, 770320201, 770331801, 770531901):
            with self.subTest(quest=quest_id):
                self.assertEqual(self.limits[str(quest_id)], 90)


if __name__ == "__main__":
    unittest.main()
