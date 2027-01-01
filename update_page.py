"""Software update page and background version notice shared by both apps."""
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, ttk
import uuid

from app_update import (APP_VERSION, check_update, compatible_manifest, download_package,
                        configured_update_url, http_url, installed_version, last_result, list_versions,
                        latest_release_version, configured_update_channel, UPDATE_CHANNELS,
                        safe_child, stage_package, version_key, write_json)


def display_size(value):
    return f'{value / 1024 / 1024:.2f} MiB' if value >= 1024 * 1024 else f'{value / 1024:.1f} KiB'


class UpdateStatusBar(ttk.Frame):
    """One background version check on each window launch, with a visible entry."""
    def __init__(self, parent, *, app_dir, data_dir, on_open, auto_check=True):
        super().__init__(parent, padding=(16, 8))
        self.app_dir, self.data_dir = Path(app_dir), Path(data_dir)
        self._events = queue.Queue()
        self.worker = None
        self.busy = self._closed = False
        self._start_timer = self._poll_timer = None
        try:
            current = installed_version(self.app_dir)
        except (OSError, ValueError):
            current = APP_VERSION
        self.status_var = tk.StringVar(master=self, value=f'当前版本 V{current} · 等待检查更新')
        self.update_button = ttk.Button(self, text='更新软件', command=on_open)
        self.update_button.pack(side='right', padx=(12, 0))
        self.status_label = ttk.Label(self, textvariable=self.status_var, foreground='#607080', wraplength=650)
        self.status_label.pack(side='left', fill='x', expand=True)
        self.bind('<Configure>', lambda event: self.status_label.configure(wraplength=max(180, event.width-140)))
        self.bind('<Destroy>', self._destroyed, add='+')
        if auto_check:
            self._start_timer = self.after(300, self.check)

    def check(self):
        if self._closed or self.busy:
            return
        if self._start_timer is not None:
            self.after_cancel(self._start_timer)
            self._start_timer = None
        self.busy = True
        self.status_var.set('正在检查最新版本…')
        self.status_label.configure(foreground='#607080')
        events, root, data_root = self._events, self.app_dir, self.data_dir
        def work():
            channel = configured_update_channel(data_root)
            try:
                current = installed_version(root)
                options = {'channel': channel} if channel != 'stable' else {}
                latest = latest_release_version(configured_update_url(data_root), current, **options)
                events.put(('checked', (channel, current, latest)))
            except Exception as exc:
                events.put(('error', (channel, str(exc))))
        self.worker = threading.Thread(target=work, daemon=True, name='startup-update-check')
        self.worker.start()
        self._poll_timer = self.after(100, self._poll)

    def _poll(self):
        self._poll_timer = None
        if self._closed:
            return
        try:
            kind, payload = self._events.get_nowait()
        except queue.Empty:
            self._poll_timer = self.after(100, self._poll)
            return
        self.busy = False
        channel = payload[0]
        if channel != configured_update_channel(self.data_dir):
            self.check()
            return
        label = UPDATE_CHANNELS[channel]
        if kind == 'error':
            self.status_var.set('版本检查失败（' + label + '），暂时无法确认是否为最新版：' + payload[1])
            self.status_label.configure(foreground='#a34b00')
            return
        _, current, latest = payload
        comparison = version_key(current), version_key(latest)
        if comparison[0] < comparison[1]:
            self.status_var.set(f'当前不是最新版本：V{current}，最新{label} V{latest}，可点击“更新软件”。')
            self.status_label.configure(foreground='#b14b00')
        elif comparison[0] == comparison[1]:
            self.status_var.set(f'当前版本 V{current} · 已是最新版（{label}）')
            self.status_label.configure(foreground='#39724b')
        else:
            self.status_var.set(f'当前版本 V{current} · 高于服务器发布版本 V{latest}（{label}）')
            self.status_label.configure(foreground='#607080')

    def _destroyed(self, event):
        if event.widget is self:
            self.close()

    def close(self):
        self._closed = True
        for name in ('_start_timer', '_poll_timer'):
            timer = getattr(self, name)
            if timer is not None:
                try:
                    self.after_cancel(timer)
                except tk.TclError:
                    pass
                setattr(self, name, None)


