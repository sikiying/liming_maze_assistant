"""Read-only, bounded full-history downloads for the local battle analyzer.

Completed pages are committed by ``store.import_records``. A failed or cancelled
download can therefore be retried from the beginning; the store deduplicates it.
Only the new snapshot export API is accepted, so older dashboard APIs cannot
silently turn a full synchronization into a download of the latest 1,000 rows.
"""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


PAGE_SIZE = 500
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
REQUEST_TIMEOUT = 30
_MAX_PAGES = 1_000_000
_MAX_INTEGER = 9223372036854775807
_UPGRADE_MESSAGE = "服务器尚不支持全量同步，请升级服务端或导入 battle_records.sqlite3"


class SyncError(RuntimeError):
    """A safe, user-facing synchronization failure."""


class SyncCancelled(SyncError):
    """The caller requested cancellation; already imported pages are retained."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # urllib normally copies custom headers, including X-API-Key, when it
        # follows a redirect. Refuse every redirect before sending another GET.
        return None


def _export_url(base_url: str) -> str:
    invalid = "服务器地址无效：请填写 http(s) 根地址、/api/records 或 /api/records/export"
    if not isinstance(base_url, str):
        raise SyncError(invalid)
    base_url = base_url.strip()
    if (not base_url or any(ord(char) <= 32 or ord(char) == 127 for char in base_url)
            or "\\" in base_url or "?" in base_url or "#" in base_url):
        raise SyncError(invalid)
    try:
        parts = urlsplit(base_url)
        port = parts.port  # Validate malformed, negative and out-of-range ports.
        if (parts.scheme.lower() not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None
                or port == 0 or parts.path not in (
                    "", "/", "/api/records", "/api/records/",
                    "/api/records/export", "/api/records/export/")):
            raise ValueError
    except (ValueError, TypeError):
        raise SyncError(invalid) from None
    return urlunsplit((parts.scheme.lower(), parts.netloc, "/api/records/export", "", ""))


def _check_cancel(cancel):
    if cancel is not None and cancel():
        raise SyncCancelled("已取消同步，已导入的记录已保留，可稍后重试。")


def _get_page(opener, url, token, cancel):
    headers = {"Accept": "application/json"}
    if token:
        headers["X-API-Key"] = token
    _check_cancel(cancel)
    try:
        with opener.open(Request(url, headers=headers), timeout=REQUEST_TIMEOUT) as response:
            declared_size = response.headers.get("Content-Length")
            if declared_size is not None:
                try:
                    declared_size = int(declared_size)
                except (TypeError, ValueError):
                    raise SyncError("服务器返回了无效的响应长度。") from None
                if not 0 <= declared_size <= MAX_RESPONSE_BYTES:
                    raise SyncError("服务器单页响应过大，已停止同步。")
            chunks, size = [], 0
            while True:
                _check_cancel(cancel)
                chunk = response.read(min(64 * 1024, MAX_RESPONSE_BYTES - size + 1))
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    raise SyncError("服务器单页响应过大，已停止同步。")
                chunks.append(chunk)
            _check_cancel(cancel)
    except HTTPError as error:
        code = error.code
        error.close()
        if code == 401:
            raise SyncError("服务器认证失败（401），请检查访问令牌。") from None
        if code == 403:
            raise SyncError("服务器拒绝访问（403），请检查访问令牌和读取权限。") from None
        if code in (404, 405):
            raise SyncError(_UPGRADE_MESSAGE) from None
        if 300 <= code < 400:
            raise SyncError("服务器返回了重定向，已停止同步；请填写实际服务器地址。") from None
        raise SyncError(f"服务器请求失败（HTTP {code}），请稍后重试。") from None
    except (URLError, OSError, ValueError, UnicodeError):
        # Exception text can contain a URL, proxy credentials or a token. Keep
        # transport failures useful without echoing that untrusted detail.
        raise SyncError("无法连接服务器或请求超时，请检查地址和网络后重试。") from None
    try:
        return json.loads(b"".join(chunks).decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError):
        raise SyncError("服务器返回的内容不是有效的 JSON 数据。") from None


def _integer(value):
    return type(value) is int and 0 <= value <= _MAX_INTEGER


def _validate_page(payload, after, snapshot, total, seen):
    required = {"records", "count", "nextCursor", "hasMore", "snapshot", "total"}
    if not isinstance(payload, dict):
        raise SyncError("服务器分页响应格式无效，已停止同步。")
    if not required.issubset(payload):
        raise SyncError(_UPGRADE_MESSAGE)
    records = payload["records"]
    if (not isinstance(records, list) or len(records) > PAGE_SIZE
            or not _integer(payload["count"]) or payload["count"] != len(records)
            or not _integer(payload["nextCursor"])
            or not _integer(payload["snapshot"]) or not _integer(payload["total"])
            or type(payload["hasMore"]) is not bool):
        raise SyncError("服务器分页响应格式无效，已停止同步。")
    current_snapshot, current_total = payload["snapshot"], payload["total"]
    cursor, has_more = payload["nextCursor"], payload["hasMore"]
    if snapshot is not None and current_snapshot != snapshot:
        raise SyncError("服务器同步快照发生变化，已停止同步，请重试。")
    if total is not None and current_total != total:
        raise SyncError("服务器同步记录总数发生变化，已停止同步，请重试。")
    if (not after <= cursor <= current_snapshot
            or ((records or has_more) and cursor <= after)
            or (has_more and cursor >= current_snapshot)
            or (not has_more and cursor != current_snapshot)
            or seen + len(records) > current_total
            or (has_more and seen + len(records) >= current_total)):
        raise SyncError("服务器分页游标或记录总数异常，已停止同步。")
    return records, cursor, has_more, current_snapshot, current_total


def sync_server(store, base_url: str, token: str = "", progress=None, cancel=None) -> dict:
    """Fetch a server snapshot into an AnalysisStore and return import counts.

    ``progress`` receives human-readable messages. ``cancel`` is an optional
    zero-argument predicate; true raises :class:`SyncCancelled`. Network and
    protocol failures raise :class:`SyncError` without exposing credentials.
    This function does not write to the remote server or mutate its records.
    """
    endpoint = _export_url(base_url)
    if (not isinstance(token, str) or len(token) > 8192
            or any(ord(char) < 32 or ord(char) == 127 or ord(char) > 255 for char in token)):
        raise SyncError("访问令牌格式无效，请重新填写。")
    token = token.strip()
    opener = build_opener(_NoRedirect())
    totals = {"seen": 0, "imported": 0, "duplicates": 0, "invalid": 0,
              "snapshot": None, "total": None}
    after, pages = 0, 0
    if progress is not None:
        progress("正在连接服务器，读取全量通关记录……")
    while True:
        _check_cancel(cancel)
        params = {"after": after, "limit": PAGE_SIZE}
        if totals["snapshot"] is not None:
            params["until"] = totals["snapshot"]
        payload = _get_page(opener, endpoint + "?" + urlencode(params), token, cancel)
        records, cursor, has_more, snapshot, total = _validate_page(
            payload, after, totals["snapshot"], totals["total"], totals["seen"])
        pages += 1
        if pages > min(max(total, 1), _MAX_PAGES):
            raise SyncError("服务器分页次数异常，已停止同步。")
        _check_cancel(cancel)
        result = store.import_records(records)
        totals["seen"] += len(records)
        for key in ("imported", "duplicates", "invalid"):
            value = result.get(key) if isinstance(result, dict) else None
            if not _integer(value):
                raise SyncError("本地记录导入统计无效，已停止同步。")
            totals[key] += value
        totals["snapshot"], totals["total"] = snapshot, total
        if progress is not None:
            progress(f"已读取 {totals['seen']} / {total} 条记录，新增 {totals['imported']} 条，"
                     f"重复 {totals['duplicates']} 条，无效 {totals['invalid']} 条。")
        _check_cancel(cancel)
        if not has_more:
            return totals
        if pages >= min(max(total, 1), _MAX_PAGES):
            raise SyncError("服务器分页次数异常，已停止同步。")
        after = cursor
