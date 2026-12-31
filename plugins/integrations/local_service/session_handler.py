# -*- coding: utf-8 -*-
"""
Gateway 本地微服务 - 会话处理器

本地 API 会话统一经会话服务的进程内通道（session.command / session.subscribe）
驱动 ChatBackend：每会话 runner、事件流与持久化都由会话后端提供，
本模块不再自建 SessionManager / ToolResources / ChatEngine。
"""

import asyncio
import os
import threading
import uuid
from concurrent.futures import Future
from typing import Any, AsyncGenerator, Callable, Dict, List, Optional

import orjson as json
from loguru import logger

from ..dependencies import (
    chat_session,
    dispatch,
    sandbox,
    sandbox_config,
    session_command,
    session_subscribe,
)

_MAIN_TIMEOUT = 30.0


def _sse(payload: Dict[str, Any]) -> str:
    """SSE 帧：orjson 返回 bytes，解码后再拼 data 行。"""
    return f"data: {json.dumps(payload).decode('utf-8')}\n\n"


class _APIStream:
    """一次 SSE 对话：会话服务事件 → asyncio 队列（可跨线程投递）。"""

    def __init__(self, stream_id: str, session_id: str, loop: asyncio.AbstractEventLoop):
        self.stream_id = stream_id
        self.session_id = session_id
        self.loop = loop
        self.token = ""
        self.queue: asyncio.Queue = asyncio.Queue()
        self._lock = threading.Lock()
        self._pieces: List[str] = []
        self._closed = False

    def content(self) -> str:
        with self._lock:
            return "".join(self._pieces)

    def append_content(self, piece: str) -> None:
        with self._lock:
            self._pieces.append(piece)

    def push(self, payload: Optional[Dict[str, Any]]) -> None:
        # 持锁投递：保证 finish 的哨兵一定排在已投递事件之后。
        with self._lock:
            if self._closed:
                return
            try:
                self.loop.call_soon_threadsafe(self.queue.put_nowait, payload)
            except RuntimeError:
                pass

    def finish(self) -> None:
        """结束事件流：丢弃后续事件并投递哨兵。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.loop.call_soon_threadsafe(self.queue.put_nowait, None)
            except RuntimeError:
                pass

    close = finish


class APIHistoryManager:
    """API 专用历史管理器 - 固化到 SQLite"""

    def __init__(self, ui_history_manager):
        self._ui_history_manager = ui_history_manager
        self._history_port = None
        self._session_store = None
        self._init_sqlite()
        self._api_sessions: List[Dict[str, Any]] = []
        self._load_from_sqlite()

    def _init_sqlite(self):
        """初始化 SQLite 存储（经 backend 门面获取活跃引擎，行为等价 SessionStore）"""
        try:
            # 函数体内延迟 import：避免与 backend 循环导入
            from ..dependencies import session_hooks

            engine = session_hooks.get_session_storage()
            self._history_port = getattr(engine, "history", None)
            # hasattr 降级：引擎无 is_initialized（第三方实现）→ 视为未初始化
            if getattr(engine, "is_initialized", False):
                self._session_store = engine
                logger.info("[APIHistoryManager] SQLite 存储已启用")
            else:
                logger.warning("[APIHistoryManager] SQLite 初始化失败")
        except Exception as e:
            logger.error(f"[APIHistoryManager] SQLite 初始化异常: {e}")

    def _load_from_sqlite(self):
        """从 SQLite 加载会话到内存"""
        if self._session_store and self._session_store.is_initialized:
            try:
                # [N1] 轻量投影（不含 messages）：O(100) 全量 BLOB 解压改为 15 列，按需经 get_session_by_session_id 懒回源
                rows = self._session_store.get_sessions_lightweight(limit=100)
                if rows is None:
                    # 查询失败 ≠ 空库：保留现有内存列表（None 会炸 len 并污染 _api_sessions）
                    logger.warning("[APIHistoryManager] 轻量加载查询失败，保留现有内存列表")
                    return
                self._api_sessions = rows
                logger.debug(f"[APIHistoryManager] 从 SQLite 轻量加载 {len(self._api_sessions)} 条会话")
            except Exception as e:
                logger.error(f"[APIHistoryManager] 加载失败: {e}")

    @property
    def _history_sessions(self) -> List[Dict[str, Any]]:
        return self._api_sessions

    @_history_sessions.setter
    def _history_sessions(self, value: List[Dict[str, Any]]):
        self._api_sessions = value

    def _persist_session(self, session_record: Dict) -> None:
        if self._history_port is not None:
            if not self._history_port.save_session(
                session_record["messages"], title=session_record["title"], session_id=session_record["session_id"]
            ):
                raise OSError("后端未接受该会话保存请求")
            return
        if self._session_store and self._session_store.is_initialized:
            if not self._session_store.save_session(session_record):
                raise OSError("本地 API 会话写入失败")

    @staticmethod
    def _materialize_session_messages(record_src: Dict) -> Dict:
        """读侧副本化：浅拷 record + messages 三层边界（record/消息/块）。

        revive 唯一写动作是 content[bi] slot 整块替换，不深改块内字段，
        因此浅拷三层足够隔离常驻对象；_api_sessions 保持 image_ref 轻量形态。
        """
        result = dict(record_src)
        out: List[Any] = []
        for m in record_src.get("messages") or []:
            if isinstance(m, dict):
                mm = dict(m)
                c = mm.get("content")
                if isinstance(c, list):
                    mm["content"] = [dict(b) if isinstance(b, dict) else b for b in c]
                out.append(mm)
            else:
                out.append(m)
        result["messages"] = out
        return result

    @staticmethod
    def _revive_session_images(session_record: Dict) -> None:
        """[方案 1 读侧] image_ref → data:image（就地恢复 messages 里的图片块）。"""
        if not session_record:
            return
        from ..dependencies import session_files

        try:
            msgs = session_record.get("messages")
            if isinstance(msgs, list) and msgs:
                session_record["messages"] = session_files.revive_vision_image_refs(msgs)
        except Exception as e:  # noqa: BLE001 — 恢复失败按原消息
            logger.warning(f"[APIHistoryManager] revive 失败: {e}")

    def get_history_list(self) -> List[Dict]:
        return sorted(self._api_sessions, key=lambda x: x.get("last_time", ""), reverse=True)

    def get_session_by_session_id(self, session_id: str) -> Optional[Dict]:
        for s in self._api_sessions:
            if s.get("session_id") == session_id:
                # 💡 轻量模式：messages 为空时从 SQLite 懒回源全量（同 HistoryManager 模式）
                if not s.get("messages") and self._session_store and self._session_store.is_initialized:
                    full = self._session_store.get_session(session_id)
                    if full:
                        messages = self._full_messages(session_id, full.get("messages", []))
                        s["messages"] = messages
                        s["message_count"] = full.get("message_count", len(messages))
                        # system_prompt 轻量列表不加载（None 哨兵），借全量查询回填
                        if s.get("system_prompt") is None:
                            s["system_prompt"] = full.get("system_prompt", "")
                result = self._materialize_session_messages(s)
                self._revive_session_images(result)
                return result
        if self._session_store and self._session_store.is_initialized:
            s = self._session_store.get_session(session_id)
            if s is not None:
                s["messages"] = self._full_messages(session_id, s.get("messages", []))
                self._revive_session_images(s)
            return s
        return None

    def _full_messages(self, session_id: str, messages: List[Dict]) -> List[Dict]:
        """读取含剥离字段的完整消息；存储不支持完整读时按 extras 表补回。"""
        reader = getattr(self._session_store, "get_full_messages", None)
        if callable(reader):
            try:
                return reader(session_id) or []
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[APIHistoryManager] 完整消息读取失败 {session_id[:8]}: {e}")
        extras = self._session_store.load_msg_extras(session_id)
        if extras:
            from ..dependencies import session_files

            session_files.merge_extras_into(messages, extras)
        return messages

    def get_session_by_index(self, idx: int) -> Optional[List[Dict]]:
        if 0 <= idx < len(self._api_sessions):
            session = self._api_sessions[idx]
            # 💡 轻量模式：messages 为空时按 session_id 委托懒回源（同 HistoryManager）
            if not session.get("messages"):
                session_id = session.get("session_id")
                if session_id:
                    full_session = self.get_session_by_session_id(session_id)
                    if full_session:
                        session = full_session
            from ..dependencies import session_files

            try:
                record = self._materialize_session_messages(session)
                msgs = session_files.revive_vision_image_refs(record["messages"])
            except Exception as e:  # noqa: BLE001 — revive 失败按原消息
                logger.warning(f"[APIHistoryManager] revive 失败: {e}")
                msgs = session.get("messages", [])
            return msgs
        return None

    def find_index_by_session_id(self, session_id: str) -> int:
        for i, s in enumerate(self._api_sessions):
            if s.get("session_id") == session_id:
                return i
        return -1

    def get_current_title(self, idx: int) -> str:
        if 0 <= idx < len(self._api_sessions):
            return self._api_sessions[idx].get("title", "未命名")
        return "未命名"

    def save_session(self, messages: List[Dict], title: str, session_id: str) -> None:
        from datetime import datetime
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        session_record = {
            "session_id": session_id,
            "title": title,
            "messages": messages,
            "created_at": now,
            "updated_at": now,
            "last_time": now,
            "compaction_state": {},
            "compaction_cache": {},
            "system_prompt": "",
            "message_count": len(messages),
        }

        self._persist_session(session_record)
        existing_idx = self.find_index_by_session_id(session_id)
        if existing_idx >= 0:
            existing = self._api_sessions[existing_idx]
            session_record["created_at"] = existing.get("created_at", now)
            self._api_sessions[existing_idx] = session_record
        else:
            self._api_sessions.insert(0, session_record)

        self._api_sessions = self._api_sessions[:100]
        logger.debug(f"[APIHistoryManager] 保存会话: {session_id}, 消息数: {len(messages)}")

    def archive_history(self, idx: int) -> bool:
        if 0 <= idx < len(self._api_sessions):
            session = self._api_sessions[idx]
            session_id = session.get("session_id")
            if self._history_port is not None:
                if not self._history_port.delete_history_by_id(session_id):
                    return False
            elif self._session_store and self._session_store.is_initialized:
                try:
                    # [fix] 必须真删 SQLite 行：此前只打日志，重载后归档会话复活
                    if not self._session_store.delete_session(session_id):
                        return False
                    logger.debug(f"[APIHistoryManager] 删除会话: {session_id}")
                except Exception as e:
                    logger.error(f"[APIHistoryManager] 删除失败: {e}")
                    return False
            self._api_sessions.pop(idx)
            return True
        return False


class APISessionHandler:
    """API 会话处理器：经会话服务驱动 ChatBackend（每条流一个独立嵌入式客户端）。"""

    def __init__(self, widget_provider: Callable[[], Optional[Any]]):
        # widget_provider: 无参可调，返回当前活跃 MainWidget 或 None。
        # 每次调用实时查活跃窗口，避免绑死单实例（多 tab 下后建窗口静默覆盖先建窗口）。
        self._widget_provider = widget_provider
        self._lock = threading.Lock()
        self._active_streams: Dict[str, _APIStream] = {}
        self._session_streams: Dict[str, str] = {}
        self._closed = False
        # API 列表保留独立投影，桌面写操作由后端历史服务处理。
        self._api_history_manager: Optional[APIHistoryManager] = None
        self._api_history_manager_widget_id: Optional[int] = None

    # ========== 窗口 / 历史 ==========

    def _current_widget(self) -> Optional[Any]:
        """从 provider 取当前活跃 MainWidget；失败返回 None（窗口销毁/未激活）。"""
        try:
            w = self._widget_provider()
        except Exception:
            return None
        if w is None:
            return None
        if getattr(w, "_is_destroyed", False):
            return None
        return w

    def _get_api_history_manager(self) -> APIHistoryManager:
        """惰性获取 APIHistoryManager：首次调用或活跃窗口切换时重建（按 widget id 缓存）。

        APIHistoryManager 跨窗口共享同一个 API 通道的列表投影。
        UI history_manager 仅在窗口切换时重新包装一次；provider 返回 None 时保留上次包装。
        """
        w = self._current_widget()
        wid = id(w) if w is not None else None
        if self._api_history_manager is None or self._api_history_manager_widget_id != wid:
            ui_hm = getattr(w, 'history_manager', None) if w is not None else None
            try:
                self._api_history_manager = APIHistoryManager(ui_hm)
                self._api_history_manager_widget_id = wid
            except Exception as e:
                logger.error(f"[APISessionHandler] APIHistoryManager 初始化失败: {e}")
                if self._api_history_manager is None:
                    self._api_history_manager = APIHistoryManager(None)
                self._api_history_manager_widget_id = wid
        return self._api_history_manager

    @property
    def session_manager(self):
        return self._get_api_history_manager()

    @property
    def history_manager(self):
        return self._get_api_history_manager()

    def _workdir(self) -> str:
        widget = self._current_widget()
        resources = getattr(widget, "_tool_resources", None) if widget is not None else None
        try:
            workdir = resources.get_workdir() if resources is not None else ""
        except Exception:  # noqa: BLE001 - 工作目录读取失败按后端默认处理
            workdir = ""
        return str(workdir or "") or os.getcwd()

    # ========== 会话服务通道（均需在主线程调用） ==========

    @staticmethod
    def _on_main(fn: Callable, *args, **kwargs):
        """把会话服务调用送到主线程并等待结果（HTTP 线程不能直接触碰引擎）。"""
        if dispatch.is_owner_thread():
            return fn(*args, **kwargs)
        future: Future = Future()

        def run():
            if not future.set_running_or_notify_cancel():
                return
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as exc:  # noqa: BLE001 - 原样回传给调用线程
                future.set_exception(exc)

        if not dispatch.post(run):
            raise RuntimeError("主线程不可用")
        return future.result(timeout=_MAIN_TIMEOUT)

    def _attach(self) -> str:
        """请求一个新的嵌入式会话客户端（ChatBackend 实例）。"""
        token = session_command("", "attach")
        try:
            session_command(token, "initialize", workdir=self._workdir())
            session_command(token, "ensure_deferred_components")
        except BaseException:
            try:
                session_command(token, "detach")
            except Exception:  # noqa: BLE001
                pass
            raise
        return token

    @staticmethod
    def _detach(token: str) -> None:
        try:
            session_command(token, "detach")
        except Exception as exc:  # noqa: BLE001 - 服务重置/卸载时连接可能已消失
            logger.debug(f"[GatewayLocal] 会话客户端释放失败: {exc}")

    # ========== 历史查询 / 会话管理 ==========

    def _reload_history(self) -> None:
        hm = self.history_manager
        if hm is not None:
            try:
                hm._load_from_sqlite()
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[GatewayLocal] API 历史刷新失败: {exc}")

    def _session_record(self, session_id: str) -> Optional[Dict[str, Any]]:
        hm = self.history_manager
        if not hm:
            return None
        # 会话消息由 ChatBackend 直接落库，读前刷新轻量列表，避免用旧消息副本续聊。
        self._reload_history()
        return hm.get_session_by_session_id(session_id)

    @staticmethod
    def _build_chat_session(session_id: str, record: Dict[str, Any]):
        data = dict(record)
        title = record.get("title") or record.get("name") or "未命名"
        data.update(
            {
                "session_id": session_id,
                "name": title,
                "topic_summary": record.get("topic_summary") or title,
                "originating_project": record.get("originating_project") or record.get("project") or "",
            }
        )
        return chat_session.ChatSession.from_dict(data)

    def list_sessions(self) -> List[Dict[str, Any]]:
        try:
            if self.history_manager:
                # 会话由 ChatBackend 保存，内存列表可能滞后一轮，先刷新再列。
                self._reload_history()
                sessions = self.history_manager.get_history_list()
                return [
                    {
                        "id": s.get("session_id", ""),
                        "title": s.get("title", "未命名"),
                        "created_at": s.get("created_at", ""),
                        "updated_at": s.get("last_time") or s.get("updated_at", ""),
                        "message_count": s.get("message_count", 0),
                    }
                    for s in sessions
                ]
            sessions = self.session_manager.list_sessions()
            return [
                {
                    "id": s.id,
                    "title": s.topic_summary or s.name or "未命名",
                    "created_at": s.created_at,
                    "updated_at": s.last_updated,
                    "message_count": len(s.messages),
                }
                for s in sessions
            ]
        except Exception as e:
            logger.error(f"[GatewayLocal] list_sessions 失败: {e}")
            return []

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        try:
            if self.history_manager:
                session_data = self._session_record(session_id)
                if session_data:
                    return session_data
            if self.history_manager:
                idx = self.history_manager.find_index_by_session_id(session_id)
                if idx >= 0:
                    session_data = self.history_manager.get_session_by_index(idx)
                    if session_data:
                        return {
                            "id": session_id,
                            "title": self.history_manager.get_current_title(idx),
                            "messages": session_data,
                        }
            return None
        except Exception as e:
            logger.error(f"[GatewayLocal] get_session 失败: {e}")
            return None

    def create_session(self, title: str = "") -> Optional[Dict[str, Any]]:
        try:
            session = chat_session.ChatSession(name=title or "API 对话")
            session_name = title or "API 对话"
            if self.history_manager:
                self.history_manager.save_session(
                    messages=[],
                    title=session_name,
                    session_id=session.session_id,
                )
            logger.debug(f"[GatewayLocal] 创建新会话: {session.session_id}")
            return {
                "id": session.session_id,
                "title": session_name,
                "created_at": session.created_at,
                "updated_at": session.last_updated,
            }
        except Exception as e:
            logger.error(f"[GatewayLocal] create_session 失败: {e}")
            return None

    def delete_session(self, session_id: str) -> bool:
        try:
            self._reload_history()
            if self.history_manager:
                idx = self.history_manager.find_index_by_session_id(session_id)
                if idx >= 0:
                    self.history_manager.archive_history(idx)
                    logger.debug(f"[GatewayLocal] 删除会话: {session_id}")
                    return True
            logger.warning(f"[GatewayLocal] 会话不存在: {session_id}")
            return False
        except Exception as e:
            logger.error(f"[GatewayLocal] delete_session 失败: {e}")
            return False

    # ========== 事件映射 ==========

    def _attach_stream(self, stream: _APIStream, record: Dict[str, Any]) -> str:
        """主线程：建客户端、订阅事件、绑定并载入目标会话。"""
        token = self._attach()
        stream.token = token

        def on_event(session_id, event):
            if str(session_id or "") == stream.session_id and isinstance(event, dict):
                self._on_stream_event(stream, event)

        session_subscribe(token, "notices", {"ui_session_event": on_event})
        session_command(token, "set_current_session", self._build_chat_session(stream.session_id, record))
        return token

    def _send_stream_message(self, stream: _APIStream, message: str) -> None:
        """主线程：向已绑定会话发送消息（权限交互保留在回调里自动裁决）。"""
        accepted = session_command(
            stream.token,
            "send_message_to_engine",
            message,
            _target_session_id=stream.session_id,
            _interactive_permissions=True,
            _excluded_tools=("question",),
        )
        if not accepted:
            raise RuntimeError("会话引擎未能接受本次消息")

    def _open_stream(self, stream: _APIStream, record: Dict[str, Any], message: str) -> str:
        token = self._on_main(self._attach_stream, stream, record)
        try:
            self._on_main(self._send_stream_message, stream, message)
        except BaseException:
            try:
                self._on_main(self._detach, token)
            except Exception:  # noqa: BLE001
                pass
            stream.token = ""
            raise
        return token

    def _on_stream_event(self, stream: _APIStream, event: Dict[str, Any]) -> None:
        """把会话服务事件映射回原有 SSE 事件名（保持本地 API 客户端兼容）。"""
        kind = str(event.get("type") or "")
        if kind == "stream_chunk":
            piece = str(event.get("text") or "")
            if piece:
                stream.append_content(piece)
                stream.push(
                    {"stream_id": stream.stream_id, "event": "content", "data": {"piece": piece}}
                )
        elif kind == "reasoning":
            piece = str(event.get("text") or "")
            if piece:
                stream.push(
                    {"stream_id": stream.stream_id, "event": "reasoning", "data": {"piece": piece}}
                )
        elif kind == "tool_started":
            stream.push(
                {
                    "stream_id": stream.stream_id,
                    "event": "tool_call_started",
                    "data": {
                        "tool_call_id": str(event.get("call_id") or ""),
                        "tool_name": str(event.get("name") or ""),
                        "arguments": event.get("arguments") or {},
                    },
                }
            )
        elif kind == "tool_finished":
            stream.push(
                {
                    "stream_id": stream.stream_id,
                    "event": "tool_result",
                    "data": {
                        "tool_call_id": str(event.get("call_id") or ""),
                        "tool_name": str(event.get("name") or ""),
                        "result": event.get("result", ""),
                    },
                }
            )
        elif kind == "permission_requested":
            self._handle_permission(stream, event)
        elif kind == "question_requested":
            stream.push(
                {
                    "stream_id": stream.stream_id,
                    "event": "question",
                    "data": {"question": str(event.get("question") or ""), "call_id": str(event.get("call_id") or "")},
                }
            )
        elif kind == "error":
            stream.push(
                {
                    "stream_id": stream.stream_id,
                    "event": "error",
                    "data": {"error": str(event.get("message") or "Unknown error")},
                }
            )
            stream.finish()
        elif kind == "run_finished":
            stream.push(
                {
                    "stream_id": stream.stream_id,
                    "event": "stream_finished",
                    "data": {"content": stream.content(), "finished": True},
                }
            )
            stream.finish()
        elif kind == "run_stopped":
            stream.finish()

    def _handle_permission(self, stream: _APIStream, event: Dict[str, Any]) -> None:
        """无人值守审批：gateway_auto_approve=True 自动放行，否则按沙箱结论决定。"""
        call_id = str(event.get("call_id") or "")
        if not call_id:
            return
        try:
            cfg = sandbox_config()
            auto_approve = not cfg.load_error and cfg.get("gateway_auto_approve") is True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[GatewayLocal] 审批配置读取失败，已拒绝调用: {e}")
            self._decide_permission(stream, call_id, "deny", "")
            return
        if auto_approve:
            self._decide_permission(stream, call_id, "allow", "")
            return
        tool_name = str(event.get("name") or "")
        arguments = event.get("arguments") or {}
        try:
            verdict = sandbox.sandbox_check_tool(tool_name, dict(arguments or {}))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[GatewayLocal] 沙箱判定失败，保守拒绝: {e}")
            verdict = "confirm"
        if verdict == "allow":
            self._decide_permission(stream, call_id, "allow", "")
        else:
            logger.info(
                f"[GatewayLocal] gateway_auto_approve=False 且沙箱判定为 {verdict}，"
                f"拒绝工具 {tool_name}（id={call_id}）"
            )
            self._decide_permission(stream, call_id, "deny", "")

    def _decide_permission(self, stream: _APIStream, call_id: str, decision: str, reason: str) -> None:
        token = stream.token
        if not token:
            return

        def apply() -> bool:
            return bool(
                session_command(
                    token,
                    "decide_tool_permission",
                    call_id,
                    decision,
                    reason=reason,
                    session_id=stream.session_id,
                )
            )

        try:
            if not self._on_main(apply):
                logger.warning(f"[GatewayLocal] 权限决策未送达 {call_id}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[GatewayLocal] 权限决策投递失败 {call_id}: {exc}")

    # ========== 对话流 ==========

    async def chat_stream(self, session_id: str, message: str, context_params=None) -> AsyncGenerator[str, None]:
        stream_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        record = self._session_record(session_id)
        if not record:
            yield _sse({"error": f"会话 {session_id} 不存在"})
            return
        stream = _APIStream(stream_id, session_id, loop)
        with self._lock:
            if self._closed:
                yield _sse({"error": "会话服务已关闭"})
                return
            if session_id in self._session_streams:
                yield _sse({"error": f"会话 {session_id} 正在生成中"})
                return
            self._active_streams[stream_id] = stream
            self._session_streams[session_id] = stream_id

        token = ""
        try:
            token = await loop.run_in_executor(None, self._open_stream, stream, record, message)
            yield _sse({"stream_id": stream_id, "event": "started"})
            while True:
                item = await stream.queue.get()
                if item is None:
                    break
                yield _sse(item)
            yield _sse({"event": "complete", "content": stream.content(), "stream_id": stream_id})
        except Exception as e:
            logger.exception(f"[GatewayLocal] chat_stream 错误: {e}")
            yield _sse({"error": str(e)})
        finally:
            with self._lock:
                self._active_streams.pop(stream_id, None)
                if self._session_streams.get(session_id) == stream_id:
                    self._session_streams.pop(session_id, None)
            stream.finish()
            if token:
                try:
                    await loop.run_in_executor(None, self._on_main, self._detach, token)
                except Exception as exc:  # noqa: BLE001
                    logger.debug(f"[GatewayLocal] 流客户端释放失败: {exc}")

    def stop_stream(self, stream_id: Optional[str] = None) -> bool:
        with self._lock:
            if stream_id:
                stream = self._active_streams.get(stream_id)
            else:
                stream = next(reversed(self._active_streams.values()), None)
        if stream is None or not stream.token:
            return False
        token = stream.token

        def cancel() -> bool:
            try:
                session_command(token, "cancel_streaming")
                return True
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[GatewayLocal] 停止流失败 {stream_id}: {exc}")
                return False

        try:
            if not self._on_main(cancel):
                return False
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[GatewayLocal] 停止流失败: {exc}")
            return False
        stream.finish()
        logger.info(f"[GatewayLocal] 已停止流请求: {stream.stream_id}")
        return True

    def close(self) -> None:
        """释放处理器：停止仍在进行的流。"""
        with self._lock:
            self._closed = True
            streams = list(self._active_streams.values())
        for stream in streams:
            try:
                self.stop_stream(stream.stream_id)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[GatewayLocal] 关闭流失败: {exc}")
