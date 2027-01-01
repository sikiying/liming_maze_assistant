"""Grouped navigation and keyboard page search for the assistant's numbered pages."""
import re
import tkinter as tk
from tkinter import ttk


PAGE_GROUPS = {
    '运行与账号': ('monitor', 'autopcr', 'runtime_settings', 'timing_settings', 'lanly_settings', 'login_test'),
    '角色与队伍': ('roles', 'attrs', 'professions', 'presets', 'guild_initial', 'team_test'),
    '遗物与商店': ('relic_strategy', 'relic_catalog', 'shop_character_products', 'shop_test'),
    '地图与事件': ('map_test', 'event_recognition', 'event_settings', 'event_click_settings',
                 'battle_quests', 'api_event_settings'),
    '工具与维护': ('click_settings', 'validation_settings', 'downloader', 'menu_visibility',
                 'api_test', 'updates'),
}

SEARCH_TERMS = {
    'monitor': '票数 保留票数 留票 门票 通行证 目标分数 目标积分 实时识别 开始 停止 模拟器 ADB 运行日志',
    'autopcr': '刷开局 筛选 公会 难度 游戏账号 登录',
    'runtime_settings': '截图 OCR 参数 拖动距离 预设路线',
    'timing_settings': '等待间隔 识别间隔 点击间隔 点击等待 滑动 静止确认 确认帧数 校验帧数 重试次数 重新挑战 '
                       '战斗失败 弹窗取消 返回标题 路线有效期 归顶 配队 角色三选一 蓝标 遗物图标',
    'lanly_settings': 'AI 模型 GPU 推理 决策来源',
    'presets': 'BOSS EX 编队 阵容',
    'relic_strategy': '购买 优先级 策略 遗物印记',
    'click_settings': '校准 坐标 点位',
    'menu_visibility': '隐藏 显示菜单 自定义导航',
    'updates': '版本 软件升级 数据更新',
}


