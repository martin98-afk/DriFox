# -*- coding: utf-8 -*-
"""OAuth 服务商插件共用工具（纯标准库）。

文件名以下划线开头：provider loader 会跳过（不当作服务商定义加载），由各
OAuth provider 文件按路径显式 ``compile`` 加载，规避 SourceFileLoader 的
.pyc 秒级 mtime 缓存坑（与 _opencode_oauth.py 同模式）。

提供：PKCE 生成、JSON/表单请求、本地一次性回调服务器、剪贴板、凭据缓存、
JWT 载荷解析、可中断等待。
"""

import base64
import hashlib
import http.server
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_TIMEOUT = 30.0
_SSL_CONTEXT = None


class OAuthTransportError(RuntimeError):
    """区分代理尚未建连与已发出、结果未知的请求，便于调用方决定能否重试。"""

    def __init__(self, url, cause):
        import socket

        super().__init__(f"{url} 请求异常：{cause}")
        reason = getattr(cause, "reason", cause)
        self.tunnel_status = 0
        prefix = "Tunnel connection failed: "
        if str(reason).startswith(prefix):
            status = str(reason)[len(prefix) :].split(" ", 1)[0]
            if status.isdigit() and len(status) == 3:
                self.tunnel_status = int(status)
        self.transient = self.tunnel_status in (502, 503, 504) or isinstance(
            reason, (ConnectionError, TimeoutError, socket.gaierror)
        )


class OAuthCancelled(RuntimeError):
    """用户在界面主动中止登录（区别于超时与服务端报错）。"""


def ssl_context():
    """系统证书链 SSLContext（信任 macOS 钥匙串/Windows 证书存储）；不可用回退 None。"""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        try:
            import ssl

            import truststore

            _SSL_CONTEXT = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:
            _SSL_CONTEXT = False
    return _SSL_CONTEXT or None


def request_json(
    url,
    *,
    method="POST",
    json_body=None,
    form_body=None,
    headers=None,
    timeout=DEFAULT_TIMEOUT,
    allow_error=False,
):
    """发请求并解析 JSON。返回 ``(status, body)``。

    -- allow_error=False 时非 2xx 直接抛 RuntimeError（带截断原文，绝不带凭据）；
    -- allow_error=True 时 4xx/5xx 也返回 ``(status, body_or_text)`` 供轮询分支判读。
    """
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "DriFox/1.0"}
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    elif form_body is not None:
        data = urllib.parse.urlencode(form_body).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status = e.code
        raw = e.read().decode("utf-8", "replace")
        if not allow_error:
            raise RuntimeError(f"{url} HTTP {e.code}: {raw[:200]}") from e
    except OSError as e:
        raise OAuthTransportError(url, e) from e
    try:
        return status, json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return status, raw


def pkce_pair():
    """PKCE：S256。返回 ``(verifier, challenge)``（base64url 无填充）。"""
    verifier = base64.urlsafe_b64encode(_random_bytes(48)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _random_bytes(n):
    import secrets

    return secrets.token_bytes(n)


def copy_to_clipboard(text):
    """跨平台剪贴板（windows clip.exe 需 UTF-16 带 BOM，否则静默失败）。"""
    import subprocess

    for cmd, data in (
        (["clip"], text.encode("utf-16")),
        (["pbcopy"], text.encode("utf-8")),
        (["xclip", "-selection", "clipboard"], text.encode("utf-8")),
        (["wl-copy"], text.encode("utf-8")),
    ):
        try:
            subprocess.run(cmd, input=data, check=True, timeout=5)
            return True
        except Exception:
            continue
    return False


def open_browser(url):
    """打开授权页：优先走宿主浏览器打开能力，不可用时回退系统浏览器。

    失败不抛（用户可手动复制 URL）。
    """
    try:
        from drifox_zero.sdk import caps_for

        handler = caps_for("browser.open", plugin="system-providers", surface="ui")
        if handler is not None and handler(url):
            return True
    except Exception:
        pass
    try:
        import webbrowser

        return bool(webbrowser.open(url))
    except Exception:
        return False


def jwt_payload(token):
    """JWT 载荷（不验签，仅读取服务端签发的声明）。解析失败返回空 dict。"""
    parts = str(token or "").split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}


# ── 凭据缓存（磁盘为准，目录 <app_data>/<name>/cache/<sha1>.json）─────────


def cache_dir(name):
    from drifox_zero.sdk import get_app_data_dir

    return get_app_data_dir() / f"{name}_oauth" / "cache"


def _cache(name):
    from drifox_zero.sdk import OAuthCache

    return OAuthCache(f"{name}_oauth", directory=cache_dir(name))


def _cache_path(name, api_key):
    return _cache(name).path(api_key)


def cache_get(name, api_key):
    return _cache(name).get(api_key)


def cache_put(name, api_key, **fields):
    return _cache(name).put(api_key, **fields)


class RefreshError(RuntimeError):
    """可安全写入日志的续期错误。"""

    def __init__(self, message, *, terminal=False):
        super().__init__(message)
        self.terminal = terminal


def refresh_error(provider, status, data):
    """只报告已知错误标识，服务端的原文可能包含用户凭据。"""
    code = data.get("error") if isinstance(data, dict) else None
    if isinstance(code, dict):
        code = code.get("code") or code.get("type")
    known = (
        "invalid_grant", "invalid_client", "invalid_token", "access_denied", "refresh_token_reused",
        "refresh_token_expired", "refresh_token_invalidated", "refresh_token_revoked", "invalid_refresh_token",
    )
    detail = f"（{code}）" if code in known else ""
    hint = "请重新登录" if status in (400, 401, 403) else "请稍后重试"
    terminal = code in ("refresh_token_reused", "refresh_token_expired", "refresh_token_invalidated", "refresh_token_revoked")
    return RefreshError(f"{provider} 令牌刷新失败：HTTP {status}{detail}，{hint}", terminal=terminal)


