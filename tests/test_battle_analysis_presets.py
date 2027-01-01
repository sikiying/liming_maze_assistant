"""Observed speed ranking and safe, genuinely flexible client preset synthesis."""
from itertools import product, combinations
import json
import unittest

from battle_analysis import AnalysisStore
from battle_analysis_presets import ATTRIBUTES, DAMAGE_TYPES, build_flexible_presets
from preset_sync import validate_presets


def metadata(attribute="火", attack="physical", profession="输出", name=None):
    result = {"attribute": attribute, "attackType": attack, "profession": profession}
    if name:
        result["name"] = name
    return result


class MemoryStore:
    classify_team = AnalysisStore.classify_team

    def __init__(self):
        self.unit_catalog = {
            1: metadata(), 2: metadata(profession="破防"), 3: metadata(profession="增益"),
            4: metadata("水", "magic", "坦克"), 5: metadata("风", "magic", "治疗"),
            6: metadata(), 7: metadata(), 8: metadata(profession="充能"),
            9: metadata("暗", "physical", "坦克"), 10: metadata("光", "physical", "治疗"),
        }
        self.names = {unit: f"角色{unit}" for unit in self.unit_catalog}
        self.records = []
        self.called_filters = None

    def add(self, ids=(1, 2, 3, 4, 5), seconds=10, game=20, stage="ex:quest:1",
            stage_name="幽灵领主", wave=1, **extra):
        attribute, damage_type = self.classify_team(list(ids), True)
        row = dict(recordId=f"record-{len(self.records)}", kind="ex", stage=stage, stageName=stage_name,
                   attribute=attribute, damageType=damage_type,
                   team=[{"unitId": unit, "name": "上传的不可信别名"} for unit in ids],
                   seconds=seconds, gameSeconds=game, waveCount=wave, autoClear=0, machine="hashed-device")
        row.update(extra)
        self.records.append(row)
        return row

    def speed_records(self, **filters):
        self.called_filters = filters
        return [row for row in self.records
                if all(not value or row.get("damageType" if key == "damage_type" else key) == value
                       for key, value in filters.items())]


class FlexiblePresetTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()

    def flexible(self):
        self.store.add(game=12)
        self.store.add((6, 2, 3, 4, 5), game=14)

    def reasons(self, result):
        return {item["reason"]: item["count"] for item in result["manifest"]["skipped"]}

    def test_client_schema_uses_shared_core_and_real_alternative_pool(self):
        self.flexible()
        result = build_flexible_presets(self.store)
        self.assertEqual(len(result["payload"]["preset_teams"]), 1)
        preset = validate_presets(result["payload"])[0]
        self.assertEqual(preset["kind"], "EX对策")
        self.assertEqual(preset["ex_stage"], "幽灵领主")
        self.assertEqual(preset["name"], "火｜物理｜幽灵领主｜参考12.00秒")
        self.assertEqual(preset["required_roles"], ["角色2", "角色3", "角色4", "角色5"])
        self.assertEqual(preset["min_required_role_count"], 4)
        self.assertEqual(preset["selection_groups"], [{"roles": ["角色1", "角色6"], "take_count": 1}])
        self.assertNotIn("上传的不可信别名", json.dumps(result, ensure_ascii=False))
        entry = result["manifest"]["presets"][preset["id"]]
        self.assertEqual(entry["requiredUnitIds"], [2, 3, 4, 5])
        self.assertEqual(entry["selectionGroups"][0]["unitIds"], [1, 6])
        self.assertEqual(entry["templateUnitIds"], [1, 2, 3, 4, 5])
        self.assertEqual(result["rows"][0]["sourceTeams"], 2)
        self.assertEqual(result["rows"][0]["count"], 1)

    def test_only_repeated_fixed_team_is_skipped(self):
        for value in (10, 11, 12):
            self.store.add(game=value)
        result = build_flexible_presets(self.store)
        self.assertEqual(result["payload"]["preset_teams"], [])
        self.assertEqual(self.reasons(result), {"无可替换样本": 1})

    def test_rank_by_team_median_not_single_fastest_record(self):
        self.store.add(game=1)
        self.store.add(tuple(reversed((1, 2, 3, 4, 5))), game=99)
        self.store.add((6, 2, 3, 4, 5), game=20)
        self.store.add((7, 2, 3, 4, 5), game=30)
        result = build_flexible_presets(self.store, top_n=2)
        entry = next(iter(result["manifest"]["presets"].values()))
        self.assertEqual(entry["medianSeconds"], 20)
        self.assertEqual([row["medianSeconds"] for row in entry["sourceTeams"]], [20, 30])
        self.assertEqual(entry["selectionGroups"][0]["unitIds"], [6, 7])
        self.assertEqual(entry["sourceCounts"], 2)

    def test_median_ties_prefer_more_timed_samples_then_unit_ids(self):
        self.store.add(game=10)
        self.store.add((6, 2, 3, 4, 5), game=9)
        self.store.add((6, 2, 3, 4, 5), game=11)
        self.store.add((7, 2, 3, 4, 5), game=10)
        result = build_flexible_presets(self.store, top_n=2)
        entry = next(iter(result["manifest"]["presets"].values()))
        self.assertEqual(entry["templateUnitIds"], [2, 3, 4, 5, 6])
        self.assertEqual([row["unitIds"] for row in entry["sourceTeams"]], [[2, 3, 4, 5, 6], [1, 2, 3, 4, 5]])

    def test_min_samples_is_per_distinct_complete_timed_team(self):
        self.store.add(game=12)
        self.store.add(game=16)
        self.store.add((6, 2, 3, 4, 5), game=1)  # One fast sample must not rank.
        self.store.add((7, 2, 3, 4, 5), game=15)
        self.store.add((7, 2, 3, 4, 5), game=17)
        self.store.add((7, 2, 3, 4, 5), game=None)
        result = build_flexible_presets(self.store, min_samples=2)
        entry = next(iter(result["manifest"]["presets"].values()))
        self.assertEqual(entry["medianSeconds"], 14)
        self.assertEqual(entry["selectionGroups"][0]["unitIds"], [1, 7])
        self.assertEqual(entry["sourceCounts"], 4)
        self.assertIn("未达到每套阵容最低计时样本数", self.reasons(result))

    def test_game_and_api_clocks_are_separate_and_never_fall_back(self):
        self.store.add(game=10, seconds=100)
        self.store.add((6, 2, 3, 4, 5), game=12, seconds=50)
        self.store.add((7, 2, 3, 4, 5), game=None, seconds=1)
        game = build_flexible_presets(self.store, top_n=2)
        api = build_flexible_presets(self.store, top_n=2, metric="api")
        ge = next(iter(game["manifest"]["presets"].values()))
        ae = next(iter(api["manifest"]["presets"].values()))
        self.assertEqual((ge["medianSeconds"], ae["medianSeconds"]), (10, 1))
        self.assertEqual(ge["selectionGroups"][0]["unitIds"], [1, 6])
        self.assertEqual(ae["selectionGroups"][0]["unitIds"], [7, 6])
        self.assertEqual(game["rows"][0]["id"], api["rows"][0]["id"])

    def test_all_legal_combinations_preserve_attribute_and_mixed_damage(self):
        self.store.unit_catalog[2]["attackType"] = "magic"
        self.store.unit_catalog[6] = metadata()
        self.store.unit_catalog[7] = metadata(attack="magic", profession="破防")
        self.store.unit_catalog[8] = metadata(profession="增益")
        self.store.add()
        self.store.add((6, 7, 8, 9, 10), game=25)
        result = build_flexible_presets(self.store)
        entry = next(iter(result["manifest"]["presets"].values()))
        groups = entry["selectionGroups"]
        self.assertEqual(len(groups), 5)
        self.assertEqual(entry["requiredUnitIds"], [])
        choices = [list(combinations(group["unitIds"], group["take_count"])) for group in groups]
        for group_choices in product(*choices):
            team = entry["requiredUnitIds"] + [unit for ids in group_choices for unit in ids]
            with self.subTest(team=team):
                self.assertEqual(len(set(team)), 5)
                self.assertEqual(self.store.classify_team(team, True), ("火", "混合"))
                counts = [self.store.unit_catalog[unit]["profession"] for unit in team]
                self.assertEqual((counts.count("坦克"), counts.count("治疗")), (1, 1))

    def test_group_with_two_slots_has_sufficient_nonoverlapping_choices(self):
        self.store.unit_catalog[2]["profession"] = "输出"
        self.store.add()
        self.store.add((6, 7, 3, 4, 5), game=22)
        result = build_flexible_presets(self.store)
        preset = result["payload"]["preset_teams"][0]
        self.assertEqual(preset["selection_groups"][0]["take_count"], 2)
        self.assertEqual(len(preset["selection_groups"][0]["roles"]), 4)

    def test_template_rejects_changed_profession_and_reports_unused_ids(self):
        self.store.add(game=10)
        self.store.add((6, 2, 3, 4, 5), game=12)
        self.store.add((1, 8, 3, 4, 5), game=15)
        result = build_flexible_presets(self.store)
        entry = next(iter(result["manifest"]["presets"].values()))
        self.assertEqual(entry["discardedSignatureUnitIds"], [8])
        exported = entry["requiredUnitIds"] + [unit for g in entry["selectionGroups"] for unit in g["unitIds"]]
        self.assertNotIn(8, exported)
        self.assertEqual(sum(g["take_count"] for g in entry["selectionGroups"]) + len(entry["requiredUnitIds"]), 5)

    def test_same_name_different_difficulties_never_share_samples_or_pool(self):
        self.store.add(stage="ex:quest:1", game=10)
        self.store.add((6, 2, 3, 4, 5), stage="ex:quest:1", game=11)
        self.store.add((6, 2, 3, 4, 5), stage="ex:quest:2", game=8)
        self.store.add((7, 2, 3, 4, 5), stage="ex:quest:2", game=12)
        result = build_flexible_presets(self.store)
        entry = next(iter(result["manifest"]["presets"].values()))
        self.assertEqual(entry["stage"], "ex:quest:2")
        self.assertEqual(entry["selectionGroups"][0]["unitIds"], [6, 7])
        self.assertEqual(entry["sourceCounts"], 2)
        self.assertEqual(len(result["rows"]), 1)
        self.assertIn("同名关卡保留更快关卡ID", self.reasons(result))

    def test_one_team_per_difficulty_cannot_be_combined_into_fake_flexibility(self):
        self.store.add(stage="ex:quest:1", game=10)
        self.store.add((6, 2, 3, 4, 5), stage="ex:quest:2", game=11)
        result = build_flexible_presets(self.store)
        self.assertEqual(result["rows"], [])
        self.assertIn("无可替换样本", self.reasons(result))

    def test_missing_or_invalid_time_unknown_metadata_multiteam_boss_excluded(self):
        self.flexible()
        for value in (0, -1, True, None, "bad", float("inf"), float("nan")):
            self.store.add((7, 2, 3, 4, 5), game=value)
        self.store.add((7, 2, 3, 4, 5), game=1, kind="boss", wave=2)
        self.store.add((7, 2, 3, 4, 5), game=1, kind="boss", wave=None)
        self.store.unit_catalog[11] = metadata("未知属性")
        self.store.names[11] = "未知角色"
        self.store.add((11, 2, 3, 4, 5), game=1)
        self.store.add((1, 2, 3, 4, 5), game=1, damageType="法术")
        result = build_flexible_presets(self.store)
        self.assertEqual(result["rows"][0]["medianSeconds"], 12)
        reasons = self.reasons(result)
        self.assertEqual(reasons["缺少有效游戏内耗时"], 7)
        self.assertEqual(reasons["多波Boss或未确认单队战斗"], 2)
        self.assertEqual(reasons["未知或不一致的属性物法分类"], 2)

    def test_fixed_mixed_attribute_team_and_all_tank_healer_classes_are_not_exported(self):
        for unit, attr in ((1, "火"), (2, "水"), (3, "风"), (4, "光"), (5, "暗")):
            self.store.unit_catalog[unit]["attribute"] = attr
        self.store.add()
        mixed = build_flexible_presets(self.store)
        self.assertEqual(mixed["rows"], [])
        self.assertEqual(self.reasons(mixed), {"无可替换样本": 1})
        self.store.records.clear()
        for unit in (1, 2, 3, 4, 5):
            self.store.unit_catalog[unit]["attribute"] = "火"
            self.store.unit_catalog[unit]["profession"] = "治疗"
        self.store.add()
        result = build_flexible_presets(self.store)
        self.assertEqual(result["rows"], [])
        self.assertEqual(self.reasons(result)["未知或不一致的属性物法分类"], 1)

    def test_at_most_fifteen_presets_per_stage_all_attributes_and_damage_types(self):
        self.store.records = []
        for index, (attribute, damage_type) in enumerate(product(ATTRIBUTES, DAMAGE_TYPES), 1):
            start = index * 100
            ids = list(range(start, start + 6))
            for offset, unit in enumerate(ids):
                attack = "magic" if damage_type == "法术" or damage_type == "混合" and offset == 1 else "physical"
                self.store.unit_catalog[unit] = metadata(attribute, attack)
                self.store.names[unit] = f"角色{unit}"
            self.store.add(ids[:5], game=60 - index)
            self.store.add(ids[1:], game=61 - index)
        result = build_flexible_presets(self.store)
        self.assertEqual(len(result["rows"]), 15)
        presets = result["payload"]["preset_teams"]
        refs = [result["manifest"]["presets"][item["id"]]["medianSeconds"] for item in presets]
        self.assertEqual(refs, sorted(refs))
        self.assertEqual(len({item["id"] for item in presets}), 15)
        self.assertEqual(len(validate_presets(result["payload"])), 15)

    def test_stable_ids_do_not_include_sample_order_time_or_filters(self):
        self.flexible()
        first = build_flexible_presets(self.store)
        self.store.records.reverse()
        for record in self.store.records:
            record["gameSeconds"] += 100
        second = build_flexible_presets(self.store, filters={"machine": "hashed-device"})
        self.assertEqual(first["rows"][0]["id"], second["rows"][0]["id"])
        self.assertNotEqual(first["rows"][0]["name"], second["rows"][0]["name"])
        self.assertEqual(self.store.called_filters, {"machine": "hashed-device"})

    def test_catalog_names_override_record_aliases_and_missing_names_skip(self):
        self.flexible()
        self.store.unit_catalog[1]["name"] = "目录中的正式名"
        result = build_flexible_presets(self.store)
        self.assertIn("目录中的正式名", result["payload"]["preset_teams"][0]["selection_groups"][0]["roles"])
        self.store.names.pop(6)
        result = build_flexible_presets(self.store)
        self.assertEqual(result["rows"], [])
        self.assertIn("缺少可用的客户端角色名称", self.reasons(result))

    def test_duplicate_role_names_skip_instead_of_merging_distinct_ids(self):
        self.flexible()
        self.store.names[6] = "角色1"
        result = build_flexible_presets(self.store)
        self.assertEqual(result["rows"], [])
        self.assertIn("不同角色ID对应重名，无法安全导入", self.reasons(result))

    def test_manifest_omits_machine_names_raw_requests_and_tokens(self):
        self.flexible()
        for record in self.store.records:
            record.update(machineName="PRIVATE-MACHINE", request={"token": "SECRET-TOKEN"})
        result = build_flexible_presets(self.store)
        text = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("PRIVATE-MACHINE", text)
        self.assertNotIn("SECRET-TOKEN", text)
        self.assertNotIn("request", text)
        self.assertEqual(result["manifest"]["sourceRecordCount"], 2)

    def test_empty_source_and_options_validation(self):
        self.assertEqual(build_flexible_presets(self.store)["payload"], {"schemaVersion": 1, "preset_teams": []})
        for kwargs in ({"metric": "auto"}, {"top_n": 0}, {"top_n": True}, {"min_samples": 0},
                       {"min_samples": False}, {"filters": {"token": "secret"}}, {"filters": {"stage": 1}}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                build_flexible_presets(self.store, **kwargs)


if __name__ == "__main__":
    unittest.main()
