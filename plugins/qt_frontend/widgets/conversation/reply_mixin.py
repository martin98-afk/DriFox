"""输入草稿、发送与排队、会话动作和停止后的收尾。"""

from __future__ import annotations

import contextlib
import copy
import ctypes
import os
import threading
import time
import uuid
import weakref
from typing import Any, Dict, List, Optional

import orjson as json
from loguru import logger
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QApplication

from ...dependencies import base_paths, command_parser, engine_messages, event_bus, model_metadata
from ...qt.info_bar import InfoBar
from ...session_client import display_state, session_ids
from ...utils import memory_governor
from ..message_card import MessageCard
from ..tab_manager_window import TabManagerWindow, _waiting_for_submit
from ..ui_helpers import is_session_empty
from .message_batches_mixin import MessageBatchMixin, _chat_message_cards
from .session_support import _bottom_notice, _edit_session, _mw_attr
from .team_state import _mw_team_current_session_id, _mw_team_member_id


def _consume_preview(card, units):
    """一个回调可能合并了已显示与未显示的片段，只扣掉切回快照已包含的前缀。"""
    pending = getattr(card, "__dict__", {}).get("_pending_preview_units", 0)
    if not pending:
        return 0
    used = min(units, pending)
    card._pending_preview_units = pending - used
    return used


def _take_pending_navigation(window, token):
    """回执只领取本轮的导航。提交失败也要释放回调和它持有的历史记录。"""
    pending = window.__dict__.get("_navigation_after_send")
    if pending and pending[0] is token:
        window._navigation_after_send = None
        return pending[1]
    return None


def _settle_waiting_followups(window, token, accepted):
    """首条确认后才按原顺序交给服务。停止或拒绝时保留为可编辑的未发送消息。"""
    if _mw_attr(window, "_submitting_reply_token") is token:
        window._submitting_reply_token = None
    for entry in list(_mw_attr(window, "_pending_message_queue", ())):
        if entry.get("waiting_for") is token and token is not None:
            entry.pop("waiting_for")
            if accepted:
                _submit_queue_entry(window, entry)
            else:
                entry["state"] = "failed"


def _submit_queue_entry(self, entry):
    sid = entry["session_id"]

    def settled(sent, error=None, queued=False):
        if getattr(self, "_is_destroyed", False) or entry not in self._pending_message_queue:
            return
        if not sent:
            entry["state"] = "failed"
            logger.warning(f"[Queue] 排队提交失败 {error}")
            InfoBar.warning(title="排队发送失败", content="消息已保留，可手动插入或删除", parent=self)
        elif entry.get("state") == "submitting":
            entry["state"] = "queued"

    entry["state"] = "submitting"
    try:
        text, options = self._queue_payload(entry)
        if parent := entry.get("parent_request_id"):
            options["_queue_parent"] = parent
        result = self.backend.queue_message(sid, entry["id"], text, options, _settled=settled)
    except Exception as exc:
        settled(False, exc)
    else:
        if result is not None:
            settled(result)


def _visible_queue_entry(window, msg_id):
    # 排队卡片的信号可能在切页后才送达，不能从后台会话取走条目再插到前台。
    sid = getattr(window, "_current_session_id", "") or ""
    manager = _mw_attr(window, "session_manager")
    if manager:
        current = getattr(manager.get_current_session(), "session_id", None)
        if not current or (sid and current != sid):
            return None
        sid = current
    return next(
        (e for e in window._pending_message_queue if e["id"] == msg_id and (e.get("session_id") or "") == sid), None
    )


def resolve_busy_behavior(behavior: str, inverse: bool) -> str:
    """繁忙时行为判定：设置项 + Ctrl+Enter 互反（模块级纯函数便于测试）

    Args:
        behavior: 设置项值，"interject"（插话发送）或 "queue"（排队发送）；
                  非法值回落 "interject"
        inverse:  True 表示 Ctrl+Enter 触发，恒为设置项的另一行为

    Returns:
        "interject" 或 "queue"
    """
    base = behavior if behavior in ("queue", "interject") else "interject"
    if inverse:
        return "queue" if base == "interject" else "interject"
    return base


def _input_image_gallery(attachments, path: str):
    """输入框图片附件 → (画廊项, 当前序号, 对应附件路径)；不足两张返回 (None, 0, [path])。"""
    from ..bottom_input_area import AttachmentChip
    from ..image_gallery import image_from_source

    items, sources = [], []
    index, matched = 0, False
    norm_path = os.path.normcase(os.path.normpath(path))
    for attachment in attachments:
        if not AttachmentChip.supports_image_preview(attachment):
            continue
        item = image_from_source(attachment)
        if item is None or not item.path:
            continue
        if attachment == path or (not matched and os.path.normcase(item.path) == norm_path):
            index, matched = len(items), True
        items.append(item)
        sources.append(attachment)
    if not matched or len(items) < 2:
        return None, 0, [path]
    return items, index, sources


from .window_host import ConversationHost


