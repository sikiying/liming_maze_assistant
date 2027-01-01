"""Shared local account editor; saving credentials never logs into a game."""
import time
import tkinter as tk
from tkinter import ttk

from game_servers import (DEFAULT_SERVER, SERVER_LABELS, LOGIN_METHOD_LABELS, game_server,
                          available_login_methods, resolve_login_method, credential_labels)


class LocalAccountDialog(tk.Toplevel):
    def __init__(self, owner, *, on_save, server_id=DEFAULT_SERVER, login_method=None,
                 edit_alias=None, username='', bindings=0):
        super().__init__(owner)
        self.on_save = on_save
        self.editing = edit_alias is not None
        self.title('编辑本地账号' if self.editing else '新增本地账号')
        self.transient(owner.winfo_toplevel())
        self.resizable(False, False)
        panel = ttk.Frame(self, padding=16)
        panel.pack(fill='both', expand=True)
        self.alias_var = tk.StringVar(master=self)
        self.username_var = tk.StringVar(master=self)
        self.password_var = tk.StringVar(master=self)
        self.server_var = tk.StringVar(master=self, value=game_server(server_id).label)
        method = resolve_login_method(server_id, login_method)
        self.login_method_var = tk.StringVar(master=self, value=LOGIN_METHOD_LABELS[method])
        self.hint_var = tk.StringVar(master=self)
        self.status_var = tk.StringVar(master=self)
        ttk.Label(panel, text='游戏服务器：').grid(row=0, column=0, sticky='e', padx=4, pady=6)
        self.server_combo = ttk.Combobox(panel, textvariable=self.server_var, values=SERVER_LABELS, state='readonly', width=31)
        self.server_combo.grid(row=0, column=1, sticky='ew', padx=4)
        ttk.Label(panel, text='登录方式：').grid(row=1, column=0, sticky='e', padx=4, pady=6)
        self.login_method_combo = ttk.Combobox(panel, textvariable=self.login_method_var, state='readonly', width=31)
        self.login_method_combo.grid(row=1, column=1, sticky='ew', padx=4)
        entries, labels = [], []
        for row, title, variable in ((2, '账号名称：', self.alias_var), (3, '游戏账号：', self.username_var),
                                      (4, '游戏密码：', self.password_var)):
            label = ttk.Label(panel, text=title)
            label.grid(row=row, column=0, sticky='e', padx=4, pady=6)
            labels.append(label)
            entry = ttk.Entry(panel, textvariable=variable, width=34, show='*' if row == 4 else '')
            entry.grid(row=row, column=1, sticky='ew', padx=4, pady=6)
            entries.append(entry)
        self.username_label, self.password_label = labels[1:]
        self.alias_entry, self.username_entry, self.password_entry = entries
        self._identity = None
        self.login_method_var.trace_add('write', self._update_labels)
        self.server_var.trace_add('write', self._update_methods)
        self._update_methods()
        if self.editing:
            self.alias_var.set(edit_alias)
            self.username_var.set(username)
            if bindings > 1:
                ttk.Label(panel, text=f'此账号已绑定 {bindings} 个标签，修改后会同步生效。').grid(
                    row=5, column=0, columnspan=2, sticky='w', pady=(6, 0))
        ttk.Label(panel, textvariable=self.hint_var, wraplength=340).grid(
            row=6, column=0, columnspan=2, sticky='w', pady=(6, 0))
        ttk.Label(panel, textvariable=self.status_var, wraplength=340, foreground='#ac301d').grid(
            row=7, column=0, columnspan=2, sticky='w', pady=5)
        actions = ttk.Frame(panel)
        actions.grid(row=8, column=0, columnspan=2, sticky='e')
        self.save_button = ttk.Button(actions, text='保存修改' if self.editing else '保存并选择', command=self.save)
        self.save_button.pack(side='left', padx=4)
        ttk.Button(actions, text='取消', command=self.cancel).pack(side='left', padx=4)
        self.protocol('WM_DELETE_WINDOW', self.cancel)
        self.bind('<Return>', lambda _event: self.save())
        self.bind('<Escape>', lambda _event: self.cancel())
        entries[0].focus_set()
        self.grab_set()

    def selected_method(self):
        method = next((key for key, label in LOGIN_METHOD_LABELS.items() if label == self.login_method_var.get()), '')
        return resolve_login_method(self.server_var.get(), method)

    def _update_methods(self, *_args):
        options = tuple(LOGIN_METHOD_LABELS[method] for method in available_login_methods(self.server_var.get()))
        self.login_method_combo.configure(values=options, state='readonly' if len(options) > 1 else 'disabled')
        if _args or self.login_method_var.get() not in options:
            self.login_method_var.set(options[0])
        self._update_labels()

    def _update_labels(self, *_args):
        titles = credential_labels(self.server_var.get(), self.selected_method())
        self.username_label.configure(text=titles[0])
        self.password_label.configure(text=titles[1])
        if self.editing:
            secret = 'access_key' if self.selected_method() == 'credentials' else '密码'
            self.hint_var.set(f'{secret}留空可保留原值。更换账号、服务器或登录方式时，请重新填写{secret}。')
        else:
            self.hint_var.set('保存在当前 Windows 用户下，多个程序窗口共用账号列表。')
        identity = (self.server_var.get(), self.login_method_var.get())
        if identity != self._identity:
            self.username_var.set('')
            self.password_var.set('')
            self._identity = identity

    def wait_for_workers(self, busy):
        controls = (self.server_combo, self.login_method_combo, self.alias_entry,
                    self.username_entry, self.password_entry, self.save_button)
        enabled = [field for field in controls if not field.instate(['disabled'])]
        for field in enabled:
            field.state(['disabled'])
        self.status_var.set('正在关闭关联助手，关闭后将保存修改…')
        deadline = time.monotonic() + 30

        def check():
            try:
                if busy():
                    if time.monotonic() < deadline:
                        self.after(250, check)
                        return
                    raise TimeoutError('助手尚未退出，账号未修改。请稍后重新保存。')
            except Exception as exc:
                self.status_var.set(str(exc))
            else:
                self.status_var.set('')
            for field in enabled:
                field.state(['!disabled'])
            if not self.status_var.get():
                self.save()

        self.after(250, check)

    def save(self):
        if self.save_button.instate(['disabled']):
            return False
        try:
            result = self.on_save(self.alias_var.get(), self.username_var.get(), self.password_var.get(),
                                  server_id=game_server(self.server_var.get()).id, login_method=self.selected_method())
            if result is False:
                return False
        except Exception as exc:
            self.status_var.set(str(exc))
            return False
        self.cancel()
        return True

    def cancel(self):
        self.on_save = None
        self.password_var.set('')
        self.username_var.set('')
        self.destroy()
