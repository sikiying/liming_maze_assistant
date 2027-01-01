"""Local login-import dialog; all Tk access stays on the UI thread."""
from __future__ import annotations

import queue
import io
import threading
import time
import tkinter as tk
from tkinter import ttk
from PIL import Image, ImageTk

from game_servers import game_server, require_installed_client
from game_login_import import (begin_login_import, end_login_import, read_login_import,
                               require_single_game_client, require_foreground_client)
from native_credentials import load_credentials, save_credentials
from native_game_session import NativeGameError
from native_huawei_login import METHOD as QR_HUAWEI
from labyrinth_certificate import AdbTransportError
from native_channel_game_login import ChannelGameLoginAssistant


def collect_game_login(*, adb, serial, server_id, prepare_proxy, stop_proxy, cancel, report,
                       expected_platform_account='', guard=None):
    """User explicitly requested a restart; only the selected client is touched."""
    server = game_server(server_id)
    request = progress = None
    proxy_started = False
    assistant = ChannelGameLoginAssistant(adb, serial, server.id, cancel, report=report,
        expected_account=expected_platform_account, guard=guard)
    try:
        require_installed_client(adb, serial, server)
        require_single_game_client(adb, serial, server)
        if cancel.is_set():
            return None
        report('正在准备证书代理；登录凭据在本机加密临时传递，结束后清理…')
        proxy_started = True
        progress = prepare_proxy(serial)
        if cancel.is_set():
            return None
        # Arm after force-stop so an in-flight request from before restart is
        # never imported into the new scope.
        if not assistant.cold_stop():
            return None
        if cancel.wait(0.5):
            return None
        request = begin_login_import(progress, server.id, serial)
        if not assistant.launch():
            return None
        report(f'请在{server.label}中正常登录并完成验证，保持游戏在前台；等待登录请求（最多5分钟）…')
        previous_message = ''
        while not cancel.wait(0.5):
            if time.time() >= request['expires_at']:
                raise ValueError('5分钟内未收到有效登录请求；请确认渠道、证书信任和游戏登录状态后重试')
            result = read_login_import(progress, request)
            if not result:
                assistant.poll()
                continue
            if result.get('status') == 'success':
                require_single_game_client(adb, serial, server)
                require_foreground_client(adb, serial, server)
                return None if cancel.is_set() else result
            message = result.get('message', '')
            if message and message != previous_message:
                report(message)
                previous_message = message
        return None
    finally:
        try:
            if request is not None:
                end_login_import(progress, request)
        finally:
            if proxy_started:
                stop_proxy()


