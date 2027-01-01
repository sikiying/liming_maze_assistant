"""Manual official Geetest and image captcha prompts; no automated solving."""
import io
import json
import queue
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from native_game_session import NativeGameError


class ImageCaptchaPrompt:
    """Queue worker requests for a Tk prompt owned exclusively by the UI thread."""

    def __init__(self, parent, stop_event):
        self.parent, self.stop_event = parent, stop_event
        self.events = queue.Queue()
        self.closed = False
        self.challenge = self.window = self.photo = None
        self.timer = parent.after(100, self._poll)

    def request(self, image):
        challenge = dict(image=image, answer=None, done=threading.Event())
        self.events.put(challenge)
        deadline = time.monotonic() + 180
        try:
            while not challenge['done'].wait(0.2):
                if self.closed or self.stop_event.is_set() or time.monotonic() >= deadline:
                    raise NativeGameError('4399 图形验证码已取消或超时')
            if self.closed or self.stop_event.is_set() or not challenge['answer']:
                raise NativeGameError('4399 图形验证码已取消')
            return challenge['answer']
        finally:
            challenge['done'].set()
            challenge['image'] = b''

    def _poll(self):
        if self.closed:
            return
        if self.challenge is not None and (self.stop_event.is_set() or self.challenge['done'].is_set()):
            self.dismiss()
        try:
            while True:
                challenge = self.events.get_nowait()
                if self.stop_event.is_set() or challenge['done'].is_set():
                    challenge['done'].set()
                else:
                    self._show(challenge)
        except queue.Empty:
            pass
        self.timer = self.parent.after(100, self._poll)

    def _show(self, challenge):
        import tkinter as tk
        from tkinter import ttk
        from PIL import Image, ImageTk

        self.dismiss()
        self.challenge = challenge
        try:
            with Image.open(io.BytesIO(challenge['image'])) as image:
                if image.width > 4096 or image.height > 4096:
                    raise ValueError('Image too large')
                image.thumbnail((420, 180))
                self.photo = ImageTk.PhotoImage(image.copy(), master=self.parent)
            win = self.window = tk.Toplevel(self.parent)
            owner = self.parent.winfo_toplevel()
            win.title('4399 图形验证码 · ' + owner.title())
            if owner.state() != 'withdrawn':
                win.transient(owner)
            body = ttk.Frame(win, padding=18)
            body.pack(fill='both', expand=True)
            ttk.Label(body, text='请手动填写 4399 官方返回的验证码').pack(pady=(0, 10))
            ttk.Label(body, image=self.photo).pack()
            entry = ttk.Entry(body, width=28)
            entry.pack(pady=10)
            ttk.Button(body, text='提交验证码', command=lambda: self.dismiss(entry.get())).pack()
            entry.bind('<Return>', lambda _e: self.dismiss(entry.get()))
            win.protocol('WM_DELETE_WINDOW', self.dismiss)
            win.grab_set()
            entry.focus_set()
        except Exception:
            self.dismiss()

    def dismiss(self, answer=None):
        if self.challenge is not None:
            self.challenge['answer'] = answer
            self.challenge['done'].set()
            self.challenge = None
        if self.window is not None:
            self.window.destroy()
            self.window = None
        self.photo = None

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.parent.after_cancel(self.timer)
        self.dismiss()
        try:
            while True:
                self.events.get_nowait()['done'].set()
        except queue.Empty:
            pass


def solve_in_browser(challenge, stop_event=None, *, opener=webbrowser.open, timeout=180):
    token = secrets.token_urlsafe(24)
    result = []
    done = threading.Event()
    settings = json.dumps({"gt": challenge["gt"], "challenge": challenge["challenge"], "offline": False,
                           "new_captcha": True, "product": "popup", "width": "100%"}).replace("<", "\\u003c")
    html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>公主连结登录验证</title>'
            '<style>body{font:18px sans-serif;max-width:560px;margin:80px auto;padding:20px}</style>'
            '<h2>请手动完成游戏登录验证</h2><p id="status">正在加载官方验证组件…</p><div id="captcha"></div>'
            '<script src="https://static.geetest.com/static/tools/gt.js"></script><script>'
            'initGeetest(' + settings + ',function(c){c.appendTo("#captcha");'
            'c.onReady(function(){document.getElementById("status").textContent="请完成下方验证";});'
            'c.onSuccess(async function(){const v=c.getValidate();if(!v||!v.geetest_validate)return;'
            'const r=await fetch(location.pathname,{method:"POST",headers:{"Content-Type":"application/json"},'
            'body:JSON.stringify({validate:v.geetest_validate})});'
            'document.getElementById("status").textContent=r.ok?"验证已提交，可以返回助手":"验证提交失败，请重新登录";});'
            'c.onError(function(){document.getElementById("status").textContent="加载失败，请重新登录";});});</script></html>')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            if self.path != "/" + token:
                self.send_error(404)
                return
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_POST(self):
            expected_origin = f"http://127.0.0.1:{self.server.server_port}"
            if self.path != "/" + token or self.headers.get("Origin") != expected_origin:
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise ValueError()
                value = json.loads(self.rfile.read(size))["validate"]
                if not isinstance(value, str) or not 0 < len(value) <= 4096:
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                self.send_error(400)
                return
            result.append(value)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            done.set()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="native-login-captcha")
    thread.start()
    try:
        opener(f"http://127.0.0.1:{server.server_port}/{token}")
        deadline = time.monotonic() + timeout
        while not done.wait(0.2):
            if (stop_event and stop_event.is_set()) or time.monotonic() >= deadline:
                raise NativeGameError("手动登录验证已取消或超时")
        return result[0]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
