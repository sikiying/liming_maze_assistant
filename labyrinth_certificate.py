"""Persistent local CA identity and verified Android trust-store restoration.

Only the public certificate and a fixed-purpose restore script leave this PC.
The private key stays in the user's profile, outside versioned app directories.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Callable, Iterable


class CertificateError(RuntimeError):
    pass


class AdbTransportError(CertificateError):
    """The bound device is unavailable; this is not a Root or CA failure."""


def raise_for_adb_transport_error(result, serial: str):
    """Check text/binary ADB results or exceptions before diagnosing Root/CA."""
    def text(value):
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return str(value or "")

    if isinstance(result, BaseException):
        detail = "\n".join((str(result), text(getattr(result, "stderr", "")),
                             text(getattr(result, "stdout", ""))))
    else:
        detail = "\n".join(text(getattr(result, stream, "")) for stream in ("stderr", "stdout"))
    if re.search(r"\bdevice (?:offline|unauthorized)\b|\bdevice\s+['\"].+?['\"]\s+not found\b"
                 r"|\bno devices/emulators found\b", detail, re.IGNORECASE):
        raise AdbTransportError(f"ADB 设备 {serial} 连接不可用：{detail.strip()}")
    return result


def certificate_fingerprint(data: bytes) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    try:
        cert = x509.load_pem_x509_certificate(data)
    except ValueError:
        cert = x509.load_der_x509_certificate(data)
    return cert.fingerprint(hashes.SHA256()).hex()


def certificate_subject_hash(data: bytes) -> str:
    from cryptography import x509
    cert = x509.load_pem_x509_certificate(data)
    digest = hashlib.md5(cert.subject.public_bytes()).digest()
    return f"{int.from_bytes(digest[:4], 'little'):08x}"


def user_ca_directory() -> Path:
    # Packaged launchers can virtualize even the literal AppData/Local path.
    # A profile-level directory is shared by source runs and packaged EXEs.
    from user_storage import initialize_user_storage
    root = initialize_user_storage() if os.name == "nt" else Path(
        os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return root / "certificates" / "mitmproxy" if os.name == "nt" else root / "LimingMazeAssistant" / "certificates" / "mitmproxy"


def _valid_identity(path: Path) -> bytes:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from datetime import datetime, timezone
    raw = path.read_bytes()
    cert = x509.load_pem_x509_certificate(raw)
    key = serialization.load_pem_private_key(raw, password=None)
    public_format = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if cert.public_key().public_bytes(*public_format) != key.public_key().public_bytes(*public_format):
        raise CertificateError("CA 私钥与证书不匹配")
    if cert.not_valid_after_utc <= datetime.now(timezone.utc):
        raise CertificateError("CA 已过期，无法继续安全使用")
    return raw


def _atomic_write(path: Path, data: bytes) -> None:
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".ca-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


_ca_lock = threading.RLock()


@contextlib.contextmanager
def _identity_lock(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    with _ca_lock, (directory / ".identity.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        deadline = time.monotonic() + 15
        while True:
            try:
                lock.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise CertificateError("另一个实例正在保存 CA，请稍后重试")
                time.sleep(0.1)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def prepare_ca_directory(directory: Path | None = None, *, legacy_dirs: Iterable[Path] = (),
                         logger: Callable[[str], None] = lambda _: None) -> Path:
    """Preserve/restore a pinned CA. Partial stores never silently rotate keys."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    target = Path(directory or user_ca_directory()).resolve()
    with _identity_lock(target):
        primary = target / "mitmproxy-ca.pem"
        backup = target / "backup" / "mitmproxy-ca.pem"
        metadata = target / "identity.json"
        pinned = ""
        if metadata.exists():
            try:
                pinned = json.loads(metadata.read_text(encoding="utf-8"))["sha256"]
            except (ValueError, KeyError):
                raise CertificateError("CA 身份记录损坏；保留现有文件，未自动生成新证书")
        raw = None
        for candidate in (primary, backup):
            try:
                candidate_raw = _valid_identity(candidate)
                if pinned and certificate_fingerprint(candidate_raw) != pinned:
                    continue
                raw = candidate_raw
                if candidate == backup:
                    logger("CA 主文件缺失或损坏，已从持久备份恢复原证书")
                break
            except (OSError, ValueError, CertificateError):
                continue
        if raw is None and (pinned or primary.exists() or backup.exists()):
            raise CertificateError("原 CA 与备份均不可用；已停止代理，避免自动换证书导致设备失去信任")
        if raw is None:
            for legacy in legacy_dirs:
                try:
                    raw = _valid_identity(Path(legacy) / "mitmproxy-ca.pem")
                    logger("已将现有 CA 迁移到固定用户目录；升级程序或 ADB 地址变化不会换证书")
                    break
                except (OSError, ValueError, CertificateError):
                    continue
        if raw is None:
            from mitmproxy.certs import CertStore
            CertStore.create_store(target, "mitmproxy", 2048)
            raw = _valid_identity(primary)
            logger("已创建本机专属 CA；后续始终复用此证书")
        cert = x509.load_pem_x509_certificate(raw)
        public = cert.public_bytes(serialization.Encoding.PEM)
        _atomic_write(backup, raw)
        _atomic_write(primary, raw)
        for name in ("mitmproxy-ca-cert.pem", "mitmproxy-ca-cert.cer"):
            _atomic_write(target / name, public)
        _atomic_write(metadata, json.dumps({"schemaVersion": 1, "sha256": certificate_fingerprint(public)},
                                          indent=2).encode("utf-8"))
        # mitmproxy uses this built-in DH group if an imported store has no file.
        if not (target / "mitmproxy-dhparam.pem").is_file():
            from mitmproxy.certs import DEFAULT_DHPARAM
            _atomic_write(target / "mitmproxy-dhparam.pem", DEFAULT_DHPARAM)
    return target


