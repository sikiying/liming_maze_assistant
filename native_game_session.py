"""Local Bilibili login/game protocol, adapted from wbero/limingjie-assistant.

Reference and license: THIRD_PARTY_NOTICES_NATIVE.txt. Login material remains
in memory; only the caller's explicit credential store may persist it.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import http.client
import json
import os
import re
import secrets
import shlex
import ssl
import subprocess
import threading
from runtime_support import AccountSessionLease, AccountSessionBusy
import time
import urllib.parse

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad
import msgpack

from labyrinth_protocol import PCR_API_IV, decode_pcr_api_body
from account_tickets import read_labyrinth_ticket_count
from game_servers import DEFAULT_SERVER, game_server, normalize_credentials
from native_apk_metadata import ApkMetadataError, read_apk_signing_digest
from native_credentials import LoginAuthorization


class NativeGameError(RuntimeError):
    pass


class NativeNetworkError(NativeGameError):
    pass


class _ExpiredAuthorization(NativeGameError):
    """Only an explicit SDK credential expiry permits a password retry."""


class _ViewerChanged(NativeGameError):
    """Do not retry a login as another player."""


def _requires_verification(data):
    value = data.get('is_risk')
    if isinstance(value, str):
        return value.strip().lower() not in ('', '0', 'false')
    return bool(value)


def _authorization_expired(message):
    text = str(message).lower()
    return (any(word in text for word in ('登录', '登陆', '授权', '凭据', '令牌', 'access_key', 'token', 'session'))
            and any(word in text for word in ('过期', '失效', 'expired')))


class NativeCaptchaRequired(NativeGameError):
    def __init__(self, challenge):
        super().__init__("请在浏览器中手动完成登录验证")
        self.challenge = challenge


def device_profile(adb, serial: str, server_id=DEFAULT_SERVER, *, progress=None, stop_event=None) -> dict:
    """Read public installed-app/device metadata, never game account files."""
    if not serial:
        raise NativeGameError("请先在第8页选择模拟器")
    server = game_server(server_id)
    def check_cancelled():
        if stop_event is not None and stop_event.is_set():
            raise NativeGameError("已停止读取设备信息；尚未登录游戏或提交刷开局")

    def report(message):
        check_cancelled()
        if progress is not None:
            progress("设备检查：" + message)

    def shell(command, binary=False, *, stage="读取设备信息"):
        check_cancelled()
        try:
            result = adb.run(["-s", serial, "exec-out" if binary else "shell",
                              "sh -c " + shlex.quote(command)], timeout=15, binary=binary)
        except subprocess.TimeoutExpired as exc:
            raise NativeGameError(f"{stage}超时（15秒）；尚未登录游戏或提交刷开局") from exc
        check_cancelled()
        if result.returncode:
            detail = getattr(result, "stderr", "") or ""
            if isinstance(detail, bytes):
                detail = detail.decode("utf-8", "replace")
            detail = " ".join(detail.split())[:200]
            raise NativeGameError(f"{stage}失败" + (f"：{detail}" if detail else "；ADB 未返回有效结果"))
        return result.stdout
    report("读取已安装游戏版本")
    package = shell("dumpsys package " + server.package, stage="读取游戏版本")
    version = re.search(r"versionName=([^\s]+)", package)
    code = re.search(r"versionCode=(\d+)", package)
    if not version or not code:
        raise NativeGameError(f"未安装或无法读取{server.label}客户端（{server.package}）")
    digest = ""
    if not server.channel:
        report("读取已安装 APK 位置")
        paths = shell("pm path " + server.package, stage="读取 APK 位置").splitlines()
        apk = next((line[8:].strip() for line in paths if line.startswith("package:") and line.endswith("/base.apk")), "")
        if not apk.startswith("/data/app/"):
            raise NativeGameError("无法确定已安装游戏 APK 的位置")
        report("按文件位置读取 APK 目录及公开签名")
        started = time.monotonic()
        try:
            digest, transferred = read_apk_signing_digest(shell, apk)
        except ApkMetadataError as exc:
            raise NativeGameError(str(exc)) from exc
        report(f"公开签名读取完成，传输 {transferred} 字节，耗时 {time.monotonic() - started:.2f} 秒")
    report("读取模拟器设备信息")
    values = shell("getprop ro.product.brand; getprop ro.product.model; getprop ro.build.version.release; "
                   "getprop ro.product.cpu.abilist; settings get secure android_id", stage="读取模拟器设备信息").splitlines()
    if len(values) < 5 or not values[4].strip() or values[4].strip() == "null":
        raise NativeGameError("模拟器设备信息不完整")
    report("设备信息读取完成，准备登录")
    return dict(version=version.group(1), version_code=code.group(1), apk_sign=digest, server_id=server.id,
                package_name=server.package, device_serial=serial,
                brand=values[0].strip(), model=values[1].strip(), android=values[2].strip(),
                abis=values[3].strip(), android_id=values[4].strip())


def encrypt_packet(payload: dict, viewer_id: int, key: bytes | None = None) -> bytes:
    key = key or secrets.token_hex(16).encode("ascii")
    def encrypt(raw):
        return AES.new(key, AES.MODE_CBC, PCR_API_IV).encrypt(pad(raw, 16)) + key
    fields = dict(payload)
    fields["viewer_id"] = base64.b64encode(encrypt(str(viewer_id).encode("ascii"))).decode("ascii")
    return encrypt(msgpack.packb(fields, use_bin_type=True))


class NativeGameSession:
    SDK = "https://line1-sdk-center-login-sh.biligame.net/"
    BOOTSTRAP = "https://l3-prod-all-gs-gzlj.bilibiligame.net/"
    SDK_SIGN_SECRET = os.environ.get("LIMING_BILI_SDK_SIGN_SECRET", "")

    def __init__(self, profile: dict, *, transport=None, captcha_solver=None, stop_event=None, server_id=None,
                 login_progress=None, on_ticket_update=None):
        self.profile = dict(profile)
        self.game_server = game_server(server_id if server_id is not None else profile.get('server_id', DEFAULT_SERVER))
        if profile.get('package_name') and profile['package_name'] != self.game_server.package:
            raise NativeGameError('设备客户端与所选服务器不一致，请重新读取设备信息')
        self.transport = transport or self._http
        self.captcha_solver = captcha_solver
        self.stop_event = stop_event
        self.login_progress = login_progress
        self.on_ticket_update = on_ticket_update
        self.labyrinth_ticket_count = None
        self.basic_data = {}
        self._connections = {}
        self._tls_context = ssl.create_default_context()
        self._lock = threading.RLock()
        self._sdk_session = None
        self._sdk_issued_at = 0
        self._expected_viewer = 0
        self._redactions = []
        self.viewer_id = 0
        self.user_name = ""
        self.logged_in = False
        self.server = self.game_server.bootstrap
        self.headers = {}
        self._account_lease = None
        self._sdk_identity_lease = None
        self._sdk_identity_key = None

    def login_authorization(self):
        with self._lock:
            if self.game_server.id == DEFAULT_SERVER and self.logged_in and self._sdk_session:
                auth = LoginAuthorization.for_device(self.profile, *self._sdk_session, self.viewer_id,
                                                     self._sdk_issued_at)
                if auth.valid(self.profile):
                    return auth
            return None

    def login(self, username: str, password: str, *, authorization=None, on_invalid=None):
        with self._lock:
            username, password = normalize_credentials(self.game_server.id, username, password)
            self.close()
            try:
                self._account_lease = AccountSessionLease(self.game_server.id, username)
                if (self.game_server.id == DEFAULT_SERVER and isinstance(authorization, LoginAuthorization)
                        and authorization.valid(self.profile)):
                    self._sdk_session = (authorization.uid, authorization.access_key)
                    self._sdk_issued_at = authorization.issued_at
                    self._expected_viewer = authorization.viewer_id
                    self._redactions = [username, password, *self._sdk_session]
                    self._login_stage('credentials', 'provided', '正在用本机已有授权重新向游戏服务器核验账号和票数')
                    try:
                        return self.reconnect()
                    except (_ExpiredAuthorization, _ViewerChanged) as exc:
                        if on_invalid is not None:
                            on_invalid()
                        if isinstance(exc, _ViewerChanged):
                            raise
                        self._login_stage('credentials', 'running', '本机授权已过期，改用账号密码登录一次')
                return self._login_credentials(username, password)
            except AccountSessionBusy as exc:
                self.close()
                raise NativeGameError(str(exc)) from None
            except BaseException:
                self.close()
                raise

    def _http(self, url, body, headers):
        if url.startswith(self.SDK) and not self.SDK_SIGN_SECRET:
            raise NativeGameError("请先在本机设置 LIMING_BILI_SDK_SIGN_SECRET")
        if (url.startswith(self.SDK) or "RES-KEY" in headers) and not self.game_server.res_key:
            setting = "LIMING_CHANNEL_RES_KEY" if self.game_server.channel else "LIMING_BILI_RES_KEY"
            raise NativeGameError("请先在本机设置 " + setting)
        target = urllib.parse.urlsplit(url)
        host = target.hostname or ""
        if (target.scheme != "https" or not host.endswith((".bilibiligame.net", ".biligame.net"))
                or target.username or target.port not in (None, 443)):
            raise NativeGameError("直连服务器地址未通过校验")
        connection = self._connections.get(host)
        if connection is None:
            connection = http.client.HTTPSConnection(host, timeout=30, context=self._tls_context)
            self._connections[host] = connection
        try:
            path = target.path or "/"
            if target.query:
                path += "?" + target.query
            connection.request("POST", path, body, headers)
            response = connection.getresponse()
            raw = response.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise NativeGameError("游戏响应超过大小限制")
            if 300 <= response.status < 400:
                raise NativeGameError("登录服务器返回重定向，已停止发送凭据")
            if response.status >= 400:
                message = f"游戏接口网络请求失败（HTTP {response.status}）；未自动重放本次请求"
                if response.status in (408, 429) or response.status >= 500:
                    raise NativeNetworkError(message)
                raise NativeGameError(message)
            if response.getheader("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return raw
        except (OSError, http.client.HTTPException, NativeGameError) as exc:
            self._connections.pop(host, None)
            connection.close()
            if isinstance(exc, NativeGameError):
                raise
            if isinstance(exc, ssl.SSLCertVerificationError):
                raise NativeGameError("游戏服务器 TLS 证书校验失败，请检查电脑时间与网络设置") from exc
            # Never include request bodies, URLs with query credentials, or
            # transport exception reprs in the application log.
            reason = "连接超时" if isinstance(exc, TimeoutError) else type(exc).__name__
            raise NativeNetworkError(f"游戏接口网络请求失败（{reason}）；未自动重放本次请求") from exc

    def _safe(self, message):
        text = str(message or "游戏服务器拒绝请求")
        for value in self._redactions:
            if value:
                text = text.replace(str(value), "<已隐藏>")
        return text[:200]

    def _sdk_fields(self):
        p = self.profile
        seed = p["android_id"] + ":" + p["apk_sign"]
        buvid = "XZ" + hashlib.md5(seed.encode()).hexdigest().upper()
        return dict(operators="5", merchant_id="1", isRoot="0", domain_switch_count="0", sdk_type="1",
                    sdk_log_type="1", support_abis=p["abis"], access_key="", sdk_ver="3.4.2", oaid="",
                    dp="1600*900", original_domain="", imei="", version="1",
                    udid=base64.b64encode(hashlib.sha256(seed.encode()).digest()).decode(),
                    apk_sign=p["apk_sign"], platform_type="3", old_buvid=buvid, android_id=p["android_id"],
                    fingerprint="", mac="", server_id="1592", domain=urllib.parse.urlsplit(self.SDK).hostname,
                    app_id="1370", version_code=p["version_code"], net="4", pf_ver=p["android"],
                    cur_buvid=buvid, c="1", brand=p["brand"], channel_id="1", uid="", game_id="1370",
                    ver=p["version"], model=p["model"])

    def _sdk(self, path, extra=None):
        if self.game_server.channel:
            raise NativeGameError('渠道服使用 uid/access_key 登录，无需 B 服 SDK')
        self._check_cancelled()
        fields = self._sdk_fields()
        fields.update(extra or {})
        fields.update(timestamp=str(int(time.time())), client_timestamp=str(int(time.time())))
        fields["sign"] = hashlib.md5(("".join(str(fields[k]) for k in sorted(fields)) + self.SDK_SIGN_SECRET).encode()).hexdigest()
        raw = self.transport(self.SDK + path, urllib.parse.urlencode(fields).encode(),
                             {"User-Agent": "Mozilla/5.0 BSGameSDK", "Content-Type": "application/x-www-form-urlencoded"})
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise NativeGameError("游戏登录返回格式无效")
        return data

    def _solve_captcha(self):
        challenge = self._sdk("api/client/start_captcha")
        if challenge.get("code") != 0 or not all(challenge.get(k) for k in ("gt", "challenge", "gt_user_id")):
            raise NativeGameError("无法初始化登录验证")
        if self.captcha_solver is None:
            raise NativeCaptchaRequired(challenge)
        proof = self.captcha_solver(challenge)
        if not isinstance(proof, str) or not 1 <= len(proof) <= 4096:
            raise NativeGameError("登录验证已取消或超时")
        return dict(challenge=challenge["challenge"], gt_user_id=challenge["gt_user_id"],
                    validate=proof, seccode=proof + "|jordan", captcha_type="1")

    def _login_credentials(self, username: str, password: str):
        with self._lock:
            username, password = normalize_credentials(self.game_server.id, username, password)
            self.release_to_game()
            self._sdk_session = None
            self.logged_in = False
            self._redactions = [username, password]
            if self.game_server.channel:
                self._login_stage('credentials', 'provided', '已提供游戏凭据；渠道账号密码认证未在助手中执行')
                self._sdk_session = (username, password)
                try:
                    return self.reconnect()
                except Exception:
                    self._sdk_session = None
                    self.release_to_game()
                    raise
            self._login_stage('credentials', 'running', '正在使用账号密码进行 B 站游戏 SDK 认证')
            proof = {}
            for attempt in range(2):
                rsa = self._sdk("api/client/rsa")
                if rsa.get("code") != 0 or not rsa.get("rsa_key") or not rsa.get("hash"):
                    raise NativeGameError("登录密钥协商失败")
                encrypted = PKCS1_v1_5.new(RSA.import_key(rsa["rsa_key"])).encrypt((rsa["hash"] + password).encode())
                result = self._sdk("api/client/login", dict(user_id=username.strip(),
                    pwd=base64.b64encode(encrypted).decode(), gt_user_id="", challenge="", validate="",
                    seccode="", captcha_type="1") | proof)
                if result.get("code") == 0 and result.get("uid") and result.get("access_key"):
                    self._sdk_session = (str(result["uid"]), str(result["access_key"]))
                    self._sdk_issued_at = time.time()
                    self._redactions.extend(self._sdk_session)
                    self._login_stage('credentials', 'passed', 'B 站游戏 SDK 认证成功，已取得游戏凭据')
                    return self.reconnect()
                if attempt == 0 and (result.get("code") == 200000 or str(result.get("need_captch", "")).lower() in {"1", "true"}):
                    self._login_stage('credentials', 'running', 'B 站账号登录要求验证，请在浏览器中完成')
                    proof = self._solve_captcha()
                    continue
                raise NativeGameError(self._safe(result.get("message") or result.get("server_message")))

    def reconnect(self):
        with self._lock:
            if self._sdk_session is None:
                raise NativeGameError("请先在第23页登录游戏账号")
            if self._account_lease is not None:
                identity = (self.game_server.id, str(self._sdk_session[0]))
                if identity != self._sdk_identity_key:
                    claim = AccountSessionLease("sdk:" + identity[0], identity[1])
                    if self._sdk_identity_lease is not None:
                        self._sdk_identity_lease.close()
                    self._sdk_identity_lease = claim
                    self._sdk_identity_key = identity
            # A login saved hours ago can leave an expired keep-alive socket.
            # Reconnect starts with fresh sockets as well as a fresh game SID.
            self.release_to_game()
            self._login_stage('game', 'running', '正在连接所选服务器并验证游戏凭据')
            self.viewer_id = 0
            p = self.profile
            self.server = self.game_server.bootstrap
            self.headers = {"User-Agent": f"Dalvik/2.1.0 (Linux; U; Android {p['android']})",
                "X-Unity-Version": "2021.3.20f1c1", "APP-VER": p["version"], "BATTLE-LOGIC-VERSION": "4",
                "BUNDLE-VER": "", "DEVICE": "2", "DEVICE-NAME": p["brand"] + " " + p["model"],
                "DEVICE-ID": hashlib.md5((self._sdk_session[0] if self.game_server.channel else p["android_id"]).encode()).hexdigest(), "EXCEL-VER": "1.0.0",
                "GRAPHICS-DEVICE-NAME": "Android", "IP-ADDRESS": "", "KEYCHAIN": "", "LOCALE": "CN",
                "PLATFORM-OS-VERSION": "Android " + p["android"], "REGION-CODE": "",
                "RES-KEY": self.game_server.res_key, "RES-VER": "10002200",
                "SHORT-UDID": "0", "PLATFORM": "2", "PLATFORM-ID": self.game_server.platform_id, "CHANNEL-ID": "1"}
            discovery = self._read_request("source_ini/index?format=json", {}, plain=True)
            servers = discovery.get("server", [])
            if not isinstance(servers, list) or not servers:
                raise NativeGameError("游戏服务器列表为空")
            server = str(servers[0]).strip().replace("\t", "")
            if not server.startswith(("http://", "https://")):
                server = "https://" + server
            parsed = urllib.parse.urlsplit(server)
            if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".bilibiligame.net") or parsed.username or parsed.port not in (None, 443):
                raise NativeGameError("游戏服务器地址未通过校验")
            self.server = server.rstrip("/") + "/"
            maintenance = self._read_request("source_ini/get_maintenance_status?format=json", {}, plain=True)
            if maintenance.get("maintenance_message") or str(maintenance.get("login_stop")) == "1":
                raise NativeGameError("游戏服务器正在维护或停止登录")
            for field, header in (("required_manifest_ver", "MANIFEST-VER"), ("res_ver", "RES-VER")):
                if maintenance.get(field):
                    self.headers[header] = str(maintenance[field])
            proof = {}
            for attempt in range(2):
                login = self._request("tool/sdk_login", dict(uid=self._sdk_session[0], access_key=self._sdk_session[1],
                    platform="2", channel_id="1", challenge=None, validate=None, seccode=None,
                    captcha_type=None, image_token=None, captcha_code=None) | proof)
                if not _requires_verification(login):
                    break
                if self.game_server.channel:
                    raise NativeGameError('渠道服要求风险验证，请在游戏内完成验证并更新 access_key 后重试')
                if attempt:
                    raise NativeGameError("游戏登录验证未通过")
                self._login_stage('game', 'running', '游戏服务器要求登录验证，请在浏览器中完成')
                proof = self._solve_captcha()
                proof.update(image_token="", captcha_code="")
            self._login_stage('game', 'passed', '游戏服务器已接受登录凭据')
            self._login_stage('data', 'running', '正在检查账号状态并读取基础资料')
            start = self._request("check/game_start", dict(apptype=0, campaign_data="", campaign_user=secrets.randbelow(50001) * 2))
            if not start.get("now_tutorial"):
                raise NativeGameError("账号尚未完成新手教程")
            load = self._request("load/index", {"carrier": "OPPO"})
            user = load.get("user_info", {})
            if not isinstance(user, dict) or not int(user.get("viewer_id", self.viewer_id) or 0):
                raise NativeGameError("游戏登录未返回有效 UID")
            self.viewer_id = int(user.get("viewer_id", self.viewer_id))
            if self._expected_viewer and self.viewer_id != self._expected_viewer:
                self.release_to_game()
                raise _ViewerChanged("游戏返回的玩家与原授权账号不一致，已停止读取票数，请重新核对账号")
            self._expected_viewer = self.viewer_id
            self.user_name = str(user.get("user_name") or "已登录玩家")
            # Keep only displayable scalar fields, never the full load payload.
            self.basic_data = basic_player_data(load)
            self.labyrinth_ticket_count = read_labyrinth_ticket_count(load)
            if self.on_ticket_update is not None and self.labyrinth_ticket_count is not None:
                self.on_ticket_update(self.labyrinth_ticket_count)
            self._login_stage('data', 'passed', '游戏服务器已返回玩家基础资料')
            self.logged_in = True
            return {"viewer_id": self.viewer_id, "user_name": self.user_name}

    def _login_stage(self, stage, status, message):
        self._check_cancelled()
        if self.login_progress is not None:
            self.login_progress(stage, status, message)

    def _request(self, path, fields, *, plain=False):
        self._check_cancelled()
        headers = dict(self.headers)
        headers["Content-Type"] = "application/json" if plain else "application/octet-stream"
        body = json.dumps(dict(fields, viewer_id=str(self.viewer_id))).encode() if plain else encrypt_packet(fields, self.viewer_id)
        try:
            raw = self.transport(urllib.parse.urljoin(self.server, path), body, headers)
        except NativeNetworkError as exc:
            raise NativeNetworkError(path.split('?', 1)[0] + "：" + str(exc)) from exc
        root = json.loads(raw) if plain else decode_pcr_api_body(raw)
        if not isinstance(root, dict) or not isinstance(root.get("data_headers"), dict) or not isinstance(root.get("data"), dict):
            raise NativeGameError("游戏响应缺少必要字段")
        head, data = root["data_headers"], root["data"]
        response_viewer = int(head.get("viewer_id") or 0)
        if response_viewer > 0 and self.viewer_id > 0 and response_viewer != self.viewer_id:
            self.release_to_game()
            raise NativeGameError("接口响应账号与当前登录会话不一致，已停止当前账号操作，请重新登录")
        if head.get("sid"):
            self.headers["SID"] = hashlib.md5((str(head["sid"]) + "c!SID!n").encode()).hexdigest()
        if head.get("request_id"):
            self.headers["REQUEST-ID"] = str(head["request_id"])
        if int(head.get("viewer_id") or 0) > 0:
            self.viewer_id = int(head["viewer_id"])
        error = data.get("server_error")
        if error:
            message = error.get("message") if isinstance(error, dict) else "游戏接口拒绝请求"
            if (path == 'tool/sdk_login' and not fields.get('captcha_type') and not _requires_verification(data)
                    and _authorization_expired(message)):
                raise _ExpiredAuthorization(self._safe(message))
            raise NativeGameError(self._safe(message))
        result_code = int(head.get("result_code", root.get("result_code", 1)) or 0)
        if result_code != 1:
            raise NativeGameError(f"游戏接口返回错误代码 {result_code}")
        return data

    def _check_cancelled(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise NativeGameError("直连操作已停止，未发送下一项请求")

    def _read_request(self, path, fields, *, plain=False, delays=(0.5, 1.0)):
        # Only these reads can be repeated without confirming a mutation first.
        if path.split('?', 1)[0] not in {
            "source_ini/index", "source_ini/get_maintenance_status", "labyrinth/top", "labyrinth/resume"
        }:
            raise NativeGameError("该游戏操作不允许自动重放")
        for attempt in range(len(delays) + 1):
            try:
                return self._request(path, fields, plain=plain)
            except NativeNetworkError:
                if attempt == len(delays):
                    raise
                if self.stop_event is not None:
                    if self.stop_event.wait(delays[attempt]):
                        raise NativeGameError("直连操作已停止，未发送下一项请求")
                else:
                    time.sleep(delays[attempt])

    def request(self, path, fields=None):
        if path not in {"labyrinth/top", "labyrinth/enter", "labyrinth/resume", "labyrinth/retire"}:
            raise NativeGameError("内置刷开局不支持此游戏操作")
        with self._lock:
            if not self.logged_in:
                raise NativeGameError("游戏会话未登录")
            if path in {"labyrinth/top", "labyrinth/resume"}:
                return self._read_request(path, fields or {}, delays=(0.5,))
            return self._request(path, fields or {})

    def release_to_game(self):
        # SDK credentials may be reused on the next explicit reroll; the game
        # session itself is never used after handing control to the client.
        with self._lock:
            self.logged_in = False
            self.basic_data = {}
            self.labyrinth_ticket_count = None
            self.headers.clear()
            for connection in self._connections.values():
                connection.close()
            self._connections.clear()

    def close(self):
        """Dispose a one-shot login, including reusable SDK credentials."""
        with self._lock:
            self.release_to_game()
            self._sdk_session = None
            self._sdk_issued_at = 0
            self._expected_viewer = 0
            self._redactions.clear()
            self.viewer_id = 0
            self.user_name = ''
            for name in ("_account_lease", "_sdk_identity_lease"):
                lease = getattr(self, name, None)
                if lease is not None:
                    lease.close()
                    setattr(self, name, None)
            self._sdk_identity_key = None


def basic_player_data(load):
    """Allowlist the load/index fields used by the login verification page."""
    user = load.get('user_info')
    if not isinstance(user, dict):
        raise NativeGameError('基础资料缺少玩家信息，不能确认登录成功')

    def number(value):
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return None
        try:
            result = int(value)
            return result if result >= 0 else None
        except ValueError:
            return None

    viewer = number(user.get('viewer_id'))
    if not viewer:
        raise NativeGameError('基础资料缺少有效玩家 ID，不能确认登录成功')
    name = user.get('user_name')
    result = {'viewer_id': viewer, 'user_name': name[:100] if isinstance(name, str) else ''}
    for key in ('team_level', 'user_stamina'):
        value = number(user.get(key))
        if value is not None:
            result[key] = value
    jewel = load.get('user_jewel')
    if isinstance(jewel, dict):
        for key in ('jewel', 'free_jewel'):
            value = number(jewel.get(key))
            if value is not None:
                result[key] = value
    gold = load.get('user_gold')
    if isinstance(gold, dict):
        values = [number(gold.get(key)) for key in ('gold_id_pay', 'gold_id_free')]
        if all(value is not None for value in values):
            result['mana'] = sum(values)
    return result
