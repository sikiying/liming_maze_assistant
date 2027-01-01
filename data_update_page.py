"""Nonblocking server data checks and explicit, page-scoped local updates."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk

from config_data_sync import DATASETS, data_url, download_bundle, load_baseline, plan_updates, read_local
from runtime_support import atomic_json


class DataUpdatePage(ttk.Frame):
    def __init__(self, parent, *, app_dir, update_url, prepare, can_apply, apply_result):
        super().__init__(parent, padding=12)
        self.app_dir = Path(app_dir)
        self.prepare, self.can_apply, self.apply_result = prepare, can_apply, apply_result
        self.busy, self.worker, self._closed = False, None, False
        self._events = queue.Queue()
        self.remote = self.expected = self.baseline = self.source = None
        self.values = self.next_baseline = None
        self.checked_keys = ()
        try:
            initial_url = data_url(update_url)
        except ValueError:
            initial_url = ''
        self.settings_path = self.app_dir / 'config/data_update_settings.json'
        try:
            settings = json.loads(self.settings_path.read_text(encoding='utf-8-sig'))
            initial_url = settings.get('url') or initial_url
        except (OSError, ValueError, AttributeError):
            pass
        self.url_var = tk.StringVar(master=self, value=initial_url)
        self.mode_var = tk.StringVar(master=self, value='incremental')
        self.status_var = tk.StringVar(master=self, value='选择要拉取的页面并检查数据；应用前请先停止正在运行的任务。')
        self.columnconfigure(0, weight=1)
        ttk.Label(self, text='页面数据更新', font=('Microsoft YaHei UI', 14, 'bold')).grid(row=0, column=0, sticky='w')
        source = ttk.Frame(self)
        source.grid(row=1, column=0, sticky='ew', pady=10)
        source.columnconfigure(1, weight=1)
        ttk.Label(source, text='数据地址：').grid(row=0, column=0)
        self.url_entry = ttk.Entry(source, textvariable=self.url_var)
        self.url_entry.grid(row=0, column=1, sticky='ew', padx=6)
        self.check_button = ttk.Button(source, text='检查页面数据', command=self.check)
        self.check_button.grid(row=0, column=2)
        pages = ttk.LabelFrame(self, text='选择页面（只更新勾选的数据）', padding=8)
        pages.grid(row=2, column=0, sticky='ew')
        pages.columnconfigure(0, weight=1); pages.columnconfigure(1, weight=1)
        self.page_vars = {}
        self.page_checks = []
        for index, (key, spec) in enumerate(DATASETS.items()):
            var = self.page_vars[key] = tk.BooleanVar(master=self, value=True)
            button = ttk.Checkbutton(pages, text=spec.label, variable=var, command=self._invalidate)
            button.grid(row=index // 2, column=index % 2, sticky='w', padx=6, pady=4)
            self.page_checks.append(button)
        modes = ttk.Frame(self)
        modes.grid(row=3, column=0, sticky='ew', pady=(12, 8))
        ttk.Radiobutton(modes, text='增量更新（若本地已修改则不替换）', value='incremental',
                        variable=self.mode_var, command=self._preview).pack(side='left', padx=(0, 18))
        ttk.Radiobutton(modes, text='替换本地', value='replace', variable=self.mode_var,
                        command=self._preview).pack(side='left')
        self.tree = ttk.Treeview(self, columns=('page', 'added', 'updated', 'kept', 'same', 'removed'),
                                 show='headings', height=8)
        for key, title, width in [('page', '页面', 230), ('added', '新增', 65), ('updated', '更新', 65),
                                   ('kept', '保留本地', 85), ('same', '一致', 65), ('removed', '移除', 65)]:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=55, stretch=key == 'page')
        self.tree.grid(row=4, column=0, sticky='nsew')
        self.rowconfigure(4, weight=1)
        ttk.Label(self, text='增量模式保留本地新增、修改和删除；替换模式以服务器所选页面为准。应用前自动备份。',
                  foreground='#666666', wraplength=780).grid(row=5, column=0, sticky='w', pady=(9, 4))
        ttk.Label(self, text='同步第 24 页的截图与配队参数及第 28 页的部分等待和校验参数。设备路径、账号、凭据、当前进度及多账号管理配置保留在本机。',
                  foreground='#666666', wraplength=780).grid(row=6, column=0, sticky='w', pady=(0, 8))
        self.apply_button = ttk.Button(self, text='应用所选页面数据', command=self.apply, state='disabled')
        self.apply_button.grid(row=7, column=0, sticky='w')
        self.status_label = ttk.Label(self, textvariable=self.status_var, foreground='#315779', wraplength=800)
        self.status_label.grid(row=8, column=0, sticky='w', pady=10)
        self._timer = self.after(100, self._poll)

    def _keys(self):
        return tuple(key for key, var in self.page_vars.items() if var.get())

    def _invalidate(self):
        self.expected = self.values = None
        self.apply_button.configure(state='disabled')
        self.tree.delete(*self.tree.get_children())
        self.status_var.set('页面选择已变化，请重新检查。')

    def check(self):
        if self.busy:
            return
        keys = self._keys()
        try:
            if not keys:
                raise ValueError('请至少选择一个页面')
            source = self.url_var.get().strip()
            data_url(source)  # Validate without changing a custom JSON path.
            self.can_apply()
            self.prepare(keys)
            expected = read_local(self.app_dir, keys)
            baseline = load_baseline(self.app_dir, source)
            atomic_json(self.settings_path, {'url': source})
        except Exception as exc:
            self.status_var.set(f'暂未检查：{exc}')
            return
        self._invalidate()
        self.busy = True
        self.check_button.configure(state='disabled')
        self.url_entry.configure(state='disabled')
        for button in self.page_checks:
            button.configure(state='disabled')
        self.status_var.set('正在读取服务器页面数据…')
        events = self._events
        def worker():
            try:
                events.put(('ok', (source, keys, expected, baseline, download_bundle(source))))
            except Exception as exc:
                events.put(('error', str(exc)))
        self.worker = threading.Thread(target=worker, daemon=True, name='page-data-download')
        self.worker.start()

    def _preview(self):
        self.apply_button.configure(state='disabled')
        if self.expected is None or self.remote is None:
            return
        try:
            self.values, self.next_baseline, counts = plan_updates(
                self.expected, self.remote['datasets'], self.baseline, self.checked_keys, self.mode_var.get())
            self.tree.delete(*self.tree.get_children())
            for key, row in counts.items():
                self.tree.insert('', 'end', iid=key, values=(DATASETS[key].label, *[row[name] for name in ('added', 'updated', 'kept', 'same', 'removed')]))
            self.apply_button.configure(state='normal')
            self.status_var.set('已读取服务器数据。' + ('增量更新将保留本地修改。' if self.mode_var.get() == 'incremental'
                                                   else '替换本地将移除所选页面的本地独有条目，并覆盖该页修改。') + '请核对表格后应用。')
        except Exception as exc:
            self.values = None
            self.status_var.set(f'无法准备数据更新：{exc}；本地数据未替换')

    def apply(self):
        if self.busy or self.values is None:
            return
        try:
            if self._keys() != self.checked_keys or self.url_var.get().strip() != self.source:
                raise ValueError('页面或数据地址已变化，请重新检查')
            self.can_apply()
            backup = self.apply_result(self.source, copy.deepcopy(self.expected), copy.deepcopy(self.values),
                                       copy.deepcopy(self.next_baseline), copy.deepcopy(self.baseline))
            self._invalidate()
            self.status_var.set(f'所选页面数据已更新；备份：{backup}')
        except Exception as exc:
            self.status_var.set(f'数据更新未完成：{exc}')

    def _poll(self):
        if self._closed:
            return
        try:
            while True:
                kind, payload = self._events.get_nowait()
                self.busy = False
                self.check_button.configure(state='normal')
                self.url_entry.configure(state='normal')
                for button in self.page_checks:
                    button.configure(state='normal')
                if kind == 'ok':
                    self.source, self.checked_keys, self.expected, self.baseline, self.remote = payload
                    self._preview()
                else:
                    self.status_var.set(f'读取页面数据失败：{payload}；本地数据未替换')
        except queue.Empty:
            pass
        self._timer = self.after(100, self._poll)

    def close(self):
        self._closed = True
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
