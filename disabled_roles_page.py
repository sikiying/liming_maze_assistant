"""Per-account battle exclusions for the lightweight Tk account manager."""
from __future__ import annotations

from math import ceil
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from unicodedata import normalize

from account_settings_copy import read_shared_section
from battle_role_rules import role_unit_id
from cn_role_updates import merge_cn_role_update
from role_professions import normalize_role_profession


def _search_key(value):
    return normalize('NFKC', value).casefold()


class DisabledRolesPage(ttk.Frame):
    def __init__(self, parent, data_root, program_dir, on_change, save_command, *, sync_command=None):
        super().__init__(parent, padding=(12, 10))
        self.data_root = Path(data_root)
        self.program_dir = Path(program_dir)
        self._on_change = on_change
        self._disabled = set()
        self._saved = set()
        self._catalog = None
        self._photos = {}
        self._photo_job = None
        self.name_var = tk.StringVar(self)
        self.count_var = tk.StringVar(self)
        self.query_var = tk.StringVar(self)
        self.only_disabled_var = tk.BooleanVar(self)
        self.status_var = tk.StringVar(self)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(5, weight=1)

        heading = ttk.Frame(self)
        heading.grid(row=0, column=0, sticky='ew')
        heading.columnconfigure(0, weight=1)
        ttk.Label(heading, textvariable=self.name_var, width=1, foreground='#254963',
                  font=('Microsoft YaHei UI', 11, 'bold')).grid(row=0, column=0, sticky='ew')
        tk.Label(heading, textvariable=self.count_var, foreground='#145d65', background='#e1efee',
                 font=('Microsoft YaHei UI', 9, 'bold'), padx=10, pady=4).grid(row=0, column=1)
        hint = ttk.Label(self, foreground='#47616e', justify='left', wraplength=420,
                         text='点击角色可禁用或恢复出战。保存后从下次编队生效，不影响招募和持有。')
        hint.grid(row=1, column=0, sticky='ew', pady=(5, 9))
        if sync_command is not None:
            sources = ttk.Frame(self)
            sources.grid(row=2, column=0, sticky='ew', pady=(0, 8))
            sources.columnconfigure(1, weight=1)
            ttk.Label(sources, text='来源账号').grid(row=0, column=0, padx=(0, 6))
            self.source_combo = ttk.Combobox(sources, state='readonly', width=12)
            self.source_combo.grid(row=0, column=1, sticky='ew')
            self.sync_button = ttk.Button(sources, text='同步名单', width=-1, command=sync_command)
            self.sync_button.grid(row=0, column=2, padx=(6, 0))
            self.set_sources([])
        filters = ttk.Frame(self)
        filters.grid(row=3, column=0, sticky='ew', pady=(0, 8))
        filters.columnconfigure(1, weight=1)
        ttk.Label(filters, text='名称 / 别名 / ID').grid(row=0, column=0, padx=(0, 6))
        search = ttk.Entry(filters, textvariable=self.query_var, width=12)
        search.grid(row=0, column=1, sticky='ew')
        search.bind('<Escape>', lambda _e: self.query_var.set(''))
        self.only_disabled = ttk.Checkbutton(filters, text='只看已禁用', variable=self.only_disabled_var,
                                             command=self._render)
        self.only_disabled.grid(row=0, column=2, padx=8)
        ttk.Button(filters, text='重置筛选', width=-1, command=self._reset_filters).grid(row=0, column=3)
        self.warning = ttk.Label(self, foreground='#a13c28', wraplength=420)
        self.warning.grid(row=4, column=0, sticky='ew', pady=(0, 6))
        self.warning.grid_remove()

        table = ttk.Frame(self)
        table.grid(row=5, column=0, sticky='nsew')
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        style = ttk.Style(self)
        style.configure('DisabledRoles.Treeview', rowheight=40, font=('Microsoft YaHei UI', 9))
        style.configure('DisabledRoles.Treeview.Heading', font=('Microsoft YaHei UI', 9, 'bold'))
        self.tree = tree = ttk.Treeview(table, columns=('traits', 'id', 'state'), height=6,
                                         selectmode='none', style='DisabledRoles.Treeview')
        tree.grid(row=0, column=0, sticky='nsew')
        tree.column('#0', width=170, minwidth=170)
        for key, label, width in (('traits', '属性 / 职业', 90), ('id', '角色 ID', 70), ('state', '出战', 60)):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=width, stretch=False, anchor='center')
        tree.tag_configure('disabled', background='#fff0e7', foreground='#99401c')
        tree.tag_configure('alternate', background='#f2f7f8')
        self.empty_label = ttk.Label(tree, foreground='#546a79', background='white')
        self._down = ttk.Scrollbar(table, orient='vertical', command=tree.yview)
        self._down.grid(row=0, column=1, sticky='ns')
        self._across = ttk.Scrollbar(table, orient='horizontal', command=tree.xview)
        self._across.grid(row=1, column=0, sticky='ew')
        tree.configure(yscrollcommand=self._scroll, xscrollcommand=self._fit_across)
        tree.bind('<Button-1>', self._click)
        tree.bind('<space>', self._toggle_focused)
        tree.bind('<Return>', self._toggle_focused)
        tree.bind('<Map>', self._queue_photos)
        self.query_var.trace_add('write', self._render)

        footer = ttk.Frame(self)
        footer.grid(row=6, column=0, sticky='ew', pady=(9, 0))
        footer.columnconfigure(1, weight=1)
        self.clear_button = ttk.Button(footer, text='清空禁用', width=-1, command=self.clear)
        self.clear_button.grid(row=0, column=0)
        self.status = ttk.Label(footer, textvariable=self.status_var, wraplength=190)
        self.status.grid(row=0, column=1, sticky='ew', padx=8)
        self.save_button = ttk.Button(footer, text='保存配置', style='AccountPrimary.TButton',
                                      command=save_command)
        self.save_button.grid(row=0, column=2)

        def resize(event):
            width = max(150, event.width - 28)
            hint.configure(wraplength=width)
            self.warning.configure(wraplength=width)
            self.status.configure(wraplength=max(96, width - self.clear_button.winfo_reqwidth()
                                                 - self.save_button.winfo_reqwidth() - 18))
        self.bind('<Configure>', resize)

    @property
    def disabled_ids(self):
        return sorted(self._disabled)

    def set_sources(self, labels):
        self.source_combo.configure(values=labels, state='readonly' if labels else 'disabled')
        if labels:
            self.source_combo.current(0)
        else:
            self.source_combo.set('暂无其他已保存的账号')
        self.sync_button.state(['!disabled'] if labels else ['disabled'])

    def preview_sync(self, disabled_ids):
        """Replace only the draft. Keep the saved set for dirty and conflict checks."""
        self._disabled = set(disabled_ids)
        self.only_disabled_var.set(bool(self._disabled))
        self.query_var.set('')
        self._changed()
        if self._disabled == self._saved:
            self.status_var.set('与已保存的名单一致')
        elif self._disabled:
            self.status_var.set(f'已同步 {len(self._disabled)} 名，请保存配置')
        else:
            self.status_var.set('来源名单为空，保存后将清空禁用')

    def set_display_name(self, display_name):
        self.name_var.set(display_name or '新建账号')

    def set_profile(self, display_name, disabled_ids):
        self.set_display_name(display_name)
        self._disabled = set(disabled_ids or ())
        self._saved = self._disabled.copy()
        self.set_dirty(False)
        self._reset_filters()

    def set_dirty(self, dirty):
        self.status_var.set('有修改，请保存配置' if dirty else '配置已保存')
        self.status.configure(foreground='#965a18' if dirty else '#47616e')

    def _reset_filters(self):
        self.only_disabled_var.set(False)
        self.query_var.set('')

    def refresh(self):
        """Read the same roster as the assistant, without importing its OCR stack."""
        self._catalog = {}
        try:
            payload = read_shared_section(self.data_root, 'role_weights')
            if not payload and self.program_dir != self.data_root:
                payload = read_shared_section(self.program_dir, 'role_weights')
            if not isinstance(payload.get('roles'), list):
                raise ValueError('未找到角色列表，请先在助手中配置角色权重。')
            merge_cn_role_update(payload)
            for role in payload['roles']:
                unit_id = role_unit_id(role) if isinstance(role, dict) else None
                if not unit_id:
                    continue
                name = str(role.get('name') or unit_id)
                profession = normalize_role_profession(role.get('profession'))
                traits = ' / '.join(str(v) for v in (role.get('attr'), profession) if v)
                aliases = ' '.join(str(role.get(k) or '') for k in
                                   ('aliases', 'hoshino_name', 'hoshino_names', 'profession'))
                self._catalog[unit_id] = (name, traits, _search_key(f'{unit_id} {name} {traits} {aliases}'))
            self.warning.grid_remove()
        except (OSError, ValueError) as exc:
            self.warning.configure(text=f'读取角色列表失败，保留原禁用记录。{exc}')
            self.warning.grid()
        self._render()

    def _update_count(self):
        self.count_var.set(f'已禁用 {len(self._disabled)} 名')
        self.clear_button.state(['!disabled'] if self._disabled else ['disabled'])

    @staticmethod
    def _row_state(disabled, index):
        if disabled:
            return '已禁用', ('disabled',)
        return '允许', ('alternate',) if index % 2 else ()

    def _render(self, *_args):
        self._update_count()
        if self._catalog is None:
            return
        tree = self.tree
        tree.delete(*tree.get_children())
        terms = _search_key(self.query_var.get()).split()
        only_disabled = self.only_disabled_var.get()
        # A temporarily removed catalog row must still be visible and reversible.
        rows = dict(self._catalog)
        for uid in sorted(self._disabled - rows.keys()):
            rows[uid] = ('未收录角色', '', str(uid))
        count = 0
        for uid, (name, traits, search) in rows.items():
            disabled = uid in self._disabled
            if (only_disabled and not disabled) or not all(term in search for term in terms):
                continue
            state, tags = self._row_state(disabled, count)
            tree.insert('', 'end', iid=str(uid), text='  ' + name, image=self._photos.get(uid) or '',
                        values=(traits, str(uid), state), tags=tags)
            count += 1
        tree.heading('#0', text=f'角色（{count}）')
        if count:
            tree.focus(tree.get_children()[0])
            self.empty_label.place_forget()
        else:
            text = '没有匹配的角色' if terms else ('暂无禁用角色' if only_disabled else '暂无角色数据')
            self.empty_label.configure(text=text)
            self.empty_label.place(relx=.5, rely=.5, anchor='center')
        tree.yview_moveto(0)
        self._queue_photos()

    def _click(self, event):
        item = self.tree.identify_row(event.y)
        if item and self.tree.identify_region(event.x, event.y) in ('tree', 'cell'):
            self.tree.focus_set()
            self.tree.focus(item)
            return self._toggle_focused()

    def _toggle_focused(self, _event=None):
        tree = self.tree
        item = tree.focus()
        if item:
            uid = int(item)
            self._disabled.symmetric_difference_update({uid})
            if self.only_disabled_var.get() or uid not in self._catalog:
                next_item = tree.next(item) or tree.prev(item)
                self._render()
                if next_item:
                    tree.focus(next_item)
                    tree.see(next_item)
            else:
                state, tags = self._row_state(uid in self._disabled, tree.index(item))
                tree.item(item, tags=tags)
                tree.set(item, 'state', state)
                self._update_count()
            self._changed()
        return 'break'

    def clear(self):
        if self._disabled:
            self._disabled.clear()
            self._render()
            self._changed()

    def _changed(self):
        self.set_dirty(self._disabled != self._saved)
        self._on_change()

    def _fit_across(self, first, last):
        self._across.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            self._across.grid_remove()
        else:
            self._across.grid()

    def _scroll(self, first, last):
        self._down.set(first, last)
        self._queue_photos()

    def _queue_photos(self, _event=None):
        if self._photo_job is None and self.tree.winfo_ismapped():
            self._photo_job = self.after_idle(self._show_photos)

    def _show_photos(self):
        self._photo_job = None
        if not self.tree.winfo_ismapped():
            return
        rows = self.tree.get_children()
        first, last = self.tree.yview()
        for item in rows[int(first * len(rows)):ceil(last * len(rows)) + 1]:
            uid = int(item)
            if uid in self._photos:
                continue
            self._photos[uid] = None
            for star in ('61', '31', '11'):
                path = self.program_dir / 'unit' / f'icon_unit_{uid // 100}{star}.png'
                try:
                    image = tk.PhotoImage(master=self, file=str(path))
                    scale = max(1, ceil(max(image.width(), image.height()) / 32))
                    self._photos[uid] = image.subsample(scale)
                    self.tree.item(item, image=self._photos[uid])
                    break
                except tk.TclError:
                    continue

    def destroy(self):
        if self._photo_job is not None:
            self.after_cancel(self._photo_job)
        self._photos.clear()
        super().destroy()
