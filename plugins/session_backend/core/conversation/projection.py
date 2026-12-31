"""把后台正在生成的一轮投影为可渲染的消息。"""


def _display_snapshot(worker, session):
    """运行时桥在同一把锁内读取三类内容。兼容旧引擎时没有排队进度。"""
    if callable(getattr(type(worker), "display_snapshot", None)):
        base, text, reasoning, units = worker.display_snapshot()
        return base or list(getattr(session, "messages", None) or []), text, reasoning, units

    # worker 线程的会话副本先于 messages_updated 队列信号更新（切回瞬间信号
    # 可能还在队列里未合并进 session.messages），优先取它才能拿到最新工具轮次。
    worker_messages = getattr(worker, "_current_session_messages", None)
    if isinstance(worker_messages, list) and worker_messages:
        base = list(worker_messages)
    else:
        base = list(getattr(session, "messages", None) or [])
    # 当前 API 调用的最新内容（worker 线程状态）
    blocks = getattr(worker, "_response_content_blocks", None)
    text_parts = []
    if isinstance(blocks, list):
        for b in blocks:
            if isinstance(b, dict) and b.get("type") == "text":
                t = str(b.get("text", "") or "")
                if t:
                    text_parts.append(t)
    # 运行时桥把尚未进入完整 assistant 消息的增量保存在 _partial。
    partial_text = getattr(worker, "_partial", "")
    text = "".join(text_parts) or (partial_text if isinstance(partial_text, str) else "")
    reasoning = ""
    get_rc = getattr(worker, "_get_reasoning_content", None)
    if callable(get_rc):
        try:
            rc = get_rc()
        except Exception:  # noqa: BLE001 - worker 状态读取失败按无 reasoning 处理
            rc = ""
        if isinstance(rc, str):
            reasoning = rc
    return base, text, reasoning, 0


def current_round(worker, session=None, *, phase_chars=None) -> list:
    """取 worker 当前轮的完整消息：已完成工具轮次 + 当前 API 调用的 partial。"""
    from datetime import datetime

    from .message_content import _is_hook_injected_team_mail, _is_hook_message

    base, text, reasoning, units = _display_snapshot(worker, session)
    if phase_chars is not None:
        phase_chars.update(text=len(text), reasoning=len(reasoning), units=units)
    if reasoning or text:
        # 去掉尾部 _partial：内容由 worker 当前 API 调用状态重建（更实时）
        while base and isinstance(base[-1], dict) and base[-1].get("_partial"):
            base.pop()
    # 当前轮 = 最后一个可见 user 消息（或流式 TeamMail 边界）之后
    start = 0
    for i in range(len(base) - 1, -1, -1):
        m = base[i]
        if (
            isinstance(m, dict)
            and m.get("role") == "user"
            and (not _is_hook_message(m) or _is_hook_injected_team_mail(m))
        ):
            if _is_hook_injected_team_mail(m):
                # 相邻来信共用一段回复。交给历史投影决定前导引用和上一段之间的边界。
                start = i
                while start and _is_hook_message(base[start - 1]):
                    start -= 1
            else:
                start = i + 1
            break
    round_messages = [m for m in base[start:] if isinstance(m, dict)]
    if reasoning or text:
        partial = {
            "role": "assistant",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if reasoning:
            partial["reasoning_content"] = reasoning
        if text:
            partial["content"] = text
        round_messages.append(partial)
    # 一次用户输入可能包含多次子代理唤醒，切回时只补当前回复。
    # 与冷启动使用相同的引用投影，避免纯文本补水擦掉工具之间的来信。
    from .message_content import group_messages_for_display
    from .subagent_quote import QUOTE_HOOK_EVENTS

    if any(
        m.get("_subagent_mail") or m.get("_hook_event") in QUOTE_HOOK_EVENTS or _is_hook_injected_team_mail(m)
        for m in round_messages
    ):
        batches = group_messages_for_display(round_messages, consolidated=True)
        return batches[-1] if batches else []
    return round_messages