class NativeLoginImportDialog(tk.Toplevel):
    def __init__(self, parent, *, adb, serial, server_id, prepare_proxy, stop_proxy, on_closed, on_saved,
                 method='game', expected_platform_account=''):
        server = game_server(server_id)
        if (not server.channel or method not in ('game', QR_HUAWEI)
                or method == QR_HUAWEI and server.id != 'cn-huawei'):
            raise ValueError('所选渠道不支持此导入方式')
        super().__init__(parent)
        self.adb, self.serial, self.server, self.method = adb, serial, server, method
        self.prepare_proxy, self.stop_proxy = prepare_proxy, stop_proxy
        self.on_closed, self.on_saved = on_closed, on_saved
        self.cancel_event = threading.Event()
        self.events = queue.Queue()
        self.worker = None
        self.captured = None
        self.closing = False
        self.closed = False
        self._qr_window = self._qr_photo = self._qr_timer = None
        self.title('华为扫码导入（实验）' if method == QR_HUAWEI else '从游戏登录导入渠道账号')
        self.transient(parent)
        self.protocol('WM_DELETE_WINDOW', self.cancel)
        panel = ttk.Frame(self, padding=16)
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(1, weight=1)
        ttk.Label(panel, text=f'渠道：{self.server.label}    模拟器：{serial}').grid(row=0, column=0, columnspan=3, sticky='w')
        ttk.Label(panel, text=(
                  '点击开始会关闭所选华为游戏并显示官方二维码，请用手机扫码确认。\n'
                  '扫码后继续验证游戏登录和基础资料，通过后才能保存账号。完整流程仍待真实账号实测。'
                  if method == QR_HUAWEI else
                  '点击开始会重启所选游戏。请在游戏里正常登录并完成验证码。\n'
                  '助手会获取登录凭据并独立验证游戏资料，通过后才能保存账号。'),
                  wraplength=580).grid(row=1, column=0, columnspan=3, sticky='w', pady=10)
        self.status = tk.StringVar(master=self, value='准备就绪。请先关闭同一模拟器中其它渠道的游戏客户端。')
        ttk.Label(panel, textvariable=self.status, wraplength=580, foreground='#305080').grid(
            row=2, column=0, columnspan=3, sticky='w', pady=8)
        self.alias = tk.StringVar(master=self)
        ttk.Label(panel, text='本地账号名称：').grid(row=3, column=0, sticky='e', pady=5)
        self.alias_entry = ttk.Entry(panel, textvariable=self.alias, width=32)
        self.alias_entry.grid(row=3, column=1, columnspan=2, sticky='ew', pady=5)
        self.platform_account_var = tk.StringVar(master=self, value=str(expected_platform_account or ''))
        self.platform_account_entry = None
        if server.id == 'cn-aligames' and method == 'game':
            ttk.Label(panel, text='九游平台账号（选填）：').grid(row=4, column=0, sticky='e', pady=5)
            self.platform_account_entry = ttk.Entry(panel, textvariable=self.platform_account_var, width=32)
            self.platform_account_entry.grid(row=4, column=1, columnspan=2, sticky='ew', pady=5)
            ttk.Label(panel, text='仅用于匹配本次游戏登录历史；留空时请在游戏内手动选择账号。',
                      wraplength=580).grid(row=5, column=0, columnspan=3, sticky='w')
        self.start_btn = ttk.Button(panel, text='显示二维码并验证' if method == QR_HUAWEI else
                                    '重启游戏并开始导入', command=self.start)
        self.start_btn.grid(row=6, column=0, padx=4, pady=10)
        self.save_btn = ttk.Button(panel, text='保存账号', command=self.save, state='disabled')
        self.save_btn.grid(row=6, column=1, padx=4, pady=10)
        self.cancel_btn = ttk.Button(panel, text='取消', command=self.cancel)
        self.cancel_btn.grid(row=6, column=2, padx=4, pady=10)
        self._poll_timer = self.after(100, self._poll)

    def start(self):
        if self.closed or self.closing or self.worker is not None and self.worker.is_alive():
            return
        self.cancel_event.clear()
        self._discard_capture()
        self._dismiss_qr()
        expected_platform_account = (self.platform_account_var.get().strip()
                                     if self.server.id == 'cn-aligames' and self.method == 'game' else '')
        if self.platform_account_entry is not None:
            self.platform_account_entry.configure(state='disabled')
        self.start_btn.configure(state='disabled')
        self.save_btn.configure(state='disabled')
        self.status.set('正在检查所选游戏客户端…')
        def work():
            try:
                from native_channel_auth import collect_channel_account
                value = collect_channel_account(adb=self.adb, serial=self.serial, server_id=self.server.id,
                    method=self.method, game_collector=collect_game_login,
                    prepare_proxy=self.prepare_proxy, stop_proxy=self.stop_proxy, cancel=self.cancel_event,
                    expected_platform_account=expected_platform_account,
                    qr_presenter=lambda png, deadline: self.events.put(('qr', (png, deadline))),
                    report=lambda message: self.events.put(('status', message)))
                self.events.put(('done', value))
            except Exception as exc:
                # Local workflow errors contain no request bodies. Unknown
                # exceptions stay generic so credentials cannot reach logs.
                message = ('模拟器连接已中断，请恢复连接后重新导入' if isinstance(exc, AdbTransportError) else
                           str(exc) if isinstance(exc, (ValueError, NativeGameError)) else
                           '导入失败，请检查代理准备日志和模拟器连接')
                self.events.put(('error', message))
        self.worker = threading.Thread(target=work, daemon=True, name='game-login-import')
        try:
            self.worker.start()
        except Exception:
            self.start_btn.configure(state='normal')
            if self.platform_account_entry is not None:
                self.platform_account_entry.configure(state='normal')
            self.status.set('导入线程启动失败，请重试')

    def _poll(self):
        if self.closed:
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'status' and not self.closing:
                    self.status.set(value)
                elif kind == 'qr':
                    if self.method == QR_HUAWEI and not self.closing and not self.cancel_event.is_set():
                        self._show_qr(*value)
                elif kind in ('done', 'error'):
                    if self.worker is not None and self.worker.is_alive():
                        self.events.put((kind, value))
                        break
                    self._dismiss_qr()
                    if self.closing:
                        if isinstance(value, dict):
                            value.clear()
                        self._finish_close()
                        return
                    self.start_btn.configure(state='normal')
                    if self.platform_account_entry is not None:
                        self.platform_account_entry.configure(state='normal')
                    if kind == 'error':
                        self.status.set(value)
                    elif (isinstance(value, dict) and value.get('status') == 'success'
                          and value.get('server_id') == self.server.id and value.get('serial') == self.serial
                          and value.get('uid') and value.get('access_key')):
                        self.captured = value
                        # Keys remain in memory and masked account fields;
                        # no clipboard or diagnostic-log copies are created.
                        self.status.set(f'游戏登录及基础资料已验证通过（uid：{value["uid"]}），请保存账号。')
                        try:
                            old = load_credentials()
                            existing = next((name for name, account in old.items() if
                                account.get('server_id') == self.server.id and account.get('username') == value['uid']
                                and account.get('login_method', 'credentials') == 'credentials'), '')
                        except Exception:
                            existing = ''
                        if not self.alias.get().strip():
                            self.alias.set(existing or f'{self.server.label}-{value["uid"]}')
                        self.save_btn.configure(state='normal')
                    else:
                        if isinstance(value, dict):
                            value.clear()
                        self.status.set('本次未取得已验证的游戏凭据，请重新导入。')
        except queue.Empty:
            pass
        if not self.closed:
            self._poll_timer = self.after(100, self._poll)

    def save(self):
        if not self.captured or self.worker is not None and self.worker.is_alive():
            return
        alias = self.alias.get().strip()
        if not alias:
            self.status.set('请填写本地账号名称')
            return
        value = self.captured
        try:
            # Same name may refresh the same channel identity's key, but it
            # may not silently replace a different account.
            save_credentials(alias, value['uid'], value['access_key'], server_id=self.server.id,
                             login_method='credentials', require_same_identity=True)
        except Exception as exc:
            self.status.set(str(exc))
            return
        self._discard_capture()
        self._finish_close()
        self.on_saved(alias)

    def cancel(self):
        self.closing = True
        self.cancel_event.set()
        self._discard_capture()
        self._dismiss_qr()
        self.platform_account_var.set('')
        if self.worker is not None and self.worker.is_alive():
            self.status.set('正在取消并恢复模拟器代理设置…')
            self.start_btn.configure(state='disabled')
            self.save_btn.configure(state='disabled')
        else:
            self._finish_close()

    def _finish_close(self):
        if self.closed:
            return
        self.closed = True
        self._discard_capture()
        self._dismiss_qr()
        self.platform_account_var.set('')
        # Discard any queued result if Cancel raced with the worker response.
        while not self.events.empty():
            try:
                _kind, value = self.events.get_nowait()
                if isinstance(value, dict):
                    value.clear()
            except queue.Empty:
                break
        self.after_cancel(self._poll_timer)
        self.destroy()
        self.on_closed()

    def _discard_capture(self):
        if isinstance(self.captured, dict):
            self.captured.clear()
        self.captured = None

    def _show_qr(self, png, deadline):
        self._dismiss_qr()
        try:
            with Image.open(io.BytesIO(png)) as image:
                if image.width > 1024 or image.height > 1024:
                    raise ValueError('QR image too large')
                self._qr_photo = ImageTk.PhotoImage(image.copy(), master=self)
            win = self._qr_window = tk.Toplevel(self)
            win.title('华为扫码导入（实验）')
            win.transient(self)
            body = ttk.Frame(win, padding=16)
            body.pack(fill='both', expand=True)
            ttk.Label(body, text='请使用已登录华为帐号的手机扫码，并在手机上确认登录。', wraplength=380).pack(pady=(0, 8))
            ttk.Label(body, image=self._qr_photo).pack()
            status = ttk.Label(body)
            status.pack(pady=8)
            ttk.Button(body, text='取消导入', command=self.cancel).pack()
            win.protocol('WM_DELETE_WINDOW', self.cancel)

            def countdown():
                self._qr_timer = None
                if self._qr_window is None:
                    return
                seconds = max(0, int(deadline - time.monotonic()))
                if not seconds:
                    self._dismiss_qr()
                    return
                status.configure(text=f'二维码剩余 {seconds} 秒；确认后继续验证游戏资料')
                self._qr_timer = self.after(500, countdown)
            countdown()
        except Exception:
            self.status.set('二维码显示失败，请重新导入')
            self.cancel()

    def _dismiss_qr(self):
        if self._qr_timer is not None:
            self.after_cancel(self._qr_timer)
            self._qr_timer = None
        if self._qr_window is not None:
            self._qr_window.destroy()
            self._qr_window = None
        self._qr_photo = None
