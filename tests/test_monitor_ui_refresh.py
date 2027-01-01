import os
from pathlib import Path
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from lanly_gpu_settings import SharedLanlyGpuSettings
from liming_maze_assistant import App
from runtime_support import configuration_lock


class MonitorUiRefreshTests(unittest.TestCase):
    def test_hidden_log_skips_scroll_layout_and_visible_log_keeps_reading_position(self):
        project = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(project / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(project / '.build_tcl/tk8.6')
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.attributes('-alpha', 0.0)
        widget = tk.Text(root, width=1, height=6, wrap='word')
        app = SimpleNamespace(log_text=widget, _ui_log_line_count=0, _ui_log_max_lines=12000)
        original_view, original_see = widget.yview, widget.see
        widget.yview, widget.see = Mock(wraps=original_view), Mock(wraps=original_see)
        App._append_log_lines_ui(app, [f'旧日志 {i}' for i in range(35)])
        widget.yview.assert_not_called()
        widget.see.assert_not_called()

        root.geometry('480x180')
        widget.pack(fill='both', expand=True)
        root.update()
        original_view('20.0')
        root.update()
        App._append_log_lines_ui(app, ['新日志 A', '新日志 B'])
        widget.see.assert_not_called()
        self.assertEqual(widget.index('@0,0'), '20.0')
        original_see('end')
        root.update()
        App._append_log_lines_ui(app, ['新日志 C\n新日志 D'])
        widget.see.assert_called_once_with('end')
        self.assertEqual(app._ui_log_line_count, 39)
        self.assertTrue(widget.get('end-3l', 'end-1c').endswith('新日志 C\n新日志 D\n'))

    def test_passive_gpu_poll_skips_a_busy_writer_and_applies_after_release(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SharedLanlyGpuSettings(directory)
            self.assertFalse(settings.ensure())
            app = SimpleNamespace(_shared_lanly_gpu_settings=settings, _shared_lanly_gpu_seen=False,
                                  cfg=SimpleNamespace(data={'monitor': {'lanly_use_gpu': False}}),
                                  _on_lanly_settings_changed=Mock(), log=Mock())
            settings.set(True)
            with configuration_lock(settings.lock_dir):
                App._poll_shared_lanly_gpu(app)
                self.assertFalse(app._shared_lanly_gpu_seen)
                app.log.assert_not_called()
            app._shared_lanly_gpu_poll_at = 0
            App._poll_shared_lanly_gpu(app)
            self.assertTrue(app._shared_lanly_gpu_seen)
            app._on_lanly_settings_changed.assert_called_once()
