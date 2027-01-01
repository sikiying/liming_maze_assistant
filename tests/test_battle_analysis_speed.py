"""Game-clock extraction, cache upgrades and export source filtering."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from battle_analysis import AnalysisStore


UNITS = [910001, 910002, 910003, 910004, 910005]


def battle(key="one", *, kind="ex", quest=None, **extra):
    row = {"recordId": key, "kind": kind, "success": True,
           "questId": quest or (990001 if kind == "ex" else 990002),
           "stageName": "测试关卡", "machineId": "test-source",
           "team": [{"unitId": unit} for unit in UNITS], "durationSeconds": 12.5,
           "finishRequest": {"remain_time": 50000, "auto_clear": 3}}
    row.update(extra)
    return row


def wave(remain=50000, units=None, number=1):
    return {"wave_num": number, "remain_time": remain,
            "unit_info_list": [{"unit_id": unit} for unit in (UNITS if units is None else units)]}


class BattleAnalysisSpeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.catalog_path = self.base / "units.json"
        catalog = {str(unit): {"name": f"角色{index}", "attribute": "火",
                              "attackType": "physical", "profession": "输出"}
                   for index, unit in enumerate(UNITS)}
        self.catalog_path.write_text(json.dumps({"schemaVersion": 1, "units": catalog}), encoding="utf-8")
        self.times_path = self.base / "times.json"
        self.times_path.write_text(json.dumps({"schemaVersion": 1, "questLimitSeconds": {
            "990001": 90, "990002": 90, "770120101": 90}}), encoding="utf-8")
        self.path = self.base / "cache.sqlite3"
        self.store = AnalysisStore(self.path, self.catalog_path, self.times_path)

    def rows(self):
        return {row["recordId"]: row for row in self.store.speed_records()}

    def test_ex_game_clock_is_milliseconds_and_independent_of_api_clock(self):
        self.store.import_records([battle(), battle("zero-remaining", finishRequest={"remain_time": 0}),
                                   battle("alias", finishRequest={}, request={"remain_time": 51261}),
                                   battle("manual", finishRequest={"remain_time": 50000, "auto_clear": 0})])
        rows = self.rows()
        self.assertEqual(rows["one"]["gameSeconds"], 40)
        self.assertEqual(rows["one"]["seconds"], 12.5)
        self.assertEqual(rows["one"]["waveCount"], 1)
        self.assertEqual(rows["one"]["autoClear"], 3)
        self.assertEqual(rows["manual"]["autoClear"], 0)
        self.assertEqual(rows["zero-remaining"]["gameSeconds"], 90)
        self.assertEqual(rows["alias"]["gameSeconds"], 38.739)
        self.assertEqual(self.store.analyze(min_count=1)["teams"][0]["medianSeconds"], 12.5)

    def test_invalid_remaining_time_and_unknown_limit_never_use_api_as_game_time(self):
        bad_values = [-1, 90001, 90000, True, False, None, "bad", float("nan"), float("inf")]
        self.store.import_records([battle(str(index), finishRequest={"remain_time": value})
                                   for index, value in enumerate(bad_values)] + [
            battle("unknown-limit", quest=999999),
            battle("unrelated-time", finishRequest={"data": {"remain_time": 50000}}),
        ])
        for row in self.store.speed_records():
            with self.subTest(record=row["recordId"]):
                self.assertIsNone(row["gameSeconds"])
                self.assertEqual(row["seconds"], 12.5)

    def test_boss_requires_one_matching_complete_wave(self):
        samples = [battle("single", kind="boss", finishRequest={"wave_result_list": [wave()]}),
                   battle("multi", kind="boss", finishRequest={"wave_result_list": [wave(0), wave(60000, number=2)]}),
                   battle("unknown", kind="boss", finishRequest={}),
                   battle("wrong-team", kind="boss", finishRequest={"wave_result_list": [wave(units=UNITS[:-1] + [999999])]}),
                   battle("duplicate-units", kind="boss", finishRequest={"wave_result_list": [wave(units=UNITS[:-1] + [UNITS[0]])]}),
                   battle("wrong-wave", kind="boss", finishRequest={"wave_result_list": [wave(number=2)]}),
                   battle("missing-units", kind="boss", finishRequest={"wave_result_list": [{"remain_time": 50000}]}),
                   battle("empty", kind="boss", finishRequest={"wave_result_list": []})]
        self.store.import_records(samples)
        rows = self.rows()
        self.assertEqual(rows["single"]["gameSeconds"], 40)
        self.assertEqual(rows["single"]["waveCount"], 1)
        self.assertEqual(rows["multi"]["waveCount"], 2)
        self.assertIsNone(rows["unknown"]["waveCount"])
        self.assertEqual(rows["empty"]["waveCount"], 0)
        for key in set(rows) - {"single"}:
            with self.subTest(record=key):
                self.assertIsNone(rows[key]["gameSeconds"])

    def test_speed_records_use_canonical_stage_name_and_existing_filters(self):
        self.store.import_records([battle("canonical", quest=770120101, stageName="装饰过的名称"),
                                   battle("other", machineId="other-source"),
                                   battle("failed", success=False),
                                   battle("unknown-outcome", success=None),
                                   battle("partial", team=[{"unitId": UNITS[0]}])])
        rows = self.rows()
        self.assertEqual(set(rows), {"canonical", "other"})
        canonical = rows["canonical"]
        self.assertEqual(canonical["stageName"], "幽灵领主")
        self.assertEqual(canonical["attribute"], "火")
        self.assertEqual(canonical["damageType"], "物理")
        self.assertTrue(all(member["name"] for member in canonical["team"]))
        self.assertEqual(self.store.speed_records(stage=canonical["stage"]), [canonical])
        self.assertEqual(self.store.speed_records(machine=canonical["machine"]), [canonical])
        self.assertEqual(len(self.store.speed_records(kind="ex", attribute="火", damage_type="物理")), 2)
        self.assertEqual(self.store.speed_records(kind="boss"), [])
        self.assertEqual(self.store.speed_records(attribute="水"), [])
        self.assertEqual(self.store.speed_records(damage_type="法术"), [])
        self.assertNotIn("finishRequest", canonical)

    def test_duplicate_import_only_backfills_missing_export_metadata(self):
        self.store.import_records([battle(finishRequest={}, durationSeconds=20)])
        self.assertIsNone(self.rows()["one"]["gameSeconds"])
        stats = self.store.import_records([battle()])
        self.assertEqual(stats, {"seen": 1, "imported": 0, "duplicates": 1, "invalid": 0})
        self.assertEqual(self.store.count(), 1)
        row = self.rows()["one"]
        self.assertEqual(row["gameSeconds"], 40)
        self.assertEqual(row["seconds"], 20)
        self.assertEqual(row["autoClear"], 3)
        self.store.import_records([battle(finishRequest={"remain_time": 80000, "auto_clear": 0})])
        self.assertEqual(self.rows()["one"], row)
        self.store = AnalysisStore(self.path, self.catalog_path, self.times_path)
        self.assertEqual(self.rows()["one"], row)

    def test_old_cache_migration_keeps_api_time_and_unknown_boss_team_count(self):
        legacy_path = self.base / "old.sqlite3"
        with closing(sqlite3.connect(legacy_path)) as db:
            db.execute("""CREATE TABLE analysis_records (
                record_id TEXT PRIMARY KEY, kind TEXT NOT NULL, stage_key TEXT NOT NULL,
                stage_label TEXT NOT NULL, machine_key TEXT NOT NULL, machine_label TEXT NOT NULL,
                success INTEGER, team_json TEXT NOT NULL, complete INTEGER NOT NULL, seconds REAL)""")
            for kind, quest in (("ex", 770120101), ("boss", 990002)):
                db.execute("INSERT INTO analysis_records VALUES (?,?,?,?,?,?,?,?,?,?)", (
                    kind, kind, f"{kind}:quest:{quest}", f"{kind} · 历史名称 · quest={quest}",
                    "source", "source", 1, json.dumps([{"unitId": unit} for unit in UNITS]), 1, 25))
            db.commit()
        self.store = AnalysisStore(legacy_path, self.catalog_path, self.times_path)
        rows = self.rows()
        for row in rows.values():
            self.assertEqual(row["seconds"], 25)
            self.assertIsNone(row["gameSeconds"])
            self.assertIsNone(row["autoClear"])
        self.assertEqual(rows["ex"]["stageName"], "幽灵领主")
        self.assertEqual(rows["boss"]["stageName"], "历史名称")
        self.assertEqual(rows["ex"]["waveCount"], 1)
        self.assertIsNone(rows["boss"]["waveCount"])
        self.store.import_records([battle("boss", kind="boss", finishRequest={"wave_result_list": [wave()]})])
        self.assertEqual(self.rows()["boss"]["waveCount"], 1)
        self.assertEqual(self.rows()["boss"]["gameSeconds"], 40)
        self.assertEqual(self.store.count(), 2)

    def test_quest_limit_catalog_rejects_invalid_values(self):
        self.times_path.write_text(json.dumps({"schemaVersion": 1, "questLimitSeconds": {
            "990001": True, "990002": float("inf"), "990003": -1, "bad": 90}}), encoding="utf-8")
        self.store = AnalysisStore(self.path, self.catalog_path, self.times_path)
        self.store.import_records([battle()])
        self.assertEqual(self.store.quest_limits, {})
        self.assertIsNone(self.rows()["one"]["gameSeconds"])


if __name__ == "__main__":
    unittest.main()