def fresh(entry, skew):
    # 短有效期服务商不能被固定 5 分钟提前量推入每次请求都刷新的状态。
    expires = entry.get("expires_at") or 0
    lifetime = max(0, expires - (entry.get("issued_at") or 0))
    return bool(entry.get("access_token")) and expires > time.time() + min(skew, lifetime / 4)


def session(name, config, refresh, skew, *, force=False):
    """一次登录一个续期事务。排队者复读磁盘，响应头、用量、模型列表共用结果。"""
    key = str((config or {}).get("API_KEY") or "").strip()
    if not key:
        return {}
    store = _cache(name)
    if not force:
        entry = store.get(key)
        if fresh(entry, skew):
            return entry
    with store.locked(key):
        entry = store.get(key)
        now = time.time()
        if fresh(entry, skew) and (not force or now - entry.get("issued_at", 0) < 10):
            return entry
        # 一次失败不应因多个动态头、401 重试及后台用量查询反复消费同一续期令牌。
        if entry.get("transferred"):
            raise RefreshError("本次授权已经保存，请使用已保存的供应商配置")
        if entry.get("refresh_denied"):
            if not force and fresh(entry, 0):
                return entry
            raise RefreshError("此登录已不能续期，请重新登录", terminal=True)
        if entry.get("retry_after", 0) > now:
            if not force and fresh(entry, 0):
                return entry
            raise RefreshError("上次续期失败，稍后自动重试")
        try:
            return refresh(key, store, entry)
        except RuntimeError as exc:
            if isinstance(exc, RefreshError) and exc.terminal:
                entry = store.put(key, refresh_denied=True)
            else:
                store.put(key, retry_after=time.time() + (60 if isinstance(exc, RefreshError) else 10))
            if not force and fresh(entry, 0):
                return entry
            raise


def force_refresh(name, config, refresh, skew):
    from loguru import logger

    try:
        return bool(session(name, config, refresh, skew, force=True).get("access_token"))
    except Exception as exc:
        reason = str(exc) if isinstance(exc, RefreshError) else type(exc).__name__
        logger.warning(f"[{name} OAuth] 401 后续期失败：{reason}")
        return False


def interruptible_sleep(seconds, cancel_event=None):
    """可中断等待：cancel_event 置位立即抛 OAuthCancelled。"""
    if cancel_event is None:
        time.sleep(seconds)
        return
    if cancel_event.wait(seconds):
        raise OAuthCancelled("登录已中止")


# ── 本地一次性 OAuth 回调服务器 ─────────────────────────────────────


class CallbackServer:
    """127.0.0.1 上的单次回调监听：等浏览器把 ?code=... 带回来。

    用法::

        server = CallbackServer(path_prefix="/callback", port=53692)
        ... 用 server.redirect_uri 构造 authorize URL 并打开浏览器 ...
        params = server.wait(280, cancel_event)
        server.close()
    """

    def __init__(self, path_prefix="/callback", port=0, host="127.0.0.1", redirect_host="localhost"):
        self._path_prefix = path_prefix
        self._params = {}
        self._event = threading.Event()
        outer = self
        prefix = path_prefix

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 —— 标准库约定
                parsed = urllib.parse.urlparse(self.path)
                if not parsed.path.startswith(prefix):
                    self.send_response(404)
                    self.end_headers()
                    return
                outer._params = {
                    k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()
                }
                # 此时只收到回调，账号是否可用还取决于后续校验与换取凭据。
                if outer._params.get("error") == "access_denied":
                    title, detail = "未授予访问权限", "此次登录未完成。可以关闭此页，回到 DriFox 重新授权。"
                elif outer._params.get("error") or not outer._params.get("code"):
                    title, detail = "登录未完成", "未收到有效授权码。请回到 DriFox 查看原因并重试。"
                else:
                    title, detail = "已收到授权码", "请回到 DriFox 查看登录结果。此页面可以关闭。"
                body = (
                    '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1">'
                    f'<title>DriFox · {title}</title><style>'
                    ':root{color-scheme:light dark}body{margin:0;display:grid;place-items:center;min-height:100vh;'
                    'font:16px/1.6 system-ui,sans-serif}main{padding:32px;max-width:28em}'
                    'strong{color:#e36b29}h1{font-size:24px;margin:12px 0}p{margin:0}</style>'
                    f'<main><strong>DriFox</strong><h1>{title}</h1><p>{detail}</p></main></html>'
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                outer._event.set()

            def log_message(self, *args):
                return

        self._server = http.server.ThreadingHTTPServer((host, port), _Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True
        )
        self._thread.start()
        actual_port = self._server.server_address[1]
        self.redirect_uri = f"http://{redirect_host}:{actual_port}{path_prefix}"

    def wait(self, timeout_sec=280.0, cancel_event=None):
        """等回调；超时抛 RuntimeError，中止抛 OAuthCancelled。"""
        deadline = time.time() + float(timeout_sec)
        while time.time() < deadline:
            if self._event.wait(0.25):
                return dict(self._params)
            if cancel_event is not None and cancel_event.is_set():
                raise OAuthCancelled("登录已中止")
        raise RuntimeError("登录超时：未收到授权回调，请重新登录")

    def close(self):
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            pass
