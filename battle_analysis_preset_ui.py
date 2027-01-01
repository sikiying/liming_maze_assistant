# -*- coding: utf-8 -*-
"""Preview and deliver flexible client presets derived from timed clears."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from battle_analysis_client import install_client_presets, write_export_bundle
from battle_analysis_presets import build_flexible_presets


class PresetExportDialog(tk.Toplevel):
    def __init__(self, parent, store, filters):
        super().__init__(parent)
        self.title("客户端编队：汇总快速阵容，合成核心与候选池")
        self.transient(parent)
        self.grab_set()
        self.store = store
        self.filters = {key: value for key, value in filters.items()
                        if key in {"kind", "stage", "machine", "attribute", "damage_type"}}
        self.result = None
        self.busy = False
        self.events = queue.Queue()
        self.row_data = []
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.geometry(f"{min(1280, self.winfo_screenwidth() - 40)}x{min(780, self.winfo_screenheight() - 80)}")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.top_n = tk.StringVar(value="5")
        self.min_samples = tk.StringVar(value="1")
        self.metric = tk.StringVar(value="游戏内用时")
        self.status = tk.StringVar(value="正在汇总计时样本…")
        self._build()
        self._timer = self.after(100, self.poll)
        self.after(150, self.refresh)

    def _build(self):
        ttk.Label(self, text="每个关卡最多 18 套：5 属性及混合属性 × 物理 / 法术 / 混合",
                  font=("Microsoft YaHei UI", 15, "bold")).grid(row=0, column=0, sticky="w", padx=14, pady=(12, 7))
        ttk.Label(self, text=("混合属性独立保留。同分类合并最快的几套不同阵容：共同角色设为核心，其余按属性、职业和物法分配可替换角色池。"
                             "客户端按角色池和已有角色权重编队。"), wraplength=1170).grid(row=1, column=0, sticky="ew", padx=14)
        controls = ttk.Frame(self, padding=(14, 10))
        controls.grid(row=2, column=0, sticky="ew")
        ttk.Label(controls, text="合并最快阵容数").pack(side="left")
        ttk.Spinbox(controls, textvariable=self.top_n, from_=2, to=50, width=5).pack(side="left", padx=(6, 15))
        ttk.Label(controls, text="每套最少计时样本").pack(side="left")
        ttk.Spinbox(controls, textvariable=self.min_samples, from_=1, to=10000, width=6).pack(side="left", padx=(6, 15))
        ttk.Label(controls, text="速度口径").pack(side="left")
        ttk.Combobox(controls, textvariable=self.metric, values=("游戏内用时", "接口耗时（近似）"),
                     state="readonly", width=17).pack(side="left", padx=(6, 15))
        self.refresh_button = ttk.Button(controls, text="重新生成预览", command=self.refresh)
        self.refresh_button.pack(side="left")
        box = ttk.Frame(self, padding=(14, 0))
        box.grid(row=3, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        fields = ("attribute", "damageType", "stageName", "medianSeconds", "sourceTeams", "count", "required", "choices")
        self.table = ttk.Treeview(box, columns=fields, show="headings", selectmode="browse")
        headings = ("属性", "物法", "关卡名称", "参考耗时 / 秒 ↓", "合并阵容数", "最快队样本数", "共同核心", "可替换角色池")
        widths = (70, 70, 150, 140, 90, 100, 220, 450)
        for key, title, width in zip(fields, headings, widths):
            self.table.heading(key, text=title, command=lambda k=key: self.sort(k))
            self.table.column(key, width=width, stretch=key in {"required", "choices"}, anchor="w")
        self.table.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(box, orient="vertical", command=self.table.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(box, orient="horizontal", command=self.table.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.table.bind("<<TreeviewSelect>>", self.details)
        self.detail = tk.Text(self, height=6, wrap="word", state="disabled", font=("Microsoft YaHei UI", 9))
        self.detail.grid(row=4, column=0, sticky="ew", padx=14, pady=(8, 4))
        ttk.Label(self, text=("参考耗时取原始候选阵容的有效用时中位数，越小越优先；新组合未经计时。"
                             "不同关卡 ID 不混算；多队 Boss、无有效计时、无可替换角色的分类单独跳过。\n"
                             "旧缓存缺少游戏计时时，请重新导入原记录或同步服务器补齐。写入客户端前请先关闭客户端，完成后重启。"),
                  wraplength=1170).grid(row=5, column=0, sticky="ew", padx=14, pady=5)
        footer = ttk.Frame(self, padding=(14, 8, 14, 12))
        footer.grid(row=6, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status, wraplength=760).grid(row=0, column=0, sticky="w")
        self.save_button = ttk.Button(footer, text="保存编队文件", command=self.save, state="disabled")
        self.save_button.grid(row=0, column=1, padx=5)
        self.install_button = ttk.Button(footer, text="写入客户端目录", command=self.install, state="disabled")
        self.install_button.grid(row=0, column=2, padx=5)

    def run(self, task, done):
        if self.busy:
            return
        self.busy = True
        for button in (self.refresh_button, self.save_button, self.install_button):
            button.configure(state="disabled")
        def work():
            try:
                self.events.put((done, task(), None))
            except Exception as exc:
                self.events.put((None, None, str(exc)))
        threading.Thread(target=work, daemon=True, name="client-preset-export").start()

    def poll(self):
        try:
            callback, value, error = self.events.get_nowait()
            self.busy = False
            self.refresh_button.configure(state="normal")
            if error:
                self.status.set(error)
                messagebox.showerror("编队操作未完成", error, parent=self)
            else:
                callback(value)
            usable = bool(self.result and self.result["payload"]["preset_teams"])
            for button in (self.save_button, self.install_button):
                button.configure(state="normal" if usable else "disabled")
        except queue.Empty:
            pass
        self._timer = self.after(100, self.poll)

    def refresh(self):
        if self.busy:
            return
        try:
            top_n, minimum = int(self.top_n.get()), int(self.min_samples.get())
            if not 2 <= top_n <= 50 or minimum < 1:
                raise ValueError
        except ValueError:
            messagebox.showinfo("候选范围", "合并阵容数须为 2～50，每套最少样本须为正整数。", parent=self)
            return
        metric = "game" if self.metric.get() == "游戏内用时" else "api"
        self.status.set("正在按属性、物法、关卡和速度生成灵活编队…")
        # Drop the previous preview so a failed refresh cannot export stale rules.
        self.result = None
        self.row_data = []
        self.table.delete(*self.table.get_children())
        self.run(lambda: build_flexible_presets(self.store, self.filters, top_n=top_n,
                                                min_samples=minimum, metric=metric), self.render)

    def render(self, result):
        self.result = result
        self.row_data = list(result["rows"])
        self.fill()
        skipped = result.get("manifest", {}).get("skipped", {})
        self.status.set(f"已生成 {len(self.row_data)} 套灵活编队。跳过情况：{json.dumps(skipped, ensure_ascii=False)}")
        self.write_detail("选择一行查看共同核心、选择框和原始速度依据。")

    def fill(self):
        self.table.delete(*self.table.get_children())
        for index, row in enumerate(self.row_data):
            self.table.insert("", "end", iid=str(index), values=(
                row["attribute"], row["damageType"], row["stageName"], f"{row['medianSeconds']:.3f}",
                row["sourceTeams"], row.get("count", ""), row["required"], row["choices"]))

    def sort(self, key):
        if not self.row_data:
            return
        numeric = key in {"medianSeconds", "sourceTeams", "count"}
        reverse = getattr(self, "last_sort", None) == (key, False)
        self.last_sort = key, reverse
        self.row_data.sort(key=lambda row: row.get(key) or (0 if numeric else ""), reverse=reverse)
        self.fill()

    def write_detail(self, text):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")

    def details(self, event=None):
        selection = self.table.selection()
        if not selection or not self.result:
            return
        row = self.row_data[int(selection[0])]
        manifest = self.result["manifest"].get("presets", {}).get(row["id"], {})
        self.write_detail(f"{row['name']}\n共同核心：{row['required']}\n选择框：{row['choices']}\n"
                          + json.dumps(manifest, ensure_ascii=False, indent=2))

    def save(self):
        if self.busy or not self.result:
            return
        directory = filedialog.askdirectory(parent=self, title="选择编队文件的保存位置")
        if not directory:
            return
        stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d_%H%M%S_%f")
        target = Path(directory) / ("客户端编队_" + stamp)
        snapshot = self.result
        self.status.set("正在保存编队文件和统计依据…")
        def done(info):
            self.status.set(f"已保存：{info['path']}")
            messagebox.showinfo("编队已导出", f"编队文件：\n{info['path']}\n\n可通过“写入客户端目录”合并到客户端。", parent=self)
        self.run(lambda: write_export_bundle(snapshot, target), done)

    def install(self):
        if self.busy or not self.result:
            return
        directory = filedialog.askdirectory(parent=self, title="选择已关闭的客户端目录（包含 config/role_weights.json）")
        if not directory:
            return
        snapshot = self.result
        self.status.set("正在校验客户端角色名称并备份、合并编队…")
        def done(info):
            self.status.set(f"已写入 {info['count']} 套编队，跳过 {info.get('skipped_count', 0)} 套。")
            messagebox.showinfo("客户端编队已写入", f"{info['path']}\n\n原配置已备份，原有其它编队和设置保留。"
                                f"\n新增 {info.get('added', 0)} 套，更新 {info.get('updated', 0)} 套，跳过 {info.get('skipped_count', 0)} 套。"
                                "\n重启客户端，第4页即可查看使用；自动模式优先匹配本次导出的快速方案。", parent=self)
        self.run(lambda: install_client_presets(snapshot, Path(directory)), done)

    def close(self):
        if self.busy:
            self.status.set("当前操作完成后即可关闭此窗口。")
            return
        self.after_cancel(self._timer)
        self.destroy()
