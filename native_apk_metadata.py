"""Read an installed APK's public signing certificate without Android unzip.

ZipFile seeks directly to the central directory and selected certificate.  The
remote reader uses bounded, aligned dd reads; it never pulls the entire APK.
"""
from __future__ import annotations

import hashlib
import io
import re
import shlex
import zipfile


class ApkMetadataError(ValueError):
    pass


class _RemoteApk(io.RawIOBase):
    BLOCK_SIZE = 4096
    MAX_READ = 16 * 1024 * 1024
    MAX_TRANSFER = 20 * 1024 * 1024

    def __init__(self, shell, path: str, size: int):
        super().__init__()
        self._shell = shell
        self._path = path
        self._size = size
        self._pos = 0
        self._cache_start = 0
        self._cache = b""
        self.transferred = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, offset, whence=io.SEEK_SET):
        if whence not in (io.SEEK_SET, io.SEEK_CUR, io.SEEK_END):
            raise ValueError("invalid seek origin")
        base = (0, self._pos, self._size)[whence]
        position = base + offset
        if position < 0:
            raise ValueError("negative APK seek")
        self._pos = position
        return position

    def read(self, size=-1):
        remaining = max(0, self._size - self._pos)
        size = remaining if size is None or size < 0 else min(size, remaining)
        if size > self.MAX_READ:
            raise ApkMetadataError("APK 目录超过读取上限，已停止读取")
        if not size:
            return b""
        end = self._pos + size
        if not (self._cache_start <= self._pos and
                end <= self._cache_start + len(self._cache)):
            start_block = self._pos // self.BLOCK_SIZE
            end_block = (end + self.BLOCK_SIZE - 1) // self.BLOCK_SIZE
            start = start_block * self.BLOCK_SIZE
            expected = min(end_block * self.BLOCK_SIZE, self._size) - start
            if self.transferred + expected > self.MAX_TRANSFER:
                raise ApkMetadataError("APK 元数据累计读取超过上限，已停止读取")
            raw = self._shell(
                f"dd if={shlex.quote(self._path)} bs={self.BLOCK_SIZE} "
                # adb exec-out can merge remote stderr into the binary stream.
                f"skip={start_block} count={end_block - start_block} 2>/dev/null",
                binary=True, stage="读取 APK 签名片段")
            if not isinstance(raw, bytes) or len(raw) != expected:
                raise ApkMetadataError("APK 签名片段读取不完整，请确认模拟器连接和游戏安装状态")
            self._cache_start, self._cache = start, raw
            self.transferred += len(raw)
        offset = self._pos - self._cache_start
        data = self._cache[offset:offset + size]
        self._pos = end
        return data


def read_apk_signing_digest(shell, path: str) -> tuple[str, int]:
    """Return the same first PKCS#7 certificate MD5 used by the official SDK."""
    if not path.startswith("/data/app/") or not path.endswith("/base.apk"):
        raise ApkMetadataError("无法确定已安装游戏 APK 的位置")
    text = shell("stat -c %s " + shlex.quote(path), stage="读取 APK 文件长度").strip()
    if not re.fullmatch(r"[0-9]+", text) or int(text) < 22:
        raise ApkMetadataError("无法读取已安装游戏 APK 的文件长度")
    from cryptography.hazmat.primitives.serialization import Encoding, pkcs7

    try:
        with _RemoteApk(shell, path, int(text)) as remote:
            with zipfile.ZipFile(remote) as archive:
                certificate = next((entry for entry in archive.infolist()
                    if re.fullmatch(r"META-INF/[^/]+\.(?:RSA|DSA|EC)", entry.filename, re.I)), None)
                if certificate is None:
                    raise ApkMetadataError("无法读取游戏公开签名，请使用官方国服客户端")
                if (certificate.file_size > 1024 * 1024 or
                        certificate.compress_size > 1024 * 1024):
                    raise ApkMetadataError("APK 公开签名文件超过读取上限")
                if certificate.flag_bits & 1 or certificate.compress_type not in (
                        zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ApkMetadataError("APK 公开签名文件格式不受支持")
                raw = archive.read(certificate)
            transferred = remote.transferred
        certificates = pkcs7.load_der_pkcs7_certificates(raw)
        if not certificates:
            raise ApkMetadataError("游戏签名为空")
        digest = hashlib.md5(certificates[0].public_bytes(Encoding.DER)).hexdigest()
    except ApkMetadataError:
        raise
    except (zipfile.BadZipFile, ValueError, NotImplementedError) as exc:
        raise ApkMetadataError("无法解析游戏 APK 的公开签名，请确认官方客户端安装完整") from exc
    return digest, transferred
