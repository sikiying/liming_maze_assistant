"""Analysis semantics, incremental import and source/cache isolation."""
import hashlib
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from battle_analysis import AnalysisStore


UNITS = [100101, 100201, 100301, 100401, 100501]


def battle(key="one", *, units=None, quest=900001, machine="computer-a", success=True, **extra):
    record = {"recordId": key, "kind": "ex", "success": success,
              "questId": quest, "stageName": "同名关卡", "machineId": "emulator-5554",
              "machineName": machine, "durationSeconds": 10,
              "team": [{"unitId": unit} for unit in (UNITS if units is None else units)]}
    record.update(extra)
    return record


def by_id(rows, unit):
    return next(row for row in rows if str(unit) in row["label"])


class BattleAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.store = AnalysisStore(self.base / "cache.sqlite3")
        self.addCleanup(self.store.close)

    def test_success_denominators_and_incomplete_teams(self):
        rows = [battle("full-a"), battle("full-b", units=list(reversed(UNITS)), machine="computer-b"),
                battle("partial", units=[100101, "100101", 100201]),
                battle("missing", units=[]), battle("false", success="false"),
                battle("unknown", success=None), battle("also-unknown", success="maybe")]
        self.store.import_records(rows)
        result = self.store.analyze(min_count=1)
        self.assertEqual(result["summary"], {"total": 7, "success": 4, "failed": 1, "unknown": 2,
                         "withTeam": 3, "completeTeams": 2, "missingTeam": 1, "machines": 2, "stages": 1})
        self.assertEqual(by_id(result["roles"], 100101)["count"], 3)
        self.assertEqual(by_id(result["roles"], 100301)["share"], 2 / 3)
        self.assertEqual(len(result["teams"]), 1)
        self.assertEqual(result["teams"][0]["count"], 2)
        self.assertEqual(result["teams"][0]["share"], 1)
        self.assertEqual(result["teams"][0]["machines"], 2)
        self.assertEqual(len(result["pairs"]), 10)
        self.assertEqual(len(result["triples"]), 10)

    def test_success_compatibility_is_explicit(self):
        values = [True, 1, 1.0, "true", " 1 ", False, 0, "false", "0", "yes", {}, 2]
        self.store.import_records(battle(str(index), success=value) for index, value in enumerate(values))
        summary = self.store.analyze()["summary"]
        self.assertEqual((summary["success"], summary["failed"], summary["unknown"]), (5, 4, 3))

    def test_precise_stage_and_machine_filters(self):
        self.store.import_records([battle("a"), battle("b", quest=900002),
                                   battle("c", kind="boss"), battle("d", machine="computer-b")])
        choices = self.store.choices()
        self.assertEqual(len(choices["stages"]), 3)
        self.assertEqual(len(choices["machines"]), 2)
        first = next(key for key, label in choices["stages"] if key == "ex:quest:900001")
        machine = next(key for key, label in choices["machines"] if "computer-b" in label)
        self.assertEqual(self.store.analyze(stage=first)["summary"]["total"], 2)
        self.assertEqual(self.store.analyze(machine=machine)["summary"]["total"], 1)
        self.assertEqual(self.store.analyze(kind="boss")["summary"]["total"], 1)
        self.assertEqual(self.store.analyze(stage=first, machine=machine)["summary"]["total"], 1)

    def test_legacy_kind_uses_authoritative_quest_mapping(self):
        self.store.import_records([battle("old", quest=770120101, kind="boss")])
        self.assertEqual(self.store.analyze(kind="ex")["summary"]["total"], 1)
        self.assertEqual(self.store.analyze(kind="boss")["summary"]["total"], 0)
        self.assertEqual(self.store.choices()["stages"][0][0], "ex:quest:770120101")

    def test_cross_stage_requires_each_stage_to_pass_both_thresholds(self):
        common = [battle(f"a-{index}") for index in range(3)]
        common += [battle(f"b-{index}", quest=900002) for index in range(3)]
        common += [battle("single-c", quest=900003)]
        self.store.import_records(common)
        result = self.store.analyze(min_count=3, min_share=0.8)
        self.assertEqual({row["type"] for row in result["crossStage"]}, {"角色", "双人", "三人"})
        self.assertEqual(len(result["crossStage"]), 25)
        item = result["crossStage"][0]
        self.assertEqual((item["stages"], item["count"], item["share"]), (2, 6, 6 / 7))
        self.assertNotIn("900003", item["detail"])
        self.assertIn("3/3", item["detail"])
        # Stage B now has many other successful lineups: common characters no
        # longer pass its share threshold even though occurrence count is high.
        self.store.import_records([battle(f"other-{index}", units=[600001], quest=900002) for index in range(4)])
        self.assertEqual(self.store.analyze(min_count=3, min_share=0.8)["crossStage"], [])

    def test_nonfinite_zero_and_negative_seconds_do_not_affect_median(self):
        values = [0, -5, float("nan"), float("inf"), None, "bad", True, 10, 20]
        self.store.import_records(battle(str(index), durationSeconds=value) for index, value in enumerate(values))
        result = self.store.analyze(min_count=1)
        self.assertEqual(result["roles"][0]["medianSeconds"], 15)
        self.assertEqual(result["teams"][0]["medianSeconds"], 15)
        self.store.import_records([battle("fallback", durationSeconds=None, startedAt=100, finishedAt=130)])
        self.assertEqual(self.store.analyze(min_count=1)["roles"][0]["medianSeconds"], 20)

    def test_record_id_incremental_dedup_and_persistence(self):
        stats = self.store.import_records([battle("a"), battle("a"), None, {}, "bad", battle("b")])
        self.assertEqual(stats, {"seen": 6, "imported": 2, "duplicates": 1, "invalid": 3})
        reopened = AnalysisStore(self.store.path)
        self.assertEqual(reopened.count(), 2)
        self.assertEqual(reopened.import_records([battle("a")])["duplicates"], 1)
        self.assertEqual(reopened.count(), 2)

    def test_missing_id_hash_ignores_transport_decorations_and_secrets(self):
        row = battle()
        row.pop("recordId")
        row["startedAt"], row["finishedAt"] = 100, 110
        decorated = dict(row, receivedAt=999, received_at=1000, uploadedAt=1001,
                         authorization="secret-a", cookie="secret-b")
        stats = self.store.import_records([row, decorated])
        self.assertEqual(stats["imported"], 1)
        self.assertEqual(stats["duplicates"], 1)
        # Repeated genuine battles with different event times remain distinct.
        self.assertEqual(self.store.import_records([dict(row, finishedAt=111)])["imported"], 1)

    def test_minimal_cache_excludes_requests_secrets_and_account_data(self):
        row = battle("public-id", startRequest={"sid": "SECRET-SID", "viewer_id": "ACCOUNT-ID", "password": "PASSWORD"},
                     response={"authorization": "BEARER-SECRET", "cookie": "COOKIE-SECRET"},
                     loginName="ACCOUNT-NAME", arbitrary="UNNEEDED-LARGE-PAYLOAD")
        self.store.import_records([row])
        blob = self.store.path.read_bytes()
        for private in (b"SECRET-SID", b"ACCOUNT-ID", b"PASSWORD", b"BEARER-SECRET", b"COOKIE-SECRET", b"ACCOUNT-NAME", b"UNNEEDED-LARGE-PAYLOAD"):
            self.assertNotIn(private, blob)
        with closing(sqlite3.connect(self.store.path)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(analysis_records)")}
        self.assertNotIn("record_json", columns)

    def test_exact_unit_ids_names_and_fallback_request_teams(self):
        row = battle("old", units=[])
        row["startRequest"] = {"data": {"unit_id_list": [100101, "987654", 1010]}}
        named = battle("named", units=[])
        named["team"] = [{"unitId": 987654, "name": "自定义角色"}]
        self.store.import_records([row, named])
        rows = self.store.analyze(min_count=1)["roles"]
        self.assertIn("日和莉", by_id(rows, 100101)["label"])
        self.assertIn("自定义角色", by_id(rows, 987654)["label"])
        self.assertEqual(by_id(rows, 1010)["label"], "1010")
        self.assertEqual(self.store.analyze()["summary"]["completeTeams"], 0)

    def test_malformed_oversized_team_not_misclassified_as_full(self):
        stats = self.store.import_records([battle("oversized", units=UNITS + [100601]),
                                          battle("invalid-members", units=[100101, 0, True, -3, "bad"])])
        self.assertEqual((stats["imported"], stats["invalid"]), (1, 1))
        result = self.store.analyze(min_count=1)
        self.assertEqual(result["summary"]["completeTeams"], 0)
        self.assertEqual(result["roles"][0]["count"], 1)
        # The shared legacy extractor truncates to five. Inspect original
        # candidate lengths so a six-member root array cannot look complete.
        self.store.import_records([battle("root-array", units=[], unit_id_list=UNITS + [100601])])
        self.assertEqual(self.store.analyze()["summary"]["completeTeams"], 0)

    def test_jsonl_skips_bad_lines_and_directory_ignores_queue_state(self):
        sub = self.base / "source" / "instances" / "a"
        sub.mkdir(parents=True)
        (sub / "ex_boss_battle_records.jsonl").write_text(
            json.dumps(battle("a")) + "\n\nnot json\n" + json.dumps(battle("b")), encoding="utf-8-sig")
        (sub / "ex_boss_battle_records.pending.jsonl").write_text(json.dumps(battle("pending")), encoding="utf-8")
        (sub / "ex_boss_battle_records.upload-state.json").write_text("{}", encoding="utf-8")
        (sub / "other.jsonl").write_text(json.dumps(battle("unrelated")), encoding="utf-8")
        stats = self.store.import_path(self.base / "source")
        self.assertEqual(stats, {"seen": 3, "imported": 2, "duplicates": 0, "invalid": 1})
        with self.assertRaisesRegex(ValueError, "上传"):
            self.store.import_path(sub / "ex_boss_battle_records.pending.jsonl")

    def test_sqlite_source_is_read_only_and_corrupt_rows_are_skipped(self):
        source = self.base / "服务器 # exported.sqlite3"
        with closing(sqlite3.connect(source)) as db, db:
            db.execute('CREATE TABLE "records-with-dashes" (record_json TEXT)')
            db.executemany('INSERT INTO "records-with-dashes" VALUES (?)',
                           [(json.dumps(battle("a")),), ("not-json",), (json.dumps(battle("b")),)])
        digest = hashlib.sha256(source.read_bytes()).digest()
        self.assertEqual(self.store.import_path(source), {"seen": 3, "imported": 2, "duplicates": 0, "invalid": 1})
        self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), digest)
        self.assertEqual(self.store.import_path(source)["duplicates"], 2)
        self.assertEqual(self.store.count(), 2)

    def test_json_array_envelope_single_record_and_chunk_boundaries(self):
        exports = [([battle("a", arbitrary="x" * 70000), None, battle("b")], (2, 1)),
                   ({"metadata": {"version": 1}, "records": [battle("a"), battle("c")], "total": 2}, (1, 0)),
                   (battle("d"), (1, 0))]
        for index, (payload, expected) in enumerate(exports):
            path = self.base / f"export-{index}.json"
            path.write_text(json.dumps(payload), encoding="utf-8-sig")
            result = self.store.import_path(path)
            self.assertEqual((result["imported"], result["invalid"]), expected)
        self.assertEqual(self.store.count(), 4)

    def test_malformed_json_rolls_back_partial_import(self):
        path = self.base / "broken.json"
        path.write_text("[" + json.dumps(battle("a")) + ",", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "JSON"):
            self.store.import_path(path)
        self.assertEqual(self.store.count(), 0)

    def test_empty_and_wrong_sources_are_actionable(self):
        directory = self.base / "empty"
        directory.mkdir()
        with self.assertRaisesRegex(ValueError, "ex_boss_battle_records.jsonl"):
            self.store.import_path(directory)
        with self.assertRaisesRegex(ValueError, "找不到"):
            self.store.import_path(self.base / "missing.sqlite3")
        path = self.base / "metadata.json"
        path.write_text('{"recordsCount": 99}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "records"):
            self.store.import_path(path)
        source = self.base / "wrong.sqlite3"
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("CREATE TABLE irrelevant (x)")
        with self.assertRaisesRegex(ValueError, "record_json"):
            self.store.import_path(source)
        self.assertEqual(self.store.count(), 0)

    def test_threshold_and_empty_result(self):
        self.assertEqual(self.store.analyze()["roles"], [])
        self.store.import_records([battle("a"), battle("b", units=[600001])])
        self.assertEqual(self.store.analyze(min_count=3)["roles"], [])
        self.assertEqual(self.store.analyze(min_count=1, min_share=0.6)["roles"], [])
        for share in (-1, 2, float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "占比"):
                self.store.analyze(min_share=share)


if __name__ == "__main__":
    unittest.main()
