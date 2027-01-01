"""等待时间与校验次数。控件复用各配置分区的变量，保留原有存储位置。"""
from __future__ import annotations

from dataclasses import dataclass
import math
import tkinter as tk
from tkinter import ttk


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    unit: str
    low: float
    high: float
    step: float = 1


GROUPS = (
    ('识别与操作等待', (
        Setting('interval_ms', '识别间隔', '毫秒', 100, 5000, 50),
        Setting('auto_action_wait_seconds', '自动点击/滑动后等待', '秒', 0.2, 5, 0.1),
        Setting('auto_no_change_retry_seconds', '点击后页面无变化重试', '秒', 0.5, 15, 0.5),
        Setting('move_target_unknown_cancel_seconds', '移动目标未识别时等待', '秒', 0.5, 15, 0.5),
        Setting('max_age_seconds', '路线状态文件有效期', '秒', 1, 3600),
        Setting('recovery_click_interval_ms', '返回标题点击间隔', '毫秒', 100, 300, 10),
    ), '识别间隔在下次开始识别时生效。移动目标仍无法识别时，等待结束后自动取消弹窗。'),
    ('页面与配队校验', (
        Setting('auto_global_static_frames_before_action', '操作前统一静止确认', '帧', 1, 10),
        Setting('auto_state_confirm_frames', '页面类型确认', '帧', 1, 10),
        Setting('team_static_frames_before_recognition', '编队角色区静止确认', '帧', 1, 10),
        Setting('team_role_confirm_frames', '初次扫描角色身份确认', '帧', 1, 10),
        Setting('excluded_marker_confirm_frames', '初始选角不可选蓝标确认', '帧', 1, 10),
        Setting('team_excluded_marker_confirm_frames', '编队不可选蓝标确认', '帧', 1, 10),
    ), '确认帧数越高，要求连续识别一致的次数越多。角色身份确认只用于初次扫描。'),
    ('编队与战斗重试', (
        Setting('team_preclear_click_interval_seconds', '编队前清空角色点击间隔', '秒', 0.1, 0.2, 0.05),
        Setting('team_scroll_entry_top_swipe_count', '进入编队找顶部兜底', '次', 1, 30),
        Setting('team_scroll_bottom_top_swipe_count', '滑到底部后回顶部兜底', '次', 1, 30),
        Setting('battle_failure_retry_limit', '战斗失败重试次数', '次', 0, 99),
    ), '快速操作时清空间隔减半（50～100 毫秒），首次未清完时恢复常规间隔。无法判断行数时才用兜底次数。战斗重试上限设为 0 时不重试。'),
    ('三选一与遗物校验', (
        Setting('role_choice_confirm_frames', '角色三选一确认', '帧', 2, 10),
        Setting('role_choice_ambiguous_confirm_frames', '角色候选相近时确认', '帧', 3, 11),
        Setting('role_choice_keep_miss_frames', '角色漏识别后保留', '帧', 1, 10),
        Setting('relic_icon_confirm_frames', '遗物图标确认', '帧', 1, 10),
        Setting('relic_icon_keep_miss_frames', '遗物漏识别后保留', '帧', 0, 10),
    ), '候选相近时至少多确认 1 帧。短暂漏识别时，在设定帧数内沿用已确认的结果。'),
)

MONITOR_TIMING_KEYS = frozenset(
    field.key for _, settings, _ in GROUPS for field in settings
    if field.key not in ('max_age_seconds', 'recovery_click_interval_ms')
) | {'fast_verified_actions'}