ANDROID_CA_ROOT = "/data/local/liming_maze_ca"
ROOT_PROBE_ATTEMPTS = 5
ROOT_PROBE_INTERVAL_SECONDS = 1.0
# KernelSU can expose an executable only at its absolute compatibility path.
# Do not gate these probes on `which` or `test -x`: their result can differ from
# execve on a kernel-managed su entry point.
ROOT_SU_PATHS = ("/system/bin/su", "/system/xbin/su", "/sbin/su", "/debug_ramdisk/su", "/su/bin/su")


def ca_restore_script(fingerprint: str, subject_hash: str) -> str:
    """An idempotent mount operation; preserves every existing system CA."""
    if (len(fingerprint) != 64 or len(subject_hash) != 8
            or any(c not in "0123456789abcdef" for c in fingerprint + subject_hash)):
        raise ValueError("invalid CA identity")
    return f'''#!/system/bin/sh
set -eu
ROOT={ANDROID_CA_ROOT}
CERT="$ROOT/{fingerprint}.pem"
HASH={subject_hash}
if [ "${{1:-}}" != "--global" ] && [ "${{1:-}}" != "--namespace" ]; then
    exec nsenter -t 1 -m -- /system/bin/sh "$ROOT/restore.sh" --global
fi
if [ "${{1:-}}" = "--global" ]; then
    # Concurrent desktop instances can request restoration together.
    exec 9>"$ROOT/restore.lock"
    RETRIES=0
    # Android mksh marks exec-opened descriptors close-on-exec unless the
    # command explicitly redirects them. Keep fd 9 visible to toybox flock.
    until flock -xn 9 9>&9; do
        RETRIES=$((RETRIES + 1))
        [ "$RETRIES" -lt 30 ] || exit 4
        sleep 1
    done
fi
test -s "$CERT"
SDK=$(getprop ro.build.version.sdk 2>/dev/null || echo 0)
case "$SDK" in
    ''|*[!0-9]*) SDK=0 ;;
esac
# Android 15 mounts individual certificates below the Conscrypt/system trust
# stores.  A plain bind copies only the directory root and can lose those
# child mounts when the tree is made visible to an app namespace.  Recursive
# bind is the compatible operation; -R is the spelling exposed by some
# Android toybox builds.  Keep the plain-bind fallback for older images.
mount_tree() {{
    SOURCE="$1"
    TARGET="$2"
    if mount --rbind "$SOURCE" "$TARGET" 2>/dev/null; then
        return 0
    fi
    if mount -R "$SOURCE" "$TARGET" 2>/dev/null; then
        return 0
    fi
    [ "$SDK" -lt 35 ] || return 5
    mount --bind "$SOURCE" "$TARGET"
}}
for TRUST in /system/etc/security/cacerts /apex/com.android.conscrypt/cacerts; do
    [ -d "$TRUST" ] || continue
    FOUND=0
    for EXISTING in "$TRUST/$HASH".*; do
        if [ -f "$EXISTING" ] && cmp -s "$CERT" "$EXISTING"; then FOUND=1; break; fi
    done
    [ "$FOUND" = 0 ] || continue
    TAG=system
    [ "$TRUST" != /apex/com.android.conscrypt/cacerts ] || TAG=conscrypt
    # Rebuild into a fresh directory. TRUST can already be a bind mount of an
    # older STORE whose custom certificate was removed or corrupted.
    STORE=$(mktemp -d "$ROOT/store-{fingerprint[:16]}-$TAG-XXXXXX")
    cp -a "$TRUST/." "$STORE/"
    SLOT=0
    while [ -f "$STORE/$HASH.$SLOT" ] && ! cmp -s "$CERT" "$STORE/$HASH.$SLOT"; do
        SLOT=$((SLOT + 1))
        [ "$SLOT" -lt 100 ] || exit 3
    done
    cp "$CERT" "$STORE/$HASH.$SLOT"
    chown -R 0:0 "$STORE"
    chmod 755 "$STORE"
    chmod 644 "$STORE"/*
    chcon -R u:object_r:system_file:s0 "$STORE" 2>/dev/null || true
    mount_tree "$STORE" "$TRUST"
    cmp -s "$CERT" "$TRUST/$HASH.$SLOT"
done
if [ "${{1:-}}" = "--global" ]; then
    # Existing Zygote/game namespaces can predate the init namespace mount.
    for PID in $(pidof zygote64 zygote com.bilibili.priconne 2>/dev/null || true); do
        nsenter -t "$PID" -m -- /system/bin/sh "$ROOT/restore.sh" --namespace
    done
    cat /proc/sys/kernel/random/boot_id > "$ROOT/restored_boot_id"
fi
echo CA_RESTORED:{fingerprint}:sdk=$SDK:mount=recursive
'''


