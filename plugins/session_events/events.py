# plugins/session_events/events.py
"""统一会话事件词汇。

会话运行时（SessionRuntime / 运行时 / 引擎）向订阅者发布的事件类型。
与现有 ChatBackend 信号名保持语义对齐，但统一为 ``session_id + event dict`` 通道，
由 ``ConversationService`` 分配单调 seq 后分发。
"""

from __future__ import annotations

# 归档、删除或丢弃临时会话后通过 UIEventBus 通知插件释放会话资源。
SESSION_REMOVED = "session_removed"

# ── run 生命周期 ──
RUN_STARTED = "run_started"
RUN_FINISHED = "run_finished"  # payload: {"ok": bool, "error": str}
RUN_STOPPED = "run_stopped"  # 用户停止 / 取消

# ── 流式内容 ──
STREAM_STARTED = "stream_started"
OUTPUT_PHASE_FINISHED = "output_phase_finished"  # payload: {"phase": str}
STREAM_CHUNK = "stream_chunk"  # payload: {"text": str}
REASONING = "reasoning"  # payload: {"text": str}

# ── 工具 ──
TOOL_STARTED = "tool_started"  # payload: {"call_id", "name", "arguments"}
TOOL_FINISHED = "tool_finished"  # payload: {"call_id", "name", "result"}

# ── 等待用户（活动表 waiting_answer）──
PERMISSION_REQUESTED = "permission_requested"  # payload: {"call_id", "name", "arguments"}
PERMISSION_DECIDED = "permission_decided"  # payload: {"call_id", "approved": bool}
QUESTION_REQUESTED = "question_requested"  # payload: {"question": str}
QUESTION_ANSWERED = "question_answered"  # payload: {"answer": str}

# ── 其它 ──
ERROR = "error"  # payload: {"message": str}
MESSAGES_UPDATED = "messages_updated"
SUBAGENT_MAIL_DELIVERED = "subagent_mail_delivered"  # payload: delivery_id, mail, pending?
SUBAGENT_MAIL_UPDATED = "subagent_mail_updated"  # 同一 delivery_id 的答复状态，非新来信
CONTEXT_UPDATED = "context_updated"  # token_count, limit, from_api
CONTEXT_ACTIVITY = "context_activity"  # kind, model, trigger 和压缩统计

# 活动表订阅方（活动会话条 / 历史页角标）使用的事件类型
ACTIVITY_CHANGED = "activity_changed"
