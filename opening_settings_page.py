"""Shared controls for built-in opening filters and local account views."""
from __future__ import annotations

import copy
import re
import threading
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Dict, Mapping, Optional

from labyrinth_guilds import DEFAULT_GUILD_OPTIONS, GUILD_NAMES


def native_opening_settings(settings):
    """Migrate legacy provider settings while preserving all opening filters."""
    saved = copy.deepcopy(dict(settings or {}))
    alias = saved.get('native_account_alias')
    if alias is None:
        alias = saved.get('account_alias', '') if saved.get('backend', 'native') == 'native' else ''
    for key in ('base_url', 'qq', 'channel', 'autopcr_server_id', 'autopcr_account_alias',
                'password', 'login_password', 'game_password', 'access_key', 'token'):
        saved.pop(key, None)
    saved.update(backend='native', account_alias=str(alias or ''), native_account_alias=str(alias or ''))
    return saved


DIFFICULTIES = ("1", "2", "3", "4", "5")

MAX_REROLL_COUNTS = ("100", "500", "1000", "2000")

DEFAULT_BOSS_IDS = {
    3: (312505, 319604, 303306, 301206, 306604),
    5: (310103, 301701, 319401, 315004, 302501),
}

DEFAULT_BOSS_NAMES = {
    3: {
        312505: "厄勒克特拉夫人",
        319604: "冰霜魔狼",
        303306: "暗黑滴水嘴兽",
        301206: "巨型魔像",
        306604: "毒液沙罗曼蛇",
    },
    5: {
        310103: "愤怒巨龙",
        301701: "炸脖龙",
        319401: "究极守护者",
        315004: "领主哥布林",
        302501: "奇美拉",
    },
}


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on", "是", "开启"}:
            return True
        if text in {"0", "false", "no", "off", "否", "关闭", ""}:
            return False
    if value is None:
        return default
    return bool(value)


