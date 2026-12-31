# -*- coding: utf-8 -*-
"""历史会话引用上下文构建

@ 卡片「会话」分类选中历史会话后，发送时由 system-hooks 的
inject_session_reference（PreUserMessage hook，与命令注入同款
metadata pending 机制）加载并注入上下文。

提取规则：
- 保留「用户问题」与助手可见正文（带 tool_calls 消息里的文本也算）；
- 工具轮（只调工具无正文）压成一行「[工具] 名称（要点）」摘要，
  避免长任务会话（几乎全是工具循环、无最终回答）引用后只剩用户首问；
- 工具结果明细、思考（thinking/reasoning）内容、hook 注入消息剔除。
"""

import json
import re
from typing import Any, Dict, List

from loguru import logger

# 单条摘录上限（字符），超长截断；整体上限防止单次引用撑爆上下文
_MAX_ENTRY_CHARS = 1600
_MAX_SESSION_CHARS = 8000
_MAX_ROUNDS = 40
_NONSPACE = re.compile(r"\S")


def _content_to_text(content: Any, limit: int | None = None) -> str:
    """排除推理和工具段。按需生成摘录时，计入段间换行，不计首尾空白。"""
    if isinstance(content, str):
        if limit is None:
            return content
        if len(content) <= limit:
            return content.strip()
        content = [content]
    if not isinstance(content, list):
        return ""
    parts: List[str] = []
    length = 0
    for seg in content:
        if isinstance(seg, dict):
            if str(seg.get("type", "text")).lower() not in ("text", ""):
                continue
            txt = seg.get("text", "")
            if not isinstance(txt, str) or not txt or txt.isspace():
                continue
        elif isinstance(seg, str):
            txt = seg
        else:
            continue
        if limit is not None:
            start = 0
            if not parts:
                # 只找起点，不用 lstrip 复制可能长达数 MB 的剩余正文。
                first = _NONSPACE.search(txt)
                if first is None:
                    continue
                start = first.start()
            else:
                length += 1
            # 只在上限之外确有非空白字符时添加省略号，保留截断位置处的空白。
            end = start + max(0, limit - length)
            if len(txt) > end and _NONSPACE.search(txt, end):
                if length <= limit:
                    parts.append(txt[start:end])
                return "\n".join(parts) + " …"
            if length > limit:
                continue
            txt = txt[start:end]
            length += len(txt)
        parts.append(txt)
    text = "\n".join(parts)
    return text if limit is None else text.rstrip()


def _clip_text(text: str, limit: int) -> str:
    """压成单行并截断到 limit 字符"""
    text = str(text)
    if len(text) <= limit or limit < 0:
        flat = " ".join(text.split())
        return flat[:limit] + " …" if limit < 0 else flat
    # 按需压平片段，跳过缩进和大段空白，避免 split 为整个命令分配单词列表。
    flat = ""
    pos = 0
    while match := _NONSPACE.search(text, pos):
        start = match.start()
        if flat and text[start - 1].isspace():
            flat += " "
        pos = start + 2 * (limit + 1)
        flat += " ".join(text[start:pos].split())
        if len(flat) > limit:
            return flat[:limit] + " …"
    return flat


_TOOL_ARG_HINT_KEYS = ("description", "command", "path", "pattern", "query", "category", "name")


def _tool_args_hint(raw: Any) -> str:
    """从 tool_call.arguments（JSON 字符串或 dict）提取一句要点"""
    args = raw
    if isinstance(raw, str):
        try:
            args = json.loads(raw)
        except Exception:  # noqa: BLE001 — 非 JSON 参数按原文截断兜底
            args = None
    if isinstance(args, dict):
        for key in _TOOL_ARG_HINT_KEYS:
            val = args.get(key)
            if isinstance(val, str) and val and not val.isspace():
                return _clip_text(val, 60)
        return ""
    if isinstance(raw, str) and raw and not raw.isspace():
        return _clip_text(raw, 60)
    return ""


def _summarize_tool_calls(msg: Dict[str, Any], limit: int = _MAX_SESSION_CHARS) -> str:
    """把一条 assistant 的 tool_calls 压成「[工具] 名称（要点）」一行摘要"""
    calls = msg.get("tool_calls")
    if not isinstance(calls, list):
        return ""
    parts: List[str] = []
    length = len("[工具] ")
    for tc in calls:
        if not isinstance(tc, dict):
            continue
        function = tc.get("function")
        fn = function if isinstance(function, dict) else {}
        name = _content_to_text(str(fn.get("name") or tc.get("name") or ""), limit)
        raw = fn.get("arguments")
        if raw is None:
            raw = tc.get("arguments")
        hint = _tool_args_hint(raw)
        if not (name or hint):
            continue
        part = f"{name}（{hint}）" if name and hint else name or hint
        length += len(part) + bool(parts)
        parts.append(part)
        # 保留越界的这一项供外层统一裁切，后续并行调用无需解析参数。
        if length > limit:
            break
    return "[工具] " + "；".join(parts) if parts else ""


