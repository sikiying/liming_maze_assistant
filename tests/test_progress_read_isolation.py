from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import gc
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from labyrinth_progress import (LabyrinthMapNode, LabyrinthProgressProvider,
                               LabyrinthProgressSnapshot, ProgressUnavailable, write_progress_snapshot)


class ProgressReadIsolationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "progress.json"
        self.snapshot = LabyrinthProgressSnapshot(100, 1, 1, 1, 1, time.time(), "fixture",
                            (LabyrinthMapNode(100, 1, 1, 1), LabyrinthMapNode(200, 1, 2, 1)))

    def test_failed_live_file_read_never_rolls_back_or_rewrites_proxy_progress(self):
        latest = replace(self.snapshot, current_block_id=200, column=2)
        write_progress_snapshot(self.path, latest)
        original = self.path.read_bytes()
        provider = LabyrinthProgressProvider(file_path=self.path)
        with patch.object(provider, "_read_file", side_effect=OSError("sharing violation")), \
             patch.object(provider, "_read_raw_capture", return_value=(self.snapshot.to_public_dict(), time.time())) as raw:
            with self.assertRaisesRegex(ProgressUnavailable, "等待代理更新"):
                provider.read()
            raw.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(provider.read().current_block_id, 200)

    def test_missing_progress_file_can_read_legacy_raw_without_publishing_over_proxy(self):
        provider = LabyrinthProgressProvider(file_path=self.path)
        with patch.object(provider, "_read_raw_capture", return_value=(self.snapshot.to_public_dict(), time.time())):
            self.assertEqual(provider.read().current_block_id, 100)
        self.assertFalse(self.path.exists())

    def test_invalid_json_object_cannot_reuse_previous_cached_snapshot(self):
        write_progress_snapshot(self.path, self.snapshot)
        provider = LabyrinthProgressProvider(file_path=self.path)
        self.assertEqual(provider.read().current_block_id, 100)
        self.path.write_text("{}", encoding="utf-8")
        with self.assertRaises(ProgressUnavailable):
            provider.read()

    def test_future_or_nonfinite_time_cannot_remain_permanently_fresh(self):
        provider = LabyrinthProgressProvider(file_path=self.path)
        for stamp in (time.time() + 3600, float('inf'), float('nan'), 'invalid timestamp'):
            with self.subTest(stamp=stamp):
                payload = self.snapshot.to_public_dict()
                payload['observedAt'] = stamp
                self.path.write_text(json.dumps(payload), encoding='utf-8')
                with self.assertRaises(ProgressUnavailable):
                    provider.read()

    def test_missing_timestamp_still_uses_file_time_for_legacy_snapshot(self):
        payload = self.snapshot.to_public_dict()
        del payload['observedAt']
        self.path.write_text(json.dumps(payload), encoding='utf-8')
        self.assertEqual(LabyrinthProgressProvider(file_path=self.path).read().current_block_id, 100)

    def test_parallel_publications_use_different_temporary_files(self):
        gc.collect()
        import os
        actual_replace = os.replace
        barrier = threading.Barrier(2)
        paths = []
        attempted = set()
        lock = threading.Lock()
        def replace_after_both_wrote(source, target):
            with lock:
                first = threading.get_ident() not in attempted
                attempted.add(threading.get_ident())
                if first:
                    paths.append(str(source))
            if first:
                barrier.wait(timeout=5)
            actual_replace(source, target)
        with patch("labyrinth_progress.os.replace", side_effect=replace_after_both_wrote), ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(write_progress_snapshot, self.path, snapshot)
                       for snapshot in (self.snapshot, replace(self.snapshot, current_block_id=200, column=2))]
            for future in futures:
                future.result(timeout=10)
        self.assertEqual(len(set(paths)), 2)
        self.assertIn(json.loads(self.path.read_text(encoding="utf-8"))["currentBlockId"], (100, 200))
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
