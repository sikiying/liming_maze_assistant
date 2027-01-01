"""Exercise OCR isolation with actual child exits, hangs and the real model."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from ocr_process import OCRProcessClient, OCRProcessUnavailable
from liming_maze_assistant import OCRWrapper, cv_imread_unicode, normalize_frame


def _crash_at_start(connection, log_dir):
    os._exit(77)


def _crash_at_read(connection, log_dir):
    connection.send({"ready": True})
    connection.recv()
    os._exit(78)


def _hang_at_start(connection, log_dir):
    time.sleep(60)


def _hang_at_read(connection, log_dir):
    connection.send({"ready": True})
    connection.recv()
    time.sleep(60)


class OCRProcessTests(unittest.TestCase):
    def test_real_model_runs_and_reuses_one_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            client = OCRProcessClient(directory)
            self.addCleanup(client.close)
            pid = client._process.pid
            frame = normalize_frame(cv_imread_unicode(str(Path(__file__).parent / 'fixtures/guild_selection_unstarted.png')))
            crop = frame[54:96, 215:625].copy()
            for _ in range(2):
                result, _ = client(crop, use_det=False, use_cls=False, use_rec=True)
                self.assertIn('公会', ''.join(str(row[0]) for row in result))
                self.assertEqual(client._process.pid, pid)
            self.assertTrue(Path(client.diagnostic_path).is_file())
            client.close()
            self.assertFalse(client._process.is_alive())

    def test_native_startup_exit_is_reported_without_exiting_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(OCRProcessUnavailable, '77.*0x0000004D'):
                OCRProcessClient(directory, _worker_target=_crash_at_start)

    def test_native_inference_exit_is_reported_and_worker_reaped(self):
        with tempfile.TemporaryDirectory() as directory:
            client = OCRProcessClient(directory, _worker_target=_crash_at_read)
            self.addCleanup(client.close)
            with self.assertRaisesRegex(OCRProcessUnavailable, '78.*0x0000004E'):
                client(None)
            self.assertFalse(client._process.is_alive())
            with self.assertRaisesRegex(OCRProcessUnavailable, '已停止'):
                client(None)

    def test_startup_hang_has_bounded_wait(self):
        with tempfile.TemporaryDirectory() as directory:
            start = time.monotonic()
            with self.assertRaisesRegex(OCRProcessUnavailable, '超过'):
                OCRProcessClient(directory, startup_timeout=.2, _worker_target=_hang_at_start)
            self.assertLess(time.monotonic() - start, 6)

    def test_inference_hang_has_bounded_wait_and_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            client = OCRProcessClient(directory, request_timeout=.2, _worker_target=_hang_at_read)
            self.addCleanup(client.close)
            start = time.monotonic()
            with self.assertRaisesRegex(OCRProcessUnavailable, '超过'):
                client(None)
            self.assertLess(time.monotonic() - start, 6)
            self.assertFalse(client._process.is_alive())

    def test_disabled_ocr_never_initializes_even_for_forced_recovery_reads(self):
        enabled = False
        wrapper = OCRWrapper(enabled_getter=lambda: enabled)
        with patch('liming_maze_assistant.OCRProcessClient') as factory:
            self.assertFalse(wrapper.available())
            self.assertEqual(wrapper.read(None), [])
            self.assertEqual(wrapper.read_line(None), ('', 0.0))
            factory.assert_not_called()
            enabled = True
            self.assertTrue(wrapper.available())
            factory.assert_called_once()
            enabled = False
            self.assertFalse(wrapper.available())
            factory.assert_called_once()

    def test_wrapper_disables_crashed_worker_instead_of_restarting_every_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            client = OCRProcessClient(directory, _worker_target=_crash_at_read)
            self.addCleanup(client.close)
            wrapper = OCRWrapper(logger=Mock())
            wrapper.engine = client
            self.assertEqual(wrapper.read(None), [])
            self.assertTrue(wrapper.failed)
            self.assertIsNone(wrapper.engine)
            with patch('liming_maze_assistant.OCRProcessClient') as factory:
                self.assertFalse(wrapper.available())
                self.assertEqual(wrapper.read_line(None), ('', 0.0))
                factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
