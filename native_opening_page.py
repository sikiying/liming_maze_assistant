"""Page 23: native game login, opening selection, and local route results."""
from __future__ import annotations

import json
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from opening_settings_page import OpeningSettingsPage, native_opening_settings, _as_bool
from native_captcha import solve_in_browser, ImageCaptchaPrompt
from native_credentials import (credential_revision, forget_login_authorization, load_credentials,
                                load_login_authorization, save_credentials)
from account_tickets import AccountTicketStore
from native_game_session import NativeGameSession, NativeGameError, device_profile
from native_4399_login import M4399PasswordLogin
from native_channel_game_login import ChannelGameLoginAssistant
from native_huawei_login import METHOD as QR_HUAWEI
from native_opening import NativeOpeningClient, OpeningConfig, current_opening_id
from game_servers import (DEFAULT_SERVER, SERVER_LABELS, LOGIN_METHOD_LABELS, game_server,
                          normalize_credentials, available_login_methods, resolve_login_method, credential_labels)


class NativeOpeningPage(OpeningSettingsPage):
    is_native = True

    def __init__(self, parent, *, device_provider, on_run, can_login=lambda: True, on_import_login=None,
                 reserve_device=None, auto_login_var=None, on_auto_login_change=None, reserved_tickets=None, **kwargs):
        self.device_provider, self.on_run, self.can_login = device_provider, on_run, can_login
        self.on_import_login = on_import_login
        self.reserve_device = reserve_device
        self.auto_login_var = auto_login_var if auto_login_var is not None else tk.BooleanVar(master=parent, value=True)
        self.on_auto_login_change = on_auto_login_change
        self.ticket_store = AccountTicketStore()
        self.reserved_tickets = reserved_tickets
        kwargs["settings"] = native_opening_settings(kwargs.get("settings"))
        self._saved_native_settings = dict(kwargs["settings"])
        self._native_snapshot = dict(self._saved_native_settings)
        self._login_cancel = threading.Event()
        super().__init__(parent, **kwargs)
        self._image_captcha = ImageCaptchaPrompt(self, self._login_cancel)
        self.status_var.set("内置直连：请登录游戏账号并读取当前开局")
        try:
            saved = load_credentials()
        except Exception:
            saved = {}
            self.status_var.set("无法解密已保存游戏账号，请重新输入游戏账号登录")
        self.accounts = list(saved)
        if self.alias_var.get().strip() not in saved:
            self.alias_var.set("")
        self.account_combo.configure(values=self.accounts, state="readonly" if self.accounts else "disabled")
        account = saved.get(self.alias_var.get().strip(), {})
        self._set_server(account.get('server_id', DEFAULT_SERVER) if account else
                         self._saved_native_settings.get('native_server_id', DEFAULT_SERVER),
                         account.get('login_method') if account else self._saved_native_settings.get('native_login_method'))
        self.username_var.set(account.get("username", self._saved_native_settings.get("native_username", "")))
        self.game_password_var.set(account.get("password", ""))
        self._selected_alias = self.alias_var.get().strip()
        # Freeze non-secret configuration through the UI event loop. The
        # monitor's network thread never calls Tk variable getters.
        for variable in (self.guild_id_var, self.difficulty_var, self.max_count_var, self.perfect_start_var,
                         self.third_block_type_var, self.second_block_type_var, self.reroll_until_found_var):
            variable.trace_add("write", lambda *_args: self._persist())
        for variable in (self.username_var, self.game_password_var):
            variable.trace_add("write", self._login_fields_changed)
        self.server_var.trace_add('write', self._server_changed)
        self.login_method_var.trace_add('write', self._login_method_changed)
        self._persist()

    @property
    def selected_server(self):
        return game_server(self.server_var.get())

    @property
    def selected_login_method(self):
        method = next((key for key, label in LOGIN_METHOD_LABELS.items() if label == self.login_method_var.get()), '')
        return resolve_login_method(self.selected_server.id, method)

    @property
    def login_method_options(self):
        try:
            return tuple(LOGIN_METHOD_LABELS[method] for method in available_login_methods(self.selected_server.id))
        except ValueError:
            return ()

    def _set_login_method(self, method=None):
        self._setting_login_method = True
        try:
            if method is None:
                try:
                    method = resolve_login_method(self.selected_server.id)
                except ValueError:
                    method = ''
            self._login_method = method
            self.login_method_var.set(LOGIN_METHOD_LABELS.get(method, str(method)))
            self._update_server_labels()
        finally:
            self._setting_login_method = False

    def _set_server(self, server_id, login_method=None):
        self._setting_server = True
        try:
            try:
                label = game_server(server_id).label
            except ValueError:
                label = str(server_id)
            self.server_var.set(label)
            self._server_label = label
            self._set_login_method(login_method)
        finally:
            self._setting_server = False

    def _update_server_labels(self):
        server_id = ''
        try:
            server = self.selected_server
            server_id = server.id
            channel = server.channel
            method = self.selected_login_method
            labels = credential_labels(server.id, method)
            hint = ('4399 账号密码登录已实测通过；相关协议自动确认，图形验证码需手动填写。'
                    if server.id == 'cn-4399' and method == 'password' else
                    '华为可尝试扫码导入（实验），也可从游戏登录导入；游戏登录和基础资料验证通过后才能加密保存。'
                    if server.id == 'cn-huawei' else
                    '渠道服可从游戏登录导入，也可填写 uid / access_key；导入会验证游戏资料，凭据仅在本机加密保存。'
                    if channel else 'B服使用游戏账号和密码登录；验证码由你手动完成，密码在本机加密保存。')
        except ValueError:
            channel = False
            labels = ('游戏账号：', '游戏密码：')
            hint = '请重新选择游戏服务器和登录方式。'
        self.login_id_label_var.set(labels[0])
        self.password_label_var.set(labels[1])
        self.credential_hint_var.set(hint)
        combo = getattr(self, 'login_method_combo', None)
        if combo is not None:
            combo.configure(values=self.login_method_options,
                            state='readonly' if not self._busy and len(self.login_method_options) > 1 else 'disabled')
        button = getattr(self, 'import_game_btn', None)
        if button is not None:
            button.configure(state='normal' if channel and not self._busy and self.on_import_login else 'disabled')
        qr_button = getattr(self, 'import_huawei_qr_btn', None)
        if qr_button is not None:
            if server_id == 'cn-huawei':
                qr_button.grid()
                qr_button.configure(state='normal' if not self._busy and self.on_import_login else 'disabled')
            else:
                qr_button.grid_remove()

    def import_game_login(self, method='game'):
        if self._busy or not self.can_login():
            self.status_var.set('请先停止实时识别和刷开局，再导入登录凭据')
            return
        try:
            if not self.selected_server.channel:
                self.status_var.set('B服可直接使用账号密码登录；请先选择要导入的渠道服')
                return
            if method not in ('game', QR_HUAWEI) or method == QR_HUAWEI and self.selected_server.id != 'cn-huawei':
                self.status_var.set('所选渠道不支持此导入方式')
                return
        except ValueError as exc:
            self.status_var.set(str(exc))
            return
        if self.on_import_login:
            self.on_import_login(self, method=method)

    def _server_changed(self, *_args):
        if getattr(self, '_setting_server', False):
            return
        if self._busy or not self.can_login():
            self._set_server(getattr(self, '_server_label', DEFAULT_SERVER), self._login_method)
            self.status_var.set('请先停止实时识别和刷开局，再切换服务器')
            return
        self._server_label = self.server_var.get()
        self._set_login_method()
        self.username_var.set('')
        self.game_password_var.set('')
        self._login_fields_changed()
        self._update_server_labels()
        self.status_var.set('服务器已切换，请填写该服务器的登录凭据并重新登录')
        self._persist()
        self._notify_sync_listeners()

    def _login_method_changed(self, *_args):
        if getattr(self, '_setting_login_method', False) or getattr(self, '_setting_server', False):
            return
        if self._busy or not self.can_login():
            self._set_login_method(self._login_method)
            self.status_var.set('请先停止实时识别和刷开局，再切换登录方式')
            return
        try:
            method = self.selected_login_method
        except ValueError as exc:
            self._set_login_method(self._login_method)
            self.status_var.set(str(exc))
            return
        if method == self._login_method:
            return
        self._login_method = method
        self.username_var.set('')
        self.game_password_var.set('')
        self.alias_var.set('')
        self._selected_alias = ''
        self._login_fields_changed()
        self._update_server_labels()
        self.status_var.set('登录方式已切换，请填写对应的账号密码或游戏凭据')
        self._persist()
        self._notify_sync_listeners()

    def _login_fields_changed(self, *_args):
        if self.client is not None:
            session = getattr(self.client, 'session', None)
            if session is not None:
                session.close()
            self.client = None
            self.refresh_btn.configure(state="disabled")
            self.status_var.set("游戏账号或密码已修改，请重新登录")
            self._notify_sync_listeners()

    def apply_device_settings(self, settings):
        """Restore one device's saved account and filters without logging in."""
        self._login_fields_changed()
        saved = native_opening_settings(settings)
        self._syncing_opening_settings = True
        try:
            accounts = load_credentials()
            self.accounts = list(accounts)
            alias = str(saved.get("account_alias", "")).strip()
            if alias not in accounts:
                alias = ""
            account = accounts.get(alias, {})
            self._saved_native_settings = dict(saved)
            self._settings_snapshot = dict(saved)
            self.alias_var.set(alias)
            self._selected_alias = alias
            self._set_server(account.get("server_id", saved.get("native_server_id", DEFAULT_SERVER)),
                             account.get("login_method", saved.get("native_login_method")))
            self.username_var.set(account.get("username", ""))
            self.game_password_var.set(account.get("password", ""))
            self._set_opening_filter_controls(saved)
            self.account_combo.configure(values=self.accounts, state="readonly" if self.accounts else "disabled")
            self.status_var.set("已恢复当前设备的账号配置，请登录" if alias else "当前设备尚未绑定账号，请选择本地账号")
        finally:
            self._syncing_opening_settings = False
        self._persist()
        self._notify_sync_listeners()

    def _set_opening_filter_controls(self, saved):
        for variable, key, default in (
            (self.guild_name_var, "guild_name", "美食殿堂"), (self.guild_id_var, "guild_id", ""),
            (self.difficulty_var, "difficulty", "5"), (self.max_count_var, "max_count", "100"),
            (self.third_block_type_var, "third_block_type", "事件"),
            (self.second_block_type_var, "second_block_type", "遗物"),
            (self.recovery_interval_var, "recovery_click_interval_ms", 180),
        ):
            variable.set(str(saved.get(key, default)))
        self.perfect_start_var.set(_as_bool(saved.get("perfect_start", False)))
        self.reroll_until_found_var.set(_as_bool(saved.get("native_reroll_until_found", False)))
        for area in (3, 5):
            wanted = set(self._saved_id_list(saved.get(f"area{area}_bosses", [])))
            for boss_id, variable in self.boss_option_vars[area].items():
                variable.set(boss_id in wanted)
        self._set_guild_options(self.guild_options)

    def apply_opening_filters(self, settings):
        self._syncing_opening_settings = True
        try:
            self._set_opening_filter_controls(settings)
        finally:
            self._syncing_opening_settings = False
        self._persist()

    def _build(self):
        super()._build()
        self.reroll_until_found_var = tk.BooleanVar(
            value=_as_bool(self._saved_native_settings.get('native_reroll_until_found', False)))
        self.run_btn.master.grid_configure(row=8)
        mode = ttk.Frame(self.opening_settings_frame)
        mode.grid(row=7, column=0, columnspan=4, sticky="ew", padx=4, pady=4)
        opening_options = ttk.Frame(mode)
        opening_options.pack(anchor="w")
        self.reroll_until_found_check = ttk.Checkbutton(
            opening_options, text="刷开局直到刷出开局才停止", variable=self.reroll_until_found_var)
        self.reroll_until_found_check.pack(side="left")
        self.auto_login_check = ttk.Checkbutton(
            opening_options, text="同意自动登录已配置账号", variable=self.auto_login_var,
            command=self.on_auto_login_change)
        self.auto_login_check.pack(side="left", padx=(12, 0))
        ttk.Label(mode, text="开启后不受次数上限限制，继续重刷仍在起点的不合格开局；可随时点击停止。",
                  foreground="#666666").pack(anchor="w")
        self.server_var = tk.StringVar()
        self.login_method_var = tk.StringVar()
        self.login_id_label_var = tk.StringVar(value='游戏账号：')
        self.password_label_var = tk.StringVar(value='游戏密码：')
        self.credential_hint_var = tk.StringVar()
        self._set_server(self._saved_native_settings.get('native_server_id', DEFAULT_SERVER),
                         self._saved_native_settings.get('native_login_method'))
        auth = ttk.LabelFrame(self, text="内置直连国服游戏账号", padding=10)
        auth.grid(row=0, column=0, sticky="ew", padx=10, pady=10)
        auth.columnconfigure(1, weight=1)
        for row, title, variable, masked in ((0, "游戏账号：", self.username_var, False),
                                            (1, "游戏密码：", self.game_password_var, True)):
            ttk.Label(auth, textvariable=self.password_label_var if masked else self.login_id_label_var).grid(row=row, column=0, sticky="e", padx=4, pady=4)
            ttk.Entry(auth, textvariable=variable, show="*" if masked else "", width=38).grid(row=row, column=1, sticky="ew", padx=4)
        self.login_btn = ttk.Button(auth, text="登录游戏并读取开局", command=self.login)
        self.login_btn.grid(row=0, column=2, padx=6)
        self.refresh_btn = ttk.Button(auth, text="读取当前开局", command=self.refresh_accounts, state="disabled")
        self.refresh_btn.grid(row=1, column=2, padx=6)
        ttk.Label(auth, text="当前账号：").grid(row=2, column=0, sticky="e", padx=4, pady=4)
        self.account_combo = ttk.Combobox(auth, textvariable=self.alias_var, state="disabled", width=30,
                                        postcommand=self.reload_local_accounts)
        self.account_combo.grid(row=2, column=1, sticky="w", padx=4)
        self.account_combo.bind("<<ComboboxSelected>>", self._account_selected)
        account_actions = ttk.Frame(auth)
        account_actions.grid(row=2, column=2, padx=6)
        self.add_account_btn = ttk.Button(account_actions, text="新增账号", command=self.add_local_account)
        self.add_account_btn.pack(side="left")
        ttk.Label(auth, text='游戏服务器：').grid(row=3, column=0, sticky='e', padx=4, pady=4)
        self.server_combo = ttk.Combobox(auth, textvariable=self.server_var, values=SERVER_LABELS, state='readonly')
        self.server_combo.grid(row=3, column=1, sticky='ew', padx=4)
        self.import_game_btn = ttk.Button(auth, text='从游戏登录导入', command=self.import_game_login)
        self.import_game_btn.grid(row=3, column=2, padx=6)
        ttk.Label(auth, text='登录方式：').grid(row=4, column=0, sticky='e', padx=4, pady=4)
        self.login_method_combo = ttk.Combobox(auth, textvariable=self.login_method_var,
                                             values=self.login_method_options, state='readonly')
        self.login_method_combo.grid(row=4, column=1, sticky='ew', padx=4)
        self.import_huawei_qr_btn = ttk.Button(auth, text='华为扫码导入（实验）',
            command=lambda: self.import_game_login(method=QR_HUAWEI))
        self.import_huawei_qr_btn.grid(row=4, column=2, padx=6)
        ttk.Label(auth, textvariable=self.credential_hint_var,
                  foreground="#555555").grid(row=5, column=0, columnspan=3, sticky="w", pady=6)
        ttk.Label(auth, text="刷取后重启当前模拟器里的游戏完成会话交接，再由证书代理读取接口。",
                  foreground="#555555").grid(row=6, column=0, columnspan=3, sticky="w")

    def sync_recovery_interval(self, interval_ms):
        """同步第 28 页的编辑，不连带保存登录表单中的其它草稿。"""
        self._native_snapshot = dict(self._native_snapshot, recovery_click_interval_ms=interval_ms)

    def _persist(self):
        if not getattr(self, "_boss_widgets_ready", False) or getattr(self, "_syncing_opening_settings", False):
            return
        payload = dict(self._saved_native_settings)
        payload.update(backend="native", account_alias=self.alias_var.get().strip(),
                       native_account_alias=self.alias_var.get().strip(),
                       native_username=self.username_var.get().strip(), guild_name=self.guild_name_var.get(),
                       guild_id=self.guild_id_var.get(), difficulty=self.difficulty_var.get(),
                       max_count=self.max_count_var.get(), perfect_start=bool(self.perfect_start_var.get()),
                       native_reroll_until_found=bool(self.reroll_until_found_var.get()),
                       third_block_type=self.third_block_type_var.get(), second_block_type=self.second_block_type_var.get(),
                       recovery_click_interval_ms=self._recovery_interval_ms(),
                       area3_bosses=self._selected_boss_ids(3), area5_bosses=self._selected_boss_ids(5))
        try:
            payload['native_server_id'] = self.selected_server.id
            payload['native_login_method'] = self.selected_login_method
        except ValueError:
            payload['native_server_id'] = self.server_var.get()
        self._native_snapshot = payload
        if self.on_settings_change:
            self.on_settings_change(payload)

    def _write_log(self, value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        if self.logger:
            self.logger("内置刷开局：" + text.replace("\n", " "))

    def _operation_error(self, exc):
        self._last_login_error = str(exc)
        self._set_busy(False, "直连操作失败")
        self._write_log(str(exc))
        if getattr(self, "_automatic_login", False):
            self._automatic_login = False
            self.status_var.set("自动登录失败：" + str(exc))
            return
        messagebox.showerror("直连开局失败", str(exc), parent=self.winfo_toplevel())

    def _require_client(self):
        if self.client is None or not self.client.logged_in:
            raise NativeGameError("请先在第23页登录游戏账号")
        return self.client

    def _account_selected(self, _event=None):
        if self._busy or not self.can_login():
            self.alias_var.set(getattr(self, '_selected_alias', ''))
            self.status_var.set('请先停止实时识别和刷开局，再切换账号')
            return
        alias = self.alias_var.get().strip()
        if self.client is not None and self.client.alias == alias:
            return
        try:
            account = load_credentials().get(alias, {})
            self._set_server(account.get('server_id', DEFAULT_SERVER), account.get('login_method'))
            self.username_var.set(account.get("username", ""))
            self.game_password_var.set(account.get("password", ""))
            self.client = None
            self._selected_alias = alias
            self.status_var.set("已选择本地账号，请登录并读取开局")
            self._persist()
            self._notify_sync_listeners()
        except Exception as exc:
            self._operation_error(exc)

    def reload_local_accounts(self):
        """Refresh other windows' saved accounts without logging into the game."""
        if self._busy:
            return
        try:
            self.accounts = list(load_credentials())
            self.account_combo.configure(values=self.accounts, state="readonly" if self.accounts else "disabled")
            self._notify_sync_listeners()
        except Exception as exc:
            self.status_var.set(f"读取本地账号失败：{exc}")

    def save_new_local_account(self, alias, username, password, server_id=None, login_method=None):
        if self._busy or not self.can_login():
            raise NativeGameError("请先停止实时识别和刷开局，再新增并切换账号")
        alias = str(alias).strip() or str(username).strip()
        server = game_server(server_id) if server_id is not None else self.selected_server
        method = (self.selected_login_method if login_method is None and server == self.selected_server
                  else resolve_login_method(server.id, login_method))
        save_credentials(alias, username, password, allow_replace=False, server_id=server.id, login_method=method)
        self.accounts = list(load_credentials())
        self.alias_var.set(alias)
        self.account_combo.configure(values=self.accounts, state="readonly")
        self._account_selected()
        self.status_var.set("账号已加密保存到本地；以后选择该账号即可带入密码，请点击登录")

    def add_local_account(self):
        if self._busy or not self.can_login():
            self.status_var.set("请先停止实时识别和刷开局，再新增并切换账号")
            return
        from local_account_dialog import LocalAccountDialog
        try:
            server_id, method = self.selected_server.id, self.selected_login_method
        except ValueError:
            server_id, method = DEFAULT_SERVER, None
        return LocalAccountDialog(self, on_save=self.save_new_local_account, server_id=server_id, login_method=method)

    def login(self):
        if self._busy or (not self.can_login() and not getattr(self, "_automatic_login", False)):
            self.status_var.set("请先停止实时识别和刷开局，再登录游戏账号")
            return
        self._last_login_error = ""
        try:
            server = self.selected_server
            method = self.selected_login_method
            username, password = normalize_credentials(server.id, self.username_var.get(), self.game_password_var.get(),
                                                        login_method=method)
            alias = self.alias_var.get().strip() or username
            old = load_credentials().get(alias)
            if old and (old.get("username") != username or old.get('server_id', DEFAULT_SERVER) != server.id or
                        resolve_login_method(old.get('server_id', DEFAULT_SERVER), old.get('login_method')) != method):
                self.status_var.set("当前名称属于另一个游戏账号，请使用『新增账号』保存新账号")
                return
            automatic = bool(getattr(self, '_automatic_login', False))
            remember = server.id == DEFAULT_SERVER and method == 'password' and bool(self.auto_login_var.get())
            reuse = remember and automatic and getattr(self, '_automatic_login_action', '') == 'start'
            revision = credential_revision(old)
            if automatic and (not old or old.get('password') != password):
                raise ValueError('本地账号已修改，请重新选择账号后再启动')
        except Exception as exc:
            self._operation_error(exc)
            return
        device = self.device_provider()
        reserve = getattr(self, "reserve_device", None)
        if reserve is not None:
            try:
                reserve(device[1])
            except Exception as exc:
                self._operation_error(exc)
                return
        self._login_fields_changed()
        self._login_cancel.clear()
        ticket_store = self.ticket_store
        ticket_account = dict(username=username, server_id=server.id, login_method=method)
        def update_tickets(count):
            try:
                ticket_store.save(ticket_account, count)
                message = f'当前黎明界票数：{count} 张'
            except (OSError, ValueError) as exc:
                message = '当前黎明界票数保存失败：' + str(exc)
            self.after(0, self._write_log, message)
        def work():
            profile = device_profile(*device, server_id=server.id, stop_event=self._login_cancel,
                                     progress=lambda text: self.after(0, self._write_log, text))
            if server.channel:
                assistant = ChannelGameLoginAssistant(device[0], device[1], server.id, self._login_cancel,
                    report=lambda text: self.after(0, self._write_log, text))
                if not assistant.cold_stop():
                    raise NativeGameError('登录已取消')
            session = NativeGameSession(profile, captcha_solver=lambda challenge:
                                        solve_in_browser(challenge, self._login_cancel), stop_event=self._login_cancel,
                                        login_progress=lambda _stage, _status, text: self.after(0, self._write_log, text),
                                        on_ticket_update=update_tickets)
            channel_auth = credentials = None
            try:
                auth = load_login_authorization(alias, username, password, profile) if reuse else None
                if auth is not None:
                    session.login(username, password, authorization=auth,
                                  on_invalid=lambda: forget_login_authorization(alias, expected=auth))
                elif server.id == 'cn-4399' and method == 'password':
                    channel_auth = M4399PasswordLogin(profile, stop_event=self._login_cancel,
                        image_captcha_solver=self._image_captcha.request,
                        progress=lambda _stage, _status, text: self.after(0, self._write_log, text))
                    credentials = channel_auth.login(username, password)
                    session.login(credentials['uid'], credentials['access_key'])
                else:
                    session.login(username, password)
                client = NativeOpeningClient(session, alias)
                current = client.current_opening()
                if self._login_cancel.is_set():
                    raise NativeGameError('登录已取消')
                options = {}
                if server.id == DEFAULT_SERVER:
                    options['expected_revision'] = revision
                    if remember:
                        options['authorization'] = session.login_authorization()
                save_credentials(alias, username, password, server_id=server.id, login_method=method,
                                 require_same_identity=True, **options)
                return client, current
            except Exception:
                session.close()
                raise
            finally:
                if credentials is not None:
                    credentials.clear()
                if channel_auth is not None:
                    channel_auth.close()
        def done(value):
            client, current = value
            if self._login_cancel.is_set():
                client.session.close()
                self._automatic_login = False
                self._set_busy(False, "登录已取消")
                return
            try:
                unchanged = (self.selected_server.id == server.id and
                    self.selected_login_method == method and
                    normalize_credentials(server.id, self.username_var.get(), self.game_password_var.get(),
                                          login_method=method) == (username, password) and
                    (self.alias_var.get().strip() or self.username_var.get().strip()) == alias and
                    self.device_provider()[1] == device[1])
            except ValueError:
                unchanged = False
            if not unchanged:
                client.session.close()
                self._set_busy(False, '登录期间账号、服务器或模拟器已变化，请重新登录')
                return
            self.client = client
            self.alias_var.set(alias)
            self._selected_alias = alias
            self.accounts = list(load_credentials())
            self.account_combo.configure(values=self.accounts, state="readonly")
            self._set_busy(False)
            self._persist()
            self._show_current(current)
            self._notify_sync_listeners()
        self._worker(work, done, status=(f'正在登录{server.label}并读取当前开局…' if server.channel else
                     "正在直连游戏服务器登录；如出现浏览器验证，请手动完成…"))

    def _show_current(self, current):
        top, resume = current["top"], current.get("resume") or {}
        enter_id = current_opening_id(top)
        if not enter_id:
            status = "游戏登录成功，服务端当前无开局，可开始直连刷取"
        else:
            status = (f"已读取服务端开局：Enter ID={enter_id}，公会={top.get('guild_id')}，"
                      f"难度={top.get('difficulty')}，当前位置={resume.get('block_id') or '尚未推进'}，"
                      f"地图节点={len(resume.get('map_list') or [])}")
        self.status_var.set(status)
        self._write_log(status)

    def refresh_accounts(self):
        if not self.can_login():
            self.status_var.set("请先停止实时识别和刷开局，再读取当前开局")
            return
        try:
            client = self._require_client()
        except Exception as exc:
            self._operation_error(exc)
            return
        self._worker(client.current_opening, self._show_current, status="正在直连读取服务端当前开局…")



    def run_configured_reroll(self, progress=None, *, account_alias=None, on_submitted=None, stop_event=None):
        client = self._require_client()
        if account_alias != client.alias:
            raise NativeGameError("账号选择已变化，未提交刷取")
        settings = dict(self._native_snapshot)
        return client.reroll(OpeningConfig.from_settings(settings), stop_event=stop_event,
                             progress=progress, on_submitted=on_submitted, reserved_tickets=self.reserved_tickets,
                             until_found=lambda: bool(self._native_snapshot.get('native_reroll_until_found', False)))

    def run_start(self):
        self._persist()
        if self._busy:
            return
        self.on_run()

    def _set_busy(self, value, text=""):
        super()._set_busy(value, text)
        self.refresh_btn.configure(state="normal" if not value and self.client and self.client.logged_in else "disabled")
        self.add_account_btn.configure(state="disabled" if value else "normal")
        self.server_combo.configure(state='disabled' if value else 'readonly')
        self._update_server_labels()
        self.account_combo.configure(state="readonly" if self.accounts and not value else "disabled")

    def view_results(self):
        if self.client is None or self.client.last_result is None:
            self.status_var.set("本次运行尚无直连开局结果")
            return
        self._write_log(self.client.last_result["log"])

    def destroy(self):
        self._login_cancel.set()
        client = getattr(self, "client", None)
        session = getattr(client, "session", None)
        if session is not None:
            session.close()
        prompt = getattr(self, '_image_captcha', None)
        if prompt is not None:
            prompt.close()
        super().destroy()
