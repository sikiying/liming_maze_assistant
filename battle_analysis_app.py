# -*- coding: utf-8 -*-
"""Independent, offline-first desktop viewer for successful battle lineups."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from battle_analysis import AnalysisStore
from battle_analysis_presets import build_flexible_presets
from battle_analysis_client import write_export_bundle
from battle_analysis_preset_ui import PresetExportDialog
from battle_analysis_sync import SyncCancelled, sync_server


def application_dir() -> Path:
    return Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent


TABLES = {
    "classifications": "按属性 / 物法 / 关卡",
    "roles": "角色频率", "pairs": "双人组合", "triples": "三人组合",
    "teams": "完整队伍", "crossStage": "跨关卡共通配置",
}
HONG_KONG = timezone(timedelta(hours=8))
APP_EDITION = "2026.10.23 完整属性版"
COLUMNS = ("label", "count", "share", "machines", "stages", "medianSeconds")
CLASSIFICATION_COLUMNS = ("attribute", "damageType", "stageLabel", "count", "share", "teams", "machines", "medianSeconds")
HEADINGS = {
    "label": "角色 / 组合（忽略站位）", "count": "通关样本数", "share": "样本占比",
    "machines": "设备数", "stages": "关卡数", "medianSeconds": "接口耗时中位数 / 秒",
    "attribute": "队伍主属性", "damageType": "物理 / 法术", "stageLabel": "具体关卡",
    "teams": "不同完整阵容数",
}
ATTRIBUTES = ("火", "水", "风", "光", "暗", "混合属性", "未知属性")
DAMAGE_TYPES = ("物理", "法术", "混合", "无参判角色", "未知类型")
NOTE = (
    "统计成功样本中的出现频率，不代表胜率或因果关系。同一 recordId 只计一次；"
    "不同关卡 ID 分开统计；同一设备的多次通关仍分别计数。\n"
    "角色 / 组合占比以有队伍的通关记录为分母；完整队伍以五名不同角色齐全的通关记录为分母。"
    "接口耗时包含等待和操作时间，不等同游戏战斗时长。"
    "\n主属性：五人中至少 3 人同属性，其余已知属性队列为混合属性，导出同样保留。"
    "物法：排除坦克、治疗，其余职业参与，兼有两类则为混合。缺少资料单列未知。"
)


def table_columns(key):
    return CLASSIFICATION_COLUMNS if key == "classifications" else COLUMNS


def csv_safe(value):
    # CSV is intended for Excel. Treat untrusted names as text, not formulas.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_analysis(result: dict, destination: Path, filters: dict | None = None) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    for key, title in TABLES.items():
        fields = list(table_columns(key)) + (["type", "detail"] if key == "crossStage" else [])
        filename = "属性_物法_关卡分类" if key == "classifications" else title
        with (destination / (filename + ".csv")).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow([HEADINGS.get(field, {"type": "配置类型", "detail": "符合门槛的关卡"}.get(field, field)) for field in fields])
            for row in result.get(key, []):
                writer.writerow([csv_safe(format_value(field, row.get(field))) for field in fields])
    metadata = {
        "generatedAt": datetime.now(HONG_KONG).isoformat(),
        "filters": filters or {}, "summary": result.get("summary", {}), "notes": NOTE,
    }
    (destination / "统计口径.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return destination


def format_value(field, value):
    if field == "share":
        return f"{float(value or 0):.1%}"
    if field == "medianSeconds":
        return "—" if value is None else f"{float(value):.2f}"
    return "" if value is None else value


class AnalysisApp(ttk.Frame):
    def __init__(self, root: tk.Tk, store: AnalysisStore):
        super().__init__(root, padding=18)
        self.root, self.store = root, store
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        self.closing = False
        self.result = None
        self.preset_dialog = None
        self.active_filters = {}
        self.stage_choices, self.machine_choices = {"全部关卡": ""}, {"全部设备": ""}
        self.tables, self.rows = {}, {}
        root.title("黎明迷宫 · 本地通关阵容分析 · " + APP_EDITION)
        root.geometry("1280x840")
        root.minsize(1020, 710)
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=29, font=("Microsoft YaHei UI", 10))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 19, "bold"))
        style.configure("Summary.TLabel", font=("Microsoft YaHei UI", 12))
        self.pack(fill="both", expand=True)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(5, weight=1)
        self._build()
        self.refresh_choices()
        self.root.after(100, self._poll)
        self.root.after(150, self.refresh)

    def _build(self):
        ttk.Label(self, text="通关阵容分析", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(self, text="按队伍主属性 → 物理 / 法术 → 具体关卡分类，查看各类通关阵容的共同点").grid(row=1, column=0, sticky="w", pady=(3, 12))
        sources = ttk.LabelFrame(self, text="数据来源", padding=10)
        sources.grid(row=2, column=0, sticky="ew")
        sources.columnconfigure(1, weight=1)
        toolbar = ttk.Frame(sources)
        toolbar.grid(row=0, column=0, columnspan=5, sticky="w", pady=(0, 9))
        self.action_buttons = []
        for label, command in (("导入数据库 / 记录文件", self.choose_files),
                               ("导入客户端 data 文件夹", self.choose_folder),
                               ("导入本机记录", self.import_local),
                               ("导出全部统计 CSV", self.export),
                               ("导出客户端编队", self.open_presets)):
            button = ttk.Button(toolbar, text=label, command=command)
            button.pack(side="left", padx=(0, 8))
            self.action_buttons.append(button)
        ttk.Label(sources, text="服务器地址").grid(row=1, column=0, sticky="w", padx=(0, 8))
        self.url = tk.StringVar(value="http://127.0.0.1:15565")
        ttk.Entry(sources, textvariable=self.url).grid(row=1, column=1, sticky="ew")
        ttk.Label(sources, text="Token（可留空）").grid(row=1, column=2, padx=(12, 6))
        self.token = tk.StringVar()
        ttk.Entry(sources, textvariable=self.token, show="●", width=18).grid(row=1, column=3)
        button = ttk.Button(sources, text="同步服务器全部记录", command=self.sync)
        button.grid(row=1, column=4, padx=(8, 0))
        self.action_buttons.append(button)
        ttk.Label(sources, text="旧服务器需升级导出接口；也可将服务器 battle_records.sqlite3 的一致性备份复制到本机导入。Token 仅在本次窗口使用。",
                  wraplength=1160).grid(row=2, column=0, columnspan=5, sticky="w", pady=(7, 0))

        filters = ttk.Frame(self, padding=(0, 12, 0, 8))
        filters.grid(row=3, column=0, sticky="ew")
        self.kind, self.stage, self.machine = tk.StringVar(value="全部类型"), tk.StringVar(value="全部关卡"), tk.StringVar(value="全部设备")
        self.attribute, self.damage_type = tk.StringVar(value="全部属性"), tk.StringVar(value="全部物法")
        self.min_count, self.min_share = tk.StringVar(value="3"), tk.StringVar(value="0")
        for col, (label, variable, width, values) in enumerate((
            ("类型", self.kind, 9, ["全部类型", "EX", "Boss"]),
            ("关卡", self.stage, 33, ["全部关卡"]),
            ("设备", self.machine, 21, ["全部设备"]),
        )):
            group = ttk.Frame(filters)
            group.grid(row=0, column=col, sticky="w", padx=(0, 10))
            ttk.Label(group, text=label).pack(side="left", padx=(0, 5))
            box = ttk.Combobox(group, textvariable=variable, values=values, width=width, state="readonly")
            box.pack(side="left")
            if col == 1:
                self.stage_box = box
            elif col == 2:
                self.machine_box = box
        extra = ttk.Frame(filters)
        extra.grid(row=1, column=0, columnspan=3, sticky="w", pady=(9, 0))
        ttk.Label(extra, text="主属性").pack(side="left")
        ttk.Combobox(extra, textvariable=self.attribute, values=("全部属性",) + ATTRIBUTES,
                     width=9, state="readonly").pack(side="left", padx=(5, 12))
        ttk.Label(extra, text="物法").pack(side="left")
        ttk.Combobox(extra, textvariable=self.damage_type, values=("全部物法",) + DAMAGE_TYPES,
                     width=11, state="readonly").pack(side="left", padx=(5, 12))
        ttk.Label(extra, text="最少出现次数").pack(side="left")
        ttk.Entry(extra, textvariable=self.min_count, width=6).pack(side="left", padx=(6, 14))
        ttk.Label(extra, text="最低占比 %").pack(side="left")
        ttk.Entry(extra, textvariable=self.min_share, width=6).pack(side="left", padx=(6, 14))
        button = ttk.Button(extra, text="应用筛选", command=self.refresh)
        button.pack(side="left")
        self.action_buttons.append(button)
        button = ttk.Button(extra, text="全部分类", command=self.reset_classification)
        button.pack(side="left", padx=(8, 0))
        self.action_buttons.append(button)
        ttk.Label(filters, text="双击分类行可筛选该类阵容；跨关卡配置要求每个关卡达到次数 / 占比门槛，且至少覆盖 2 个关卡。",
                  wraplength=1160).grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.summary = tk.StringVar(value="正在读取本地缓存…")
        ttk.Label(self, textvariable=self.summary, style="Summary.TLabel", wraplength=1180).grid(row=4, column=0, sticky="w", pady=(0, 10))
        self.notebook = ttk.Notebook(self)
        self.notebook.grid(row=5, column=0, sticky="nsew")
        for key, title in TABLES.items():
            frame = ttk.Frame(self.notebook, padding=5)
            frame.rowconfigure(0, weight=1)
            frame.columnconfigure(0, weight=1)
            self.notebook.add(frame, text=title)
            columns = table_columns(key)
            tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
            for field in columns:
                tree.heading(field, text=HEADINGS[field], command=lambda k=key, f=field: self.sort(k, f))
                text_column = field in {"label", "stageLabel"}
                width = (480 if field == "label" else 365) if text_column else (165 if field == "medianSeconds" else (112 if field in {"damageType", "teams"} else 92))
                tree.column(field, width=width, anchor="w" if text_column else "center", stretch=text_column)
            tree.grid(row=0, column=0, sticky="nsew")
            bar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
            bar.grid(row=0, column=1, sticky="ns")
            horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
            horizontal.grid(row=1, column=0, sticky="ew")
            tree.configure(yscrollcommand=bar.set, xscrollcommand=horizontal.set)
            tree.bind("<<TreeviewSelect>>", lambda event, k=key: self.show_detail(k))
            if key == "classifications":
                tree.bind("<Double-1>", self.drill_classification)
            self.tables[key] = tree
        self.detail = tk.StringVar(value="双击分类行，查看该属性、物法和关卡下的角色与组合；点击表头可排序。")
        ttk.Label(self, textvariable=self.detail, wraplength=1180).grid(row=6, column=0, sticky="ew", pady=(8, 5))
        ttk.Label(self, text=NOTE, wraplength=1180, foreground="#555555").grid(row=7, column=0, sticky="ew")
        bottom = ttk.Frame(self)
        bottom.grid(row=8, column=0, sticky="ew", pady=(10, 0))
        bottom.columnconfigure(0, weight=1)
        self.status = tk.StringVar(value="就绪。请选择数据来源。")
        ttk.Label(bottom, textvariable=self.status, wraplength=1060).grid(row=0, column=0, sticky="w")
        self.cancel_button = ttk.Button(bottom, text="取消当前操作", command=self.cancel.set, state="disabled")
        self.cancel_button.grid(row=0, column=1, sticky="e")

    def _run(self, task, on_success, *, cancelable=False, refresh_on_error=False):
        if self.busy:
            return
        self.busy = True
        self.cancel.clear()
        for button in self.action_buttons:
            button.configure(state="disabled")
        self.cancel_button.configure(state="normal" if cancelable else "disabled")

        def worker():
            try:
                value = task()
                self.events.put(("done", (on_success, value)))
            except Exception as exc:
                self.events.put(("error", (str(exc), refresh_on_error)))
        threading.Thread(target=worker, daemon=True).start()

    def _poll(self):
        if self.closing:
            return
        try:
            while True:
                event, value = self.events.get_nowait()
                if event == "progress":
                    self.status.set(value)
                    continue
                self.busy = False
                for button in self.action_buttons:
                    button.configure(state="normal")
                self.cancel_button.configure(state="disabled")
                if event == "done":
                    callback, payload = value
                    callback(payload)
                else:
                    error, refresh_after = value
                    self.status.set(error)
                    messagebox.showinfo("操作未完成", error, parent=self.root)
                    # A cancelled sync may already have committed complete pages.
                    if refresh_after:
                        self.refresh_choices()
                        self.refresh(completion=error)
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def choose_files(self):
        paths = filedialog.askopenfilenames(parent=self.root, title="选择服务器数据库或战斗记录（可多选）",
            filetypes=[("数据库 / 战斗记录", "*.sqlite3 *.sqlite *.db *.jsonl *.json"), ("所有文件", "*.*")])
        if paths:
            self.import_paths([Path(path) for path in paths])

    def choose_folder(self):
        path = filedialog.askdirectory(parent=self.root, title="选择客户端 data 文件夹（包含各设备的记录）")
        if path:
            self.import_paths([Path(path)])

    def import_local(self):
        path = application_dir() / "data"
        if path.is_dir() and next(path.rglob("ex_boss_battle_records.jsonl"), None) is not None:
            self.import_paths([path])
        else:
            self.choose_folder()

    def import_paths(self, paths):
        self.status.set("正在导入，原始文件只读…")
        def task():
            total = dict.fromkeys(("seen", "imported", "duplicates", "invalid"), 0)
            for path in paths:
                if self.cancel.is_set():
                    raise SyncCancelled("已取消；已导入的数据保留在本地，可再次导入自动去重。")
                self.events.put(("progress", "正在导入：" + path.name))
                stats = self.store.import_path(path)
                for key in total:
                    total[key] += stats.get(key, 0)
            return total
        self._run(task, self.imported, cancelable=True, refresh_on_error=True)

    def imported(self, stats):
        text = (f"读取 {stats.get('seen', 0):,} 条，新增 {stats.get('imported', 0):,} 条，"
                f"重复 {stats.get('duplicates', 0):,} 条，异常 {stats.get('invalid', 0):,} 条。")
        self.refresh_choices()
        self.refresh(completion=text)

    def sync(self):
        url, token = self.url.get().strip(), self.token.get().strip()
        self.status.set("正在连接服务器并读取全部记录…")
        self._run(lambda: sync_server(self.store, url, token,
            progress=lambda text: self.events.put(("progress", text)), cancel=self.cancel.is_set), self.imported, cancelable=True, refresh_on_error=True)

    def refresh_choices(self):
        choices = self.store.choices()
        for field, default, box, variable in (("stages", "全部关卡", self.stage_box, self.stage),
                                               ("machines", "全部设备", self.machine_box, self.machine)):
            mapping = {default: ""}
            for key, label in choices.get(field, []):
                # Stage labels already include IDs; retain a disambiguator for machines too.
                visible = str(label)
                if visible in mapping:
                    visible += f" [{key}]"
                mapping[visible] = key
            setattr(self, "stage_choices" if field == "stages" else "machine_choices", mapping)
            box.configure(values=list(mapping))
            if variable.get() not in mapping:
                variable.set(default)

    def refresh(self, completion=None):
        if self.busy:
            return
        try:
            minimum, share = int(self.min_count.get()), float(self.min_share.get())
            if minimum < 1 or not 0 <= share <= 100:
                raise ValueError
        except ValueError:
            messagebox.showinfo("筛选条件", "最少次数须为正整数，最低占比须为 0 到 100。", parent=self.root)
            return
        filters = dict(kind={"EX": "ex", "Boss": "boss"}.get(self.kind.get(), ""),
                       stage=self.stage_choices.get(self.stage.get(), ""),
                       machine=self.machine_choices.get(self.machine.get(), ""),
                       min_count=minimum, min_share=share / 100,
                       attribute="" if self.attribute.get() == "全部属性" else self.attribute.get(),
                       damage_type="" if self.damage_type.get() == "全部物法" else self.damage_type.get())
        self.status.set("正在统计通关阵容…")
        def done(result):
            self.active_filters, self.result = filters, result
            self.render(result)
            self.status.set(completion or "统计完成。调整关卡后点击“应用筛选”可查看该关卡的核心阵容。")
        self._run(lambda: self.store.analyze(**filters), done)

    def render(self, result):
        s = result.get("summary", {})
        self.summary.set(
            f"筛选内记录 {s.get('total', 0):,}  ·  通关 {s.get('success', 0):,}  ·  "
            f"有队伍 {s.get('withTeam', 0):,}  ·  完整五人 {s.get('completeTeams', 0):,}  ·  "
            f"缺队伍 {s.get('missingTeam', 0):,}  ·  失败 {s.get('failed', 0):,}  ·  "
            f"结果未知 {s.get('unknown', 0):,}  ·  {s.get('stages', 0)} 关卡 / {s.get('machines', 0)} 设备")
        for key, tree in self.tables.items():
            self.rows[key] = list(result.get(key, []))
            self._fill(key)
        self.detail.set("双击分类行，查看该属性、物法和关卡下的角色与组合；点击表头可排序。" if s.get("withTeam") else "暂无可分析的通关队伍。请导入记录，或放宽筛选条件。")

    def _fill(self, key):
        tree = self.tables[key]
        tree.delete(*tree.get_children())
        # Keep scrolling responsive; exports always include every matching row.
        for index, row in enumerate(self.rows[key][:10000]):
            label = (row.get("type", "") + " · " if key == "crossStage" else "") + str(row.get("label", ""))
            values = ([format_value(field, row.get(field)) for field in CLASSIFICATION_COLUMNS] if key == "classifications"
                      else [label] + [format_value(field, row.get(field)) for field in COLUMNS[1:]])
            tree.insert("", "end", iid=str(index), values=values)
        self.notebook.tab(list(TABLES).index(key), text=f"{TABLES[key]} ({len(self.rows[key]):,})")

    def sort(self, key, field):
        previous = getattr(self, "last_sort", None)
        reverse = not (previous == (key, field, True))
        self.last_sort = key, field, reverse
        text_field = field in {"label", "attribute", "damageType", "stageLabel"}
        self.rows[key].sort(key=lambda row: (row.get(field) is not None, row.get(field) or ("" if text_field else 0)), reverse=reverse)
        self._fill(key)

    def show_detail(self, key):
        selection = self.tables[key].selection()
        if not selection:
            return
        row = self.rows[key][int(selection[0])]
        if key == "classifications":
            self.detail.set(f"{row['attribute']} → {row['damageType']} → {row['stageLabel']}  |  "
                            f"{row['count']} 条通关记录，{row['teams']} 种完整阵容。双击查看该分类内的角色与组合。")
            return
        detail = str(row.get("detail", ""))
        text = str(row.get("label", "")) + ("  |  " + detail if detail else "  |  频率以当前筛选内的通关样本计算。")
        self.detail.set(text if len(text) <= 480 else text[:480] + "…（导出 CSV 可查看全部关卡）")

    def drill_classification(self, event=None):
        if self.busy:
            return
        tree = self.tables["classifications"]
        if event is not None:
            item = tree.identify_row(event.y)
            if not item:
                return
            tree.selection_set(item)
        selection = tree.selection()
        if not selection:
            return
        row = self.rows["classifications"][int(selection[0])]
        self.attribute.set(row["attribute"])
        self.damage_type.set(row["damageType"])
        for label, key in self.stage_choices.items():
            if key == row["stage"]:
                self.stage.set(label)
                break
        self.notebook.select(list(TABLES).index("roles"))
        self.refresh()

    def reset_classification(self):
        if self.busy:
            return
        self.attribute.set("全部属性")
        self.damage_type.set("全部物法")
        self.stage.set("全部关卡")
        self.notebook.select(list(TABLES).index("classifications"))
        self.refresh()

    def export(self):
        if self.result is None:
            return
        path = filedialog.askdirectory(parent=self.root, title="选择统计导出的保存位置")
        if path:
            target = Path(path) / ("阵容统计_" + datetime.now(HONG_KONG).strftime("%Y%m%d_%H%M%S_%f"))
            try:
                export_analysis(self.result, target, self.active_filters)
                self.status.set(f"已导出 {len(TABLES)} 张 CSV 与统计口径：{target}")
                messagebox.showinfo("导出完成", f"保存位置：\n{target}", parent=self.root)
            except OSError as exc:
                messagebox.showerror("导出失败", str(exc), parent=self.root)

    def open_presets(self):
        if self.busy:
            return
        if self.preset_dialog is not None and self.preset_dialog.winfo_exists():
            self.preset_dialog.lift()
            self.preset_dialog.focus_set()
            return
        if self.result is None:
            return
        self.preset_dialog = PresetExportDialog(self.root, self.store, self.active_filters)

    def close(self):
        if self.preset_dialog is not None and self.preset_dialog.winfo_exists():
            if self.preset_dialog.busy:
                self.status.set("编队导出或写入正在进行，请等待完成后关闭。")
                return
            self.preset_dialog.close()
        self.closing = True
        self.cancel.set()
        self.root.destroy()


def run_headless(args):
    """Empty analysis is a normal result and must never open a crash dialog."""
    store = None
    try:
        store = AnalysisStore(args.db)
        for path in args.imports:
            print(json.dumps(store.import_path(path), ensure_ascii=False))
        filters = dict(min_count=args.min_count, attribute=args.attribute, damage_type=args.damage_type, stage=args.stage)
        result = store.analyze(**filters)
        if args.export:
            export_analysis(result, args.export, filters)
        if args.export_presets:
            preset_filters = {key: value for key, value in filters.items() if key in {"attribute", "damage_type", "stage"}}
            preset_result = build_flexible_presets(store, preset_filters, top_n=args.preset_top,
                min_samples=args.preset_min_samples, metric=args.preset_time)
            count = len(preset_result["payload"]["preset_teams"])
            if count:
                info = write_export_bundle(preset_result, args.export_presets)
                print(json.dumps({"preset_count": count, "path": str(info["path"])}, ensure_ascii=False))
            else:
                print(json.dumps({"preset_count": 0, "status": "empty",
                    "message": "当前记录或筛选条件下没有可导出的编队；原导出文件保持不变。"}, ensure_ascii=False))
        print(json.dumps(result.get("summary", {}), ensure_ascii=False))
        return 0
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))
        return 2
    finally:
        if store is not None:
            store.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地 EX / Boss 通关阵容分析")
    parser.add_argument("--db", type=Path, default=application_dir() / "data" / "battle_analysis.sqlite3", help="本地分析缓存")
    parser.add_argument("--import", dest="imports", action="append", type=Path, default=[], help="导入数据库、JSONL 或 data 文件夹，可重复")
    parser.add_argument("--export", type=Path, help="无界面导出统计的目录")
    parser.add_argument("--headless", action="store_true", help="导入并统计，不打开窗口")
    parser.add_argument("--min-count", type=int, default=3)
    parser.add_argument("--attribute", default="", choices=("",) + ATTRIBUTES, help="队伍主属性")
    parser.add_argument("--damage-type", default="", choices=("",) + DAMAGE_TYPES, help="排除坦克、治疗后的攻击类型")
    parser.add_argument("--stage", default="", help="关卡 key，可从分析缓存 choices 获取")
    parser.add_argument("--export-presets", type=Path, help="导出客户端灵活编队和统计依据的目录")
    parser.add_argument("--preset-top", type=int, default=5, help="每个分类合并最快的不同阵容数量，默认5")
    parser.add_argument("--preset-min-samples", type=int, default=1, help="每套阵容的最少有效计时样本")
    parser.add_argument("--preset-time", choices=("game", "api"), default="game", help="游戏实际用时或接口近似耗时")
    args = parser.parse_args(argv)
    if args.headless:
        return run_headless(args)
    store = AnalysisStore(args.db)
    for path in args.imports:
        store.import_path(path)
    root = tk.Tk()
    app = AnalysisApp(root, store)
    if args.attribute:
        app.attribute.set(args.attribute)
    if args.damage_type:
        app.damage_type.set(args.damage_type)
    if args.stage:
        for label, key in app.stage_choices.items():
            if key == args.stage:
                app.stage.set(label)
                break
    root.mainloop()
    store.close()


if __name__ == "__main__":
    raise SystemExit(main())
