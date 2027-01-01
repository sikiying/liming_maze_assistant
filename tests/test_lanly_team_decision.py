"""Protocol, account isolation and unsafe-party rejection at the HTTP boundary."""
from copy import deepcopy
import json
import socket
import unittest
from unittest.mock import Mock, patch

from lanly_team_decision import LanlyDecisionError, LanlyTeamDecisionClient, build_team_request


def state(**changes):
    value = dict(enter_id=42, region=2, block_id=20101, difficulty=5, gold=1200,
                 owned_unit_ids=list(range(100101, 100121)), owned_relic_ids=[40001],
                 quest_id=770212201, party_count=1)
    value.update(changes)
    return value


PARTY = list(range(100101, 100106))
OTHER = list(range(100106, 100111))


class LanlyBoundaryTests(unittest.TestCase):
    def client(self):
        client = LanlyTeamDecisionClient()
        client._post = Mock(side_effect=lambda uid, body: {
            "request_id": body["request_id"], "action": "team", "parties": [PARTY]})
        return client

    def test_request_is_whitelisted_and_preserves_relic_stacks(self):
        body = build_team_request(state(owned_relic_ids=[40001, 40001], token="SECRET",
                                        account_training=None, viewer_id=12345,
                                        nested={"session": "SECRET"}))
        self.assertEqual(body["owned_relic_ids"], [40001, 40001])
        self.assertNotIn("SECRET", json.dumps(body))
        self.assertNotIn("viewer_id", body)
        self.assertEqual(body["protocol_version"], 1)
        self.assertEqual(body["kind"], "team")

    def test_plan_is_stable_between_frames_and_return_values_cannot_mutate_cache(self):
        client = self.client()
        first = client.decide(101, state())
        first["parties"][0].clear()
        self.assertEqual(client.decide(101, state())["parties"], [PARTY])
        self.assertEqual(client._post.call_count, 1)
        client.decide(101, state(gold=1300))
        self.assertEqual(client._post.call_count, 2)

    def test_actual_loss_invalidates_plan_sends_full_history_and_deduplicates_event(self):
        client = self.client()
        client.decide(101, state())
        self.assertTrue(client.record_attempt(101, state(), [PARTY], event_id="battle-1"))
        self.assertFalse(client.record_attempt(101, state(), [PARTY], event_id="battle-1"))
        client._post.side_effect = lambda uid, body: {
            "request_id": body["request_id"], "action": "team", "parties": [OTHER]}
        self.assertEqual(client.decide(101, state())["parties"], [OTHER])
        body = client._post.call_args.args[1]
        self.assertEqual(body["past_attempts"], [{"parties": [PARTY], "outcome": "defeat"}])
        client.record_attempt(101, state(), [OTHER], event_id="battle-2")
        client._post.side_effect = lambda uid, body: {
            "request_id": body["request_id"], "action": "manual", "defeat_count": 2, "max_retries": 1}
        self.assertEqual(client.decide(101, state())["action"], "manual")
        self.assertEqual(len(client._post.call_args.args[1]["past_attempts"]), 2)

    def test_histories_do_not_cross_account_run_node_or_quest(self):
        client = self.client()
        client.record_attempt(101, state(), [PARTY], event_id="battle-1")
        for uid, snapshot in [(102, state()), (101, state(enter_id=43)),
                              (101, state(block_id=20102)), (101, state(quest_id=770212202))]:
            client.decide(uid, snapshot)
            self.assertEqual(client._post.call_args.args[1]["past_attempts"], [])

    def test_cache_only_invalidation_preserves_real_attempt_history(self):
        client = self.client()
        client.record_attempt(101, state(), [OTHER], event_id="battle-1")
        client.decide(101, state())
        client.invalidate()
        client.decide(101, state())
        self.assertEqual(client._post.call_count, 2)
        self.assertEqual(client._post.call_args.args[1]["past_attempts"],
                         [{"parties": [OTHER], "outcome": "defeat"}])

    def test_bad_request_stops_before_network(self):
        client = self.client()
        for changes in ({"difficulty": 4}, {"enter_id": 0}, {"block_id": 0},
                        {"owned_unit_ids": [100101, 100101]}, {"gold": True},
                        {"unit_npc_flags": [{"unit_id": 123, "is_npc": True}]},
                        {"account_training": {}}):
            with self.subTest(changes=changes), self.assertRaises(LanlyDecisionError):
                client.decide(101, state(**changes))
        client._post.assert_not_called()

    def test_rejects_bad_response_without_using_unsafe_plan(self):
        for parties in ([[100101] * 5], [[100101, 100102, 100103, 100104, 999999]],
                        [PARTY, OTHER], [[]], [PARTY[:4]], [[True, 100102, 100103, 100104, 100105]]):
            client = self.client()
            client._post.side_effect = lambda uid, body: {
                "request_id": body["request_id"], "action": "team", "parties": parties}
            with self.subTest(parties=parties), self.assertRaises(LanlyDecisionError):
                client.decide(101, state())
        client = self.client()
        client._post.return_value = {"request_id": "OLD", "action": "team", "parties": [PARTY]}
        client._post.side_effect = None
        with self.assertRaisesRegex(LanlyDecisionError, "不匹配"):
            client.decide(101, state())

    def test_rejects_upstream_returning_the_same_defeated_formation(self):
        client = self.client()
        client.record_attempt(101, state(), [list(reversed(PARTY))], event_id="battle-1")
        with self.assertRaisesRegex(LanlyDecisionError, "已失败"):
            client.decide(101, state())

    def test_boss_count_and_cross_party_uniqueness(self):
        three = [PARTY, OTHER, list(range(100111, 100116))]
        for region, returned in [(3, three[:1]), (3, three[:2]), (3, three), (5, three)]:
            client = self.client()
            client._post.side_effect = lambda uid, body: {
                "request_id": body["request_id"], "action": "team", "parties": returned}
            self.assertEqual(len(client.decide(101, state(region=region, party_count=3))["parties"]), len(returned))
        for returned in (three[:1], [PARTY, OTHER, PARTY]):
            client = self.client()
            client._post.side_effect = lambda uid, body: {
                "request_id": body["request_id"], "action": "team", "parties": returned}
            with self.assertRaises(LanlyDecisionError):
                client.decide(101, state(region=5, party_count=3))

    def test_small_single_pool_and_non_team_actions(self):
        client = self.client()
        client._post.side_effect = lambda uid, body: {
            "request_id": body["request_id"], "action": "team", "parties": [[100101, 100102]]}
        self.assertEqual(client.decide(101, state(owned_unit_ids=[100101, 100102]))["parties"], [[100101, 100102]])
        for action in ("noop", "manual", "retry_run"):
            client = self.client()
            client._post.side_effect = lambda uid, body: {"request_id": body["request_id"], "action": action}
            self.assertEqual(client.decide(101, state()), {"action": action})

    def test_late_response_is_rejected_after_clear_or_new_failure(self):
        for change in (lambda client: client.clear(),
                       lambda client: client.record_attempt(101, state(), [OTHER], event_id="new-loss")):
            client = self.client()
            def respond(uid, body):
                change(client)
                return {"request_id": body["request_id"], "action": "team", "parties": [PARTY]}
            client._post.side_effect = respond
            with self.assertRaisesRegex(LanlyDecisionError, "状态已变化"):
                client.decide(101, state())


