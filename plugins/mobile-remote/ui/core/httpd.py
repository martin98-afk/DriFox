# -*- coding: utf-8 -*-
"""HTTP + SSE 服务端（仅标准库）。

- 静态：``/``、``/manifest.webmanifest``、``/sw.js``、``/icon.svg``（免鉴权，不含设备凭证）
- 配对：``GET /api/pairing`` 查询方式，``POST /api/pair`` 校验后签发设备凭证
- 状态：``GET /api/state``、``GET /api/history``、``GET /api/events``（SSE）
- 动作：``POST /api/send``、``/api/send-new``、``/api/send-new-files``、``/api/interrupt``、
  ``/api/session/select``、``/api/permission``、``/api/question``

鉴权：``Authorization: Bearer <token>`` 或查询参数 ``token``（EventSource 不能带自定义头）。
"""

from __future__ import annotations

import gzip
import hashlib
import ipaddress
import json
import queue
import socket
import threading
import time
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import parse_qs, urlparse

from .bridge import change_model, model_choices, session_effort, user_message_action
from .bridge import focus_session, history_page, projects, sidebar_data, sidebar_script, start_session
from .bridge import interrupt as _interrupt
from .bridge import windows as _windows
from .bridge import permission_answer as _permission_answer
from .bridge import question_answer as _question_answer
from .bridge import select_session as _select_session
from .bridge import send as _send_message
from .bridge import steer as _steer
from .bridge import DEFAULT_TAIL, snapshot
from .files import handle_files
from .uploads import MAX_BYTES, UploadError, send_files

PLUGIN_NAME = "mobile-remote"
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
SSE_HEARTBEAT = 15.0
MAX_BODY = 256 * 1024
MAX_FILE_BODY = (MAX_BYTES + 2) // 3 * 4 + MAX_BODY

_STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/files.js": ("files.js", "application/javascript; charset=utf-8"),
    "/files.css": ("files.css", "text/css; charset=utf-8"),
    "/chat.js": ("chat.js", "application/javascript; charset=utf-8"),
    "/pair.js": ("pair.js", "application/javascript; charset=utf-8"),
    "/work.js": ("work.js", "application/javascript; charset=utf-8"),
    "/chat.css": ("chat.css", "text/css; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/sw.js": ("sw.js", "application/javascript; charset=utf-8"),
    "/fox.png": ("fox.png", "image/png"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}


@lru_cache(maxsize=12)
def _compressed_asset(body: bytes) -> bytes:
    # Only public static assets; never compress credentials or private chat responses.
    return gzip.compress(body, compresslevel=4, mtime=0)


def _accepts_gzip(value: str) -> bool:
    wildcard = False
    for item in value.lower().split(","):
        parts = [part.strip() for part in item.split(";")]
        quality = 1.0
        for param in parts[1:]:
            if param.startswith("q="):
                try:
                    quality = float(param[2:])
                except ValueError:
                    quality = 0.0
        if parts[0] == "gzip":
            return 0 < quality <= 1
        if parts[0] == "*":
            wildcard = 0 < quality <= 1
    return wildcard


class EventHub:
    """SSE 广播：每个连接一个队列，发布端永不阻塞。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[queue.Queue, bool] = {}

    def subscribe(self, *, chat: bool = False) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=256)
        with self._lock:
            self._subs[q] = chat
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.pop(q, None)

    def publish(self, event: Dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()  # 丢最旧，保证新事件能进
                    q.put_nowait(event)
                except Exception:  # noqa: BLE001
                    pass

    def needs_messages(self) -> bool:
        """仅旧客户端消费完整消息。新版使用正文增量与活动通知。"""
        with self._lock:
            return False in self._subs.values()

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)


class _Handler(BaseHTTPRequestHandler):
    server_version = "DriFoxMobileRemote/0.6"
    protocol_version = "HTTP/1.1"

    # ── 基础工具 ──

    def handle(self):
        try:
            super().handle()
        except ConnectionError, TimeoutError:
            # 手机锁屏、换网、切换会话时可主动断开长请求。
            self.close_connection = True

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return  # 静默，避免刷宿主 stderr

    @property
    def service(self) -> Any:
        return self.server.service  # type: ignore[attr-defined]

    def _json(self, payload: Dict[str, Any], status: int = 200, *, conditional=False) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        # 配对后的状态同步走应用层版本号，避免代理把无正文的 304 变成 520。
        stamp = hashlib.sha256(body).hexdigest() if conditional else ""
        known = self.headers.get("X-DriFox-State")
        etag = ""
        if stamp and known:
            if known == stamp:
                body = b'{"ok":true,"unchanged":true}'
        elif stamp and not self.headers.get("X-Forwarded-Proto"):
            # 兼容直接访问的旧客户端。代理后的旧页面只理解整份快照。
            etag = f'W/"{stamp}"'
            if self.headers.get("If-None-Match") == etag:
                status = 304
        self.send_response(status)
        if stamp and known:
            self.send_header("X-DriFox-State", stamp)
        elif etag:
            self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-store")
        if status != 304:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if status != 304:
            self.wfile.write(body)

    def _static(self, name: str, ctype: str) -> None:
        path = WEB_DIR / name
        try:
            body = path.read_bytes()
        except Exception:  # noqa: BLE001
            self._json({"ok": False, "error": "not found"}, 404)
            return
        self._asset(body, ctype)

    def _asset(self, body: bytes, ctype: str) -> None:
        compressible = len(body) >= 1024 and ctype.startswith(("text/", "application/javascript"))
        encoding = compressible and _accepts_gzip(self.headers.get("Accept-Encoding", ""))
        if encoding:
            body = _compressed_asset(body)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if compressible:
            self.send_header("Vary", "Accept-Encoding")
        if encoding:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'self'; "
            "style-src 'self' 'unsafe-inline'; object-src 'none'; "
            "img-src 'self' blob:; media-src blob:; frame-src blob:; base-uri 'none'; form-action 'self'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _token(self) -> str:
        auth = self.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        if urlparse(self.path).path != "/api/events":
            return ""
        query = parse_qs(urlparse(self.path).query)
        return (query.get("token") or [""])[0]

    def _authed(self) -> bool:
        record = self.service.auth.verify(self._token())
        if not record:
            if self.command == "POST":
                self.close_connection = True
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return False
        self.service.auth.touch(str(record.get("device_id") or ""))
        return True

    def _body(self, limit: int = MAX_BODY) -> Dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except TypeError, ValueError:
            length = -1
        if not 0 < length <= limit:
            self.close_connection = True
            self._json(
                {"ok": False, "error": "请求过大，请减少附件或文字" if length > limit else "请求长度无效"},
                413 if length > limit else 400,
            )
            return None
        try:
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            data = None
        if not isinstance(data, dict):
            self._json({"ok": False, "error": "请求内容无效"}, 400)
            return None
        return data

    # ── 路由 ──

    def do_GET(self) -> None:  # noqa: N802
        self._safe(self._handle_get)

    def _lan_pairing(self) -> bool:
        # 仅直连的内网客户端可用 Wi-Fi 邀请。公网代理不能用请求参数选择验证方式。
        if self.service.host != "0.0.0.0" or any(
            key in self.headers for key in ("Forwarded", "X-Forwarded-Proto", "X-Forwarded-For")
        ):
            return False
        peer = ipaddress.ip_address(self.client_address[0])
        return peer.is_private and not peer.is_loopback

    def _handle_get(self) -> None:
        route = urlparse(self.path).path
        if route in _STATIC:
            name, ctype = _STATIC[route]
            self._static(name, ctype)
            return
        if route == "/tree.js":
            script = self.service.host_call(sidebar_script)
            self._asset(script.encode("utf-8"), "application/javascript; charset=utf-8")
            return
        if route == "/api/sidebar":
            if self._authed():
                self._json({"ok": True, **self.service.host_call(sidebar_data)}, conditional=True)
            return
        if route == "/api/pairing":
            info = self.service.auth.pairing_info(lan=self._lan_pairing())
            self._json({"ok": True, **info, "instance": self.service.tunnel.instance})
            return
        if route == "/api/live":
            if not self._authed():
                return
            sid = self._query_one("session_id")
            position = self._live_position()
            count = self._query_one("pending_chars")
            if not sid or position is None or (count and not self._valid_offset(count)):
                self._json({"ok": False, "error": "流式位置无效"}, 400)
                return
            token = self._token()

            def valid():
                return self.service.auth.is_valid(token)

            pending = int(count) if count else None
            if self._query_one("stream") == "1":
                self._live_sse(sid, position, pending, valid)
                return
            data = self.service.live.read(sid, *position, valid, pending_chars=pending)
            if not valid():
                self._json({"ok": False, "error": "unauthorized"}, 401)
            elif data is None:
                self._json({"ok": False, "error": "请刷新会话"}, 409)
            else:
                self._json(data)
            return
        if route == "/api/state":
            if not self._authed():
                return
            chat = self._query_one("view") == "chat"
            position = None
            if chat and self._query_one("sync_live") == "1":
                position = self._live_position()
                if position is None:
                    self._json({"ok": False, "error": "流式位置无效"}, 400)
                    return
            self._json(
                self.service.host_call(
                    self.service.state,
                    self._query_one("window_id"),
                    self._query_one("session_id"),
                    chat,
                    self._query_one("follow") == "1",
                    position,
                    self._query_one("message_version") if chat else "",
                ),
                conditional=True,
            )
            return
        if route == "/api/effort":
            if not self._authed():
                return
            result = self.service.host_call(session_effort, self._query_one("window_id"), self._query_one("session_id"))
            self._json(result, 200 if result["ok"] else 409)
            return
        if route == "/api/models":
            if not self._authed():
                return
            result = self.service.host_call(
                model_choices,
                self._query_one("window_id"),
                self._query_one("session_id"),
                self._query_one("provider"),
                self._query_one("catalog") == "1",
            )
            self._json(result, 200 if result["ok"] else 409)
            return
        if route == "/api/messages":
            if not self._authed():
                return
            before = self._query_one("before")
            window_id = self._query_one("window_id")
            session_id = self._query_one("session_id")
            view = self._query_one("view")
            latest_work = view == "work" and not before
            valid_offset = before.isascii() and before.isdigit() and len(before) <= 9
            if not window_id or not session_id or not (latest_work or valid_offset):
                self._json({"ok": False, "error": "会话或消息位置无效"}, 400)
                return
            page = self.service.host_call(
                snapshot, window_id, DEFAULT_TAIL, None if latest_work else int(before), session_id, view == "chat"
            )
            if page["session_id"] != session_id:
                self._json({"ok": False, "error": "窗口已切换会话，请刷新"}, 409)
                return
            self._json({"ok": True, "messages": page["messages"]})
            return
        if route == "/api/history":
            if not self._authed():
                return
            raw = self._query_one("offset") or "0"
            if not raw.isascii() or not raw.isdigit() or len(raw) > 9:
                self._json({"ok": False, "error": "分页位置无效"}, 400)
                return
            page = self.service.host_call(history_page, self._query_one("project"), self._query_one("q"), int(raw))
            self._json({"ok": True, **page})
            return
        if route == "/api/projects":
            if not self._authed():
                return
            self._json({"ok": True, "projects": self.service.host_call(projects)})
            return
        if route == "/api/events":
            if not self._authed():
                return
            self._sse()
            return
        self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        self._safe(self._handle_post)

    def _handle_post(self) -> None:
        route = urlparse(self.path).path
        if route == "/api/pair":
            body = self._body(4096)
            if body is None:
                return
            auth = self.service.auth
            lan = self._lan_pairing()
            mode = auth.pairing_mode(lan=lan)
            if mode == "locked":
                self._json({"ok": False, "error": "请在电脑上重新设置安全码"}, 403)
                return
            if body.get("mode", "once") != mode:
                self._json({"ok": False, "error": "配对方式已更换，请刷新页面"}, 409)
                return
            if mode == "fixed" and (
                self.client_address[0] != "127.0.0.1" or self.headers.get_content_type() != "application/json"
            ):
                self._json({"ok": False, "error": "固定安全码请通过电脑上的 HTTPS 隧道使用"}, 403)
                return
            code = body.get("code")
            if not isinstance(code, str) or any(0xD800 <= ord(c) <= 0xDFFF for c in code):
                self._json({"ok": False, "error": "请输入有效的配对凭据"}, 400)
                return
            result = auth.pair(code, str(body.get("device_name") or ""), mode=mode, lan=lan)
            if not result:
                delay = auth.retry_after() if mode == "fixed" else 0
                error = "安全码有误，请重新输入" if mode == "fixed" else "配对码无效或已过期"
                if delay:
                    error = f"尝试次数过多，请在 {delay} 秒后重试"
                self._json({"ok": False, "error": error, "retry_after": delay}, 429 if delay else 403)
                return
            self._json({"ok": True, **result})
            return

        if not self._authed():
            return
        if route.startswith("/api/files/"):
            handle_files(self, route.removeprefix("/api/files/"))
            return
        with_files = route in ("/api/send-files", "/api/send-new-files")
        body = self._body(MAX_FILE_BODY if with_files else MAX_BODY)
        if body is None:
            return
        if route == "/api/unpair":
            record = self.service.auth.verify(self._token())
            self._json({"ok": bool(record and self.service.auth.revoke(record["device_id"]))})
            return
        window_id = str(body.get("window_id") or "")
        session_id = str(body.get("session_id") or "")

        call = self.service.host_call
        if not window_id or not session_id:
            self._json({"ok": False, "error": "窗口或会话信息已过期，请刷新设备页面"}, 409)
            return

        if route == "/api/effort":
            effort, provider, model = (body.get(k) for k in ("effort", "provider", "model"))
            if not isinstance(effort, str) or not all(isinstance(s, str) and s for s in (provider, model)):
                self._json({"ok": False, "error": "思考强度或模型标识无效"}, 400)
                return
            result = call(session_effort, window_id, session_id, effort, provider, model)
            self._json(result, 200 if result["ok"] else 409)
            return

        if route == "/api/message/action":
            action, index, version = body.get("action"), body.get("index"), body.get("message_version")
            if action not in ("undo", "delete") or type(index) is not int or index < 0 or not isinstance(version, str) or not version or len(version) > 128:
                self._json({"ok": False, "error": "消息操作参数无效"}, 400)
                return
            result = call(user_message_action, window_id, session_id, action, index, version)
            self._json(result, 200 if result.get("ok") else 409)
            return

        if route == "/api/model":
            result = call(
                change_model, window_id, session_id, str(body.get("provider") or ""), str(body.get("model") or "")
            )
            self._json(result, 200 if result["ok"] else 409)
            return

        if route in ("/api/send", "/api/send-files", "/api/send-new", "/api/send-new-files"):
            text = str(body.get("text") or "")
            result = None
            selection = ()
            if route in ("/api/send-new", "/api/send-new-files") and ("provider" in body or "model" in body):
                provider, model = body.get("provider"), body.get("model")
                if not all(isinstance(v, str) and v.strip() and len(v) <= 512 for v in (provider, model)):
                    self._json({"ok": False, "error": "模型或服务商标识无效"}, 400)
                    return
                selection = (provider, model)

            def submit(paths=None):
                nonlocal result
                if route in ("/api/send-new", "/api/send-new-files"):
                    result = call(start_session, window_id, session_id, text, str(body.get("project") or ""), paths, *selection)
                    return result["ok"]
                if paths:
                    return call(_send_message, window_id, session_id, text, paths)
                return call(_send_message, window_id, session_id, text)

            if with_files:
                try:
                    ok = send_files(self.service.auth.data_dir(), body.get("files"), submit)
                except UploadError as exc:
                    self._json({"ok": False, "error": str(exc)}, 400)
                    return
                except OSError:
                    self._json({"ok": False, "error": "电脑无法保存附件，请检查磁盘空间与目录权限"}, 500)
                    return
                error = "附件未发送，请检查会话是否仍然打开"
            else:
                ok = submit()
                error = "未能发送到此会话，草稿已保留"
            if result is not None and ok:
                self._json(result)
                return
            if result is not None:
                error = result.get("error") or error
        elif route == "/api/steer":
            ok = call(_steer, window_id, session_id, str(body.get("text") or ""), str(body.get("request_id") or ""))
            error = "本轮已结束、等待确认或不支持即时补充，草稿已保留"
        elif route == "/api/interrupt":
            ok = call(_interrupt, window_id, session_id, str(body.get("request_id") or ""))
            error = "这轮回复已结束或已切换，未停止后续回复"
        elif route == "/api/session/new":
            ok = False
            error = "请刷新远程页面，然后发送首条消息以新建会话"
        elif route == "/api/session/focus":
            ok = call(focus_session, window_id, session_id)
            if ok:
                self._json({"ok": True, "session_id": session_id})
                return
            error = "无法在电脑上打开此会话"
        elif route == "/api/session/select":
            ok = call(_select_session, window_id, session_id)
            if ok:
                rows = call(_windows)
                target = next((r["window_id"] for r in rows if r["session_id"] == session_id), window_id)
                self._json({"ok": True, "window_id": target, "session_id": session_id})
                return
            error = "无法在后台恢复该会话，请检查历史记录和会话归属"
        elif route == "/api/permission":
            ok = call(
                _permission_answer,
                window_id,
                session_id,
                str(body.get("call_id") or ""),
                str(body.get("decision") or ""),
                str(body.get("request_id") or ""),
            )
            error = "授权未提交，请核对请求是否仍在等待。危险操作需等桌面防误触倒计时结束。"
        elif route == "/api/question":
            answer = str(body.get("text") or "").strip()
            ok = bool(answer) and call(
                _question_answer,
                window_id,
                session_id,
                str(body.get("call_id") or ""),
                answer,
                str(body.get("request_id") or ""),
            )
            error = "请填写答案，并确认提问仍在等待"
        else:
            self._json({"ok": False, "error": "not found"}, 404)
            return
        self._json({"ok": ok, "error": "" if ok else error}, 200 if ok else 409)

    @staticmethod
    def _valid_offset(value: str) -> bool:
        return len(value) <= 9 and value.isascii() and value.isdigit()

    def _live_position(self) -> tuple[str, int] | None:
        cursor = self._query_one("cursor")
        offset = self._query_one("offset") or "0"
        if len(cursor) > 24 or not self._valid_offset(offset):
            return None
        return cursor, int(offset)

    def _query_one(self, key: str) -> str:
        return (parse_qs(urlparse(self.path).query).get(key) or [""])[0]

    def _safe(self, handler) -> None:
        """路由异常兜底：不能让 handler 抛出去把连接直接掐掉。"""
        try:
            handler()
        except Exception:  # noqa: BLE001
            try:
                self._json({"ok": False, "error": "电脑未能处理请求，请刷新后重试"}, 500)
            except Exception:  # noqa: BLE001
                pass

    # ── SSE ──

    def _live_sse(self, sid, position, pending, valid) -> None:
        """One authorized stream for the tracked session; same cursor as long polling."""
        live = self.service.live
        part = live.read(sid, *position, valid, timeout=0, pending_chars=pending)
        if not valid():
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        if part is None:
            self._json({"ok": False, "error": "请刷新会话"}, 409)
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            if not valid():
                return
            self._sse_send(part)
            while part["running"] and valid():
                position = (part["cursor"], part["offset"])
                pending = part["pending_chars"]
                part = live.read(sid, *position, valid, timeout=1.0, pending_chars=pending)
                if part is None or not valid():
                    break
                if ((part["cursor"], part["offset"]) != position
                        or part["pending_chars"] != pending or not part["running"]):
                    self._sse_send(part)
                else:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (ConnectionError, OSError, TimeoutError):
            pass
        finally:
            self.close_connection = True

    def _sse(self) -> None:
        chat = self._query_one("view") == "chat"
        hub = self.service.hub
        q = hub.subscribe(chat=chat)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self._sse_send({"type": "hello", "ts": time.time()})
            last_beat = time.time()
            token = self._token()
            while self.service.running() and self.service._httpd is self.server:
                try:
                    event = q.get(timeout=1.0)
                except queue.Empty:
                    event = None
                if not self.service.auth.is_valid(token):
                    break
                if event is not None:
                    if chat and event.get("type") == "message":
                        # 索引和工作记录的分页不同，不能直接把原始消息接到正文末尾。
                        event = {"type": "changed", "session_id": event.get("session_id")}
                    elif chat and event.get("type") == "activity":
                        payload = event["event"]
                        event = {"type": "activity", "event": {k: payload.get(k) for k in ("session_id", "event_type")}}
                    self._sse_send(event)
                now = time.time()
                # 聊天页依赖收到的心跳判断代理是否在缓冲事件。已有事件时无需另发。
                if event is not None:
                    last_beat = now
                elif now - last_beat >= (1.0 if chat else SSE_HEARTBEAT):
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_beat = now
        except BrokenPipeError, ConnectionResetError, OSError:
            pass
        finally:
            self.close_connection = True
            hub.unsubscribe(q)

    def _sse_send(self, event: Dict[str, Any]) -> None:
        payload = json.dumps(event, ensure_ascii=False, default=str)
        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
        self.wfile.flush()


class _RemoteServer(ThreadingHTTPServer):
    """关闭监听端口的同时唤醒所有长连接，防止代理继续使用旧服务。"""

    daemon_threads = True

    def __init__(self, address, service):
        self.service = service
        self._clients = set()
        self._clients_lock = threading.Lock()
        super().__init__(address, _Handler)

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(45)
        with self._clients_lock:
            self._clients.add(client)
        return client, address

    def shutdown_request(self, request):
        with self._clients_lock:
            self._clients.discard(request)
        super().shutdown_request(request)

    def server_close(self):
        # shutdown 已让 accept 循环退出。等待下一次请求的线程由套接字唤醒，
        # 其余清理由各自处理线程完成，避免在 Qt 线程等待网络读写。
        super().server_close()
        with self._clients_lock:
            clients = tuple(self._clients)
            self._clients.clear()
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # 客户端可能已主动断开。


def build_server(host: str, port: int, service: Any) -> ThreadingHTTPServer:
    """建服务实例（不启动）。端口被占用时抛 OSError。"""
    return _RemoteServer((host, port), service)