class PageNavigation(ttk.Frame):
    def __init__(self, parent, labels, select_page):
        super().__init__(parent)
        self.labels, self.select_page = labels, select_page
        self.visible = ()
        self.active = None
        self.active_group = None
        self.search_window = None
        self.group_buttons = {}
        self.quick_buttons = {}
        self.heading = tk.StringVar(master=self, value='功能导航')
        header = tk.Frame(self, background='#edf3f6', padx=12, pady=6)
        header.pack(fill='x')
        self.actions = ttk.Frame(header)
        self.actions.pack(side='right')
        tk.Label(header, textvariable=self.heading, anchor='w', foreground='#17394a', background='#edf3f6',
                 font=('Microsoft YaHei UI', 12, 'bold')).pack(side='left', fill='x', expand=True)
        bar = tk.Frame(self, background='#f8fafb', padx=6, pady=3)
        bar.pack(fill='x')
        for group in PAGE_GROUPS:
            button = tk.Menubutton(bar, text=group + ' ▾', relief='flat', borderwidth=0, takefocus=True,
                                   background='#f8fafb', foreground='#304f5d', state='disabled',
                                   padx=5, pady=4, activebackground='#d9e8ed', activeforeground='#15384b',
                                   font=('Microsoft YaHei UI', 9))
            menu = tk.Menu(button, tearoff=False)
            button.configure(menu=menu)
            button.pack(side='left', padx=1)
            self.group_buttons[group] = (button, menu)
        self.search_button = ttk.Button(bar, text='查找页面 Ctrl+K', command=self.open_search)
        self.search_button.pack(side='right', padx=(4, 0))
        for key, label in (('monitor', '实时识别'), ('autopcr', '刷开局')):
            button = ttk.Button(self.actions, text=label, width=len(label) + 3,
                                command=lambda k=key: self.select_page(k))
            button.pack(side='left', padx=(0, 4))
            button.state(['disabled'])
            self.quick_buttons[key] = button
        parent.bind('<Control-k>', self.open_search, add='+')
        parent.bind('<Control-K>', self.open_search, add='+')

    def refresh(self, visible, active):
        visible = tuple(visible)
        if visible != self.visible:
            old_visible = self.visible
            self.visible = visible
            for group, keys in PAGE_GROUPS.items():
                if all((key in visible) == (key in old_visible) for key in keys):
                    continue
                button, menu = self.group_buttons[group]
                menu.delete(0, 'end')
                for key in keys:
                    if key in visible:
                        menu.add_command(label=self.labels[key], command=lambda k=key: self.select_page(k))
                button.configure(state='normal' if any(k in visible for k in keys) else 'disabled')
            for key, button in self.quick_buttons.items():
                if (key in visible) != (key in old_visible):
                    button.state(['!disabled' if key in visible else 'disabled'])
            if self.search_window is not None:
                self._filter_search()
        self.show_active(active)

    def show_active(self, active):
        if active == self.active:
            return
        self.active = active
        self.heading.set(self.labels.get(active, '功能导航'))
        group = next((name for name, keys in PAGE_GROUPS.items() if active in keys), None)
        if group != self.active_group:
            if self.active_group:
                self.group_buttons[self.active_group][0].configure(background='#f8fafb', foreground='#304f5d')
            if group:
                self.group_buttons[group][0].configure(background='#226076', foreground='white')
            self.active_group = group

    def open_search(self, _event=None):
        if self.search_window is not None:
            self.search_window.lift()
            self.search_entry.focus_set()
            return 'break'
        window = self.search_window = tk.Toplevel(self)
        window.title('查找页面')
        window.transient(self.winfo_toplevel())
        width = min(460, self.winfo_screenwidth() - 24)
        x = max(0, min(self.winfo_rootx() + 28, self.winfo_screenwidth() - width))
        y = max(0, min(self.winfo_rooty() + 40, self.winfo_screenheight() - 370))
        window.geometry(f'{width}x330+{x}+{y}')
        inner = ttk.Frame(window, padding=12)
        inner.pack(fill='both', expand=True)
        ttk.Label(inner, text='输入页码、页面名或功能，如“保留票数”').pack(anchor='w')
        self.query = tk.StringVar(master=window)
        self.search_entry = ttk.Entry(inner, textvariable=self.query)
        self.search_entry.pack(fill='x', pady=(5, 7))
        results = ttk.Frame(inner)
        results.pack(fill='both', expand=True)
        self.matches = tk.Listbox(results, exportselection=False, activestyle='none',
                                  selectbackground='#246477', selectforeground='white', height=8)
        scroll = ttk.Scrollbar(results, orient='vertical', command=self.matches.yview)
        scroll.pack(side='right', fill='y')
        self.matches.configure(yscrollcommand=scroll.set)
        self.matches.pack(side='left', fill='both', expand=True)
        self.search_status = tk.StringVar(master=window)
        ttk.Label(inner, textvariable=self.search_status).pack(anchor='w', pady=(5, 0))
        self.query.trace_add('write', self._filter_search)
        self._filter_search()
        window.bind('<Escape>', self._close_search)
        window.bind('<Return>', self._open_match)
        self.matches.bind('<Double-Button-1>', self._open_match)
        self.search_entry.bind('<Down>', lambda _e: self._move_match(1))
        self.search_entry.bind('<Up>', lambda _e: self._move_match(-1))
        window.protocol('WM_DELETE_WINDOW', self._close_search)
        self.search_entry.focus_set()
        return 'break'

    def _filter_search(self, *_args):
        query = self.query.get().strip().casefold()
        page_number = re.fullmatch(r'(?:第\s*)?(\d+)(?:\s*页)?', query)
        self.match_keys = []
        self.matches.delete(0, 'end')
        for group, keys in PAGE_GROUPS.items():
            for key in keys:
                if key not in self.visible:
                    continue
                label = self.labels[key]
                if page_number:
                    if label.split('.', 1)[0] != page_number[1].lstrip('0'):
                        continue
                elif not all(term in (label + group + SEARCH_TERMS.get(key, '')).casefold() for term in query.split()):
                    continue
                self.match_keys.append(key)
                self.matches.insert('end', f'{label}    ·    {group}')
        if self.match_keys:
            self.matches.selection_set(0)
        self.search_status.set('↑ ↓ 选择，回车打开' if self.match_keys else '没有匹配的可见页面')

    def _move_match(self, step):
        if self.match_keys:
            index = (self.matches.curselection() or (0,))[0]
            index = min(len(self.match_keys) - 1, max(0, index + step))
            self.matches.selection_clear(0, 'end')
            self.matches.selection_set(index)
            self.matches.see(index)
        return 'break'

    def _open_match(self, _event=None):
        choice = self.matches.curselection()
        if choice:
            key = self.match_keys[choice[0]]
            self._close_search()
            self.select_page(key)
        return 'break'

    def _close_search(self, _event=None):
        self.search_window.destroy()
        self.search_window = None
        self.search_button.focus_set()
        return 'break'
