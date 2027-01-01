# -*- coding: utf-8 -*-
"""One radio group per API event, with independently editable event order."""
from __future__ import annotations

import copy
import tkinter as tk
from tkinter import ttk

from labyrinth_events import POSITION_NAMES, validate_api_events


class ApiEventSettingsPage(ttk.Frame):
    def __init__(self, master, *, rows, on_save):
        super().__init__(master, padding=10)
        self.rows = copy.deepcopy(rows)
        self.on_save = on_save
        self.choice_vars = {}
        self.card_frames = {}
        self.status = tk.StringVar(master=self, value="每个事件单独选择一个选项；选择和排序会立即保存。未选择的事件不自动点击。")
        ttk.Label(self, text="接口事件选择设置", font=("Microsoft YaHei", 12, "bold")).pack(anchor="w")
        ttk.Label(self, text="按完整 event_id 分别判断。每个选项后的圆圈为单选按钮；同名事件互不影响。"
                  "上移、下移只调整展示顺序，连续事件仍按各自ID执行。", foreground="#555555", wraplength=1000).pack(fill="x", pady=(6, 4))
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=5)
        ttk.Button(toolbar, text="新增事件", command=lambda: self.edit_event(None)).pack(side="left")
        ttk.Button(toolbar, text="保存全部设置", command=self.save_all).pack(side="left", padx=6)
        ttk.Label(self, textvariable=self.status, foreground="#305080", wraplength=1000).pack(fill="x", pady=(0, 6))
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(body, highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        bar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        bar.pack(side="right", fill="y")
        self.canvas.configure(yscrollcommand=bar.set)
        self.content = ttk.Frame(self.canvas)
        self.window_id = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self.content.bind("<Configure>", self._resize)
        self.canvas.bind("<Configure>", self._resize)
        self.render()

    def _resize(self, _event=None):
        width = max(400, self.canvas.winfo_width())
        self.canvas.itemconfigure(self.window_id, width=width)
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        for card in self.card_frames.values():
            for label in getattr(card, "_option_labels", []):
                label.configure(wraplength=max(140, width - 490))

    def _wheel(self, event):
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def render(self, focus_id=None):
        position = self.canvas.yview()[0]
        for child in self.content.winfo_children():
            child.destroy()
        self.choice_vars.clear()
        self.card_frames.clear()
        for index, row in enumerate(self.rows):
            event_id = row["event_id"]
            card = ttk.LabelFrame(self.content, text=f"{index + 1}.  {event_id}  {row['name']}", padding=8)
            card.pack(fill="x", padx=3, pady=4)
            card.columnconfigure(1, weight=1)
            card._option_labels = []
            self.card_frames[event_id] = card
            controls = ttk.Frame(card)
            controls.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 5))
            ttk.Button(controls, text="上移", width=6, state="disabled" if index == 0 else "normal",
                       command=lambda eid=event_id: self.move_event(eid, -1)).pack(side="left")
            ttk.Button(controls, text="下移", width=6, state="disabled" if index == len(self.rows) - 1 else "normal",
                       command=lambda eid=event_id: self.move_event(eid, 1)).pack(side="left", padx=4)
            ttk.Button(controls, text="编辑ID / 名称 / 选项", command=lambda eid=event_id: self.edit_event(eid)).pack(side="left", padx=4)
            var = tk.IntVar(master=self, value=int(row.get("selected_choice_id") or 0))
            self.choice_vars[event_id] = var
            ttk.Radiobutton(controls, text="不自动选择", variable=var, value=0,
                            command=lambda eid=event_id: self.select_option(eid, None)).pack(side="right")
            for option_index, option in enumerate(row["options"], 1):
                ttk.Label(card, text=str(option["choice_id"]), width=10).grid(row=option_index, column=0, sticky="nw", pady=4)
                text = ttk.Label(card, text=option["text"], wraplength=500, justify="left")
                text.grid(row=option_index, column=1, sticky="ew", padx=6, pady=4)
                card._option_labels.append(text)
                ttk.Label(card, text=f"游戏按钮：{POSITION_NAMES.get(option.get('position'), '?')}", width=12,
                          foreground="#666666").grid(row=option_index, column=2, sticky="e", padx=8)
                ttk.Radiobutton(card, text="选择此项", variable=var, value=option["choice_id"],
                                command=lambda eid=event_id, cid=option["choice_id"]: self.select_option(eid, cid)).grid(row=option_index, column=3, sticky="e", padx=4)
            # Bind locally so this page never hijacks wheel scrolling elsewhere.
            for widget in [card, controls] + list(card.winfo_children()) + list(controls.winfo_children()):
                widget.bind("<MouseWheel>", self._wheel, add="+")
        self.content.update_idletasks()
        self._resize()
        self.canvas.yview_moveto(position)
        if focus_id in self.card_frames:
            card = self.card_frames[focus_id]
            height = max(1, self.content.winfo_reqheight())
            self.canvas.yview_moveto(max(0, card.winfo_y() - 8) / height)

    def _commit(self, proposed, message):
        try:
            normalized = validate_api_events(proposed)
            self.on_save(copy.deepcopy(normalized))
        except (OSError, ValueError, TypeError) as exc:
            self.status.set(f"保存失败，已保留原设置：{exc}")
            for row in self.rows:
                var = self.choice_vars.get(row["event_id"])
                if var is not None:
                    var.set(int(row.get("selected_choice_id") or 0))
            return False
        self.rows = normalized
        self.status.set(message)
        return True

    def select_option(self, event_id, choice_id):
        proposed = copy.deepcopy(self.rows)
        row = next((item for item in proposed if item["event_id"] == event_id), None)
        if row is None:
            return False
        row["selected_choice_id"] = choice_id
        option = next((item for item in row["options"] if item["choice_id"] == choice_id), None)
        message = f"已保存：{event_id} {row['name']} → " + (f"{choice_id} {option['text']}" if option else "不自动选择")
        if not self._commit(proposed, message):
            return False
        self.choice_vars[event_id].set(int(choice_id or 0))
        return True

    def move_event(self, event_id, offset):
        source = next((index for index, row in enumerate(self.rows) if row["event_id"] == event_id), None)
        if source is None:
            return False
        target = source + offset
        if not 0 <= target < len(self.rows):
            return False
        proposed = copy.deepcopy(self.rows)
        proposed.insert(target, proposed.pop(source))
        if not self._commit(proposed, f"已保存排序：事件 {event_id} 移到第 {target + 1} 位；选项保持原设置。"):
            return False
        self.render(focus_id=event_id)
        return True

    def save_all(self):
        return self._commit(self.rows, f"已保存 {len(self.rows)} 个接口事件的选项及展示顺序。")

    def edit_event(self, event_id):
        row = next((item for item in self.rows if item["event_id"] == event_id), None)
        source = copy.deepcopy(row) if row else {"event_id": "", "name": "", "options": [], "selected_choice_id": None, "click_type": ""}
        window = tk.Toplevel(self)
        window.title("编辑接口事件" if row else "新增接口事件")
        window.transient(self.winfo_toplevel())
        window.geometry("900x460")
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        top = ttk.Frame(frame)
        top.pack(fill="x")
        id_var, name_var = tk.StringVar(master=window, value=str(source["event_id"])), tk.StringVar(master=window, value=source["name"])
        ttk.Label(top, text="事件ID：").pack(side="left")
        ttk.Entry(top, textvariable=id_var, width=12).pack(side="left", padx=5)
        ttk.Label(top, text="事件名称：").pack(side="left", padx=(15, 0))
        ttk.Entry(top, textvariable=name_var, width=35).pack(side="left", padx=5)
        ttk.Label(frame, text="填写1～3个选项。按钮位置应与游戏一致；一个选项用中，两个用左/右，三个用左/中/右。空行会忽略。",
                  wraplength=840).pack(fill="x", pady=12)
        inputs = []
        for index in range(3):
            option = source["options"][index] if index < len(source["options"]) else {}
            box = ttk.Frame(frame)
            box.pack(fill="x", pady=6)
            cid = tk.StringVar(master=window, value=str(option.get("choice_id", "")))
            text = tk.StringVar(master=window, value=option.get("text", ""))
            pos = tk.StringVar(master=window, value=POSITION_NAMES.get(option.get("position"), ""))
            ttk.Label(box, text=f"选项{index + 1} ID：").pack(side="left")
            ttk.Entry(box, textvariable=cid, width=10).pack(side="left", padx=4)
            ttk.Entry(box, textvariable=text, width=58).pack(side="left", fill="x", expand=True, padx=4)
            ttk.Combobox(box, textvariable=pos, values=tuple(POSITION_NAMES.values()), state="readonly", width=4).pack(side="left", padx=4)
            inputs.append((cid, text, pos))
        status = tk.StringVar(master=window)
        ttk.Label(frame, textvariable=status, foreground="#aa3333", wraplength=840).pack(fill="x", pady=10)
        def save():
            revised = copy.deepcopy(source)
            revised["event_id"] = id_var.get().strip()
            revised["name"] = name_var.get().strip()
            inverse = {label: key for key, label in POSITION_NAMES.items()}
            revised["options"] = [{"choice_id": cid.get().strip(), "text": text.get().strip(), "position": inverse.get(pos.get(), "")}
                                  for cid, text, pos in inputs if cid.get().strip() or text.get().strip()]
            remaining = {str(option["choice_id"]) for option in revised["options"]}
            if str(revised.get("selected_choice_id")) not in remaining:
                revised["selected_choice_id"] = None
            proposed = copy.deepcopy(self.rows)
            if row:
                index = next(i for i, item in enumerate(proposed) if item["event_id"] == event_id)
                proposed[index] = revised
            else:
                proposed.append(revised)
            if self._commit(proposed, f"已保存事件 {revised['event_id']} {revised['name']}。"):
                window.destroy()
                self.render(focus_id=int(revised["event_id"]))
            else:
                status.set(self.status.get())
        actions = ttk.Frame(frame)
        actions.pack(side="bottom", fill="x")
        ttk.Button(actions, text="保存本事件", command=save).pack(side="right", padx=4)
        ttk.Button(actions, text="取消", command=window.destroy).pack(side="right", padx=4)
