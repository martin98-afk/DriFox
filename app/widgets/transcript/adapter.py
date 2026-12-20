"""MessageCard 的无 widget 适配层。

``TranscriptCardWidget`` 保持与旧 ``MessageCard`` 相同的信号/方法面（main_widget 与
ui_helpers 的调用点不必重写），但不再创建任何 QWidget / Servo 页面：内容写进
:class:`TranscriptCard`，每次变化经 :class:`TranscriptView` 推送成单页 DOM。
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from PyQt5.QtCore import QObject, QPoint, QRect, QTimer, pyqtSignal

from app.widgets.transcript.store import TranscriptCard, new_card_id


def _resolve_view(host):
    from app.widgets.transcript.view import TranscriptView

    view = getattr(host, "_transcript_view", None) if host is not None else None
    if view is not None:
        return view
    return TranscriptView.instance()


def _tool_preview_text(partial_args: Optional[dict]) -> str:
    if not partial_args or not isinstance(partial_args, dict):
        return ""
    display = {k: v for k, v in partial_args.items() if not str(k).startswith("_")}
    if not display:
        return ""
    try:
        text = json.dumps(display, ensure_ascii=False, default=str)
    except Exception:
        text = str(display)
    return text[:200]


def _tool_streaming_preview(tool_name: str, partial_args: Optional[dict], *, completed: bool = False):
    """对齐旧卡片的工具运行框预览：自然语言 + 进行中后缀；返回 (preview, char_count, add_lines, del_lines)。"""
    if not partial_args or not isinstance(partial_args, dict):
        return "", 0, 0, 0
    add_lines = int(partial_args.get("_add_lines") or 0)
    del_lines = int(partial_args.get("_del_lines") or 0)
    display = {k: v for k, v in partial_args.items() if not str(k).startswith("_")}
    if display:
        try:
            from app.widgets.render_helpers import _format_natural_preview

            natural = _format_natural_preview(tool_name, display)
            if natural:
                return (natural if completed else natural + "中"), 0, add_lines, del_lines
        except Exception:
            pass
        return _tool_preview_text(display), 0, add_lines, del_lines
    path = str(partial_args.get("_path") or "")
    if path:
        try:
            from app.widgets.render_helpers import _format_natural_preview

            natural = _format_natural_preview(tool_name, {"path": path})
            if natural:
                return (natural if completed else natural + "中"), 0, add_lines, del_lines
        except Exception:
            pass
    if completed:
        return "", 0, add_lines, del_lines
    return "准备中...", int(partial_args.get("_args_len") or 0), add_lines, del_lines


class _NoopTimer:
    """兼容旧卡片 `_elapsed_timer.stop()` 等调用的空转定时器。"""

    def stop(self):
        return None

    def start(self, *args, **kwargs):
        return None

    def isActive(self) -> bool:
        return False


class TranscriptCardWidget(QObject):
    """替代 MessageCard：同签名信号 + 常用方法，渲染走全局单页。"""

    heightChanged = pyqtSignal(int)
    groupToggleRequested = pyqtSignal()
    deleteRequested = pyqtSignal()
    undoRequested = pyqtSignal()
    actionRequested = pyqtSignal(str, str)
    contextActionRequested = pyqtSignal(str, str)
    optionSelected = pyqtSignal(dict)
    interventionRequested = pyqtSignal(dict)
    toolDiffRequested = pyqtSignal(str)
    openFileRequested = pyqtSignal(str, str)
    subAgentLogRequested = pyqtSignal(str)
    branchRequested = pyqtSignal(int, int)
    saveFileRequested = pyqtSignal(str, str)
    lazyRenderCompleted = pyqtSignal()
    modelLabelClicked = pyqtSignal(str, str, str)
    welcomeModeChanged = pyqtSignal(str)
    saveChartPngRequested = pyqtSignal(str, str)
    enterSessionRequested = pyqtSignal(str, str)
    stopRequested = pyqtSignal(str)

    IMAGE_STRIP_MIN_HEIGHT = 0

    def __init__(
        self,
        parent=None,
        chat_host=None,
        role: str = "assistant",
        timestamp: str = "",
        model_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        config_id: Optional[str] = None,
        identity: Optional[dict] = None,
        source_message: Optional[dict] = None,
        animate_entry: bool = True,
        session_id: Optional[str] = None,
        **kwargs,
    ):
        super().__init__()
        self._shell = None
        self._host = chat_host if chat_host is not None else parent
        self._view = _resolve_view(self._host)
        # 与旧 MessageCard 一致，输出模式在卡片创建时确定。设置页说明它作用于
        # 下一条消息，流式收尾与后续重绘必须继续使用同一个模式实例。
        try:
            from app.plugins.contracts.message_layout import ORIGINAL, selected_mode

            self._output_mode = selected_mode() if role == "assistant" else ORIGINAL
        except Exception:
            self._output_mode = None
        self._session_id = str(
            session_id
            or getattr(self._host, "_displayed_session_id", None)
            or getattr(self._host, "_current_session_id", None)
            or getattr(self._view, "current_session_id", None)
            or "default"
        )
        self.role = role
        self._is_welcome = role == "welcome"
        self._welcome_visible = True
        from datetime import datetime

        self.timestamp = timestamp or datetime.now().strftime("%m-%d %H:%M")
        self._message_index: Optional[int] = None
        self._round_index: Optional[int] = None
        self._question_live_round: Optional[int] = None
        self._turn_id = None
        self._source_message = source_message
        self._lazy_rendered = True
        self._viewer_async_height = False
        self._streaming = role == "assistant"
        self._streaming_finished = False
        self._content_data: Any = "" if role == "user" else []
        self._active_thinking_block: Optional[dict] = None
        if role == "assistant" and kwargs.get("reasoning_content"):
            self._content_data.append({"type": "reasoning", "content": str(kwargs["reasoning_content"])})
        self._user_text: Optional[str] = None
        self._welcome_html: Optional[str] = None
        self._welcome_ctx_provider = None
        self._welcome_recent: list = []
        self._welcome_top: list = []
        self._welcome_mode = "sessions"
        self._welcome_greeting = ""
        self._welcome_tab_ids: list = []
        self._welcome_search_query = ""
        self._welcome_refresh_cb = None
        self._is_history = False
        self.options_widget = None
        self.options_layout = None
        self.resize_placeholder = None
        self._attachments: List[dict] = []
        self._file_paths: List[str] = []
        self._finished_tools: set[str] = set()
        self._streaming_tools: Dict[str, dict] = {}
        self._model_name = model_name or ""
        self._provider_name = provider_name or ""
        self._config_id = config_id or ""
        self._last_text_time = None
        self._gen_seconds = 0.0
        self._elapsed_start: Optional[float] = None
        self._elapsed_start_time: Optional[float] = None
        self._elapsed_timer = _NoopTimer()
        self._retrying = False
        self._error = False
        self._error_message = ""
        self._footer_stats_cache: list = []
        self._footer_stats_ts: float = 0.0
        self._footer_timer: Optional[QTimer] = None
        self.viewer = None
        self.card = TranscriptCard(
            card_id=new_card_id(role),
            role=role,
            timestamp=self.timestamp,
            identity=identity,
            model_name=self._model_name,
            provider_name=self._provider_name,
            config_id=self._config_id,
            streaming=self._streaming,
            meta={},
        )
        if role in ("assistant", "welcome"):
            self._push()
        if role == "welcome":
            try:
                self._subscribe_welcome_tab_refresh()
            except Exception:
                pass

    # ── 基础 ──────────────────────────────────────────────
    @property
    def card_id(self) -> str:
        return self.card.card_id

    def native_shell(self):
        if self._shell is None and getattr(self._view, "native_cards", False):
            from app.widgets.transcript.native_card import NativeCard

            self._shell = NativeCard(self)
        return self._shell

    def _push(self) -> None:
        if self._is_welcome and not self._welcome_visible:
            return
        card = self.card
        register = getattr(self._view, "register_adapter", None)
        if callable(register):
            try:
                register(card.card_id, self, session_id=self._session_id)
            except TypeError:
                register(card.card_id, self)
        self._solidify()
        card.content = self._content_data
        card.markdown = "" if self._view_uses_native() and isinstance(card.content, list) else self._markdown_text()
        card.html = self._welcome_html or ""
        card.meta["is_history"] = bool(self._is_history)
        if self._output_mode is not None:
            card.meta["output_mode"] = self._output_mode
        card.streaming = bool(self._streaming)
        card.error = bool(self._error)
        card.error_message = self._error_message
        card.model_name = self._model_name
        card.provider_name = self._provider_name
        card.config_id = self._config_id
        card.attachments = self._attachments
        if self._elapsed_start is not None and not self._streaming and "elapsed" not in card.meta:
            card.meta["elapsed"] = max(0.0, time.time() - self._elapsed_start)
        if self._shell is not None:
            self._shell.sync_data()
        if self.role == "assistant" and not getattr(self._view, "native_cards", False):
            card.meta["footer_stats"] = self._collect_footer_stats()
        self._view_call("upsert_card", card, session_id=self._session_id)

    def _view_uses_native(self):
        return self.role in ("user", "assistant") and getattr(self._view, "native_cards", False)

    def _view_call(self, method: str, *args, **kwargs):
        """调用视图方法；兼容只接受旧单会话签名的测试替身。"""
        fn = getattr(self._view, method, None)
        if not callable(fn):
            return None
        try:
            return fn(*args, **kwargs)
        except TypeError as exc:
            if "session_id" not in str(exc):
                raise
            kwargs.pop("session_id", None)
            return fn(*args, **kwargs)

    # ── 插件页脚（footer_stat / footer_action）──────────────
    def _footer_stat_context(self, streaming: bool = False, elapsed=None, token_usage=None) -> Dict[str, Any]:
        host = self._host
        ctx: Dict[str, Any] = {
            "window_id": getattr(host, "_window_id", "") if host is not None else "",
            "main_widget": host,
            "card": self,
            "role": self.role,
            "model_name": self._model_name,
            "round_index": self._round_index,
            "message_index": self._message_index,
            "elapsed": elapsed if elapsed is not None else self.card.meta.get("elapsed"),
            "token_usage": token_usage if token_usage is not None else self.card.meta.get("token_usage"),
            "streaming": bool(streaming),
        }
        if streaming:
            try:
                text = self.get_plain_text()
            except Exception:
                text = ""
            ctx["live_text"] = text
            ctx["live_text_delta"] = text
            ctx["live_gen_s"] = max(0.0, time.time() - (self._elapsed_start or time.time()))
        return ctx

    def _collect_footer_stats(self, *, force: bool = False) -> list:
        if self.role != "assistant":
            return []
        now = time.time()
        if not force and self._footer_stats_ts and now - self._footer_stats_ts < 0.2:
            return self._footer_stats_cache
        self._footer_stats_ts = now
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            infos = UIPluginRegistry.get_instance().get_footer_stats()
        except Exception:
            infos = []
        if not infos:
            self._footer_stats_cache = []
            return []
        ctx = self._footer_stat_context(streaming=bool(self._streaming))
        result: list = []
        for info in infos:
            try:
                val = info.provider(ctx)
            except Exception as exc:
                try:
                    from loguru import logger

                    logger.warning(f"[TranscriptCard] footer_stat {getattr(info, 'stat_id', '?')} provider 失败: {exc}")
                except Exception:
                    pass
                continue
            if isinstance(val, dict) and str(val.get("text") or ""):
                result.append(
                    {
                        "text": str(val.get("text") or ""),
                        "color": str(val.get("color") or ""),
                        "tooltip": str(val.get("tooltip") or ""),
                    }
                )
        self._footer_stats_cache = result
        return result

    def _on_footer_plugin_action_by_id(self, action_id: str) -> None:
        if not action_id:
            return
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            for info in UIPluginRegistry.get_instance().get_footer_actions():
                if str(getattr(info, "action_id", "") or "") == action_id:
                    cb = getattr(info, "on_click", None)
                    if callable(cb):
                        cb(self._footer_stat_context())
                    return
        except Exception as exc:
            try:
                from loguru import logger

                logger.warning(f"[TranscriptCard] footer_action {action_id} 回调失败: {exc}")
            except Exception:
                pass

    def _ensure_footer_timer(self) -> QTimer:
        if self._footer_timer is None:
            self._footer_timer = QTimer(self)
            self._footer_timer.setInterval(200)
            self._footer_timer.timeout.connect(self._on_footer_tick)
        return self._footer_timer

    def _on_footer_tick(self) -> None:
        if not self._streaming:
            try:
                self._footer_timer.stop()
            except Exception:
                pass
            return
        if self._view_uses_native():
            if self._shell is not None and self._shell.isVisible():
                self._shell._refresh_footer_stats(streaming=True)
        else:
            self._footer_stats_ts = 0.0
            self._push()

    def _markdown_text(self) -> str:
        data = self._content_data
        if isinstance(data, str):
            return data
        if not data:
            markdown = ""
        else:
            self._solidify()
            try:
                from app.core.conversation.message_content import content_to_markdown

                markdown = content_to_markdown(data)
            except Exception:
                markdown = ""
        if self._streaming_tools:
            markdown = markdown + self._streaming_tools_html()
        return markdown

    def _streaming_tools_html(self) -> str:
        try:
            from app.widgets.card_render_core import _render_tool_streaming_block
        except Exception:
            return ""
        parts: list[str] = []
        for tool_call_id, item in self._streaming_tools.items():
            parts.append(
                _render_tool_streaming_block(
                    tool_call_id,
                    item.get("name") or "",
                    item.get("preview") or "",
                    char_count=item.get("char_count", 0),
                    completed=False,
                )
            )
        return "\n\n" + "\n\n".join(parts) if parts else ""

    def _solidify(self) -> None:
        data = self._content_data
        if not isinstance(data, list):
            return
        for block in data:
            if not isinstance(block, dict):
                continue
            pend = block.pop("_pend", None)
            if not pend:
                continue
            if block.get("type") == "text":
                block["text"] = str(block.get("text", "") or "") + "".join(pend)
            elif block.get("type") == "reasoning":
                block["content"] = str(block.get("content", "") or "") + "".join(pend)

    # ── 内容写入 ──────────────────────────────────────────
    def set_content(self, content: Any):
        self._active_thinking_block = None
        self._streaming_tools.clear()
        self._finished_tools.clear()
        self.card.meta.pop("finished_tool_fingerprints", None)
        if self.role == "assistant" and isinstance(content, list):
            from app.plugins.contracts.tool_result_view import prepare_result_view

            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    prepare_result_view(block, self._host)

        if isinstance(content, str):
            self._content_data = content
        else:
            self._content_data = list(content) if content else []
        self._push()

    def update_content(self, txt):
        if self.role == "assistant" and not self._streaming:
            self.start_streaming_anim()
        if isinstance(txt, list):
            self.set_content(txt)
            return
        if txt and self.role == "assistant":
            now = time.time()
            if self._last_text_time is not None and 0 < now - self._last_text_time <= 2.0:
                self._gen_seconds += now - self._last_text_time
            self._last_text_time = now
        self.append_text(txt)

    def append_text(self, text: str, immediate_render: bool = True, *, output_phase=None):
        text = text or ""
        if not text:
            return
        if not isinstance(self._content_data, list):
            self._content_data = [{"type": "text", "text": str(self._content_data or "")}]
        self._active_thinking_block = None
        blocks = self._content_data
        if (
            blocks
            and isinstance(blocks[-1], dict)
            and blocks[-1].get("type") == "text"
            and blocks[-1].get("_output_phase") == output_phase
        ):
            blocks[-1].setdefault("_pend", []).append(text)
        else:
            block = {"type": "text", "text": "", "_pend": [text]}
            if output_phase:
                block["_output_phase"] = output_phase
            blocks.append(block)
        self._push()

    def append_reasoning(self, text: str, defer_render: bool = False, force_new_block: bool = False):
        if not isinstance(self._content_data, list):
            self._content_data = []
        target = None
        if not force_new_block:
            target = self._active_thinking_block if isinstance(self._active_thinking_block, dict) else None
            if target is None and self._content_data and self._content_data[-1].get("type") == "reasoning":
                target = self._content_data[-1]
        if target is None:
            target = {"type": "reasoning", "content": "", "_pend": [text or ""]}
            self._content_data.append(target)
        else:
            target.setdefault("_pend", []).append(text or "")
        self._active_thinking_block = target
        if defer_render:
            self._solidify()
            return
        self._push()

    def start_new_thinking_block(self):
        if not isinstance(self._content_data, list):
            self._content_data = []
        self._content_data.append({"type": "reasoning", "content": ""})
        self._active_thinking_block = self._content_data[-1]

    def _maybe_finish_thinking_for_tool(self, tool_call_id: str):
        self._active_thinking_block = None

    def finish_output_phase(self, phase: str):
        if not getattr(self._output_mode, "uses_phases", False) or not isinstance(self._content_data, list):
            return
        for block in reversed(self._content_data):
            if block.get("type") == "text":
                if "_output_phase" in block:
                    break
                block["_output_phase"] = phase
        self._push()

    def append_tool_result(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        result: Any = None,
        success: bool = True,
        tool_call_id: Optional[str] = None,
        diff: Optional[str] = None,
        echarts: Optional[str] = None,
    ):
        if not isinstance(self._content_data, list):
            self._content_data = []
        self._active_thinking_block = None
        running = self._streaming_tools.pop(tool_call_id, None)
        try:
            from app.core.conversation.message_content import make_tool_result_block

            block = make_tool_result_block(
                tool_name=tool_name,
                arguments=arguments,
                result=result,
                success=success,
                tool_call_id=tool_call_id,
                diff=diff,
                echarts=echarts,
            )
        except Exception:
            block = {
                "type": "tool_result",
                "tool_name": tool_name,
                "result": str(result if result is not None else ""),
                "success": bool(success),
                "tool_call_id": tool_call_id or "",
            }
        from app.plugins.contracts.tool_result_view import prepare_result_view
        from app.widgets.card_render_core import _tool_fingerprint

        prepare_result_view(block, self._host)
        if running is not None:
            running.clear()
            running.update(block)
        else:
            self._content_data.append(block)
        if tool_call_id:
            self._finished_tools.add(tool_call_id)
        self.card.meta.setdefault("finished_tool_fingerprints", set()).add(
            _tool_fingerprint(tool_name, arguments or {})
        )
        self._push()

    def update_tool_streaming(self, tool_call_id: str, tool_name: str, partial_args: Optional[dict] = None):
        if not tool_call_id or tool_call_id in self._finished_tools:
            return
        self._active_thinking_block = None
        if not isinstance(self._content_data, list):
            self._content_data = [{"type": "text", "text": str(self._content_data or "")}]
        preview, char_count, add_lines, del_lines = _tool_streaming_preview(tool_name, partial_args, completed=False)
        item = self._streaming_tools.get(tool_call_id)
        if item is None:
            item = self._streaming_tools[tool_call_id] = {"type": "tool_streaming", "tool_call_id": tool_call_id}
            self._content_data.append(item)
        item.update(
            {
                "name": tool_name or "",
                "preview": preview,
                "char_count": char_count,
                "add_lines": add_lines,
                "del_lines": del_lines,
                "completed": False,
            }
        )
        self._push()

    def finish_streaming(self, history: bool = False, force_dock_off: bool = False, immediate: bool = True):
        self._streaming = False
        self._streaming_finished = True if not history else False
        self._is_history = bool(history)
        if self._streaming_tools:
            self._content_data[:] = [b for b in self._content_data if b.get("type") != "tool_streaming"]
            self._streaming_tools.clear()
        if self._footer_timer is not None:
            try:
                self._footer_timer.stop()
            except Exception:
                pass
        self._footer_stats_ts = 0.0
        if self._elapsed_start is not None and "elapsed" not in self.card.meta:
            self.card.meta["elapsed"] = max(0.0, time.time() - self._elapsed_start)
        self._elapsed_start_time = None
        self._retrying = False
        self._push()
        self.lazyRenderCompleted.emit()

    def set_meta_info(self, elapsed: float = None, token_usage: dict = None):
        if elapsed is not None:
            self.card.meta["elapsed"] = elapsed
        if token_usage is not None:
            self.card.meta["token_usage"] = token_usage
        self._push()

    def set_model_name(self, model_name: str, provider_name: str = None, config_id: str = None):
        if model_name is not None:
            self._model_name = model_name
        if provider_name is not None:
            self._provider_name = provider_name
        if config_id is not None:
            self._config_id = config_id
        self._push()

    def set_error_state(self, is_error: bool, error_message: str = ""):
        self._error = bool(is_error)
        self._error_message = error_message or ""
        self._push()

    def start_elapsed_tracking(self):
        self._last_text_time = None
        self._gen_seconds = 0.0
        self._elapsed_start = time.time()
        self._elapsed_start_time = self._elapsed_start
        if self.role == "assistant":
            try:
                self._ensure_footer_timer().start()
            except Exception:
                pass

    # ── 附件 ──────────────────────────────────────────────
    def set_image_attachments(self, paths, fallback_content=None):
        if not isinstance(paths, list):
            paths = []
        self._attachments = [{"path": str(p)} for p in paths if p]
        self._push()

    def set_input_attachments(self, raw_text, paths, image_paths, content):
        self._input_attachments = (raw_text, paths, image_paths, content)
        self._file_paths = [str(p) for p in (paths or []) if p]
        self._attachments = [{"path": p} for p in self._file_paths]
        self._user_text = raw_text if isinstance(raw_text, str) else None
        if isinstance(image_paths, list) and image_paths:
            self._attachments += [{"path": str(p)} for p in image_paths if p]
        self.set_content(content)

    # ── 文本读取 ──────────────────────────────────────────
    def get_plain_text(self) -> str:
        data = self._content_data
        if isinstance(data, str):
            return data
        try:
            self._solidify()
            from app.core.conversation.message_content import content_to_text

            return content_to_text(data)
        except Exception:
            return ""

    # ── 生命周期 / 兼容 no-op ─────────────────────────────
    def ensure_rendered(self, delay_ms: int = 0):
        self._lazy_rendered = True

    def cleanup(self):
        self._view_call("remove_card", self.card.card_id, session_id=self._session_id)

    def set_reasoning_content(self, content: str):
        if not isinstance(self._content_data, list):
            self._content_data = []
        if self._content_data and self._content_data[0].get("type") == "reasoning":
            self._content_data[0].pop("_pend", None)
            self._content_data[0]["content"] = content or ""
        elif content:
            self._content_data.insert(0, {"type": "reasoning", "content": content})
        self._push()

    def set_html_direct(self, html: str):
        self._welcome_html = html or ""
        self._push()

    def run_js(self, js_code: str):
        return None

    def detach_viewer(self):
        return None

    def recyclable_for_pool(self) -> bool:
        return False

    def is_layout_height_settled(self) -> bool:
        return True

    def ensure_inline_panel(self, panel_id: str, *, collapsed: bool = False):
        if self.role != "assistant" or not panel_id:
            return None
        shell = self.native_shell()
        return shell.ensure_inline_panel(panel_id, collapsed=collapsed) if shell is not None else None

    def get_inline_panel(self, panel_id: str):
        return self._shell.get_inline_panel(panel_id) if self._shell is not None else None

    def push_inline_items(self, panel_id: str, items):
        if self.role != "assistant" or not items:
            return 0
        shell = self.native_shell()
        return shell.push_inline_items(panel_id, items) if shell is not None else 0

    def remove_inline_panel(self, panel_id: str):
        if self._shell is not None:
            self._shell.remove_inline_panel(panel_id)

    def finish_tool_streaming(self, tool_call_id: str, tool_name: str, arguments: dict = None):
        item = self._streaming_tools.get(tool_call_id)
        if item is None:
            return
        preview, char_count, add_lines, del_lines = _tool_streaming_preview(tool_name, arguments, completed=True)
        if preview:
            item["preview"] = preview
            item["char_count"] = char_count
            item["add_lines"] = add_lines
            item["del_lines"] = del_lines
        item["completed"] = True
        self._push()

    def remove_tool_streaming(self, tool_call_id: str):
        item = self._streaming_tools.pop(tool_call_id, None)
        if item is not None:
            self._content_data[:] = [b for b in self._content_data if b is not item]
            self._push()

    def set_intervention_mode(self, enabled: bool):
        if enabled:
            self.interventionRequested.emit({"card_id": self.card.card_id, "message": "请求人工干预"})

    def start_streaming_anim(self):
        self._is_history = False
        if not self._streaming:
            self._streaming = True
            self._streaming_finished = False
            self._push()
        if self.role == "assistant":
            try:
                self._ensure_footer_timer().start()
            except Exception:
                pass

    def stop_streaming_anim(self):
        self._is_history = False
        if self._footer_timer is not None:
            try:
                self._footer_timer.stop()
            except Exception:
                pass
        self._footer_stats_ts = 0.0
        if self._streaming:
            self._streaming = False
            self._streaming_finished = True
            self._push()

    def start_retry_anim(self, error_type: str, attempt: int, max_retries: int, wait_time: float):
        self._retrying = True

    def update_retry_status(self, error_type: str, attempt: int, max_retries: int, wait_time: float):
        self._retrying = True

    def stop_retry_anim(self):
        self._retrying = False

    def set_resize_preview_mode(self, enabled: bool):
        return None

    def sync_width(self, force: bool = False, target_width: Optional[int] = None):
        return None

    def pin_layout_height(self, height: int, content_overhead: Optional[int] = None) -> None:
        return None

    def show_history_cover(self):
        return None

    def refresh_theme(self):
        if self._shell is not None:
            self._shell.refresh_theme()
        self._footer_stats_ts = 0.0
        self._push()

    def refresh_identity(self) -> None:
        if self._shell is not None:
            self._shell.refresh_identity()
        try:
            from app.core.infra.message_identity import resolve_for_message

            session_id = str(getattr(self._host, "_current_session_id", "") or "")
            self.card.identity = resolve_for_message(
                self._source_message,
                "user" if self.role == "user" else "assistant",
                session_id=session_id,
                team_agent=str(getattr(self._host, "_team_agent_name", "") or ""),
                window_id=str(getattr(self._host, "_window_id", "") or ""),
            ).to_dict()
        except Exception:
            pass
        self._push()

    def refresh_welcome_data(
        self, recent_sessions=None, top_by_count=None, search_query: str = "", *args, **kwargs
    ) -> None:
        new_recent = list(recent_sessions or [])
        new_top = list(top_by_count or [])
        query = str(search_query or "").strip()
        if new_recent == self._welcome_recent and new_top == self._welcome_top and query == self._welcome_search_query:
            return
        self._welcome_recent = new_recent
        self._welcome_top = new_top
        self._welcome_search_query = query
        if self._welcome_mode != "sessions":
            return
        self._render_welcome()

    def set_welcome_mode(self, mode: str, *, sync_tab: bool = True):
        self._welcome_mode = str(mode or "sessions")
        self._render_welcome()

    def set_welcome_visible(self, visible: bool) -> None:
        self._welcome_visible = bool(visible)
        if self._welcome_visible:
            self._push()

    def _welcome_tab_specs(self) -> list:
        specs = [("sessions", "会话")]
        try:
            import re

            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            for key, info in UIPluginRegistry.get_instance().get_welcome_tabs().items():
                label = str(getattr(info, "label", "") or "").strip()
                label = re.sub(r"^[^\w\u4e00-\u9fff]+", "", label, flags=re.UNICODE).strip() or label
                specs.append((key, label))
        except Exception:
            pass
        return specs

    def _welcome_context(self) -> dict:
        provider = self._welcome_ctx_provider
        if callable(provider):
            try:
                ctx = provider()
                if isinstance(ctx, dict):
                    return ctx
            except Exception:
                pass
        return {}

    def _render_welcome(self) -> None:
        try:
            from html import escape

            from app.widgets.message_card import (
                _EMPTY_WELCOME_HTML,
                _render_welcome_body,
                get_random_greeting,
            )
        except Exception:
            return
        if not self._welcome_greeting:
            try:
                self._welcome_greeting = get_random_greeting()
            except Exception:
                self._welcome_greeting = ""
        mode = self._welcome_mode or "sessions"
        try:
            body = _render_welcome_body(
                mode,
                self._welcome_recent,
                self._welcome_top,
                self._welcome_context(),
                search_query=self._welcome_search_query if mode == "sessions" else "",
            )
        except Exception:
            body = ""
        if mode == "sessions" and body == _EMPTY_WELCOME_HTML:
            try:
                from app.widgets.message_card import _EMPTY_WELCOME_TEXT
            except Exception:
                _EMPTY_WELCOME_TEXT = "输入消息开始对话，按 @ 引用项目文件"
            try:
                from app.widgets.transcript.cards import _icon_data_uri

                icon_uri = _icon_data_uri("drifox", 68)
            except Exception:
                icon_uri = ""
            project = str(self._welcome_context().get("project_name") or "").strip()
            desc = ""
            if project:
                desc += (
                    f'<span style="color:var(--text);font-weight:500">{escape(project)}</span>'
                    '<span style="color:var(--text-muted)"> · </span>'
                )
            desc += f'<span style="color:var(--text-muted)">{escape(_EMPTY_WELCOME_TEXT)}</span>'
            icon_html = f'<img class="welcome-empty-icon" src="{icon_uri}" alt="">' if icon_uri else ""
            body = (
                '<div id="welcome-sessions-root"><div class="welcome-empty-root">'
                f"{icon_html}"
                f'<div class="welcome-empty-title">{escape(self._welcome_greeting)}</div>'
                f'<div class="welcome-empty-desc">{desc}</div>'
                "</div></div>"
            )
        specs = self._welcome_tab_specs()
        self._welcome_tab_ids = [str(key) for key, _label in specs]
        self._welcome_html = body
        self._push()

    def set_welcome_content(self, content=None, *args, **kwargs):
        if isinstance(content, str) and not args and not kwargs:
            self._welcome_html = content
            self._push()
            return
        recent = kwargs.get("recent_sessions")
        top = kwargs.get("top_by_count")
        mode = kwargs.get("mode", "sessions")
        provider = kwargs.get("context_provider")
        if recent is None and args:
            recent = args[0]
            top = args[1] if len(args) > 1 else top
            mode = args[2] if len(args) > 2 else mode
            provider = args[3] if len(args) > 3 else provider
        self._welcome_ctx_provider = provider
        self._welcome_recent = list(recent or [])
        self._welcome_top = list(top or [])
        self._welcome_mode = mode or "sessions"
        self._render_welcome()

    def _subscribe_welcome_tab_refresh(self) -> None:
        from app.core.infra.ui_event_bus import EV_WELCOME_TAB_REFRESHED, UIEventBus

        def _on_refresh(payload):
            mode_key = (payload or {}).get("mode_key")
            if not mode_key or mode_key != self._welcome_mode:
                return
            self._render_welcome()

        self._welcome_refresh_cb = _on_refresh
        UIEventBus.get_instance().subscribe(EV_WELCOME_TAB_REFRESHED, _on_refresh)

    def append_history_blocks(self, blocks: list) -> None:
        if isinstance(blocks, list) and isinstance(self._content_data, list):
            self._active_thinking_block = None
            self._content_data.extend(dict(b) for b in blocks if isinstance(b, dict))
            self._push()

    def rerender_custom_blocks(self, plugin_name: str = "") -> bool:
        return False

    def update_todo_list(self, todos):
        if self.role == "assistant" and (shell := self.native_shell()) is not None:
            return shell.update_todo_list(todos)
        self.card.meta["todos"] = list(todos or [])
        self._push()

    def clear_todo_list(self):
        if self._shell is not None:
            return self._shell.clear_todo_list()
        if "todos" in self.card.meta:
            self.card.meta.pop("todos", None)
            self._push()

    def set_tool_progress_blocks(self, blocks):
        return None

    def render_tool_body(self, tool_call_id: str) -> str:
        """按需渲染折叠工具体，与旧 CodeWebViewer 的 tool_body 通道同源。"""
        target = str(tool_call_id or "")
        if not target:
            return ""
        block = next(
            (
                item
                for item in self._content_data
                if isinstance(item, dict)
                and item.get("type") == "tool_result"
                and str(item.get("tool_call_id") or "") == target
            ),
            None,
        )
        if block is None:
            return ""
        try:
            from app.widgets.render_helpers import render_tool_block

            return render_tool_block(
                str(block.get("name") or ""),
                block.get("arguments") if isinstance(block.get("arguments"), dict) else {},
                result=str(block.get("result") or ""),
                success=block.get("success"),
                collapsed=True,
                tool_call_id=target,
                diff=str(block.get("diff") or ""),
                echarts=block.get("echarts"),
                lazy_body=False,
                body_only=True,
            )
        except Exception:
            return ""

    def is_user_reading_inside(self) -> bool:
        return False

    def wants_outer_max_prelift(self) -> bool:
        return False

    # ── QWidget 兼容面（窗口化/布局代码的空转） ───────────
    def height(self) -> int:
        return 0

    def width(self) -> int:
        return 0

    def isVisible(self) -> bool:
        return True

    def isHidden(self) -> bool:
        return False

    def hide(self) -> None:
        return None

    def show(self) -> None:
        return None

    def setVisible(self, visible: bool) -> None:
        return None

    def deleteLater(self) -> None:
        return None

    def setParent(self, parent) -> None:
        return None

    def parentWidget(self):
        return self._host

    def geometry(self) -> QRect:
        return QRect(0, 0, 0, 0)

    def mapTo(self, *args) -> QPoint:
        return QPoint(0, 0)

    def installEventFilter(self, *args) -> None:
        return None

    def setMinimumHeight(self, *args) -> None:
        return None

    def setMaximumHeight(self, *args) -> None:
        return None

    def update(self) -> None:
        return None

    def y(self) -> int:
        return 0

    def setUpdatesEnabled(self, enabled: bool) -> None:
        return None

    def setGraphicsEffect(self, *args) -> None:
        return None

    def setFixedHeight(self, *args) -> None:
        return None

    def updateGeometry(self) -> None:
        return None

    def setAcceptDrops(self, *args) -> None:
        return None

    def layout(self):
        return None

    def isAncestorOf(self, *args) -> bool:
        return False

    def _refresh_footer_separators(self) -> None:
        return None

    def _apply_welcome_tabs_font(self, *args, **kwargs) -> None:
        return None

    def add_interactive_option(self, option: Dict[str, Any]):
        options = self.card.meta.get("interactive_options")
        if not isinstance(options, list):
            options = self.card.meta["interactive_options"] = []
        options.append(dict(option or {}))
        self._push()

    def add_interactive_options(self, options: List[Dict[str, Any]]):
        if not options:
            return
        current = self.card.meta.get("interactive_options")
        if not isinstance(current, list):
            current = self.card.meta["interactive_options"] = []
        current.extend(dict(opt or {}) for opt in options)
        self._push()