class OpeningSettingsPage(ttk.Frame):
    def __init__(self, parent, *, settings: Optional[Mapping[str, Any]] = None,
                 on_settings_change: Optional[Callable[[Dict[str, Any]], None]] = None,
                 on_run: Optional[Callable[[], None]] = None,
                 on_open_timing: Optional[Callable[[], None]] = None,
                 logger: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(parent)
        saved = dict(settings or {})
        self.on_settings_change = on_settings_change
        self.on_run_callback = on_run
        self.on_open_timing = on_open_timing
        self._settings_snapshot = dict(saved)
        self.logger = logger
        self._sync_listeners: list[Callable[[list[str], str, bool, bool], None]] = []
        self.client = None
        self.accounts: list[str] = []
        self.boss_options = {
            area: [(boss_id, DEFAULT_BOSS_NAMES.get(area, {}).get(boss_id, f"区域{area} Boss {index + 1}"))
                   for index, boss_id in enumerate(ids)]
            for area, ids in DEFAULT_BOSS_IDS.items()
        }
        self.boss_option_vars: dict[int, dict[int, tk.BooleanVar]] = {3: {}, 5: {}}
        self._boss_widgets_ready = False
        self.guild_options: list[tuple[int, str]] = list(DEFAULT_GUILD_OPTIONS)
        self._busy = False

        self.alias_var = tk.StringVar(value=str(saved.get("account_alias", "")))
        self.username_var = tk.StringVar()
        self.game_password_var = tk.StringVar()
        self.guild_name_var = tk.StringVar(value=str(saved.get("guild_name", GUILD_NAMES[0])))
        self.guild_id_var = tk.StringVar(value=str(saved.get("guild_id", "")))
        self.difficulty_var = tk.StringVar(value=str(saved.get("difficulty", "5")))
        self.max_count_var = tk.StringVar(value=str(saved.get("max_count", "100")))
        self.perfect_start_var = tk.BooleanVar(value=_as_bool(saved.get("perfect_start", False)))
        self.third_block_type_var = tk.StringVar(value=str(saved.get("third_block_type", "事件")))
        self.second_block_type_var = tk.StringVar(value=str(saved.get("second_block_type", "遗物")))
        # 返回标题页是一个短暂的断线恢复窗口；点击频率限制在用户要求的
        # 100~300ms 范围内，避免把这个动作和普通识别间隔混在一起。
        self.recovery_interval_var = tk.StringVar(value=str(saved.get("recovery_click_interval_ms", 180)))
        self.saved_boss_ids = {
            3: self._saved_id_list(saved.get("area3_bosses", DEFAULT_BOSS_IDS[3])),
            5: self._saved_id_list(saved.get("area5_bosses", DEFAULT_BOSS_IDS[5])),
        }
        self.status_var = tk.StringVar(value="内置直连：请登录游戏账号")
        self.selected_count_var = tk.StringVar(value="尚未选择游戏账号")

        self._build()

    def _build(self):
        self.columnconfigure(0, weight=1)
        settings = ttk.LabelFrame(self, text="黎明界开局设置", padding=10)
        self.opening_settings_frame = settings
        settings.grid(row=2, column=0, sticky="ew", padx=10, pady=6)
        settings.columnconfigure(1, weight=1)
        ttk.Label(settings, text="目标公会：").grid(row=0, column=0, sticky="e", padx=4, pady=4)
        self.guild_combo = ttk.Combobox(settings, textvariable=self.guild_name_var, values=GUILD_NAMES, state="readonly", width=22)
        self.guild_combo.grid(row=0, column=1, sticky="w", padx=4, pady=4)
        self.guild_combo.bind("<<ComboboxSelected>>", self._guild_selection_changed, add="+")
        ttk.Label(settings, text="使用国服公会与 Boss 编号筛选接口初始地图。", foreground="#666666").grid(
            row=1, column=0, columnspan=4, sticky="w", padx=4, pady=(2, 5)
        )
        self._set_guild_options(self.guild_options)
        ttk.Label(settings, text="难度：").grid(row=2, column=0, sticky="e", padx=4, pady=4)
        ttk.Combobox(settings, textvariable=self.difficulty_var, values=DIFFICULTIES, state="readonly", width=8).grid(
            row=2, column=1, sticky="w", padx=4, pady=4
        )
        ttk.Label(settings, text="最大重开次数：").grid(row=2, column=2, sticky="e", padx=4, pady=4)
        ttk.Combobox(settings, textvariable=self.max_count_var, values=MAX_REROLL_COUNTS, state="readonly", width=12).grid(
            row=2, column=3, sticky="w", padx=4, pady=4
        )
        ttk.Checkbutton(settings, text="完美开局（更严格，耗时更久）", variable=self.perfect_start_var).grid(
            row=3, column=0, columnspan=2, sticky="w", padx=4, pady=4
        )
        ttk.Label(settings, text="区域 3/5 第 3 格：").grid(row=3, column=2, sticky="e", padx=4, pady=4)
        ttk.Combobox(settings, textvariable=self.third_block_type_var, values=("遗物", "事件", "任意"), state="readonly", width=12).grid(
            row=3, column=3, sticky="w", padx=4, pady=4
        )
        boss_frame = ttk.LabelFrame(settings, text="Boss 多选", padding=5)
        boss_frame.grid(row=4, column=0, columnspan=4, sticky="ew", padx=4, pady=(4, 2))
        boss_frame.columnconfigure(0, weight=1)
        boss_frame.columnconfigure(1, weight=1)
        area3_frame = ttk.LabelFrame(boss_frame, text="区域 3 Boss", padding=4)
        area3_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        area5_frame = ttk.LabelFrame(boss_frame, text="区域 5 Boss", padding=4)
        area5_frame.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        self.area3_boss_checks = ttk.Frame(area3_frame)
        self.area3_boss_checks.pack(fill="both", expand=True)
        self.area5_boss_checks = ttk.Frame(area5_frame)
        self.area5_boss_checks.pack(fill="both", expand=True)
        ttk.Label(
            boss_frame,
            text="区域 3、区域 5 的全部候选 Boss 都会显示；未勾选只是不作为筛选条件，不会隐藏。",
            foreground="#666666",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self._set_boss_options(self.boss_options)
        ttk.Label(settings, text="区域 2 第 4 格：").grid(row=5, column=2, sticky="e", padx=4, pady=4)
        ttk.Combobox(settings, textvariable=self.second_block_type_var, values=("遗物", "商店", "任意"), state="readonly", width=12).grid(
            row=5, column=3, sticky="w", padx=4, pady=4
        )
        if self.on_open_timing:
            ttk.Button(settings, text="28. 等待时间与校验次数", command=self.on_open_timing).grid(
                row=6, column=0, columnspan=2, sticky="w", padx=4, pady=4)
        ttk.Label(settings, text="刷开局期间暂停页面识别。", foreground="#666666").grid(
            row=6, column=2, columnspan=2, sticky="w", padx=4, pady=4
        )
        action = ttk.Frame(settings)
        action.grid(row=7, column=0, columnspan=4, sticky="ew", pady=(5, 0))
        self.run_btn = ttk.Button(action, text="开始直连刷开局", command=self.run_start)
        self.run_btn.pack(side="left")
        ttk.Button(action, text="查看最近结果", command=self.view_results).pack(side="left", padx=6)
        ttk.Label(action, textvariable=self.status_var, foreground="#305080").pack(side="left", padx=12)

        log_box = ttk.LabelFrame(self, text="直连开局结果", padding=6)
        log_box.grid(row=3, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.rowconfigure(3, weight=1)
        self.log_text = tk.Text(log_box, height=9, wrap="word", state="disabled")
        self.log_text.pack(fill="both", expand=True)

    def add_sync_listener(self, callback: Callable[[list[str], str, bool, bool], None]) -> None:
        """Register another view that mirrors the shared 内置开局 login state.

        The callback receives ``(accounts, selected_alias, logged_in, busy)`` and
        is always invoked on Tk's main thread because all state changes here are
        made by the page's UI callbacks.
        """
        if callback not in self._sync_listeners:
            self._sync_listeners.append(callback)
            callback(list(self.accounts), self.alias_var.get().strip(), bool(self.client and self.client.logged_in), bool(self._busy))

    def _notify_sync_listeners(self) -> None:
        payload = (list(self.accounts), self.alias_var.get().strip(), bool(self.client and self.client.logged_in), bool(self._busy))
        for callback in list(self._sync_listeners):
            try:
                callback(*payload)
            except Exception as exc:
                self._write_log(f"同步 内置开局 登录栏失败：{exc}")

    def _recovery_interval_ms(self) -> int:
        try:
            value = max(100, min(300, int(float(self.recovery_interval_var.get()))))
        except (TypeError, ValueError, OverflowError):
            value = 180
        self.recovery_interval_var.set(str(value))
        return value

    @staticmethod
    def _saved_id_list(value: Any) -> list[int]:
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        if not isinstance(value, (list, tuple, set)):
            return []
        result = []
        for item in value:
            try:
                result.append(int(item))
            except (TypeError, ValueError):
                continue
        return result

    def _selected_boss_ids(self, area: int) -> list[int]:
        return [
            int(boss_id)
            for boss_id, var in self.boss_option_vars.get(area, {}).items()
            if bool(var.get())
        ]

    def _guild_selection_changed(self, _event=None) -> None:
        selected = self.guild_name_var.get().strip()
        for guild_id, display in self.guild_options:
            if display == selected:
                self.guild_id_var.set(str(guild_id))
                break
        self._persist()

    def _set_guild_options(self, rows: list[tuple[int, str]]) -> None:
        if not rows:
            return
        self.guild_options = list(rows)
        self.guild_combo.configure(values=[display for _guild_id, display in rows])
        wanted_name = self.guild_name_var.get().strip()
        wanted_id = self.guild_id_var.get().strip()
        selected_index = next((i for i, (guild_id, _display) in enumerate(rows)
                               if str(guild_id) == wanted_id), None)
        if selected_index is None:
            selected_index = next((i for i, (_guild_id, display) in enumerate(rows)
                                   if display == wanted_name), 0)
        guild_id, display = rows[selected_index]
        self.guild_name_var.set(display)
        self.guild_id_var.set(str(guild_id))

    def _set_boss_options(self, options: Mapping[int, list[tuple[int, str]]]) -> None:
        if self._boss_widgets_ready:
            for area in (3, 5):
                self.saved_boss_ids[area] = self._selected_boss_ids(area)
        for area, container in ((3, self.area3_boss_checks), (5, self.area5_boss_checks)):
            rows = list(options.get(area, []))
            self.boss_options[area] = rows
            for child in container.winfo_children():
                child.destroy()
            self.boss_option_vars[area] = {}
            selected = set(self.saved_boss_ids.get(area, []))
            container.columnconfigure(0, weight=1)
            container.columnconfigure(1, weight=1)
            for index, (boss_id, display) in enumerate(rows):
                var = tk.BooleanVar(value=boss_id in selected)
                self.boss_option_vars[area][int(boss_id)] = var
                ttk.Checkbutton(
                    container,
                    text=display,
                    variable=var,
                    command=self._persist,
                ).grid(row=index // 2, column=index % 2, sticky="w", padx=3, pady=2)
        self._boss_widgets_ready = True

    def _worker(self, work: Callable[[], Any], done: Callable[[Any], None], *, status: str) -> None:
        if self._busy:
            return
        self._set_busy(True, status)

        def run() -> None:
            try:
                value = work()
            except Exception as exc:
                self.after(0, lambda e=exc: None if getattr(self, '_closing_for_exit', False)
                           else self._operation_error(e))
            else:
                self.after(0, lambda v=value: self._operation_done(done, v))

        self._worker_thread = threading.Thread(target=run, daemon=True, name="native-opening")
        self._worker_thread.start()

    def _operation_done(self, done: Callable[[Any], None], value: Any) -> None:
        self._set_busy(False)
        try:
            done(value)
        except Exception as exc:
            self._operation_error(exc)

    def _update_selected_count(self) -> None:
        alias = self.alias_var.get().strip()
        if alias and alias in self.accounts:
            self.selected_count_var.set(f"当前账号：{alias}")
        elif alias:
            self.selected_count_var.set(f"上次账号：{alias}（当前列表未找到）")
        else:
            self.selected_count_var.set("尚未选择 内置开局 账号")

    @staticmethod
    def route_text_from_result(payload: Any) -> str:
        """Extract 内置开局's five ``区域`` route lines from a text result."""
        if not isinstance(payload, Mapping):
            return ""
        raw_log = str(payload.get("log", "") or "")
        rows = []
        for raw_line in raw_log.splitlines():
            line = raw_line.strip()
            if re.match(r"^区域\s*[1-5]\s*[:：]", line):
                rows.append(line)
        return "\n".join(rows)

    def _set_busy(self, value: bool, text: str = "") -> None:
        self._busy = value
        state = "disabled" if value else "normal"
        self.login_btn.configure(state=state)
        self.refresh_btn.configure(state="disabled" if value or self.client is None else "normal")
        self.run_btn.configure(state=state)
        self.account_combo.configure(state="disabled" if value or not self.accounts else "readonly")
        if text:
            self.status_var.set(text)
        self._notify_sync_listeners()