class HttpTransportTests(unittest.TestCase):
    def connection(self, body, status=200):
        response = Mock(status=status)
        response.read.return_value = body
        connection = Mock()
        connection.getresponse.return_value = response
        return connection

    def test_http_headers_utf8_request_id_and_no_environment_proxy(self):
        connection = self.connection(b"")
        def response():
            sent = json.loads(connection.request.call_args.kwargs["body"])
            return self.connection(json.dumps({"request_id": sent["request_id"], "action": "team", "parties": [PARTY]}).encode()).getresponse()
        connection.getresponse.side_effect = response
        with patch("lanly_team_decision.http.client.HTTPConnection", return_value=connection) as constructor:
            result = LanlyTeamDecisionClient("http://127.0.0.1:8769/", timeout=100).decide(101, state(account_name="测试"))
        constructor.assert_called_once_with("127.0.0.1", 8769, timeout=5)
        connection.sock.settimeout.assert_called_once_with(100)
        args = connection.request.call_args
        self.assertEqual(args.args, ("POST", "/labyrinth/decision"))
        self.assertEqual(args.kwargs["headers"]["uid"], "101")
        self.assertEqual(int(args.kwargs["headers"]["Content-Length"]), len(args.kwargs["body"]))
        self.assertEqual(result["parties"], [PARTY])
        connection.close.assert_called_once()

    def test_transport_errors_are_bounded_and_do_not_echo_server_or_secret_text(self):
        for connection, message in [(self.connection(b'{"token":"SECRET"}', 500), "HTTP 500"),
                                    (self.connection(b'not json SECRET'), "JSON"),
                                    (self.connection(b' ' * (1024 * 1024 + 1)), "过大")]:
            with patch("lanly_team_decision.http.client.HTTPConnection", return_value=connection):
                with self.assertRaises(LanlyDecisionError) as error:
                    LanlyTeamDecisionClient().decide(101, state())
            self.assertIn(message, str(error.exception))
            self.assertNotIn("SECRET", str(error.exception))
            connection.close.assert_called_once()
        connection = Mock()
        connection.request.side_effect = socket.timeout("SECRET")
        with patch("lanly_team_decision.http.client.HTTPConnection", return_value=connection):
            with self.assertRaisesRegex(LanlyDecisionError, "超时") as error:
                LanlyTeamDecisionClient().decide(101, state())
        self.assertNotIn("SECRET", str(error.exception))


if __name__ == "__main__":
    unittest.main()
