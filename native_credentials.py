"""User-scoped Windows credential encryption for the native opening client."""
from __future__ import annotations

import ctypes
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import time
from uuid import uuid4
from game_servers import DEFAULT_SERVER, game_server, normalize_credentials, resolve_login_method
from runtime_support import atomic_replace
from user_storage import credential_file


def credential_path():
    return credential_file()


def _protect(data: bytes, *, decrypt=False):
    if os.name != "nt":
        raise OSError("本地游戏凭据存储需要 Windows 用户加密服务")
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    destination = Blob()
    crypto = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    method = crypto.CryptUnprotectData if decrypt else crypto.CryptProtectData
    method.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    method.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not method(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(destination)):
        raise OSError("Windows 无法加密或解密当前用户的游戏凭据")
    try:
        return ctypes.string_at(destination.data, destination.size)
    finally:
        kernel.LocalFree(destination.data)


def _read_vault(path):
    if not path.exists():
        return {"accounts": {}}
    payload = json.loads(_protect(path.read_bytes(), decrypt=True).decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("accounts"), dict):
        raise ValueError("本地游戏凭据格式无效")
    return payload


def load_credentials(path=None):
    # Editor, manager and import callers only need saved accounts.
    return _read_vault(Path(path or credential_path()))["accounts"]


def _device_binding(profile):
    if profile.get('server_id') != DEFAULT_SERVER or profile.get('package_name') != game_server().package:
        return ''
    values = [profile.get(k) for k in ('device_serial', 'android_id', 'package_name')]
    if any(not isinstance(v, str) or v.strip().lower() in ('', 'null') for v in values):
        return ''
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


@dataclass(frozen=True, repr=False)
class LoginAuthorization:
    """A short-lived SDK login, never a game SID, verification proof or ticket count."""
    uid: str
    access_key: str
    viewer_id: int
    issued_at: float
    device: str

    @classmethod
    def for_device(cls, profile, uid, access_key, viewer_id, issued_at):
        return cls(uid, access_key, viewer_id, issued_at, _device_binding(profile))

    def valid(self, profile=None):
        return (all(isinstance(v, str) and v.strip() for v in (self.uid, self.access_key, self.device))
                and type(self.viewer_id) is int and self.viewer_id > 0
                and type(self.issued_at) in (float, int) and 0 <= time.time() - self.issued_at < 86400
                and (profile is None or self.device == _device_binding(profile)))


def _authorizations(vault):
    entries = vault.get('authorizations')
    if not isinstance(entries, dict):
        return {}
    valid = {}
    for alias, record in entries.items():
        try:
            auth = LoginAuthorization(**record)
            if auth.valid():
                valid[alias] = auth
        except (TypeError, ValueError, OverflowError):
            continue
    return valid


def load_login_authorization(alias, username, password, profile, *, path=None):
    vault = _read_vault(Path(path or credential_path()))
    account = vault['accounts'].get(alias)
    if (not account or not _same_identity(account, DEFAULT_SERVER, 'password', username)
            or account.get('password') != password):
        return None
    auth = _authorizations(vault).get(alias)
    return auth if auth and auth.valid(profile) else None