@dataclass(frozen=True)
class CertificateInstallResult:
    fingerprint: str
    repaired: bool


class AndroidCertificateManager:
    def __init__(self, adb, serial: str, *, logger: Callable[[str], None] = lambda _: None):
        self.adb, self.serial, self.log = adb, str(serial), logger
        self._mount_master_checked = False
        self._mount_master_flag = None
        self._su_path = "su"
        self._adb_shell_is_root = False

    def _check_adb_transport(self, result):
        return raise_for_adb_transport_error(result, self.serial)

    def _run_adb(self, args, **kwargs):
        try:
            result = self.adb.run(args, **kwargs)
        except Exception as exc:
            self._check_adb_transport(exc)
            raise
        return self._check_adb_transport(result)

    def _run_root(self, command: str, timeout=20, binary=False, *, su_flag: str = "", su_path: str | None = None):
        # ADB joins shell arguments: quote the complete su command, once.
        if self._adb_shell_is_root and su_path is None:
            shell_command = "/system/bin/sh -c " + shlex.quote(command)
        else:
            path = su_path or self._su_path
            # `exec` also avoids shell lookup problems in KernelSU sucompat.
            prefix = ("" if path == "su" else "exec ") + shlex.quote(path)
            prefix += f" {su_flag}" if su_flag else ""
            shell_command = prefix + " -c " + shlex.quote(command)
        return self._run_adb(["-s", self.serial, "exec-out" if binary else "shell",
                              shell_command], timeout=timeout, binary=binary)

    def root(self, command: str, timeout=20, binary=False):
        return self._run_root(command, timeout=timeout, binary=binary)

    def _detect_mount_master(self):
        """Find a su flag that enters the global mount namespace, if offered."""
        if self._mount_master_checked:
            return self._mount_master_flag
        if self._adb_shell_is_root:
            self._mount_master_checked = True
            return None
        for flag in ("-M", "-mm", "--mount-master"):
            try:
                probe = self._run_root("id", su_flag=flag, timeout=5)
            except AdbTransportError:
                raise
            except Exception:
                continue
            if self._root_result_is_uid0(probe):
                self._mount_master_flag = flag
                break
        self._mount_master_checked = True
        return self._mount_master_flag

    def root_global(self, command: str, timeout=20, binary=False):
        """Run a root command in the init/global mount namespace when possible."""
        flag = self._detect_mount_master()
        if flag:
            return self._run_root(command, timeout=timeout, binary=binary, su_flag=flag)
        return self.root(command, timeout=timeout, binary=binary)

    @staticmethod
    def _root_result_is_uid0(result) -> bool:
        output = getattr(result, "stdout", "") or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        return bool(
            getattr(result, "returncode", 1) == 0
            and re.search(r"(?:^|\s)uid=0(?:\(|\s|$)", str(output))
        )

    def _wait_for_root(self) -> object:
        """Wait briefly for MuMu's su service to become available.

        MuMu 15 can report the ADB device before its Root service is ready.
        KernelSU can hide su from an ungranted Shell, and shell PATH lookup can
        miss its compatibility entry point. Check actual UID results through
        the normal shell and explicit su paths before reporting an access error.
        """
        last = None
        for attempt in range(1, ROOT_PROBE_ATTEMPTS + 1):
            def probe(run):
                try:
                    return self._check_adb_transport(run())
                except AdbTransportError:
                    raise
                except Exception as exc:
                    self._check_adb_transport(exc)
                    return SimpleNamespace(returncode=1, stdout="", stderr=str(exc))

            last = probe(lambda: self.root("id", timeout=6))
            if self._root_result_is_uid0(last):
                if attempt > 1:
                    self.log(f"模拟器 Root 命令已就绪：第{attempt}次探测（{self._su_path}）")
                return last
            shell = probe(lambda: self._run_adb(["-s", self.serial, "shell", "id"], timeout=5))
            if self._root_result_is_uid0(shell):
                self._adb_shell_is_root = True
                self.log("ADB Shell 已具有 Root 权限，直接使用当前实例的 Root Shell")
                return shell
            for path in ROOT_SU_PATHS:
                result = probe(lambda: self._run_root("id", timeout=6, su_path=path))
                if self._root_result_is_uid0(result):
                    self._su_path = path
                    self.log(f"模拟器 Root 命令已就绪：第{attempt}次探测（{path}）")
                    return result
            if attempt < ROOT_PROBE_ATTEMPTS:
                if attempt == 1:
                    self.log("若 MuMu 15 已开启 Root，请在 KernelSU 的超级用户中显示系统应用，"
                             "允许 Shell（com.android.shell，UID 2000）获取 Root 后重试")
                self.log(
                    f"等待模拟器 Root 命令可用：第{attempt}/{ROOT_PROBE_ATTEMPTS}次探测失败，"
                    f"{ROOT_PROBE_INTERVAL_SECONDS:.0f}秒后重试"
                )
                time.sleep(ROOT_PROBE_INTERVAL_SECONDS)
        return last

    def _root_failure_detail(self, result) -> str:
        """Return a short non-sensitive diagnosis for the final Root failure."""
        detail = " ".join(
            str(x or "").strip()
            for x in (
                getattr(result, "stdout", ""),
                getattr(result, "stderr", ""),
            )
            if str(x or "").strip()
        )
        try:
            shell = self._run_adb(["-s", self.serial, "shell", "id"], timeout=5)
            shell_id = " ".join(
                str(x or "").strip()
                for x in (getattr(shell, "stdout", ""), getattr(shell, "stderr", ""))
                if str(x or "").strip()
            )
            if shell_id:
                detail += ("；ADB shell=" if detail else "ADB shell=") + shell_id
        except AdbTransportError:
            raise
        except Exception:
            pass
        return detail[-500:]

    def verify(self, ca_path: Path) -> bool:
        public = Path(ca_path).read_bytes()
        fp, subject = certificate_fingerprint(public), certificate_subject_hash(public)
        # Check init and every existing game process, not just adbd's namespace.
        probe = self._check_adb_transport(self.root("pidof com.bilibili.priconne", timeout=5))
        pids = ["1"] + [p for p in (probe.stdout or "").split() if p.isdigit()]
        for pid in pids:
            result = self.root(f"nsenter -t {pid} -m -- sh -c " + shlex.quote(
                f"for d in /system/etc/security/cacerts /apex/com.android.conscrypt/cacerts; do "
                f"if [ -d \"$d\" ]; then echo TRUST_STORE; cat \"$d/{subject}\".* 2>/dev/null; fi; done"),
                timeout=6, binary=True)
            self._check_adb_transport(result)
            # Android 14 needs BOTH stores when both exist. Split the public PEMs,
            # then compare exact certificate identities; filenames alone are insufficient.
            stores = (result.stdout or b"").split(b"TRUST_STORE")[1:]
            if result.returncode or not stores:
                return False
            for store in stores:
                certificates = re.findall(b"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", store, re.S)
                matches = False
                for cert in certificates:
                    try:
                        if certificate_fingerprint(cert) == fp:
                            matches = True
                            break
                    except ValueError:
                        continue
                if not matches:
                    return False
        return True

    def install(self, ca_path: Path) -> CertificateInstallResult:
        public = Path(ca_path).read_bytes()
        fp, subject = certificate_fingerprint(public), certificate_subject_hash(public)
        root_check = self._wait_for_root()
        if not self._root_result_is_uid0(root_check):
            detail = self._root_failure_detail(root_check)
            suffix = f"；诊断={detail}" if detail else ""
            raise CertificateError(
                "当前 ADB Shell 无法取得 Root 权限，无法恢复系统 CA；"
                "请确认当前实例已开启 Root 权限；若已开启，请在 KernelSU 等 Root 管理器的"
                "超级用户中显示系统应用，允许 Shell（com.android.shell，UID 2000）获取 Root 后重试；"
                f"当前设备={self.serial}" + suffix
            )
        existing = self.verify(ca_path)
        # Stage only public material in a unique directory owned by ADB shell.
        staging = f"/data/local/tmp/liming-ca-{uuid.uuid4().hex}"
        self._run_adb(["-s", self.serial, "shell", "mkdir", "-m", "700", staging], timeout=6)
        transport_failed = False
        try:
            with tempfile.TemporaryDirectory(prefix="liming-ca-") as directory:
                local = Path(directory)
                (local / "ca.pem").write_bytes(public)
                (local / "restore.sh").write_text(ca_restore_script(fp, subject), encoding="utf-8", newline="\n")
                for name in ("ca.pem", "restore.sh"):
                    result = self._run_adb(["-s", self.serial, "push", str(local / name), f"{staging}/{name}"], timeout=12)
                    if result.returncode:
                        raise CertificateError("证书恢复文件传输失败")
            staged_name = uuid.uuid4().hex
            remote_cert = f"{ANDROID_CA_ROOT}/ca-{staged_name}.new"
            remote_script = f"{ANDROID_CA_ROOT}/restore-{staged_name}.new"
            command = (f"mkdir -p {ANDROID_CA_ROOT} && chown 0:0 {ANDROID_CA_ROOT} && chmod 755 {ANDROID_CA_ROOT} && "
                       f"cp {staging}/ca.pem {remote_cert} && "
                       f"cp {staging}/restore.sh {remote_script} && "
                       f"chown 0:0 {remote_cert} {remote_script} && "
                       f"chmod 644 {remote_cert} && chmod 700 {remote_script} && "
                       f"mv {remote_cert} {ANDROID_CA_ROOT}/{fp}.pem && "
                       f"mv {remote_script} {ANDROID_CA_ROOT}/restore.sh && "
                       f"/system/bin/sh {ANDROID_CA_ROOT}/restore.sh")
            mount_master = self._detect_mount_master()
            if mount_master:
                self.log(f"系统 CA 恢复使用全局挂载命名空间：su {mount_master}")
            else:
                self.log("系统 CA 恢复未找到全局挂载命名空间选项，继续使用 Root 当前命名空间")
            restored = self.root_global(command, timeout=40)
            self._check_adb_transport(restored)
            if restored.returncode or not self.verify(ca_path):
                raise CertificateError("系统 CA 恢复后指纹校验失败：" + str(restored.stderr or restored.stdout or "")[-600:])
        except AdbTransportError:
            transport_failed = True
            raise
        finally:
            # There is no reachable staging area during a transport outage.
            # Stop issuing commands and preserve the original offline error.
            if not transport_failed:
                self._run_adb(["-s", self.serial, "shell", "rm", "-f", f"{staging}/ca.pem", f"{staging}/restore.sh"], timeout=6)
                self._run_adb(["-s", self.serial, "shell", "rmdir", staging], timeout=6)
        self.log(f"系统 CA 指纹已校验：{fp[:16]}；" + ("复用原证书" if existing else "已恢复系统信任"))
        return CertificateInstallResult(fp, not existing)


