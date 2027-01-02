"""生成独立会话视图，并在合并前判定 Worker 消息是否仍属于有效轮次。"""

from ..core.conversation.chat_session import ChatSession, is_default_title
from ..core.conversation.message_content import counts_as_session_input
from ..core.conversation.message_merge import merge_worker_messages


def branch_preview(messages):
    view = ChatSession()
    view.messages = messages
    return view


def from_record(session_record, messages, title=None):
    session_id = session_record.get("session_id")
    title = title or session_record.get("name") or "历史对话"

    # ⚠️ API 权威上下文占用值必须透传（旧实现漏传 → 加载后 last_api_prompt_tokens
    # 恒为 0，圆环/卡片只能退回本地重新估算，与 API 真实值差出几倍）。
    return ChatSession.from_dict(
        {
            **session_record,
            "session_id": session_id,
            "name": title,
            "messages": messages,
            "topic_summary": title,
            "compaction_state": session_record.get("compaction_state", {}),
            "compaction_cache": session_record.get("compaction_cache", {}),
            "system_prompt": session_record.get("system_prompt", "") or "",
            "context_usage": session_record.get("context_usage", 0),
            "last_api_prompt_tokens": session_record.get("last_api_prompt_tokens", 0),
            "last_api_message_count": session_record.get("last_api_message_count", 0),
            # None 表示"未知"（老记录），按来自 API 处理
            "last_api_prompt_from_usage": session_record.get("last_api_prompt_from_usage", None),
            "token_calibration": session_record.get("token_calibration", 0),
            "token_calibration_model": session_record.get("token_calibration_model", "") or "",
            "metadata": {
                **(session_record.get("metadata", {}) or {}),
                **(
                    {"worktree_path": session_record.get("worktree_path")}
                    if session_record.get("worktree_path")
                    else {}
                ),
            },
            "originating_project": (
                session_record.get("originating_project") or session_record.get("project") or ""
            ),
        }
    )


def count_inputs(messages):
    return sum(map(counts_as_session_input, messages))


def contains_input(messages, text):
    for message in messages:
        if not counts_as_session_input(message):
            continue
        content = message.get("content", "")
        if isinstance(content, str) and content == text:
            return True
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "text" and part.get("text") == text for part in content
        ):
            return True
    return False


def accepts_snapshot(incoming, current, *, guarded, resubmitted, text):
    """旧 finalize 可先清除截断标记，所以重发状态也必须独立复核。"""
    if not resubmitted:
        return not guarded
    before, after = count_inputs(current), count_inputs(incoming)
    if after != before:
        return after < before
    return text is None or contains_input(incoming, text)


def merge(incoming, current):
    return merge_worker_messages(incoming, current)


def default_title(text):
    return is_default_title(text)
