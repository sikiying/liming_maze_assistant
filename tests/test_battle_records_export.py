"""Full export uses stable pagination; handler tests need no network access."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from server.battle_records_server import Handler, RecordStore, Service


def record(key):
    return {"recordId": str(key), "kind": "ex", "success": True,
            "questId": 770120101, "machineId": "test-device",
            "team": [{"unitId": 100101, "slot": 1}]}


class BattleRecordsExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "records.sqlite3"
        self.store = RecordStore(self.path)

    def get(self, path, token="", headers=None):
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(service=Service(self.path, token=token))
        handler.path = path
        handler.headers = headers or {}
        handler._json = Mock()
        handler.do_GET()
        handler._json.assert_called_once()
        return handler._json.call_args.args

    def test_pages_are_oldest_first_and_snapshot_excludes_new_uploads(self):
        for key in range(5):
            self.store.insert(record(key))
        first = self.store.export(limit=2)
        self.assertEqual([item["recordId"] for item in first["records"]], ["0", "1"])
        self.assertEqual(first["count"], 2)
        self.assertEqual(first["nextCursor"], 2)
        self.assertEqual(first["snapshot"], 5)
        self.assertEqual(first["total"], 5)
        self.assertTrue(first["hasMore"])
        self.assertIn("receivedAt", first["records"][0])
        self.assertTrue(first["records"][0]["stageName"])
        self.store.insert(record("new"))
        second = self.store.export(after=first["nextCursor"], until=first["snapshot"], limit=2)
        final = self.store.export(after=second["nextCursor"], until=first["snapshot"], limit=2)
        self.assertEqual([item["recordId"] for item in second["records"]], ["2", "3"])
        self.assertEqual([item["recordId"] for item in final["records"]], ["4"])
        self.assertEqual(final["total"], 5)
        self.assertEqual(final["snapshot"], 5)
        self.assertEqual(final["nextCursor"], 5)
        self.assertFalse(final["hasMore"])
        self.assertEqual(self.store.export(after=5)["records"][0]["recordId"], "new")

    def test_empty_pages_keep_the_requested_cursor(self):
        empty = self.store.export()
        self.assertEqual(empty, {"records": [], "count": 0, "nextCursor": 0,
                                 "hasMore": False, "snapshot": 0, "total": 0})
        beyond = self.store.export(after=10)
        self.assertEqual(beyond["nextCursor"], 10)
        self.assertEqual(beyond["records"], [])
        self.assertFalse(beyond["hasMore"])

    def test_export_can_read_every_row_beyond_dashboard_limit_without_writing(self):
        for key in range(1005):
            self.store.insert(record(key))
        before = self.path.read_bytes()
        rows, cursor, snapshot = [], 0, None
        while True:
            page = self.store.export(after=cursor, until=snapshot, limit=500)
            rows.extend(page["records"])
            cursor, snapshot = page["nextCursor"], page["snapshot"]
            if not page["hasMore"]:
                break
        self.assertEqual(len(rows), 1005)
        self.assertEqual(len({item["recordId"] for item in rows}), 1005)
        self.assertEqual(len(self.store.list(limit=9999)), 1000)
        self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_legacy_rows_do_not_stop_cursor_progress(self):
        for key in range(3):
            self.store.insert(record(key))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE battle_records SET record_json='broken' WHERE record_id='0'")
            db.execute("UPDATE battle_records SET record_json='[]' WHERE record_id='1'")
            db.commit()
        first = self.store.export(limit=2)
        self.assertEqual(first["records"], [])
        self.assertEqual(first["nextCursor"], 2)
        self.assertTrue(first["hasMore"])
        self.assertEqual(self.store.export(after=2, until=first["snapshot"])["count"], 1)

    def test_http_export_requires_configured_auth_and_preserves_list_endpoint(self):
        self.store.insert(record("one"))
        self.assertEqual(self.get("/api/records/export", token="export-test-key")[0], 401)
        for header in ({"X-API-Key": "export-test-key"},
                       {"Authorization": "Bearer export-test-key"}):
            status, body = self.get("/api/records/export", token="export-test-key", headers=header)
            self.assertEqual(status, 200)
            self.assertEqual(body["count"], 1)
        self.assertEqual(self.get("/api/records", token="export-test-key")[1]["count"], 1)

    def test_http_without_token_and_strict_query_validation(self):
        self.assertEqual(self.get("/api/records/export")[1]["snapshot"], 0)
        invalid = ("after=", "after=-1", "after=1.5", "after=%2B1", "after=1&after=2",
                   "until=", "until=-1", "after=2&until=1", "limit=0", "limit=1001",
                   "limit=wrong", "limit=1&limit=2", "other=1", "after",
                   "after=9223372036854775808", "until=9223372036854775808")
        for query in invalid:
            with self.subTest(query=query):
                self.assertEqual(self.get("/api/records/export?" + query)[0], 400)


if __name__ == "__main__":
    unittest.main()
