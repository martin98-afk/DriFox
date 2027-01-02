# -*- coding: utf-8 -*-
"""服务生命周期 + 事件桥接 + 流式增量轮询。

事件源只有一条：``conversation.activity``（实测 ``stream.subscribe`` 在打包版收不到回调）。
- ``started`` / ``tool_started`` → 标记窗口进入流式，开始按 poll_ms 拉增量
- ``finished`` / ``failed`` → 结束流式并强制推一次最终消息（summary 即回复预览）
"""

from __future__ import annotations

import errno
import ipaddress
import json
import threading
import time
from typing import Any, Dict, List, Tuple

from .bridge import active_window_id, permission_snapshot, question_snapshot, subscribe_activity
from .bridge import compact_chat_snapshot, current_window, history_projects, live_text, message_version, runtime_states, subscribe_states
from .bridge import snapshot as read_snapshot
from .bridge import windows as list_windows
from .auth import AuthStore
from .tunnel import RemoteRoutes
from .httpd import EventHub, build_server
from .live import LiveOutput

PLUGIN_NAME = "mobile-remote"
TUNNEL_MODES = ("auto", "serve", "funnel")
CONNECTION_MODES = (*TUNNEL_MODES, "lan", "custom", "local")
DEFAULT_PORT = 8766
DEFAULT_POLL_MS = 200
WINDOW_REFRESH_S = 2.0
STREAM_IDLE_S = 90.0
SUMMARY_MAX = 2000

_ACTIVE_KINDS = {"started", "tool_started"}
_END_KINDS = {"finished", "failed"}


def _cap(cap_id: str) -> Any:
    try:
        from drifox_zero.sdk import caps_for

        return caps_for(cap_id, plugin=PLUGIN_NAME, surface="ui")
    except Exception:  # noqa: BLE001
        return None


def lan_ips() -> List[str]:
    """优先使用活动的 Wi-Fi、以太网地址，离线局域网也无需外网路由和 DNS。"""
    from PyQt5.QtNetwork import QAbstractSocket, QNetworkInterface

    priority = {QNetworkInterface.Wifi: 0, QNetworkInterface.Ethernet: 1}
    found = {}
    for interface in QNetworkInterface.allInterfaces():
        flags = interface.flags()
        if (
            not (flags & QNetworkInterface.IsUp and flags & QNetworkInterface.IsRunning)
            or flags & QNetworkInterface.IsLoopBack
        ):
            continue
        for address in interface.addressEntries():
            ip = address.ip()
            if ip.protocol() != QAbstractSocket.IPv4Protocol:
                continue
            host = ip.toString()
            addr = ipaddress.ip_address(host)
            if addr.is_loopback or addr.is_unspecified:
                continue
            rank = (addr.is_link_local, priority.get(interface.type(), 2), not addr.is_private)
            found[host] = min(rank, found.get(host, rank))
    return sorted(found, key=found.get)