def condense_history_session(session: Dict[str, Any]) -> str:
    """把一个历史会话 dict 浓缩为可注入的对话记录文本

    - 用户问题与助手可见正文原样保留；
    - 带 tool_calls 的轮次补一行工具调用摘要（不占对话轮数上限，
      仍受整体字符预算约束）；
    - 工具结果（role=tool 等）、思考内容与 hook 注入消息剔除。
    """
    if not isinstance(session, dict):
        return ""
    messages = session.get("messages") or []
    lines: List[str] = []
    remaining = _MAX_SESSION_CHARS
    rounds = 0

    def append_line(line: str) -> bool:
        nonlocal remaining
        remaining -= len(line) + (2 if lines else 0)
        lines.append(line)
        return remaining >= 0

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        # hook 注入消息（含历史引用本身）不是真实对话，剔除
        if msg.get("_hook_event"):
            continue
        role = str(msg.get("role", ""))
        if role not in ("user", "assistant"):
            continue
        speaker = "用户" if role == "user" else "助手"

        text = _content_to_text(msg.get("content"), _MAX_ENTRY_CHARS)
        if text:
            if rounds >= _MAX_ROUNDS:
                append_line("…（后续轮次已省略）")
                break
            rounds += 1
            if not append_line(f"{speaker}: {text}"):
                break

        # 带 tool_calls 的轮次补一行摘要（有正文时跟在正文后）；
        # 工具摘要不占对话轮数上限，仍受整体字符预算约束
        if role == "assistant" and "tool_calls" in msg:
            tool_summary = _summarize_tool_calls(msg, remaining)
            if tool_summary and not append_line(f"{speaker}: {tool_summary}"):
                break
    excerpt = "\n\n".join(lines)
    if remaining < 0:
        suffix = "\n\n…（后续内容已省略）"
        return excerpt[: _MAX_SESSION_CHARS - len(suffix)] + suffix
    return excerpt


class ReferencedContext(str):
    """对外仍是普通 hook 文本。仅本次执行结果附带逐 ID 摘录，避免拆标题或二次读库。"""

    snapshots: dict[str, str]


def reference_ids(refs: list) -> list[str]:
    return list(dict.fromkeys(r["session_id"] for r in refs if isinstance(r, dict) and r.get("session_id")))


def build_referenced_context(session_ids: List[str]) -> str:
    """构建引用历史会话的上下文文本（供 hook 注入）

    通过 ChatBackend.get_session_storage() 门面取会话；单个会话加载
    失败跳过不阻塞发送。
    """
    ids = [sid for sid in (session_ids or []) if sid]
    if not ids:
        return ""
    try:
        from ...dependencies import session_io

        get_session_storage = session_io.get_session_storage

        storage = get_session_storage()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[SessionReference] 获取会话存储失败: {e}")
        return ""
    if storage is None:
        return ""

    blocks: List[str] = []
    snapshots: dict[str, str] = {}
    # I6：批量能力探测——SessionRepository.get_by_ids 一次 IN 查询替代 N 次
    # 串行 get()（每次 = SELECT * 全 blob + 解压，本函数执行于 _PreSendWorker
    # worker 线程，N+1 线性拖慢发送首字）。批量能力是可选 Protocol（contracts
    # storage.SessionBulkGetCapability，与 title/counts capability 同构），
    # 引擎不支持 / 批量异常时降级原逐个读，行为零变化；批量 miss 的 id 仍走
    # 单查兜底，保持与逐个读完全一致的数据获取语义。
    bulk: Dict[str, Dict] = {}
    try:
        from ...dependencies import storage as _storage_service

        if isinstance(storage, _storage_service.SessionBulkGetCapability):
            bulk = storage.get_by_ids(ids) or {}
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[SessionReference] 批量取回失败，降级逐个读: {e}")
        bulk = {}
    for sid in ids:
        try:
            data = bulk.get(sid)
            if data is None:
                data = storage.get(sid)  # 批量 miss（不存在 / 行级失败）→ 单查兜底
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[SessionReference] 加载会话 {sid} 失败: {e}")
            continue
        if not data:
            continue
        title = str(data.get("title", "") or "未命名会话")
        body = condense_history_session(data)
        if not body:
            continue
        snapshots[sid] = body
        blocks.append(f"### 历史会话「{title}」\n\n{body}")
    if not blocks:
        return ""
    header = (
        "<referenced_sessions>\n"
        "以下是用户引用的历史会话记录（已省略工具结果明细与思考过程，"
        "保留用户问题、助手回复与工具调用摘要），供本次对话参考：\n\n"
    )
    result = ReferencedContext(header + "\n\n---\n\n".join(blocks) + "\n</referenced_sessions>")
    result.snapshots = snapshots
    return result
