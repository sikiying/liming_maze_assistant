"""Offline checks for the worker-to-UI manual image captcha prompt."""
import io
import threading
import time
import tkinter as tk
import unittest
from tkinter import ttk
from unittest.mock import patch

from PIL import Image

from native_captcha import ImageCaptchaPrompt
from native_game_session import NativeGameError


class ImageCaptchaTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.cancel = threading.Event()
        self.prompt = ImageCaptchaPrompt(self.root, self.cancel)
        toplevel = tk.Toplevel
        def hidden_dialog(*args, **kwargs):
            dialog = toplevel(*args, **kwargs)
            dialog.withdraw()
            return dialog
        self.enterContext(patch('tkinter.Toplevel', side_effect=hidden_dialog))
        self.results = []
        self.worker = None

    def tearDown(self):
        self.cancel.set()
        self.prompt.close()
        if self.worker:
            self.worker.join(2)
        self.root.destroy()
        self.prompt = self.root = self.worker = None
        import gc
        gc.collect()

    def start(self):
        data = io.BytesIO()
        Image.new('RGB', (80, 30)).save(data, format='PNG')
        def work():
            try:
                self.results.append(self.prompt.request(data.getvalue()))
            except NativeGameError as exc:
                self.results.append(exc)
        self.worker = threading.Thread(target=work)
        self.worker.start()
        deadline = time.monotonic() + 2
        while self.prompt.window is None and self.worker.is_alive() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertIsNotNone(self.prompt.window)

    def test_only_manual_entry_is_returned_to_waiting_authentication(self):
        self.start()
        self.assertEqual(str(self.prompt.window.transient()), '')
        self.assertEqual(self.results, [])
        body = self.prompt.window.winfo_children()[0]
        entry = next(widget for widget in body.winfo_children() if isinstance(widget, ttk.Entry))
        button = next(widget for widget in body.winfo_children() if isinstance(widget, ttk.Button))
        entry.insert(0, 'human-code')
        button.invoke()
        self.worker.join(2)
        self.assertEqual(self.results, ['human-code'])
        self.assertIsNone(self.prompt.window)

    def test_closing_prompt_unblocks_worker_without_a_proof(self):
        self.start()
        self.prompt.close()
        self.worker.join(2)
        self.assertFalse(self.worker.is_alive())
        self.assertIsInstance(self.results[0], NativeGameError)
        self.assertIsNone(self.prompt.window)

    def test_cancellation_does_not_wait_for_user_input(self):
        self.start()
        self.cancel.set()
        self.worker.join(2)
        self.root.update()
        self.assertFalse(self.worker.is_alive())
        self.assertIsInstance(self.results[0], NativeGameError)


if __name__ == '__main__':
    unittest.main()
