"""MessageCard 的无 widget 适配层。

``TranscriptCardWidget`` 保持与旧 ``MessageCard`` 相同的信号/方法面（main_widget 与
ui_helpers 的调用点不必重写），但不再创建任何 QWidget / Servo 页面：内容写进
:class:`TranscriptCard`，每次变化经 :class:`TranscriptView` 推送成单页 DOM。
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from PyQt5.QtCore import QObject, QPoint, QRect, pyqtSignal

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
        **kwargs,
    ):
        super().__init__()
        self._host = chat_host if chat_host is not None else parent
        self._view = _resolve_view(self._host)
        self.role = role
        self._is_welcome = role == "welcome"
        self.timestamp = timestamp or ""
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
        self._user_text: Optional[str] = None
        self._welcome_html: Optional[str] = None
        self._attachments: List[dict] = []
        self._file_paths: List[str] = []
        self._streaming_tools: Dict[str, dict] = {}
        self._model_name = model_name or ""
        self._provider_name = provider_name or ""
        self._config_id = config_id or ""
        self._elapsed_start: Optional[float] = None
        self._error = False
        self._error_message = ""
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

    # ── 基础 ──────────────────────────────────────────────
    @property
    def card_id(self) -> str:
        return self.card.card_id

    def _push(self) -> None:
        card = self.card
        register = getattr(self._view, "register_adapter", None)
        if callable(register):
            register(card.card_id, self)
        card.markdown = self._markdown_text()
        card.html = self._welcome_html or ""
        card.streaming = bool(self._streaming)
        card.error = bool(self._error)
        card.error_message = self._error_message
        card.model_name = self._model_name
        card.provider_name = self._provider_name
        card.config_id = self._config_id
        card.attachments = self._attachments
        if self._elapsed_start is not None and not self._streaming:
            card.meta["elapsed"] = max(0.0, time.time() - self._elapsed_start)
        self._view.upsert_card(card)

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
                    item.get("tool_name") or "",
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
        if isinstance(content, str):
            self._content_data = content
        else:
            self._content_data = list(content) if content else []
        self._push()

    def update_content(self, txt):
        if isinstance(txt, list):
            self.set_content(txt)
            return
        self.append_text(txt)

    def append_text(self, text: str, immediate_render: bool = True, *, output_phase=None):
        text = text or ""
        if not text:
            return
        if not isinstance(self._content_data, list):
            self._content_data = [{"type": "text", "text": str(self._content_data or "")}]
        blocks = self._content_data
        if blocks and isinstance(blocks[-1], dict) and blocks[-1].get("type") == "text":
            blocks[-1].setdefault("_pend", []).append(text)
        else:
            blocks.append({"type": "text", "text": "", "_pend": [text]})
        self._push()

    def append_reasoning(self, text: str, defer_render: bool = False, force_new_block: bool = False):
        if not isinstance(self._content_data, list):
            self._content_data = []
        target = None
        if not force_new_block:
            target = self._active_thinking_block if isinstance(self._active_thinking_block, dict) else None
        if target is None:
            for block in reversed(self._content_data):
                if isinstance(block, dict) and block.get("type") == "reasoning":
                    target = block
                    break
        if target is None:
            target = {"type": "reasoning", "content": ""}
            self._content_data.append(target)
        target.setdefault("_pend", []).append(text or "")
        if not defer_render:
            self._push()

    def start_new_thinking_block(self):
        if not isinstance(self._content_data, list):
            self._content_data = []
        self._content_data.append({"type": "reasoning", "content": ""})
        self._active_thinking_block = self._content_data[-1]

    def _maybe_finish_thinking_for_tool(self, tool_call_id: str):
        return None

    def finish_output_phase(self, phase: str):
        return None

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
        if tool_call_id:
            self._streaming_tools.pop(tool_call_id, None)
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
        self._content_data.append(block)
        self._push()

    def update_tool_streaming(self, tool_call_id: str, tool_name: str, partial_args: Optional[dict] = None):
        if not tool_call_id:
            return
        self._streaming_tools[tool_call_id] = {
            "tool_name": tool_name or "",
            "preview": _tool_preview_text(partial_args),
            "char_count": len(json.dumps(partial_args or {}, ensure_ascii=False, default=str)),
        }
        self._push()

    def finish_streaming(self, history: bool = False, force_dock_off: bool = False, immediate: bool = True):
        self._streaming = False
        self._streaming_finished = True
        self._streaming_tools.clear()
        if self._elapsed_start is not None:
            self.card.meta["elapsed"] = max(0.0, time.time() - self._elapsed_start)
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
        self._elapsed_start = time.time()

    # ── 附件 ──────────────────────────────────────────────
    def set_image_attachments(self, paths, fallback_content=None):
        if not isinstance(paths, list):
            paths = []
        self._attachments = [{"path": str(p)} for p in paths if p]
        self._push()

    def set_input_attachments(self, raw_text, paths, image_paths, content):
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
        self._view.remove_card(self.card.card_id)

    def start_streaming_anim(self):
        return None

    def stop_streaming_anim(self):
        return None

    def start_retry_anim(self, error_type: str, attempt: int, max_retries: int, wait_time: float):
        return None

    def update_retry_status(self, error_type: str, attempt: int, max_retries: int, wait_time: float):
        return None

    def stop_retry_anim(self):
        return None

    def set_resize_preview_mode(self, enabled: bool):
        return None

    def sync_width(self, force: bool = False, target_width: Optional[int] = None):
        return None

    def pin_layout_height(self, height: int, content_overhead: Optional[int] = None) -> None:
        return None

    def show_history_cover(self):
        return None

    def refresh_theme(self):
        self._push()

    def refresh_identity(self) -> None:
        return None

    def refresh_welcome_data(self, *args, **kwargs) -> None:
        return None

    def set_welcome_mode(self, mode: str, *, sync_tab: bool = True):
        return None

    def _welcome_tab_specs(self) -> list:
        return []

    def set_welcome_content(self, content=None, *args, **kwargs):
        if isinstance(content, str):
            self._welcome_html = content
            self._push()

    def append_history_blocks(self, blocks: list) -> None:
        if isinstance(blocks, list) and isinstance(self._content_data, list):
            self._content_data.extend(blocks)
            self._push()

    def rerender_custom_blocks(self, plugin_name: str = "") -> bool:
        return False

    def update_todo_list(self, todos):
        self.card.meta["todos"] = list(todos or [])
        self._push()

    def clear_todo_list(self):
        if "todos" in self.card.meta:
            self.card.meta.pop("todos", None)
            self._push()

    def set_tool_progress_blocks(self, blocks):
        return None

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
