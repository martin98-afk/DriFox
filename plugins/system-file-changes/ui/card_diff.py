"""模型回复右键查看回合差异及历史会话回退。"""

from typing import List

from loguru import logger
from app.plugins.sdk import InfoBar, InfoBarPosition

from app.core.conversation.message_content import consolidate_messages, find_turn_index, get_user_round_ranges
from app.plugins.sdk import TabManagerWindow
from app.widgets.ui_helpers import (
    collect_operations_for_round,
    collect_tool_call_ids,
    generate_multi_file_diff_html,
    get_round_message_indices,
    show_diff_viewer,
)


def find_card_round(session, card) -> int | None:
    """用稳定的提问 ID 或消息时间戳定位历史卡片所在回合。"""
    turn_id = getattr(card, "_turn_id", None)
    if isinstance(turn_id, str) and turn_id:
        return find_turn_index(consolidate_messages(session.messages), turn_id)
    src = getattr(card, "_source_message", None)
    if not isinstance(src, dict):
        return None

    canonical = consolidate_messages(session.messages)
    if not canonical:
        return None

    msg_idx = None
    # 对象身份：卡片 source_message 与 canonical 共享同一批 dict（consolidate
    # 缓存浅拷贝），命中即绝对正确。缓存被重建时退回 ts_ms / 时间戳。
    for i, m in enumerate(canonical):
        if m is src:
            msg_idx = i
            break
    ts_ms = src.get("ts_ms")
    if msg_idx is None and ts_ms is not None:
        hit = [i for i, m in enumerate(canonical) if m.get("ts_ms") == ts_ms]
        if len(hit) == 1:
            msg_idx = hit[0]
    if msg_idx is None:
        ts = str(src.get("timestamp") or "").strip()
        if ts:
            hit = [i for i, m in enumerate(canonical) if str(m.get("timestamp") or "").strip() == ts]
            if len(hit) == 1:
                msg_idx = hit[0]
    if msg_idx is None:
        return None

    for round_idx, (start, end) in enumerate(get_user_round_ranges(canonical, consolidated=True)):
        if start <= msg_idx < end:
            return round_idx
    return None


def open_card_diff(context):
    card = context.get("card")
    if card is None or not (host := card._resolve_footer_host()):
        return False
    if panel := card.get_inline_panel("file-changes"):
        panel.view_changes()
        return False
    session = host.session_manager.get_current_session()
    if session:
        index = find_card_round(session, card)
        if index is None and card._turn_id:
            return False
        if index is None:
            index = card._round_index
        _on_card_diff_requested(
            host, index if index is not None else -1, card._message_index if card._message_index is not None else -1
        )
    return False


def _show_diff_from_messages_in_round(host, session, round_index: int, call_ids: List[str]) -> bool:
    """从 round 范围内 tool 消息提取内嵌 diff 并展示（file_recorder call_id 不匹配时的 fallback）

    团队/subagent 场景：主消息 tool_call_id = subagent_para 派发 id，
    子智能体执行工具（write/edit）时的 call_id 是子智能体自己的工具调用 id，
    两者不匹配 → file_recorder 按 (session_id, call_id) 精确查询匹配不到 →
    collect_operations_for_round 返回空 → 卡片差异误报"没有差异"。

    此方法遍历 round 范围内 tool 消息提取内嵌 `diff` 字段（多 call_id 匹配），
    生成合并 HTML 报告展示。直接工具调用（非 subagent）的 tool 消息也带
    diff 字段，故普通会话的备份缺失场景同样受益。

    Args:
        session: 当前会话
        round_index: 用户回合索引
        call_ids: 该 round 范围内的 tool_call_id 列表

    Returns:
        True 找到并展示了内嵌 diff；False 无内嵌 diff
    """
    from app.utils.diff_html import DiffHtmlGenerator

    start_idx, end_idx = get_round_message_indices(session, round_index)
    if start_idx is None:
        return False

    canonical = consolidate_messages(session.messages)
    call_ids_set = set(call_ids or [])
    diff_parts: List[str] = []

    for i in range(start_idx, min(end_idx, len(canonical))):
        msg = canonical[i]
        if msg.get("role") != "tool":
            continue
        # 匹配 round 内任一 call_id（含 content 字符串格式中的 tool_call_id）
        tid = msg.get("tool_call_id", "")
        content = msg.get("content", "")
        matched = False
        if tid and tid in call_ids_set:
            matched = True
        elif isinstance(content, str):
            for cid in call_ids_set:
                if f"tool_call_id: {cid}" in content:
                    matched = True
                    break
        if not matched:
            continue
        diff_content = msg.get("diff")
        if not diff_content:
            continue
        # 🆕 review#30-#1：normalize_message（message_content.py L748）把任何
        # dict/list diff 序列化为 Python repr 字符串
        # （normalized["diff"] = str(message.get("diff"))），故 canonical 消息的
        # diff 恒为 str，直接 isinstance(dict/list) 分支不可达（此前实现陷阱）。
        # 为兼容未来工具/worker 产出 dict/list diff（避免 repr 垃圾串塞进
        # generate_html_report 产出空白 diff 视图、短路方案 C 会话级真实 diff），
        # 对 repr 字符串尝试 ast.literal_eval 恢复：解析出 dict 则取其 "diff" 键值、
        # 解析出 list 则逐项拼接；解析失败（纯字符串 diff，真实现状）保持原样。
        # literal_eval 只解析字面量（str/dict/list/tuple/数字/None），不执行代码，无注入风险。
        _candidate = str(diff_content)
        if _candidate.startswith(("{", "[")):
            try:
                import ast as _ast

                _parsed = _ast.literal_eval(_candidate)
                if isinstance(_parsed, dict) and _parsed.get("diff"):
                    _candidate = str(_parsed.get("diff"))
                elif isinstance(_parsed, list):
                    _candidate = "\n".join(str(x) for x in _parsed if x)
            except ValueError, SyntaxError:
                pass  # 非字面量 repr，保持原样
        diff_parts.append(_candidate)

    if not diff_parts:
        return False

    try:
        combined = "\n".join(diff_parts)
        html = DiffHtmlGenerator.generate_html_report(combined, "")
        show_diff_viewer(host, html)
        return True
    except Exception as e:
        logger.error(f"[LLMChatter] 消息内嵌 diff（round 范围）显示失败: {e}")
        return False