class ReplyMixin(ConversationHost):
    # ==================== 历史模式附件管理 ====================

    # ==================== 附件管理 ====================
    #
    # _attachments 保存完整路径；普通文件以胶囊定位，媒体只在上方预览。

    #: 媒体按页显示，限制多图时输入区的占用。
    _MAX_VISIBLE_CHIPS = 6

    def _preview_input_image(self, path: str):
        from ..image_gallery import PreviewRead

        if path not in self._attachments:
            return
        if not self.input_area._wait_pending_image_saves():
            self.input_area._warn_image_save_pending()
            return
        if path not in self._attachments:
            return
        self._input_preview_target = (path, self._input_draft_key())
        if self.__dict__.get("_input_preview_job") is None:
            self._input_preview_job = PreviewRead(path)
            self._input_preview_job.start(self._input_preview_loaded)

    def _input_preview_loaded(self, image):
        from PyQt5.QtGui import QPixmap

        from ..image_lightbox import ImageLightbox

        job, self._input_preview_job = self._input_preview_job, None
        target, self._input_preview_target = self._input_preview_target, None
        if not target or not self.isVisible() or self.__dict__.get("_is_destroyed", False):
            return
        path, draft = target
        if path not in self._attachments or draft != self._input_draft_key():
            return
        if job.path != path:
            # 快速点击不同附件时只打开最后一张。
            self._preview_input_image(path)
            return
        if image.isNull():
            InfoBar.warning(title="无法预览图片", content=job.error or "图片解码失败", parent=self.window())
            return
        gallery, index, sources = _input_image_gallery(self._attachments, path)
        dialog = ImageLightbox(
            QPixmap.fromImage(image),
            self,
            annotation_dir=(base_paths.get_app_data_dir() / "screenshots" / "annotated").resolve(),
            gallery=gallery,
            index=index,
        )
        try:
            edited = dialog.annotations.output_path if dialog.exec_() and dialog.annotations is not None else None
            edited_index = dialog.index
        finally:
            dialog.deleteLater()
        # 画廊里切到别的附件再标注时，替换的是被标注的那张，不是最初点开的那张。
        source = sources[edited_index] if gallery is not None and 0 <= edited_index < len(sources) else path
        if edited and source in self._attachments and draft == self._input_draft_key():
            self.input_area.replace_image_reference(source, os.path.normpath(edited), self._attachments)
            self.input_area.setFocus()

    def inject_image_to_input(self, path: str):
        """把一张图片作为新附件加入输入框（预览「注入输入框」的统一入口）

        图片与拖放/粘贴走同一条通道，不改变正文。
        """
        if not path or not os.path.exists(path):
            return
        if path in self._attachments:
            self.input_area.setFocus()
            return
        self._on_files_dropped([path])
        self.input_area.setFocus()

    def _input_draft_key(self, session_id: str = "", session=None) -> str:
        """输入草稿归属 key：空白新建页按项目隔离（每项目独立草稿），普通会话按 session_id。

        新建页每次切项目/新建都会换 session_id，按 session_id 存草稿会在切项目时
        丢失；空白会话改按项目 key 存，切回项目时恢复各自草稿。
        """
        sid = str(session_id or "")
        if not sid and session is None and (activation := self.__dict__.get("_history_activation_pending")):
            session = activation["previous"]
        if session is None:
            try:
                mgr = self.__dict__.get("session_manager")
                cur = mgr.get_current_session() if mgr is not None else None
                if cur is not None and (not sid or str(getattr(cur, "session_id", "") or "") == sid):
                    session = cur
            except Exception:
                session = None
        if not sid and session is not None:
            sid = str(getattr(session, "session_id", "") or "")
        if not sid:
            sid = str(self.__dict__.get("_current_session_id", "") or "")
        if session is not None:
            try:
                # 在首条用户消息写入前也归入正在发送的会话。
                if sid and sid == self.__dict__.get("_current_session_id") and self.__dict__.get("_is_streaming"):
                    return sid
                # 只复用同一会话同一版消息的判空结果，避免逐键重扫前置 hook 和长正文。
                # 团队身份、项目均可独立变化，仍在下方实时读取。
                version = getattr(session, "_messages_version", None)
                if version is not None and hasattr(session, "__weakref__"):
                    count = len(session.messages)
                    cached = self.__dict__.get("_draft_session_empty")
                    if cached and cached[0]() is session and cached[1] == version and cached[2] == count:
                        empty = cached[3]
                    else:
                        empty = is_session_empty(session)
                        self._draft_session_empty = (weakref.ref(session), version, count, empty)
                else:
                    empty = is_session_empty(session)
                if empty:
                    # 团队成员创建时已有独立会话。首封来信不能把输入框从项目草稿切到另一份空草稿。
                    from ...dependencies import tools_team_members

                    if sid and tools_team_members.session_team_meta(session):
                        return sid
                    project = str(self.__dict__.get("_current_project", "") or "")
                    return f"__draft__:{project}"
            except Exception:
                pass
        return sid

    def _on_input_history_position(self, position: int, total: int) -> None:
        # 从只读回看进入编辑时，原地沿用的附件不会再触发增删信号。
        if not position:
            self._sync_input_draft_attachments()

    def _on_input_draft_text_changed(self, text: str = ""):
        """输入框文本变化 → 记入当前会话/项目草稿页的草稿缓存（供切换时恢复）

        text 由 input_area._on_text_changed 复用已取的 toPlainText 快照传入，
        避免每键再多一次 O(n) 全文拷贝；无参调用时回退自取。
        """
        if self.__dict__.get("_restoring_input_draft", False):
            return
        # 仅回看时和附件缓存保持一致，避免换回会话后把历史正文配到原草稿的图片上。
        area = self.__dict__.get("input_area")
        if getattr(area, "_history_index", -1) >= 0:
            return
        key = self._input_draft_key()
        if not key:
            return
        if text is None:
            try:
                text = self.input_area.toPlainText()
            except Exception:
                return
        self._input_draft_owner = key
        drafts = self.__dict__.setdefault("_input_draft_texts", {})
        links = self.__dict__.setdefault("_input_draft_refs", {})
        if text and area is not None and getattr(area, "_session_refs", None):
            links[key] = area.session_references(text)
        else:
            links.pop(key, None)
        if text:
            drafts[key] = text
        else:
            drafts.pop(key, None)

    def _restore_input_draft_for_session(self, session_id: str | None) -> None:
        """切会话后恢复该会话缓存的输入框文本与附件（无草稿则清空为空白）

        程序化回填期间禁用「文本 → 附件」反向同步与斜杠触发，避免恢复动作
        被误判成用户删掉了占位符 / 自动弹出命令卡片。
        """
        sid = str(session_id or "")
        input_area = self.__dict__.get("input_area")
        if not sid or input_area is None:
            return
        if hasattr(input_area, "dismiss_suggestion"):
            input_area.dismiss_suggestion()
        draft_key = self._input_draft_key(sid)
        previous_owner = self.__dict__.get("_input_draft_owner")
        self._input_draft_owner = draft_key
        drafts = self.__dict__.get("_input_draft_texts") or {}
        target = drafts.get(draft_key, "")
        draft_atts = self.__dict__.get("_input_draft_attachments") or {}
        target_atts = list(draft_atts.get(draft_key) or [])
        target_refs = (self.__dict__.get("_input_draft_refs") or {}).get(draft_key)
        current_atts = list(self.__dict__.get("_attachments") or [])
        try:
            if (
                getattr(input_area, "_history_index", -1) < 0
                and input_area.toPlainText() == target
                and current_atts == target_atts
                and (getattr(input_area, "_session_refs", None) or []) == (target_refs or [])
            ):
                # 文本相同也可能属于另一份草稿。复用排版，但不把撤销和重做记录带过去。
                if previous_owner != draft_key:
                    input_area.document().clearUndoRedoStacks()
                return
        except Exception:
            return
        from PyQt5.QtGui import QTextCursor

        self._restoring_input_draft = True
        try:
            input_area._reset_history_mode()
            input_area._suppress_slash_trigger = target.strip().startswith("/")
            input_area.set_attachment_sync_enabled(False)
            try:
                getattr(input_area, "restore_draft_text", input_area.setPlainText)(target)
                # 附件栏随会话切换（附件按草稿 key 缓存，空则清空）
                if current_atts != target_atts:
                    self._attachments = list(target_atts)
                    self._attachment_page = 0
                    if hasattr(self, "_rebuild_attachment_chips"):
                        # 复用相同路径的缩略图，差异项由附件栏统一移除。
                        self._rebuild_attachment_chips()
                if target or target_atts:
                    # 历史恢复同口径：[[basename]] / @名字 依目标附件与提及提供者还原胶囊外观
                    if target_refs:
                        input_area.convert_placeholders_to_mentions(target_atts, target_refs)
                    else:
                        input_area.convert_placeholders_to_mentions(target_atts)
            finally:
                input_area.set_attachment_sync_enabled(True)
            cursor = input_area.textCursor()
            cursor.movePosition(QTextCursor.End)
            input_area.setTextCursor(cursor)
        except Exception as e:
            logger.debug(f"[InputDraft] 恢复会话输入草稿失败: {e}")
        finally:
            self._restoring_input_draft = False

    def _clear_input_area(self):
        """清空输入框，且不触发「文本 → 附件」反向同步

        发送 / 命令执行路径会连续改动文本与附件列表。若直接 input_area.clear()，
        正文里残留的 [[...]] 占位符随文本一起消失，会被反向同步误判成
        「用户删除了附件引用」，进而把附件也删掉。

        这在命令降级时是实打实的数据丢失：_execute_command 返回 False 时附件应当
        保留、继续走普通发送流程（review#15-#2 的修复），若被这层误删就会静默吞掉。
        """
        self.input_area.set_attachment_sync_enabled(False)
        try:
            self.input_area.clear()
        finally:
            self.input_area.set_attachment_sync_enabled(True)

    # ==================== 发送消息 ====================

    def send_preset_question(self, question: str):
        if not isinstance(question, str) or not question.strip():
            return
        self._on_send_clicked(user_text=question.strip())

    def _apply_agent_command_permissions(self, agent_name: str):
        if not self.backend.apply_agent_permissions(agent_name):
            logger.warning(f"[AgentCommand] 智能体权限未就绪: {agent_name}")
            return

        # 主动刷新工具控制卡片(确保立即显示 agent 权限,避免信号时序问题)
        self._ensure_tool_control_card()
        self._tool_control_card.refresh()

    def _on_send_clicked_inverse(self):
        """Ctrl+Enter 发送入口：繁忙时恒为设置项的另一行为

        新会话（空会话）状态下发送后自动进入唯一新建页草稿：本窗口（草稿首条
        消息已转正为标签页）继续运行，新建页草稿承接下一个任务；新建失败不影响当前发送。
        """
        session = self.session_manager.get_current_session() if getattr(self, "session_manager", None) else None
        start_fresh = (
            session is not None
            and not self._is_streaming
            and self._deferred_send_pending <= 0
            and is_session_empty(session)
        )
        self._on_send_clicked(inverse=True)
        if not (start_fresh and self._is_streaming):
            return
        # 发送推迟到下一 tick 才真正启动（_do_deferred_send → _finish_deferred_send），
        # 此刻同步 enter_new_chat 会就地新建会话，把刚发起的发送作废（_owns_deferred_send
        # 的流式标志 / 会话校验失败）。登记本轮助手卡片，等发送真正启动后再新建草稿页。
        card = self.__dict__.get("_current_assistant_card")
        if card is None:
            return
        self._pending_fresh_draft_card = card

    def _open_fresh_draft_after_send(self):
        """空会话 Ctrl+Enter 发送已启动：进入新建页草稿承接下一个任务"""
        tm = TabManagerWindow.get_instance()
        if tm is None:
            return
        new = tm.enter_new_chat(temp_scope=self.__dict__.get("_is_temp_scope", False))
        if new is not None:
            QTimer.singleShot(0, lambda: new._safe_timer_call(new._focus_input_if_active))

    def _team_retry_cards(self, mail):
        """重试紧邻的未答来信时，沿用同一轮的引用及答复位置。"""
        session = self.session_manager.get_current_session()
        pending = engine_messages.unanswered_team_mail(session.messages, mail) if session else None
        turn_id = engine_messages.user_turn_id(pending)
        if not turn_id:
            return None, None, None
        user = reply = None
        for card in _chat_message_cards(self.chat_layout):
            if getattr(card, "_turn_id", None) != turn_id:
                continue
            if card.role == "user":
                user = card
            elif card.role == "assistant" and card.error:
                reply = card
        return turn_id, user, reply

    def _on_send_clicked(
        self,
        user_text: str = "",
        hook_event: Optional[str] = None,
        preserve_input: bool = False,
        inverse: bool = False,
        ephemeral: bool = False,
        attachment_paths=None,
        session_ticket=None,
        session_input=None,
        team_mail: Optional[dict] = None,
    ):
        """发送消息（用户主动发送 / 系统自动发送共用）。

        preserve_input=True：系统自动发送（如团队任务邮件 _process_team_task），
        不清空用户输入框/附件、不记录输入历史——用户正在编辑的内容必须原样保留。
        ephemeral=True：交接自动继续等系统触发——消息只进本轮请求，不写 session、
        不渲染气泡、不进历史。
        """
        if getattr(self, "_is_destroyed", False):
            return

        if self.__dict__.get("_history_activation_pending"):
            # 允许继续编辑草稿，但在权威选择回执前不发送到不确定的会话。
            InfoBar.warning("正在切换会话", "草稿已保留，切换完成后再发送。", parent=self.window())
            return False

        # 撤销最后一问会移除历史记录，但重发仍使用原会话。模型选择和排队都需要它的 ID。
        if self._current_session_id is None:
            session = self.session_manager.get_current_session()
            if session is not None:
                self._current_session_id = session.session_id

        history = self.__dict__.get("history_manager")
        display = display_state(_mw_attr(self, "backend"), self._current_session_id)
        # 这里只负责提前提示，后端仍在 _reserve_session_send 中与归档互斥。
        if history and (
            display.get("archiving", True)
            and getattr(history, "is_archiving", lambda _: False)(self._current_session_id) is True
        ):
            InfoBar.warning("会话正在归档", "请在其他会话中发送。", parent=self.window())
            return
        # 用户已选择在当前会话发送，迟到的历史读取不得再切走。
        self._pending_history_load = None
        self._loading_session_id = ""

        # 🛡️ 清零会话切换哨兵：用户即将发起新 AI 请求，worker 的旧回调通道已无意义，
        # 后续 _on_messages_updated / _do_post_stream_cleanup 应正常处理新会话。
        self._session_switched = False
        # 🐛 用户主动发消息 = 明确表达「我要看最新内容」，必须恢复底部跟随。
        # 否则：用户上滚看过历史后再发消息，新回复会被 away 守卫拦住不滚底，
        # 表现为「发了消息没反应」。守卫越强，这个复位点就越不能少。
        self._reset_bottom_follow()

        # 独占模式拦截已移除（用户决策 2026-08-21）：同新建会话——其他标签页
        # 对话不受 autoloop 运行影响（运行卡仅物理覆盖发起 tab 的对话区）。

        draft_key = None
        if not user_text and attachment_paths is None:
            user_text = self.input_area.toPlainText()
            # 多行代码的首行缩进和末尾换行属于原文，空白输入仍按空消息处理。
            if "\n" not in user_text or not user_text.strip():
                user_text = user_text.strip()
            if not preserve_input and not hook_event and (self._is_streaming or self._deferred_send_pending > 0):
                # 只合并同一份未派发的输入。定时任务、主动重发及重新输入的相同文字仍是独立请求。
                draft_key = (
                    self._current_session_id,
                    _mw_attr(self, "_reply_token"),
                    id(self.input_area),
                    self.input_area.document().revision(),
                    user_text,
                    tuple(self._attachments),
                )
                if draft_key in self.__dict__.get("_pending_busy_sends", {}):
                    return

        if not user_text and not (self._attachments if attachment_paths is None else attachment_paths):
            return

        # 纯附件无文字时给一个占位文本
        if not user_text:
            user_text = ""

        if user_text and not preserve_input and not hook_event and not ephemeral:
            from ..context_review import confirm_input

            if not confirm_input(self, user_text):
                if not self._is_streaming:
                    self.input_area.toggle_send_button(True)
                return

        # ---- 记录输入到历史（含当前附件路径）----
        # 🛡️ 系统自动发送（preserve_input）不记录：邮件文本不是用户输入，
        # 记入历史会污染 ↑ 键回溯（用户会看到莫名其妙的邮件内容）。
        session_refs = []
        if not preserve_input:
            if not hook_event and not ephemeral and isinstance(getattr(self.input_area, "_session_refs", None), list):
                session_refs = self.input_area.session_references(user_text)
            history_paths = self._attachments if attachment_paths is None else attachment_paths
            self._record_input_history(user_text, list(history_paths))

        # 新的用户输入重新解析提示词。失败/取消的前一条不能污染本轮。
        if not preserve_input and not hook_event and not ephemeral:
            pending_session = self.session_manager.get_current_session()
            pending_meta = getattr(pending_session, "metadata", None)
            if isinstance(pending_meta, dict):
                pending_meta.pop("_pending_command", None)
                pending_meta.pop("_pending_skill", None)

        # ---- 内置命令拦截（优先检查，不打断对话）----
        cmd_mgr = command_parser.CommandManager.get_instance()
        # 从卡片选中项获取偏好类型（选提示词就按提示词执行，选智能体就按智能体执行）
        cmd_name = command_parser.CommandManager.parse_command_name(user_text) or ""
        preferred_display_type = self.input_area.pop_card_selected_type(cmd_name)
        cmd_result = cmd_mgr.execute(user_text, preferred_display_type=preferred_display_type)
        if cmd_result is not None:
            match cmd_result.type:
                case command_parser.CommandType.FUNCTION:
                    # 函数型命令：统一走 handler 执行（_execute_command）。
                    # handler 内部可抛 CommandNeedDegrade 降级到 prompt 注入
                    # （如 /team --create=xxx 无 handler、/team --load= 遇缺失成员、
                    # 插件 FUNCTION 命令无处理器注册）——_execute_command 捕获后
                    # 写 _pending_command 并置 _team_load_degraded=True。
                    if not preserve_input:
                        self._clear_input_area()
                    # ⚠️ review#15-#2：附件仅在 handler 实际执行成功后清除
                    # （_execute_command 返回 True）。降级到 prompt 注入时命令
                    # 未真正执行（如插件无 handler 命令 /team --create=），附件
                    # 保留走后续普通发送流程——_build_user_text_with_attachments
                    # 把附件文本拼入 user_text 发给 AI，避免附件静默丢失。
                    # 流式期间执行命令要保留停止按钮。
                    if not self._is_streaming:
                        self.input_area.toggle_send_button(True)
                    if self._execute_command(cmd_result.command_name, cmd_result.remainder) and not preserve_input:
                        self._clear_attachments()
                    # 🆕 降级到 prompt 注入：_execute_command 捕获 CommandNeedDegrade 后
                    # 已写 _pending_command 并置 _team_load_degraded=True。清除标记并继续
                    # 走 engine.send_message，user_text 保留原始 /cmd ... 文本，
                    # 由 inject_command_prompt hook 注入提示词（与 PROMPT 命令一致）。
                    if getattr(self, "_team_load_degraded", False):
                        self._team_load_degraded = False
                        # 继续走后续流程
                    else:
                        return
                case command_parser.CommandType.SUBAGENT:
                    # 子智能体命令：触发子智能体任务，不替换提示词
                    # 流式期间执行命令要保留停止按钮。
                    if not self._is_streaming:
                        self.input_area.toggle_send_button(True)
                    self._execute_subagent_task(
                        cmd_result.command_name,
                        cmd_result.subagent_task,
                        with_context=cmd_result.subagent_with_context,
                        model_value=cmd_result.subagent_model_value,
                    )
                    return
                case command_parser.CommandType.PROMPT | command_parser.CommandType.AGENT:
                    # 智能体命令(非子智能体)：自动注入其设定的工具权限
                    # PROMPT 和 AGENT 类型均可触发（用户可能在卡片选了"提示词"而非"智能体"）
                    self._apply_agent_command_permissions(cmd_result.command_name)
                    # 提示词替换命令：prompt_sections 按参数过滤 body 段落
                    selected_text = cmd_mgr.select_prompt(cmd_result.command_name, cmd_result.remainder)
                    if not selected_text:
                        selected_text = cmd_result.replacement  # 无匹配/无 sections → 完整 body
                    # 🆕 改为 PreUserMessage hook 注入模式：
                    # 不再直接替换 user_text，而是将命令信息存入 session.metadata，
                    # 供 engine.py → PreUserMessage hook 读取并注入提示词。
                    session = self.session_manager.get_current_session()
                    if session:
                        session.metadata.pop("_pending_skill", None)
                        session.metadata["_pending_command"] = {
                            "prompt_text": selected_text,
                            "command_name": cmd_result.command_name,
                            "remainder": cmd_result.remainder or "",
                        }
                    # 用户消息保持原始输入不变（含 /xxx 前缀）
                    # 命令提示词已通过 hook 注入，不再替换 user_text
        # ---- 内置命令拦截结束 ----

        # ---- 技能名称替换：/skillname → hook 注入技能内容 ----
        if cmd_result is None and user_text.startswith("/"):
            from ...dependencies import base_resources

            parts = user_text[1:].split(maxsplit=1)
            if parts:
                # 确定实际技能名：优先用完整名 parts[0] 查找，失败才回退到 raw_name
                # 修复：parse_suffixed_name 会把技能真名"my-skill"错误截断为"my"，
                # 导致 get_skill_by_name("my") 查不到（技能实际叫"my-skill"）
                raw_name, _ = command_parser.CommandManager.parse_suffixed_name(parts[0])
                _proj_wd = self._get_current_workdir() or None
                skill = base_resources.get_skill_by_name(parts[0], project_dir=_proj_wd)
                if skill:
                    skill_name = parts[0]
                elif raw_name:
                    skill = base_resources.get_skill_by_name(raw_name, project_dir=_proj_wd)
                    skill_name = raw_name if skill else parts[0]
                else:
                    skill_name = parts[0]
                if skill:
                    remainder = parts[1] if len(parts) > 1 else ""
                    # ── --enable / --disable 作为 FUNCTION 命令执行 ──
                    if remainder == "--enable":
                        self._execute_skill_toggle(skill_name, enable=True)
                        return
                    elif remainder == "--disable":
                        self._execute_skill_toggle(skill_name, enable=False)
                        return
                    # 🆕 直接调用 load_skill 读取技能内容，通过 PreUserMessage hook 注入
                    from ...dependencies import base_resources

                    success, content, workspace = base_resources.load_skill(skill_name, project_dir=_proj_wd)
                    if not success:
                        logger.warning(f"[Skill] load_skill failed for '{skill_name}': content={len(content)}")
                    if success:
                        session = self.session_manager.get_current_session()
                        if session:
                            # 🛡️ 清除可能残留的旧 pending_command（防止劫持技能注入）
                            session.metadata.pop("_pending_command", None)
                            session.metadata["_pending_skill"] = {
                                "name": skill_name,
                                "content": content,
                                "workspace": workspace,
                                "remainder": remainder or "",
                            }
                    # 用户消息保持原始输入不变（含 /xxx 前缀）
                    # 技能内容已通过 hook 注入，不再替换 user_text
        # ---- 技能替换结束 ----

        # ---- 检查模型配置（用于后续判断图片支持）----
        # 历史会话仍可能携带已停用的模型名。和模型选择器共用停用规则，保留原草稿和附件。
        from ...dependencies import provider_save_plan

        llm_config = self._get_session_model_config(str(getattr(self, "_current_session_id", "") or "")) or {}
        _model_name = str(llm_config.get("模型名称") or "").strip()
        if not _model_name or provider_save_plan.is_model_disabled(_model_name, llm_config):
            setup_id = str(llm_config.get("config_id") or "")
            models = llm_config.get("模型列表")
            if (
                setup_id
                and setup_id in self._valid_configs
                and isinstance(models, list)
                and not provider_save_plan.filter_disabled_models(
                    [name for name in models if isinstance(name, str) and name], llm_config
                )
            ):
                self._show_missing_model_warning(setup_id=setup_id)
            elif _model_name:
                self._show_missing_model_warning(disabled=True)
            else:
                self._show_missing_model_warning()
            return

        # 检查当前模型是否支持视觉（effective：声明_支持图像非空时以声明为准，P1-9 批 d）
        _model_caps = model_metadata.resolve_model_capabilities(llm_config)
        _supports_vision = bool(_model_caps.get("supports_vision"))

        # ---- 拼接附件路径到用户文本 + 图片附件处理 ----
        # 性能优化：图片 base64 编码是同步 IO + CPU 重活（1MB≈6ms, 5MB≈30ms），
        # 主线程做会让用户在发截图时感知到卡顿。改为只收集路径，编码推迟到
        # _do_deferred_send 闭包内执行（紧挨在 send_message 之前），那时
        # UI 已渲染完成，STOP 按钮已可见，AI 等待状态已显示给用户。
        # 🛡️ 系统自动发送（preserve_input）：跳过附件拼接，用户挂载的附件
        # 属于正在编辑的内容，不属于本次自动发送的邮件文本。
        attachments = (
            attachment_paths if attachment_paths is not None else ([] if preserve_input else self._attachments)
        )
        _image_paths: list[str] = []  # 仅收集图片路径，编码推迟
        # 原始输入元数据（构建前捕获）：占位符形式正文 + 全量附件路径，随消息落库，
        # 供「撤销到这里」保真回填（重建 chips + 胶囊）；preserve_input（系统自动
        # 发送）的附件属于正在编辑的内容，不属于本条消息，不挂标（与下方拼接分支同口径）
        _raw_input_text: Optional[str] = user_text if session_refs else None
        _input_attachments: Optional[list] = None
        if attachments:
            _raw_input_text = user_text
            _input_attachments = list(attachments)
            user_text, _image_paths = self._prepare_attachments(
                user_text, attachments, _supports_vision, **({"session_refs": session_refs} if session_refs else {})
            )

        input_meta = (
            {"_input_attachments": _input_attachments, "_raw_input_text": _raw_input_text} if _input_attachments else {}
        )
        if session_refs:
            input_meta.update(_session_refs=session_refs, _raw_input_text=_raw_input_text)
        if team_mail and hook_event == "TeamMail":
            input_meta["_team_mail"] = team_mail
        # 非函数命令：繁忙时按设置项路由（插话/排队），Ctrl+Enter 恒为另一行为。
        # 命令/技能拦截在本分支之前，行为不变（永不排队）。
        # 在途 send 也算繁忙：_is_streaming=False 但前一条已登记 defer 未启动时，
        # 直接走发送路径会并发开两轮（后一轮被 execute 拒绝后回滚 UI 成半死态）。
        if self._is_streaming or self._deferred_send_pending > 0:
            from ...dependencies import base_settings

            behavior = resolve_busy_behavior(base_settings().busy_enter_behavior.value, inverse)
            # 🛡️ 延迟一 tick 复核 worker 真实状态再派发：UI 的 _is_streaming 在流式
            # 收尾阶段领先于 worker（worker 已退出、finished_with_content 尚未派发），
            # 此时按「繁忙」入队即孤儿——插话进 hook 队列无人消费、排队等不到
            # _on_stream_finished 的续发调度，表现为「发了消息 AI 无响应」。
            self._schedule_busy_send(
                user_text,
                _image_paths,
                behavior,
                preserve_input,
                hook_event,
                draft_key=draft_key,
                **({"input_meta": input_meta} if input_meta else {}),
            )
            return

        # 🛡️ 不清除截断哨兵！若此前发生过截断（撤销/删除），哨兵仍然有效，
        # 可在 event loop 后续处理中拦截旧 worker 的 finished_with_messages 回调（先于
        # 本函数返回后的 timer 事件到达），防止旧 worker 的过期数据覆盖已截断的会话。
        # 哨兵将在 _do_deferred_send 中新 worker 启动前被清除（见其内部逻辑）。
        if self._truncation_sentinel is not None:
            self._pending_send_after_truncation = True
            # 保存用户消息文本指纹，用于后续区分新旧 worker 的消息
            # （当新旧 worker 用户消息数相同时，通过检查消息是否包含此文本来识别）
            self._pending_send_user_text = user_text

        # 唯一新建页草稿：发出首条消息才在左侧生成对应标签页
        if not ephemeral and not hook_event:
            self._promote_draft_tab()

        if footer := self.__dict__.get("_welcome_footer"):
            footer.detach(animate=True)
        self._hide_welcome_cards()

        if not preserve_input:
            self._clear_input_area()
            self._clear_attachments()
        # 视觉模型时图片以 multimodal 注入：卡片同步预览 + session 消息打标记（恢复会话可回显）
        # hook_event 透传：TeamMail 等系统注入消息的身份按消息源解析（显示成员名而非用户名）
        turn_id = user_card = assistant_card = None
        if team_mail and hook_event == "TeamMail" and not ephemeral:
            turn_id, user_card, assistant_card = self._team_retry_cards(team_mail)
        if user_card is not None:
            user_card._existing_team_turn = True
        if not turn_id and not ephemeral:
            turn_id = uuid.uuid4().hex
        location = {}
        user_card = user_card or self._append_user_message(
            user_text,
            **({"submit_location": location} if display else {}),
            scroll=not ephemeral,
            image_attachments=_image_paths or None,
            input_meta=input_meta,
            source_message={"role": "user", "content": user_text, "_hook_event": hook_event} if hook_event else None,
        )
        if location:
            user_card._submit_location = location
        user_card._turn_id = turn_id
        user_card._restore_on_rejection = not (preserve_input or hook_event or ephemeral)
        if ephemeral:
            # 交接自动继续：卡片占位保持 batch 结构一致，但用户不可见
            # （session 里也没有这条消息，切走再切回重建时自然消失）
            user_card.setVisible(False)

        if assistant_card is not None:
            assistant_card.set_error_state(False)
            assistant_card.set_model_name(self._current_model_name, config_id=self._current_provider_name)
        else:
            assistant_card = self._append_assistant_message(
                model_name=self._current_model_name,
                config_id=self._current_provider_name,
            )

        assistant_card._turn_id = turn_id
        assistant_card._submit_request_id = uuid.uuid4().hex
        if _raw_input_text and _raw_input_text.startswith("/ui-plugin-studio "):
            from ...contracts.message_layout import studio_mode

            assistant_card._studio_flow = True
            assistant_card._output_mode = studio_mode(assistant_card._output_mode)
            if getattr(assistant_card, "viewer", None) is not None:
                assistant_card.viewer._output_mode = assistant_card._output_mode
        if session_ticket:
            assistant_card._session_ticket = session_ticket
            assistant_card._session_input = session_input

        # 先设置当前卡片（必须在 send_message 之前，否则回调触发时 _current_assistant_card 为 None）
        self._reply_token = object()
        self._current_assistant_card = assistant_card
        # 记录响应开始时间（供 _on_stream_finished 计算持续时间）
        self._response_start_time = time.time()
        assistant_card.start_elapsed_tracking()
        self._is_streaming = True
        self._toggle_send_stop(True)

        # 捕获 session 和本轮提示词，图片编码/下一拍期间的其他发送不能覆盖它。
        session = self.session_manager.get_current_session()
        turn_prompt = self._take_busy_turn_prompt(session, user_text) if not hook_event and not ephemeral else {}
        if ephemeral and session is not None:
            assistant_card._ephemeral_message_start = len(session.messages)

        # 推迟 send_message 到下一 event loop tick：
        # 让 Qt 先把刚刚创建的 user/assistant 卡片 + STOP 按钮绘制到屏幕，
        # 接着提交命令，后端完成 Hook 和模型消息构建后异步回执。
        # 用户立即看到"等待 AI"状态，AI 响应在下一 tick 启动 → 消除"卡一下"的感知。
        def _do_deferred_send():
            if getattr(self, "_is_destroyed", False):
                return

            # 🛡️ 不清除截断哨兵！哨兵继续守卫 `_on_messages_updated`，在 event loop
            # 中拦截旧 worker 延迟到达的 finished_with_messages 回调。新 worker 的消息
            # 通过 `_on_messages_updated` 中的 `_pending_send_after_truncation` 标志
            # + 用户消息数比对 / 文本指纹来识别放行（旧 worker 含截断前的用户消息，
            # 数量多于当前会话；数量相等时通过检查是否含新发文本来判断）。
            # 旧 worker 的 finalize 回调（_interrupt_complete）由 `_on_finalize_complete`
            # 中的同一标志直接丢弃。

            if not self._owns_deferred_send(assistant_card, user_card):
                return

            # [PERF] 图片 base64 编码（读文件+base64/压缩/降采样，5MB≈30ms/张）
            # 移后台线程：多张大图时主线程卡一段（原实现有意推迟到 UI 渲染后
            # 仅为降低感知，未消除阻塞）。编码是纯数据转换（QImage 为非 QObject
            # 值类，非 GUI 线程可用），完成经信号回主线程继续发送（daemon 线程
            # 无事件循环，不能在 worker 里 QTimer.singleShot
            # 的既有模式）。无图片时直接同步收尾，路径行为不变。
            if _image_paths:
                _ctx = {
                    "user_text": user_text,
                    "hook_event": hook_event,
                    "image_paths": list(_image_paths),
                    "input_attachments": list(_input_attachments) if _input_attachments else None,
                    "raw_input_text": _raw_input_text,
                    "session_id": session.session_id if session else None,
                    "assistant_card": assistant_card,
                    "user_card": user_card,
                    "ephemeral": ephemeral,
                    "turn_prompt": turn_prompt,
                }

                def _encode_worker():
                    try:
                        _uc = self._encode_image_attachments_to_multimodal(
                            user_text=user_text,
                            image_paths=_image_paths,
                            model_name=_model_name,
                        )
                    except Exception:
                        logger.exception("[ImageAttach] 后台编码图片附件失败")
                        _uc = None
                    self._deferred_send_ready.emit({**_ctx, "user_content": _uc})

                threading.Thread(target=_encode_worker, daemon=True, name="image-encode").start()
                return
            self._finish_deferred_send(
                user_text=user_text,
                hook_event=hook_event,
                image_paths=None,
                input_attachments=_input_attachments,
                raw_input_text=_raw_input_text,
                session=session,
                assistant_card=assistant_card,
                user_card=user_card,
                user_content=None,
                expect_session_id=session.session_id if session else None,
                ephemeral=ephemeral,
                turn_prompt=turn_prompt,
            )

        self._deferred_send_pending += 1
        self._schedule_session_send(session, assistant_card, user_card, _do_deferred_send)

    def _on_deferred_send_ready(self, ctx: dict):
        """[PERF] 图片后台编码完成，回主线程继续发送"""
        self._finish_deferred_send(
            user_text=ctx.get("user_text") or "",
            hook_event=ctx.get("hook_event"),
            image_paths=ctx.get("image_paths"),
            input_attachments=ctx.get("input_attachments"),
            raw_input_text=ctx.get("raw_input_text"),
            session=None,  # 下方按 session_id 重新解析（编码期间可能已切会话）
            assistant_card=ctx.get("assistant_card"),
            user_card=ctx.get("user_card"),
            user_content=ctx.get("user_content"),
            expect_session_id=ctx.get("session_id"),
            ephemeral=bool(ctx.get("ephemeral")),
            turn_prompt=ctx.get("turn_prompt"),
        )

    def _owns_deferred_send(self, assistant_card, user_card) -> bool:
        if self._is_streaming and self._current_assistant_card is assistant_card:
            return True
        self._discard_deferred_cards(assistant_card, user_card)
        return False

    def _discard_deferred_cards(self, assistant_card, user_card):
        if self._current_assistant_card is assistant_card:
            _settle_waiting_followups(self, _mw_attr(self, "_reply_token"), False)
            self.__dict__.pop("_navigation_after_send", None)
            self._current_assistant_card = None
        if self.__dict__.get("_pending_fresh_draft_card") is assistant_card:
            self._pending_fresh_draft_card = None
        for card in (assistant_card, user_card):
            # 切换时卡片可能已被 Qt 销毁，读取自定义属性也会抛 RuntimeError。
            with contextlib.suppress(RuntimeError):
                if card is not None and getattr(card, "_existing_team_turn", False) is not True:
                    card.deleteLater()

    def _finish_deferred_send(
        self,
        user_text: str,
        hook_event: Optional[str],
        image_paths: Optional[list],
        input_attachments: Optional[list],
        raw_input_text: Optional[str],
        session,
        assistant_card,
        user_content,
        user_card=None,
        expect_session_id: Optional[str] = None,
        ephemeral: bool = False,
        turn_prompt: Optional[dict] = None,
    ):
        """_do_deferred_send 的发送收尾段（编码完成后主线程执行）

        延迟发送和图片编码均按发起时的会话校验归属。
        ephemeral=True 时消息只进本轮请求，不写 session、不渲染气泡。
        """
        if getattr(self, "_is_destroyed", False) or not self._owns_deferred_send(assistant_card, user_card):
            return
        self._deferred_send_pending = max(0, self._deferred_send_pending - 1)

        source = getattr(user_card, "_source_message", None)
        refs = getattr(user_card, "_session_refs", None)
        team_mail = source.get("_team_mail") if hook_event == "TeamMail" and isinstance(source, dict) else None
        ticket = None
        if hook_event == "SessionIdle":
            from ... import session_events
            from ...dependencies import engine_session_events

            ticket = getattr(assistant_card, "_session_ticket", None)
            if (
                not ticket
                or not engine_session_events.valid(ticket, session_events.sid_of(self))
                or self._pending_entries_for(getattr(self, "_current_session_id", ""))
            ):
                self._is_streaming = False
                self._toggle_send_stop(False)
                self._discard_deferred_cards(assistant_card, user_card)
                return
        if expect_session_id is not None:
            session = self.session_manager.get_current_session() if self.session_manager else None
            cur_sid = session.session_id if session else None
            if cur_sid != expect_session_id:
                logger.info("[Session] 延迟发送期间会话已切换，取消本次发送")
                self._is_streaming = False
                self._toggle_send_stop(False)
                self._discard_deferred_cards(assistant_card, user_card)
                return

        # 🛡️ 写 session 之前复核 worker 真实状态（2026-11-13 子智能体注入半死态）：
        # 本方法到 send_message 之间隔着一次事件循环 tick，worker 可能已被其它
        # send 动作（auto_compact 补写 / 并发的系统注入）抢先启动。send_message
        # 的 execute() 那时才拒绝（"Already streaming"），而且是在 PreSendWorker
        # **已经写进 session.messages 之后**才发现——回滚只能摘下卡片：
        #   - _current_assistant_card=None → _on_content_received 直接丢正文
        #   - _on_tool_call_started 却 fallback 到最近一张卡 → 工具运行框照旧更新
        #   - 按钮回到发送态，但真实 worker 还在跑
        # 用户看到的就是「没有流式状态、卡片只动工具框、按钮不是停止」。
        # 在写 session 之前拦下，非 ephemeral 消息按繁忙策略重投，语义干净。
        #
        # ⚠️ 判据只认 engine 真实状态，不走 _worker_actually_busy()：后者在
        # engine 缺失时回退 ``self._is_streaming``，而本方法就在 _on_send_clicked
        # 把该标志置 True 之后执行（延迟组件未建的首条消息必踩），回退值恒 True
        # → 每次正常发送都被误判成「撞忙」重投。
        backend = getattr(self, "backend", None)
        _session_sid = str(getattr(session, "session_id", "") or "")
        display = display_state(backend, _session_sid)
        _engine = getattr(backend, "engine_state", None) if "engine" not in display else None
        _other_worker_busy = bool((display.get("engine") or {}).get("is_streaming"))
        if _engine is not None:
            try:
                _other_worker_busy = bool(_engine.is_streaming)
            except Exception:  # noqa: BLE001 - 状态读取失败按空闲处理，维持原直发路径
                _other_worker_busy = False
        if _other_worker_busy:
            self._discard_deferred_cards(assistant_card, user_card)
            self._is_streaming = False
            self._toggle_send_stop(False)
            if ephemeral:
                # 自动继续（交接/压缩补写）不进排队队列：撞上繁忙说明时序
                # 异常，放弃本轮，避免退化成一条会渲染的真实用户消息
                logger.warning("[Session] ephemeral 发送撞上繁忙 worker，放弃本次自动继续")
                return
            from ...dependencies import base_settings

            _behavior = resolve_busy_behavior(base_settings().busy_enter_behavior.value, False)
            logger.info(f"[Session] 发送撞上繁忙 worker，按 {_behavior} 重投（避免 Already streaming 半死态）")
            retry_meta = (
                {"_input_attachments": input_attachments, "_raw_input_text": raw_input_text}
                if input_attachments
                else {}
            )
            if isinstance(refs, list) and refs:
                retry_meta.update(_session_refs=refs, _raw_input_text=raw_input_text)
            if team_mail:
                retry_meta["_team_mail"] = team_mail
            self._schedule_busy_send(
                user_text,
                list(image_paths or []),
                _behavior,
                True,
                hook_event,
                **({"input_meta": retry_meta} if retry_meta else {}),
                **({"turn_prompt": turn_prompt} if turn_prompt is not None else {}),
            )
            return

        if session and not display and self.backend.tool_resources:
            self.backend.set_session_context(session.session_id)

        # 图片附件路径透传给引擎：session 消息打 _image_attachments 标记，
        # 恢复会话时渲染缩略图预览条（此前漏传导致历史加载不显示图片预览）
        engine_kwargs = {}
        if location := _mw_attr(user_card, "_submit_location"):
            engine_kwargs["_location"] = location
        if session and display:
            engine_kwargs["_bind_tools"] = True
        if request_id := _mw_attr(assistant_card, "_submit_request_id"):
            engine_kwargs["_submit_request_id"] = request_id
        turn_id = getattr(user_card, "_turn_id", None)
        if isinstance(turn_id, str):
            engine_kwargs["_turn_id"] = turn_id
        if user_content is not None:
            engine_kwargs["_user_content"] = user_content
        # hook_event 透传给引擎：消息写入 session.messages 时带 _hook_event 标记
        # （None 时不写入，保持历史行为不变）
        if hook_event:
            engine_kwargs["_hook_event"] = hook_event
        if team_mail:
            engine_kwargs["_team_mail"] = team_mail
        if image_paths:
            engine_kwargs["_image_attachments"] = list(image_paths)
        # 原始输入元数据透传：session 消息打 _input_attachments/_raw_input_text 标记，
        # 撤回（撤销到这里）时依此保真回填附件 chips 与占位符正文
        if input_attachments:
            engine_kwargs["_input_attachments"] = list(input_attachments)
        if raw_input_text is not None:
            engine_kwargs["_raw_input_text"] = raw_input_text
        if isinstance(refs, list) and refs:
            engine_kwargs["_session_refs"] = refs
        # 模型配置按会话解析：切窗口模型不影响本会话已发起的请求
        _llm_config = self._get_session_model_config(_session_sid)
        if _llm_config:
            engine_kwargs["_llm_config"] = _llm_config
        # 系统驱动的 ephemeral 消息：不进排队、不渲染气泡、只进本轮请求
        if ephemeral:
            engine_kwargs["_ephemeral"] = True
            if ticket is not None:
                engine_kwargs["_session_input"] = (ticket, assistant_card._session_input)
            # 只有 ephemeral 消息的会话也允许落库（否则切走再回来对话消失）
            cur = self.session_manager.get_current_session() if self.session_manager else None
            if cur is not None:
                try:
                    cur.metadata["_ephemeral_session"] = True
                except Exception:
                    pass
        # 🛡️ 标记会话脏：用户即将发送消息，引擎会在后台调用
        # add_user_message 修改 session.messages。即使后续被 / 命令拦截
        # 或引擎报错提前返回，脏标记也能确保关闭窗口/新建会话时不会漏存。
        self._session_dirty = True
        reply_token = self._reply_token
        self._submitting_reply_token = reply_token

        def settled(sent, error=None, queued=False):
            nonlocal session
            if getattr(self, "_is_destroyed", False):
                return
            _settle_waiting_followups(self, reply_token, sent)
            navigate = _take_pending_navigation(self, reply_token)
            if error is not None:
                logger.warning(f"[Session] 提交失败 {_session_sid[:8]}: {error}")
            # 标题生成触发只看「用户消息已成功写入会话」：不能挂在下方 token/card/
            # _is_streaming 早返回之后——切会话、流收尾或另一轮抢先都会让这里提前
            # return，标题请求被静默吞掉后因用户消息数已 >1 永不补发。
            if sent:
                self._publish_title_request(session, session_id=_session_sid)
            # 预处理期间被取消的请求可能尚未写入会话。只摘这种占位，保留已经落定的提问。
            if self._reply_token is not reply_token or self._current_assistant_card is not assistant_card:
                if self.__dict__.get("_pending_fresh_draft_card") is assistant_card:
                    self._pending_fresh_draft_card = None
                if not sent and not (
                    session
                    and turn_id
                    and any(engine_messages.user_turn_id(msg) == turn_id for msg in session.messages)
                ):
                    self._discard_deferred_cards(assistant_card, user_card)
                return
            rejected_card = (
                user_card if not sent and getattr(user_card, "_restore_on_rejection", False) is True else None
            )
            stored = (
                rejected_card is not None
                and session
                and any(engine_messages.user_turn_id(msg) == turn_id for msg in session.messages)
            )
            if not self._is_streaming:
                if self.__dict__.get("_pending_fresh_draft_card") is assistant_card:
                    self._pending_fresh_draft_card = None
                # 引擎可能先报错，后返回拒绝。只回收未写入的提问，正常结束和停止仍沿用原收尾。
                if rejected_card is None or stored or getattr(assistant_card, "error", False) is not True:
                    return
            if not sent:
                self._is_streaming = False
                self._toggle_send_stop(False)
                assistant_card.deleteLater()
                # 🆕 补清引用：deleteLater 是延迟删除（下一轮事件循环 C++ 对象才销毁），
                # 若不置 None，期间 _refresh_context_usage_indicator 等仍会取到
                # _current_assistant_card 并访问已删除 QLabel → RuntimeError。
                # 与 L13885-13886 规范写法对齐。
                self._current_assistant_card = None
                if self.__dict__.get("_pending_fresh_draft_card") is assistant_card:
                    self._pending_fresh_draft_card = None
                self._response_start_time = None
                if rejected_card is not None:
                    # 提问尚未写入会话时，屏幕上的气泡只是占位。不要覆盖发送后新写的草稿。
                    detail = "提问已保留在当前会话中。"
                    if not stored:
                        rejected_card.deleteLater()
                        if not self.input_area.toPlainText() and not self._attachments:
                            original = raw_input_text if raw_input_text is not None else user_text
                            self._restore_input_after_undo(rejected_card, original, input_attachments)
                            detail = "已恢复输入，请稍后重试。"
                        else:
                            detail = "已保留新草稿，原提问可从输入历史找回。"
                    if reason := getattr(assistant_card, "_submission_error", ""):
                        detail = f"{reason}\n{detail}"
                    InfoBar.warning("对话未能启动", detail, parent=self.window(), duration=5000)
                return

            # 同步 batch 结构：_message_batch 已包含新 user batch
            self._sync_batch_structures()
            # 给新创建的用户卡片设置正确的 _message_index（_append_user_message 中未设置）
            self._fix_new_card_message_index(user_text=user_text)
            # 修复：扩展可见范围以覆盖新增的 batch，否则回收机制会误删新卡片            # 🔧 T5：同时推进 start（否则回收范围为空）+ 登记新卡片（否则永不可回收）
            self._advance_visible_batch_window()
            self._register_new_cards_into_batches()

            # 用户问题已写入 session，立即刷新徽章（无需等流式结束）
            self._update_history_questions_badge()
            if queued:
                self._set_ai_state("queued")
            if navigate is not None and self._reply_token is reply_token:
                navigate()
                return
            # 空会话 Ctrl+Enter 发送：本轮已真正启动，新建草稿页承接下一个任务
            if self.__dict__.get("_pending_fresh_draft_card") is assistant_card:
                self._pending_fresh_draft_card = None
                self._open_fresh_draft_after_send()

        try:
            if session and session.session_id == _session_sid:
                turn = dict(
                    turn_prompt
                    if turn_prompt is not None
                    else (self._take_busy_turn_prompt(session, user_text) if not hook_event and not ephemeral else {})
                )
                if getattr(session, "pin_on_first_save", False) is True:
                    turn["pin_on_first_save"] = True
                if ephemeral:
                    turn["ephemeral"] = True
                if turn:
                    engine_kwargs["_turn_context"] = turn
            sent = self.backend.send_message_to_engine(
                user_text, _target_session_id=_session_sid, _settled=settled, **engine_kwargs
            )
        except (OSError, RuntimeError, LookupError, ValueError, TypeError) as exc:
            settled(False, exc)
        else:
            if sent is not None:
                settled(sent)

    # ── 繁忙时发送：插话 / 排队 ──────────────────────────────────────

    def _worker_actually_busy(self) -> bool:
        """worker 真实繁忙判据（engine/executor 侧状态）

        与 UI 的 _is_streaming 的差异：流式收尾阶段 worker 可能已退出而
        finished_with_content 尚未派发，UI 标志领先于真实状态。插话/排队入队
        只能发生在 worker 存活期间（hook 队列由 worker 消费，排队续发由
        _on_stream_finished 调度），所以入队前必须用真实状态复核。
        """
        engine = getattr(self.backend, "engine_state", None)
        if engine is None:
            return self._is_streaming
        try:
            return bool(engine.is_streaming)
        except Exception:
            return self._is_streaming

    def _schedule_busy_send(
        self,
        user_text: str,
        image_paths: list,
        behavior: str,
        preserve_input: bool,
        hook_event: Optional[str] = None,
        input_meta: Optional[dict] = None,
        turn_prompt: Optional[dict] = None,
        draft_key: tuple | None = None,
    ) -> None:
        """下一拍派发时验证发起消息的会话。"""
        session = self.session_manager.get_current_session()
        # 在点击时冻结目标任务，避免下一拍误投到同一会话的新任务。
        expected = None
        if behavior == "queue" or hook_event == "TeamMail":
            # 先于零延时回调冻结原请求，不能用下一拍的空闲状态判定它是否成功。
            card = _mw_attr(self, "_current_assistant_card")
            expected = _mw_attr(card, "_submit_request_id")
            if not expected and callable(getattr(self.backend, "session_snapshot", None)):
                expected = self._interjection_target(session) or None
        elif behavior == "interject" and not hook_event:
            expected = self._interjection_target(session)
            if not expected and self._deferred_send_pending > 0:
                # 首条发送仍在等待派发，尚无服务端任务。等回调执行时再解析。
                expected = None
        # 排队请求在下一拍才派发，必须在此锁定本条命令/技能，不能让另一条发送覆盖。
        if turn_prompt is None:
            turn_prompt = self._take_busy_turn_prompt(session, user_text) if not hook_event else {}
        extra = {"input_meta": input_meta} if input_meta else {}
        if turn_prompt:
            extra["turn_prompt"] = turn_prompt
        if expected is not None:
            extra["expected_request_id"] = expected

        reply_token = _mw_attr(self, "_reply_token")
        area = None if preserve_input else _mw_attr(self, "input_area")
        revision = area.document().revision() if area is not None else None
        attachments = tuple(_mw_attr(self, "_attachments", ()))
        pending = self.__dict__.setdefault("_pending_busy_sends", {})
        key = draft_key or object()

        def dispatch():
            if pending.get(key) is not dispatch:
                return
            del pending[key]
            if self._is_destroyed:
                return
            if _mw_attr(self, "_reply_token") is reply_token and self.session_manager.get_current_session() is session:
                # 下一拍只清理点发送时的草稿，不删除期间新输入的文字和附件。
                changed = area is not None and (
                    area is not _mw_attr(self, "input_area")
                    or area.document().revision() != revision
                    or tuple(_mw_attr(self, "_attachments", ())) != attachments
                )
                self._dispatch_busy_send(
                    user_text, image_paths, behavior, preserve_input or changed, hook_event, **extra
                )
            elif turn_prompt:
                self._restore_busy_turn_prompt(session, turn_prompt)

        pending[key] = dispatch
        QTimer.singleShot(0, dispatch)

    @staticmethod
    def _take_busy_turn_prompt(session, text):
        meta = getattr(session, "metadata", None)
        if not isinstance(meta, dict) or not text.startswith("/"):
            return {}
        return {
            key: copy.deepcopy(meta.pop(field))
            for key, field in (("command", "_pending_command"), ("skill", "_pending_skill"))
            if field in meta
        }

    @staticmethod
    def _restore_busy_turn_prompt(session, prompt):
        meta = getattr(session, "metadata", None)
        if isinstance(meta, dict) and not any(key in meta for key in ("_pending_command", "_pending_skill")):
            for key, value in prompt.items():
                meta["_pending_" + key] = copy.deepcopy(value)

    def _dispatch_busy_send(
        self,
        user_text: str,
        image_paths: list,
        behavior: str,
        preserve_input: bool,
        hook_event: Optional[str] = None,
        input_meta: Optional[dict] = None,
        turn_prompt: Optional[dict] = None,
        expected_request_id: Optional[str] = None,
    ):
        """繁忙发送的延迟派发：复核 worker 真实状态后决定入队还是立即开新一轮

        点击时已绑定请求的排队消息交给服务核对原轮结果。未绑定目标且 worker
        已退出时，沿用空闲发送路径，避免消息进入无人消费的队列。
        """
        if getattr(self, "_is_destroyed", False):
            return
        # 在途 send（已登记 defer、engine 尚未启动）同样必须按繁忙处理：此时
        # engine.is_streaming=False 只说明前一条还没轮到执行，不是「worker 已退出」。
        # 并行槽满时首条已由服务受理，此时引擎尚未启动，后续消息仍属于该轮的队列。
        sid = _mw_attr(self, "_current_session_id")
        bound_queue = expected_request_id and (behavior == "queue" or hook_event == "TeamMail")
        if (
            bound_queue
            or self._worker_actually_busy()
            or _waiting_for_submit(self)
            or (sid and self._session_is_running(sid))
        ):
            extra = {"input_meta": input_meta} if input_meta else {}
            if turn_prompt:
                extra["turn_prompt"] = turn_prompt
            if behavior == "queue" or hook_event == "TeamMail":
                # 团队任务已经独立领信。撞上正在结束的流时须保留轮次、身份和草稿。
                if expected_request_id:
                    extra["parent_request_id"] = expected_request_id
                self._enqueue_pending_message(user_text, image_paths, hook_event, **extra)
            else:
                if expected_request_id is not None:
                    extra["expected_request_id"] = expected_request_id
                if self._interject_message(user_text, image_paths, **extra) is False:
                    if turn_prompt:
                        self._restore_busy_turn_prompt(self.session_manager.get_current_session(), turn_prompt)
                    return  # 拒绝时保留原始输入、附件和命令。
            if not preserve_input:
                self._clear_input_area()
                self._clear_attachments()
            return
        # worker 已退出：复位滞后的流式标志，按新一轮发送（复用排队续发语义）
        logger.info("[BusySend] worker 已结束（UI 流式标志滞后），改走新一轮发送")
        self._is_streaming = False
        self._toggle_send_stop(False)
        # 复核期间首轮已结束，直接续发同样要消费原草稿。修改过的输入由上层保留。
        if not preserve_input:
            self._clear_input_area()
            self._clear_attachments()
        self._continue_from_entry(
            {
                "text": user_text,
                "image_paths": list(image_paths),
                "hook_event": hook_event,
                "input_meta": input_meta,
                "turn_prompt": turn_prompt,
            }
        )

    def _enqueue_pending_message(
        self,
        user_text: str,
        image_paths: list,
        hook_event: Optional[str] = None,
        input_meta: Optional[dict] = None,
        turn_prompt: Optional[dict] = None,
        parent_request_id: Optional[str] = None,
    ):
        """立即提交给会话服务，队列卡只显示尚未开始的请求。"""
        sid = str(getattr(self, "_current_session_id", "") or "")
        entry = dict(
            id=uuid.uuid4().hex,
            session_id=sid,
            text=user_text,
            image_paths=list(image_paths),
            input_meta=input_meta,
            hook_event=hook_event,
        )
        if parent_request_id:
            entry["parent_request_id"] = parent_request_id
        if turn_prompt:
            entry["turn_prompt"] = copy.deepcopy(turn_prompt)
        self._pending_message_queue.append(entry)
        self._refresh_queue_card()
        if not sid:
            return

        if _waiting_for_submit(self) and _mw_attr(self, "_reply_token") is not None:
            entry["state"] = "waiting"
            entry["waiting_for"] = self._reply_token
            return
        _submit_queue_entry(self, entry)

    def _queue_payload(self, entry):
        text = entry["text"]
        images = entry["image_paths"]
        options = dict(entry.get("input_meta") or {})
        if images or options.get("_input_attachments"):
            model = self._get_session_model_config(entry["session_id"]) or {}
            if options.get("_input_attachments") and model:
                text, images = self._queued_attachments(entry, model)
            if images:
                options["_image_attachments"] = list(images)
                options["_user_content"] = self._encode_image_attachments_to_multimodal(
                    user_text=text, image_paths=images, model_name=str(model.get("模型名称") or "")
                )
        if entry.get("hook_event"):
            options["_hook_event"] = entry["hook_event"]
        if entry.get("turn_prompt"):
            options["_turn_prompt"] = copy.deepcopy(entry["turn_prompt"])
        return text, options

    def _on_queue_edit_requested(self, msg_id: str, new_text: str):
        """排队卡片编辑保存：更新队列条目文本并刷新卡片"""
        if "\n" not in new_text:
            new_text = new_text.strip()
        if not new_text.strip():
            return
        entry = _visible_queue_entry(self, msg_id)
        if entry is not None:
            previous = copy.deepcopy(entry)
            meta = entry.get("input_meta")
            if meta and new_text != entry["text"]:
                paths = meta.get("_input_attachments")
                if paths:
                    suffix = "\n" + "\n".join(paths)
                    if paths == entry.get("image_paths"):
                        meta["_raw_input_text"] = new_text
                    elif new_text.endswith(suffix) and "[[" not in meta["_raw_input_text"]:
                        meta["_raw_input_text"] = new_text[: -len(suffix)]
                    else:
                        entry.pop("input_meta", None)
                if meta.get("_session_refs"):
                    # 队列编辑器没有对象格式。只保留原位置与标题均吻合的显式引用。
                    from ..bottom_input_area import session_spans

                    raw = meta["_raw_input_text"] if paths and entry.get("input_meta") else new_text
                    refs = [
                        {"start": pos, "title": link.title, "session_id": link.session_id}
                        for pos, _, link in session_spans(raw, meta["_session_refs"])
                    ]
                    if refs:
                        entry.setdefault("input_meta", {}).update(_session_refs=refs, _raw_input_text=raw)
                    elif paths:
                        meta.pop("_session_refs", None)
                    else:
                        entry.pop("input_meta", None)
            if prompt := entry.get("turn_prompt"):
                before_text = (previous.get("input_meta") or {}).get("_raw_input_text") or previous["text"]
                after_text = (entry.get("input_meta") or {}).get("_raw_input_text") or new_text
                before, after = before_text.split(maxsplit=1), after_text.split(maxsplit=1)
                if before and after and before[0] == after[0]:
                    for fields in prompt.values():
                        fields["remainder"] = after[1] if len(after) > 1 else ""
                else:
                    entry.pop("turn_prompt", None)  # 编辑成其他命令/普通文本时不得沿用旧提示词。
            entry["text"] = new_text
            if entry.get("state") in ("submitting", "queued"):
                try:
                    if not self.backend.edit_queued(entry["session_id"], msg_id, *self._queue_payload(entry)):
                        raise RuntimeError("消息可能已开始处理")
                except Exception as exc:
                    entry.clear()
                    entry.update(previous)
                    InfoBar.warning(title="未能修改排队消息", content=str(exc), parent=self)
        self._refresh_queue_card()

    def _interjection_target(self, session):
        snapshot = getattr(self.backend, "session_snapshot", None)
        if not session or not callable(snapshot):
            return ""
        try:
            state = snapshot(session.session_id)
        except Exception as exc:
            logger.warning(f"[Interject] 无法确认当前任务: {exc}")
            return ""
        if not isinstance(state, dict) or not state.get("running"):
            return ""
        return state.get("request_id") or ""

    def _interject_message(
        self,
        user_text: str,
        image_paths: list,
        input_meta: Optional[dict] = None,
        turn_prompt: Optional[dict] = None,
        expected_request_id: Optional[str] = None,
    ):
        """繁忙时插话发送：hook 队列注入当前 worker 对话流，不停 worker"""
        return self._interject_entry(
            {
                "text": user_text,
                "image_paths": list(image_paths),
                "input_meta": input_meta,
                "turn_prompt": turn_prompt,
                "expected_request_id": expected_request_id,
            },
            show_user_card=True,
        )

    def _interject_entry(self, entry: dict, show_user_card: bool = False):
        """把一条消息 put 进 hook 队列

        传输键 ``_interject*`` 仅用于 worker 侧识别（切卡信号 / 取消回收），
        注入 API 前由 worker 剥离，落库后是干净 user 消息。

        命令/技能提示词从本条请求的冻结快照转入 _interject_pending_ctx。
        插话绕过 PreSendWorker，不能再次读取后来出现的其他草稿。
        """
        session = self.session_manager.get_current_session() if self.session_manager else None
        if session is None or (entry.get("session_id") and entry["session_id"] != session.session_id):
            return False
        expected = entry.get("expected_request_id")
        if expected is None:
            expected = self._interjection_target(session)
        user_text = str(entry.get("text", ""))
        image_paths = entry.get("image_paths") or []
        llm_config = self._get_session_model_config(str(getattr(self, "_current_session_id", "") or "")) or {}
        if entry.get("input_meta", None) and entry["input_meta"].get("_input_attachments") and llm_config:
            user_text, image_paths = self._queued_attachments(entry, llm_config)
        _user_content = None
        if image_paths:
            _user_content = self._encode_image_attachments_to_multimodal(
                user_text=user_text,
                image_paths=list(image_paths),
                model_name=str(llm_config.get("模型名称", "") or ""),
            )
        msg = {
            "role": "user",
            "content": _user_content if _user_content is not None else user_text,
            "_interject": True,
            "_interject_text": user_text,
            "_turn_id": uuid.uuid4().hex,
            "_interject_image_paths": list(image_paths),
            "_interject_pending": True,
            **(entry.get("input_meta") or {}),
        }
        # 只使用本条消息冻结的提示词。已排队的条目不能读取后来出现的草稿 _pending_command/_pending_skill。
        _pending_ctx = {"pending_" + key: value for key, value in (entry.get("turn_prompt") or {}).items()}
        if _pending_ctx:
            msg["_interject_pending_ctx"] = _pending_ctx
            logger.info(f"[Interject] 携带命令/技能提示词入队: {sorted(_pending_ctx)}")
        # 预写、入队和失败回滚都由持有队列的后端完成，回执更新当前消息投影。
        if self.session_manager.get_current_session() is not session:
            return False
        msg["_delivery_session_id"] = session.session_id
        msg["_delivery_request_id"] = expected
        if not expected or not self.backend.queue_hook(msg):
            logger.error("[Interject] 用户消息未能进入 worker 队列")
            if show_user_card and not entry.get("id"):
                InfoBar.warning(title="插话未送达", content="当前任务已变化或正在等待回答，输入已保留。", parent=self)
            return False
        # 使用消息日志时，后端已在入队回执前预写，不经窗口重复保存。
        if getattr(getattr(self, "history_manager", None), "writes_message_log", False) is not True:
            self._commit_message_change()
        logger.info(
            f"[Interject] 入队 win={getattr(self, '_window_id', '?')} "
            f"backend={id(self.backend)} text={user_text[:40]!r}"
        )
        if show_user_card:
            card = self._append_user_message(
                user_text,
                image_attachments=image_paths or None,
                input_meta=entry.get("input_meta"),
            )
            if card is not None:
                # 🛡️ 标记插话卡片：此刻消息已预写，仍待 worker 消费。若 worker
                # 取消时回收该插话（_cancel_with_stop_hook 排空队列），finalize
                # 后可凭此标记定位并删除幽灵卡片（session 中无对应消息的卡片）。
                card._interject_pending = True
                card._turn_id = msg["_turn_id"]
                if isinstance(card, MessageCard):
                    # 仅存撤回所需的原文和路径，避免卡片持有整份多模态请求。
                    card._interjection_draft = {
                        key: msg[key]
                        for key in (
                            "_turn_id",
                            "_delivery_request_id",
                            "_delivery_session_id",
                            "_interject_text",
                            "_interject_image_paths",
                            "_raw_input_text",
                            "_input_attachments",
                        )
                        if key in msg
                    }
                    card.show_interjection_state()
            if self._should_follow_bottom():
                self._scroll_to_bottom()
        return True

    def _withdraw_pending_card(self, card, *, restore):
        """先取得队列所有权。已被模型领取时，不得截断对话或取消整个任务。"""
        draft = getattr(card, "_interjection_draft", None)
        if not isinstance(draft, dict) or not getattr(card, "_interject_pending", False):
            return False
        sid = draft["_delivery_session_id"]
        if sid != self._current_session_id:
            return True
        text, turn = draft["_interject_text"], draft["_turn_id"]
        if self.backend.withdraw_interject(
            text, turn_id=turn, session_id=sid, request_id=draft["_delivery_request_id"]
        ):
            self._remove_interject_ghost_card(text, turn_id=turn)
            if restore:
                self._restore_interjection_draft(draft)
        return True

    def _restore_interjection_draft(self, item):
        text = item.get("_raw_input_text")
        if not isinstance(text, str):
            text = item.get("_interject_text") or ""
        if text:
            current = self.input_area.toPlainText()
            self.input_area.setPlainText(current + "\n" + text if current.strip() else text)
        paths = item.get("_input_attachments") or item.get("_interject_image_paths") or []
        if paths:
            self._attachments.extend(str(p) for p in paths)
            self._sync_input_draft_attachments()
            self._rebuild_attachment_chips()

    def _remove_interject_ghost_card(self, text: str, *, turn_id: str | None = None) -> bool:
        """删除插话被回收后遗留的幽灵用户卡片

        插话消息仍在 hook 队列中等待消费，worker 取消时被回收回填输入框；
        但 _interject_entry 创建的用户卡片无人清理 → session 无对应消息的
        幽灵卡片会让撤回/删除因 round_index 无法确定而静默失败。
        按 _interject_pending 标记 + 文本匹配倒序查找（同文本多次插话取最近）。

        Returns:
            True = 已删除卡片；False = 未找到匹配的幽灵卡片
        """
        from ..ui_helpers import delete_widgets_from_layout

        target_idx = -1
        for i in range(self.chat_layout.count() - 1, -1, -1):
            item = self.chat_layout.itemAt(i)
            w = item.widget() if item else None
            if not isinstance(w, MessageCard) or w.role != "user":
                continue
            if not getattr(w, "_interject_pending", False):
                continue
            if getattr(w, "_turn_id", None) == turn_id if turn_id else w.get_plain_text() == text:
                target_idx = i
                break
        if target_idx < 0:
            return False

        # 删除该卡片及其后到下一 user 卡为止的 widgets（对齐 _delete_user_round 口径）
        target = self.chat_layout.itemAt(target_idx).widget()
        self._prepare_round_removal(target)
        widgets_to_remove = [target]
        for i in range(target_idx + 1, self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            w = item.widget() if item else None
            if not w:
                continue
            if hasattr(w, "role") and w.role == "user" and not getattr(w, "_is_welcome", False):
                break
            widgets_to_remove.append(w)
        delete_widgets_from_layout(widgets_to_remove, self.chat_layout)
        # 🛡️ 队列里的同一插话必须一并摘除：中止时 worker 可能仍卡在工具执行，
        # 主循环退出不经过取消排空 → 残留条目会被下一个 worker 当新插话消费，
        # 已撤回消息复活并派生重复用户卡片（2026-10-29 双卡片）。
        backend = self._safe_instance_attr(self, "backend")
        withdraw = getattr(backend, "withdraw_interject", None)
        if callable(withdraw) and not isinstance(getattr(target, "_interjection_draft", None), dict):
            try:
                if turn_id is None:
                    withdraw(text)
                else:
                    withdraw(text, turn_id=turn_id)
            except Exception as e:
                logger.warning(f"[Interject] 摘除队列插话失败: {e}")
        # 预写入会话的插话在 worker 消费前被停止或撤回时也要移除，
        # 否则卡片虽消失，历史仍会留下无法对应回复的用户轮次。
        self._remove_pending_interject_from_session(turn_id, text)
        self._rebuild_batch_cards_from_layout()
        self._refresh_all_cards_round_index()
        return True

    def _remove_pending_interject_from_session(self, turn_id: str | None, text: str = "") -> bool:
        """删除仍标记为 pending 的预写入插话并立即保存。"""
        session_manager = getattr(self, "session_manager", None)
        session = session_manager.get_current_session() if session_manager else None
        if session is None:
            return False
        kept = []
        removed = False
        for message in session.messages:
            same_turn = bool(turn_id and message.get("_turn_id") == turn_id)
            same_text = not text or engine_messages.content_to_text(message.get("content", "")) == text
            if same_turn and message.get("role") == "user" and message.get("_interject_pending") is True and same_text:
                removed = True
                continue
            kept.append(message)
        if removed:
            session.set_messages(kept, preserve_compaction=False)
            self._commit_message_change()
        return removed

    def _withdraw_interject_to_input(self, card: MessageCard):
        """幽灵插话卡撤回后取回输入框（文本回填 + 登记去重）

        与停止链路回填同语义：输入框空 → 直接写入，非空 → 追加。
        登记进 ``_interject_withdrawn_texts`` 供 ``_filter_withdrawn_interjects``
        去重：worker 取消排空的 stash 可能晚于本次撤回（take_recovered_interjects
        在停止 finalize 时统一消费），不登记会二次回填同一文本。

        注：附件不回填——幽灵卡上无附件路径列表（缩略图即弃），带图插话撤回
        属边缘场景，文本保住即达标。
        """
        text = card.get_plain_text()
        if not text:
            return
        if not self.input_area.toPlainText().strip():
            self.input_area.setPlainText(text)
        else:
            self.input_area.setPlainText(self.input_area.toPlainText() + "\n" + text)
        ReplyMixin._remember_withdrawn_interject(self, card, text)

    def _remember_withdrawn_interject(self, card, text: str) -> None:
        sid = self.__dict__.get("_current_session_id")
        turn = getattr(card, "_turn_id", None)
        self._interject_withdrawn_texts.add((turn, text) if isinstance(turn, str) and turn else text)
        if sid:
            self.__dict__.setdefault("_withdrawn_by_session", {})[sid] = self._interject_withdrawn_texts

    def _filter_withdrawn_interjects(self, recovered: list) -> list:
        """停止回填前过滤已撤回的插话条目（一次性消费）

        Args:
            recovered: take_recovered_interjects 取出的条目列表（含 _interject_text）

        Returns:
            未被撤回的条目（可直接回填输入框）
        """
        kept: list = []
        for item in recovered:
            text = str(item.get("_interject_text", "") or "")
            key = (item.get("_turn_id"), text)
            if key not in self._interject_withdrawn_texts:
                key = text
            if text and key in self._interject_withdrawn_texts:
                # 用户已手动撤回并回填，跳过防止重复；集合登记一次性消费，
                # 之后同文本的新插话不受影响
                self._interject_withdrawn_texts.discard(key)
                logger.info(f"[Interject] 跳过已撤回插话的迟到回填: {text[:40]!r}")
                continue
            kept.append(item)
        return kept

    def _pending_entries_for(self, session_id: str) -> list:
        """排队队列里属于指定会话的条目（严格按 session_id 归属，不跨会话）"""
        sid = str(session_id or "")
        if not sid:
            manager = _mw_attr(self, "session_manager")
            if manager is None:
                return list(self._pending_message_queue)
            sid = getattr(manager.get_current_session(), "session_id", "")
        return [e for e in self._pending_message_queue if str(e.get("session_id") or "") == sid]

    def _refresh_queue_card(self):
        """按队列状态刷新排队卡片内容与显隐

        只更新数据 + 触发层级重算：显隐由 message_queue 的 visible_when 谓词
        （当前会话有排队条目）决定，不再手写 show/hide 组合 —— 即便卡片曾被
        系统模态卡压制，只要当前会话仍有排队就会在恢复时机自动回到可见集。
        """
        card = getattr(self, "_queue_message_card", None)
        if card is None:
            return
        # 最后一条出队时也要释放旧行和编辑器。临时遮挡时队列仍非空。
        entries_for = getattr(self, "_pending_entries_for", None)
        if callable(entries_for):
            visible = entries_for(getattr(self, "_current_session_id", ""))
        else:
            visible = list(self._pending_message_queue)
        if visible or card.entry_count:
            card.set_entries([{"id": e["id"], "text": e["text"]} for e in visible])
        manager = getattr(self, "_card_manager", None)
        if manager is not None:
            manager.refresh_layer(self._window_id, "status")

    def _remove_queue_entry(self, msg_id: str):
        """按 id 移出队列，返回被移条目"""
        entry = _visible_queue_entry(self, msg_id)
        if entry is not None:
            if entry.get("state") in ("submitting", "queued"):
                try:
                    if not self.backend.edit_queued(entry["session_id"], msg_id):
                        return None
                except Exception as exc:
                    InfoBar.warning(title="未能撤回排队消息", content=str(exc), parent=self)
                    return None
            self._pending_message_queue.remove(entry)
            self._refresh_queue_card()
        return entry

    def _on_queue_remove_requested(self, msg_id: str):
        """排队卡片 ✕：移出队列"""
        self._remove_queue_entry(msg_id)

    def _on_queue_insert_requested(self, msg_id: str):
        """排队卡片「立即插入」：该条立即注入当前对话流（不停 worker）"""
        sid = _mw_attr(self, "_current_session_id")
        if _waiting_for_submit(self) or (sid and not self._worker_actually_busy() and self._session_is_running(sid)):
            InfoBar.warning(title="暂时无法插入", content="当前任务尚未开始，消息仍在队列中。", parent=self)
            return
        entry = self._remove_queue_entry(msg_id)
        if entry is None:
            return
        # 🛡️ 用 worker 真实状态判定：worker 已退出时插话会留在 hook 队列无人消费
        _busy = self._worker_actually_busy()
        logger.info(
            f"[QueueInsert] win={getattr(self, '_window_id', '?')} id={msg_id} "
            f"worker_busy={_busy} ui_streaming={self._is_streaming}"
        )
        if _busy:
            if self._interject_entry(entry, show_user_card=True) is False:
                entry["state"] = "failed"
                self._pending_message_queue.insert(0, entry)
                self._refresh_queue_card()
        else:
            # 兜底：worker 已结束（理论上队首由自动续发出队）→ 直接作为新一轮发送
            self._continue_from_entry(entry)

    def _continue_from_queue(self):
        """worker 自然结束后出队首条续发（[并发] 只出队当前会话的条目）"""
        if getattr(self, "_is_destroyed", False):
            return
        cur_sid = str(getattr(self, "_current_session_id", "") or "")
        idx = next(
            (i for i, e in enumerate(self._pending_message_queue) if str(e.get("session_id") or "") == cur_sid),
            None,
        )
        if idx is None:
            return
        # 🛡️ 用 worker 真实状态判定（而非可能滞后的 _is_streaming）：worker 已退出时
        # 必须续发，否则排队消息永远等不到下一次调度
        if self._worker_actually_busy():
            return
        entry = self._pending_message_queue.pop(idx)
        self._refresh_queue_card()
        self._continue_from_entry(entry)

    def _on_session_run_finished(self, sid: str, seq: int) -> None:
        """仅成功结束的请求可以续发。旧轮次、停止、确认错误和移除活动行均不续发。"""
        if self._is_destroyed:
            return
        display = display_state(self.backend, sid)
        if not (display["owns"] if "owns" in display else self.backend.owns_session(sid)):
            return
        snapshot = display["run"] if "run" in display else self.backend.session_snapshot(sid)
        # 出队只表示占到执行槽。条目由本轮启动或终态事件确认，上一轮的成功通知不能删它。
        if snapshot.get("seq") != seq or snapshot.get("running") or snapshot.get("queued"):
            return
        # 后台会话不进 _on_stream_finished。前后台在这里按成功轮次统一通知，
        # 避免延迟清理时读到用户刚切换过去的另一个会话。
        try:
            self._notify_completed_session(self.backend.get_current_session(sid))
        except Exception as exc:
            logger.warning(f"[Notify] 会话完成通知失败: {exc}")
        self._drain_action_queue()
        # 仅在成功回合的 UI 已落定且无需续发时通知，消息内容另走 session.read。
        if not self._pending_entries_for(sid):
            if sid == self._current_session_id and not self._is_streaming:
                from ...dependencies import event_bus

                event_bus().publish("session.reply_ready", window_id=self._window_id, session_id=sid, seq=seq)
            return
        # 服务已接管的消息不能由窗口重复派发。仅重试尚未提交过的本地草稿。
        if self._session_is_running(sid) or any(e.get("state") for e in self._pending_entries_for(sid)):
            return
        if sid == self._current_session_id:
            self._continue_from_queue()
        else:
            self._continue_pending_for_session(sid)

    def _continue_pending_for_session(self, session_id: str) -> bool:
        """后台会话流结束：该会话排队的消息经统一服务定向续发（不进当前会话 UI）。"""
        sid = str(session_id or "")
        if not sid or getattr(self, "_is_destroyed", False):
            return False
        current_sid = str(getattr(self, "_current_session_id", "") or "")
        if sid == current_sid:
            return False
        idx = next(
            (i for i, e in enumerate(self._pending_message_queue) if str(e.get("session_id") or "") == sid),
            None,
        )
        if idx is None:
            return False
        entry = self._pending_message_queue.pop(idx)
        if not current_sid:  # 未指定当前会话时，队列卡显示所有会话的条目。
            self._refresh_queue_card()
        text = str(entry.get("text") or "")
        image_paths = list(entry.get("image_paths") or [])
        input_meta = dict(entry.get("input_meta") or {})
        if not text.strip() and not image_paths and not input_meta:
            return False
        try:
            sender = getattr(self.backend, "send_to_session", None)
            if not callable(sender):
                raise RuntimeError("send_to_session 不可用")
            session = self.backend.session_by_id(sid)
            # 按会话解析优先：排队期间切模型后，续发用会话当前模型；会话不在内存时用入队快照
            if session is not None:
                model_config = dict(self._get_session_model_config(sid) or entry.get("model_config") or {})
            else:
                model_config = dict(entry.get("model_config") or {})
            if input_meta.get("_input_attachments") and model_config:
                text, image_paths = self._queued_attachments(entry, model_config)
            user_content = None
            if image_paths:
                user_content = self._encode_image_attachments_to_multimodal(
                    user_text=text,
                    image_paths=image_paths,
                    model_name=str(model_config.get("模型名称", "") or ""),
                )
            payload = dict(input_meta)
            if entry.get("turn_prompt"):
                payload["_turn_prompt"] = copy.deepcopy(entry["turn_prompt"])
            if user_content is not None:
                payload["_user_content"] = user_content
            if image_paths:
                payload["_image_attachments"] = image_paths
            if entry.get("hook_event"):
                payload["_hook_event"] = entry["hook_event"]
            payload["_turn_id"] = uuid.uuid4().hex
            payload["_llm_config"] = model_config
            payload["allow_blank"] = bool(user_content is not None or image_paths or input_meta)
            request_id = sender(
                sid,
                text,
                session=session,
                title=str(getattr(session, "name", "") or ""),
                project=str(getattr(session, "originating_project", "") or self._current_project or ""),
                **payload,
            )
            if not request_id:
                raise RuntimeError("后台排队消息未被会话服务接受")
            return True
        except Exception:  # noqa: BLE001 - 续发失败回插队列，等下次触发
            self._pending_message_queue.insert(idx, entry)
            # 发送可能同步触发切会话，回插按此刻的显示范围判断。
            if str(getattr(self, "_current_session_id", "") or "") in ("", sid):
                self._refresh_queue_card()
            logger.exception(f"[Queue] 后台会话排队消息续发失败 {sid[:8]}")
            return False

    def _continue_from_entry(self, entry: dict):
        """把一条排队消息作为新一轮发送（此刻才创建用户气泡 + 新回复卡）"""
        # 🛡️ 失败回插队首依赖条目带 id（卡片刷新/编辑/删除均按 id 寻址）；
        # _dispatch_busy_send 的 worker-退出分支传入临时构造条目无 id，统一在此补齐
        if "id" not in entry:
            self._pending_message_seq += 1
            entry["id"] = f"q{self._pending_message_seq}"
        is_delivery = bool(entry.get("event_id"))
        if is_delivery and not self._can_deliver_session_event(entry):
            return
        user_text = str(entry.get("text", ""))
        image_paths = entry.get("image_paths") or []
        hook_event = entry.get("hook_event") or None
        _entry_sid = str(entry.get("session_id") or getattr(self, "_current_session_id", "") or "")
        entry["session_id"] = _entry_sid
        # 按会话解析优先：排队期间切模型后，续发用会话当前模型；会话不在内存时用入队快照
        if _entry_sid and self.backend is not None and self.backend.session_by_id(_entry_sid) is not None:
            llm_config = dict(self._get_session_model_config(_entry_sid) or entry.get("model_config") or {})
        else:
            llm_config = dict(entry.get("model_config") or self._get_session_model_config(_entry_sid) or {})
        if entry.get("input_meta", None) and entry["input_meta"].get("_input_attachments") and llm_config:
            user_text, image_paths = self._queued_attachments(entry, llm_config)
        _user_content = None
        if image_paths:
            _user_content = self._encode_image_attachments_to_multimodal(
                user_text=user_text,
                image_paths=list(image_paths),
                model_name=str(llm_config.get("模型名称", "") or ""),
            )
        # 内部投递只创建 assistant 卡片，消息本身由 engine 写入隐藏 hook 记录。
        turn_id = None if is_delivery else uuid.uuid4().hex
        user_card = None
        if not is_delivery:
            user_card = self._append_user_message(
                user_text,
                image_attachments=image_paths or None,
                input_meta=entry.get("input_meta"),
                source_message={"role": "user", "content": user_text, "_hook_event": hook_event}
                if hook_event
                else None,
            )
            user_card._turn_id = turn_id
            if self._should_follow_bottom():
                self._scroll_to_bottom()
        assistant_card = self._append_assistant_message(
            model_name=self._current_model_name,
            config_id=self._current_provider_name,
        )
        assistant_card._turn_id = entry.get("event_id") or turn_id
        assistant_card._submit_request_id = uuid.uuid4().hex
        self._reply_token = object()
        self._current_assistant_card = assistant_card
        self._response_start_time = time.time()
        assistant_card.start_elapsed_tracking()
        self._is_streaming = True
        self._toggle_send_stop(True)
        session = self.session_manager.get_current_session()

        def _do_deferred_send():
            if getattr(self, "_is_destroyed", False) or not self._owns_deferred_send(assistant_card, user_card):
                return
            self._deferred_send_pending = max(0, self._deferred_send_pending - 1)
            if self.session_manager.get_current_session() is not session or (
                is_delivery and not self._can_deliver_session_event(entry)
            ):
                _settle_waiting_followups(self, self._reply_token, False)
                if user_card is not None:
                    user_card.deleteLater()
                assistant_card.deleteLater()
                if getattr(self, "_current_assistant_card", None) is assistant_card:
                    self._current_assistant_card = None
                    self._is_streaming = False
                    self._toggle_send_stop(False)
                return
            # 撞忙复核（同 _finish_deferred_send）：本条 defer 到执行之间可能有别的
            # send 抢先启动 worker，此时 execute() 会拒绝并把 UI 回滚成空闲态，
            # 而真实 worker 仍在跑（按钮不是停止、正文只流浪 fallback 到工具框）。
            # 在发送前拦下：条目回队首等本轮结束续发，UI 保持流式态。
            if self._worker_actually_busy():
                _settle_waiting_followups(self, self._reply_token, False)
                assistant_card.deleteLater()
                if user_card is not None:
                    user_card.deleteLater()
                self._current_assistant_card = None
                if entry.get("event_id"):
                    # 收件箱会重试；不把绑定会话的通知变成可编辑或跨会话续发的普通消息。
                    return
                self._pending_message_queue.insert(0, entry)
                self._refresh_queue_card()
                logger.info("[BusySend] 续发撞上已启动 worker，条目回队首等本轮结束")
                return
            if session and self.backend.tool_resources:
                self.backend.set_session_context(session.session_id)
            engine_kwargs = {**(entry.get("input_meta") or {}), "_submit_request_id": assistant_card._submit_request_id}
            if entry.get("turn_prompt"):
                engine_kwargs["_turn_prompt"] = copy.deepcopy(entry["turn_prompt"])
            if turn_id:
                engine_kwargs["_turn_id"] = turn_id
            if _user_content is not None:
                engine_kwargs["_user_content"] = _user_content
            if image_paths:
                engine_kwargs["_image_attachments"] = list(image_paths)
            # 系统注入消息（SubAgentFinished / TeamMail 等）保留身份标记，
            # 否则落库后被当成用户亲口说的话（用户气泡 + 进标题/历史指纹）
            if hook_event:
                engine_kwargs["_hook_event"] = hook_event
            if llm_config:
                engine_kwargs["_llm_config"] = llm_config
            if is_delivery:
                engine_kwargs["_delivery_id"] = entry["event_id"]
                engine_kwargs["_hook_injected"] = True
            self._session_dirty = True
            reply_token = self._reply_token
            self._submitting_reply_token = reply_token

            def settled(sent, error=None, queued=False):
                if getattr(self, "_is_destroyed", False):
                    return
                _settle_waiting_followups(self, reply_token, sent)
                navigate = _take_pending_navigation(self, reply_token)
                if error:
                    logger.warning(f"[Queue] 续发失败 {error}")
                if not sent:
                    stored = session and any(
                        (
                            msg.get("_delivery_id") == entry.get("event_id")
                            if is_delivery
                            else engine_messages.user_turn_id(msg) == turn_id
                        )
                        for msg in session.messages
                    )
                    if self._reply_token is not reply_token or self._current_assistant_card is not assistant_card:
                        if not stored:
                            self._discard_deferred_cards(assistant_card, user_card)
                        return
                    # 同步错误已经呈现在卡片上，提问也已写入历史。
                    if stored and not self._is_streaming:
                        return
                    self._is_streaming = False
                    self._toggle_send_stop(False)
                    assistant_card.deleteLater()
                    self._current_assistant_card = None
                    # 🛡️ 条目放回队首：出队后若发送失败会静默丢弃（用户已看到气泡却
                    # 永远等不到回复），放回后可由下次续发或卡片「立即插入」重试
                    # 预处理可能已写入用户消息；此时保留已发送的气泡，避免重试重复写入。
                    if stored:
                        return
                    if user_card is not None:
                        user_card.deleteLater()
                    if entry.get("event_id"):
                        return
                    self._pending_message_queue.insert(0, entry)
                    self._refresh_queue_card()
                    _bottom_notice(
                        self,
                        InfoBar.warning,
                        title="排队发送失败",
                        content="剩余排队消息已保留，可稍后手动插入或删除",
                        orient=Qt.Horizontal,
                        isClosable=True,
                        duration=3000,
                    )
                    return
                if self._reply_token is not reply_token or self._current_assistant_card is not assistant_card:
                    return
                self._sync_batch_structures()
                self._fix_new_card_message_index(user_text=user_text)
                self._advance_visible_batch_window()
                self._register_new_cards_into_batches()
                # 标题生成（TeamMail 排队消息同口径）
                self._publish_title_request()
                self._update_history_questions_badge()
                if navigate is not None and self._reply_token is reply_token:
                    navigate()

            try:
                sent = self.backend.send_message_to_engine(
                    user_text,
                    _target_session_id=str(getattr(session, "session_id", "") or ""),
                    _settled=settled,
                    **engine_kwargs,
                )
            except (OSError, RuntimeError, LookupError, ValueError, TypeError) as exc:
                settled(False, exc)
            else:
                if sent is not None:
                    settled(sent)

        self._deferred_send_pending += 1
        self._schedule_session_send(session, assistant_card, user_card, _do_deferred_send)

    def _clear_pending_message_queue(self):
        """清空当前会话的排队消息（[并发] 其它会话的排队保留，由其后台上流结束续发）。"""
        cur_sid = str(getattr(self, "_current_session_id", "") or "")
        self._pending_message_queue = [
            e for e in self._pending_message_queue if str(e.get("session_id") or "") != cur_sid
        ]
        # 已撤回插话登记同为会话级内存态：旧会话登记残留会在跨会话同文本
        # + stash 迟到时序下误吞新会话本应回填的插话
        self._interject_withdrawn_texts = set()
        self._refresh_queue_card()

    def _on_queued_user_injected(self, count: int):
        """worker 已消费用户插话 → 旧回复卡收尾，开新回复卡承接后续流式

        跨线程 queued 信号保序：本槽执行完成后，本轮 _make_api_call 的流式
        chunk 才会到达，必然写进新卡。多条插话一次消费只开一张卡。
        """
        if getattr(self, "_is_destroyed", False):
            return
        logger.info(f"[Interject] worker 消费插话 {count} 条，开新回复卡 win={getattr(self, '_window_id', '?')}")
        old = self._current_assistant_card
        if old is not None and not memory_governor._is_sip_deleted(old):
            old.stop_streaming_anim()
            old.finish_streaming()
        card = self._append_assistant_message(
            model_name=self._current_model_name,
            config_id=self._current_provider_name,
        )
        self._current_assistant_card = card
        card.start_elapsed_tracking()
        # 新卡立即纳入批次账本（与 _do_deferred_send 同口径）。否则它在下一次
        # 正常发送前没有 _message_index：隐藏标签页时既不受流式保护、切回重建
        # 时也不会按批次归位，表现为流式卡与对应问题卡顺序错乱。
        self._sync_batch_structures()
        self._fix_new_card_message_index()
        self._register_new_cards_into_batches()
        if self._should_follow_bottom():
            self._scroll_to_bottom()

    def _on_stream_started(self):
        if getattr(self, "_is_destroyed", False):
            return
        self._is_streaming = True
        # 🛡️ 不覆盖首次设置的 _response_start_time（_on_send_clicked 已设），
        # 避免多个 worker 迭代（如工具执行后重开 API 调用）时耗时被重置。
        if self._response_start_time is None:
            self._response_start_time = time.time()
        self._set_ai_state("streaming")
        if self._current_assistant_card:
            # 身份行刷新：占位卡身份在发送同步段解析，早于 PreUserMessage hook
            # （@助手切换在后台线程）；流式开始时 hook 必已完成，以最新身份重画。
            # 无变化时 set_identity 不会被调（零成本幂等）。
            self._current_assistant_card.refresh_identity()
            # 🛡️ 只在尚未开始计时时启动，避免重复调用重置计数器。
            if self._current_assistant_card._elapsed_start_time is None:
                self._current_assistant_card.start_elapsed_tracking()
        # 内容已由 MessageCard._markdown_text 累加，无需主窗口冗余存储
        # 每个新的流式轮次清空工具结果去重集合
        self._processed_tool_result_ids: set = set()
        # tool_call_id -> 拥有其运行折叠框的卡片。
        # 保证工具结果（append_tool_result）与运行折叠框落在同一张卡片上，
        # 避免结果写入别的卡片导致运行框永远无法转换为完成框、并持续累积。
        self._tool_card_map.clear()  # 每轮重置（初始化已上移 __init__）
        # 当 LLM 实际开始流式响应时切换为停止按钮
        # 这样内建函数/子智能体执行后的回调阶段不会误切换按钮状态
        self._toggle_send_stop(True)
        if self._current_assistant_card:
            self._current_assistant_card.start_streaming_anim()

    def _on_content_received(self, content_piece: str):
        if getattr(self, "_is_destroyed", False):
            return
        # 背景：stream_started 在 worker 启动时即触发（早于任何内容），
        # 随后 thinking_started（推理内容到达）覆盖为 thinking，
        if self._ai_state == "thinking":
            self._set_ai_state("streaming")

        # [PERF] 流式密集型渲染保护：单次事件循环中积累的多个 content_piece
        # 合并为一次 update_content 调用。重复调用仅保留最后一段，避免
        # MessageCard.append_chunk → _schedule_render → setHtml 高频链式触发。
        # 刷新时机：下一次 content_received 信号（由 运行时 批处理阈值 80ms 保障），
        # 或 MessageCard._SAFETY_RENDER_INTERVAL (2000ms) 安全兜底触发。
        if card := self._current_assistant_card:
            start = _consume_preview(card, len(content_piece))
            if not start or start < len(content_piece):
                self._update_assistant_message(card, content_piece[start:])
        self._persist_stream_piece("content", content_piece)
        if content_piece:
            self._schedule_live_context_usage()

    def _on_reasoning_content_received(self, reasoning_piece: str):
        """处理 DeepSeek 思考内容（流式接收）"""
        if getattr(self, "_is_destroyed", False):
            return
        card = self._current_assistant_card
        if card and getattr(card, "_content_data", None) is not None:
            start = _consume_preview(card, len(reasoning_piece))
            if not start or start < len(reasoning_piece):
                card.start_streaming_anim()
                card.append_reasoning(reasoning_piece[start:])
        self._persist_stream_piece("reasoning_content", reasoning_piece)
        if reasoning_piece:
            self._schedule_live_context_usage()

    def _on_output_phase_finished(self, phase: str):
        card = self._current_assistant_card
        if not getattr(self, "_is_destroyed", False) and hasattr(card, "finish_output_phase"):
            if not _consume_preview(card, 1):
                card.finish_output_phase(phase)

    def _on_thinking_started(self):
        """新轮次思考开始，为当前助手卡片创建新的独立思考块"""
        if getattr(self, "_is_destroyed", False):
            return
        self._set_ai_state("thinking")
        card = self._current_assistant_card
        if card and getattr(card, "_content_data", None) is not None:
            card.start_streaming_anim()
            card.start_new_thinking_block()

    def _on_tool_args_updated(self, tool_call_id: str, tool_name: str, partial_args: dict):
        """工具参数流式更新 — 流式接收过程中，参数逐块解析完成后触发"""
        if getattr(self, "_is_destroyed", False):
            return

        # 专属 UI 工具（metadata["ui_managed"]）：不创建流式块，由专属 UI 处理
        try:
            from ...dependencies import tools_registry

            _ui_managed = tools_registry().is_ui_managed(tool_name)
        except Exception:
            _ui_managed = False
        if _ui_managed:
            return

        # 注入到当前助手卡片的消息内容中（替代独立 ToolFloatingWidget）
        # 🐛 修复：统一使用 _current_assistant_card，避免与 _on_tool_result_received
        # 中的 fallback 路径分歧（_find_latest_assistant_card 在子智能体/多轮场景下
        # 可能解析到不同卡片，导致运行框与结果落在不同卡片，运行框永不转换）。
        card = self._current_assistant_card or self._find_latest_assistant_card()
        if card and getattr(card, "update_tool_streaming", None):
            # 记录 tool_call_id 归属的卡片，确保工具结果落在与运行折叠框同一张卡片上
            self._tool_card_map[tool_call_id] = card
            card.update_tool_streaming(tool_call_id, tool_name, partial_args)

    def _on_tool_call_started(self, tool_call_id: str, tool_name: str, arguments: dict, round_id: str = None):
        if getattr(self, "_is_destroyed", False):
            return
        # 模型开始调用工具时激活彩虹边框（即使返回内容不含文本）
        if self._current_assistant_card:
            self._current_assistant_card.start_streaming_anim()
            # 🚀 [PERF] 工具调用触发时强制渲染待处理的正文
            # 工具调用前到达的 content_batch 已通过 append_chunk 写入
            # _markdown_text，但若未达自然边界（无句号/换行），安全定时器
            # 要等 300ms 才渲染。强制立即渲染让用户在工具执行前先看到正文，
            # 避免"正文等工具执行完才出现"的感知。
            # ⚠️ _schedule_render 是 CodeWebViewer 的方法，不是 MessageCard 的，
            # 需通过 .viewer 访问。viewer 可能为 None（懒渲染未就绪）。
            _vwr = getattr(self._current_assistant_card, "viewer", None)
            if _vwr is not None:
                # [v2] 正文块已定型：同帧把 live 纯文本尾态正式化（无该方法时退回普通调度）
                _finalize_cb = getattr(_vwr, "mark_live_tail_finalized", None)
                if callable(_finalize_cb):
                    _finalize_cb()
                else:
                    _vwr._schedule_render(immediate=True)

        # 🐛 修复：在工具启动路径也触发 _maybe_finish_thinking_for_tool，
        # 覆盖 LLM 只输出 reasoning 然后直接调用工具（无 update_tool_streaming）的场景。
        # 原实现仅依赖 update_tool_streaming 触发，导致思考块永不 finalize。
        if self._current_assistant_card and getattr(
            self._current_assistant_card, "_maybe_finish_thinking_for_tool", None
        ):
            self._current_assistant_card._maybe_finish_thinking_for_tool(tool_call_id)

        # 独占模式（如 AutoLoop 运行）期间不显示工具调用 UI
        if self._exclusive_ui_modes:
            return

        # 交互式工具（metadata["interactive"]=True）：由 运行时 的 question_asked
        # 信号 → _on_question_asked 统一处理（含规范化后的数据）
        # 这里只需记录 ID，不做显示避免竞态
        try:
            from ...dependencies import tools_registry

            _interactive = tools_registry().is_interactive(tool_name)
            _ui_managed = tools_registry().is_ui_managed(tool_name)
        except Exception:
            _interactive = False
            _ui_managed = False
        if _interactive:
            self._question_tool_call_id = tool_call_id
            self._hide_all_cards_for_question()
            return

        # 专属 UI 工具：不创建通用流式块，UI 联动由工具结果驱动
        # （如 todowrite：卡片事件携带 result/todos → 插件订阅后投影到任务列表面板）
        if _ui_managed:
            return

        # 工具参数接收完成，更新预览文本，保持"执行中"状态（金色转圈继续显示）
        # 转圈在 append_tool_result（工具结果返回）时由 DOM 原地替换自然消失，
        # 不可提前设为完成态 —— 此时工具尚未执行。
        # 🐛 修复：统一使用 _current_assistant_card，与 _on_tool_result_received
        # 的 fallback 保持一致，避免卡片定位分歧导致运行框卡死。
        card = self._current_assistant_card or self._find_latest_assistant_card()
        if card and getattr(card, "update_tool_streaming", None):
            # 记录 tool_call_id 归属的卡片，确保工具结果落在与运行折叠框同一张卡片上
            self._tool_card_map[tool_call_id] = card
            card.update_tool_streaming(tool_call_id, tool_name, arguments)
            if mark_started := getattr(card, "mark_tool_started", None):
                mark_started(tool_call_id, tool_name, arguments)

    def _handle_toggle_window_command(self, args: str):
        """/toggle-window 命令：一键隐藏/显示所有窗口"""
        from ...tray_manager import TrayManager

        TrayManager.get_instance()._toggle_all_windows()

    def _handle_toggle_sidebar_command(self, args: str):
        """/toggle-sidebar 命令：切换左侧边栏收起/展开（同标题栏左侧按钮）"""
        tm = TabManagerWindow.get_instance()
        if tm is not None:
            tm._tab_panel._toggle_sidebar()

    def _handle_toggle_workbench_command(self, args: str):
        """/toggle-workbench 命令：切换右侧工作台显示/隐藏（同标题栏右侧按钮）"""
        tm = TabManagerWindow.get_instance()
        if tm is not None:
            tm.toggle_workbench()

    def _handle_clear_command(self, args: str):
        """/clear 命令：清空当前会话的所有消息（重新显示欢迎页）"""
        self._on_clear_shortcut()

    def _on_background_tool_result(self, session_id: str, tool_call_id: str, tool_name: str, result=None):
        """后台会话（非当前 UI 绑定）的工具结果：转发给该会话驻留卡片上的订阅者。

        后台会话走无头流式，不经过 UI 回调，``assistant_card.tool_result`` 事件不会
        发布；这里按 session_id 找到切走时驻留的流式卡片，补发同名事件（带 result
        载荷，供任务列表/更改栏等卡片订阅者按会话收集）。无驻留卡片时交给切回/
        历史渲染的 restored 事件。
        """
        if getattr(self, "_is_destroyed", False):
            return
        sid = str(session_id or "")
        if not sid:
            return
        entry = (self.__dict__.get("_kept_session_tabs") or {}).get(sid)
        if not isinstance(entry, dict) or not entry.get("running"):
            return
        card = entry.get("active_card")
        if card is None or memory_governor._is_sip_deleted(card):
            return
        try:
            event_bus().publish(
                "assistant_card.tool_result",
                host=self,
                card=card,
                tool_call_id=str(tool_call_id or ""),
                tool_name=str(tool_name or ""),
                session_id=sid,
                result=result,
            )
        except Exception as exc:  # noqa: BLE001 - 事件发布失败不拦主流程
            logger.debug(f"[FileChanges] 后台工具结果事件发布失败: {exc}")

    def _on_tool_result_received(self, tool_call_id: str, tool_name: str, arguments: dict, result: Any):
        if getattr(self, "_is_destroyed", False):
            return

        # 去重保护：_emit_with_callback 双路径（event_bus + signal.emit）
        # 会导致本方法被调用两次，产生重复工具块
        if not hasattr(self, "_processed_tool_result_ids"):
            self._processed_tool_result_ids: set = set()
        if tool_call_id in self._processed_tool_result_ids:
            return
        self._processed_tool_result_ids.add(tool_call_id)
        self._schedule_live_context_usage()

        # 同一轮并行工具共用一次模型用量，不逐条同步查询执行进程。
        if self.__dict__.get("context_usage_ring") is not None:
            timer = self.__dict__.get("_tool_cache_stats_timer")
            if timer is None:
                timer = self._tool_cache_stats_timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(self._refresh_cache_stats)
            if not timer.isActive():
                timer.start(40)

        if self._exclusive_ui_modes:
            # 独占模式（如 AutoLoop）：只记录日志，不操作 UI
            logger.debug(f"[ToolUI] 工具完成（独占模式跳过 UI）: {tool_name}")

        # 支持 ToolResult 对象和 dict 格式的 result
        # ⚠️ content 可能是 dict/list（如子智能体工具 subagent_para/subagent_status/dag
        #    返回 ToolResult(True, content={"tasks":...})）。必须用 JSON 序列化，不能 str()——
        #    str(dict) 产生 Python repr（单引号 + 真实换行），会被 _render_tool_block_content
        #    的行锚定字段解析（^success:|^diff:|^echarts:|^tool_call_id:）误判边界，
        #    并导致 _parse_subagent_task_ids 的 json.loads 失败。
        #    与 hook_dispatch/tool_hooks.py 的 hook 路径保持一致。
        if isinstance(result, dict):
            success = result.get("success", True)
            error_msg = result.get("error", "") or ""
            raw_content = result.get("content", "")
        else:
            success = getattr(result, "success", True) if hasattr(result, "success") else True
            error_msg = str(getattr(result, "error", "") or "")
            raw_content = getattr(result, "content", None) if hasattr(result, "content") else None

        if not success and error_msg:
            content = error_msg
        elif raw_content is None:
            content = ""
        elif isinstance(raw_content, str):
            content = raw_content
        else:
            # dict/list 等非字符串 content → 序列化为 JSON，避免 Python repr 破坏渲染
            try:
                content = json.dumps(raw_content).decode("utf-8", errors="replace")
            except TypeError, ValueError:
                content = str(raw_content)

        # 字段驱动：工具结果携带 artifacts 字段 → 挂成果栏（todos 由插件订阅卡片事件处理）
        # 语义差异：成果不迁卡（见 _sync_artifact_panel docstring）
        artifacts = result.get("artifacts") if isinstance(result, dict) else getattr(result, "artifacts", None)
        if artifacts:
            self._sync_artifact_panel(artifacts)
        # 工作台浮层联动：文件写入类工具完成后刷新工作台各页
        try:
            # 隐藏的工作台会在展开时自拉。撤销条和差异页独立于工作台，仍须实时同步。
            tm = TabManagerWindow.get_instance()
            panel = getattr(tm, "workbench_panel", None)
            if (
                tool_name
                and panel is not None
                and tm.get_current_window() is self
                and (self.__dict__.get("_pending_file_undo") or self.__dict__.get("_diff_review_tabs") or panel.isVisible())
            ):
                recorder = self.backend.file_recorder
                if recorder is not None and recorder.is_tracked_operation(tool_name):
                    self._push_workbench_updates()
        except Exception:
            pass
        # 工具结果块由 append_tool_result 原地转换处理，无需额外动作

        # 提取 diff 字段（ToolResult 对象或 dict 格式）
        diff_val = None
        if isinstance(result, dict):
            diff_val = result.get("diff", None)
        else:
            diff_val = getattr(result, "diff", None) if result else None

        # 提取 echarts 字段（ToolResult 对象或 dict 格式）
        echarts_val = None
        if isinstance(result, dict):
            echarts_val = result.get("echarts", None)
        else:
            echarts_val = getattr(result, "echarts", None) if result else None

        if self._current_assistant_card:
            # 工具结果必须写入“拥有该运行折叠框”的卡片（与流式块同一张），
            # 否则运行框无法被原地转换为完成框，并会不断累积。
            target_card = self._tool_card_map.get(tool_call_id) or self._current_assistant_card
            # 切回快照可能已经显示了结果。只跳过重复行，保留成果栏和订阅者的完整回调。
            if tool_call_id not in getattr(target_card, "_finished_streaming_ids", ()):
                target_card.append_tool_result(
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    arguments=arguments or {},
                    success=success,
                    result=content,
                    diff=diff_val,
                    echarts=echarts_val,
                )

            event_bus().publish(
                "assistant_card.tool_result",
                host=self,
                card=target_card,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                session_id=str(self.__dict__.get("_current_session_id", "") or ""),
                result=result,
            )

        # 🐛 工具结果回填是流式期间最高频的强制滚底源（长任务一次跑十几轮工具，
        # 每轮一次），此前完全不看用户位置 → 「强制滚动太多」的主要来源之一。
        if self._should_follow_bottom():
            self._scroll_to_bottom()

    def _find_latest_assistant_card(self) -> Optional[MessageCard]:
        for i in range(self.chat_layout.count() - 1, -1, -1):
            item = self.chat_layout.itemAt(i)
            if item and item.widget():
                widget = item.widget()
                if isinstance(widget, MessageCard) and widget.role == "assistant":
                    return widget
        return None

    def _notify_completed_session(self, session) -> None:
        if not self.cfg.llm_notify_enabled.value or not session or not session.messages:
            return
        last = session.messages[-1]
        if not last or last.get("role") != "assistant" or last.get("_hook_event"):
            return

        from ...dependencies import session_preview

        content = last.get("content", "")
        if isinstance(content, list):
            content = engine_messages.content_to_text(content)
        title = session.topic_summary or session.name or "对话完成"
        preview = session_preview.get_reply_preview(content) or "回复已完成"
        self._notify_if_inactive(title, preview, reply_session_id=session.session_id)

    def _notify_if_inactive(self, title: str, message: str, *, reply_session_id: str = ""):
        if not self.cfg.llm_notify_enabled.value:
            return

        if not self._should_show_inactive_notification():
            return

        from ...utils.notification_sounds import play_notification_sound

        play_notification_sound(self.cfg.llm_notify_sound.value)

        # 使用全局 TrayManager 发送通知（避免多窗口多个托盘图标的问题）
        # 传递顶层窗口引用，确保点击通知时能正确恢复最小化的对话框
        from ...tray_manager import TrayManager

        tray = TrayManager.get_instance()
        # 提问/授权同样使用静音原生通知，只有完成通知允许快捷回复。
        session_id = reply_session_id or str(getattr(self, "_current_session_id", "") or "")
        if session_id and tray.notify_chat_completion(
            title, message, self, session_id, allow_reply=bool(reply_session_id)
        ):
            return

        top_window = self.window() if callable(self.window) else self
        tray.notify(title, message, window=top_window, session_id=session_id)

    def _should_show_inactive_notification(self) -> bool:
        """按焦点开关判断，最小化或隐藏的窗口仍然接收通知。"""
        skip_focused = getattr(self.cfg, "llm_notify_skip_focused", None)
        if skip_focused is not None and not bool(skip_focused.value):
            # 配置关闭「窗口在焦点时不通知」：不再看焦点/前台，直接通知
            return True
        # 以聊天页实际所属的顶层窗口判断焦点。
        window = self.window()
        if window is None or not window.isVisible() or window.isMinimized():
            return True

        native_result = self._is_window_in_foreground_native(window)
        if native_result is not None:
            return not native_result

        app = QApplication.instance()
        # macOS 切到其他应用后，Qt 仍可能保留上一个 activeWindow。
        if app is None or app.applicationState() != Qt.ApplicationActive:
            return True
        active_window = app.activeWindow()

        # When the current app is not foreground, the chat reply should notify.
        if active_window is None:
            return True

        if active_window is window:
            return False

        return not window.isActiveWindow()

    def _is_window_in_foreground_native(self, window) -> Optional[bool]:
        """Use the OS foreground window when available to avoid Qt focus misreads."""
        if os.name != "nt":
            return None

        try:
            user32 = ctypes.windll.user32
            foreground_hwnd = user32.GetForegroundWindow()
            if not foreground_hwnd:
                return None

            foreground_pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(foreground_hwnd, ctypes.byref(foreground_pid))
            return foreground_pid.value == os.getpid()
        except Exception:
            return None

    def _on_stream_finished(self, response: str):
        if getattr(self, "_is_destroyed", False):
            return
        finished_token = self._reply_token
        self._is_streaming = False
        self._toggle_send_stop(False)
        self._set_ai_state("idle")
        display = display_state(_mw_attr(self, "backend"), _mw_team_current_session_id(self))
        if display.get("recovered", True):
            self._restore_recovered_interjects()
        # 缺陷 3：流结束仍有待输入浮动卡残留时一并收起（幂等）
        self._dismiss_pending_overlay_cards()

        replies = []
        # 写入模型名称/服务商到卡片和 session 消息
        # 🛡️ 用卡片快照（创建时刻的窗口选择）而非此刻的 _current_model_name：
        # 流式期间用户切换模型不应改写本轮消息/卡片的模型归属（切错服务商根因之一）。
        if self._current_assistant_card:
            round_model, round_config_id = self._round_model_snapshot()
            if round_model:
                provider_display = self._valid_configs.get(round_config_id, {}).get("display_name", round_config_id)
                # 卡片创建时已带正确值，仅在缺失时补写（防旧路径建卡未传 model_name）
                if not getattr(self._current_assistant_card, "model_name", ""):
                    self._current_assistant_card.set_model_name(
                        round_model,
                        provider_name=provider_display,
                        config_id=round_config_id,
                    )
                session = self.session_manager.get_current_session()
                if session and session.messages:
                    # 🐛 修复：只更新本轮回复的 assistant 消息（replies），避免每次新对话
                    # 把历史消息的 model_name/provider_name/config_id 都覆盖成当前轮的，
                    # 导致之前卡片的页脚模型显示全部变成最后那次对话的模型。
                    replies = self._reply_messages(session.messages)
                    for msg in replies:
                        msg["model_name"] = round_model
                        if not msg.get("provider_name") and provider_display:
                            msg["provider_name"] = provider_display
                        if not msg.get("config_id") and round_config_id:
                            msg["config_id"] = round_config_id
        # 计算流式耗时并设置到卡片底部栏
        elapsed = None
        if self._response_start_time is not None:
            elapsed = time.time() - self._response_start_time
        self._response_start_time = None

        if self._current_assistant_card and not memory_governor._is_sip_deleted(self._current_assistant_card):
            if elapsed is not None:
                usage = MessageBatchMixin._reply_usage(reversed(replies))
                self._current_assistant_card.set_meta_info(elapsed=elapsed, token_usage=usage or None)
            self._current_assistant_card.finish_streaming()

        # 🛡️ 流式完成后显式滚底：finish_streaming 触发的最后一次全量渲染
        # 替换 DOM 后，contentHeightChanged 可能因高度不变而不触发，或
        # 触发时 _is_streaming 已为 False 导致 _on_message_card_height_changed
        # 不滚底。此处显式调用（内部有 50ms 定时器等待 WebEngine 布局完成）。
        # 🐛 但必须过守卫：原实现无条件滚底 + 「流式结束 2s 宽限期」显式忽略
        # away，用户流式中途上滚读历史后，结束瞬间必被拽回 —— 这是最被诟病的一处。
        # 现在改为「用户已离开底部就保持位置」，等用户自己滚回底部再恢复跟随。
        if self._should_follow_bottom():
            # 🆕 sticky 1500ms：finish_streaming 的全量重渲染实测约 450ms 才把高度
            # 落地（md 2.6w 字符 → 2614px），期间 maximum 被连续推高，靠「单卡
            # delta 补偿 + 8×300ms 兜底」系统性追不上（补偿落点偏小）。锚定期每
            # 100ms 强制 setValue(maximum)，用户一滚立即失效（_on_scroll_changed）。
            self._scroll_to_bottom(sticky_ms=1500)
            # [P1 步骤6] 原 500/1000ms 两处 singleShot(_scroll_to_bottom_if_following)
            # 盲滚底已删：终渲染高度变化经 rangeChanged 即时贴底，早于 500ms，
            # 不再与用户滚轮竞争。

        # 轮次落定：把最终整轮耗时写入 session 消息并标记脏，确保随后保存落盘
        # （_on_messages_updated 写的是最后一次消息更新时刻，早于真正的结束时刻）。
        if elapsed is not None:
            self._stamp_final_reply_elapsed(elapsed)
        if self.history_manager and not getattr(self, "_session_switched", False):
            self._save_current_session_to_history()
            _finished_session = self.session_manager.get_current_session()
            if _finished_session is not None and getattr(_finished_session, "is_temp", False):
                # 临时会话不落盘：流结束仍通知历史列表刷新（时间/预览）
                self._notify_history_data_changed()

        # 🛡️ 延迟非UI关键操作到下一轮事件循环，让上一次 _perform_update 的
        # WebEngine layout/paint 事件有机会先被处理，避免主线程连续阻塞导致
        # UI 卡顿后「刷的更新一片」
        # 下一拍可能已切换会话或开始同一会话的下一轮，不能再保存新一轮的卡片。
        def cleanup_finished_reply():
            if finished_token is self._reply_token:
                self._do_post_stream_cleanup()

        QTimer.singleShot(0, cleanup_finished_reply)

        # 分支标签校准：本轮模型可能在会话里用 bash 自行 git switch/checkout，
        # 工作目录没变 → chip 的缓存键没变，不主动重检就会一直显示切走前的分支。
        # 延后到下一轮事件循环，不抢终渲染的主线程；缓存命中时零 git 开销。
        QTimer.singleShot(0, lambda: self._update_branch(after_turn=True))

        # 先释放本轮任务邮件，再处理同轮注入的信。只有后者会拉起下一封，
        # 避免把刚启动的新邮件当成本轮未回复的旧信回滚。
        try:
            self._on_task_stream_finished()
            if (
                display.get("team_mail", True)
                or _mw_attr(self, "_injected_team_mails")
                or (_mw_attr(self, "_team_injected_by_session") or {}).get(_mw_team_member_id(self))
            ):
                self._finalize_injected_team_mails()
        except (OSError, LookupError, RuntimeError) as exc:
            logger.warning(f"[TeamMail] 回复结束时未能同步团队邮件: {exc}")

        self._focus_input_if_active()

        # 插件登记的动作（停流/新建/发消息）：本轮真正结束，主线程按序执行。
        # 放最后：drain 里新建会话会切走当前会话，避免旧会话的续发调度落在新会话上
        # （排队消息本身按 session_id 归属，切会话不丢不清）。
        self._drain_action_queue()
        from ... import session_events

        session_events.schedule(self)

    def _drain_action_queue(self):
        """执行插件登记的动作队列（停流 → 新建 → 发消息）

        插件在工具执行期只能入队：同步停流会杀掉正在执行该工具的 worker。
        到这里本轮已真正结束，按登记顺序执行是安全时机。
        window_id 只做精确匹配，拿不到就不执行（防多窗口串窗）。
        """
        try:
            from ...dependencies import action_queue

            wid = str(getattr(self, "_window_id", "") or "")
            queue = action_queue.get_action_queue()
            items = queue.peek(wid)
            pending = [item["action"] for item in items]
            blocked = {
                sid
                for item in items
                if item["action"] == "handoff"
                and (sid := item["payload"].get("expected_session_id"))
                and self._session_is_running(sid)
            }
            if not pending:
                return
            if self._worker_actually_busy():
                blocked.update(("", str(self._current_session_id or "")))
            logger.info(f"[ActionQueue] drain 开始 wid={wid} actions={pending}")
            handlers = {
                "handoff": self._handle_action_handoff,
                "interrupt": self._handle_action_interrupt,
                "new": self._handle_action_new,
                "send": self._handle_action_send,
                # #10：一句话组队——开窗（TOCTOU 二次过滤后批量拉起）+ leader 分组/watcher
                "team_spawn": lambda p: self._drain_team_spawn(p),
                "team_leader_watch": lambda p: self._drain_team_leader_watch(p),
            }
            done = queue.drain(wid, handlers, blocked=blocked)
            logger.info(f"[ActionQueue] drain 结束 已执行 {done}/{len(pending)} 个")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 动作队列执行失败: {e}")

    def _handle_action_interrupt(self, payload: dict):
        """动作队列的 interrupt：入队带了发起会话且已不是当前会话 → 定向停该会话。"""
        expected = str((payload or {}).get("expected_session_id") or "")
        if expected and not self._action_session_matches(payload or {}):
            # [并发] 动作发起会话已不在前台：按会话定向停它自己的 run，不得误停当前会话
            try:
                from ...dependencies import session_activity

                svc = session_activity
                snap = svc.snapshot(expected) or {}
                if snap.get("running") or snap.get("queued"):
                    svc.stop(expected)
            except Exception:  # noqa: BLE001 - 定向停流失败不拦后续动作
                logger.exception(f"[ActionQueue] 后台会话定向 interrupt 失败 {expected[:8]}")
            return
        self._stop_stream_for_actions()

    def _drain_team_spawn(self, payload: dict):
        """动作队列的团队开窗：角色 TOCTOU 二次过滤后批量拉起（#10）

        入队到 drain 之间角色可能被删除/重载，再过滤一次防 ghost 成员
        （_spawn_team_member_window 的前置 join 不做角色校验）。批量语义由
        _spawn_team_members 自带（begin_batch_add 批量布局 + idx×50ms 错峰），
        此处不再包循环。

        create 路径额外透传 leader_agent / keep_current_active：leader 由新
        窗口担任（开窗后回写 leader_window_id），且整个搭建过程不抢当前
        焦点 tab（调用窗口保持非团队成员）。
        """
        agents = []
        for entry in payload.get("agents") or []:
            if isinstance(entry, dict):
                if str(entry.get("agent_name") or "").strip():
                    agents.append(dict(entry))
            elif str(entry or "").strip():
                agents.append(str(entry).strip())
        if not agents:
            return
        am = self.backend.agent_manager if self.backend else None
        valid = [
            a
            for a in agents
            if am is not None and am.get_agent(a.get("agent_name") if isinstance(a, dict) else a) is not None
        ]
        dropped = [a.get("agent_name") if isinstance(a, dict) else a for a in agents if a not in valid]
        if dropped:
            logger.warning(f"[team_spawn] 角色已失效，跳过开窗: {dropped}")
            try:
                _bottom_notice(
                    self, InfoBar.warning, "成员角色已失效", f"以下角色开窗被跳过: {', '.join(dropped)}", duration=4000
                )
            except Exception:
                pass
        if valid:
            if payload.get("origin_session") and payload.get("leader_agent") and payload.get("keep_current_active"):
                self._get_team_manager().link_origin(
                    payload["run_id"], payload["origin_session"], payload.get("team_label") or ""
                )
            self._spawn_team_members(
                valid,
                run_id=str(payload.get("run_id") or ""),
                team_label=str(payload.get("team_label") or ""),
                team_name=str(payload.get("team_name") or ""),
                leader_agent=str(payload.get("leader_agent") or ""),
                keep_current_active=bool(payload.get("keep_current_active", False)),
            )

    def _drain_team_leader_watch(self, payload: dict):
        """兼容旧插件的 leader 登记，只更新发起会话。"""
        from ...dependencies import tools_team_members
        from ..tab_manager_window import TabManagerWindow

        sid = str(payload.get("expected_session_id") or "")
        run_id = str(payload.get("run_id") or "")
        if not sid or not run_id:
            return
        session = self.backend.get_current_session(sid)
        if session is None or getattr(session, "is_temp", False):
            return
        team_label = str(payload.get("team_label") or "")
        identity = tools_team_members.session_team_meta(session)
        if identity and identity["run_id"] != run_id:
            return
        agent = identity.get("agent") or "leader"
        tools_team_members.set_session_team_meta(session, run_id=run_id, name=team_label, agent=agent)
        self._persist_session_team_meta(session, run_id=run_id, team_name=team_label, agent_name=agent)
        if self._current_session_id == sid:
            self._team_run_id = run_id
            self._team_name = team_label
            self._team_agent_name = agent
        self._rearm_team_watcher()
        if tm_win := TabManagerWindow.get_instance():
            tm_win._sync_team_tray()

    def _on_action_enqueued(self, wid: str):
        """入队信号已回到主线程。由统一执行入口按目标过滤忙碌会话。"""
        if wid == str(getattr(self, "_window_id", "") or ""):
            self._drain_action_queue()

    def _on_team_spawn_now(self, wid: str, payload: dict):
        """团队开窗实时槽（主线程）：流式期间也立即创建窗口。

        与 _drain_action_queue 的区别是不受 busy 守卫限制。create/add 的
        语义要求「创建即生效」，等本轮结束才开窗会让用户体感卡一轮。
        代价：窗口构造与会话初始化占用主线程（数百毫秒），属既定取舍。
        """
        if wid != str(getattr(self, "_window_id", "") or ""):
            return
        if getattr(self, "_is_destroyed", False):
            return
        try:
            self._drain_team_spawn(payload or {})
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[team_spawn] 实时开窗失败: {e}")

    def _leave_team_member_session(self, session_id: str, *, save_now: bool = True) -> None:
        """解绑一个成员会话的团队身份（后台会话离队/移除用；不动当前 UI）。"""
        sid = str(session_id or "")
        if not sid:
            return
        tm = self._get_team_manager()
        try:
            tm.leave_team(sid, save_now=save_now)
        except Exception:  # noqa: BLE001
            pass
        # 会话对象可能不在内存（后台未加载成员）——统一走 DB 记录清理
        self._clear_session_team_identity(sid)
        _mw_attr(self, "_team_mail_errors", set()).discard(sid)
        if not save_now:
            return
        self._notify_history_data_changed()
        try:
            self._sync_active_windows_to_team_manager()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._rearm_team_watcher()
        except Exception:  # noqa: BLE001
            pass

    def _on_team_leave_now(self, wid: str):
        """团队退出实时槽（主线程）：工具 leave 后立即完成 UI 收尾。

        wid 为成员身份（session_id）。当前绑定会话 → 走完整
        _handle_team_leave；后台成员会话 → 只解绑该会话成员身份。
        """
        if getattr(self, "_is_destroyed", False):
            return
        wid_s = str(wid or "")
        cur_sid = _mw_team_current_session_id(self)
        win_id = str(getattr(self, "_window_id", "") or "")
        if wid_s and wid_s != win_id and cur_sid and wid_s != cur_sid:
            try:
                self._leave_team_member_session(wid_s)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[team_leave] 后台成员会话离队失败: {e}")
            return
        if wid_s and not cur_sid and wid_s != win_id:
            return
        if cur_sid and wid_s and wid_s != cur_sid and wid_s != win_id:
            return
        try:
            self._handle_team_leave(silent=True)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[team_leave] 实时退出 UI 失败: {e}")

    def _session_in_window(self, session_id: str) -> bool:
        """目标会话是否属于本窗口（含统一会话的后台会话，不必是当前会话）。

        单窗口化后切走的会话不在 session_manager 当前位/会话表里（set_current_session
        覆盖当前位），需再经 backend 会话表、runner 或 backend 归属记录识别，否则
        后台会话的定向发送（定时器、排队续发）会被当成串台丢弃。
        """
        sid = str(session_id or "")
        if not sid:
            return False
        try:
            for session_id in session_ids(self.session_manager):
                if str(session_id or "") == sid:
                    return True
        except Exception:  # noqa: BLE001 - 会话表不可用继续看其余判据
            pass
        backend = getattr(self, "backend", None)
        if backend is not None:
            lookup = getattr(backend, "session_by_id", None)
            if callable(lookup):
                try:
                    if lookup(sid) is not None:
                        return True
                except Exception:  # noqa: BLE001
                    pass
            runner_of = getattr(backend, "session_runner", None)
            if callable(runner_of):
                try:
                    if runner_of(sid) is not None:
                        return True
                except Exception:  # noqa: BLE001
                    pass
        owns = getattr(backend, "owns_session", None) if backend is not None else None
        if callable(owns):
            try:
                return bool(owns(sid))
            except Exception:  # noqa: BLE001 - 归属查询失败按不属于处理
                pass
        return False

    def _action_session_matches(self, payload):
        expected = payload.get("expected_session_id")
        if expected is None:
            return True
        session = self.session_manager.get_current_session()
        return bool(session and session.session_id == expected)

    def _can_deliver_session_event(self, payload):
        session = self.session_manager.get_current_session()
        return bool(
            session
            and session.session_id == payload.get("expected_session_id")
            and not any(
                m.get("_delivery_id") == payload["event_id"]
                and m.get("role") == "user"
                and m.get("_hook_injected") is True
                for m in session.messages
            )
        )

    def _prepare_background_attachments(self, sid, text, paths):
        config = self._get_session_model_config(sid) or {}
        vision = bool(model_metadata.resolve_model_capabilities(config).get("supports_vision"))
        extra = {"_raw_input_text": text, "_input_attachments": list(paths)}
        text, media = self._prepare_attachments(text, paths, vision)
        if media:
            extra["_image_attachments"] = media
            extra["_user_content"] = self._encode_image_attachments_to_multimodal(
                user_text=text, image_paths=media, model_name=config.get("模型名称", ""), session_id=sid
            )
        return text, extra

    def _handle_action_send(self, payload):
        if payload.get("event_id"):
            # 可靠内部通知即使早先已经进入 action_queue，也必须改走
            # mailbox。不能让旧队列条目落入普通 _continue_from_entry 轮次。
            delivery = getattr(self.backend, "deliver_internal_message", None)
            if callable(delivery):
                if not self._action_session_matches(payload):
                    return
                delivery(
                    str(payload.get("text") or ""),
                    event_id=str(payload.get("event_id") or ""),
                    hook_event=str(payload.get("hook_event") or "SessionSend"),
                    expected_session_id=str(payload.get("expected_session_id") or ""),
                )
                return
            if self._can_deliver_session_event(payload):
                self._continue_from_entry(payload)
            return
        expected = str(payload.get("expected_session_id") or "")
        if expected and str(payload.get("mode") or "").strip().lower() == "skip":
            checker = getattr(self.backend, "internal_delivery_is_busy", None)
            if callable(checker):
                try:
                    if checker(expected):
                        return
                except Exception:  # noqa: BLE001 - 判忙失败保留既有派发路径
                    pass
        if expected and not self._action_session_matches(payload):
            # [并发] 定向目标在窗口内但不是当前会话（后台会话）：按 session_id 定向派发，
            # 不得落到 _on_send_clicked（那会把消息发进当前会话，串台）。
            if self._session_in_window(expected):
                sender = getattr(self.backend, "send_to_session", None)
                if callable(sender):
                    try:
                        send_kwargs = {"_ephemeral": bool(payload.get("ephemeral", True))}
                        hook_event = str(payload.get("hook_event") or "").strip()
                        if hook_event:
                            # engine.send_message 只认 _hook_event；不转换会丢标记
                            send_kwargs["_hook_event"] = hook_event
                        text = str(payload.get("text") or "")
                        if paths := payload.get("attachments"):
                            text, extra = self._prepare_background_attachments(expected, text, paths)
                            send_kwargs.update(extra)
                        sender(expected, text, **send_kwargs)
                    except Exception:  # noqa: BLE001 - 定向派发失败不得静默转给当前会话
                        logger.exception(f"[ActionQueue] 后台会话定向发送失败 {expected[:8]}")
            return
        if not payload.get("expected_session_id") or self._action_session_matches(payload):
            kwargs = {"attachment_paths": payload["attachments"]} if "attachments" in payload else {}
            self._on_send_clicked(
                str(payload.get("text") or ""),
                hook_event=payload.get("hook_event"),
                preserve_input=True,
                ephemeral=bool(payload.get("ephemeral", True)),
                **kwargs,
            )

    def _handle_action_handoff(self, payload: dict) -> None:
        """交接文档、创建和首条继续指令由同一动作携带，不登记跨轮重定向。"""
        source = payload["expected_session_id"]
        if not source or not payload.get("content") or not self._session_in_window(source):
            return
        if not self._action_session_matches({"expected_session_id": source}):
            # 后台会话触发交接：新会话留在后台继续，不把当前查看的会话切走。
            self._handle_background_handoff(payload)
            return
        target = self._handle_action_new(payload)
        if target and target != source and self.backend.selected_session_id == target:
            self._handle_action_send(
                {
                    "text": payload["text"],
                    "expected_session_id": target,
                    "ephemeral": False,
                    "hook_event": "SessionSend",
                }
            )

    def _handoff_source_location(self, source_sid: str, source_session) -> Dict[str, str]:
        """读取源会话的项目 / 工作目录 / 工作树，供后台交接继承。"""
        project = ""
        workdir = ""
        worktree_path = ""
        if source_session is not None:
            project = str(getattr(source_session, "originating_project", "") or "")
            meta = getattr(source_session, "metadata", None)
            if isinstance(meta, dict):
                project = project or str(meta.get("project") or "")
                workdir = str(meta.get("workdir") or "")
                worktree_path = str(meta.get("worktree_path") or "")
        if (not project or not workdir or not worktree_path) and self.history_manager is not None:
            try:
                record = self.history_manager.get_session_header(source_sid)
            except Exception:
                record = None
            if isinstance(record, dict):
                project = project or str(record.get("project") or "")
                worktree_path = worktree_path or str(record.get("worktree_path") or "")
                meta = record.get("metadata")
                if isinstance(meta, dict):
                    project = project or str(meta.get("project") or "")
                    workdir = workdir or str(meta.get("workdir") or "")
                    worktree_path = worktree_path or str(meta.get("worktree_path") or "")
        backend = getattr(self, "backend", None)
        if backend is not None:
            if not project:
                try:
                    project = str(backend.get_session_project(source_sid) or "")
                except Exception:
                    project = ""
            if not workdir:
                try:
                    workdir = str(backend.get_session_workdir(source_sid) or "")
                except Exception:
                    workdir = ""
        return {
            "project": project or "默认项目",
            "workdir": workdir,
            "worktree_path": worktree_path,
        }

    def _handle_background_handoff(self, payload: dict) -> None:
        """后台会话触发交接：新建会话在后台继续，不改变当前查看的会话。"""
        source = str(payload.get("expected_session_id") or "")
        content = str(payload.get("content") or "")
        text = str(payload.get("text") or "")
        backend = getattr(self, "backend", None)
        if not (source and content and text and backend is not None):
            return
        if not self._session_in_window(source):
            return
        src_session = None
        try:
            src_session = backend.session_by_id(source)
        except Exception:
            src_session = None
        team_ctx = {}
        try:
            team_ctx = self._handoff_team_context_for_session(source)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[ActionQueue] 后台交接团队上下文捕获失败: {exc}")
            team_ctx = {}
        loc = self._handoff_source_location(source, src_session)
        creator = getattr(backend, "create_detached_session", None)
        if not callable(creator):
            logger.warning("[ActionQueue] 后台交接缺少 create_detached_session，无法在后台新建会话")
            return
        try:
            session = creator()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 后台交接创建会话失败: {exc}")
            return
        if session is None:
            return
        target = str(getattr(session, "session_id", "") or "")
        if not target:
            return
        # 继承源会话的项目 / 工作目录 / 工作树 / 模型选择。
        try:
            session.originating_project = loc["project"]
            meta = session.metadata if isinstance(session.metadata, dict) else {}
            meta["project"] = loc["project"]
            if loc["workdir"]:
                meta["workdir"] = loc["workdir"]
            if loc["worktree_path"]:
                meta["worktree_path"] = loc["worktree_path"]
            src_meta = getattr(src_session, "metadata", None) if src_session is not None else None
            src_model = src_meta.get("model") if isinstance(src_meta, dict) else None
            from ...dependencies import agent_runtimes

            agent_runtimes.inherit(meta, agent_runtimes.session_choice(src_meta))
            if isinstance(src_model, dict) and src_model.get("model_name"):
                meta["model"] = dict(src_model)
            session.metadata = meta
            if not (isinstance(meta.get("model"), dict) and meta["model"].get("model_name")):
                self._store_window_model_for_session(session)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[ActionQueue] 后台交接继承源会话上下文失败: {exc}")
        title = " ".join(str(payload.get("title") or "").split())
        if title:
            try:
                session.set_topic_summary(title)
            except Exception:
                pass
        team_attached = False
        if team_ctx:
            try:
                team_attached = self._attach_handoff_team_identity(session, team_ctx, persist=False)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[TeamHandoff] 后台交接续接团队成员身份失败: {exc}")
                team_attached = False
        # 先建好会话 runner：SessionStart 上下文按 session_id 解析项目/工作目录，
        # 需要从 runner.session 读到刚继承的 metadata。
        try:
            backend.ensure_session_runner(target, session)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 后台交接创建会话引擎失败: {exc}")
        try:
            backend.trigger_session_start_hook(
                session,
                handoff={"source_session_id": source, "content": content},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 后台交接 SessionStart hook 失败: {exc}")
        try:
            if self.history_manager is not None and not getattr(session, "is_temp", False):
                self.history_manager.save_session(
                    list(getattr(session, "messages", None) or []),
                    title=str(getattr(session, "topic_summary", "") or getattr(session, "name", "") or ""),
                    session_id=target,
                    project=loc["project"],
                    worktree_path=loc["worktree_path"],
                    metadata=self._persistable_session_metadata(session),
                    allow_empty=True,
                    **self._team_kwargs_for_session(session),
                )
                self._notify_history_data_changed(broadcast=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 后台交接目标会话落库失败: {exc}")
        try:
            sent = backend.send_to_session(
                target,
                text,
                session=session,
                _ephemeral=False,
                _hook_event="SessionSend",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 后台交接继续指令发送失败: {exc}")
            sent = None
        if not sent:
            logger.warning(f"[ActionQueue] 后台交接继续指令未派发 target={target[:8]}")
        if team_attached:
            try:
                self._sync_active_windows_to_team_manager()
                self._rearm_team_watcher()
                host = TabManagerWindow.get_instance()
                if host is not None:
                    host._sync_team_tray()
            except Exception:  # noqa: BLE001
                pass

    def _handle_action_new(self, payload: dict):
        """动作队列的新建会话：worker 必须先真正停下

        没停住就切会话，旧 worker 会继续把内容写进新会话（工具卡片、流式文本
        全出在新会话里）。这里抛异常中止整条队列，宁可本轮不交接。

        统一会话下源会话可能不在前台（插件定向 new / 旧式 new+send 三连）：
        不得按「不匹配当前会话」丢弃 new——否则只剩 send，继续指令按源会话
        定向派发回后台原会话，原会话循环续跑、新会话永不出现；也不得停当前
        前台会话的流。先切回源会话恢复其项目/工作树/模型，再新建会话继承。
        真正的 handoff 动作在 _handle_action_handoff 已分流，后台触发不抢视图。
        """
        expected = str((payload or {}).get("expected_session_id") or "")
        if expected and not self._action_session_matches(payload):
            if not self._session_in_window(expected):
                return
            self._switch_to_session_by_id(expected)
            if not self._action_session_matches(payload):
                raise RuntimeError("交接源会话绑定失败")
        if not expected:
            source = self.session_manager.get_current_session() if self.session_manager else None
            expected = str(getattr(source, "session_id", "") or self._current_session_id or "")
        if self._worker_actually_busy():
            # 收尾阶段 engine 标志可能滞后于 worker 真实退出：先同步停一次再复核。
            # 漏了这一步会误判「worker 未停止」直接中止队列 → 交接静默不换会话。
            self._stop_stream_for_actions()
        if self._worker_actually_busy():
            raise RuntimeError("worker 未停止，放弃切换会话")
        # 交接前捕获源会话团队身份：新建会清窗口投影，团队成员交接须在
        # 新会话上续接同一团队/角色（否则成员被弹出当前团队）
        _handoff_team_ctx = {}
        try:
            _handoff_team_ctx = self._handoff_team_context_for_session(
                expected or str(getattr(self, "_current_session_id", "") or "")
            )
        except Exception as exc:  # noqa: BLE001 - 捕获失败退回普通新建
            logger.debug(f"[ActionQueue] 交接团队上下文捕获失败: {exc}")
            _handoff_team_ctx = {}
        # 交接（handoff）：就地新建并继承当前工作树、保留待发消息队列
        # （上下文交接 = 同一任务延续，不能回主树/清用户排队消息）
        self._create_new_session(
            close_history=True,
            force_in_place=True,
            keep_worktree=True,
            handoff={"source_session_id": expected, "content": payload["content"]} if payload.get("content") else None,
        )
        new_sid = str(getattr(self, "_current_session_id", "") or "")
        if expected and new_sid and expected != new_sid:
            for entry in self.__dict__.get("_pending_message_queue", []):
                if entry.get("session_id") == expected:
                    entry["session_id"] = new_sid
            self._refresh_queue_card()
            if not payload.get("content"):
                # 旧插件的 new + send 仅重定向已经入队的第一条继续指令。
                from ...dependencies import action_queue

                action_queue.get_action_queue().rebase_expected_session(self._window_id, expected, new_sid)
        self._apply_new_session_title(str((payload or {}).get("title") or ""))
        if _handoff_team_ctx and new_sid and new_sid != _handoff_team_ctx.get("source_sid", ""):
            try:
                self._reattach_handoff_team_member(_handoff_team_ctx)
            except Exception as exc:  # noqa: BLE001 - 续接失败记日志，不拦交接
                logger.warning(f"[ActionQueue] 交接续接团队成员身份失败: {exc}")

        return new_sid if new_sid != expected else None

    def _handoff_team_context_for_session(self, session_id: str) -> Dict[str, Any]:
        """捕获源会话的团队身份（交接新建前调用）；非团队成员返回 {}。"""
        sid = str(session_id or "")
        if not sid:
            return {}
        run_id = team_agent = team_label = model_profile = ""
        model_selection = None
        try:
            from ...dependencies import tools_team_members

            session = None
            backend = getattr(self, "backend", None)
            if backend is not None:
                lookup = getattr(backend, "session_by_id", None)
                if callable(lookup):
                    try:
                        session = lookup(sid)
                    except Exception:
                        session = None
            if session is None and self.session_manager is not None:
                cur = self.session_manager.get_current_session()
                if cur is not None and str(getattr(cur, "session_id", "") or "") == sid:
                    session = cur
            if session is not None:
                meta = tools_team_members.session_team_meta(session)
                if meta:
                    run_id = str(meta.get("run_id") or "")
                    team_agent = str(meta.get("agent") or "")
                    team_label = str(meta.get("name") or "")
                md = getattr(session, "metadata", None)
                if isinstance(md, dict):
                    model_profile = str(md.get("team_model_profile") or "")
                    sel = md.get("model")
                    if isinstance(sel, dict) and sel.get("model_name"):
                        model_selection = dict(sel)
        except Exception:  # noqa: BLE001 - 读取失败退回窗口投影
            pass
        if not (run_id and team_agent) and str(getattr(self, "_current_session_id", "") or "") == sid:
            run_id = str(getattr(self, "_team_run_id", "") or "")
            team_agent = str(getattr(self, "_team_agent_name", "") or "")
            team_label = str(getattr(self, "_team_name", "") or "")
        if not (run_id and team_agent):
            return {}
        was_leader = False
        try:
            tm = self._get_team_manager()
            if not team_label:
                team_label = str(tm.get_team_label_by_run(run_id) or "")
            was_leader = bool(tm.get_leader_window_id(run_id=run_id) == sid)
            if not model_profile:
                for m in tm.get_members(run_id=run_id) or []:
                    if str(m.get("window_id") or "") == sid:
                        model_profile = str(m.get("model_profile") or "")
                        break
        except Exception:  # noqa: BLE001 - 成员表不可用时仍可续接基本身份
            was_leader = False
        return {
            "source_sid": sid,
            "run_id": run_id,
            "agent_name": team_agent,
            "team_label": team_label,
            "model_profile": model_profile,
            "model_selection": model_selection,
            "was_leader": was_leader,
        }

    def _attach_handoff_team_identity(
        self, session, ctx: Dict[str, Any], *, sid: str = "", persist: bool = True
    ) -> bool:
        """把交接目标会话接入源会话的团队（同 run/同角色，旧会话离队）。不触碰窗口 UI。"""
        old_sid = str((ctx or {}).get("source_sid") or "")
        run_id = str((ctx or {}).get("run_id") or "")
        agent_name = str((ctx or {}).get("agent_name") or "")
        team_label = str((ctx or {}).get("team_label") or "")
        model_profile = str((ctx or {}).get("model_profile") or "")
        target_sid = str(sid or getattr(session, "session_id", "") or "")
        if not (target_sid and run_id and agent_name) or target_sid == old_sid:
            return False
        from ...dependencies import tools_team_members

        if session is not None:
            try:
                tools_team_members.set_session_team_meta(session, run_id=run_id, name=team_label, agent=agent_name)
                md = getattr(session, "metadata", None)
                if not isinstance(md, dict):
                    md = {}
                    session.metadata = md
                sel = (ctx or {}).get("model_selection")
                if isinstance(sel, dict) and sel.get("model_name"):
                    md["model"] = dict(sel)
                if model_profile:
                    md["team_model_profile"] = model_profile
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[TeamHandoff] 写入新成员会话团队 metadata 失败: {exc}")
        tm = self._get_team_manager()
        try:
            tm.join_team(
                window_id=target_sid,
                agent_name=agent_name,
                run_id=run_id,
                team_label=team_label,
                model_profile=model_profile,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[TeamHandoff] 新成员会话入队失败: {exc}")
            return False
        try:
            if old_sid and tm.is_team_member(old_sid):
                # 旧会话只离队（保留 DB/历史里的 team_run_id，仍可在历史团队组回看）
                tm.leave_team(old_sid)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[TeamHandoff] 旧成员会话离队失败: {exc}")
        if (ctx or {}).get("was_leader"):
            try:
                tm.set_leader_window_id(target_sid)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[TeamHandoff] 新成员接管 leader 失败: {exc}")
        if persist and session is not None:
            try:
                self._persist_session_team_meta(session, run_id=run_id, team_name=team_label, agent_name=agent_name)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[TeamHandoff] 新成员会话团队字段落库失败: {exc}")
        return True

    def _reattach_handoff_team_member(self, ctx: Dict[str, Any]) -> bool:
        """把交接新建出的当前会话接入源会话的团队（同 run/同角色，旧会话离队）。"""
        run_id = str((ctx or {}).get("run_id") or "")
        agent_name = str((ctx or {}).get("agent_name") or "")
        team_label = str((ctx or {}).get("team_label") or "")
        sid = str(getattr(self, "_current_session_id", "") or "")
        session = self.session_manager.get_current_session() if self.session_manager else None
        if not self._attach_handoff_team_identity(session, ctx, sid=sid):
            return False
        self._team_run_id = run_id
        self._team_name = team_label
        self._team_agent_name = agent_name
        try:
            _ctrl = self.__dict__.get("_tool_permission_controller")
            if _ctrl is not None and _ctrl.get_active_agent_name() != agent_name:
                self._apply_agent_command_permissions(agent_name)
        except Exception:  # noqa: BLE001
            logger.exception("[TeamHandoff] 应用成员工具权限失败")
        try:
            if self.__dict__.get("_current_agent", "") != agent_name:
                self._on_agent_changed(agent_name, defer=False)
        except Exception:  # noqa: BLE001
            logger.exception("[TeamHandoff] 切换成员引擎角色失败")
        try:
            self._refresh_team_ui(agent_name)
        except Exception:  # noqa: BLE001
            pass
        try:
            host = TabManagerWindow.get_instance()
            if host is not None and host.get_current_window() is self:
                host._sync_team_tray()
                refresh = getattr(host, "refresh_capsule_for_window", None)
                if callable(refresh):
                    refresh(self)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._sync_active_windows_to_team_manager()
            self._rearm_team_watcher()
        except Exception:  # noqa: BLE001
            pass
        try:
            # 新会话创建时还不是成员，团队 SessionStart 上下文未注入：补触发
            if getattr(self, "backend", None) is not None:
                self._ensure_team_session_start_hooks()
        except Exception:  # noqa: BLE001
            logger.exception("[TeamHandoff] 补触发团队 SessionStart hook 失败")
        return True

    def _apply_new_session_title(self, title: str):
        """保存 session.new 调用者传入的显式标题。"""
        clean = " ".join(str(title or "").split())
        if not clean or getattr(self, "_is_destroyed", False):
            return
        session = self.session_manager.get_current_session() if self.session_manager else None
        if session is None or getattr(session, "user_edited_title", False):
            return
        session.set_topic_summary(clean)
        _edit_session(self, session, "rename", title=clean)
        self.title_edit.setText(clean)
        self._sync_dialog_title()

    def _do_post_stream_cleanup(self):
        """流式完成后延迟执行的清理和同步操作（不阻塞 UI 渲染流程）"""
        if getattr(self, "_is_destroyed", False):
            return

        # 🛡️ 会话切换哨兵：流式回调链最末端的兜底。若 stop_streaming 后 worker
        # 仍投递了 _on_messages_updated 但被丢弃，但 _on_stream_finished 仍可能
        # 触发 _do_post_stream_cleanup 把"当前"会话（其实是新会话）保存到新项目。
        # 哨兵在 _on_send_clicked 发起新 AI 请求时清零。
        if getattr(self, "_session_switched", False):
            logger.warning("[PostStreamCleanup] 检测到会话切换哨兵，跳过本次保存防止重复落盘")
            return

        if self.history_manager:
            self._save_current_session_to_history()
            if getattr(self.history_manager, "writes_message_log", False) is not True:
                self.history_manager.flush_async()
            # 流式完成后同步 batch 结构，确保 _message_batch 包含完整的 assistant batch
            self._sync_batch_structures()
            # 切换订阅期间可能错过 user_added，此时以最终消息补齐。
            self._bind_resumed_question()
            # 修复：同步可见范围，避免回收机制误删当前轮次的卡片            # 🔧 T5：同时推进 start（否则回收范围为空）+ 登记新卡片（否则永不可回收）
            self._advance_visible_batch_window()
            self._register_new_cards_into_batches()

        # 仅旧版未绑定会话的引擎没有 session_run_finished 信号。
        if not getattr(self.backend, "selected_session_id", ""):
            self._notify_completed_session(self.session_manager.get_current_session())

        # 对话完成后更新缓存统计显示
        self._refresh_cache_stats()

        self._update_node_preview()

        # 对话完成后刷新余额显示
        self._refresh_balance()

    def _refresh_balance(self):
        """刷新余额显示（对话完成后调用）— 用量聚合 T6：委托 UsageService 单例"""
        logger.debug(f"[Balance] _refresh_balance called, config_id={getattr(self, '_current_provider_name', 'None')}")
        balance_display = getattr(self, "balance_display", None)
        if balance_display:
            # _current_provider_name 是 config_id；要先取出真实的 provider_name
            # 才能匹配余额查询白名单。
            config_id = getattr(self, "_current_provider_name", "")
            config = self._valid_configs.get(config_id, {})
            provider_name = config.get("provider_name", "")
            logger.debug(f"[Balance] provider_name={provider_name}")
            if provider_name in ("DeepSeek", "SiliconFlow (硅基流动)"):
                api_key = config.get("API_KEY", "")
                logger.debug(f"[Balance] api_key exists: {bool(api_key)}")
                if api_key:
                    balance_display.set_provider(provider_name, config_id)
                    # 委托全局单例：缓存命中直接广播，未命中单例后台抓取
                    from ...dependencies import base_usage

                    base_usage().request_balance(provider_name, config_id, config)
                    return
            # 如果不支持余额查询，隐藏
            balance_display.setVisible(False)

    def _toggle_send_stop(self, is_sending: bool):
        if is_sending:
            self.input_area.toggle_send_button(False)
        else:
            self.input_area.toggle_send_button(True)

    def _on_stop_clicked(self, *, finalize_in_background=True):
        if getattr(self, "_is_destroyed", False):
            return
        # 🛡️ 取消正在进行的标题生成任务，防止停止后仍继续重试

        # 缺陷 3：停止时收起残留的待输入浮动卡（审批/提问等待中被取消，
        # 否则卡继续显示、输入区继续隐藏，界面卡在失效请求上）
        self._dismiss_pending_overlay_cards()

        if not (self._is_streaming or self._worker_actually_busy() or self._deferred_send_pending):
            return
        self._studio_interruption("已停止，草稿已保留。")
        self.__dict__.pop("_navigation_after_send", None)
        _settle_waiting_followups(self, self._reply_token, False)
        self._reply_token = object()

        # 🛡️ 记录手动停止时刻（F1 P1-3）：停止后 1s 冷却期内不自动拉起 pending 邮件
        self.__dict__.setdefault("_team_stop_times", {})[_mw_team_member_id(self)] = time.monotonic()

        # 🛡️ 停止即放弃本轮后续动作：插件登记的队列（停流/新建/发消息）若留着，
        # 下次 drain 会让「已停止」的会话又自己跑起来，与用户意图相反。
        # [统一会话] 只清当前会话的动作：后台会话已登记的动作归它自己，不得误清
        try:
            from ...dependencies import action_queue

            queue = action_queue.get_action_queue()
            clearer = getattr(queue, "clear_for_session", None)
            if callable(clearer):
                clearer(
                    str(getattr(self, "_window_id", "") or ""),
                    str(getattr(self, "_current_session_id", "") or ""),
                )
            else:
                queue.clear(str(getattr(self, "_window_id", "") or ""))
        except Exception:
            pass

        # 旁听时，只有用户明确按停止才向持有请求的后台执行器发出停止。终态由订阅收尾。
        stop_background = getattr(self.backend, "stop_background_view", None)
        if callable(stop_background) and stop_background(self._current_session_id) is True:
            return

        # ===== 第一阶段：非阻塞取消 + 立即更新 UI =====
        # 先取消 worker（仅设置标志 + 断开信号，不阻塞）
        if self.backend.engine_state:
            self.backend.cancel_streaming()

        # 🛡️ 立即回收 hook 队列里的未消费插话：worker 卡在工具执行时 cancel 只在
        # 检查点生效，主循环退出不经过 _cancel_with_stop_hook 的队列排空；残留条目
        # 会被下一个 worker 当新插话消费（2026-10-29 已撤回消息复活 + 双卡片）。
        # 回收进 stash 后由 _on_finalize_complete 统一回填输入框并删幽灵卡。
        try:
            backend = self._safe_instance_attr(self, "backend")
            if backend is not None:
                backend.reclaim_pending_interjects(str(getattr(self, "_current_session_id", "") or ""))
        except Exception as e:
            logger.warning(f"[Interject] 停止链路回收插话失败: {e}")

        self._is_streaming = False
        self._deferred_send_pending = 0
        self._publish_request_activity("stopped", "已停止回复")
        self._set_ai_state("idle")

        self._toggle_send_stop(False)
        if self._current_assistant_card and not memory_governor._is_sip_deleted(self._current_assistant_card):
            # 强制停止计时器（不依赖 set_meta_info）
            self._current_assistant_card._elapsed_timer.stop()
            self._current_assistant_card._elapsed_start_time = None
            # 设置并暂存最终耗时（_on_finalize_complete 可能收不到消息，需独立持久化）
            if self._response_start_time is not None:
                self._stop_elapsed = time.time() - self._response_start_time
                self._current_assistant_card.set_meta_info(elapsed=self._stop_elapsed)
            else:
                self._stop_elapsed = None
            # 停止后的排版会跨过一屏边界。预备好高度提交器，最终测高时再按当时的阅读位置提交。
            self._ensure_height_batch()
            # finish_streaming 同时负责停动画，避免提前切换两次页脚状态。
            # 🐛 打断路径必须强制归位：worker 已取消，活跃工具结果永不到达，
            # keep_dock 的兑底归位永不触发 → 工具区永久停在流式限高态。
            self._current_assistant_card.finish_streaming(force_dock_off=True)

        # 手动停止没有像 _on_stream_finished 那样的显式消化置底：若停止前视口在
        # 最新卡片尾部附近（如离底几十~几百 px，超出 24px 容差），后续工具折叠与
        # 终渲染分拍收缩会让最后一段回复被挤到视口下方，且残留的收缩保位垫高会
        # 在最后卡片下方垫出大片空白。这里按跟底/近底语义显式收敛，深翻历史不打扰。
        self._settle_bottom_after_manual_stop()

        # 优先显示中止提示，让用户立即感知到操作已生效
        _bottom_notice(
            self, InfoBar.warning, title="已中止", content="", orient=Qt.Horizontal, isClosable=True, duration=2000
        )
        # ⚠️ 立即更新时间线节点（即使后台 finalize 还未完成）
        self._update_node_preview()
        self._refresh_cache_stats()

        # 团队服务重载或断开时，普通会话仍须领取已取消的 worker 并保存中断消息。
        try:
            self._sync_team_mail_on_stop()
        except (OSError, LookupError, RuntimeError) as exc:
            logger.warning(f"[TeamMail] 停止时未能同步团队邮件: {exc}")

        if finalize_in_background:
            self._launch_background_finalize()

    def _settle_bottom_after_manual_stop(self):
        """手动终止后的底部置底收敛（不影响深翻历史阅读的用户）。

        - 原本处于底部跟随态，或在最新回复尾部附近（距真实内容底不超过一屏，
          且非刚用滚轮向上翻页的离开锁定）：释放尾部收缩保位垫高、清掉
          会把视口拉回旧位的阅读锚点，启用 sticky 置底追平工具折叠与
          延迟终渲染（含 700ms 终渲染高度自检）带来的多拍高度变化。
          sticky 窗口内用户一旦向上滚或点其它位置，现有 _should_follow_bottom
          守卫会立即终止程序置底，不跟用户争位置。
        - 用户明确向上翻阅历史（距底超过一屏或主动上滚锁定）且原本就不在
          跟底态：保持其阅读位置，不抢视口。
        """
        if getattr(self, "_is_destroyed", False):
            return
        try:
            area = self.chat_scroll_area
        except AttributeError, RuntimeError:
            return
        if area is None:
            return
        try:
            bar = area.verticalScrollBar()
            viewport_h = int(area.viewport().height())
            landed_val = self._landed_bottom_value()
            value = int(bar.value())
            wheel_up = bool(self.__dict__.get("_history_wheel_up"))
            # 容器若带有收缩保位 minimumHeight 垫高，landed/bar.maximum 会被撑高，
            # 使正看着卡片尾部的视口量出「假的超大离底距」。自然内容底则不含这份垫高，
            # 用它同时评估一次「真实内容底」的离底距离，更准确反映用户视野位置。
            container = area.widget()
            natural_h = int(container.sizeHint().height()) if container is not None else 0
            natural_max_value = max(bar.minimum(), natural_h - viewport_h)
            near_span = max(viewport_h, 240)
            # 下边界 = 目标底 value。value 越小离底越远（上方），越大越接近底。
            near_by_landed = (landed_val - value) <= near_span and (value - landed_val) <= 48
            near_by_natural = (natural_max_value - value) <= near_span and (value - natural_max_value) <= 48
            # 松开滑块后立即停止，按用户落点判断距离。只在本次输入窗口内、
            # 滚动值未再变化时采用旧距离，上滚、跳转和拖动仍由各自的守卫拦截。
            last_scroll = self.__dict__.pop("_stream_scroll_position", None)
            near_before_reflow = (
                last_scroll is not None
                and value == last_scroll[0]
                and 0 <= last_scroll[1] <= near_span
                and self._has_recent_user_scroll_input()
            )
            near_bottom = (near_by_landed or near_by_natural or near_before_reflow) and not wheel_up
        except AttributeError, RuntimeError:
            return
        if self._is_jump_scroll_locked() or self.__dict__.get("_thumb_dragging"):
            return
        following = bool(self._should_follow_bottom())
        if not following and not near_bottom:
            return

        # 需要停止前累计的阅读锚点随之失效，避免 _on_scroll_range_changed
        # 把 newly-landed 的贴底重新覆写回 _restore_reading_offset。
        if self.__dict__.get("_viewport_reading_anchor"):
            self._forget_reading_offset()
        self._history_wheel_up = False
        self._user_intentionally_away_from_bottom = False
        self._release_viewport_hold()
        self._scroll_max_cache = None
        # 覆盖 v2 立即收尾 (~0-100ms)、常规坞态 defer render (280ms) 与
        # finish_measure 自检 (700ms + 后续 WM/字体回流)，2.6s 足够收敛。
        self._scroll_to_bottom(sticky_ms=2600)

    def _launch_background_finalize(self):
        """主线程领取本轮已取消的 worker，后台等待并取回中断消息。"""
        reply_token = self._reply_token
        claimed = self._finalized_reply is reply_token
        closing = getattr(self, "_is_destroyed", False) and callable(
            getattr(type(self.backend), "persist_session", None)
        )
        if claimed and not closing:
            return
        engine_ref = self.backend.engine_state if self.backend else None
        if engine_ref is None:
            if not getattr(self, "_is_destroyed", False):
                self._update_node_preview()
            return

        self._finalized_reply = reply_token
        if closing:
            # 仅传本轮标识和停止时刻的元数据，断开后不再从窗口镜像读写会话。
            options = {}
            sid = self._current_session_id
            if (
                getattr(self.history_manager, "writes_message_log", False) is not True
                and not self._session_switched
                and (self._truncation_sentinel or {}).get("session_id") != sid
                and not getattr(self, "_pending_send_after_truncation", False)
            ):
                options = dict(
                    session_id=sid,
                    elapsed=self._stop_elapsed,
                    config_id=self._round_model_snapshot()[1],
                    turn_id=getattr(self._current_assistant_card, "_turn_id", None),
                )
            self.backend.finalize_stop(lambda _: None, closing=options, claimed=claimed)
            return
        import traceback

        def on_finalized(interrupted_messages):
            try:
                if getattr(self, "_is_destroyed", False):
                    if reply_token is not self._reply_token:
                        return
                    if getattr(self.history_manager, "writes_message_log", False) is True:
                        # 片段已经提交，销毁后禁止过期 worker 快照再写历史。
                        return
                    # 兼容直接持有会话的旧前端。桌面连接的关窗收尾由后端负责。
                    if interrupted_messages:
                        self._apply_interrupted_messages_to_session(interrupted_messages)
                    self._persist_stop_elapsed()
                    # 🛡️ 主线程 _auto_save_current_session 已清零脏标记，
                    # 后台链必须重新置脏，否则 _save_current_session_to_history
                    # 因 not _session_dirty 直接 return → partial/elapsed 丢失。
                    self._session_dirty = True
                    if self.history_manager:
                        self._save_current_session_to_history()
                        self.history_manager.flush()
                else:
                    # 停止按钮路径：跨线程信号回主线程（daemon 线程无事件循环）
                    self._interrupt_complete.emit(interrupted_messages, reply_token)
            except Exception as e:
                logger.error(f"[ChatWindow] _launch_background_finalize 应用/保存失败: {e}\n{traceback.format_exc()}")

        self.backend.finalize_stop(on_finalized)

    def _persist_stop_elapsed(self):
        """将手动停止时暂存的耗时写入 session.messages（不保存，不 flush）。

        写入本轮的 elapsed 和缺失的 config_id，不触发 save/flush。
        由调用者统一 save+flush，避免多次保存同一会话。
        """
        if self._stop_elapsed is None:
            return
        session = self.session_manager.get_current_session()
        if not session or not session.messages:
            return
        # 🛡️ 卡片快照优先（本轮真实配置），防流式期间切换模型导致归属错乱
        _round_model, _round_cfg = self._round_model_snapshot()
        replies = self._reply_messages(session.messages)
        target = replies[0] if replies else self._latest_reply_message(session.messages, self._current_assistant_card)
        for msg in replies:
            if "elapsed" not in msg:
                msg["elapsed"] = round(self._stop_elapsed, 1)
            if not msg.get("config_id") and _round_cfg:
                msg["config_id"] = _round_cfg
        if target is not None:
            # 最新一条总是覆盖为停止时刻的最终耗时（中间值可能早于停止时刻）
            target["elapsed"] = round(self._stop_elapsed, 1)
            if not target.get("config_id") and _round_cfg:
                target["config_id"] = _round_cfg

    def _apply_interrupted_messages_to_session(self, interrupted_messages: List[Dict[str, Any]]) -> bool:
        """将 worker 中断时的快照应用到当前 session（同步）。

        这是强制停止后保证 partial 消息不丢失的核心路径。
        与 _on_messages_updated 的差异：
        1. 不读取/刷新 UI 控件（ring/卡片）—— 可以在 widget 已销毁的 closeEvent 中调用。
        2. 不写入 elapsed 字段（避免重复覆盖 _on_stop_clicked 第一阶段写入的值）。
        3. 不重置 _history_preview_messages / 不触发 GC 等额外副作用。
        4. 仍尊重 truncation_sentinel：若用户/系统在 finalize 期间发生截断，
           则丢弃 worker 的过期快照，避免覆盖新状态。

        Args:
            interrupted_messages: 运行时.get_interrupted_messages() 返回的快照。

        Returns:
            True = 已应用到 session；False = 未应用（原因通常是：session 不存在、
            sentinel 命中、或 interrupted_messages 为空）。
        """
        if not interrupted_messages:
            return False
        session = self.session_manager.get_current_session()
        if not session:
            return False

        sentinel = self._truncation_sentinel
        if sentinel and sentinel.get("session_id") == session.session_id:
            from loguru import logger

            logger.warning(
                "[ApplyInterrupted] 检测到截断哨兵，跳过 worker 快照以保护会话状态："
                f"worker_len={len(interrupted_messages)}, current_len={len(session.messages)}, "
                f"session_id={session.session_id[:8]}"
            )
            return False

        # 直接写入 session，不走 _on_messages_updated（避免触发 ring/卡片刷新副作用）。
        # worker 只持有启动时副本，合并快照期间已经预写入的用户/内部消息，
        # 防止停止收尾把插话或可靠投递覆盖掉。
        merged_messages = self._merge_worker_messages(interrupted_messages, session.messages)
        # preserve_compaction=False：worker 送回的是未压缩消息，保留旧缓存会导致 state 不一致
        session.set_messages(merged_messages, preserve_compaction=False)
        _edit_session(self, session, "replace_messages", messages=merged_messages)
        return True

    def _on_finalize_complete(self, interrupted_messages: List[Dict[str, Any]], reply_token=None):
        """主线程回调：处理 finalize_stop 异步完成后的消息保存

        由 _interrupt_complete 信号触发。
        """
        if getattr(self, "_is_destroyed", False):
            return

        if reply_token is not None and reply_token is not self._reply_token:
            return

        # 🛡️ 会话切换哨兵：用户在 AI 流式期间切换了项目或新建了会话，
        # finalize_stop 此时才到达，apply_interrupted_messages 会把旧消息写到新会话，
        # save 会落到新项目。直接丢弃整条回调（closeEvent 路径已处理数据持久化）。
        if getattr(self, "_session_switched", False):
            logger.warning(
                f"[FinalizeStop] 检测到会话切换哨兵，丢弃 finalize 回调："
                f"interrupted_count={len(interrupted_messages) if interrupted_messages else 0}"
            )
            return

        current_session = self.session_manager.get_current_session()
        sentinel = self._truncation_sentinel

        # 截断命中：用户在 finalize 期间发生了删除/截断。
        # Worker 送回的快照可能污染已截断的正确状态，必须丢弃。
        # 🛡️ 关键修复：不清空哨兵！让其继续守卫，防止旧 worker 的
        # _on_messages_updated 回调晚到并覆盖已截断的 session。
        # 哨兵将由 _on_messages_updated 识别出新 worker 时清空，
        # 或由下一个 _on_send_clicked 清零。
        if sentinel and current_session and sentinel.get("session_id") == current_session.session_id:
            logger.warning(
                "[FinalizeStop] 检测到截断哨兵，丢弃覆盖以保护会话状态："
                f"worker_len={len(interrupted_messages) if interrupted_messages else 0}, "
                f"current_len={len(current_session.messages)}, "
                f"session_id={current_session.session_id[:8]}"
            )
            self._persist_stop_elapsed()  # 只写 elapsed，不 save
            return

        # 未命中截断：安全清空哨兵，允许后续逻辑正常执行
        self._truncation_sentinel = None

        # 🛡️ 截断后发送标志：用户撤销消息后快速发送了新消息，
        # 旧 worker 的 finalize 回调是过期数据，必须丢弃。
        # 哨兵已在上面被安全清空（未命中截断），或由先到的
        # _on_messages_updated 在识别出新 worker 时已清除。
        #
        # 守护场景：_on_messages_updated 中 sentinel 被其他旧 worker 消耗
        # （非本 finalize 对应的 worker）但 _pending_send_after_truncation 仍为 True，
        # 此时需丢弃本 finalize 的过期数据。
        if self._pending_send_after_truncation:
            self._pending_send_after_truncation = False
            self._pending_send_user_text = None
            if current_session and current_session.messages:
                logger.warning(
                    "[FinalizeStop] 检测到截断后发送标志，丢弃旧 worker 的 finalize 回调："
                    f"worker_len={len(interrupted_messages) if interrupted_messages else 0}, "
                    f"current_len={len(current_session.messages)}"
                )
                self._persist_stop_elapsed()  # 只写 elapsed，不 save
            if self.history_manager:
                self._save_current_session_to_history()
                # [I1] flush→flush_async：主线程同步 flush = serialize+zstd+SQL 写盘
                # （大会话 700ms+，_wait_inflight_saves 最多等 5s），是停止路径
                # 卡顿主因。后台线程非 daemon，退出时解释器 join 保数据安全
                # （同 flush_async docstring 的最后一窗语义）。
                self.history_manager.flush_async()
            return

        if interrupted_messages:
            self._apply_interrupted_messages_to_session(interrupted_messages)
            # 🛡️ 中断消息已应用到 session，标记脏以便后续 save 不跳过。
            self._session_dirty = True
            # _apply_interrupted_messages_to_session 不写入 elapsed
            self._persist_stop_elapsed()  # 只写 elapsed，不 save
        else:
            # interrupted_messages 为空（如：closeEvent 路径已同步获取、
            # 或 daemon finalize 过程中并发被另一线程释放）。
            # 这种情况下，worker 已 emit 的 finished_with_messages 在主线程事件队列中，
            # _on_messages_updated 已经被 dispatch 处理并把 partial 写入 session.messages，
            # 但 _on_messages_updated 不触发 _save_current_session_to_history。
            # 所以这里补一次持久化，避免 partial 丢失。
            if current_session and current_session.messages:
                self._persist_stop_elapsed()  # 只写 elapsed，不 save

        # 🔧 统一一次 save+flush：不拆分到 _persist_stop_elapsed 内部 + 外部各一次。
        # 修复前：_persist_stop_elapsed 内部 save，外面又 save → 同 pending_id 跳 3 次。
        if self.history_manager:
            self._save_current_session_to_history()
            # [I1] flush→flush_async：主线程不再同步等待写盘（大会话 700ms+
            # 卡停止回调一拍）；非 daemon 后台写盘，数据安全语义不变。
            self.history_manager.flush_async()

        # 清理计时相关状态
        self._response_start_time = None
        self._stop_elapsed = None

        self._update_node_preview()
        self._refresh_cache_stats()

        self._restore_recovered_interjects()

    def _restore_recovered_interjects(self) -> None:
        """停止完成或切回时，仅把当前会话未消费的插话和附件交还输入框。"""
        hint = getattr(_mw_attr(self, "backend"), "activation_hint", None)
        if callable(hint) and hint("recovered") is False:
            return
        try:
            recovered = self.backend.take_recovered_interjects(self._current_session_id) if self.backend else []
        except Exception:
            recovered = []
        # 🛡️ 过滤用户已手动撤回的插话（撤回兜底已回填过，防迟到 stash 二次回填）
        recovered = self._filter_withdrawn_interjects(recovered)
        for item in recovered:
            text = str(item.get("_interject_text", "") or "")
            if not text and not item.get("_interject_image_paths"):
                continue
            # 🛡️ 插话被回收 = 消息从未落库：删除 _interject_entry 创建的幽灵卡片，
            # 否则该卡片撤回/删除时因 session 无对应消息而静默失败
            # （[UNDO] Cannot determine valid round_index for card）。
            self._remove_interject_ghost_card(text, turn_id=item.get("_turn_id"))
            self._restore_interjection_draft(item)
