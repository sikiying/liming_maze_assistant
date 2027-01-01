"""Per-device Lanly109 preferences and an isolated asynchronous service check."""
from __future__ import annotations

from copy import deepcopy
import queue
import threading
import tkinter as tk
from tkinter import ttk

from lanly_settings import DEFAULT_SETTINGS, validate_settings

# A local formation preference, never sent as a model service parameter.
PAGE_DEFAULTS = dict(DEFAULT_SETTINGS, lanly_auto_third_boss=True)
BOOL_FIELDS = ('lanly_auto_third_boss', 'lanly_use_gpu')


class LanlySettingsPage(ttk.Frame):
    def __init__(self, parent, *, config, on_change=None, on_gpu_save=None, service_check=None, serial_var=None,
                 on_open_timing=None):
        super().__init__(parent, padding=12)
        self.cfg, self.on_change, self.service_check = config, on_change, service_check
        self.on_gpu_save = on_gpu_save
        self.closed = self._loading = self._check_running = False
        self._revision = 0
        self._check_queue = queue.Queue()
        self._check_timer = self._check_worker = None
        self._loaded = None
        self._loaded_context = None
        self.fields = {
            key: (tk.BooleanVar(master=self) if key in BOOL_FIELDS else tk.StringVar(master=self))
            for key in PAGE_DEFAULTS if key != 'battle_failure_retry_limit'
        }
        self.endpoint_mode_var = tk.StringVar(master=self, value='bundled')
        self.status_var = tk.StringVar(master=self)
        self.columnconfigure(0, weight=1)
        self._wrapping = []
        ttk.Label(self, text='Lanly109 决策设置', font=('', 14, 'bold')).grid(row=0, column=0, sticky='w')
        if serial_var is not None:
            device = ttk.Frame(self)
            device.grid(row=1, column=0, sticky='w', pady=(5, 0))
            ttk.Label(device, text='当前设备：').pack(side='left')
            ttk.Label(device, textvariable=serial_var).pack(side='left')
        self._description(self, '选择“决策：Lanly109”后使用这些参数；切回内置决策时沿用原有策略。'
                          'GPU 推理开关由所有账户共享，其它设置按当前设备分别保存。', row=2)

        model = ttk.LabelFrame(self, text='候选队伍与评分', padding=10)
        model.grid(row=3, column=0, sticky='ew', pady=(8, 4))
        model.columnconfigure(1, weight=1)
        self._number(model, '候选队伍数', 'lanly_candidates', 1, 128, 0)
        self._number(model, 'CPU 推理线程数', 'lanly_threads', 1, 64, 1)
        ttk.Checkbutton(model, text='启用 GPU 推理（所有账户共享，需要服务支持）',
                        variable=self.fields['lanly_use_gpu']).grid(row=2, column=0, columnspan=2, sticky='w', pady=5)
        self._description(model, '候选越多，计算时间通常越长；多开时建议为游戏和其它账号保留 CPU。', row=3, span=2)

        battle = ttk.LabelFrame(self, text='Boss 与失败重试', padding=10)
        battle.grid(row=4, column=0, sticky='ew', pady=4)
        battle.columnconfigure(1, weight=1)
        ttk.Label(battle, text='第三层 Boss 队伍数').grid(row=0, column=0, sticky='w', padx=(0, 18), pady=5)
        parties = ttk.Frame(battle)
        parties.grid(row=0, column=1, sticky='w', pady=5)
        ttk.Combobox(parties, values=('1', '2', '3'), state='readonly', width=5,
                     textvariable=self.fields['lanly_third_boss_party_count']).pack(side='left')
        ttk.Checkbutton(parties, text='一队时可自动增至两队', variable=self.fields['lanly_auto_third_boss']).pack(
            side='left', padx=(8, 0))
        if on_open_timing is not None:
            ttk.Label(battle, text='战斗失败重试上限').grid(row=1, column=0, sticky='w', pady=5)
            ttk.Button(battle, text='28. 等待时间与校验次数', command=on_open_timing).grid(
                row=1, column=1, sticky='w', pady=5)
        ttk.Label(battle, text='超限或无新队伍时').grid(row=2, column=0, sticky='w', pady=5)
        policy = ttk.Frame(battle)
        policy.grid(row=2, column=1, sticky='w')
        ttk.Radiobutton(policy, text='重新开局', value='restart',
                        variable=self.fields['lanly_on_limit']).pack(side='left')
        ttk.Radiobutton(policy, text='转人工', value='manual',
                        variable=self.fields['lanly_on_limit']).pack(side='left', padx=(12, 0))
        self._description(battle, '本地服务开启快速操作且有至少 10 名可用角色时，可从一队增至两队。取消勾选可固定一队。第五层仍用三队。', row=3, span=2)

        connection = ttk.LabelFrame(self, text='决策服务（高级）', padding=10)
        connection.grid(row=5, column=0, sticky='ew', pady=4)
        connection.columnconfigure(0, weight=1)
        ttk.Radiobutton(connection, text='使用助手附带的本地服务（推荐）', value='bundled',
                        variable=self.endpoint_mode_var).grid(row=0, column=0, sticky='w', pady=4)
        ttk.Radiobutton(connection, text='使用自定义服务地址', value='custom',
                        variable=self.endpoint_mode_var).grid(row=1, column=0, sticky='w', pady=4)
        self.endpoint_entry = ttk.Entry(connection, textvariable=self.fields['lanly_endpoint'])
        self.endpoint_entry.grid(row=2, column=0, sticky='ew', pady=4)
        self._description(connection, '自定义地址支持 HTTP/HTTPS 主机地址或 /labyrinth/decision。'
                          '自定义服务的模型和编队参数由该服务自身配置决定。', row=3)

        actions = ttk.Frame(self)
        actions.grid(row=6, column=0, sticky='w', pady=(10, 4))
        self.save_button = ttk.Button(actions, text='保存设置', command=self.save_settings)
        self.save_button.pack(side='left')
        ttk.Button(actions, text='填入推荐默认值', command=self.restore_defaults).pack(side='left', padx=6)
        ttk.Button(actions, text='重新载入已保存设置', command=self.reload_settings).pack(side='left', padx=6)
        self.check_button = ttk.Button(actions, text='检测决策服务', command=self.check_service)
        self.check_button.pack(side='left', padx=6)
        self._description(self, '正在编队或战斗时，保存的新设置从下一场生效；'
                          '服务检测独立运行，不改变当前任务。', row=7)
        status = ttk.Label(self, textvariable=self.status_var, foreground='#305080', justify='left')
        status.grid(row=8, column=0, sticky='ew', pady=(8, 0))
        self._wrapping.append(status)
        for variable in [*self.fields.values(), self.endpoint_mode_var]:
            variable.trace_add('write', self._edited)
        self.bind('<Configure>', self._resize, add='+')
        self.reload_settings()

    def _number(self, parent, label, key, low, high, row):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky='w', padx=(0, 18), pady=5)
        ttk.Spinbox(parent, from_=low, to=high, width=12, textvariable=self.fields[key]).grid(
            row=row, column=1, sticky='w', pady=5)

    def _description(self, parent, text, *, row, span=1):
        label = ttk.Label(parent, text=text, foreground='#607080', justify='left', wraplength=760)
        label.grid(row=row, column=0, columnspan=span, sticky='ew', pady=(5, 3))
        self._wrapping.append(label)

    def _resize(self, _event=None):
        for label in self._wrapping:
            label.configure(wraplength=max(240, self.winfo_width() - 52))

    def _context(self):
        monitor = self.cfg.data.get('monitor', {})
        return (str(getattr(self.cfg, 'device_serial', '') or monitor.get('serial') or ''),
                str(self.cfg.data.get('autopcr', {}).get('account_alias') or ''))

    def _edited(self, *_args):
        if self._loading:
            return
        self._revision += 1
        self.endpoint_entry.configure(state='normal' if self.endpoint_mode_var.get() == 'custom' else 'disabled')
        if self._check_running:
            self.status_var.set('设置已变化，本次检测结果将忽略；检测结束后可重新检测。')

    @staticmethod
    def _validate_fields(values):
        # The validator fills in defaults for shared settings owned by other pages.
        normalized = validate_settings(values)
        if 'lanly_auto_third_boss' in values:
            if type(values['lanly_auto_third_boss']) is not bool:
                raise ValueError('第三层自动增队设置应为开启或关闭')
            normalized['lanly_auto_third_boss'] = values['lanly_auto_third_boss']
        return {key: normalized[key] for key in values}

    def _retry_limit(self):
        return self.cfg.data.get('monitor', {}).get('battle_failure_retry_limit',
                                                    DEFAULT_SETTINGS['battle_failure_retry_limit'])

    def draft_settings(self, *, for_service=False):
        values = {key: variable.get() for key, variable in self.fields.items()}
        if self.endpoint_mode_var.get() == 'bundled':
            values['lanly_endpoint'] = ''
        elif not str(values['lanly_endpoint']).strip():
            raise ValueError('请填写自定义决策服务地址，或选择助手附带的本地服务。')
        if for_service:
            values['battle_failure_retry_limit'] = self._retry_limit()
        return self._validate_fields(values)

    def is_dirty(self):
        try:
            return self.draft_settings() != self._loaded
        except (ValueError, RuntimeError, tk.TclError):
            return True

    def _fill(self, values):
        self._loading = True
        try:
            for key, variable in self.fields.items():
                value = values.get(key, PAGE_DEFAULTS[key])
                if key in BOOL_FIELDS:
                    variable.set(value if type(value) is bool else False)
                else:
                    variable.set(str(value))
            self.endpoint_mode_var.set('custom' if values.get('lanly_endpoint') else 'bundled')
            self.endpoint_entry.configure(state='normal' if self.endpoint_mode_var.get() == 'custom' else 'disabled')
        finally:
            self._loading = False
        self._revision += 1

    def reload_settings(self):
        monitor = self.cfg.data.get('monitor', {})
        values = {key: monitor.get(key, PAGE_DEFAULTS[key]) for key in self.fields}
        self._fill(values)
        try:
            self._loaded = self._validate_fields(values)
        except (ValueError, RuntimeError, tk.TclError):
            self._loaded = None
        self._loaded_context = self._context()
        self.status_var.set('已载入当前设备的设置。' if self._loaded is not None else '保存的设置有无效值，请修正后保存。')

    def refresh_if_clean(self):
        if self._context() != self._loaded_context or not self.is_dirty():
            self.reload_settings()

    def sync_saved_gpu(self, enabled):
        """Mirror a toolbar save without replacing this device's other drafts."""
        if type(enabled) is not bool:
            raise ValueError('GPU 推理设置必须为布尔值')
        if self.closed:
            return False
        if self._context() != self._loaded_context:
            self.reload_settings()
        loading = self._loading
        self._loading = True
        try:
            self.fields['lanly_use_gpu'].set(enabled)
        finally:
            self._loading = loading
        if isinstance(self._loaded, dict):
            self._loaded['lanly_use_gpu'] = enabled
        self._revision += 1
        message = 'GPU 推理设置已保存为' + ('开启' if enabled else '关闭') + '；正在编队或战斗时从下一场生效。'
        if self.is_dirty():
            message += '其它未保存草稿已保留。'
        if self._check_running:
            message += '设置已变化，本次检测结果将忽略。'
        self.status_var.set(message)
        return True

    def restore_defaults(self):
        self._fill(DEFAULT_SETTINGS)
        self.status_var.set('已填入推荐默认值；点击“保存设置”后生效。')

    def save_settings(self):
        if self.closed:
            return False
        if self._context() != self._loaded_context:
            self.reload_settings()
            self.status_var.set('当前设备或账号已变化，已重新载入其设置；请核对后再保存。')
            return False
        try:
            values = self.draft_settings()
            lock = getattr(self.cfg, '_save_lock', threading.RLock())
            with lock:
                monitor = self.cfg.data.setdefault('monitor', {})
                previous = deepcopy(monitor)
                baseline_gpu = (self._loaded.get('lanly_use_gpu') if isinstance(self._loaded, dict)
                                else previous.get('lanly_use_gpu', DEFAULT_SETTINGS['lanly_use_gpu']))
                gpu_changed = values['lanly_use_gpu'] != baseline_gpu
                drafted_gpu = values['lanly_use_gpu']
                if self.on_gpu_save is not None and not gpu_changed:
                    # Another account may have changed the shared switch while
                    # this page retains unrelated unsaved fields. Saving those
                    # fields must not reassert the stale GPU baseline.
                    current_gpu = previous.get('lanly_use_gpu', DEFAULT_SETTINGS['lanly_use_gpu'])
                    if type(current_gpu) is bool:
                        values['lanly_use_gpu'] = current_gpu
                monitor.update(values)
                try:
                    self.cfg.save()
                except Exception:
                    monitor.clear()
                    monitor.update(previous)
                    raise
                if gpu_changed and self.on_gpu_save is not None:
                    try:
                        self.on_gpu_save(values['lanly_use_gpu'])
                    except Exception as shared_error:
                        monitor.clear()
                        monitor.update(previous)
                        try:
                            self.cfg.save()
                        except Exception as rollback_error:
                            raise RuntimeError('共享 GPU 保存失败；恢复本地已保存设置也失败：'
                                               + str(rollback_error)) from shared_error
                        raise RuntimeError('共享 GPU 保存失败，已恢复原设置：' + str(shared_error)) from shared_error
        except Exception as exc:
            self.status_var.set('保存失败：' + str(exc))
            return False
        self._loaded = dict(values)
        self._loaded_context = self._context()
        if values['lanly_use_gpu'] != drafted_gpu:
            self.sync_saved_gpu(values['lanly_use_gpu'])
        self.status_var.set('已保存 Lanly109 设置；GPU 开关由所有账户共享，其它参数按当前设备保存；'
                            '正在编队或战斗时从下一场生效。')
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception as exc:
                self.status_var.set('设置已保存，当前任务更新失败：' + str(exc))
        return True

    def check_service(self):
        if self.closed or self._check_running:
            return False
        try:
            values = self.draft_settings(for_service=True)
            if self.service_check is None:
                raise ValueError('当前助手未提供服务检测入口。')
        except Exception as exc:
            self.status_var.set('检测未开始：' + str(exc))
            return False
        context, revision = (self._context(), self._retry_limit()), self._revision
        self._check_running = True
        self.check_button.state(['disabled'])
        self.status_var.set('正在独立检测决策服务与模型，请稍候…')
        checker, results = self.service_check, self._check_queue
        def worker():
            try:
                summary = checker(deepcopy(values))
                if not isinstance(summary, dict) or summary.get('ready') is not True:
                    raise ValueError('决策服务未通过编队检测。')
                message = str(summary.get('message') or '决策服务检测通过。')
            except Exception as exc:
                message = '检测失败：' + str(exc)
            results.put((context, revision, message))
        try:
            self._check_worker = threading.Thread(target=worker, daemon=True, name='lanly109-service-check')
            self._check_worker.start()
        except RuntimeError as exc:
            self._check_running = False
            self.check_button.state(['!disabled'])
            self.status_var.set('检测线程未能启动：' + str(exc))
            return False
        self._check_timer = self.after(100, self._poll_check)
        return True

    def _poll_check(self):
        self._check_timer = None
        if self.closed:
            return
        try:
            context, revision, message = self._check_queue.get_nowait()
        except queue.Empty:
            self._check_timer = self.after(100, self._poll_check)
            return
        self._check_running = False
        self.check_button.state(['!disabled'])
        if context == (self._context(), self._retry_limit()) and revision == self._revision:
            self.status_var.set(message)
        else:
            self.status_var.set('设备或设置已变化，已忽略旧检测结果；可重新检测。')

    def close(self):
        self.closed = True
        self._revision += 1
        if self._check_timer is not None:
            self.after_cancel(self._check_timer)
            self._check_timer = None

    def destroy(self):
        self.close()
        super().destroy()
