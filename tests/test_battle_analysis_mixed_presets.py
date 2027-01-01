"""Mixed elements remain mixed for every legal client substitution."""
from collections import Counter
from itertools import combinations, product
import unittest

from battle_analysis_presets import (
    ATTRIBUTES, DAMAGE_TYPES, ELEMENTS, EXPORT_ATTRIBUTES,
    _classification, _identifier, build_flexible_presets,
)
from preset_sync import validate_presets
from tests.test_battle_analysis_presets import MemoryStore, metadata


class MixedElementPresetTests(unittest.TestCase):
    def make_store(self, attributes, damage_type="物理", start=100):
        store = MemoryStore()
        store.unit_catalog.clear()
        store.names.clear()
        # Give each template slot a same-element, same-profession alternative.
        first, second = [], []
        professions = ("输出", "破防", "增益", "坦克", "治疗")
        for index, (attribute, profession) in enumerate(zip(attributes, professions)):
            attack = "magic" if damage_type == "法术" or damage_type == "混合" and index == 1 else "physical"
            for pool, unit in ((first, start + index), (second, start + 10 + index)):
                store.unit_catalog[unit] = metadata(attribute, attack, profession)
                store.names[unit] = f"角色{unit}"
                pool.append(unit)
        store.add(first, game=10)
        store.add(second, game=12)
        return store

    def all_choices(self, entry):
        choices = [list(combinations(group["unitIds"], group["take_count"]))
                   for group in entry["selectionGroups"]]
        for selected in product(*choices):
            yield entry["requiredUnitIds"] + [unit for units in selected for unit in units]

    def test_all_known_mixed_distributions_are_exported_and_remain_mixed(self):
        for attrs in (("火", "火", "水", "水", "风"),
                      ("火", "火", "水", "风", "光"), ELEMENTS):
            with self.subTest(attributes=attrs):
                store = self.make_store(attrs)
                result = build_flexible_presets(store)
                self.assertEqual(len(result["rows"]), 1)
                self.assertEqual(result["rows"][0]["attribute"], "混合属性")
                entry = next(iter(result["manifest"]["presets"].values()))
                for group in entry["selectionGroups"]:
                    signature = group["signature"]
                    self.assertEqual(signature["attributeMode"], "exact")
                    self.assertIn(signature["attribute"], ELEMENTS)
                    self.assertIsNone(signature["mainAttribute"])
                for ids in self.all_choices(entry):
                    counts = Counter(store.unit_catalog[unit]["attribute"] for unit in ids)
                    self.assertEqual(counts, Counter(attrs))
                    self.assertLessEqual(max(counts.values()), 2)
                    self.assertEqual(store.classify_team(ids, True), ("混合属性", "物理"))

    def test_both_mixed_axes_remain_distinct_and_ignore_tank_healer_attack_type(self):
        store = self.make_store(("火", "火", "水", "水", "风"), "混合")
        for unit, entry in store.unit_catalog.items():
            if entry["profession"] in {"坦克", "治疗"}:
                entry["attackType"] = None if unit % 2 else "unknown"
        result = build_flexible_presets(store)
        self.assertIn("混合属性｜混合输出｜", result["rows"][0]["name"])
        entry = next(iter(result["manifest"]["presets"].values()))
        for ids in self.all_choices(entry):
            self.assertEqual(store.classify_team(ids, True), ("混合属性", "混合"))
        excluded = [group["signature"] for group in entry["selectionGroups"]
                    if group["signature"]["profession"] in {"坦克", "治疗"}]
        self.assertTrue(all(signature["attackType"] is None for signature in excluded))

    def test_same_profession_pool_never_swaps_elements_into_a_majority(self):
        store = self.make_store(("火", "火", "水", "水", "风"))
        for entry in store.unit_catalog.values():
            entry["profession"] = "输出"
        # Both source teams are mixed, but their per-element counts differ.
        for unit, attribute in zip(range(110, 115), ("火", "水", "水", "风", "风")):
            store.unit_catalog[unit]["attribute"] = attribute
        result = build_flexible_presets(store)
        entry = next(iter(result["manifest"]["presets"].values()))
        self.assertEqual(len(entry["selectionGroups"]), 3)
        seen = 0
        for ids in self.all_choices(entry):
            seen += 1
            counts = Counter(store.unit_catalog[unit]["attribute"] for unit in ids)
            self.assertEqual(counts, {"火": 2, "水": 2, "风": 1})
            self.assertEqual(store.classify_team(ids, True), ("混合属性", "物理"))
        self.assertEqual(seen, 54)

    def test_unknown_attribute_never_enters_mixed_bucket(self):
        for unknown in (None, "", "未知属性", "冰"):
            with self.subTest(unknown=unknown):
                store = self.make_store(ELEMENTS)
                for unit in (100, 110):
                    store.unit_catalog[unit]["attribute"] = unknown
                self.assertEqual(_classification(list(range(100, 105)), store.unit_catalog), (None, None))
                result = build_flexible_presets(store)
                self.assertEqual(result["rows"], [])
                self.assertEqual(result["manifest"]["skipped"][0]["reason"], "未知或不一致的属性物法分类")

    def test_six_attribute_classes_times_three_damage_types_is_eighteen(self):
        store = MemoryStore()
        store.records.clear()
        for index, (attribute, damage_type) in enumerate(product(EXPORT_ATTRIBUTES, DAMAGE_TYPES), 1):
            attributes = ELEMENTS if attribute == "混合属性" else (attribute,) * 5
            source = self.make_store(attributes, damage_type, start=index * 100)
            store.unit_catalog.update(source.unit_catalog)
            store.names.update(source.names)
            store.records.extend(source.records)
        result = build_flexible_presets(store)
        self.assertEqual(len(result["rows"]), 18)
        self.assertEqual(len(validate_presets(result["payload"])), 18)
        self.assertEqual(len({row["id"] for row in result["rows"]}), 18)
        self.assertEqual([row["attribute"] for row in result["rows"]],
                         [attribute for attribute in EXPORT_ATTRIBUTES for _ in DAMAGE_TYPES])
        self.assertEqual(ATTRIBUTES, ELEMENTS)
        self.assertEqual(len(ATTRIBUTES), 5)

    def test_pure_attributes_keep_majority_signature_and_old_stable_ids(self):
        store = self.make_store(("火", "火", "火", "水", "风"))
        result = build_flexible_presets(store)
        row = result["rows"][0]
        self.assertEqual(row["attribute"], "火")
        self.assertEqual(row["id"], _identifier("幽灵领主", "火", "物理"))
        entry = result["manifest"]["presets"][row["id"]]
        self.assertTrue(all(isinstance(group["signature"]["mainAttribute"], bool)
                            for group in entry["selectionGroups"]))
        # Off-majority elements may still substitute as before.
        store.unit_catalog[113]["attribute"] = "光"
        store.unit_catalog[114]["attribute"] = "暗"
        rerun = build_flexible_presets(store)
        self.assertEqual(rerun["rows"][0]["id"], row["id"])
        self.assertEqual(rerun["payload"]["preset_teams"][0]["selection_groups"],
                         result["payload"]["preset_teams"][0]["selection_groups"])

    def test_mixed_ids_stable_across_time_record_order_metric_and_quest_fallback(self):
        store = self.make_store(ELEMENTS, "混合")
        first = build_flexible_presets(store)
        expected = _identifier("幽灵领主", "混合属性", "混合")
        self.assertEqual(first["rows"][0]["id"], expected)
        store.records.reverse()
        for record in store.records:
            record["gameSeconds"] += 30
        second = build_flexible_presets(store, metric="api")
        self.assertEqual(second["rows"][0]["id"], expected)
        self.assertIn("接口参考", second["rows"][0]["name"])
        self.assertIn("参考", first["rows"][0]["name"])
        self.assertNotIn("接口参考", first["rows"][0]["name"])

    def test_fast_fixed_quest_falls_back_to_first_flexible_quest_without_pool_mixing(self):
        store = self.make_store(ELEMENTS)
        for record in store.records:
            record["stage"] = "ex:quest:flexible"
        fast_ids = list(range(200, 205))
        for unit, element in zip(fast_ids, ELEMENTS):
            store.unit_catalog[unit] = metadata(element)
            store.names[unit] = f"角色{unit}"
        store.add(fast_ids, game=1, stage="ex:quest:fixed")
        result = build_flexible_presets(store)
        self.assertEqual(len(result["rows"]), 1)
        entry = next(iter(result["manifest"]["presets"].values()))
        self.assertEqual(entry["stage"], "ex:quest:flexible")
        self.assertEqual(entry["selectedSourceStage"], "ex:quest:flexible")
        self.assertEqual(entry["medianSeconds"], 10)
        self.assertEqual(entry["sourceCounts"], 2)
        self.assertEqual([(attempt["stage"], attempt["status"])
                          for attempt in entry["sourceSelectionAttempts"]],
                         [("ex:quest:fixed", "skipped"), ("ex:quest:flexible", "selected")])
        exported = entry["requiredUnitIds"] + [unit for group in entry["selectionGroups"] for unit in group["unitIds"]]
        self.assertTrue(set(exported).isdisjoint(fast_ids))
        self.assertEqual(result["manifest"]["skippedDetails"][0]["stage"], "ex:quest:fixed")

    def test_one_fixed_mixed_team_per_quest_never_combines_pools(self):
        store = self.make_store(ELEMENTS)
        store.records[0]["stage"] = "ex:quest:one"
        store.records[1]["stage"] = "ex:quest:two"
        result = build_flexible_presets(store)
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["manifest"]["skipped"], [{"reason": "无可替换样本", "count": 2}])


if __name__ == "__main__":
    unittest.main()
