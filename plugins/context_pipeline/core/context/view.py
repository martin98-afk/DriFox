# -*- coding: utf-8 -*-
"""上下文投影对象 — cascade 的输入/输出载体。

ContextView 是「给模型看的那一份上下文」的临时视图。tier 只读取它、
只产出新 messages 列表，不原地修改 —— 保证 tier 幂等、可热替换、可观测。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ...dependencies import base_tokens
from ...contracts.context_policy import SummaryCandidates, SummaryRequest, user_text_parts


def _tool_call_fingerprint(call: Any) -> tuple[str, str] | None:
    if not isinstance(call, dict):
        return None
    function = call.get("function")
    # 与计量器一致：缺失或旧格式的 function 只计调用开销，不能拖累整段历史。
    if not isinstance(function, dict):
        return "", ""
    return str(function.get("name") or ""), str(function.get("arguments") or "")


def _msg_fingerprint(msg: Any) -> Tuple:
    """单条消息的轻量内容指纹：仅覆盖 token 计算消费的字段。

    用于 replace_messages 的增量对齐。单向保守：指纹相等 ⇒ per_message_tokens
    结果必相等（指纹不等也可能 token 相等——只多算不错算）。
    tuple 内复用原 str，嵌套列表只快照计量字段，比较走 ==（str 为 memcmp
    级），远廉于 tiktoken 重编码。覆盖字段与 _compute_message_tokens 一致：
    role / content(None|str|list[type,text]) / reasoning_content / tool_calls
    (name+arguments) / tool_call_id。
    """
    if not isinstance(msg, dict):
        return (None,)
    content = msg.get("content")
    if content is None:
        c_sig = None
    elif isinstance(content, str):
        c_sig = content
    elif isinstance(content, list):
        c_sig = tuple((it.get("type"), it.get("text", "")) if isinstance(it, dict) else None for it in content)
    else:
        # 计量器忽略其余类型，不能与同名字符串共用指纹。
        c_sig = None
    tool_calls = msg.get("tool_calls")
    if tool_calls and isinstance(tool_calls, list):
        tc_sig = tuple(map(_tool_call_fingerprint, tool_calls))
    else:
        tc_sig = None
    return (
        str(msg.get("role") or ""),
        c_sig,
        user_text_parts(msg) if msg.get("params") else None,
        msg.get("reasoning_content"),
        tc_sig,
        str(msg.get("tool_call_id") or ""),
    )


@dataclass
class TierStat:
    """单层执行记录（供 UI / 日志展示每层省了多少、是否破坏 cache 前缀）"""

    tier_id: str
    label: str
    before_tokens: int = 0
    after_tokens: int = 0
    saved_tokens: int = 0
    cache_impact: str = ""
    note: str = ""
    skipped: bool = False  # True = 抛错被跳过


@dataclass
class ContextView:
    """一次上下文投影的完整状态。"""

    messages: List[Dict[str, Any]]
    budget: int = 0
    target_tokens: int = 0
    hard_limit: int = 0  # 模型窗口硬上限（0=未知）；紧急层据此判断是否已到极限
    llm_config: Dict[str, Any] = field(default_factory=dict)
    stage: str = "send"
    stats: List[TierStat] = field(default_factory=list)
    compaction_state: Dict[str, Any] = field(default_factory=dict)
    compaction_cache: Dict[str, Any] = field(default_factory=dict)
    failure_counts: Dict[str, int] = field(default_factory=dict)
    session_id: str = ""
    # 入库模拟可将持久化产物写入隔离目录，不触碰应用数据。
    artifact_root: Path | None = field(default=None, kw_only=True)
    # 仅设置页试跑记录输出。各层只读输入，保留已替换的列表即可。
    step_outputs: dict[str, list[dict[str, Any]]] | None = field(default=None, kw_only=True, repr=False)
    # 实时用量只重放已经生效的摘要，设置页试跑仍可预测下一次压缩。
    replay_only: bool = field(default=False, kw_only=True)
    history_pending: bool = field(default=False, kw_only=True)
    history_before_compaction: list[dict[str, Any]] | None = field(default=None, kw_only=True, repr=False)
    summary_request: SummaryRequest | SummaryCandidates | None = None
    summary_text: str = ""
    # 服务端上一次计量值加上尚未计量的消息，扣除系统和工具定义后的历史口径。
    reported_tokens: int | None = None

    # used_tokens 惰性估算 + per-message 增量数组：与 messages 平行的指纹/单条
    # token 数组，replace_messages 等长时按位置、变长时按共同前后缀对齐，仅重算被改条目，
    # 未改条目直接复用 —— 消除 tier 每层 applied 后的下层整表重算（tier 产出
    # 新列表使 count_messages_tokens 的 is 身份缓存必然 MISS）。
    _used_cache: Optional[int] = field(default=None, repr=False, compare=False)
    _msg_fps: List[Tuple] = field(default_factory=list, repr=False, compare=False)
    _per_msg_tokens: List[int] = field(default_factory=list, repr=False, compare=False)

    @property
    def used_tokens(self) -> int:
        if self._used_cache is None:
            try:
                self._rebuild_tokens()
            except Exception:
                self._used_cache = 0
        return self._used_cache or 0

    def replace_messages(self, new_messages: List[Dict[str, Any]]) -> None:
        """唯一允许的 messages 写入口：增量维护 token 数组并同步 used 缓存。

        增量对齐：指纹相等的条目直接复用旧单条 token，仅重算
        被改条目（追加/替换/删头等 tier 常见形态各只付被改部分的成本）。对齐
        任何异常回退全量重算，语义与旧实现（count_messages_tokens 整表）一致。
        """
        old_msgs = self.messages
        self.messages = new_messages
        try:
            self._refresh_tokens_incremental(old_msgs)
        except Exception:
            # 兜底：与旧语义完全一致（全量重算，失败计 0）
            self._msg_fps = []
            self._per_msg_tokens = []
            try:
                self._used_cache = base_tokens.count_messages_tokens(new_messages)
            except Exception:
                self._used_cache = 0

    def _rebuild_tokens(self) -> None:
        """全量建档：指纹 + 单条 token 与 messages 逐一对齐，并刷新 used 缓存。

        per_message_tokens 与 count_messages_tokens([msg]) 公开等价（见其
        docstring），逐条累加 == 整表计算（tools/ratio 两参 view 语义下均为
        缺省：无 tools、ratio=1.0）。
        """
        msgs = self.messages
        self._msg_fps = [_msg_fingerprint(m) for m in msgs]
        # 只在本批内解析服务入口，下一次投影仍跟随插件热更新。
        self._per_msg_tokens = list(map(base_tokens.per_message_tokens, msgs)) if msgs else []
        self._used_cache = max(0, sum(self._per_msg_tokens))

    def _refresh_tokens_incremental(self, old_msgs: List[Dict[str, Any]]) -> None:
        """等长投影可能分散修改大量工具结果。增删消息时仍对齐共同前后缀。"""
        new_msgs = self.messages
        old_fps = self._msg_fps
        if not old_fps or len(old_fps) != len(old_msgs) or len(self._per_msg_tokens) != len(old_fps):
            self._rebuild_tokens()
            return

        # 即使消息对象相同也要重新取指纹，防止嵌套字段被原地改写。
        if len(new_msgs) == len(old_fps):
            new_fps = old_fps
            new_tokens = self._per_msg_tokens
            count = None
            for i, msg in enumerate(new_msgs):
                fp = _msg_fingerprint(msg)
                if fp != old_fps[i]:
                    if count is None:
                        # 等价投影复用两份数组。首次发现差异后再复制，避免污染共享视图。
                        new_fps = old_fps.copy()
                        new_tokens = self._per_msg_tokens.copy()
                        count = base_tokens.per_message_tokens
                    new_fps[i] = fp
                    new_tokens[i] = count(msg)
            if count is None and self._used_cache is not None:
                return
        else:
            pre = 0
            limit = min(len(old_fps), len(new_msgs))
            while pre < limit and _msg_fingerprint(new_msgs[pre]) == old_fps[pre]:
                pre += 1
            old_end, new_end = len(old_fps), len(new_msgs)
            while old_end > pre and new_end > pre and old_fps[old_end - 1] == _msg_fingerprint(new_msgs[new_end - 1]):
                old_end -= 1
                new_end -= 1
            new_fps = old_fps[:pre]
            new_tokens = self._per_msg_tokens[:pre]
            if new_end > pre:
                changed = new_msgs[pre:new_end]
                new_fps.extend(map(_msg_fingerprint, changed))
                new_tokens.extend(map(base_tokens.per_message_tokens, changed))
            new_fps.extend(old_fps[old_end:])
            new_tokens.extend(self._per_msg_tokens[old_end:])
        self._msg_fps = new_fps
        self._per_msg_tokens = new_tokens
        self._used_cache = max(0, sum(new_tokens))

    def record(self, stat: TierStat) -> None:
        self.stats.append(stat)
        if self.step_outputs is not None:
            self.step_outputs[stat.tier_id] = copy.deepcopy(self.messages)

    def note_failure(self, tier_id: str) -> int:
        """连续无收益计数 +1，返回当前值"""
        n = self.failure_counts.get(tier_id, 0) + 1
        self.failure_counts[tier_id] = n
        return n

    def clear_failure(self, tier_id: str) -> None:
        self.failure_counts.pop(tier_id, None)
