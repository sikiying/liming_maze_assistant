"""Exercise the real export -> download -> local cache -> CSV contract offline."""
import io
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from battle_analysis import AnalysisStore
from battle_analysis_app import export_analysis
from battle_analysis_sync import sync_server
from server.battle_records_server import RecordStore


class ExportIntegrationTests(unittest.TestCase):
    def test_more_than_1000_records_snapshot_dedup_and_csv(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = RecordStore(root / "server.sqlite3")
            cache = AnalysisStore(root / "local.sqlite3")

            def record(index):
                return dict(recordId=f"battle-{index}", kind="ex", success=True,
                            questId=900000 + index % 2, stageName="Fixture",
                            machineId=f"device-{index % 2}", machineName="fixture-host",
                            durationSeconds=12, team=[dict(unitId=unit) for unit in range(900001, 900006)])

            with closing(sqlite3.connect(source.path)) as db:
                with db:
                    db.executemany(
                        "INSERT INTO battle_records (record_id,received_at,machine_id,machine_name,kind,success,team_json,record_json) VALUES (?,?,?,?,?,?,?,?)",
                        [(f"battle-{i}", i, "fixture", "fixture", "ex", 1, "[]", json.dumps(record(i))) for i in range(1101)])

            class ExportTransport:
                inserted = False
                requests = []

                def open(self, request, timeout):
                    query = parse_qs(urlsplit(request.full_url).query)
                    self.requests.append(query)
                    page = source.export(**{key: int(value[0]) for key, value in query.items()})
                    if not self.inserted:
                        source.insert(record(1101))
                        self.inserted = True
                    body = json.dumps(page).encode("utf-8")
                    response = io.BytesIO(body)
                    response.headers = {"Content-Length": str(len(body))}
                    return response

            transport = ExportTransport()
            with patch("battle_analysis_sync.build_opener", return_value=transport):
                first = sync_server(cache, "http://fixture.invalid")
                second = sync_server(cache, "http://fixture.invalid/api/records")
            self.assertEqual(first["imported"], 1101)
            self.assertEqual(first["snapshot"], 1101)
            self.assertEqual(second["imported"], 1)
            self.assertEqual(second["duplicates"], 1101)
            self.assertEqual(cache.count(), 1102)
            self.assertEqual(len(transport.requests), 6)
            self.assertEqual(transport.requests[1]["until"], ["1101"])
            result = cache.analyze(min_count=3)
            self.assertEqual(result["summary"]["withTeam"], 1102)
            self.assertEqual(result["summary"]["completeTeams"], 1102)
            self.assertEqual(result["summary"]["stages"], 2)
            self.assertEqual(len(result["teams"]), 1)
            self.assertEqual(result["teams"][0]["share"], 1)
            self.assertEqual({row["type"] for row in result["crossStage"]}, {"角色", "双人", "三人"})
            self.assertTrue(all(row["count"] == 1102 and row["stages"] == 2 for row in result["crossStage"]))
            target = export_analysis(result, root / "report", {"min_count": 3})
            self.assertEqual(len(list(target.glob("*.csv"))), 6)
            self.assertTrue((target / "属性_物法_关卡分类.csv").is_file())
            metadata = json.loads((target / "统计口径.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["summary"]["total"], 1102)
            self.assertTrue(metadata["generatedAt"].endswith("+08:00"))
            for path in target.glob("*.csv"):
                self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))


if __name__ == "__main__":
    unittest.main()