class TimingSettingsPage(ttk.Frame):
    def __init__(self, parent, header, *, variables, monitor, defaults, on_save, on_return):
        super().__init__(parent, padding=(6, 0, 6, 8))
        self.variables = variables
        self.defaults = defaults
        self.on_save = on_save
        self.inputs = {}
        self.groups = []
        self.columns = 0
        self._double_width = None
        self._focus_value = None
        bar = ttk.Frame(header, padding=8)
        bar.pack(fill='x')
        self.save_button = ttk.Button(bar, text='保存设置', command=self.save)
        self.save_button.pack(side='right')
        ttk.Button(bar, text='返回运行页面', command=on_return).pack(side='right', padx=8)
        self.status = ttk.Label(bar, text='按回车或离开输入框自动保存', foreground='#426174', wraplength=350)
        self.status.pack(side='left', fill='x', expand=True)

        self.fast_verified_actions = tk.BooleanVar(
            self, value=monitor.get('fast_verified_actions', defaults['fast_verified_actions']))
        fast = ttk.Frame(self, padding=(8, 4))
        fast.grid(row=0, column=0, columnspan=2, sticky='ew')
        self.fast_toggle = ttk.Checkbutton(
            fast, text='快速操作（默认开启）', variable=self.fast_verified_actions, command=self.save)
        self.fast_toggle.pack(anchor='w')
        self.fast_note = ttk.Label(
            fast, foreground='#506574', justify='left', wraplength=420,
            text='同屏初始角色按人数变化连续点选，编队清空间隔减半并预排位置。'
                 '地图、领奖、普通商店选品和特别装备核对后可提前操作。购买、战败和撤退仍按原流程校验。')
        self.fast_note.pack(anchor='w', fill='x', pady=(3, 0))
        fast.bind('<Configure>', lambda e: self.fast_note.configure(wraplength=max(240, e.width - 22)))

        for title, settings, note in GROUPS:
            box = ttk.LabelFrame(self, text=title, padding=(12, 6, 12, 8))
            box.columnconfigure(0, weight=1)
            for row, field in enumerate(settings):
                key = field.key
                high = field.high
                if key not in variables:
                    # 旧配置文件可手填较大的校验帧数，打开页面时保留原值。
                    value = monitor.get(key, defaults[key])
                    if type(value) is int:
                        high = max(high, value)
                    variables[key] = tk.StringVar(self, value=str(value))
                ttk.Label(box, text=field.label).grid(row=row, column=0, sticky='w', pady=4, padx=(0, 8))
                spin = ttk.Spinbox(box, textvariable=variables[key], width=8, justify='right',
                                   from_=field.low, to=high, increment=field.step, command=self.save)
                spin.grid(row=row, column=1, pady=4)
                spin.bind('<FocusIn>', lambda event, f=field: self._focus(event.widget, f))
                spin.bind('<Return>', self.save)
                spin.bind('<FocusOut>', self._finish_edit)
                self.inputs[key] = spin
                ttk.Label(box, text=field.unit, width=4).grid(row=row, column=2, sticky='w', padx=(6, 0))
                ttk.Label(box, text=f'默认 {defaults[key]:g}', foreground='#607080').grid(
                    row=row, column=3, sticky='w', padx=(6, 0))
            hint = ttk.Label(box, text=note, foreground='#506574', justify='left', wraplength=320)
            hint.grid(row=len(settings), column=0, columnspan=4, sticky='ew', pady=(5, 0))
            self.groups.append((box, hint))
        self._layout(1)
        self.bind('<Configure>', lambda event: self._layout(event.width))
        self._bind_scroll(self)

    def _bind_scroll(self, widget):
        widget.bind('<MouseWheel>', self._scroll)
        for child in widget.winfo_children():
            self._bind_scroll(child)

    def _scroll(self, event):
        # 在数值框上滚动也只翻页，避免浏览参数时误改设置。
        self.master.master.yview_scroll(-1 if event.delta > 0 else 1, 'units')
        return 'break'

    def _focus(self, spin, field):
        self._focus_value = spin.get()
        low, high = float(spin.cget('from')), float(spin.cget('to'))
        self.status.configure(text=f'{field.label}  ·  {low:g}–{high:g} {field.unit}', foreground='#426174')
        canvas = self.master.master
        top = spin.winfo_rooty() - canvas.winfo_rooty()
        bottom = top + spin.winfo_height()
        if top < 0 or bottom > canvas.winfo_height():
            delta = top - 8 if top < 0 else bottom - canvas.winfo_height() + 8
            canvas.yview_moveto((canvas.canvasy(0) + delta) / max(1, self.winfo_height()))

    def _finish_edit(self, event):
        if event.widget.get() != self._focus_value:
            self.save(event)
        self._focus_value = None

    def _layout(self, width):
        if self._double_width is None and width > 1:
            # 说明文字尚未按窗口宽度展开，此时可按实际字体测量每组的最小宽度。
            self._double_width = max(940, max(box.winfo_reqwidth() for box, _ in self.groups) * 2 + 36)
        columns = 2 if self._double_width and width >= self._double_width else 1
        if columns != self.columns:
            self.columns = columns
            self.columnconfigure(0, weight=1, uniform='groups')
            self.columnconfigure(1, weight=columns - 1, uniform='groups' if columns == 2 else '')
            for i, (box, _) in enumerate(self.groups):
                box.grid(row=1 + i // columns, column=i % columns, sticky='nsew', padx=5, pady=5)
        for _, hint in self.groups:
            hint.configure(wraplength=max(260, width // columns - 58))

    def values(self):
        """规范化手填值，确保页面与运行时读取的值一致。"""
        result = {'fast_verified_actions': self.fast_verified_actions.get()}
        for _, settings, _ in GROUPS:
            for field in settings:
                key = field.key
                variable = self.variables[key]
                try:
                    value = float(variable.get())
                    if not math.isfinite(value):
                        raise ValueError
                except ValueError:
                    value = self.defaults[key]
                low = field.low
                high = float(self.inputs[key].cget('to'))
                if key == 'role_choice_ambiguous_confirm_frames':
                    low = result['role_choice_confirm_frames'] + 1
                    high = max(high, low)
                    self.inputs[key].configure(from_=low, to=high)
                value = max(low, min(high, value))
                value = float(value) if key.endswith('_seconds') else int(value)
                if variable.get() != str(value):
                    variable.set(str(value))
                result[key] = value
        return result

    def save(self, event=None):
        try:
            self.on_save()
        except (OSError, ValueError, RuntimeError) as exc:
            self.status.configure(text=f'保存失败，{exc}', foreground='#ac3525')
            return
        if event is not None:
            self._focus_value = event.widget.get()
        self.status.configure(text='已保存等待时间与校验次数', foreground='#23644e')