def _on_card_diff_requested(host, round_index: int, message_index: int = -1):
    """
    处理卡片级差异对比请求，汇总一次对话中所有工具调用的文件修改。

    Args:
        round_index: 用户回合索引
        message_index: 消息在 _message_batch 中的索引（用于 fallback）
    """
    if round_index < 0 and message_index < 0:
        return

    session = host.session_manager.get_current_session()
    if not session:
        return

    # 验证 round_index 是否有效，如果无效则尝试从 message_index 重新计算
    canonical_messages = consolidate_messages(session.messages)
    round_ranges = get_user_round_ranges(canonical_messages)
    if round_index < 0 or round_index >= len(round_ranges):
        logger.debug(f"[card-diff] round_index={round_index} out of range ({len(round_ranges)}), recomputing")
        round_index = -1

    if round_index < 0 and 0 <= message_index < len(host._message_batch):
        round_index = host._get_user_round_index_for_batch_index(message_index)

    if round_index < 0 or round_index >= len(round_ranges):
        logger.warning("[card-diff] cannot determine valid round_index")
        return

    session_id = session.session_id
    logger.debug(
        f"[card-diff] requested round_index={round_index}, session_id={session_id}, msg_count={len(session.messages)}"
    )

    # 检查是否有 file_recorder
    if not host.backend.tool_executor or not host.backend.file_recorder:
        logger.warning("[LLMChatter] file_recorder 未初始化")
        return

    try:
        # 获取该 round 范围内的所有 tool_call_id
        all_call_ids = collect_tool_call_ids(canonical_messages, *round_ranges[round_index])
        logger.debug(f"[card-diff] found call_ids: {all_call_ids}")

        if not all_call_ids:
            InfoBar.warning(
                "无差异信息",
                "此对话没有修改任何文件",
                duration=3000,
                parent=TabManagerWindow.get_instance() or host.window(),
                position=InfoBarPosition.BOTTOM,
            )
            return

        # 使用辅助函数收集所有工具的文件操作
        all_operations = collect_operations_for_round(host.backend.file_recorder, session_id, all_call_ids)

        if not all_operations:
            # 🆕 方案 A：file_recorder 按 (session_id, call_id) 精确查询匹配不到
            # （团队/subagent 场景 call_id 漂移）→ 回退到 round 范围内消息内嵌
            # diff 字段（subagent_worker 写回的 tool 消息 / 直接工具调用消息都带 diff）。
            if _show_diff_from_messages_in_round(host, session, round_index, all_call_ids):
                return
            # 🆕 方案 C：兜底引导——不再单纯误报"没有差异"。
            # 展示会话级 diff 汇总（get_all_operations_for_session 按 session 全量查
            # 不受 call_id 漂移影响），并提示用户可点工具运行框查看单工具差异。
            session_ops = []
            try:
                session_ops = host.backend.file_recorder.get_all_operations_for_session(session_id)
            except Exception as _e:
                logger.warning(f"[card-diff] 会话级查询失败: {_e}")
                session_ops = []
            if session_ops:
                try:
                    html = generate_multi_file_diff_html(session_ops)
                    show_diff_viewer(host, html)
                    InfoBar.info(
                        "会话级差异",
                        "卡片级未精确匹配到文件操作，已展示整个会话的差异汇总。\n"
                        "提示：团队/子代理场景 call_id 可能不匹配，可点击工具运行框查看单工具差异。",
                        duration=5000,
                        parent=TabManagerWindow.get_instance() or host.window(),
                        position=InfoBarPosition.BOTTOM,
                    )
                    return
                except Exception as _e2:
                    logger.error(f"[card-diff] 会话级 diff 展示失败: {_e2}")
            InfoBar.warning(
                "无差异信息",
                "此对话没有修改任何文件，或备份信息已丢失。\n提示：可点击工具运行框查看单工具差异。",
                duration=4000,
                parent=TabManagerWindow.get_instance() or host.window(),
                position=InfoBarPosition.BOTTOM,
            )
            return

        # 使用辅助函数生成合并的 diff HTML
        html = generate_multi_file_diff_html(all_operations)

        # 显示差异
        show_diff_viewer(host, html)

    except Exception as e:
        logger.error(f"[LLMChatter] 显示卡片差异失败: {e}")
        InfoBar.error(
            "差异显示失败",
            str(e),
            duration=3000,
            parent=TabManagerWindow.get_instance() or host.window(),
            position=InfoBarPosition.BOTTOM,
        )
