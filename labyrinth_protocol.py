"""Decode JSON or encrypted Princess Connect API bodies.

The HTTP body may be Base64 text or the underlying binary packet. The final
32 bytes are the per-request AES-256 key and the preceding bytes are AES-CBC
ciphertext. The decrypted payload is PKCS#7 padded MessagePack.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import json
import re
import zlib
from typing import Any, Union


PCR_API_IV = b"7Fk9Lm3Np8Qr4Sv2"
_BASE64_BYTES = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="
)


class LabyrinthProtocolError(ValueError):
    """The captured body is not a supported game API response."""


def _looks_like_encrypted_blob(data: bytes) -> bool:
    if len(data) < 48 or (len(data) - 32) % 16:
        return False
    key = data[-32:]
    # Game requests use a printable 32-byte key which is not necessarily hex.
    # A raw packet must also contain binary ciphertext; otherwise a Base64
    # string could be mistaken for the already decoded packet.
    return (all(32 <= value <= 126 for value in key)
            and any(value not in _BASE64_BYTES for value in data[:-32]))


def _extract_base64_text(data: bytes) -> bytes:
    stripped = data.strip().lstrip(b"\xef\xbb\xbf")
    if stripped.startswith(b'"') and stripped.endswith(b'"'):
        try:
            value = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            value = None
        if isinstance(value, str):
            stripped = value.encode("ascii", errors="strict")

    # A few HTTP capture layers wrap the body in a small JSON object instead
    # of preserving the original text body.  Accept the common body/data/
    # payload keys while keeping the actual encrypted packet validation below.
    if stripped.startswith(b"{") and stripped.endswith(b"}"):
        try:
            wrapper = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            wrapper = None
        if isinstance(wrapper, dict):
            for key in ("body", "data", "payload", "response"):
                value = wrapper.get(key)
                if isinstance(value, str):
                    stripped = value.encode("ascii", errors="strict")
                    break

    # Accept a Raw/Raw2 export containing HTTP headers followed by the body.
    if stripped.startswith(b"HTTP/") or re.match(rb"^[A-Z]+ \S+ HTTP/", stripped):
        for separator in (b"\r\n\r\n", b"\n\n"):
            if separator in stripped:
                stripped = stripped.split(separator, 1)[-1].strip()
                break

    compact = b"".join(stripped.split())
    if not compact:
        raise LabyrinthProtocolError("接口内容不是有效的 Base64 接口包")
    # URL-safe Base64 occasionally appears in proxy exports.  Normalize it
    # before strict validation and restore omitted padding when possible.
    compact = compact.replace(b"-", b"+").replace(b"_", b"/")
    if any(value not in _BASE64_BYTES for value in compact):
        raise LabyrinthProtocolError("接口内容不是有效的 Base64 接口包")
    return compact


def extract_encrypted_blob(body: Union[str, bytes, bytearray, memoryview]) -> bytes:
    """Return ciphertext+key from either the HTTP Base64 body or decoded bytes."""

    if isinstance(body, str):
        raw = body.encode("utf-8")
    elif isinstance(body, (bytes, bytearray, memoryview)):
        raw = bytes(body)
    else:
        raise TypeError("接口包必须是文本或字节数据")

    variants = [raw]
    # mitmproxy normally exposes the decoded body through ``content``, but
    # some capture layers hand the addon a still-compressed response.  Try
    # gzip and zlib once before applying the PCR wrapper checks.
    for decoder in (gzip.decompress, zlib.decompress):
        try:
            unpacked = decoder(raw)
        except Exception:
            continue
        if unpacked not in variants:
            variants.append(unpacked)

    last_error = None
    for variant in variants:
        # Decode textual wrappers first. A line-wrapped Base64 body can have
        # an AES-compatible length and printable tail without being binary.
        try:
            encoded = _extract_base64_text(variant)
            encoded += b"=" * ((-len(encoded)) % 4)
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            last_error = exc
        else:
            if _looks_like_encrypted_blob(decoded):
                return decoded
            last_error = LabyrinthProtocolError("接口包长度或末尾密钥格式不符合 autopcr 协议")
        # Do not strip the raw bytes first: valid ciphertext can start/end in
        # a whitespace byte. Text exports are retried with outer whitespace.
        for direct in (variant, variant.strip()):
            if _looks_like_encrypted_blob(direct):
                return direct
    if last_error is None:
        last_error = LabyrinthProtocolError("接口 Base64 包解码失败")
    if isinstance(last_error, LabyrinthProtocolError):
        raise last_error
    raise LabyrinthProtocolError("接口 Base64 包解码失败") from last_error


def decode_pcr_api_body(body: Union[str, bytes, bytearray, memoryview]) -> Any:
    """Decode a JSON response or decrypt its PCR MessagePack HTTP body."""

    if isinstance(body, str):
        raw = body.encode("utf-8")
    elif isinstance(body, (bytes, bytearray, memoryview)):
        raw = bytes(body)
    else:
        raise TypeError("接口包必须是文本或字节数据")
    variants = [raw]
    if raw.startswith(b"\x1f\x8b") or raw.startswith((b"\x78\x01", b"\x78\x9c", b"\x78\xda")):
        for decoder in (gzip.decompress, zlib.decompress):
            try:
                variants.append(decoder(raw))
            except Exception:
                pass
    for variant in variants:
        stripped = variant.strip().lstrip(b"\xef\xbb\xbf")
        if not stripped.startswith(b"{"):
            continue
        try:
            value = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(value, dict) and (
                isinstance(value.get("data"), dict)
                or isinstance(value.get("status"), dict)
                or "map_list" in value):
            return value
        # JSON wrappers whose body/data contains a Base64 string continue
        # through the encrypted-packet validation below.

    try:
        from Crypto.Cipher import AES  # type: ignore
    except ImportError as exc:
        raise LabyrinthProtocolError(
            "缺少 pycryptodome，无法解密接口包"
        ) from exc

    try:
        import msgpack  # type: ignore
    except ImportError as exc:
        raise LabyrinthProtocolError(
            "缺少 msgpack，无法解析解密后的接口包"
        ) from exc

    encrypted = extract_encrypted_blob(body)
    key = encrypted[-32:]
    ciphertext = encrypted[:-32]
    plaintext = AES.new(key, AES.MODE_CBC, PCR_API_IV).decrypt(ciphertext)

    if not plaintext:
        raise LabyrinthProtocolError("接口包解密结果为空")
    padding = plaintext[-1]
    if not 1 <= padding <= 16 or plaintext[-padding:] != bytes([padding]) * padding:
        raise LabyrinthProtocolError("接口包解密失败：PKCS#7 填充无效")

    try:
        return msgpack.unpackb(
            plaintext[:-padding],
            raw=False,
            strict_map_key=False,
        )
    except Exception as exc:
        raise LabyrinthProtocolError(
            "接口包已解密，但 MessagePack 解析失败"
        ) from exc
