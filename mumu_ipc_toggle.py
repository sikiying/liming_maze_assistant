"""Shared screenshot policy control for the manager and each assistant window."""
import time
import tkinter as tk
from tkinter import messagebox, ttk

from runtime_support import ConfigurationBusyError
from shared_toggle_settings import SharedMuMuIpcSettings


class MuMuIpcToggle(ttk.Checkbutton):
    def __init__(self, bar, notify, capture=None):
        self.settings = SharedMuMuIpcSettings(bar.data_dir)
        self._notify = notify
        self._capture = capture
        self._error = ''
        self._next_poll = 0.
        self.enabled = True
        self.variable = tk.BooleanVar(master=bar, value=True)
        super().__init__(bar, text=self.settings.label, variable=self.variable, command=self._save)
        self.poll(initial=True)

    def _apply(self, enabled, *, initial=False):
        self.enabled = enabled
        self.variable.set(enabled)
        # Only publish plain Python data to the capture worker. Never call Tk
        # or read the settings file on the screenshot hot path.
        if self._capture is not None:
            self._capture.force_mumu_ipc = enabled
        if not initial:
            self._notify('所有账户已强制启用 MuMu IPC，连接中断时暂停操作并重连。' if enabled
                         else '已取消强制启用 MuMu IPC，所有账户按第 24 页截图方式运行。')

    def poll(self, *, initial=False):
        now = time.monotonic()
        if not initial and now < self._next_poll:
            return
        self._next_poll = now + .5
        try:
            enabled = self.settings.read() if initial else self.settings.poll()
        except ConfigurationBusyError:
            return
        except (OSError, ValueError) as exc:
            if str(exc) != self._error:
                self._error = str(exc)
                self._notify('读取 MuMu IPC 设置失败，保留当前设置。' + self._error)
            return
        self._error = ''
        if initial or enabled != self.enabled:
            self._apply(enabled, initial=initial)

    def _save(self):
        try:
            enabled = self.settings.set(self.variable.get())
        except (OSError, ValueError) as exc:
            self.variable.set(self.enabled)
            messagebox.showerror('保存 MuMu IPC 设置失败', str(exc), parent=self.winfo_toplevel())
            return
        self._apply(enabled)
