"""Full-history client synchronization uses fake responses and HTTP transports."""
import io
import json
import unittest
from email.message import Message
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

import battle_analysis_sync as sync


def page(records=(), *, cursor=0, more=False, snapshot=0, total=0):
    return {"records": list(records), "count": len(records), "nextCursor": cursor,
            "hasMore": more, "snapshot": snapshot, "total": total}


class FakeStore:
    def __init__(self):
        self.records = {}
        self.calls = []

    def import_records(self, records):
        self.calls.append(list(records))
        result = {"seen": len(records), "imported": 0, "duplicates": 0, "invalid": 0}
        for record in records:
            if not isinstance(record, dict) or not record.get("recordId"):
                result["invalid"] += 1
            elif record["recordId"] in self.records:
                result["duplicates"] += 1
            else:
                result["imported"] += 1
                self.records[record["recordId"]] = record
        return result


class Response(io.BytesIO):
    def __init__(self, payload, headers=None):
        super().__init__(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
        self.headers = headers or {}


class FakeOpener:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        item = next(self.responses)
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, Response) else Response(item)


class BattleAnalysisSyncTests(unittest.TestCase):
    def run_sync(self, pages, store=None, url="https://example.invalid", **kwargs):
        opener = FakeOpener(pages)
        with patch.object(sync, "build_opener", return_value=opener):
            result = sync.sync_server(store or FakeStore(), url, **kwargs)
        return result, opener

    def test_multiple_pages_with_duplicates_invalid_and_snapshot(self):
        progress, store = [], FakeStore()
        store.records["existing"] = {"recordId": "existing"}
        result, opener = self.run_sync([
            page([{"recordId": "existing"}, {"recordId": "new"}],
                 cursor=20, more=True, snapshot=60, total=4),
            page([{"recordId": "new"}, {"bad": True}], cursor=60, snapshot=60, total=4),
        ], store, url="https://example.invalid/api/records", token="my-secret", progress=progress.append)
        self.assertEqual(result, dict(seen=4, imported=1, duplicates=2, invalid=1, snapshot=60, total=4))
        first, second = [request for request, _ in opener.requests]
        self.assertEqual(first.full_url, "https://example.invalid/api/records/export?after=0&limit=500")
        self.assertEqual(parse_qs(urlsplit(second.full_url).query),
                         {"after": ["20"], "until": ["60"], "limit": ["500"]})
        self.assertEqual(first.get_header("X-api-key"), "my-secret")
        self.assertTrue(all(timeout == 30 for _, timeout in opener.requests))
        self.assertTrue(progress)
        self.assertNotIn("my-secret", "".join(progress))

    def test_accepts_supported_urls_and_omits_empty_token(self):
        for path in ("", "/", "/api/records", "/api/records/", "/api/records/export", "/api/records/export/"):
            with self.subTest(path=path):
                result, opener = self.run_sync([page()], url="http://localhost:1234" + path)
                self.assertEqual(result["seen"], 0)
                self.assertNotIn("X-api-key", opener.requests[0][0].headers)
                self.assertTrue(opener.requests[0][0].full_url.startswith("http://localhost:1234/api/records/export?"))

    def test_rejects_unsafe_and_unrelated_urls_before_network(self):
        for url in ("", "file:///data", "ftp://localhost", "http://user:secret@localhost",
                    "http://localhost?token=secret", "http://localhost?", "http://localhost/#",
                    "http://localhost/#fragment", "http://localhost/other", "http://localhost:abc",
                    "http://localhost:0", "http://localhost\\@elsewhere", "http://local\nhost"):
            with self.subTest(url=url), patch.object(sync, "build_opener") as opener:
                with self.assertRaises(sync.SyncError) as error:
                    sync.sync_server(FakeStore(), url)
                self.assertNotIn("secret", str(error.exception))
                opener.assert_not_called()

    def test_rejects_malformed_token_without_echoing_it(self):
        for token in ("secret\r\nX-Evil: true", "secret\x00", "secret😀", None):
            with self.subTest(token=token):
                with self.assertRaises(sync.SyncError) as error:
                    sync.sync_server(FakeStore(), "https://example.invalid", token)
                self.assertNotIn("secret", str(error.exception))

    def test_old_server_is_not_mistaken_for_complete_download(self):
        for payload in ({"records": [{"recordId": "latest"}], "count": 1},
                        {"records": [], "count": 0, "nextCursor": 0, "hasMore": False, "total": 0}):
            with self.subTest(payload=payload):
                store = FakeStore()
                with self.assertRaisesRegex(sync.SyncError, "服务器尚不支持全量同步.*battle_records.sqlite3"):
                    self.run_sync([payload], store)
                self.assertEqual(store.calls, [])

    def test_rejects_invalid_metadata_and_nonadvancing_cursor(self):
        cases = [[], b"not json", page([{}], cursor=1, snapshot=1, total=0),
                 dict(page(), count=True), dict(page(), hasMore=0), dict(page(), records={}),
                 dict(page(), snapshot="0"), dict(page(), count=1),
                 page([{}], cursor=0, more=True, snapshot=3, total=3),
                 page([{}], cursor=4, snapshot=3, total=3),
                 page([], cursor=3, more=True, snapshot=3, total=3),
                 page([{}], cursor=1, snapshot=2000, total=2000),
                 page([], cursor=0, snapshot=2000, total=2000),
                 page([], cursor=-1)]
        for payload in cases:
            with self.subTest(payload=payload), self.assertRaises(sync.SyncError):
                self.run_sync([payload])

    def test_snapshot_or_total_changes_stop_before_importing_page(self):
        for second in (page([{"recordId": "b"}], cursor=3, snapshot=4, total=3),
                       page([{"recordId": "b"}], cursor=3, snapshot=3, total=2)):
            with self.subTest(second=second):
                store = FakeStore()
                with self.assertRaises(sync.SyncError):
                    self.run_sync([page([{"recordId": "a"}], cursor=1, more=True, snapshot=3, total=3), second], store)
                self.assertEqual(list(store.records), ["a"])

    def test_empty_page_can_advance_past_corrupt_legacy_rows(self):
        result, _ = self.run_sync([
            page([], cursor=500, more=True, snapshot=700, total=700),
            page([{"recordId": "good"}], cursor=700, snapshot=700, total=700),
        ])
        self.assertEqual(result["seen"], 1)
        self.assertEqual(result["total"], 700)

    def test_page_limit_stops_endless_empty_responses(self):
        store = FakeStore()
        with patch.object(sync, "_MAX_PAGES", 2):
            with self.assertRaisesRegex(sync.SyncError, "分页次数"):
                self.run_sync([page([], cursor=i, more=True, snapshot=100, total=100)
                               for i in (1, 2, 3)], store)
        self.assertEqual(len(store.calls), 2)

    def test_failure_then_retry_preserves_pages_and_deduplicates(self):
        store = FakeStore()
        first = page([{"recordId": "a"}], cursor=1, more=True, snapshot=2, total=2)
        with self.assertRaisesRegex(sync.SyncError, "无法连接") as error:
            self.run_sync([first, URLError("https://secret.invalid/?token=private-token")],
                          store, token="private-token")
        self.assertNotIn("private-token", str(error.exception))
        self.assertEqual(list(store.records), ["a"])
        result, _ = self.run_sync([first, page([{"recordId": "b"}], cursor=2, snapshot=2, total=2)], store)
        self.assertEqual((result["imported"], result["duplicates"]), (1, 1))

    def test_cancellation_is_identifiable_and_preserves_completed_pages(self):
        store = FakeStore()
        opener = FakeOpener([page([{"recordId": "a"}], cursor=1, more=True, snapshot=2, total=2)])
        with patch.object(sync, "build_opener", return_value=opener):
            with self.assertRaises(sync.SyncCancelled):
                sync.sync_server(store, "https://example.invalid", cancel=lambda: bool(store.calls))
        self.assertEqual(list(store.records), ["a"])
        self.assertEqual(len(opener.requests), 1)
        with patch.object(sync, "build_opener", return_value=opener):
            with self.assertRaises(sync.SyncCancelled):
                sync.sync_server(store, "https://example.invalid", cancel=lambda: True)
        self.assertEqual(len(opener.requests), 1)

    def test_response_size_limit_applies_with_and_without_content_length(self):
        for headers in ({}, {"Content-Length": "17"}, {"Content-Length": "invalid"}):
            with self.subTest(headers=headers), patch.object(sync, "MAX_RESPONSE_BYTES", 16):
                with self.assertRaises(sync.SyncError):
                    self.run_sync([Response(b"x" * 17, headers)])

    def test_token_redirect_is_blocked_before_any_cross_origin_request(self):
        requests = []
        class Transport(HTTPHandler):
            def http_open(self, request):
                requests.append(request)
                headers = Message()
                headers["Location"] = "http://other.invalid/stolen"
                result = addinfourl(io.BytesIO(b"redirect body"), headers, request.full_url, 302)
                result.msg = "Found"
                return result
        def make_opener(*handlers):
            # Keep urllib's actual redirect and error processors, replacing only
            # the HTTP transport so no connection is attempted in this test.
            return build_opener(*handlers, Transport(), ProxyHandler({}))
        with patch.object(sync, "build_opener", side_effect=make_opener):
            with self.assertRaisesRegex(sync.SyncError, "重定向") as error:
                sync.sync_server(FakeStore(), "http://source.invalid", token="test-token-private")
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].get_header("X-api-key"), "test-token-private")
        self.assertEqual(urlsplit(requests[0].full_url).hostname, "source.invalid")
        self.assertNotIn("test-token-private", str(error.exception))

    def test_http_errors_are_friendly_and_do_not_echo_response_body(self):
        for status, phrase in ((401, "认证失败"), (403, "拒绝访问"),
                               (404, "服务器尚不支持全量同步"), (500, "HTTP 500")):
            with self.subTest(status=status):
                class Transport(HTTPHandler):
                    def http_open(self, request):
                        result = addinfourl(io.BytesIO(b"private-token"), Message(), request.full_url, status)
                        result.msg = "Test error"
                        return result
                def make_opener(*handlers):
                    return build_opener(*handlers, Transport(), ProxyHandler({}))
                with patch.object(sync, "build_opener", side_effect=make_opener):
                    with self.assertRaisesRegex(sync.SyncError, phrase) as error:
                        sync.sync_server(FakeStore(), "http://source.invalid", token="private-token")
                self.assertNotIn("private-token", str(error.exception))


if __name__ == "__main__":
    unittest.main()