class UpdatePage(ttk.Frame):
    def __init__(self, parent, *, app_dir, on_install, data_hooks=None, data_dir=None, restart_label=None,
                 on_channel_changed=None):
        super().__init__(parent, padding=14)
        self.app_dir, self.on_install = Path(app_dir), on_install
        self.manifest = self.manifest_url = self.staged = None
        self.busy, self.worker, self._closed = False, None, False
        self._events, self._cancel = queue.Queue(), threading.Event()
        self.data_dir = Path(data_dir or app_dir)
        self.settings_path = self.data_dir / 'config/update_settings.json'
        self.on_channel_changed = on_channel_changed
        self.channel_var = tk.StringVar(master=self, value=UPDATE_CHANNELS[configured_update_channel(self.data_dir)])
        source_error = ''
        try:
            url = configured_update_url(self.data_dir)
        except (OSError, ValueError) as exc:
            url = ''
            source_error = f'默认服务端地址无效：{exc}'
        try:
            current = installed_version(self.app_dir)
            initial = source_error or last_result(self.app_dir) or '默认使用通关记录服务器，可检查最新版本或选择历史版本回退。'
        except (OSError, ValueError) as exc:
            current, initial = APP_VERSION, f'本地版本读取失败：{exc}'
        self.current_version = current
        self.url_var = tk.StringVar(master=self, value=url)
        self.status_var = tk.StringVar(master=self, value=initial)
        self.summary_var = tk.StringVar(master=self, value='尚未检查更新')
        self.restart_var = tk.BooleanVar(master=self, value=True)
        self.version_var = tk.StringVar(master=self, value='')
        self.data_page = None
        body = self
        if data_hooks is not None:
            from data_update_page import DataUpdatePage
            sections = ttk.Notebook(self)
            sections.pack(fill='both', expand=True)
            body = ttk.Frame(sections, padding=10)
            sections.add(body, text='程序更新')
            hooks = dict(data_hooks)
            data_root = hooks.pop('data_root', self.app_dir)
            self.data_page = DataUpdatePage(sections, app_dir=data_root, update_url=url, **hooks)
            sections.add(self.data_page, text='页面数据')
        body.columnconfigure(0, weight=1)
        body.rowconfigure(4, weight=1)
        ttk.Label(body, text='检查更新', font=('Microsoft YaHei', 15, 'bold')).grid(row=0, column=0, sticky='w')
        ttk.Label(body, text=f'当前版本：V{current}', foreground='#315779').grid(row=0, column=1, sticky='e')

        source = ttk.LabelFrame(body, text='更新来源', padding=10)
        source.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(12, 8))
        source.columnconfigure(1, weight=1)
        ttk.Label(source, text='更新地址：').grid(row=0, column=0, sticky='w')
        self.url_entry = ttk.Entry(source, textvariable=self.url_var, width=65)
        self.url_entry.grid(row=0, column=1, sticky='ew', padx=(4, 8))
        self.save_button = ttk.Button(source, text='保存地址', command=self.save_source)
        self.save_button.grid(row=0, column=2)
        ttk.Label(source, text='更新与通关记录使用同一服务端；每个版本独立保留，也可导入本地增量包。',
                  foreground='#666666', wraplength=650).grid(row=1, column=0, columnspan=3, sticky='w', pady=(6, 0))
        history = ttk.Frame(source)
        channel_bar = ttk.Frame(source)
        channel_bar.grid(row=2, column=0, columnspan=3, sticky='ew', pady=(8, 0))
        ttk.Label(channel_bar, text='更新通道：').pack(side='left')
        self.channel_combo = ttk.Combobox(channel_bar, textvariable=self.channel_var,
                                         values=list(UPDATE_CHANNELS.values()), state='readonly', width=12)
        self.channel_combo.pack(side='left', padx=(4, 12))
        self.channel_combo.bind('<<ComboboxSelected>>', self._channel_changed)
        ttk.Label(channel_bar, text='正式版：已验证发布；测试版：包含提前体验版本。',
                  foreground='#666666').pack(side='left')
        history.grid(row=3, column=0, columnspan=3, sticky='ew', pady=(8, 0))
        self.history_button = ttk.Button(history, text='历史版本', command=self.load_history)
        self.history_button.pack(side='left', padx=(0, 8))
        self.version_combo = ttk.Combobox(history, textvariable=self.version_var, width=18, state='disabled')
        self.version_combo.pack(side='left', padx=(0, 8))
        self.version_button = ttk.Button(history, text='查看所选版本', command=self.select_version, state='disabled')
        self.version_button.pack(side='left')

        actions = ttk.Frame(body)
        actions.grid(row=2, column=0, columnspan=2, sticky='ew', pady=5)
        self.check_button = ttk.Button(actions, text='检查更新', command=self.check)
        self.check_button.pack(side='left', padx=(0, 8))
        self.import_button = ttk.Button(actions, text='导入本地增量包', command=self.import_package)
        self.import_button.pack(side='left', padx=(0, 8))
        self.download_button = ttk.Button(actions, text='下载更新', command=self.download, state='disabled')
        self.download_button.pack(side='left', padx=(0, 8))
        self.install_button = ttk.Button(actions, text='退出并安装', command=self.install, state='disabled')
        self.install_button.pack(side='left')

        ttk.Label(body, textvariable=self.summary_var, font=('Microsoft YaHei', 10, 'bold'),
                  wraplength=760).grid(row=3, column=0, columnspan=2, sticky='w', pady=(10, 6))
        preview = ttk.Frame(body)
        preview.grid(row=4, column=0, columnspan=2, sticky='nsew')
        preview.columnconfigure(0, weight=1)
        preview.rowconfigure(0, weight=1)
        self.file_tree = ttk.Treeview(preview, columns=('action', 'path', 'size'), show='headings', height=9)
        for name, title, width in (('action', '操作', 65), ('path', '文件', 550), ('size', '大小', 100)):
            self.file_tree.heading(name, text=title)
            self.file_tree.column(name, width=width, minwidth=50, stretch=name == 'path')
        self.file_tree.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(preview, orient='vertical', command=self.file_tree.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.file_tree.configure(yscrollcommand=scrollbar.set)
        self.notes = tk.Text(body, height=5, wrap='word', state='disabled', font=('Microsoft YaHei', 10))
        self.notes.grid(row=5, column=0, columnspan=2, sticky='ew', pady=(8, 5))
        self.progress = ttk.Progressbar(body, maximum=100)
        self.progress.grid(row=6, column=0, columnspan=2, sticky='ew', pady=4)
        self.status_label = ttk.Label(body, textvariable=self.status_var, foreground='#315779', wraplength=760)
        self.status_label.grid(row=7, column=0, columnspan=2, sticky='w', pady=5)
        ttk.Checkbutton(body, text=restart_label or '安装完成后重新打开助手', variable=self.restart_var).grid(
            row=8, column=0, columnspan=2, sticky='w')
        self.help_label = ttk.Label(body,
            text='仅更新程序和变动资源，保留本地配置、账号、日志与历史记录。安装前请停止任务，并退出同目录的其他助手窗口。安装失败会尝试恢复原文件，备份保存在 .updates 文件夹。',
            foreground='#666666', wraplength=760)
        self.help_label.grid(row=9, column=0, columnspan=2, sticky='w', pady=(5, 0))
        self.bind('<Configure>', self._resize, add='+')
        self._timer = self.after(100, self._poll)

    def _resize(self, event):
        for widget in (self.status_label, self.help_label):
            widget.configure(wraplength=max(280, event.width - 35))

    def save_source(self):
        try:
            url = self.url_var.get().strip()
            if url:
                http_url(url)
            write_json(self.settings_path, {'url': url, 'channel': self.selected_channel()})
            self.status_var.set('更新地址已保存。')
            return True
        except (OSError, ValueError) as exc:
            self.status_var.set(f'保存更新地址失败：{exc}')
            return False

    def selected_channel(self):
        return next((key for key, name in UPDATE_CHANNELS.items() if name == self.channel_var.get()), 'stable')

    def _channel_changed(self, _event=None):
        if self.busy or not self.save_source():
            return
        self._reset_candidate()
        self.version_var.set('')
        self.version_combo.configure(values=(), state='disabled')
        self.version_button.configure(state='disabled')
        if self.on_channel_changed is not None:
            self.on_channel_changed()
        self.check()

    def _channel_options(self):
        channel = self.selected_channel()
        return {'channel': channel} if channel != 'stable' else {}

    def _reset_candidate(self):
        self.manifest = self.manifest_url = self.staged = None
        self.download_button.configure(state='disabled')
        self.install_button.configure(state='disabled')
        self.file_tree.delete(*self.file_tree.get_children())
        self.summary_var.set('尚未检查更新')
        self.notes.configure(state='normal')
        self.notes.delete('1.0', 'end')
        self.notes.configure(state='disabled')
        self.progress['value'] = 0
        self.download_button.configure(text='下载更新')
        self.install_button.configure(text='退出并安装')

    def _start(self, operation, message):
        self.busy = True
        self._cancel.clear()
        for button in (self.save_button, self.check_button, self.import_button, self.download_button,
                       self.install_button, self.history_button, self.version_button):
            button.configure(state='disabled')
        self.version_combo.configure(state='disabled')
        self.channel_combo.configure(state='disabled')
        self.url_entry.configure(state='disabled')
        self.status_var.set(message)
        events = self._events
        def work():
            try:
                events.put(operation())
            except Exception as exc:
                events.put(('error', str(exc)))
        self.worker = threading.Thread(target=work, daemon=True, name='client-update')
        self.worker.start()

    def check(self):
        if self.busy or not self.save_source():
            return
        self._reset_candidate()
        url, root = self.url_var.get().strip(), self.app_dir
        options = self._channel_options()
        self._start(lambda: ('checked', check_update(url, installed_version(root), **options)),
                    '正在检查' + self.channel_var.get() + '更新…')

    def load_history(self):
        if self.busy or not self.save_source():
            return
        self._reset_candidate()
        url = self.url_var.get().strip()
        options = self._channel_options()
        self._start(lambda: ('history', list_versions(url, **options)), '正在读取' + self.channel_var.get() + '的历史版本…')

    def select_version(self):
        if self.busy or not self.version_var.get():
            return
        target = self.version_var.get()
        version_key(target)
        self._reset_candidate()
        url, root = self.url_var.get().strip(), self.app_dir
        options = self._channel_options()
        self._start(lambda: ('checked', check_update(url, installed_version(root), target, **options)), f'正在检查 V{target} 的匹配增量包…')

    def _progress_reporter(self, phase):
        events = self._events
        return lambda done, total: events.put(('progress', (phase, done, total)))

    def import_package(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(parent=self.winfo_toplevel(), title='导入助手增量更新包',
                                         filetypes=[('增量更新包', '*.zip')])
        if not path:
            return
        self._reset_candidate()
        root, cancel, progress = self.app_dir, self._cancel, self._progress_reporter('校验')
        self._start(lambda: ('staged', stage_package(path, root, progress=progress, cancel=cancel)),
                    '正在读取并校验本地增量包…')

    def download(self):
        if self.busy or self.manifest is None or not self.manifest_url:
            return
        root, manifest, source, cancel = self.app_dir, self.manifest, self.manifest_url, self._cancel
        download_progress, extract_progress = self._progress_reporter('下载'), self._progress_reporter('校验')
        def operation():
            updates = safe_child(root, '.updates')
            updates.mkdir(exist_ok=True)
            package = updates / f'download-{uuid.uuid4().hex}.zip'
            try:
                download_package(manifest, source, package, progress=download_progress, cancel=cancel)
                return 'staged', stage_package(package, root, expected=manifest, progress=extract_progress, cancel=cancel)
            finally:
                package.unlink(missing_ok=True)
        self._start(operation, '正在下载增量更新包…')

    def _show_manifest(self, manifest):
        self.manifest = manifest
        rollback = manifest.get('rollback', False)
        self.download_button.configure(text='下载回退包' if rollback else '下载更新')
        self.install_button.configure(text='退出并回退' if rollback else '退出并安装')
        package_size = manifest.get('package', {}).get('size')
        size_text = display_size(package_size if package_size is not None else sum(row['size'] for row in manifest['files']))
        self.summary_var.set(f"{'回退' if rollback else '更新'}：V{manifest['base_version']} → V{manifest['version']} · 变动 {len(manifest['files'])} 个文件 · 删除 {len(manifest.get('delete', []))} 个文件 · {size_text}")
        self.file_tree.delete(*self.file_tree.get_children())
        for row in manifest['files']:
            self.file_tree.insert('', 'end', values=('替换' if row.get('previous_sha256') else '新增',
                                                    row['path'], display_size(row['size'])))
        for row in manifest.get('delete', []):
            self.file_tree.insert('', 'end', values=('删除', row['path'], ''))
        self.notes.configure(state='normal')
        self.notes.delete('1.0', 'end')
        self.notes.insert('1.0', manifest.get('notes') or '发布者未填写更新说明。')
        self.notes.configure(state='disabled')

    def _poll(self):
        if self._closed:
            return
        try:
            while True:
                kind, payload = self._events.get_nowait()
                if kind == 'progress':
                    phase, done, total = payload
                    self.progress['value'] = 100 * done / max(1, total)
                    self.status_var.set(f'{phase}中：{display_size(done)} / {display_size(total)}')
                    continue
                self.busy = False
                self.url_entry.configure(state='normal')
                self.channel_combo.configure(state='readonly')
                for button in (self.save_button, self.check_button, self.import_button, self.history_button):
                    button.configure(state='normal')
                if self.version_combo['values']:
                    self.version_combo.configure(state='readonly')
                    self.version_button.configure(state='normal')
                if kind == 'checked':
                    manifest, self.manifest_url = payload
                    if manifest.get('status') == 'current':
                        self.manifest = self.manifest_url = None
                        self.summary_var.set(f"当前已是所选版本 V{manifest['version']}")
                        self.notes.configure(state='normal')
                        self.notes.delete('1.0', 'end')
                        self.notes.insert('1.0', manifest.get('notes') or '发布者未填写更新说明。')
                        self.notes.configure(state='disabled')
                        self.status_var.set('无需替换文件；可以从历史版本列表选择其他版本。')
                        continue
                    self._show_manifest(manifest)
                    try:
                        if compatible_manifest(manifest, installed_version(self.app_dir)):
                            self.download_button.configure(state='normal')
                            self.status_var.set('已找到匹配的历史版本回退包，请核对目标版本后下载。' if manifest.get('rollback')
                                                else '发现新版本，请查看文件列表和更新说明，然后下载更新。')
                        else:
                            self.status_var.set('当前已是最新版本，无需更新。')
                    except (OSError, ValueError) as exc:
                        self.status_var.set(str(exc))
                elif kind == 'staged':
                    self.staged, manifest = payload
                    self._show_manifest(manifest)
                    self.progress['value'] = 100
                    self.install_button.configure(state='normal')
                    self.status_var.set('回退包校验完成。停止任务后点击“退出并回退”，保留本地配置和历史记录。' if manifest.get('rollback')
                                        else '增量包校验完成。停止任务后点击“退出并安装”，更新将在助手退出后进行。')
                elif kind == 'history':
                    values = [row['version'] for row in payload['versions']]
                    self.version_combo.configure(values=values, state='readonly' if values else 'disabled')
                    self.version_var.set(payload.get('latest') if payload.get('latest') in values else (values[0] if values else ''))
                    self.version_button.configure(state='normal' if values else 'disabled')
                    self.status_var.set(f'服务器保留 {len(values)} 个版本。选择目标版本后点击“查看所选版本”。')
                elif kind == 'error':
                    self.status_var.set(f'更新操作失败：{payload}')
                    if self.manifest_url and self.manifest is not None:
                        self.download_button.configure(state='normal')
        except queue.Empty:
            pass
        self._timer = self.after(100, self._poll)

    def install(self):
        if self.data_page is not None and self.data_page.busy:
            self.status_var.set('请等待页面数据检查完成，再安装程序更新')
            return
        if self.busy or self.staged is None:
            return
        try:
            self.on_install(self.staged, bool(self.restart_var.get()))
        except Exception as exc:
            self.status_var.set(f'暂未安装：{exc}')

    def close(self):
        if self.data_page is not None:
            self.data_page.close()
        self._closed = True
        self._cancel.set()
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