class RemoteService:
    """远程对话服务的唯一入口，线程安全。"""

    def __init__(self, host_call=None) -> None:
        self.host_call = host_call or (lambda fn, *args: fn(*args))
        self.auth = AuthStore()
        self.tunnel = RemoteRoutes(lambda: self.auth.data_dir(), self.auth.tunnel_ready)
        self.hub = EventHub()
        self.live = LiveOutput()
        self._lock = threading.RLock()
        self._httpd: Any = None
        self._disposed = False
        self._http_thread: Any = None
        self._watch_thread: Any = None
        self._stop = threading.Event()
        self._streaming: Dict[str, float] = {}
        self._dirty_final: set[str] = set()
        self._last: Dict[str, Tuple[int, int]] = {}
        self._subscribed = False
        self._subscribed_states = False
        self._projects: Dict[str, str] = {}
        self._projects_until = 0.0
        self.host = "127.0.0.1"
        self.port = 0
        self._default_port = DEFAULT_PORT
        self.poll_ms = DEFAULT_POLL_MS

    # ──────────────────── 配置 ────────────────────

    def config(self) -> Dict[str, Any]:
        reader = _cap("plugin.config.read")
        try:
            values = (reader() if reader else {}) or {}
        except Exception:  # noqa: BLE001
            values = {}
        if not isinstance(values, dict):
            values = {}
        mode = values.get("connection_mode")
        if mode not in CONNECTION_MODES:
            mode = "lan" if values.get("lan_access") else "custom" if values.get("public_url") else "local"
        return {
            "auto_start": values.get("auto_start") is True,
            "connection_mode": mode,
            "file_roots": values.get("file_roots", []),
            "enabled": bool(values.get("enabled", False)),
            "port": int(values.get("port") or self._default_port),
            "auto_port": not values.get("port") and not values.get("public_url"),
            "lan_access": bool(values.get("lan_access", False)),
            "public_url": str(values.get("public_url") or ""),
            "poll_ms": int(values.get("poll_ms") or DEFAULT_POLL_MS),
        }

    def write_config(self, key: str, value: Any) -> bool:
        return self.write_fields({key: value})

    def write_fields(self, fields: Dict[str, Any]) -> bool:
        """交给宿主一次校验并保存，避免部分字段已变、另一部分保留旧值。"""
        writer = _cap("plugin.config.write")
        if not writer:
            return False
        try:
            return bool(writer(fields))
        except Exception:  # noqa: BLE001
            return False

    # ──────────────────── 生命周期 ────────────────────

    def running(self) -> bool:
        with self._lock:
            return self._httpd is not None

    def start(
        self, port: int = DEFAULT_PORT, lan: bool = False, poll_ms: int = DEFAULT_POLL_MS, *, auto_port=False
    ) -> Tuple[bool, str]:
        with self._lock:
            if self._disposed:
                return False, "插件已卸载"
            if self._httpd is not None:
                return False, "服务已在运行"
            host = "0.0.0.0" if lan else "127.0.0.1"
            try:
                try:
                    httpd = build_server(host, int(port), self)
                except OSError as exc:
                    if not auto_port or exc.errno != errno.EADDRINUSE:
                        raise
                    # 新安装与其他实例共存时由内核原子分配端口，显式配置与固定反代不变。
                    httpd = build_server(host, 0, self)
                    self._default_port = httpd.server_port
            except OSError as exc:
                return False, f"端口 {port} 不可用：{exc}"
            self._httpd = httpd
            self.host = host
            self.port = httpd.server_port
            self.poll_ms = max(100, min(3000, int(poll_ms or DEFAULT_POLL_MS)))
            self._stop = threading.Event()
            self.live = LiveOutput()
            self.auth.pair_code(renew=True, lan=lan)
            self._streaming.clear()
            self._dirty_final.clear()
            self._last.clear()
            self._http_thread = threading.Thread(
                target=httpd.serve_forever, args=(0.1,), name="mobile-remote-http", daemon=True
            )
            self._http_thread.start()
            self._watch_thread = threading.Thread(
                target=self._watch_loop, args=(self._stop,), name="mobile-remote-watch", daemon=True
            )
            self._watch_thread.start()
        if not self._subscribed:
            self._subscribed = self.host_call(subscribe_activity, self._on_activity)
        if not self._subscribed_states:
            self._subscribed_states = self.host_call(subscribe_states, self._on_session_state)
        return True, f"已启动，监听 {self.host}:{self.port}"

    def stop(self) -> None:
        with self._lock:
            httpd, http_thread, watch_thread = self._httpd, self._http_thread, self._watch_thread
            self._httpd = None
            self._http_thread = None
            self._watch_thread = None
        self._stop.set()
        self.live.close()
        for name in ("_subscribed", "_subscribed_states"):
            close = getattr(self, name)
            if callable(close):
                setattr(self, name, False)
                try:
                    self.host_call(close)
                except Exception:
                    pass  # 宿主卸载时可能已统一退订。
        self.tunnel.stop()
        self.auth.invalidate_code()
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        for thread in (http_thread, watch_thread):
            if thread is not None and thread.is_alive():
                thread.join(timeout=3)
        self._streaming.clear()
        self._dirty_final.clear()
        self._last.clear()

    def dispose(self):
        """卸载后迟到的配置任务不能重新绑定端口或重开隧道。"""
        with self._lock:
            self._disposed = True
        self.stop()

    def open_tunnel(self, mode="auto"):
        with self._lock:
            if not self._disposed and self._httpd is not None:
                self.tunnel.start(self.port, mode)

    def urls(self) -> List[str]:
        if not self.running():
            return []
        if self.host == "0.0.0.0":
            ips = lan_ips()
            if ips:
                return [f"http://{ip}:{self.port}/" for ip in ips]
        return [f"http://127.0.0.1:{self.port}/"]

    # ──────────────────── 状态 ────────────────────

    def state(
        self,
        window_id: str = "",
        session_id: str = "",
        chat: bool = False,
        follow: bool = False,
        live_position: tuple[str, int] | None = None,
        known_version: str = "",
    ) -> Dict[str, Any]:
        rows = list_windows()
        current = current_window()
        active = current.get("window_id", "")
        live_sessions = {r["session_id"] for r in rows}
        live_windows = {r["window_id"] for r in rows}
        # 单窗口并发会话：优先选指定会话；旧调用按 window_id 选该窗口的当前会话
        chosen = ""
        if session_id and session_id in live_sessions:
            chosen = session_id
        elif window_id and window_id in live_windows:
            chosen = next(r["session_id"] for r in rows if r["window_id"] == window_id)
        elif chat and not follow and not session_id and any(r.get("thread") and not r.get("desktop") for r in rows):
            chosen = next(r["session_id"] for r in reversed(rows) if r.get("thread") and not r.get("desktop"))
        elif current.get("session_id") in live_sessions:
            chosen = current["session_id"]
        elif rows:
            chosen = rows[0]["session_id"]
        stream = runtime_states(rows, chosen)
        row = next((r for r in rows if r["session_id"] == chosen), None)
        chosen_window = row["window_id"] if row else ""
        snap: Dict[str, Any] = {}
        if chosen:
            compact = compact_chat_snapshot(chosen_window, chosen, known_version=known_version) if chat else None
            if compact is not None:
                snap = compact
            else:
                version = message_version(chosen_window, chosen) if chat else ""
                if version and version == known_version:
                    snap = {"session_id": chosen, "name": row["title"], "message_version": version, "messages_unchanged": True}
                else:
                    try:
                        snap = read_snapshot(chosen_window, session_id=chosen, **({"chat": True} if chat else {}))
                    except TypeError:
                        snap = read_snapshot(chosen_window)
                        if snap.get("session_id") != chosen:
                            snap = {}
                    if version and snap.get("session_id") == chosen:
                        snap["message_version"] = version
        pending: Dict[str, Any] = {}
        streaming = False
        live_part = None
        if row:
            if row.get("state") in ("thinking", "streaming", "tool_running"):
                if stream:
                    self.live.track(chosen, chosen_window)
                    self.live.update(chosen, *stream)
                    streaming = True
                    # 长轮询滞后时用这次快照补齐增量。只读已选中的会话，Qt 线程不等待。
                    if live_position is not None:
                        live_part = self.live.read(chosen, *live_position, lambda: True, timeout=0)
            if not snap.get("session_id"):
                snap.update(session_id=row["session_id"], name=row.get("title", ""))
            sid = snap["session_id"]
            if active == chosen_window and sid and current.get("session_id") == sid and current.get("project"):
                snap["project"] = current["project"]
            elif row.get("project"):
                snap["project"] = row["project"]
            elif sid and not snap.get("project"):
                now = time.monotonic()
                if sid not in self._projects or now >= self._projects_until:
                    ids = {r["session_id"] for r in rows} | {sid}
                    self._projects = dict.fromkeys(ids, "") | history_projects(ids)
                    self._projects_until = now + 10
                snap["project"] = self._projects[sid]
            if row["permission_id"]:
                pending["permission"] = permission_snapshot(
                    chosen_window, row["session_id"], row["permission_id"], row.get("request_id", "")
                )
            elif row["question_id"] or row.get("state") == "question":
                question = question_snapshot(chosen_window, row["session_id"])
                cid = str(question.get("tool_call_id") or question.get("call_id") or row["question_id"])
                if cid and (not row["question_id"] or row["question_id"] == cid):
                    row["question_id"] = cid
                    pending["question"] = question
            if (row["permission_id"] or row["question_id"] or row.get("state") == "question") and not any(
                pending.values()
            ):
                pending["unavailable"] = "focus" if current.get("session_id") != chosen else "waiting"
            if row.get("state") in ("streaming", "thinking", "tool_running") and not streaming:
                pending["background"] = current.get("session_id") != chosen
        return {
            "ok": True,
            "windows": rows,
            "active_window_id": active,
            "active_session_id": current.get("session_id", ""),
            "window_id": chosen_window,
            "session_id": chosen,
            "snapshot": snap,
            "live": streaming,
            **({"live_part": live_part} if live_part else {}),
            "pending": pending,
        }

    # ──────────────────── 事件 ────────────────────

    def _on_session_state(self, payload: Any) -> None:
        if self.running() and isinstance(payload, dict) and (sid := payload.get("session_id")):
            self.hub.publish({"type": "session_state", "session_id": sid, "state": payload.get("state", "")})

    def _on_activity(self, payload: Any) -> None:
        """MainThread 回调：只做标记与入队，禁止阻塞。"""
        if not self.running():
            return
        try:
            row = payload if isinstance(payload, dict) else {}
            kind = str(row.get("event_type") or "")
            window_id = str(row.get("window_id") or "")
            session_id = str(row.get("session_id") or "")
            key = session_id or window_id
            now = time.time()
            if kind in _ACTIVE_KINDS:
                self._streaming[key] = now
            elif kind in _END_KINDS:
                self._streaming.pop(key, None)
                if key:
                    self._dirty_final.add(key)
            self.hub.publish(
                {
                    "type": "activity",
                    "event": {
                        "event_id": str(row.get("event_id") or ""),
                        "window_id": window_id,
                        "session_id": str(row.get("session_id") or ""),
                        "title": str(row.get("title") or ""),
                        "event_type": kind,
                        "summary": str(row.get("summary") or "")[:SUMMARY_MAX],
                        "call_id": str(row.get("call_id") or ""),
                        "timestamp": row.get("timestamp") or now,
                    },
                }
            )
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _sample(live, targets):
        # 与状态读取串行在 Qt 主线程执行，旧采样不会覆盖更新的基线。
        streams = live_text(targets)
        for sid in targets:
            live.update(sid, *streams.get(sid, ("", "")))

    def _watch_loop(self, stop) -> None:
        live = self.live
        last_windows_key = ""
        last_windows_at = 0.0
        final_retries: dict[str, int] = {}
        while not stop.is_set():
            try:
                targets = live.targets()
                if targets:
                    try:
                        self.host_call(self._sample, live, targets)
                    except Exception:
                        # 增量采样延迟不能阻止其他会话的结束通知。
                        pass
                if not self.hub.subscriber_count():
                    stop.wait(self.poll_ms / 1000.0)
                    continue
                now = time.time()
                legacy = self.hub.needs_messages()
                for key in list(self._streaming.keys()):
                    if now - self._streaming.get(key, 0) > STREAM_IDLE_S:
                        self._streaming.pop(key, None)
                        continue
                    if legacy:
                        try:
                            self._pull_message(key)
                        except Exception:
                            # 该会话下一轮重试，不能阻塞其他会话的最终消息。
                            continue
                for key in list(self._dirty_final):
                    self._dirty_final.discard(key)
                    delivered = False
                    if legacy:
                        try:
                            delivered = self._pull_message(key, force=True)
                        except Exception:
                            pass
                        # 刚结束的会话可能尚未入库。短暂重试后通知刷新，避免已移除的会话永久轮询。
                        if not delivered and final_retries.get(key, 0) < 3:
                            final_retries[key] = final_retries.get(key, 0) + 1
                            self._dirty_final.add(key)
                            continue
                    final_retries.pop(key, None)
                    if not delivered:
                        self.hub.publish({"type": "changed", "session_id": key})
                if now - last_windows_at >= WINDOW_REFRESH_S:
                    last_windows_at = now
                    rows = self.host_call(list_windows)
                    active = self.host_call(active_window_id)
                    self._sync_streaming(rows)
                    key = json.dumps([rows, active], ensure_ascii=False, sort_keys=True)
                    if key != last_windows_key:
                        last_windows_key = key
                        self.hub.publish({"type": "windows", "windows": rows, "active": active})
            except Exception:  # noqa: BLE001
                pass
            stop.wait(self.poll_ms / 1000.0)

    def _sync_streaming(self, rows) -> None:
        """活动表状态补齐后台会话的流式轮询（事件流只覆盖当前会话）。"""
        now = time.time()
        streaming = {str(r.get("session_id") or "") for r in rows if r.get("state") == "streaming"}
        streaming.discard("")
        for sid in streaming:
            self._streaming.setdefault(sid, now)
        for sid, started in list(self._streaming.items()):
            if sid not in streaming and now - started > 3.0:
                self._streaming.pop(sid, None)
                self._dirty_final.add(sid)

    def _pull_message(self, session_id: str, force: bool = False) -> bool:
        try:
            snap = self.host_call(read_snapshot, "", 3, None, session_id)
        except TypeError:
            snap = self.host_call(read_snapshot, "")
        messages = snap.get("messages") or []
        if not messages:
            return False
        last = messages[-1]
        total = int(snap.get("total") or 0)
        # 等长修订、工具参数变化也需要立即发给手机。
        signature = (total, hash(json.dumps(last, ensure_ascii=False, default=str)))
        if not force and self._last.get(session_id) == signature:
            return True
        self.hub.publish(
            {
                "type": "message",
                "window_id": self.host_call(active_window_id),
                "session_id": str(snap.get("session_id") or session_id),
                "total": total,
                "offset": int(snap.get("offset") or 0),
                "message": last,
            }
        )
        self._last[session_id] = signature
        return True
