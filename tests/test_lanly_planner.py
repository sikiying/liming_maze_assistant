"""Background inference stays bounded and cannot publish stale game plans."""
import threading
import time
import unittest
from unittest.mock import Mock

from lanly_planner import AsyncLanlyPlanner
from lanly_team_decision import LanlyDecisionError


class AsyncPlannerTests(unittest.TestCase):
    def planner(self, client=None, runtime=None, endpoint=None):
        client = client or Mock()
        if not client.decide.side_effect and not isinstance(client.decide.return_value, dict):
            client.decide.return_value = {"action": "team", "parties": [[1, 2, 3, 4, 5]]}
        factory = Mock(return_value=client)
        runtime = runtime or Mock(return_value="http://127.0.0.1:8081/labyrinth/decision")
        planner = AsyncLanlyPlanner("program", "state", endpoint=endpoint,
                                    client_factory=factory, runtime_factory=runtime)
        return planner, client, factory, runtime

    def ready(self, planner, uid=1, state=None, token="run1"):
        snapshot = {"node": 1} if state is None else state
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = planner.poll(uid, snapshot, token)
            if result["action"] != "pending":
                return result
            time.sleep(.001)
        self.fail("background inference did not finish")

    def wait_idle(self, planner):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            with planner._lock:
                if planner._thread is None:
                    return
            time.sleep(.001)
        self.fail("background inference did not release worker")

    def test_runtime_is_lazy_and_inference_does_not_block_or_duplicate_per_frame(self):
        started, release = threading.Event(), threading.Event()
        client = Mock()
        def compute(uid, snapshot):
            started.set()
            release.wait(2)
            return {"action": "team", "parties": [[1, 2, 3, 4, 5]]}
        client.decide.side_effect = compute
        planner, client, factory, runtime = self.planner(client)
        runtime.assert_not_called()
        self.assertEqual(planner.poll(1, {"node": 1}, "run1")["action"], "pending")
        self.assertTrue(started.wait(1))
        for _ in range(100):
            self.assertEqual(planner.poll(1, {"node": 1}, "run1")["action"], "pending")
        self.assertEqual(client.decide.call_count, 1)
        release.set()
        self.assertEqual(self.ready(planner)["action"], "team")
        for _ in range(5):
            self.assertEqual(self.ready(planner)["action"], "team")
        self.assertEqual(client.decide.call_count, 1)
        runtime.assert_called_once()

    def test_explicit_endpoint_skips_runtime_and_copies_results(self):
        planner, client, factory, runtime = self.planner(endpoint="http://127.0.0.1:9991")
        result = self.ready(planner)
        result["parties"][0].clear()
        self.assertEqual(self.ready(planner)["parties"], [[1, 2, 3, 4, 5]])
        factory.assert_called_once_with(endpoint="http://127.0.0.1:9991", timeout=100)
        runtime.assert_not_called()

    def test_error_is_cached_until_explicit_invalidation_or_new_input(self):
        client = Mock()
        client.decide.side_effect = LanlyDecisionError("服务没有就绪")
        planner, client, factory, runtime = self.planner(client)
        self.assertEqual(self.ready(planner), {"action": "error", "message": "服务没有就绪"})
        for _ in range(100):
            self.assertEqual(planner.poll(1, {"node": 1}, "run1")["action"], "error")
        self.assertEqual(client.decide.call_count, 1)
        planner.invalidate()
        self.assertEqual(self.ready(planner)["action"], "error")
        self.assertEqual(client.decide.call_count, 2)
        self.ready(planner, state={"node": 2})
        self.assertEqual(client.decide.call_count, 3)

    def test_old_state_result_is_discarded_without_starting_another_concurrent_worker(self):
        started, release = threading.Event(), threading.Event()
        client = Mock()
        def compute(uid, snapshot):
            if snapshot["node"] == 1:
                started.set()
                release.wait(2)
            return {"action": "team", "parties": [[snapshot["node"]]]}
        client.decide.side_effect = compute
        planner, client, factory, runtime = self.planner(client)
        planner.poll(1, {"node": 1}, "run1")
        self.assertTrue(started.wait(1))
        for _ in range(10):
            self.assertEqual(planner.poll(1, {"node": 2}, "run1")["action"], "pending")
        self.assertEqual(client.decide.call_count, 1)
        release.set()
        self.wait_idle(planner)
        self.assertEqual(self.ready(planner, state={"node": 2})["parties"], [[2]])
        self.assertEqual(client.decide.call_count, 2)

    def test_source_invalidation_cancels_publication_and_preserves_history_by_default(self):
        started, release = threading.Event(), threading.Event()
        client = Mock()
        def compute(uid, snapshot):
            started.set()
            release.wait(2)
            return {"action": "manual"}
        client.decide.side_effect = compute
        planner, client, factory, runtime = self.planner(client)
        planner.poll(1, {"node": 1}, "run1")
        self.assertTrue(started.wait(1))
        planner.invalidate()
        client.clear.assert_not_called()
        release.set()
        self.wait_idle(planner)
        self.assertIsNone(planner._ready)
        planner.invalidate(clear_history=True)
        client.clear.assert_called_once()

    def test_runtime_startup_errors_are_stable_and_never_create_a_client(self):
        runtime = Mock(side_effect=RuntimeError("运行时缺失"))
        planner, client, factory, runtime = self.planner(runtime=runtime)
        self.assertEqual(self.ready(planner), {"action": "error", "message": "运行时缺失"})
        self.ready(planner)
        runtime.assert_called_once()
        factory.assert_not_called()

    def test_context_token_account_and_options_all_change_fingerprint(self):
        planner, client, factory, runtime = self.planner()
        self.ready(planner)
        self.ready(planner, uid=2)
        self.ready(planner, uid=2, token="run2")
        planner.options["candidates"] = 128
        self.ready(planner, uid=2, token="run2")
        self.assertEqual(client.decide.call_count, 4)
        self.assertEqual(runtime.call_args.kwargs["options"], {"candidates": 128})

    def test_recorded_real_attempt_invalidates_plan_but_duplicate_event_does_not(self):
        planner, client, factory, runtime = self.planner()
        self.ready(planner)
        client.record_attempt.return_value = True
        self.assertTrue(planner.record_attempt(1, {"node": 1}, [[1, 2, 3, 4, 5]], event_id="b1"))
        self.ready(planner)
        self.assertEqual(client.decide.call_count, 2)
        client.record_attempt.return_value = False
        self.assertFalse(planner.record_attempt(1, {"node": 1}, [[1, 2, 3, 4, 5]], event_id="b1"))
        self.ready(planner)
        self.assertEqual(client.decide.call_count, 2)
        client.clear.assert_not_called()

    def test_bad_non_json_state_cannot_leave_old_plan_available(self):
        planner, client, factory, runtime = self.planner()
        self.ready(planner)
        self.assertEqual(planner.poll(1, {"bad": float("nan")})["action"], "error")
        self.assertIsNone(planner._ready)


if __name__ == "__main__":
    unittest.main()
