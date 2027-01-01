"""Page 25: all-server login research and one-shot verification in one place."""
from __future__ import annotations

import queue
import io
import threading
import time
import tkinter as tk
import webbrowser
from functools import partial
from tkinter import ttk
from PIL import Image, ImageTk

from game_servers import GAME_SERVERS, game_server
from native_game_session import NativeGameError
from server_login_test import (CHANNEL_FINDINGS, DATA_LABELS, METHOD_LABELS, RESEARCH_DATE,
                               STAGE_LABELS, STATUS_LABELS, PASSWORD_4399, QR_HUAWEI, available_methods, stage_labels,
                               normalize_test_input, run_login_test)


class ServerLoginTestPage(ttk.Frame):
    def __init__(self, master, *, device_provider, serial_var, acquire, release,
                 prepare_proxy, stop_proxy, runner=run_login_test):
        super().__init__(master, padding=10)
        self.device_provider, self.acquire, self.release = device_provider, acquire, release
        self.prepare_proxy, self.stop_proxy, self.runner = prepare_proxy, stop_proxy, runner
        self.events = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker = None
        self.busy = self.closed = False
        self.results = {}
        self.selected_id = GAME_SERVERS[0].id
        self.active_id = None
        self.method_var = tk.StringVar(master=self)
        self.username_var = tk.StringVar(master=self)
        self.password_var = tk.StringVar(master=self)
        self._captcha_request = self._captcha_window = self._captcha_photo = None
        self._qr_window = self._qr_photo = self._qr_timer = None
        self.status_var = tk.StringVar(master=self, value='尚无实测结果。请选择服务器和登录方式。')
        self.hint_var = tk.StringVar(master=self)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(4, weight=1)

        header = ttk.Frame(self)
        header.grid(row=0, column=0, sticky='ew')
        ttk.Label(header, text='服务器登录测试', font=('', 13, 'bold')).pack(side='left')
        ttk.Label(header, text='    当前设备：').pack(side='left')
        ttk.Label(header, textvariable=serial_var).pack(side='left')
        ttk.Label(self, text='选择第8页的模拟器，并安装对应客户端。只有游戏登录和基础资料读取都通过，才算验证成功。',
                  wraplength=900).grid(row=1, column=0, sticky='w', pady=(5, 8))

        overview = ttk.Frame(self)
        overview.grid(row=2, column=0, sticky='ew')
        overview.columnconfigure(0, weight=1)
        self.server_tree = ttk.Treeview(overview, columns=('server', 'password', 'method', 'result'),
                                       show='headings', selectmode='browse', height=9)
        for key, title, width in (('server', '服务器', 155), ('password', '助手内密码直登', 145),
                                  ('method', '本页可用的测试方式', 300), ('result', '最近一次测试', 150)):
            self.server_tree.heading(key, text=title)
            self.server_tree.column(key, width=width, minwidth=90)
        self.server_tree.grid(row=0, column=0, sticky='ew')
        scroll = ttk.Scrollbar(overview, orient='horizontal', command=self.server_tree.xview)
        scroll.grid(row=1, column=0, sticky='ew')
        self.server_tree.configure(xscrollcommand=scroll.set)
        for server in GAME_SERVERS:
            self.server_tree.insert('', 'end', iid=server.id, values=(server.label, CHANNEL_FINDINGS[server.id][0],
                ' / '.join(METHOD_LABELS[method] for method in available_methods(server.id)), '未测试'))
        self.server_tree.bind('<<TreeviewSelect>>', self._select_server)

        auth = ttk.LabelFrame(self, text='测试所选服务器', padding=8)
        auth.grid(row=3, column=0, sticky='ew', pady=8)
        auth.columnconfigure(1, weight=1)
        auth.columnconfigure(3, weight=1)
        ttk.Label(auth, text='登录方式：').grid(row=0, column=0, sticky='e')
        self.method_combo = ttk.Combobox(auth, textvariable=self.method_var, state='readonly', width=24)
        self.method_combo.grid(row=0, column=1, sticky='ew', padx=4, pady=4)
        self.method_combo.bind('<<ComboboxSelected>>', self._change_method)
        self.start_button = ttk.Button(auth, text='登录并读取基础资料', command=self.start)
        self.start_button.grid(row=0, column=2, padx=8)
        self.cancel_button = ttk.Button(auth, text='取消测试', command=self.cancel, state='disabled')
        self.cancel_button.grid(row=0, column=3, sticky='w', padx=4)
        self.username_label = ttk.Label(auth, text='游戏账号：')
        self.username_label.grid(row=1, column=0, sticky='e')
        self.username_entry = ttk.Entry(auth, textvariable=self.username_var, width=24)
        self.username_entry.grid(row=1, column=1, sticky='ew', padx=4)
        self.password_label = ttk.Label(auth, text='游戏密码：')
        self.password_label.grid(row=1, column=2, sticky='e')
        self.password_entry = ttk.Entry(auth, textvariable=self.password_var, show='*', width=24)
        self.password_entry.grid(row=1, column=3, sticky='ew', padx=4)
        self.hint_label = ttk.Label(auth, textvariable=self.hint_var, wraplength=880, foreground='#555555')
        self.hint_label.grid(row=2, column=0, columnspan=4, sticky='w', pady=(6, 2))
        self.agreement_frame = ttk.Frame(auth)
        self.agreement_frame.grid(row=3, column=0, columnspan=4, sticky='w')
        ttk.Label(self.agreement_frame, text='登录时自动同意 4399 相关协议。').pack(side='left')
        ttk.Button(self.agreement_frame, text='查看协议', command=self._open_agreements).pack(side='left', padx=6)

        detail = ttk.Frame(self)
        detail.grid(row=4, column=0, sticky='nsew')
        detail.columnconfigure(0, weight=1)
        detail.rowconfigure(1, weight=1)
        ttk.Label(detail, textvariable=self.status_var, wraplength=900, foreground='#305080').grid(
            row=0, column=0, columnspan=2, sticky='w', pady=(0, 5))
        self.detail_text = tk.Text(detail, wrap='word', height=12, state='disabled', padx=8, pady=6)
        self.detail_text.grid(row=1, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(detail, command=self.detail_text.yview)
        scrollbar.grid(row=1, column=1, sticky='ns')
        self.detail_text.configure(yscrollcommand=scrollbar.set)
        self.clear_button = ttk.Button(detail, text='清空测试结果及输入', command=self.clear)
        self.clear_button.grid(row=2, column=0, sticky='e', pady=(5, 0))
        self.server_tree.selection_set(self.selected_id)
        self._configure_server()
        self._poll_timer = self.after(100, self._poll)
        self.bind('<Configure>', self._resize, add='+')

    @property
    def method(self):
        return next(key for key, label in METHOD_LABELS.items() if label == self.method_var.get())

    def _resize(self, event):
        if event.widget is self:
            self.hint_label.configure(wraplength=max(280, event.width - 60))

    def _select_server(self, _event=None):
        selection = self.server_tree.selection()
        if not selection or selection[0] == self.selected_id:
            return
        if self.busy:
            self.server_tree.selection_set(self.selected_id)
            return
        self.selected_id = selection[0]
        self._configure_server()

    def _configure_server(self):
        self.username_var.set('')
        self.password_var.set('')
        methods = available_methods(self.selected_id)
        self.method_combo.configure(values=[METHOD_LABELS[method] for method in methods])
        # Channel users need no raw token when using the installed game.
        self.method_var.set(METHOD_LABELS[QR_HUAWEI if self.selected_id == 'cn-huawei' else
                                         'game' if game_server(self.selected_id).channel else 'password'])
        self._change_method()
        self.status_var.set(self.results.get(self.selected_id, {}).get('message', '此服务器尚未测试。'))
        self._render_detail()

    def _change_method(self, _event=None):
        self.username_var.set('')
        self.password_var.set('')
        method = self.method
        channel = game_server(self.selected_id).channel
        experimental = method == PASSWORD_4399
        self.username_label.configure(text='4399 账号：' if experimental else '游戏 uid：' if channel else '游戏账号：')
        self.password_label.configure(text='4399 密码：' if experimental else 'access_key：' if channel else '游戏密码：')
        if experimental:
            self.agreement_frame.grid()
        else:
            self.agreement_frame.grid_remove()
        for entry in (self.username_entry, self.password_entry):
            entry.configure(state='disabled' if method in ('game', QR_HUAWEI) or self.busy else 'normal')
        self.start_button.configure(text='显示二维码并验证' if method == QR_HUAWEI else
                                    '重启游戏、登录并验证' if method == 'game' else '登录并读取基础资料')
        self.hint_var.set(
            '会关闭所选华为游戏并显示官方登录二维码。用已登录华为帐号的手机扫码，在手机上确认后继续验证游戏资料。二维码约 3 分钟有效；本次不保存帐号或令牌，不使用证书代理。完整流程待真实帐号实测。'
            if method == QR_HUAWEI else
            '账号密码直登已于 2026-10-19 由用户实测通过（客户端 11.7.2）。会关闭所选游戏，以全新会话验证密码登录和游戏资料；不启用证书代理、不保存密码。图形验证码需手动填写，其他安全验证会停止并说明。'
            if experimental else
            '点击开始会重启所选游戏，并按渠道获取登录凭据；必要时临时启用证书代理。请在模拟器中登录并完成验证；取得凭据后关闭游戏、恢复代理，再独立验证游戏资料。本页不保存账号，第23页可导入并加密保存。'
            if method == 'game' else
            '填写游戏 uid / access_key（不是平台账号密码）。此方式验证凭据可用性，不能核实其渠道来源；不保存账号。'
            if channel else
            '账号密码只用于本次验证，不保存账号；需要验证码时会打开浏览器。')

    def _open_agreements(self):
        # Same public protocol links displayed by the official password form.
        win = tk.Toplevel(self)
        win.title('4399 登录协议')
        win.transient(self.winfo_toplevel())
        body = ttk.Frame(win, padding=16)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='以下为 4399 官方登录页面列出的相关协议，登录时自动确认，无需手动勾选。', wraplength=440).pack(pady=(0, 8))
        for name, url in (
            ('用户协议', 'https://ptlogin.4399.com/resource/protocol.html?type=1&aids=1,3,6,7'),
            ('隐私政策', 'https://ptlogin.4399.com/resource/protocol.html?type=2&aids=2,10'),
            ('SDK 隐私协议', 'https://ptlogin.4399.com/resource/protocol.html?type=2&aids=44,10'),
            ('个人信息收集清单', 'https://ptlogin.4399.com/resource/protocol.html?type=2&aids=43'),
            ('游拍隐私政策', 'https://m.4399youpai.com/privacy.html')):
            ttk.Button(body, text=name, command=lambda link=url: webbrowser.open(link)).pack(fill='x', pady=3)
        ttk.Button(body, text='关闭', command=win.destroy).pack(pady=(8, 0))

    def _set_busy(self, value):
        self.busy = value
        self.method_combo.configure(state='disabled' if value else 'readonly')
        self.start_button.configure(state='disabled' if value else 'normal')
        self.clear_button.configure(state='disabled' if value else 'normal')
        self.cancel_button.configure(state='normal' if value else 'disabled')
        for entry in (self.username_entry, self.password_entry):
            entry.configure(state='disabled' if value or self.method in ('game', QR_HUAWEI) else 'normal')

    def start(self):
        if self.busy or self.closed:
            return
        server_id, method = self.selected_id, self.method
        username, password = self.username_var.get(), self.password_var.get()
        try:
            if method not in ('game', QR_HUAWEI):
                username, password = normalize_test_input(server_id, method, username, password)
            adb, serial = self.device_provider()
            if not serial:
                raise ValueError('请先在第8页选择模拟器')
            self.acquire(server_id)
        except (ValueError, RuntimeError) as exc:
            self.status_var.set(str(exc))
            return
        self.cancel_event.clear()
        self.active_id = server_id
        self.results[server_id] = dict(method=method, stages={}, data={}, message='正在测试…')
        self.username_var.set('')
        self.password_var.set('')
        self._set_busy(True)
        self.server_tree.set(server_id, 'result', '测试中')
        self.status_var.set('正在测试… 登录可能使同账号的其他游戏会话失效。')
        self._render_detail()

        events, cancel_event = self.events, self.cancel_event
        runner, prepare_proxy, stop_proxy = self.runner, self.prepare_proxy, self.stop_proxy
        captcha_solver = partial(self._ask_image_captcha, events, server_id, cancel_event)

        def work():
            try:
                result = runner(server_id=server_id, method=method, adb=adb, serial=serial,
                    username=username, password=password, cancel=cancel_event,
                    prepare_proxy=prepare_proxy, stop_proxy=stop_proxy,
                    image_captcha_solver=captcha_solver,
                    qr_presenter=lambda image, deadline: events.put(('qr', server_id, (image, deadline))),
                    report=lambda event: events.put(('stage', server_id, event)))
            except Exception:
                result = dict(server_id=server_id, method=method, success=False, stages={}, data={},
                              message='测试发生异常，已停止；未取得有效验证结果')
            events.put(('done', server_id, result))

        self.worker = threading.Thread(target=work, daemon=True, name='server-login-test')
        try:
            self.worker.start()
        except Exception:
            self._set_busy(False)
            self.active_id = None
            self.release()
            self.server_tree.set(server_id, 'result', '启动失败')
            self.status_var.set('测试线程启动失败，请重试')

    def cancel(self):
        if self.busy:
            self.cancel_event.set()
            self._dismiss_captcha()
            self._dismiss_qr()
            self.cancel_button.configure(state='disabled')
            self.status_var.set('正在取消；等待当前请求结束并恢复代理后才能开始下一次测试。')

    def _poll(self):
        if self.closed:
            return
        try:
            while True:
                kind, server_id, event = self.events.get_nowait()
                if server_id != self.active_id:
                    continue
                if kind == 'qr':
                    if not self.cancel_event.is_set() and event[0] is not None:
                        self._show_qr(*event)
                    else:
                        self._dismiss_qr()
                    continue
                if kind == 'captcha':
                    if self.cancel_event.is_set():
                        event['done'].set()
                    else:
                        self._show_captcha(event)
                    continue
                if kind == 'stage':
                    if self.cancel_event.is_set():
                        continue
                    self.results[server_id]['stages'][event['stage']] = event
                    self.status_var.set(event['message'])
                else:
                    # Completion was queued just before thread exit. Hold the
                    # device reservation until that thread really has exited.
                    if self.worker and self.worker.is_alive():
                        self.events.put((kind, server_id, event))
                        break
                    if self.cancel_event.is_set():
                        event.update(success=False, cancelled=True, data={}, message='测试已取消；结果未确认')
                    self.results[server_id] = event
                    self._dismiss_captcha()
                    self._dismiss_qr()
                    self._set_busy(False)
                    self.active_id = None
                    self.release()
                    self.server_tree.set(server_id, 'result', '通过（已读资料）' if event.get('success') else
                                         '已取消' if event.get('cancelled') else '失败 / 未确认')
                    self.status_var.set(event['message'])
                self._render_detail()
        except queue.Empty:
            pass
        self._poll_timer = self.after(100, self._poll)

    def _render_detail(self):
        server = game_server(self.selected_id)
        finding, explanation, links = CHANNEL_FINDINGS[server.id]
        result = self.results.get(server.id, {})
        lines = [server.label + '  ·  ' + server.package,
                 f'密码直登：{finding}（资料核对日期：{RESEARCH_DATE}）', explanation, '',
                 '本页仅登录并读取资料。登录可能使同账号的其他会话失效。',
                 '结果不保存到磁盘；缺失字段显示“未返回”。']
        if result:
            lines += ['', '最近测试方式：' + METHOD_LABELS[result['method']],
                      '测试时间：' + result.get('tested_at', '正在执行')]
            for key, label in stage_labels(result['method']).items():
                stage = result.get('stages', {}).get(key, {})
                lines.append(f"{label}：{STATUS_LABELS.get(stage.get('status'), '未执行')} — {stage.get('message', '未执行')}")
            if result.get('success'):
                lines += ['', '游戏服务器返回的基础资料：']
                for key, label in DATA_LABELS.items():
                    value = result['data'].get(key)
                    lines.append(f"{label}：{'未返回' if value is None or value == '' else value}")
        else:
            lines += ['', '尚未使用真实账号测试。资料中的平台能力不代表公主连结已登录。']
        self.detail_text.configure(state='normal')
        self.detail_text.delete('1.0', 'end')
        for tag in self.detail_text.tag_names():
            if tag.startswith('source_'):
                self.detail_text.tag_delete(tag)
        self.detail_text.insert('end', '\n'.join(lines) + '\n\n资料来源（点击打开）：\n')
        for index, link in enumerate(links):
            tag = 'source_' + str(index)
            self.detail_text.insert('end', link + '\n', tag)
            self.detail_text.tag_configure(tag, foreground='#1a5fb4', underline=True)
            self.detail_text.tag_bind(tag, '<Button-1>', lambda _e, url=link: webbrowser.open(url))
        self.detail_text.configure(state='disabled')

    def clear(self):
        if self.busy:
            return
        self.results.clear()
        self.username_var.set('')
        self.password_var.set('')
        for server in GAME_SERVERS:
            self.server_tree.set(server.id, 'result', '未测试')
        self.status_var.set('测试结果及输入已清空。')
        self._render_detail()

    def close(self):
        self.cancel_event.set()
        self._dismiss_captcha()
        self._dismiss_qr()
        self.closed = True
        self.username_var.set('')
        self.password_var.set('')
        self.after_cancel(self._poll_timer)

    def _show_qr(self, png, deadline):
        self._dismiss_qr()
        try:
            with Image.open(io.BytesIO(png)) as image:
                if image.width > 1024 or image.height > 1024:
                    raise ValueError('QR image too large')
                self._qr_photo = ImageTk.PhotoImage(image.copy(), master=self)
            win = self._qr_window = tk.Toplevel(self)
            win.title('华为扫码登录（实验）')
            win.transient(self.winfo_toplevel())
            body = ttk.Frame(win, padding=16)
            body.pack(fill='both', expand=True)
            ttk.Label(body, text='请使用已登录华为帐号的手机扫一扫，并在手机上确认登录。', wraplength=380).pack(pady=(0, 8))
            ttk.Label(body, image=self._qr_photo).pack()
            status = ttk.Label(body)
            status.pack(pady=8)
            ttk.Button(body, text='取消测试', command=self.cancel).pack()
            win.protocol('WM_DELETE_WINDOW', self.cancel)

            def countdown():
                self._qr_timer = None
                if self._qr_window is None:
                    return
                seconds = max(0, int(deadline - time.monotonic()))
                if not seconds:
                    # The worker records expiration as a failed platform step.
                    self._dismiss_qr()
                    return
                status.configure(text=f'二维码剩余 {seconds} 秒；确认后自动继续验证')
                self._qr_timer = self.after(500, countdown)
            countdown()
        except Exception:
            self.cancel()
            self.status_var.set('二维码显示失败，请重新开始测试')

    def _dismiss_qr(self):
        if self._qr_timer is not None:
            self.after_cancel(self._qr_timer)
            self._qr_timer = None
        if self._qr_window is not None:
            self._qr_window.destroy()
            self._qr_window = None
        self._qr_photo = None

    @staticmethod
    def _ask_image_captcha(events, server_id, cancel_event, image):
        # Worker communicates only through the queue; all Tk access stays in _poll.
        challenge = dict(image=image, answer=None, done=threading.Event())
        events.put(('captcha', server_id, challenge))
        deadline = time.monotonic() + 180
        try:
            while not challenge['done'].wait(0.2):
                if cancel_event.is_set() or time.monotonic() >= deadline:
                    raise NativeGameError('4399 图形验证码已取消或超时')
            return challenge['answer']
        finally:
            challenge['image'] = b''

    def _show_captcha(self, challenge):
        self._dismiss_captcha()
        self._captcha_request = challenge
        try:
            with Image.open(io.BytesIO(challenge['image'])) as image:
                if image.width > 4096 or image.height > 4096:
                    raise ValueError('Image too large')
                image.thumbnail((420, 180))
                self._captcha_photo = ImageTk.PhotoImage(image.copy(), master=self)
            win = self._captcha_window = tk.Toplevel(self)
            win.title('4399 图形验证码')
            win.transient(self.winfo_toplevel())
            body = ttk.Frame(win, padding=18)
            body.pack(fill='both', expand=True)
            ttk.Label(body, text='请手动填写 4399 官方返回的验证码').pack(pady=(0, 10))
            ttk.Label(body, image=self._captcha_photo).pack()
            entry = ttk.Entry(body, width=28)
            entry.pack(pady=10)
            ttk.Button(body, text='提交验证码', command=lambda: self._dismiss_captcha(entry.get())).pack()
            entry.bind('<Return>', lambda _e: self._dismiss_captcha(entry.get()))
            win.protocol('WM_DELETE_WINDOW', self.cancel)
            win.grab_set()
            entry.focus_set()
        except Exception:
            self._dismiss_captcha()

    def _dismiss_captcha(self, answer=None):
        if self._captcha_request is not None:
            self._captcha_request['answer'] = answer
            self._captcha_request['done'].set()
            self._captcha_request = None
        if self._captcha_window is not None:
            self._captcha_window.destroy()
            self._captcha_window = None
        self._captcha_photo = None