@contextmanager
def _credentials_lock(path):
    """Serialize read/modify/write across independently running windows."""
    import msvcrt
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a+b") as lock:
        lock.seek(0, os.SEEK_END)
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        deadline = time.monotonic() + 5
        while True:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise OSError("另一个窗口正在保存账号，请稍后重试")
                time.sleep(0.05)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _write_encrypted(path, encrypted):
    fd, temporary = tempfile.mkstemp(prefix=".native-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(encrypted)
            output.flush()
            os.fsync(output.fileno())
        atomic_replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _write_accounts(path, accounts, vault, *, remove=None, remember=None):
    entries = {key: asdict(auth) for key, auth in _authorizations(vault).items()
               if key in accounts and accounts[key] == vault['accounts'].get(key) and key != remove}
    if remember is not None:
        alias, auth = remember
        if auth.valid():
            entries[alias] = asdict(auth)
    data = json.dumps({"version": 3, "accounts": accounts, "authorizations": entries},
                      ensure_ascii=False).encode("utf-8")
    _write_encrypted(path, _protect(data))


def forget_login_authorization(alias, *, expected=None, path=None):
    path = Path(path or credential_path())
    if not path.exists():
        return
    with _credentials_lock(path):
        vault = _read_vault(path)
        entries = vault.get('authorizations')
        if isinstance(entries, dict) and alias in entries and (
                expected is None or entries[alias] == asdict(expected)):
            _write_accounts(path, vault['accounts'], vault, remove=alias)


_revision_key = os.urandom(32)


def credential_revision(record):
    """Compare an open editor with the vault without keeping the password in the UI."""
    return hmac.digest(_revision_key, json.dumps(record, sort_keys=True).encode(), 'sha256')


def _same_identity(old, server_id, method, username):
    return (old.get('server_id', DEFAULT_SERVER) == server_id and old.get('username') == username
            and resolve_login_method(server_id, old.get('login_method')) == method)


def prepare_edit(accounts, original, alias, username, password, *, revision, server_id, login_method=None):
    alias, username = alias.strip(), username.strip()
    if not alias:
        raise ValueError('请填写账号名称')
    server_id = game_server(server_id).id
    method = resolve_login_method(server_id, login_method)
    old = accounts.get(original)
    if not old or credential_revision(old) != revision:
        raise ValueError('该账号已被其他窗口修改，请取消后重新打开编辑窗口')
    if alias != original and alias in accounts:
        raise ValueError('该账号名称已存在，请使用不同的名称')
    changed = not _same_identity(old, server_id, method, username)
    if password == '' and not changed:
        password = old.get('password') or ''
    username, password = normalize_credentials(server_id, username, password, login_method=method)
    # Legacy runtime and progress files are keyed by the original alias.
    scope = uuid4().hex if changed else old.get('account_scope', original)
    updated = dict(username=username, password=password, server_id=server_id, login_method=method)
    if scope != alias:
        updated['account_scope'] = scope
    return updated, scope, changed


@contextmanager
def edit_credentials(original, alias, username, password, *, revision, server_id, login_method=None, path=None):
    """Hold the vault lock through the profile update and roll back a failed save."""
    path = Path(path or credential_path())
    alias = alias.strip()
    with _credentials_lock(path):
        vault = _read_vault(path)
        accounts = vault['accounts']
        updated, scope, changed = prepare_edit(accounts, original, alias, username, password,
            revision=revision, server_id=server_id, login_method=login_method)
        previous = path.read_bytes()
        _write_accounts(path, {alias if k == original else k: updated if k == original else v
                               for k, v in accounts.items()}, vault)
        try:
            yield scope, changed
        except BaseException:
            _write_encrypted(path, previous)
            raise


def save_credentials(alias, username, password, *, path=None, allow_replace=True, server_id=DEFAULT_SERVER,
                     require_same_identity=False, login_method=None, expected_revision=None, authorization=None):
    path = Path(path or credential_path())
    alias = str(alias).strip()
    server = game_server(server_id)
    method = resolve_login_method(server.id, login_method)
    username, password = normalize_credentials(server.id, username, password, login_method=method)
    if not alias or not username or not password:
        raise ValueError("账号名称、游戏账号和密码不能为空")
    path.parent.mkdir(parents=True, exist_ok=True)
    with _credentials_lock(path):
        vault = _read_vault(path)
        accounts = vault['accounts'].copy()
        if alias in accounts and not allow_replace:
            raise ValueError("该账号名称已存在，请使用不同的名称；已有账号未被覆盖")
        old = accounts.get(alias)
        if expected_revision is not None and expected_revision != credential_revision(old):
            raise ValueError('登录期间本地账号已变更，请重新选择账号后登录')
        if old and require_same_identity and not _same_identity(old, server.id, method, username):
            raise ValueError('该名称属于另一个账号、渠道或登录方式，请更换本地账号名称')
        record = dict(username=username, password=password, server_id=server.id, login_method=method)
        if old and 'account_scope' in old:
            record['account_scope'] = old['account_scope']
        elif not old and any(row.get('account_scope') == alias for row in accounts.values()):
            # Reusing a former name must not reuse the renamed account's files.
            record['account_scope'] = uuid4().hex
        accounts[alias] = record
        remember = ((alias, authorization) if server.id == DEFAULT_SERVER and method == 'password'
                    and isinstance(authorization, LoginAuthorization) else None)
        _write_accounts(path, accounts, vault, remember=remember)
