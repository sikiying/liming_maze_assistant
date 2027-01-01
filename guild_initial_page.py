"""Portrait picker for the built-in Labyrinth starting guilds."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from guild_initial_roles import ensure_guild_initial_profiles, guild_initial_roles


class GuildInitialPage(ttk.Frame):
    def __init__(self, parent, *, config, thumbnail):
        super().__init__(parent, padding=10)
        self.cfg = config
        self.thumbnail = thumbnail
        self.profiles = ensure_guild_initial_profiles(config.data)
        self.current_profile = None
        self.selected = []
        self.cards = []
        self.photos = {}
        self.columns = 0
        self.enabled_var = tk.BooleanVar(value=True)
        self.title_var = tk.StringVar()
        self.count_var = tk.StringVar()
        self.status_var = tk.StringVar()

        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        ttk.Style(self).configure("GuildInitial.Treeview", rowheight=38)
        left = ttk.LabelFrame(self, text="初始公会", padding=8)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 12))
        tree_box = ttk.Frame(left)
        tree_box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_box, columns=("count",), show="tree headings", height=min(10, len(self.profiles)),
                                 selectmode="browse", style="GuildInitial.Treeview")
        self.tree.heading("#0", text="公会")
        self.tree.heading("count", text="已选")
        self.tree.column("#0", width=135, minwidth=110, stretch=False)
        self.tree.column("count", width=56, minwidth=56, anchor="center", stretch=False)
        guild_scrollbar = ttk.Scrollbar(tree_box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=guild_scrollbar.set)
        guild_scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._select_guild)
        ttk.Label(left, text="与第23页目标公会一致", foreground="#666666").pack(anchor="w", pady=(8, 0))

        right = ttk.Frame(self)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(3, weight=1)
        heading = ttk.Frame(right)
        heading.grid(row=0, column=0, sticky="ew")
        ttk.Label(heading, textvariable=self.title_var,
                  font=("Microsoft YaHei UI", 13, "bold")).pack(side="left")
        ttk.Checkbutton(heading, text="启用该公会配置", variable=self.enabled_var,
                        command=self._save).pack(side="right", padx=6)
        ttk.Label(right, text="点击头像选择3名初始角色，再次点击可取消。", foreground="#555555").grid(
            row=1, column=0, sticky="w", pady=(6, 10))

        selected_box = ttk.LabelFrame(right, text="已选初始角色", padding=8)
        selected_box.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        self.slots = []
        for index in range(3):
            selected_box.columnconfigure(index, weight=1)
            button = tk.Button(selected_box, compound="left", relief="flat", borderwidth=0,
                               anchor="w", padx=8, pady=5, cursor="hand2",
                               command=lambda i=index: self._remove_slot(i))
            button.grid(row=0, column=index, sticky="ew", padx=3)
            self.slots.append(button)

        pool = ttk.LabelFrame(right, text="该公会可选角色", padding=6)
        pool.grid(row=3, column=0, sticky="nsew")
        self.canvas = tk.Canvas(pool, highlightthickness=0, background="#f5f5f5", height=350)
        scrollbar = ttk.Scrollbar(pool, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.grid_frame = tk.Frame(self.canvas, background="#f5f5f5")
        self.window_id = self.canvas.create_window((0, 0), window=self.grid_frame, anchor="nw")
        self.canvas.bind("<Configure>", self._resize)
        self.grid_frame.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<MouseWheel>", self._scroll)
        self.grid_frame.bind("<MouseWheel>", self._scroll)

        footer = ttk.Frame(right)
        footer.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        ttk.Label(footer, textvariable=self.count_var).pack(side="left")
        ttk.Button(footer, text="清空已选", command=self.clear_selection).pack(side="left", padx=12)
        ttk.Label(footer, textvariable=self.status_var, foreground="#376b42").pack(side="left", padx=6)
        ttk.Label(right, text="选择会自动保存。本局按实际公会使用配置；未选满或角色不可选时按评分补齐。",
                  foreground="#666666", wraplength=700, justify="left").grid(
                      row=5, column=0, sticky="w", pady=(8, 0))
        for profile in self.profiles:
            self.tree.insert("", "end", iid=str(profile["id"]), text=profile["name"],
                             values=(self._profile_count(profile),))
        target = str(config.data.get("autopcr", {}).get("guild_id", ""))
        first = next((p for p in self.profiles if str(p["guild_id"]) == target), self.profiles[0])
        self.tree.selection_set(str(first["id"]))
        self._select_guild()

    @staticmethod
    def _profile_count(profile):
        return f"{len([name for name in profile.get('roles', []) if name])}/3" if profile.get("enabled", True) else "停用"

    def reload_profiles(self):
        selected = self.tree.selection()
        self.profiles = ensure_guild_initial_profiles(self.cfg.data)
        self.current_profile = None
        self.tree.delete(*self.tree.get_children())
        for profile in self.profiles:
            self.tree.insert('', 'end', iid=str(profile['id']), text=profile['name'],
                             values=(self._profile_count(profile),))
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])
            self._select_guild()

    def _select_guild(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        profile = next((p for p in self.profiles if str(p["id"]) == selection[0]), None)
        if profile is None or profile is self.current_profile:
            return
        self.current_profile = profile
        self.title_var.set(profile["name"])
        self.enabled_var.set(bool(profile.get("enabled", True)))
        self.selected = list(dict.fromkeys(name for name in profile.get("roles", []) if name))[:3]
        self.status_var.set("")
        self.refresh_roles()

    def refresh_roles(self):
        if self.current_profile is None:
            return
        for child in self.grid_frame.winfo_children():
            child.destroy()
        self.cards.clear()
        self.photos.clear()
        self.roles = guild_initial_roles(self.current_profile["guild_id"], self.cfg.data.get("roles", []))
        self.roles_by_name = {role["name"]: role for role in self.roles}
        for role in self.roles:
            name = role["name"]
            photo = self.thumbnail(role, (76, 76), self)
            if photo is not None:
                self.photos[(name, 76)] = photo
            card = tk.Button(self.grid_frame, image=photo if photo is not None else "", text=name,
                             compound="top", wraplength=102, font=("Microsoft YaHei UI", 9),
                             padx=6, pady=6, borderwidth=1, relief="solid", cursor="hand2",
                             background="white", activebackground="#e4efff",
                             command=lambda n=name: self.toggle_role(n))
            if photo is None:
                card.configure(width=12, height=6)
            card.bind("<MouseWheel>", self._scroll)
            self.cards.append((name, card))
        self.columns = 0
        self._layout_cards(max(1, self.canvas.winfo_width()))
        self.canvas.yview_moveto(0)
        self._update_selection()

    def _resize(self, event):
        self.canvas.itemconfigure(self.window_id, width=event.width)
        self._layout_cards(event.width)

    def _layout_cards(self, width):
        columns = max(1, width // 128)
        if columns == self.columns:
            return
        self.columns = columns
        for index, (_name, card) in enumerate(self.cards):
            card.grid(row=index // columns, column=index % columns, padx=4, pady=4, sticky="nsew")

    def _scroll(self, event):
        if self.canvas.bbox("all") and self.grid_frame.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def toggle_role(self, name):
        if name in self.selected:
            self.selected.remove(name)
        elif len(self.selected) < 3:
            self.selected.append(name)
        else:
            self.status_var.set("已选满3名，请先点击已选头像取消。")
            return
        self._save()
        self._update_selection()

    def _remove_slot(self, index):
        if index < len(self.selected):
            self.toggle_role(self.selected[index])

    def clear_selection(self):
        self.selected.clear()
        self._save()
        self._update_selection()

    def _save(self):
        if self.current_profile is None:
            return
        self.current_profile["roles"] = self.selected + [""] * (3 - len(self.selected))
        self.current_profile["enabled"] = bool(self.enabled_var.get())
        profile_id = str(self.current_profile["id"])
        try:
            self.cfg.save_guild_initial_profiles()
        except (OSError, ValueError) as error:
            self.status_var.set("保存失败，选择尚未写入文件")
            messagebox.showerror("公会角色保存失败", str(error), parent=self)
            return
        self.profiles = self.cfg.data["guild_initial_profiles"]
        self.current_profile = next(profile for profile in self.profiles if str(profile["id"]) == profile_id)
        self.selected = [name for name in self.current_profile.get("roles", []) if name]
        self.enabled_var.set(bool(self.current_profile.get("enabled", True)))
        for profile in self.profiles:
            self.tree.item(str(profile["id"]), values=(self._profile_count(profile),))
        self.status_var.set("已自动保存")

    def _update_selection(self):
        self.count_var.set(f"已选 {len(self.selected)}/3")
        for name, card in self.cards:
            selected = name in self.selected
            card.configure(background="#dcecff" if selected else "white",
                           foreground="#174e9b" if selected else "#222222",
                           relief="sunken" if selected else "solid",
                           text=(f"✓ {self.selected.index(name) + 1}  {name}" if selected else name))
        for index, button in enumerate(self.slots):
            if index >= len(self.selected):
                button.configure(image="", text=f"{index + 1}  待选择", foreground="#888888")
                continue
            name = self.selected[index]
            key = (name, 42)
            role = self.roles_by_name.get(name)
            if key not in self.photos and role is not None:
                photo = self.thumbnail(role, (42, 42), self)
                if photo is not None:
                    self.photos[key] = photo
            photo = self.photos.get(key)
            button.configure(image=photo if photo is not None else "", text=f" {index + 1}. {name}",
                             foreground="#174e9b", wraplength=150)
