"""同步流式响应、恢复活动、提问与审批。"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from typing import Any, Dict, List

from loguru import logger
from PyQt5.QtCore import QTimer

from ...dependencies import base_tokens, engine_messages, event_bus
from ...qt.info_bar import InfoBar, InfoBarPosition
from ...session_client import SessionClient, display_state
from ...utils import memory_governor
from ..message_card import MessageCard
from ..tab_manager_window import TabManagerWindow, _waiting_for_submit
from ..ui_helpers import show_html_preview
from .session_support import _bottom_notice, _mw_attr
from .team_state import _mw_team_member_id
from .window_host import ConversationHost

# 参与「首条真实用户消息」判定的 _hook_event 白名单。
# 这两类是系统代用户发出的真实需求，其余 hook 注入（SessionStart / vision_inject
# / SubAgentFinished 等）是上下文补充，不算用户发言。
_TITLE_TRIGGER_HOOK_EVENTS = frozenset({"TeamMail", "SessionSend"})

# 标题模型不可用时，用首条用户问题兜底做标题的截断长度。
# 15 字常把整句拦腰截断（「帮我设计这套数据库的表结构并给」），读不出任务；
# 仍受 session.title.commit 的 50 字上限约束。
_TITLE_FALLBACK_MAX_CHARS = 30


def _title_placeholder_for_message(message: Dict[str, Any]) -> str:
    """首条消息只有附件没有正文时的标题占位（图片 / 附件文件名）。

    ⚠️ 纯图片/纯附件首条消息没有 text 块，旧守卫会直接放弃且永不重试，
    标题永久停在「对话 MM-DD HH:MM」。返回空串表示确实无可用标题来源。
    """
    content = message.get("content")
    if isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") in ("image", "image_url", "image_ref") for block in content
    ):
        return "图片"
    if message.get("_image_attachments"):
        return "图片"
    attachments = message.get("_input_attachments") or []
    for path in attachments:
        name = os.path.splitext(os.path.basename(str(path or "")))[0].strip()
        if name:
            return name[:20]
    if attachments:
        return "附件"
    return ""


# ── 运行中会话驻留：切回时的流式卡差量补水（不整卡重建） ──


def _round_msg_equal(previous, next_msg) -> bool:
    """比较两条轮内消息（忽略时间戳等展示无关字段）。"""
    if not isinstance(previous, dict) or not isinstance(next_msg, dict):
        return False
    if previous is next_msg:
        return True
    keys = (set(previous) | set(next_msg)) - {"timestamp"}
    return all(previous.get(key) == next_msg.get(key) for key in keys)


def _round_msg_without_stream_text(message) -> dict:
    return {key: value for key, value in message.items() if key not in ("timestamp", "content", "reasoning_content")}


def _round_append_ops(messages):
    """把新出现的消息转成追加动作；不认识的形态返回 None（调用方整卡重建）。"""
    ops = []
    for message in messages:
        if not isinstance(message, dict):
            return None
        role = message.get("role")
        if role == "assistant":
            content = message.get("content") or ""
            reasoning = message.get("reasoning_content") or ""
            if isinstance(content, list):
                return None
            if not isinstance(content, str) or not isinstance(reasoning, str):
                return None
            if reasoning:
                ops.append(("reasoning_new", reasoning))
            if content:
                ops.append(("content_new", content))
        elif role == "tool":
            ops.append(("tool", message))
        else:
            return None
    return ops


def _round_delta_ops(prev_msgs, next_msgs):
    """计算从 prev 到 next 的追加式补丁；不能安全追加时返回 None。"""
    if not isinstance(prev_msgs, list) or not isinstance(next_msgs, list) or not prev_msgs:
        return None
    if len(next_msgs) < len(prev_msgs):
        return None
    for index in range(len(prev_msgs) - 1):
        if not _round_msg_equal(prev_msgs[index], next_msgs[index]):
            return None
    prev_last = prev_msgs[-1]
    next_same = next_msgs[len(prev_msgs) - 1]
    if not isinstance(prev_last, dict) or not isinstance(next_same, dict):
        return None
    appended = _round_append_ops(next_msgs[len(prev_msgs) :])
    if appended is None:
        return None
    if _round_msg_equal(prev_last, next_same):
        return appended
    if prev_last.get("role") != "assistant" or next_same.get("role") != "assistant":
        return None
    if _round_msg_without_stream_text(prev_last) != _round_msg_without_stream_text(next_same):
        return None
    prev_content, next_content = prev_last.get("content"), next_same.get("content")
    if isinstance(prev_content, list) or isinstance(next_content, list):
        return None
    if not isinstance(prev_content, (str, type(None))) or not isinstance(next_content, (str, type(None))):
        return None
    prev_reasoning = prev_last.get("reasoning_content") or ""
    next_reasoning = next_same.get("reasoning_content") or ""
    if not isinstance(prev_reasoning, str) or not isinstance(next_reasoning, str):
        return None
    prev_text = prev_content or ""
    next_text = next_content or ""
    if not next_text.startswith(prev_text) or not next_reasoning.startswith(prev_reasoning):
        return None
    ops = []
    reasoning_delta = next_reasoning[len(prev_reasoning) :]
    if reasoning_delta:
        ops.append(("reasoning", reasoning_delta, not prev_reasoning))
    text_delta = next_text[len(prev_text) :]
    if text_delta:
        ops.append(("content", text_delta))
    ops.extend(appended)
    return ops


def _card_round_snapshot_texts(card):
    """读取卡片当前已渲染的尾段正文/思考，用于确认差量基线一致。"""
    try:
        solidify = getattr(card, "_solidify_text_blocks", None)
        if callable(solidify):
            solidify()
        blocks = getattr(card, "_content_data", None)
        if not isinstance(blocks, list):
            return None
        text, reasoning = "", ""
        for block in blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                text = str(block.get("text") or "")
            elif kind == "reasoning":
                reasoning = str(block.get("content") or block.get("text") or "")
        return text, reasoning
    except Exception:  # noqa: BLE001 - 读取失败按基线不匹配处理
        return None


def _card_matches_round_snapshot(card, round_msgs) -> bool:
    """卡片已渲染的尾段是否等于快照里的当前 partial（防驻留期间漏帧）。"""
    if not isinstance(round_msgs, list) or not round_msgs:
        return False
    # 切走时 worker 可能领先于 Qt 事件队列。文本相同不代表工具行已经上屏。
    if isinstance(card, MessageCard):
        for message in round_msgs:
            cid = message.get("tool_call_id")
            if not cid:
                continue
            if message.get("role") == "tool_running" and card._find_tool_progress(cid) is None:
                return False
            if message.get("role") == "tool" and cid not in card._finished_streaming_ids:
                return False
    last = None
    for message in reversed(round_msgs):
        if isinstance(message, dict) and message.get("role") == "assistant":
            last = message
            break
    if last is None:
        return True
    expected_text = last.get("content") or ""
    expected_reasoning = last.get("reasoning_content") or ""
    if not isinstance(expected_text, str) or not isinstance(expected_reasoning, str):
        return False
    if not expected_text and not expected_reasoning:
        return True
    snapshot = _card_round_snapshot_texts(card)
    if snapshot is None:
        return False
    text, reasoning = snapshot
    if expected_text and text != expected_text:
        return False
    if expected_reasoning and reasoning != expected_reasoning:
        return False
    return True


def _apply_round_delta_to_card(card, prev_msgs, next_msgs) -> bool:
    """按差量把保留的流式卡补到最新 worker 状态；返回 False 由调用方整卡重建。"""
    ops = _round_delta_ops(prev_msgs, next_msgs)
    if ops is None:
        return False
    if not _card_matches_round_snapshot(card, prev_msgs):
        return False
    if not ops:
        return True
    appended_tools = []
    try:
        for op in ops:
            kind = op[0]
            if kind == "reasoning":
                _, text, new_block = op
                if new_block:
                    starter = getattr(card, "start_new_thinking_block", None)
                    if callable(starter):
                        starter()
                card.append_reasoning(text)
            elif kind == "reasoning_new":
                card.append_reasoning(op[1], defer_render=False, force_new_block=True)
            elif kind == "content":
                card.update_content(op[1])
            elif kind == "content_new":
                card.append_text(op[1], immediate_render=True)
            elif kind == "tool":
                message = op[1]
                card.append_tool_result(
                    tool_name=message.get("name", ""),
                    arguments=message.get("arguments", {}) or {},
                    result=message.get("content", ""),
                    success=bool(message.get("success", True)),
                    tool_call_id=message.get("tool_call_id", ""),
                    diff=message.get("diff"),
                    echarts=message.get("echarts"),
                )
                appended_tools.append(message)
        if appended_tools:
            try:
                from ..ui_helpers import _hydrate_inline_panels

                _hydrate_inline_panels(card, appended_tools)
            except Exception:  # noqa: BLE001 - 面板回填失败不拦补水
                pass
    except Exception:  # noqa: BLE001 - 补水失败由调用方整卡重建
        return False
    return True


class SessionEventsMixin(ConversationHost):
    def _enqueue_subagent_mail_delivery(self, session_id: str, payload: dict, *, live_inject: bool = False) -> bool:
        """处理一条已投递的子代理通知。

        返回 True 表示已即时上屏显示（或已被当前卡包含）。
        已入队的来信须等到 worker 确认其阅读位置。空闲时由新一轮的开始事件建卡。
        """
        from ..subagent_mail import append_mail_custom_block

        if getattr(self, "_is_destroyed", False) or not isinstance(payload, dict):
            return False
        session_id = str(session_id or "")
        cur_sid = str(getattr(self, "_current_session_id", "") or "")
        if not cur_sid:
            cur = self.session_manager.get_current_session() if self.session_manager else None
            cur_sid = str(getattr(cur, "session_id", "") or "")
        if not session_id or session_id != cur_sid:
            return False  # 后台会话不抢当前窗口界面，切过去时从 session.messages 正常投影

        delivery_id = str(payload.get("delivery_id") or payload.get("_delivery_id") or "").strip()
        team = payload.get("_hook_event") == "TeamMail"
        meta = (
            engine_messages.extract_team_quote_meta(payload)
            if team
            else payload.get("mail") or engine_messages.extract_subagent_quote_meta(payload)
        )
        if not meta:
            return False
        if payload.get("pending") or meta.get("starts_reply") or meta.get("reply_group"):
            # 收信事件先于 run_started，不要把新来信粘在上一张已结束的卡尾。
            return False
        target = None
        # 优先投递给当前正在流式接收本轮输出的那张助手卡（或最新助手卡）
        cand = getattr(self, "_current_assistant_card", None)
        if cand is not None and self._is_widget_alive(cand) and getattr(cand, "role", "") == "assistant":
            target = cand
        if target is None:
            from ..ui_helpers import find_last_assistant_card

            last = find_last_assistant_card(self.chat_layout)
            if last is not None and self._is_widget_alive(last):
                target = last
        if target is None:
            # 当前还没有助手卡（如空闲先收到提示，随后服务续轮创建回复卡）：等待下一轮再重建
            return False
        kind = "team_mail" if team else "subagent_mail"
        # 执行期的回执可能在同一帧到达。按现有正文节拍派发补丁，结束时仍同步收尾。
        viewer = getattr(target, "viewer", None)
        merge = not team and getattr(viewer, "_streaming", False) and getattr(viewer, "_render_v2", False)
        return bool(append_mail_custom_block(target, meta, delivery_id, kind=kind, immediate_end=not merge))

    def _bind_resumed_question(self, *, sync: bool = False) -> None:
        """接回后台续发的提问，保留已经开始显示的流式回复。"""
        reply = self.__dict__.get("_current_assistant_card")
        if not isinstance(reply, MessageCard):
            return
        idx = reply.__dict__.get("_pending_question_batch")
        if idx is None or not self._is_widget_alive(reply) or self.chat_layout.indexOf(reply) < 0:
            return
        if sync:
            self._sync_batch_structures()
        if idx >= len(self._message_batch):
            return
        batch = self._message_batch[idx]
        # 切回后第一个新增批次才确定边界。若新增的是回复，提问在切回前已写入。
        # 不能提前认领上一条未获回复的提问，尤其是两次输入文本相同的情况。
        if idx and batch and batch[0].get("role") in ("assistant", "tool"):
            idx -= 1
            batch = self._message_batch[idx]
        if not batch or batch[0].get("role") != "user" or batch[0].get("_interject_pending"):
            return
        if self._ensure_question_card(idx) is None:
            return
        del reply._pending_question_batch
        reply._turn_id = engine_messages.user_turn_id(batch[0])
        reply._round_index = reply._question_live_round = self._get_user_round_index_for_batch_index(idx)
        self._fix_new_card_message_index()
        self._advance_visible_batch_window()

    def _accept_runner_messages(self):
        # 执行端已经在 user_added 建立日志基线，在 messages_updated 提交版本化快照。
        # 本地展示事件不得再次保存，更不能用迟到的 UI 状态覆盖后台写入。
        if (
            callable(getattr(type(_mw_attr(self, "backend")), "persist_session", None))
            and getattr(self.history_manager, "writes_message_log", False) is True
        ):
            self._session_dirty = False
            self._update_node_preview()
        else:
            self._commit_message_change()

    def _on_user_added(self, session):
        if not getattr(self, "_is_destroyed", False) and self.session_manager.get_current_session() is session:
            SessionEventsMixin._accept_runner_messages(self)
            from ...capabilities.history_core import settle_pinned_draft

            if settle_pinned_draft(self, session):
                self._notify_history_data_changed()
            if isinstance(self.__dict__.get("_current_assistant_card"), MessageCard):
                self._bind_resumed_question(sync=True)
            if getattr(session, "is_temp", False):
                # 临时会话不落盘（保存链空操作）：用户消息入库后通知历史列表刷新
                self._notify_history_data_changed()

    def _persist_stream_piece(self, field: str, piece: str) -> None:
        if not piece or not getattr(self, "_is_streaming", False) or getattr(self, "_session_switched", False):
            return
        history = getattr(self, "history_manager", None)
        if getattr(history, "writes_message_log", False) is not True:
            if field == "content":
                self._maybe_flush_partial_reply()
            return
        # 当前连接的执行端直接记录流式片段。渲染回调可能在切换后才到达，禁止重复写入。
        if callable(getattr(type(_mw_attr(self, "backend")), "persist_session", None)):
            return
        session = self.session_manager.get_current_session()
        if not session or getattr(session, "is_temp", False) or not self._session_has_history_to_save(session):
            return
        # 本地独立历史适配器只交付新片段。
        model, config = self._round_model_snapshot()
        if not history.append_stream_part(session.session_id, field, piece, model or "", config or ""):
            self._report_history_write_failure()

    def _maybe_flush_partial_reply(self, *, exiting: bool = False) -> None:
        """流式中途把当前已有的部分回复落一次盘（节流，幂等）。

        为什么需要：流式期间正文只存在于两处——worker 私有的
        ``_response_content_blocks`` 与卡片 DOM 的 ``_markdown_text``，
        ``session.messages`` 里连 assistant 条目都还没建。进程在这段时间被杀
        （崩溃/强杀/断电），整轮内容从头到尾没有可恢复的东西。

        做法：在 session.messages 尾部维护**一条**带 ``_partial`` 标记的
        assistant 消息，每次覆盖更新。不新增条目 → 不影响 message_count /
        context_usage 口径；正常结束时 worker 的完整消息会整体替换它
        （``_on_messages_updated`` 走 set_messages），标记随之消失。

        跳过条件（任一命中直接返回）：
        - 不在流式中 / 窗口已销毁 / 会话已切换（写入会落到别的会话）
        - 临时对话页（该页一律不落盘，见 _auto_save_current_session 守卫链）
        - 尾部是「等待工具结果」的 assistant(tool_calls)：此时 assistant 必须
          带 tool_calls 且紧跟配对结果，插入一条裸文本会破坏协议，下一轮
          API 调用直接报 tool_call_id 找不到。
        """
        interval = self._partial_flush_interval_s
        now = time.time()
        if not exiting and now - self._last_partial_flush_ts < interval:
            return
        if getattr(self, "_is_destroyed", False) or getattr(self, "_session_switched", False):
            return
        if not self._is_streaming:
            return

        card = self._current_assistant_card
        if card is None or memory_governor._is_sip_deleted(card):
            return
        blocks = getattr(card, "_content_data", None)
        if not blocks:
            return
        text = engine_messages.content_to_text(blocks)
        if not text.strip():
            return

        session = self.session_manager.get_current_session()
        if session is None or getattr(session, "is_temp", False):
            return

        messages = session.messages
        tail = messages[-1] if messages else None
        # 等待工具结果：assistant(tool_calls) 后面必须紧跟 tool 消息，中间插不进
        # 任何东西。工具返回后尾部变 tool，那之后又允许落盘。
        if tail is not None and tail.get("role") == "assistant" and tail.get("tool_calls") and not tail.get("_partial"):
            return

        self._last_partial_flush_ts = now

        # 覆盖式更新：已有 partial 尾巴就替换内容，否则追加一条
        partial = tail if (tail is not None and tail.get("_partial")) else None
        if partial is None:
            from datetime import datetime

            partial = {
                "role": "assistant",
                "content": text,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "ts_ms": int(now * 1000),
                "_partial": True,
            }
            _round_model, _round_cfg = "", ""
            try:
                _round_model, _round_cfg = self._round_model_snapshot()
            except Exception:  # noqa: BLE001
                # 模型归属只是元数据，取不到不影响内容落盘（窗口态夹缝）
                pass
            if _round_model:
                partial["model_name"] = _round_model
                partial["config_id"] = _round_cfg
            messages.append(partial)
        else:
            partial["content"] = text
            partial["ts_ms"] = int(now * 1000)
        session.bump_messages_version()

        # 直接走保存链（不经过 set_messages/consolidate：那是全量重建，
        # 会把刚 append 的对象换掉，且流式期间没必要付这个成本）
        self._session_dirty = True
        # 退出槽紧接着会同步保存该窗口，不再另发一份可能晚到的后台快照。
        if exiting or not self.history_manager:
            return
        try:
            self._save_current_session_to_history()
            self.history_manager.flush_async()
        except Exception as e:  # noqa: BLE001
            # 周期落盘是尽力而为：失败不得影响流式渲染主链
            logger.debug(f"[PartialFlush] 周期落盘失败（不影响流式）: {e}")

    def _resume_session_stream_ui(self, session_id: str) -> bool:
        """切回后台运行中的会话：重挂 UI 回调（backend.bind_ui_session 自动完成）
        并重建流式卡片状态（卡片 / 按钮 / AI 状态 / 哨兵）。返回是否处于流式中。"""
        if getattr(self, "_is_destroyed", False):
            return False
        pending_kept = self.__dict__.get("_pending_kept_restore")
        if not isinstance(pending_kept, dict) or pending_kept.get("sid") != session_id:
            pending_kept = None
        self._pending_kept_restore = None
        # The current idle projection includes the small error presentation.
        # Do not fetch a runner or full snapshot when an authoritative idle
        # receipt already says there is no run/queue. Unknown/active is
        # deliberately the existing full-reconciliation path.
        idle = display_state(self.backend, session_id).get("idle_restore")
        if isinstance(idle, dict) and "activity" in idle:
            self._restore_session_error_ui(session_id, idle)
            return False
        snapshot = {}
        try:
            snap = self.backend.session_snapshot(session_id)
            if isinstance(snap, dict):
                snapshot = snap
        except Exception:  # noqa: BLE001 - runner 状态是回退来源
            snapshot = {}
        runner = None
        try:
            runner = self.backend.session_runner(session_id)
        except Exception:  # noqa: BLE001 - 查询失败按非流式处理
            runner = None
        if runner is None:
            self._restore_session_error_ui(session_id, snapshot)
            return False
        runner_busy = bool(getattr(runner, "busy", False))
        service_running = bool(snapshot.get("running") or snapshot.get("queued"))
        if not runner_busy and not service_running:
            # 后台会话报错走无头路径（UI 回调不执行），错误文本只在活动表行里：
            # 切回时据此恢复报错卡片，否则报错态在切回后丢失。
            self._restore_session_error_ui(session_id, snapshot)
            return False
        self._session_switched = False
        self._is_streaming = True
        # 整轮耗时属于会话。切换工具或运行时后，当前模型调用的起点可能更晚或不存在。
        started_wall = getattr(runner, "started_at", None)
        if isinstance(started_wall, (int, float)) and not isinstance(started_wall, bool) and started_wall > 0:
            self._response_start_time = float(started_wall)
        else:
            # 尚未派发的请求没有起点，不能沿用另一个会话的计时。
            self._response_start_time = time.time()
        self._set_ai_state("streaming")
        self._toggle_send_stop(True)
        self._processed_tool_result_ids = set()
        self._tool_card_map.clear()
        session = self.session_manager.get_current_session() if self.session_manager else None
        tail = session.messages[-1] if (session is not None and session.messages) else None
        worker = self.backend.worker_state(session_id)
        worker_round = worker["messages"] if worker else []
        if any(m.get("role") == "tool_running" for m in worker_round):
            from ...dependencies import tools_registry

            registry = tools_registry()
            # 交互和专属 UI 工具沿用各自的恢复入口。
            worker_round = [
                m for m in worker_round
                if m.get("role") != "tool_running" or not (
                    self._exclusive_ui_modes or registry.is_interactive(m["name"]) or registry.is_ui_managed(m["name"])
                )
            ]
        worker_has_assistant = any(
            isinstance(message, dict) and message.get("role") == "assistant" for message in worker_round
        )
        card = None
        active_tail = bool(
            worker_has_assistant
            or (
                isinstance(tail, dict)
                and (
                    tail.get("_partial")
                    or tail.get("_subagent_mail")
                    or engine_messages.is_hook_injected_team_mail(tail)
                    or tail.get("role") == "tool"
                    or (tail.get("role") == "assistant" and tail.get("tool_calls"))
                )
            )
        )
        # worker 可能已完成工具调用，但会话还停在新提问。此时布局里的最后
        # 一张历史回复属于上一轮，只能接回驻留的流式卡或新建回复卡。
        awaiting_reply = (
            isinstance(tail, dict) and tail.get("role") == "user" and not engine_messages.is_hook_message(tail)
        )
        if active_tail and not awaiting_reply:
            card = self._find_latest_assistant_card()
        if card is None or memory_governor._is_sip_deleted(card):
            if pending_kept is not None:
                held_card = pending_kept.get("active_card")
                if held_card is not None and not memory_governor._is_sip_deleted(held_card):
                    # 已被 reconcile 摘出布局的卡（deleteLater 尚未处理）不能当当前卡：
                    # 否则 _current_assistant_card 悬垂，后续正文/工具回调全抛 RuntimeError。
                    try:
                        held_in_layout = self.chat_layout.indexOf(held_card) >= 0
                    except Exception:  # noqa: BLE001 - 布局查询失败按仍在布局处理
                        held_in_layout = True
                    if held_in_layout:
                        card = held_card
        if card is None or memory_governor._is_sip_deleted(card):
            try:
                card = self._append_assistant_message(scroll=True)
            except Exception as exc:  # noqa: BLE001 - 占位卡失败不拦流式状态
                logger.warning(f"[UnifiedSession] 重建流式占位卡失败: {exc}")
                card = None
            if isinstance(card, MessageCard):
                # 后台续发没有前台发送时创建的问答卡。切回可能早于预处理写入提问。
                card._pending_question_batch = len(self._message_batch)
        self._current_assistant_card = card
        if pending_kept and isinstance(card, MessageCard):
            if card._message_index is None:
                self._bind_resumed_question()
            elif 0 < card._message_index <= len(self._message_batch):
                # 回复仍在驻留树中，但同轮提问在离屏回收后可能没有留下有效占位。
                idx = card._message_index - 1
                batch = self._message_batch[idx]
                if batch and batch[0].get("role") == "user" and not self._batch_cards[idx]:
                    self._ensure_question_card(idx)
        if isinstance(card, MessageCard) and worker:
            # 新占位卡没有提问批次，先恢复运行时绑定，再让引用回复按自己的投递 ID 覆盖。
            if turn_id := worker.get("message_turn_id"):
                card._turn_id = turn_id
            if not card.model_name and worker.get("model_name"):
                card.set_model_name(worker["model_name"], config_id=worker.get("config_id"))
        if card is not None:
            # 先按当前轮完整内容重建卡片，再恢复流式态（重建路径会走
            # finish_streaming(history=True) 收尾，必须在它之后重开流式动画）
            self._hydrate_streaming_card_from_round(worker_round, card, kept=pending_kept)
            # 切走期间的片段没有走卡片的增量计数，重试时也应撤回这些片段。
            if worker and (sizes := worker.get("phase_chars")) and isinstance(card, MessageCard):
                card._phase_text_chars = sizes["text"]
                card._phase_reasoning_chars = sizes["reasoning"]
                card._pending_preview_units = worker.get("pending_preview_units", 0) if worker_round else 0
            # 驻留卡差量更新与整卡重建都可能没有收到后台工具事件。
            # 用渲染正文的同一份本轮快照补齐订阅者，不能等下一次工具返回。
            if any(isinstance(msg, dict) and msg.get("role") == "tool" for msg in worker_round):
                event_bus().publish(
                    "assistant_card.restored",
                    host=self,
                    card=card,
                    messages=worker_round,
                    session_id=session_id,
                    streaming=True,
                )
            with contextlib.suppress(Exception):
                card.start_streaming_anim()
            # 回放与重开流式模式会重置采样时钟，在两者之后恢复计时与结果归属。
            for message in worker_round:
                if not (cid := message.get("tool_call_id")):
                    continue
                if message.get("role") == "tool_running":
                    self._tool_card_map[cid] = card
                    # 切回时补水可能走差量捷径或卡上原本就没画出运行框（离开期间才开始
                    # 的工具 / 事件丢失）：补齐运行框本身，不能只记页脚计时。
                    if isinstance(card, MessageCard) and card._find_tool_progress(cid) is None:
                        card.update_tool_streaming(cid, message["name"], message["arguments"])
                    card.mark_tool_started(cid, message["name"], message["arguments"], started_at=message["started_at"])
            if sys.platform == "win32" and pending_kept and isinstance(card, MessageCard):
                from ..card_viewers import CodeWebViewer

                if isinstance(card.viewer, CodeWebViewer) and not card._layout_height_pinned:
                    card.viewer._prepare_cold_document(card.width())
            # 历史重建会清空卡片计时器。页脚与最终写入消息的耗时共用本轮起点。
            resume = getattr(card, "resume_elapsed_tracking", None)
            if callable(resume):
                with contextlib.suppress(RuntimeError):
                    resume(started_at=self._response_start_time)
            # 后台会话不会收到界面重试通知；切回时以该会话 worker 的实时状态为准。
            retry = self.backend.worker_state(session_id, details="retry")
            if retry:
                self._on_retry_status(*retry)
            elif getattr(card, "_retrying", False) is True:
                card.stop_retry_anim()
        self._restore_pending_interaction_ui(session_id)
        return True

    def _restore_session_error_ui(self, session_id: str, snapshot: dict) -> bool:
        """切回后台已报错的会话：按活动表错误行恢复报错卡片。

        后台会话报错走无头路径（UI 回调 _on_engine_error 不执行），错误文本只留在
        活动表（ActivityRow.error，保留到 dismiss / 新 run / 删除）与活动通知里；
        切回时据此重建报错卡片，否则报错态在切回后丢失。返回是否恢复了错误态。
        """
        activity = snapshot.get("activity") if isinstance(snapshot, dict) else None
        if not isinstance(activity, dict) or str(activity.get("state") or "") != "error":
            return False
        error = str(activity.get("error") or "")
        if not error:
            return False
        session = self.session_manager.get_current_session() if self.session_manager else None
        tail = session.messages[-1] if (session is not None and session.messages) else None
        card = None
        if isinstance(tail, dict) and tail.get("role") in ("assistant", "tool"):
            card = self._find_latest_assistant_card()
        elif self._chat_tail_card_is_assistant():
            # 保留卡片树里已有上次恢复的占位助手卡（尾部仍是 user 消息）：复用，
            # 避免重复建卡。
            card = self._find_latest_assistant_card()
        if card is None or memory_governor._is_sip_deleted(card):
            # 报错发生在无内容阶段（尾部仍是 user 消息）：建占位助手卡承载报错卡片，
            # 与前台 _on_send_clicked 的占位卡形态一致。
            try:
                card = self._append_assistant_message(scroll=True)
            except Exception as exc:  # noqa: BLE001 - 占位卡失败不拦切回
                logger.warning(f"[UnifiedSession] 重建报错占位卡失败: {exc}")
                card = None
        if card is None:
            return False
        card.set_error_state(True, error_message=error)
        self._set_ai_state("error")
        return True

    def _chat_tail_card_is_assistant(self) -> bool:
        """布局最后一张消息卡是否为助手卡（跳过欢迎卡）。"""
        for i in range(self.chat_layout.count() - 1, -1, -1):
            item = self.chat_layout.itemAt(i)
            widget = item.widget() if item is not None else None
            if widget is None or getattr(widget, "_is_welcome", False):
                continue
            if isinstance(widget, MessageCard):
                return str(getattr(widget, "role", "") or "") == "assistant"
            return False
        return False

    def _hydrate_streaming_card_from_round(self, round_messages, card, kept=None) -> None:
        """切回运行中会话：用 worker 当前轮的完整内容重建卡片。

        后台（无头）流式期间 worker 的 ``_response_content_blocks`` 只含当前
        API 调用的正文与 tool_call_marker（不含 reasoning 与已完成的工具结果），
        直接 set_content 覆盖会把历史渲染/保留卡片里的工具与思考完成框整段
        抹掉。改为取当前轮的完整消息（已完成工具轮次 + 当前 API 调用的
        partial），按历史渲染同一口径重建整张卡。

        kept 为切回命中的驻留项时：若驻留卡已渲染的尾段等于离开时快照，走
        差量追加（只补驻留期间后台新增的正文/思考/工具结果），不整卡重建。
        """
        if card is None or not round_messages:
            return
        try:
            has_quotes = any(m.get("_quote_meta") for m in round_messages)
            if has_quotes and round_messages[0].get("_quote_meta", {}).get("starts_reply"):
                card._turn_id = round_messages[0]["_quote_delivery_id"]
            if kept is not None and not has_quotes:
                snapshot = kept.get("stream_snapshot")
                if snapshot is not None and _apply_round_delta_to_card(card, snapshot, round_messages):
                    kept["stream_snapshot"] = round_messages
                    return
            has_rich = any(
                isinstance(m, dict)
                and (
                    m.get("role") in ("tool", "tool_running")
                    or m.get("reasoning_content")
                    or m.get("tool_calls")
                )
                for m in round_messages
            )
            if has_rich or has_quotes:
                # 完整重建：先清空旧内容（避免与历史渲染/保留卡内容重复），
                # 再按历史渲染口径重放当前轮（含工具与思考完成框）。
                if isinstance(card, MessageCard):
                    card.reset_tool_progress()
                card.set_content([])
                from ..ui_helpers import render_batch_to_assistant_card

                render_batch_to_assistant_card(card, round_messages, immediate_render=True)
                return
            text = "".join(
                str(m.get("content") or "")
                for m in round_messages
                if isinstance(m, dict) and m.get("role") == "assistant"
            )
            if text:
                card.set_content([{"type": "text", "text": text}])
        except Exception as exc:  # noqa: BLE001 - 回填失败不拦流式 UI 恢复
            logger.warning(f"[UnifiedSession] 回填流式正文失败: {exc}")

    def _restore_pending_interaction_ui(self, session_id: str) -> None:
        """切回等待用户交互的会话：按统一服务快照重建审批/提问浮层。"""
        from ...dependencies import run_events

        try:
            snap = self.backend.session_snapshot(session_id) or {}
        except Exception as exc:  # noqa: BLE001 - 快照失败不拦切回
            logger.debug(f"[UnifiedSession] 切回读取快照失败: {exc}")
            return
        pending = snap.get("pending") or {}
        ptype = str(pending.get("type") or "")
        if ptype == run_events.PERMISSION_REQUESTED:
            call_id = str(pending.get("call_id") or "")
            if not call_id:
                return
            try:
                self._on_permission_approval_requested(
                    call_id, str(pending.get("name") or ""), dict(pending.get("arguments") or {})
                )
            except Exception as exc:  # noqa: BLE001 - 重建失败不拦切回
                logger.warning(f"[UnifiedSession] 重建审批卡失败: {exc}")
        elif ptype == run_events.QUESTION_REQUESTED:
            questions = pending.get("questions") or []
            if not isinstance(questions, list):
                questions = []
            try:
                self._on_question_asked(
                    str(pending.get("call_id") or ""),
                    questions,
                    dict(pending.get("extra") or {}),
                )
            except Exception as exc:  # noqa: BLE001 - 重建失败不拦切回
                logger.warning(f"[UnifiedSession] 重建提问卡失败: {exc}")

    def _on_ui_service_event(self, session_id: str, event: dict) -> None:
        """统一服务 UI 会话事件：恢复交互浮层并接收后台 run 的终态。"""
        if getattr(self, "_is_destroyed", False):
            return
        if not session_id or not isinstance(event, dict):
            return
        if event.get("dropped") or "followup_accepted" in event:
            # 后台回执仅处理原会话的条目。拒绝时保留队列中最后编辑的正文和附件。
            for entry in self._pending_entries_for(session_id):
                if entry["id"] == event.get("request_id"):
                    if event.get("followup_accepted"):
                        self._pending_message_queue.remove(entry)
                    else:
                        entry["state"] = "failed"
                    if session_id == self._current_session_id:
                        self._refresh_queue_card()
                    break
            if event.get("dropped"):
                return
        if session_id != getattr(self, "_current_session_id", ""):
            return
        from ...dependencies import run_events

        etype = str(event.get("type") or "")
        if etype == "remote_history_changed":
            # 先接收后端权威投影，再重建本地卡片；不走桌面历史写回路径。
            self._history_preview_messages = None
            store = self._safe_instance_attr(self, "_undo_delete_store")
            if store:
                store.clear("remote-history-change")
                self._hide_undo_delete_card()
            self._full_rebuild_after_restore()
            self._finalize_local_session_mutation(reset_backend=False)
            return
        if event.get("background_view"):
            # 后台通道另有执行器，桌面只接收当前会话的投影，不会收到本窗口的引擎回调。
            if etype == "messages_updated":
                if event.get("user_added") and not self._is_streaming:
                    self._session_switched = False
                    self._reply_token = object()
                    card = self._append_assistant_message(scroll=True)
                    card._pending_question_batch = len(self._message_batch)
                    self._current_assistant_card = card
                    self._on_stream_started()
                self._sync_batch_structures()
                self._bind_resumed_question()
                tail = self._message_batch[-1] if self._message_batch else []
                if self._current_assistant_card and tail and tail[0].get("role") in ("assistant", "tool"):
                    self._hydrate_streaming_card_from_round(tail, self._current_assistant_card)
                    self._current_assistant_card.start_streaming_anim()
                return
            if etype == "output_phase_finished":
                self._on_output_phase_finished(event.get("phase", ""))
                return
            if etype == "stream_chunk":
                self._on_content_received(event.get("text", ""))
                return
            if etype == "reasoning":
                self._on_reasoning_content_received(event.get("text", ""))
                return
        if etype == "approval_status":
            stage = event.get("stage")
            if stage == "manual":
                self._restore_pending_interaction_ui(session_id)
            elif stage == "review" and self._pending_permission_id == event.get("call_id"):
                widget = getattr(self, "_permission_floating_widget", None)
                if widget is not None:
                    widget.stop_countdown()
                self._notify_ai_review_started((self._pending_permission_tool or {}).get("tool_name", ""))
            elif stage == "result":
                self._notify_ai_review_result(event["decision"], event["reason"])
            return
        if etype == "subagent_mail_updated":
            from ..subagent_mail import update_mail_custom_block

            payload = event.get("payload") or {}
            delivery_id = payload.get("delivery_id")
            meta = payload.get("mail")
            if not delivery_id or not isinstance(meta, dict):
                return
            for batch in reversed(self._message_batch or []):
                for message in batch or ():
                    if isinstance(message, dict) and message.get("_quote_delivery_id") == delivery_id:
                        message["_quote_meta"] = dict(meta)
            for i in range(self.chat_layout.count() - 1, -1, -1):
                card = self.chat_layout.itemAt(i).widget()
                if isinstance(card, MessageCard) and update_mail_custom_block(card, delivery_id, meta):
                    break
            return
        if etype == "subagent_mail_delivered":
            self._enqueue_subagent_mail_delivery(session_id, event.get("payload") or {})
            return
        if etype == "run_started" and (event.get("followup") or event.get("delivery_id")):
            # 热切换回来时旧轮的开始通知也可能晚到，不能给新请求另建一张回复卡。
            display = display_state(self.backend, session_id)
            snapshot = display["run"] if "run" in display else self.backend.session_snapshot(session_id) or {}
            active = snapshot.get("request_id")
            if (active and active != event.get("request_id")) or (not active and snapshot.get("queued")):
                return
        if etype == "run_started" and (mail := event.get("team_mail")):
            rid = event["request_id"]
            turn_id = f"team-mail:{mail['id']}"
            if getattr(self._current_assistant_card, "_submit_request_id", None) == rid:
                return
            self._session_switched = False
            self._reply_token = object()
            self._response_start_time = time.time()
            text = event.get("team_text", "")
            source = {"role": "user", "content": text, "_hook_event": "TeamMail", "_team_mail": mail}
            previous = self._current_assistant_card
            if previous is not None and getattr(previous, "_team_delivery_mail_id", None) == mail.get("id") and previous.error:
                card = previous
                card.set_error_state(False)
            else:
                from .message_batches_mixin import _chat_message_cards

                # Plain user cards hold a string body. Only the typed quote has a mail ID.
                user = next((candidate for candidate in _chat_message_cards(self.chat_layout)
                             if candidate.role == "user" and candidate._user_quote
                             and candidate._user_quote["data"].get("id") == mail["id"]), None)
                if user is None:
                    user = self._append_user_message(text, source_message=source)
                if not getattr(user, "_turn_id", None):
                    user._turn_id = turn_id
                card = self._append_assistant_message(
                    model_name=self._current_model_name, config_id=self._current_provider_name,
                )
            card._team_delivery_mail_id = mail.get("id")
            card._submit_request_id = rid
            card._turn_id = turn_id
            card._pending_question_batch = len(self._message_batch)
            self._current_assistant_card = card
            self._on_stream_started()
            self._sync_batch_structures()
            self._fix_new_card_message_index(user_text=text)
            self._advance_visible_batch_window()
            self._register_new_cards_into_batches()
            return
        if etype == "run_started" and event.get("followup"):
            rid = event["request_id"]
            if getattr(self._current_assistant_card, "_turn_id", None) != rid:
                self._session_switched = False
                self._reply_token = object()
                self._response_start_time = time.time()
                card = self._append_assistant_message(
                    model_name=self._current_model_name,
                    config_id=self._current_provider_name,
                    scroll=True,
                )
                card._turn_id = rid
                card._pending_question_batch = len(self._message_batch)
                self._current_assistant_card = card
                self._on_stream_started()
            return
        if etype == "run_started":
            delivery_id = event.get("delivery_id")
            if not delivery_id and not self._is_streaming:
                # 热更新时尚在运行的旧服务只把回执写入了会话，未附到开始事件中。
                session = self.backend.get_current_session(session_id)
                last = session.messages[-1] if session and session.messages else {}
                if last.get("_hook_injected") and last.get("_hook_event") in ("SubAgentMessage", "SubAgentFinished"):
                    delivery_id = last.get("_delivery_id")
            if delivery_id:
                self._start_internal_reply(delivery_id)
        elif etype in (run_events.PERMISSION_REQUESTED, run_events.QUESTION_REQUESTED):
            # 当前绑定会话的引擎回调分发器（backend._make_session_callback）会同步
            # 调 UI 回调弹卡+通知；本信号是同一事件的服务侧投影，再 restore 会把
            # 卡重建一次、_notify_if_inactive 再发一遍（多会话下表现为重复通知）。
            cb_name = "permission_approval_requested" if etype == run_events.PERMISSION_REQUESTED else "question_asked"
            backend = getattr(self, "backend", None)
            ui_handled = (
                backend is not None
                and str(getattr(backend, "selected_session_id", "") or "") == str(session_id or "")
                and cb_name in (getattr(backend, "turn_callbacks", None) or {})
            )
            if ui_handled:
                return
            try:
                self._restore_pending_interaction_ui(session_id)
            except Exception as exc:  # noqa: BLE001 - 重建失败不拦事件循环
                logger.debug(f"[UnifiedSession] UI 事件重建浮层失败: {exc}")
        elif etype in (run_events.PERMISSION_DECIDED, run_events.QUESTION_ANSWERED):
            current = (
                self._question_tool_call_id if etype == run_events.QUESTION_ANSWERED else self._pending_permission_id
            )
            if not current or (event.get("call_id") and event["call_id"] != current):
                return
            try:
                # 旧回执可能比下一张卡的引擎回调更晚到达，编号也可能复用。
                if event.get("seq"):
                    pending = (self.backend.session_snapshot(session_id) or {}).get("pending") or {}
                    if pending.get("seq", 0) > event["seq"]:
                        return
                self._dismiss_pending_overlay_cards()
                # 其他客户端也能回答或审批，此时本地不会再收到按钮的关闭回调。
                if self.__dict__.get("_ai_state") == "question":
                    self._set_ai_state("streaming")
                    self._restore_after_question_close()
            except Exception as exc:  # noqa: BLE001 - 收卡失败不拦事件循环
                logger.debug(f"[UnifiedSession] UI 事件收起浮层失败: {exc}")
        elif etype in (run_events.ERROR, run_events.RUN_FINISHED, run_events.RUN_STOPPED):
            # 服务终态可排在 UI 回调之前。延期一轮让已排队的正常 UI 回调
            # 先完成，随后只兜底收掉切回窗口仍残留的流式状态。
            # 新轮已提交但尚无 request_id 时，服务快照可能仍属于上一轮。
            token = self._reply_token
            payload = dict(event)

            def finish_if_current():
                if token is self._reply_token:
                    self._finish_resumed_session_stream(session_id, etype, payload)

            QTimer.singleShot(0, finish_if_current)

    def _start_internal_reply(self, delivery_id):
        """服务发起的内部续轮只创建回复卡，保留用户草稿和前一条回复。"""
        current = self._current_assistant_card
        if current is not None and getattr(current, "_turn_id", "") == delivery_id:
            return
        model, config_id = self._current_model_name, self._current_provider_name
        session = self.session_manager.get_current_session()
        if session is None or session.session_id != self._current_session_id:
            return
        messages = session.messages
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if message.get("_delivery_id") == delivery_id:
                break
        else:
            return
        # 已由本会话的新请求唤醒。切换哨兵只拦旧请求，不能再吞掉这次回复。
        self._session_switched = False
        if message.get("_subagent_mail"):
            self._reuse_before_internal_reply()
        card = self._append_assistant_message(model_name=model, config_id=config_id)
        card._turn_id = delivery_id
        meta = engine_messages.extract_subagent_quote_meta(message)
        if meta and meta.get("starts_reply"):
            from ..subagent_mail import append_reply_quotes

            # 只接本次预写的连续引用，不能跨过工具或把流式中途才到的信移到回复开头。
            quotes = [(meta, delivery_id)]
            for pos in range(index + 1, len(messages)):
                following = messages[pos]
                if (following.get("_subagent_mail") or {}).get("reply_group") != delivery_id:
                    break
                if quote := engine_messages.extract_subagent_quote_meta(following):
                    quotes.append((quote, following["_delivery_id"]))
            append_reply_quotes(card, quotes)
        self._reply_token = object()
        self._current_assistant_card = card
        self._response_start_time = time.time()
        self._is_streaming = True
        self._toggle_send_stop(True)
        card.start_elapsed_tracking()
        self._sync_batch_structures()
        self._fix_new_card_message_index()
        self._register_new_cards_into_batches()

    def _finish_resumed_session_stream(self, session_id: str, event_type: str, event: dict) -> None:
        """Apply a service terminal event if its original UI callback missed this view."""
        if getattr(self, "_is_destroyed", False):
            return
        if str(session_id or "") != str(getattr(self, "_current_session_id", "") or ""):
            return
        # 下一轮可能已建卡但尚未交给引擎。此时服务快照仍属于上一轮，
        # 旧终态不能结束这次待发送的回复，否则定时提醒和后续输入都会被卡住。
        if not self._is_streaming or _waiting_for_submit(self):
            return
        request_id = str((event or {}).get("request_id") or "")
        try:
            snapshot = self.backend.session_snapshot(session_id) or {}
        except Exception:
            snapshot = {}
        current_request_id = str(snapshot.get("request_id") or "")
        if request_id and current_request_id and request_id != current_request_id:
            return
        runner = self.backend.session_runner(session_id)
        snapshot_available = isinstance(snapshot, dict) and "running" in snapshot
        if snapshot_available:
            if snapshot.get("running") or snapshot.get("queued"):
                return
        elif bool(getattr(runner, "busy", False)):
            return
        if event_type == "error" or (event_type == "run_finished" and event.get("ok") is False):
            error = str(event.get("message") or event.get("error") or "会话运行失败")
            self._on_engine_error(error)
            return
        if event_type == "run_finished" and not event.get("background_view"):
            self._on_stream_finished("")
            return

        self._is_streaming = False
        self._toggle_send_stop(False)
        self._set_ai_state("idle")
        self._response_start_time = None
        self._dismiss_pending_overlay_cards()
        card = self._current_assistant_card
        if card is not None and not memory_governor._is_sip_deleted(card):
            with contextlib.suppress(Exception):
                card.finish_streaming()
        if event.get("background_view"):
            # 后台执行端负责写盘，窗口收尾不能用投影回写或覆盖模型选择。
            self._sync_batch_structures()
            self._register_new_cards_into_batches()
        elif self.history_manager:
            self._save_current_session_to_history()

    @classmethod
    def _merge_worker_messages(
        cls, worker_messages: List[Dict[str, Any]], current_messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """合并 worker 快照与快照期间已写入会话的消息。

        worker 快照负责本轮 assistant/tool 结果。并发期间新增的用户消息、
        可靠内部投递和未消费插话必须保留。带 ``_partial`` 的旧流式占位仅在
        worker 没有更新到更晚 assistant 结果时保留。
        """
        from ...dependencies import message_merge

        return message_merge.merge_worker_messages(worker_messages, current_messages)

    def _reconcile_injected_interject_cards(self, messages: List[Dict[str, Any]]) -> bool:
        """把已落入会话的插话临时卡绑定到正式消息批次，避免滚动时重复建卡。"""
        pending = []
        for layout_index in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(layout_index)
            card = item.widget() if item else None
            if isinstance(card, MessageCard) and card.role == "user" and getattr(card, "_interject_pending", False):
                pending.append(card)
        if not pending:
            return False  # 普通回复没有临时插话卡，不扫描、规范化或分组整个历史。
        batch_by_turn_id = {}
        batches = engine_messages.group_messages_for_display(messages)
        for batch_index, batch in enumerate(batches):
            if batch and batch[0].get("role") == "user" and not batch[0].get("_interject_pending"):
                turn_id = engine_messages.user_turn_id(batch[0])
                if turn_id:
                    batch_by_turn_id[turn_id] = (batch_index, batch[0])

        reconciled = False
        for card in pending:
            turn_id = getattr(card, "_turn_id", None)
            batch = batch_by_turn_id.get(turn_id)
            if batch is None:
                continue
            card._message_index, card._source_message = batch
            # 插话和来信可在同一批消费。新回复卡此时已经建好，插话前的引用仍归前一张。
            previous = card._message_index - 1
            if previous >= 0 and batches[previous] and batches[previous][-1].get("_quote_meta"):
                from ..subagent_mail import append_batch_tail_mail

                if previous < len(self._batch_cards):
                    append_batch_tail_mail(self._batch_cards[previous], batches[previous])
            card._interject_pending = False
            card._interjection_draft = None
            card.show_interjection_state()
            reconciled = True

        if reconciled:
            self._sync_batch_structures()
            self._register_new_cards_into_batches()
        return reconciled

    def _on_messages_updated(self, messages: List[Dict[str, Any]]):
        # 🛡️ 关闭窗口路径守护：强制停止后 closeEvent 同步清理 backend，
        # 跨线程 queued 的 finished_with_messages 可能在 widget 已 _is_destroyed 后才被
        # 主线程事件循环处理。closeEvent 路径已主动同步应用 + 持久化（见 _apply_interrupted_messages_to_session），
        # 这里无需再 set_messages，避免 UI 副作用（set_meta_info/ring 刷新）访问已销毁的 widget。
        if getattr(self, "_is_destroyed", False):
            return
        # 🛡️ 会话切换哨兵：_create_new_session 会创建新会话并 stop_streaming，
        # 但 worker 跨线程的 _on_messages_updated 可能延迟到达，此时
        # get_current_session() 返回的是新会话（旧会话已被替换），
        # 继续 set_messages 会把旧消息写到新会话，再被后续 save 错误保存到新项目。
        # 哨兵在 _on_send_clicked 发起新 AI 请求时清零。
        #
        # ⚠️ 例外：_pending_session_hook 标记表示当前正处在 _create_new_session /
        # _clear_session 中的 SessionStart hook 注入阶段，
        # 这批消息是合法的新会话 hook 输出，放行不被丢弃。
        if getattr(self, "_session_switched", False):
            if not getattr(self, "_pending_session_hook", False):
                from loguru import logger

                logger.warning(
                    f"[MessagesUpdated] 检测到会话切换哨兵，丢弃 worker 的过期回调："
                    f"msg_count={len(messages)}, current_session_id="
                    f"{self.session_manager.get_current_session().session_id[:8] if self.session_manager.get_current_session() else 'None'}"
                )
                return
        session = self.session_manager.get_current_session()
        if not session:
            return

        # 🛡️ 截断保护：old worker 过期消息识别与丢弃
        #
        # 截断哨兵（_truncation_sentinel）：由 _persist_session_after_mutation 在截断时设置，
        # 拦截 old worker 延迟到达的 finished_with_messages 回调。哨兵由 _on_finalize_complete
        # 负责清除（单次使用），此处只读取不修改。
        #
        # pending_send 标志（_pending_send_after_truncation）：截断后用户在 old worker 结束前
        # 发送了新消息时置 True。此时 new worker（W2）的消息也会被哨兵拦截，通过以下两层区分：
        #   第1层：用户消息数比对 — old worker 含截断前消息，数量通常多于当前会话
        #   第2层：文本指纹比对 — 数量相等时（截断1条+新发1条），检查消息列表是否含新发文本
        sentinel = self._truncation_sentinel

        if sentinel and sentinel.get("session_id") == session.session_id:
            if self._pending_send_after_truncation:
                # === 哨兵拦截 + pending_send：检查是 old worker 还是 new worker ===
                incoming_users = self._count_user_messages(messages)
                current_users = self._count_user_messages(session.messages)

                # 第1层：用户数更多 → 含截断前消息 → old worker
                if incoming_users > current_users:
                    from loguru import logger

                    logger.warning(
                        "[MessagesUpdated] 哨兵拦截 + pending_send：旧 worker（用户数更多），丢弃："
                        f"incoming_users={incoming_users}, current_users={current_users}"
                    )
                    return

                # 第2层：用户数相等 → 可能截断1条后新发1条，新旧用户数相同
                # 通过文本指纹判断消息列表是否包含新发的用户文本
                if incoming_users == current_users and self._pending_send_user_text is not None:
                    if not self._contains_user_text(messages, self._pending_send_user_text):
                        from loguru import logger

                        logger.warning(
                            "[MessagesUpdated] 哨兵拦截 + pending_send：旧 worker（等用户数+缺新文本），丢弃："
                            f"incoming_users={incoming_users}"
                        )
                        return

                # 新 worker：清除哨兵 + 标志，继续处理
                from loguru import logger

                logger.info(
                    "[MessagesUpdated] 哨兵拦截 + pending_send：新 worker 消息到达，放行并清除哨兵："
                    f"incoming_users={incoming_users}, current_users={current_users}"
                )
                self._truncation_sentinel = None
                self._pending_send_after_truncation = False
                self._pending_send_user_text = None
            else:
                from loguru import logger

                logger.warning(
                    "[MessagesUpdated] 检测到截断哨兵，丢弃 worker 返回的过期消息："
                    f"worker_len={len(messages)}, current_len={len(session.messages)}, "
                    f"session_id={session.session_id[:8]}"
                )
                return

        elif self._pending_send_after_truncation:
            # === 哨兵已被 old worker 的 _on_finalize_complete 消耗（罕见路径）===
            # old worker 的 finished_with_messages 在长阻塞后延迟到达。
            incoming_users = self._count_user_messages(messages)
            current_users = self._count_user_messages(session.messages)

            # 第1层：用户数更多 → old worker
            if incoming_users > current_users:
                from loguru import logger

                logger.warning(
                    "[MessagesUpdated] 哨兵已消耗 + pending_send：旧 worker（用户数更多），丢弃："
                    f"incoming_users={incoming_users}, current_users={current_users}"
                )
                return

            # 第2层：用户数相等 + 缺新文本 → old worker
            if incoming_users == current_users and self._pending_send_user_text is not None:
                if not self._contains_user_text(messages, self._pending_send_user_text):
                    from loguru import logger

                    logger.warning(
                        "[MessagesUpdated] 哨兵已消耗 + pending_send：旧 worker（等用户数+缺新文本），丢弃："
                        f"incoming_users={incoming_users}"
                    )
                    return

            # 新 worker：清除标志，继续处理
            self._pending_send_after_truncation = False
            self._pending_send_user_text = None

        # 哨兵+user_count 已在上方完成过期消息拦截，正常流到此处的
        # messages 为合法的新 worker 消息，直接更新 session。
        self._history_preview_messages = None
        # 回传的是完整原文，set_messages 会校验并保留仍适用的压缩检查点。

        # ⚠️ 写入 elapsed 和 config_id 必须在 set_messages 之前：set_messages 内部 consolidate
        # 会创建新 dict，之后修改参数 messages 不会反映到 session.messages
        if self._response_start_time is not None:
            # 🛡️ 用卡片快照（本轮真实配置）而非此刻窗口状态，防流式期间切换模型导致归属错乱
            _round_model, _round_cfg = self._round_model_snapshot()
            # elapsed 只写本轮最新一条 assistant（展示端按 batch 最后一条带 elapsed
            # 的消息取值；逐条回填会让整轮 assistant 每次保存都生成新 digest，写入放大）。
            # 定位优先用 _reply_messages；它按卡片 _turn_id 找轮边界，插话后新卡没有
            # _turn_id 时返回空，回退 _latest_reply_message 兜底，否则插话/换段整段没耗时。
            # 总是覆盖：merge 会沿用会话侧的旧 elapsed，不能再用 "elapsed" not in msg 判断。
            replies = self._reply_messages(messages)
            reply_target = replies[0] if replies else self._latest_reply_message(messages, self._current_assistant_card)
            if reply_target is not None:
                reply_target["elapsed"] = round(time.time() - self._response_start_time, 1)
                if not reply_target.get("config_id") and _round_cfg:
                    reply_target["config_id"] = _round_cfg
            for msg in replies:
                if not msg.get("config_id") and _round_cfg:
                    msg["config_id"] = _round_cfg

        # 身份快照补写：worker 线程构造的消息拿不到 UI 状态（团队角色名、插件
        # manager 调用），在主线程统一补 `_identity` 后再落 session。已带快照的
        # 消息不动（历史快照优先，切换助手不改写旧消息）。
        # getattr 守卫：测试替身（SimpleNamespace 假宿主）可不实现该方法。
        _stamp = getattr(self, "_stamp_message_identities", None)
        if callable(_stamp):
            _stamp(messages)

        merged_messages = self._merge_worker_messages(messages or [], session.messages)
        session.set_messages(merged_messages, preserve_compaction=False)
        self._reconcile_injected_interject_cards(merged_messages)
        self._bind_resumed_question(sync=True)
        # 只看 worker 已确认的尾段，不使用合并后的预写占位，也不把旧工具旁的来信搬到新卡。
        received = []
        for message in reversed(messages or []):
            if message.get("role") != "user" or not engine_messages.is_hook_message(message):
                break
            mail = message.get("_subagent_mail")
            if (isinstance(mail, dict) and not mail.get("pending")) or engine_messages.is_hook_injected_team_mail(
                message
            ):
                received.append(message)
        for message in reversed(received):
            self._enqueue_subagent_mail_delivery(session.session_id, message, live_inject=True)
        # 工具迭代和最终回复经所有过期回调守卫确认后立即提交。
        SessionEventsMixin._accept_runner_messages(self)
        # 插话（及新提问切分）换下的早期助手卡不在 _on_stream_finished 的收尾范围内，
        # 且它们的批次没有整轮 msg['elapsed']。这里按最新合并出来的批次实测值把这些
        # 已落定的非当前卡片页脚一并恢复，避免切走/回看前只剩模型名。
        self._refresh_settled_shard_footers()

        # 用更新后的会话补齐回复增量。不要重画窗口上一次收到的输入用量。
        is_tool_iter = bool(messages and messages[-1].get("role") == "tool")
        QTimer.singleShot(0, lambda: self._refresh_context_usage_indicator(force=not is_tool_iter))

    def _refresh_settled_shard_footers(self) -> None:
        """按当前批次给已收尾的助手卡补齐耗时、速度和费用。

        插话切出的过程卡不在 _on_stream_finished 的整轮收尾范围内。新批次列表与显示
        卡片通过 _batch_cards 映射配对，仅处理明确不在流式态且已停表的存活助手卡。
        """
        batches = self.__dict__.get("_message_batch")
        batch_cards = self.__dict__.get("_batch_cards")
        if not batches or not batch_cards:
            return
        helper = getattr(self, "_restore_meta_from_batch", None)
        if not callable(helper):
            return
        # 最近一个非插话 user batch 的批量下标，用来校正实时创建卡片的 _message_index
        for batch_idx, cards in enumerate(batch_cards):
            if not cards or batch_idx >= len(batches):
                continue
            batch = batches[batch_idx]
            if not batch:
                continue
            for card in list(cards):
                if card is None:
                    continue
                try:
                    if (
                        getattr(card, "role", None) == "assistant"
                        and not getattr(card, "_streaming", False)
                        and getattr(card, "_elapsed_start_time", None) is None
                        and getattr(card, "_message_index", None) == batch_idx
                        and not memory_governor._is_sip_deleted(card)
                    ):
                        helper(card, batch, batch_index=batch_idx)
                except RuntimeError:
                    continue

    def _on_error_retry_requested(self):
        """报错卡片「重试」：一键发送继续任务。"""
        if getattr(self, "_is_destroyed", False) or self._is_streaming:
            return
        mid = _mw_team_member_id(self)
        if mid and self.backend.retry_team_delivery(mid):
            return
        # preserve_input=True：不碰用户输入框/附件草稿，也不污染输入历史
        self._on_send_clicked(user_text="继续当前任务", preserve_input=True)

    def _studio_interruption(self, message):
        card = getattr(self, "_current_assistant_card", None)
        callback = getattr(card, "_studio_interrupted", None)
        if callable(callback):
            card._studio_interrupted = None
            try:
                callback(message)
            except RuntimeError:
                pass  # 页面可能在生成期间卸载。

    def _on_engine_error(self, error: str):
        self._restore_recovered_interjects()
        self._studio_interruption("模型请求失败，请检查对话后重试。")
        if self._current_assistant_card:
            card = self._current_assistant_card
            # 先收尾流式（finish_streaming 内部的 stop_streaming_anim 会把 error
            # 置回 False 并隐藏错误卡片），再设错误态，否则错误卡片会被立刻清掉。
            # 错误文本不再追加到正文，改由独立错误卡片展示（带重试按钮）。
            card.finish_streaming(force_dock_off=True)
            card.set_error_state(True, error_message=error)
            if self.__dict__.get("_submitting_reply_token") is not None:
                # 尚未确认接收时，拒绝回执可能会移除这张占位卡。保留简短的失败原因。
                card._submission_error = str(error or "").partition("\n")[0][:160]

        self._is_streaming = False
        # 这里已经是最终失败，但 runner 可能要到本次事件分发结束才解除 pin。
        # 在刷新成员栏前释放忙碌状态，流内自动重试仍沿用原来的状态同步规则。
        if _mw_attr(self, "_team_agent_name", ""):
            self._sync_team_member_runtime_status("idle")
        self._set_ai_state("error")

        self._toggle_send_stop(False)
        # 缺陷 3：引擎错误时收起残留的待输入浮动卡（幂等）
        self._dismiss_pending_overlay_cards()

        # 停止计时器并写入最终耗时到 session 消息（引擎错误路径不走 _on_messages_updated）
        if (
            self._current_assistant_card
            and not memory_governor._is_sip_deleted(self._current_assistant_card)
            and self._response_start_time is not None
        ):
            elapsed = time.time() - self._response_start_time
            self._current_assistant_card.set_meta_info(elapsed=elapsed)
            # 写入 session 最后一条 assistant 消息以便持久化
            session = self.session_manager.get_current_session()
            if session and session.messages:
                # 🛡️ 卡片快照优先（本轮真实配置），防流式期间切换模型导致归属错乱
                _round_model, _round_cfg = self._round_model_snapshot()
                replies = self._reply_messages(session.messages)
                target = (
                    replies[0]
                    if replies
                    else self._latest_reply_message(session.messages, self._current_assistant_card)
                )
                for msg in replies:
                    if "elapsed" not in msg:
                        msg["elapsed"] = round(elapsed, 1)
                    if not msg.get("config_id") and _round_cfg:
                        msg["config_id"] = _round_cfg
                if target is not None:
                    # 最新一条总是覆盖为落定耗时（中间值可能早于错误时刻）
                    target["elapsed"] = round(elapsed, 1)
                    if not target.get("config_id") and _round_cfg:
                        target["config_id"] = _round_cfg
            self._response_start_time = None

        # 🔧 异常时保存已生成的部分消息到历史记录
        # finished_with_messages 信号已先于 error_occurred 被处理，
        # 会话已包含部分消息，这里持久化到历史
        if self.history_manager:
            self._save_current_session_to_history()

        self._refresh_cache_stats()
        self._update_node_preview()

    def _on_retry_status(self, error_type: str, attempt: int, max_retries: int, wait_time: float):
        """API 重试状态通知 - 更新卡片边框和状态栏，并切到 error 状态"""
        if getattr(self, "_is_destroyed", False):
            return
        # 🛡️ 不在流式状态时忽略重试信号（说明已停止或不在对话中）
        if not self._is_streaming:
            return
        if self._current_assistant_card:
            if not self._current_assistant_card._retrying:
                self._current_assistant_card.start_retry_anim(error_type, attempt, max_retries, wait_time)
            else:
                self._current_assistant_card.update_retry_status(error_type, attempt, max_retries, wait_time)
        self._set_ai_state("error")

    def _on_retry_resolved(self):
        """API 重试成功 - 恢复卡片彩虹边框，切回 streaming 状态"""
        if getattr(self, "_is_destroyed", False):
            return
        if self._current_assistant_card:
            self._current_assistant_card.stop_retry_anim()
        self._set_ai_state("streaming")

    def _on_context_activity(self, event: dict):
        if getattr(self, "_is_destroyed", False) or not self._is_streaming:
            return
        if self._current_assistant_card:
            self._current_assistant_card.update_context_activity(event)

    def _on_context_updated(self, token_count: int, limit: int, from_api: bool = False):
        """实时上下文占用更新回调"""
        if self.session_manager is None or getattr(self, "_is_destroyed", False):
            return
        session = self.session_manager.get_current_session()
        if session is None:
            return
        # 用量已由会话服务按请求归属写入。延迟到达的界面回调不能修改其它会话。
        # usage 已到达：同步刷新缓存命中，不等到工具结果或整轮结束
        self._refresh_cache_stats()
        ring = getattr(self, "context_usage_ring", None)
        if not ring or limit <= 0:
            return
        if not from_api or token_count <= 0:
            # 本地估算统一使用会话快照，避免先绘制未校准的输入量再跳回校准后的值。
            QTimer.singleShot(0, self._refresh_context_usage_indicator)
            return
        percent = min(100, int((token_count / limit) * 100))

        # API 事件可能先于会话镜像更新，已在计算中的旧快照不能再覆盖它。
        if self.__dict__.get("_ctx_usage_inflight"):
            self._ctx_usage_gen += 1
            self._ctx_usage_pending = True
        self._ctx_usage_session_id = session.session_id
        compaction_state = dict(getattr(session, "compaction_state", {}) or {})
        normal_tokens = token_count
        compacted_tokens = 0
        if compaction_state.get("active"):
            compaction_cache = dict(getattr(session, "compaction_cache", {}) or {})
            summary_msg = compaction_cache.get("summary_message")
            if isinstance(summary_msg, dict):
                compacted_tokens = min(token_count, base_tokens.per_message_tokens(summary_msg))
                normal_tokens = max(0, token_count - compacted_tokens)

        ring.set_usage(
            percent,
            token_count,
            limit,
            compaction_state,
            normal_tokens,
            compacted_tokens,
            breakdown=getattr(ring, "_breakdown", None) or [],
            pruned_tokens=getattr(ring, "_pruned_tokens", 0),
        )
        # 卡片底部 token 显示与上下文圆环同步（同一 token_count）
        card = getattr(self, "_current_assistant_card", None)
        if card and not memory_governor._is_sip_deleted(card):
            card.set_meta_info(token_usage={"total": token_count, "live_limit": limit})
        # 后台补全各类用量占比。
        QTimer.singleShot(0, self._refresh_context_usage_indicator)

    def _on_skill_requested(self, method: str, params: dict):
        if getattr(self, "_is_destroyed", False):
            return
        result = self.backend.execute_skill(method, params)
        content = f"[Skill Result] {result}" if "error" not in result else f"[Skill Error] {result.get('error')}"
        # 确保 round_index 正确
        self._current_assistant_round_index = self._get_current_user_round_index()
        new_card = self._append_assistant_message(
            model_name=self._current_model_name,
            config_id=self._current_provider_name,
        )
        new_card.update_content(str(content))
        new_card.finish_streaming()
        if self._should_follow_bottom():
            self._scroll_to_bottom()

    def _hide_all_cards_for_question(self):
        """Question 卡片显示时，隐藏所有其他卡片（最高优先级）

        含 L2 状态层三卡：question 关闭后由 _restore_after_question_close
        按谓词重算恢复，因此这里的强制隐藏不会造成状态卡永久消失。
        """
        # 通过 CardManager 隐藏所有卡片
        for card_id in [
            "tool",
            "sub_agent",
            "model_config",
            "history",
            "settings",
            "memory",
            "provider_edit",
            "undo_delete",
            "message_queue",
            "permission",
        ]:
            self._card_manager.hide_card(card_id, self._window_id)

    def _restore_after_question_close(self):
        """Question 卡片关闭后，恢复非系统卡片的显示状态

        question 通过 _hide_all_cards 压制了 L2 状态层，这里按谓词重算恢复。
        L1 输入补全卡（command/file_mention）不参与谓词重算：它们的显隐由输入框
        的 / 与 @ 触发驱动，被压制即关闭，用户重新触发即可 —— 与原行为一致。
        """
        self._card_manager.refresh_layer(self._window_id, "status")

    def _set_bottom_input_visible(self, visible: bool) -> None:
        """提问卡 / 独占模式的输入区整区显隐：输入容器 + 工具条 + 发光层 + 发送按钮。

        发送按钮迁移后挂在主窗口（跨条带与输入区、避免被 strip 矩形裁剪），
        不随任何容器一起显隐，必须在这里单独同步，否则提问卡出现时它会孤零零悬着。
        """
        if hasattr(self, "_bottom_input_container"):
            self._bottom_input_container.setVisible(visible)
        if hasattr(self, "_bottom_toolbar_strip"):
            self._bottom_toolbar_strip.setVisible(visible)
        if hasattr(self, "_input_glow_underlay"):
            self._input_glow_underlay.setVisible(visible)
        send_btn = getattr(getattr(self, "input_area", None), "send_btn", None) if hasattr(self, "input_area") else None
        if send_btn is not None and send_btn.parent() is self:
            send_btn.setVisible(visible)

    def _on_question_asked(self, tool_call_id: str, questions: list, extra: dict = None):
        if getattr(self, "_is_destroyed", False):
            return
        self._ensure_question_floating_widget()
        self._set_ai_state("question")
        # 隐藏输入框 + 工具栏 + 胶囊发光层，让用户专注看问题
        # （工具栏是 self 的直接子控件，不在 _bottom_input_container 里，
        #  必须单独隐藏，否则会与提问卡片重叠）
        self._set_bottom_input_visible(False)
        self._question_tool_call_id = tool_call_id
        self._question_owner = (self._question_session_id(), tool_call_id)
        if not isinstance(questions, list):
            questions = []
        # 先填充内容再展开容器：否则 CardContainer._do_expand 在空内容上读 sizeHint
        # 算出错误高度并锁住，后续 updateGeometry + QTimer.singleShot 排在同一帧事件循环
        # 里竞争，sizeHint 可能仍是过期的，导致卡片偶尔不显示/被裁切（需手动 resize 兜底）
        #
        # 🛠️ 第二次调用（同轮多工具迭代）：_render_current → _recycle_options 会
        #   复用旧 option widgets + 创建新的 custom input widget，内部布局被大范围
        #   修改但 layout cache 没有 invalidate。_do_expand 读 sizeHint 时拿到过期
        #   值（0 或极小），容器跳过展开卡在 0 高度，直到 resize 触发完整 layout pass。
        #   显式 invalidate + updateGeometry 强制清除缓存，确保 _do_expand 读到
        #   正确高度。
        self._question_floating_widget.setUpdatesEnabled(False)
        self._question_floating_widget.show_question(questions)
        self._question_floating_widget.setUpdatesEnabled(True)
        # 🛠️ show_card 前强制容器 layout 同步刷新，确保 _do_expand 不读过期 sizeHint。
        # 使用 local variable 避免 layout() 返回 None 时崩溃。
        _ql = self._question_floating_widget.layout()
        if _ql is not None:
            _ql.invalidate()
        self._question_floating_widget.updateGeometry()
        self._card_manager.show_card("question", self._window_id)

        # 🛡️ 安全网：延迟 200ms 后重试展开容器（绕过拖拽检查，直接调 _do_expand）
        # 同时强制父级布局激活，确保容器被正确分配高度。
        QTimer.singleShot(200, self._bottom_card_container._do_expand)

        question_text = questions[0].get("question", "") if questions else ""
        self._notify_if_inactive("需要回答问题", question_text[:100])
        # 通知 question.control 订阅者：提问已弹出（含 tool_call_id 与题目列表）
        self._notify_question_event("asked", {"tool_call_id": tool_call_id, "questions": questions})

    def _on_question_page_changed(self, index: int, total: int):
        """提问卡翻页（每题独立计时的重置信号）"""
        self._notify_question_event("page", {"index": int(index), "total": int(total)})

    def _on_question_user_focus_changed(self, active: bool):
        """提问卡获得/失去用户焦点 → 超时策略插件据此暂停/恢复倒计时"""
        if getattr(self, "_is_destroyed", False):
            return
        self._notify_question_event("focus", {"active": bool(active)})

    # ══════════════════ question.control 能力（插件超时策略用） ══════════════════

    def _publish_request_activity(self, kind, summary="", call_id="", session=None):
        from ...dependencies import activity_feed

        manager = self.__dict__.get("session_manager")
        if session is None:
            if manager is None:
                return
            session = manager.get_current_session()
        if session is not None:
            activity_feed.publish(self._window_id, session, kind, summary, call_id)

    def _question_session_id(self) -> str:
        """窗口提问卡所属会话：优先 UI 绑定会话（_current_session_id 可能滞后）。"""
        try:
            sid = str(getattr(getattr(self, "backend", None), "selected_session_id", "") or "")
        except Exception:
            sid = ""
        return sid or str(getattr(self, "_current_session_id", "") or "")

    def _find_session_for_activity(self, session_id: str):
        """按 session_id 找会话对象（后台会话活动归属用）；找不到返 None。"""
        sid = str(session_id or "")
        if not sid:
            return None
        try:
            getter = getattr(getattr(self, "backend", None), "session_by_id", None)
            if callable(getter):
                session = getter(sid)
                if session is not None:
                    return session
        except Exception:  # noqa: BLE001
            pass
        manager = self.__dict__.get("session_manager")
        try:
            if manager is not None:
                for s in manager.get_all_sessions() or []:
                    if str(getattr(s, "session_id", "") or "") == sid:
                        return s
        except Exception:  # noqa: BLE001
            pass
        return None

    def _pending_question_since(self, session_id: str):
        """该会话挂起提问的单调时间戳（服务侧记录，提问发生时起点）。"""
        sid = str(session_id or "")
        if not sid:
            return None
        try:
            backend = getattr(self, "backend", None)
            snap = backend.session_snapshot(sid) if backend is not None else {}
            pending = (snap or {}).get("pending") or {}
            if str(pending.get("type") or "") == "question_requested":
                since = pending.get("since")
                if isinstance(since, (int, float)):
                    return float(since)
        except Exception:  # noqa: BLE001
            pass
        return None

    def _pending_question_snapshot(self, session_id: str) -> dict:
        """无前台提问卡会话（后台/未弹卡）的提问快照（取自服务挂起载荷）。"""
        sid = str(session_id or "")
        if not sid:
            return {}
        try:
            backend = getattr(self, "backend", None)
            snap = backend.session_snapshot(sid) if backend is not None else {}
        except Exception:  # noqa: BLE001
            return {}
        pending = (snap or {}).get("pending") or {}
        if str(pending.get("type") or "") != "question_requested":
            return {}
        questions = pending.get("questions") or []
        if not isinstance(questions, list):
            questions = []
        return {
            "questions": list(questions),
            "answers": {},
            "index": 0,
            "total": len(questions),
            "tool_call_id": str(pending.get("call_id") or ""),
        }

    def _on_service_question_lifecycle(self, session_id: str, payload: object) -> None:
        """会话级提问生命周期（含后台会话）→ 转发给 question.control 订阅者。

        后台会话不弹提问卡（_on_question_asked 不执行），此前只有切回前台才会
        发出 asked 并起倒计时。这里把服务层挂起/关闭事件统一转给订阅者。
        """
        if getattr(self, "_is_destroyed", False):
            return
        if not isinstance(payload, dict):
            return
        try:
            sid = str(session_id or payload.get("session_id") or "")
            event = str(payload.get("event") or "")
            if event == "asked":
                questions = payload.get("questions") or []
                self._notify_question_event(
                    "asked",
                    {
                        "session_id": sid,
                        "tool_call_id": str(payload.get("call_id") or ""),
                        "questions": list(questions) if isinstance(questions, list) else [],
                        "asked_at": payload.get("since"),
                    },
                )
            elif event == "closed":
                self._notify_question_event(
                    "closed",
                    {
                        "session_id": sid,
                        "tool_call_id": str(payload.get("call_id") or ""),
                        "reason": str(payload.get("reason") or ""),
                    },
                )
        except Exception as exc:  # noqa: BLE001 - 转发失败不得影响服务事件循环
            logger.debug(f"[Question] 会话提问生命周期转发失败: {exc}")

    def _notify_question_event(self, event: str, payload: dict) -> None:
        """向已订阅的插件广播提问生命周期事件（监听者异常不得影响主流程）

        ⚠️ 用 __dict__ 取监听者列表：测试桩以 __new__ 构造（不跑 Qt 基类 __init__），
        PyQt 包装对象上 hasattr/getattr 会抛 RuntimeError 而非 AttributeError。
        """
        payload = dict(payload or {})
        payload.setdefault("window_id", str(getattr(self, "_window_id", "") or ""))
        sid = str(payload.get("session_id") or "")
        if event == "asked":
            if not sid:
                sid = self._question_session_id()
                payload["session_id"] = sid
            if payload.get("asked_at") is None:
                since = self._pending_question_since(sid)
                if since is not None:
                    payload["asked_at"] = since
            questions = payload.get("questions") or []
            prompt = questions[0].get("question", "") if questions and isinstance(questions[0], dict) else ""
            if not sid or sid == self._question_session_id():
                self._publish_request_activity("question", prompt or "等待回答", payload.get("tool_call_id", ""))
            else:
                session = self._find_session_for_activity(sid)
                if session is not None:
                    self._publish_request_activity(
                        "question", prompt or "等待回答", payload.get("tool_call_id", ""), session=session
                    )
        elif event == "closed":
            if not sid:
                sid = self._question_session_id()
                payload["session_id"] = sid
            call_id = payload.get("tool_call_id", "") or self.__dict__.get("_question_tool_call_id") or ""
            if not sid or sid == self._question_session_id():
                self._publish_request_activity("question_closed", "提问已结束", call_id)
            else:
                session = self._find_session_for_activity(sid)
                if session is not None:
                    self._publish_request_activity("question_closed", "提问已结束", call_id, session=session)
        elif event in ("page", "focus") and not sid:
            payload["session_id"] = self._question_session_id()
        listeners = self.__dict__.get("_question_listeners") or []
        for callback in list(listeners):
            try:
                callback(event, payload)
            except Exception as e:  # noqa: BLE001 - 插件异常不得阻断提问卡
                logger.warning(f"[Question] 生命周期监听者异常 event={event}: {e}")

    def question_control_subscribe(self, callback) -> bool:
        """订阅提问生命周期（asked / page / closed）"""
        if not callable(callback):
            return False
        listeners = self.__dict__.setdefault("_question_listeners", [])
        if callback not in listeners:
            listeners.append(callback)
        return True

    def question_control_unsubscribe(self, callback) -> bool:
        listeners = self.__dict__.get("_question_listeners") or []
        try:
            listeners.remove(callback)
            return True
        except ValueError:
            return False

    def question_control_snapshot(self, session_id: str = "") -> dict:
        """提问快照（无参数=当前窗口卡；session_id 指定时可读后台会话挂起提问）"""
        sid = str(session_id or "")
        cur = self._question_session_id()
        if sid and sid != cur:
            return self._pending_question_snapshot(sid)
        widget = getattr(self, "_question_floating_widget", None)
        if widget is None or not self._question_tool_call_id:
            if sid:
                return self._pending_question_snapshot(sid)
            return {}
        try:
            snap = widget.snapshot()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Question] 快照读取失败: {e}")
            return {}
        snap["tool_call_id"] = self._question_tool_call_id
        return snap

    def question_control_answer(self, text: str, session_id: str = "") -> bool:
        """代用户提交答案（与用户点提交同一条收尾链；可按会话定向提交后台提问）"""
        sid = str(session_id or "")
        cur = self._question_session_id()
        if not sid or (sid == cur and self._question_tool_call_id):
            if not self._question_tool_call_id:
                return False
            return self._on_question_answered(str(text or ""))
        # 后台会话（或当前会话但卡未就绪）：直接提交给该会话引擎
        try:
            backend = getattr(self, "backend", None)
            snap = backend.session_snapshot(sid) if backend is not None else {}
            pending = (snap or {}).get("pending") or {}
        except Exception:  # noqa: BLE001
            pending = {}
        if str(pending.get("type") or "") != "question_requested":
            return False
        try:
            ok = self.backend.provide_question_answer(str(text or ""), session_id=sid)
        except Exception as e:  # noqa: BLE001 - 定向调用失败不能改投当前窗口
            logger.warning(f"[Question] 后台会话答案提交失败 session={sid[:8]}: {e}")
            return False
        return ok is not False

    def question_control_countdown(self, seconds: int) -> bool:
        """启动提问卡倒计时徽标（seconds <= 0 = 不显示）"""
        widget = getattr(self, "_question_floating_widget", None)
        if widget is None or not self._question_tool_call_id:
            return False
        widget.start_countdown(int(seconds or 0))
        return True

    def question_control_stop_countdown(self) -> bool:
        widget = getattr(self, "_question_floating_widget", None)
        if widget is None:
            return False
        widget.stop_countdown()
        return True

    def _on_question_answered(self, answer: str):
        return self._finish_question(answer, cancelled=False)

    def _on_question_cancelled(self):
        """用户关闭问题窗口时，返回空答案让大模型继续。"""
        return self._finish_question("", cancelled=True)

    def _finish_question(self, answer: str, *, cancelled: bool) -> bool:
        if getattr(self, "_is_destroyed", False) or not self._question_tool_call_id:
            return False
        # 关闭通知的监听者可以同步切换会话。先固定提问归属，通知后不能再清理新会话的卡片。
        call_id = self._question_tool_call_id
        sid = self._question_session_id()
        owner = self.__dict__.get("_question_owner")
        if not sid or (owner is not None and owner != (sid, call_id)):
            return False
        if not self.backend.provide_question_answer(answer, session_id=sid, call_id=call_id):
            return False
        # 每次展示都会重新创建归属元组。即使两题编号相同，也只关闭原来的那一张。
        new_owner = self.__dict__.get("_question_owner")
        if (
            self._question_session_id() != sid
            or self._question_tool_call_id not in (call_id, None)
            or (new_owner is not None and new_owner is not owner)
        ):
            return True
        self._question_tool_call_id = None
        self.__dict__.pop("_question_owner", None)
        self._card_manager.hide_card("question", self._window_id)
        if self.__dict__.get("_pending_permission_id"):
            return True
        # 回传时引擎可能已同步结束或报错。收卡不能覆盖此时的终态。
        state = self.__dict__.get("_ai_state", "question")
        if state == "question" or (cancelled and state == "streaming"):
            self._set_ai_state("idle" if cancelled else "streaming")
        self._set_bottom_input_visible(True)
        self._restore_after_question_close()
        self._focus_input_if_active()
        self._notify_question_event(
            "closed",
            {"reason": "cancelled" if cancelled else "answered", "session_id": sid, "tool_call_id": call_id},
        )
        return True

    def _on_question_preview_requested(self, payload: object):
        """显示权限请求的完整工具参数预览。"""
        if getattr(self, "_is_destroyed", False):
            return
        if not isinstance(payload, dict):
            return

        try:
            from ...utils.diff_html import ToolPayloadHtmlGenerator

            html = ToolPayloadHtmlGenerator.generate_html_report(
                tool_name=payload.get("tool_name", ""),
                tool_call_id=payload.get("tool_call_id", ""),
                arguments=payload.get("arguments") or {},
            )
            show_html_preview(self, html, title="工具调用参数预览")
        except Exception as e:
            logger.error(f"[Permission] Preview error: {e}")
            _bottom_notice(self, InfoBar.error, "预览失败", str(e), duration=3000)

    def _on_agent_switched(self, agent_name: str):
        """TODO: 实现智能体切换时的状态同步"""
        if getattr(self, "_is_destroyed", False):
            return
        pass

    def _classify_permission_source(self, tool_name, arguments, workdir=None):
        from ...dependencies import approval_review

        return approval_review.classify_permission_source(tool_name, arguments, workdir)

    def _grade_permission_risk(self, tool_name, arguments, source):
        from ...dependencies import approval_review

        return approval_review.grade_permission_risk(tool_name, arguments, source)

    def _build_permission_impact(self, tool_name, arguments, workdir=None):
        from ...dependencies import approval_review

        return approval_review.build_permission_impact(tool_name, arguments, workdir)

    def _on_permission_decided(self, decision: str, remember: str, reason: str):
        """审批卡的决策落点：结构化回传，无文本标签反解析

        要求 1（阻断）：tool_call_id 由宿主自持，不从 worker 反查——worker 可能
        已结束（_current_worker 置 None）或 pending 已被 cancel() 清空，反查会
        命中错配 id 导致静默丢弃 + worker 永久阻塞。id 读完立即清空防重放。
        要求 2（阻断）：engine 未就绪时必须给出可见反馈，不得让用户点击凭空消失。
        """
        if getattr(self, "_is_destroyed", False):
            return
        tool_call_id = self._pending_permission_id
        self._pending_permission_id = None
        self._pending_permission_tool = None
        self._dismiss_permission_card()
        if not tool_call_id:
            # 无待决 id：可能是重复信号/已过期，按 deny 语义处理（不静默 allow）
            logger.warning(f"[Permission] 决策无对应 tool_call_id，忽略: decision={decision}")
            self._restore_after_permission_close()
            return
        delivered = False
        try:
            delivered = bool(self.backend.decide_tool_permission(tool_call_id, decision, remember, reason))
        except Exception as e:  # noqa: BLE001 - 回传异常不应让 UI 卡住
            logger.error(f"[Permission] 决策回传异常 id={tool_call_id}: {e}")
            self._notify_permission_decision_lost(tool_call_id, decision)
            self._restore_after_permission_close()
            return
        if not delivered:
            # 门面返回 False = engine 未就绪，决策未送出（要求 2 / S6）
            logger.warning(f"[Permission] 决策未送达（engine 未就绪）id={tool_call_id} decision={decision}")
            self._notify_permission_decision_lost(tool_call_id, decision)
        self._restore_after_permission_close()

    def _notify_permission_decision_lost(self, tool_call_id: str, decision: str) -> None:
        """决策可能未送达时的可见反馈（避免用户以为点成功、实际对话卡死）"""
        # parent 求值单独 try：`self.window()` 在某些构造期/桩环境可能不可用，
        # 但提示本身不能因此丢失（提示是要求 2 的唯一可见反馈手段）
        try:
            parent = TabManagerWindow.get_instance() or self.window()
        except Exception:  # noqa: BLE001
            parent = None
        try:
            InfoBar.warning(
                "审批未送达",
                f"对话引擎当前不可用，本次「{decision}」决策可能未生效。若对话无响应，请点停止后重试。",
                duration=5000,
                parent=parent,
                position=InfoBarPosition.BOTTOM,
            )
        except Exception as e:  # noqa: BLE001 - 提示失败不能影响收尾
            logger.debug(f"[Permission] 决策未送达提示失败: {e}")

    def _on_permission_cancelled(self):
        """审批卡被关闭（Esc/关闭按钮）→ 按 deny 处理（安全默认）"""
        if getattr(self, "_is_destroyed", False):
            return
        tool_call_id = self._pending_permission_id
        self._pending_permission_id = None
        self._pending_permission_tool = None
        self._dismiss_permission_card()
        if tool_call_id:
            try:
                self.backend.decide_tool_permission(tool_call_id, "deny", "", "")
            except Exception as e:  # noqa: BLE001
                logger.error(f"[Permission] 取消回传异常 id={tool_call_id}: {e}")
        self._restore_after_permission_close()

    def _dismiss_permission_card(self) -> None:
        """收起审批卡（幂等：未创建/未显示时 no-op）"""
        manual_id = self.__dict__.pop("_manual_permission_id", "")
        if manual_id:
            self._publish_request_activity("permission_closed", "审批已结束", manual_id)
        if getattr(self, "_permission_floating_widget", None) is not None:
            self._card_manager.hide_card("permission", self._window_id)
            self._permission_floating_widget.clear()

    def _restore_after_permission_close(self) -> None:
        """只在引擎尚未打开下一张交互卡时恢复输入区。"""
        if self._pending_permission_id or self._question_tool_call_id:
            return
        if self.__dict__.get("_ai_state", "question") == "question":
            self._set_ai_state("streaming")
        self._set_bottom_input_visible(True)
        self._restore_after_question_close()
        self._focus_input_if_active()

    def _dismiss_pending_overlay_cards(self) -> None:
        """收起所有"等待用户输入"的浮动卡（幂等）

        缺陷 3 共性修复：流结束/流取消/引擎错误三条路径原先都不处理卡片，
        导致用户在审批或提问等待中点停止后，卡片残留、输入区继续隐藏，
        界面卡在一个已失效的请求上，只能靠切换/新建会话脱困。
        """
        if getattr(self, "_is_destroyed", False):
            return
        changed = False
        if getattr(self, "_question_floating_widget", None) is not None and (
            self._question_floating_widget.isVisible() or self._question_tool_call_id
        ):
            self._question_floating_widget.clear()
            self._question_tool_call_id = None
            self.__dict__.pop("_question_owner", None)
            changed = True
            # 不在此发 question closed：切会话只收起卡片，会话级提问仍挂起，
            # 生命周期由统一服务（回答/停止/结束/遗忘）驱动。
        if getattr(self, "_pending_permission_id", None) or (
            getattr(self, "_permission_floating_widget", None) is not None
            and self._permission_floating_widget.isVisible()
        ):
            self._pending_permission_id = None
            self._pending_permission_tool = None
            if getattr(self, "_permission_floating_widget", None) is not None:
                self._permission_floating_widget.clear()
            changed = True
        manual_id = self.__dict__.pop("_manual_permission_id", "")
        if manual_id:
            self._publish_request_activity("permission_closed", "审批已结束", manual_id)
        if changed:
            self._card_manager.hide_card("question", self._window_id)
            self._card_manager.hide_card("permission", self._window_id)
            self._set_bottom_input_visible(True)
            logger.info("[Permission] 已收起待输入浮动卡（流结束/取消/错误路径）")

    def _on_permission_approval_requested(self, tool_call_id: str, tool_name: str, arguments: dict):
        if getattr(self, "_is_destroyed", False):
            return
        sid = str(getattr(self, "_current_session_id", "") or "")
        read = getattr(self.backend, "approval_state", None)
        state = read(sid, tool_call_id) if callable(read) else {}
        if state and not state["manual"]:
            self._pending_permission_id = tool_call_id
            self._notify_ai_review_started(tool_name)
            return
        workdir = state.get("workdir", "") if state else ""
        if not workdir and sid:
            workdir = self.backend.get_session_workdir(sid)
        self._show_permission_card(tool_call_id, tool_name, arguments, workdir, extra_note=state.get("note", ""))
        widget = getattr(self, "_permission_floating_widget", None)
        if widget is not None and state.get("remaining"):
            widget.start_countdown(state["remaining"])

    def _show_permission_card(
        self, tool_call_id: str, tool_name: str, arguments: dict, workdir: str, extra_note: str = ""
    ):
        """弹出人工审批卡（原 _on_permission_approval_requested 主体，UI 分流后复用）"""
        self._ensure_permission_approval_widget()
        # 🛠️ 与 _on_question_asked 对齐：必须先切到 question 状态。
        # ⚠ 三合一契约（勿删勿改语义）：① TabPanel 边框 question 动画
        self._set_ai_state("question")
        # 宿主自持待决 id（要求 1）：决策到达时不再从 worker 反查
        self._pending_permission_id = tool_call_id
        # 供人工审批快照和通知复用
        self._pending_permission_tool = {"tool_name": tool_name, "arguments": dict(arguments or {}), "workdir": workdir}
        # 隐藏输入框 + 工具栏 + 胶囊发光层，让用户专注看审批
        self._set_bottom_input_visible(False)
        # 多 Tab 场景下切走窗口也能知道本窗口在等审批
        self._notify_if_inactive("需要授权", f"工具 {tool_name} 等待你的确认")

        source, source_text = self._classify_permission_source(tool_name, arguments, workdir=workdir or None)
        # extra_note（AI 审核失败原因）不再拼进来源文案：混排后用户看不到
        # 「背后刚发生过一次失败」，改为独立高亮行（卡片 _build_review_note）
        risk = self._grade_permission_risk(tool_name, arguments, source)
        impact = self._build_permission_impact(tool_name, arguments, workdir=workdir or None)

        widget = self._permission_floating_widget
        # 先填充内容再展开容器：见 _on_question_asked 同源 bug 注释
        widget.setUpdatesEnabled(False)
        try:
            widget.show_request(
                tool_name=tool_name,
                arguments=arguments or {},
                source=source,
                source_text=source_text,
                risk=risk,
                workdir=workdir,
                impact=impact,
                preview_payload={
                    "tool_name": tool_name,
                    "tool_call_id": tool_call_id,
                    "arguments": arguments or {},
                },
                review_note=extra_note,
            )
        except Exception as e:
            widget.setUpdatesEnabled(True)
            logger.error(f"[Permission] Approval error: {e}")
            self.backend.deny_tool_permission(tool_call_id)
            self._pending_permission_id = None
            self._pending_permission_tool = None
            # 缺陷 1：异常分支必须同时恢复输入区与卡片层，
            # 否则构建审批卡抛异常会导致输入区永久隐藏
            self._set_bottom_input_visible(True)
            self._restore_after_question_close()
            return
        widget.setUpdatesEnabled(True)
        # 🛠️ 同 _on_question_asked 的 layout cache invalidate，防止第二次审批请求
        # 时 _do_expand 读到过期 sizeHint 导致卡片不显示
        _pl = widget.layout()
        if _pl is not None:
            _pl.invalidate()
        widget.updateGeometry()
        self._card_manager.show_card("permission", self._window_id)
        self._manual_permission_id = tool_call_id
        self._publish_request_activity("permission", f"{tool_name} 等待授权", tool_call_id)

        # 🛡️ 同 _on_question_asked 的安全网：延迟重试展开容器（绕过拖拽检查）
        QTimer.singleShot(200, self._bottom_card_container._do_expand)

    # ══════════════════ AI 审核 / 审批超时 ══════════════════

    def _notify_ai_review_started(self, tool_name: str) -> None:
        try:
            parent = TabManagerWindow.get_instance() or self.window()
        except Exception:  # noqa: BLE001
            parent = None
        try:
            InfoBar.info(
                "AI 审核中",
                f"工具 {tool_name} 正由审核模型判定，最长约 1 分钟；超时或失败将自动回落人工审批。",
                duration=8000,
                parent=parent,
                position=InfoBarPosition.BOTTOM,
            )
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Permission] AI 审核提示失败: {e}")

    def _notify_ai_review_result(self, decision: str, reason: str) -> None:
        try:
            parent = TabManagerWindow.get_instance() or self.window()
        except Exception:  # noqa: BLE001
            parent = None
        try:
            if decision == "allow":
                InfoBar.success(
                    "AI 审核放行",
                    reason or "审核模型判定可以放行。",
                    duration=4000,
                    parent=parent,
                    position=InfoBarPosition.BOTTOM,
                )
            else:
                InfoBar.warning(
                    "AI 审核拒绝",
                    reason or "审核模型判定不予放行。",
                    duration=5000,
                    parent=parent,
                    position=InfoBarPosition.BOTTOM,
                )
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Permission] AI 审核结果提示失败: {e}")

    def _publish_title_request(self, session=None, *, session_id: str = ""):
        """判定该不该生成标题；短输入直接提交，其余发事件让插件生成。

        宿主拥有全部守卫：user_edited_title / 已有真实标题 / 首条真实用户消息 /
        ≤10 字短输入。插件只负责生成文本。

        ⚠️ 判据是「标题仍为占位」而不是「用户消息恰好 1 条」：标题生成异步，
        首轮触发可能因切会话/发送失败被错过，或首条消息没有正文（纯图片/附件）。
        只要标题还是占位，后续发送继续尝试即可补上；在途去重由生成插件的
        (window_id, session_id) inflight 负责，提交成功后 topic_summary 非占位即停。

        临时会话（is_temp）不例外：标题只刷 UI 不落库，由
        ``session.title.commit`` 的 is_temp 分支处理。
        """
        from ...dependencies import chat_session, event_bus

        # 定向会话优先（异步提交回执期间用户可能已切会话/新建草稿页）
        if session is None:
            session = self.session_manager.get_current_session()
        if session is None or getattr(session, "user_edited_title", False):
            return
        sid = str(session_id or getattr(session, "session_id", "") or "")
        if session_id and str(getattr(session, "session_id", "") or "") != sid:
            return
        # ⚠️ 不能用「topic_summary 非空」判已有标题：新建会话的 topic_summary
        # 初始化为 name 占位（"对话 MM-DD HH:MM"），非空判据会把每个新会话都
        # 当成已有标题直接 return，标题生成永不触发。
        if not chat_session.is_default_title(getattr(session, "topic_summary", "")):
            return
        user_messages = [
            m
            for m in session.messages
            if m.get("role") == "user"
            and (not m.get("_hook_event") or m.get("_hook_event") in _TITLE_TRIGGER_HOOK_EVENTS)
        ]
        if not user_messages:
            return
        first_text = ""
        for m in user_messages:
            content = m.get("content", "")
            if isinstance(content, list):
                content = "\n".join(
                    str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text"
                )
            text = str(content).strip()
            if not text or text.startswith("📨 **来自"):
                continue
            first_text = text
            break
        # 整段会话还没有任何正文（纯图片/纯附件）：用占位标题直接提交，
        # 不浪费模型调用（生成插件拿到的 messages 也没有可读上下文）。
        # 首条纯图片但后续有文字时，上面循环会取到最早的文字消息做来源。
        attachment_only = not first_text
        if attachment_only:
            first_text = _title_placeholder_for_message(user_messages[0])
            if not first_text:
                return
        # 斜杠命令/技能前缀只是触发词，不是对话主题：生成失败时 fallback 原样
        # 进标题栏（实测出现标题 = "/plugin-creator"）。剥掉命令 token；纯命令
        # 无参数时退回命令名本身（去斜杠）。消息本体保持原样传给插件。
        title_source = first_text
        if not attachment_only and title_source.startswith("/"):
            parts = title_source[1:].split(maxsplit=1)
            title_source = (parts[1] if len(parts) > 1 else title_source[1:]).strip()
        if not title_source:
            return
        window_id = str(getattr(self, "_window_id", "") or "")
        if attachment_only or len(title_source) <= 10:
            backend = getattr(self, "backend", None)
            if isinstance(backend, SessionClient) and display_state(backend, sid):
                # 短标题在执行端一次校验、落盘和改名。迟到的回执不得覆盖手改标题或切换后的窗口。
                def applied(ok, error=None, queued=False):
                    if error:
                        logger.warning(f"[Title] 自动标题提交失败: {error}")
                    if not ok or getattr(self, "_is_destroyed", False):
                        return
                    if sid == self._current_session_id and not session.user_edited_title:
                        self.title_edit.setText(self._get_session_display_title(session))
                        self._sync_dialog_title()
                    self._notify_history_data_changed()

                backend.commit_generated_title(sid, title_source, applied)
                return
            from ...dependencies import extensions_capabilities

            pool = extensions_capabilities.pool_for("qt_frontend", surface="ui", host=self)
            commit = pool.get("session.title.commit") if pool else None
            if callable(commit):
                try:
                    commit(window_id, title_source, session_id=sid)
                except TypeError:  # 旧签名兼容
                    commit(window_id, title_source)
            return
        event_bus().publish(
            "title.request",
            window_id=window_id,
            session_id=sid,
            messages=list(session.messages),
            fallback=title_source[:_TITLE_FALLBACK_MAX_CHARS],
        )
