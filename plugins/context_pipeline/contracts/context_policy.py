# -*- coding: utf-8 -*-
"""上下文策略契约 — 上下文管理分层降级管线（tier cascade）的可插拔接口。

范式来源：Claude Code src/services/compact 的多层降级 + Anthropic context editing
的声明式 trigger 参数。核心思想：
  1. 上下文管理不是一堆孤立截断函数，而是一条「由轻到重」的 cascade，
     每跑一层重新度量，达标即停；
  2. 每一层自带 trigger 声明（何时够格跑）与 order（跑在第几位）；
  3. 层对输入只读，只产出新消息列表 —— 保证幂等与可替换。

stage 语义（同一 cascade 三个入口共用）：
  "ingest" 工具结果入库前 —— 允许副作用（落盘写文件）
  "send"   组装发给 LLM 的上下文 —— 禁止副作用
  "ui"     UI 用量估算 —— 禁止副作用（只读）
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Protocol, runtime_checkable

STAGE_INGEST = "ingest"
STAGE_SEND = "send"
STAGE_UI = "ui"
ALL_STAGES: FrozenSet[str] = frozenset({STAGE_INGEST, STAGE_SEND, STAGE_UI})

# cache_impact 取值
# 执行门控语义（ContextPipeline._allow）：非 invalidate 层常态运行；
# invalidate 层仅在 used_tokens > budget（真的超预算）时才放行 ——
# 优先保住 prompt cache，只在压不下去就发不出去时牺牲前缀。
CACHE_NONE = "none"  # 不动 prompt cache 前缀
CACHE_PRESERVE = "preserve"  # 保持前缀稳定
CACHE_INVALIDATE = "invalidate"  # 破坏前缀，cache 失效

# 连续无收益上限：达到即熔断该 tier（对齐 HistoryCompactor 反抖动语义）
TIER_FAILURE_LIMIT = 2


def user_text_parts(message: dict) -> tuple[str, ...]:
    """按发送顺序取附加上下文。增量计量只需快照各段，无需复制拼接后的全文。"""
    params = message.get("params")
    if message.get("role") != "user" or not isinstance(params, dict) or not params:
        return ()
    return tuple(str(v[1]) for v in params.values() if isinstance(v, (tuple, list)) and len(v) > 1)


def user_text(message: dict, content: str) -> str:
    """与 Chat 序列化共享的附加上下文拼接规则，保持参数插入顺序。"""
    parts = user_text_parts(message)
    if not parts:
        return content
    return "\n\n".join(p for p in (*parts, content) if p)


def needs_tool_projection(message: Dict[str, Any]) -> bool:
    """新结果在 ingest 定稿，旧会话的未标记结果仍可投影。"""
    return message.get("role") == "tool" and not message.get("_context_ingested")


def prefix_digest(messages: list[dict], count: int) -> str:
    """校验摘要覆盖的原文。忽略时间、头像、耗时等 UI 后补字段，编辑正文或工具调用必失效。"""
    return prefix_digests(messages, {count})[count]


_CHECKPOINT_CHUNK = 16 * 1024
_CHECKPOINT_DEPTH = 6


def _has_long_text(value: Any, parents: tuple[int, ...] = ()) -> bool:
    """短消息保持整条走 C 编码器。只探测分段编码器能处理的标准容器和深度。"""
    if type(value) is str:
        return len(value) > _CHECKPOINT_CHUNK
    # 从消息字段（深度 1）开始。循环引用直接交回 JSON 编码器报错，避免展开重复分支。
    if type(value) not in (dict, tuple, list) or len(parents) + 1 >= _CHECKPOINT_DEPTH or id(value) in parents:
        return False
    parents += (id(value),)
    for part in value.values() if type(value) is dict else value:
        if type(part) is str:
            if len(part) > _CHECKPOINT_CHUNK:
                return True
        elif _has_long_text(part, parents):
            return True
    return False


def _update_large_field(update, encode, value, depth: int = 0) -> None:
    """沿用检查点的 JSON 字节格式。大图、长正文及附加上下文只暂存一段转义结果。"""
    if type(value) is str and len(value) > _CHECKPOINT_CHUNK:
        # ensure_ascii=False 按码点转义，分段间没有状态。双引号只在整串首尾写入。
        import orjson

        update(b'"')
        for start in range(0, len(value), _CHECKPOINT_CHUNK):
            piece = value[start : start + _CHECKPOINT_CHUNK]
            try:
                quoted = orjson.dumps(piece)
            except orjson.JSONEncodeError:
                # 孤立代理码点沿用原来的 UnicodeEncodeError。
                quoted = encode(piece).encode("utf-8")
            update(memoryview(quoted)[1:-1])
            del quoted
        update(b'"')
    elif depth < _CHECKPOINT_DEPTH and type(value) in (tuple, list):
        update(b"[")
        for index, item in enumerate(value):
            if index:
                update(b", ")
            _update_large_field(update, encode, item, depth + 1)
        update(b"]")
    elif depth < _CHECKPOINT_DEPTH and type(value) is dict and all(type(k) is str for k in value):
        update(b"{")
        for index, key in enumerate(sorted(value)):
            if index:
                update(b", ")
            update(encode(key).encode("utf-8"))
            update(b": ")
            _update_large_field(update, encode, value[key], depth + 1)
        update(b"}")
    else:
        # 非字符串键、自定义对象和更深的嵌套仍由原编码器负责转换与循环引用检查。
        update(encode(value).encode("utf-8"))


def prefix_digests(messages: list[dict], offsets: set[int]) -> dict[int, str]:
    """一次遍历校验多个历史位置，避免每个工具组重新扫描长会话。"""
    results = {}
    # 与落库和发送使用同一规范化规则，流式工具调用可能带有空签名、缩进 JSON 或字典参数。
    from ..dependencies import message_content_api as engine_messages

    # 一次校验共用编码器，仍按消息逐条处理，保持旧检查点字节格式和内存上限。
    encode = json.JSONEncoder(ensure_ascii=False, sort_keys=True, default=str).encode
    digest = hashlib.sha256()
    normalize = None
    if 0 in offsets:
        results[0] = digest.hexdigest()
    for i in range(max(offsets, default=0)):
        msg = messages[i]
        role = msg.get("role")
        raw_calls = msg.get("tool_calls")
        calls = []
        if raw_calls:
            # 一个检查点只使用同一代规范化规则，下次校验重新绑定。
            if normalize is None:
                normalize = engine_messages.normalize_tool_call
            calls = list(map(normalize, raw_calls))
        fields = (
            role,
            msg.get("content") or "",
            msg.get("_hook_event"),
            calls,
            msg.get("tool_call_id"),
            (msg.get("name") or "tool") if role == "tool" else msg.get("name"),
            msg.get("reasoning_content") or "",
        )
        if role == "tool" and msg.get("success") is False:
            fields += ("failed",)
        # params 会被 chat 序列化器拼接到用户原文，按发送顺序校验。无附加参数的旧指纹仍有效。
        params = msg.get("params")
        ordered_params = list(params.items()) if role == "user" and isinstance(params, dict) and params else None
        if ordered_params:
            fields += (ordered_params,)
        content = fields[1]
        reasoning = fields[6]
        if (
            _has_long_text(content)
            or _has_long_text(reasoning)
            or (calls and any(call and len(call["function"]["arguments"]) > _CHECKPOINT_CHUNK for call in calls))
            or (ordered_params and _has_long_text(ordered_params))
        ):
            _update_large_field(digest.update, encode, fields)
        else:
            digest.update(encode(fields).encode("utf-8"))
        if i + 1 in offsets:
            results[i + 1] = digest.hexdigest()
    return results


def checkpoint_matches(messages: list[dict], cache: dict) -> bool:
    """摘要只适用于生成时的前缀，截断、编辑、分支或旧格式缓存均不可盲用。"""
    count = cache.get("cutoff_index")
    return (
        isinstance(count, int)
        and 0 < count <= len(messages)
        and bool(cache.get("prefix_digest"))
        and cache["prefix_digest"] == prefix_digest(messages, count)
    )


@dataclass(frozen=True)
class SummaryRequest:
    """纯投影仅提出摘要请求。由 worker 在投影之外执行，禁止携带工具。"""

    messages: list[dict[str, Any]]
    max_tokens: int
    # 分段按时间排序，由 worker 依次执行，所有段成功后才安装摘要。
    remaining: tuple[SummaryRequest, ...] = ()


# 插件可延迟提供按优先级排列的（独立模型配置，分段请求）。None 配置沿用当前模型。
# 仅 worker 执行时解析，预览、检查点与请求日志均不携带连接信息。
SummaryCandidates = Callable[[], Iterable[tuple[dict | None, SummaryRequest]]]


@dataclass(frozen=True)
class TierOutcome:
    """tier.apply 的返回。

    messages 必须是新列表（tier 不得原地修改 view.messages）。
    saved_tokens：[#R6] 起不再采信 tier 自报 —— pipeline 统一用 view 前后
    两次 #I3 增量刷新差值计（O(changed)）；tier 侧全量
    count_messages_tokens(result) 整表遍历已删，字段保留默认 0 仅为
    dataclass 兼容。幂等判定同口径：saved_tokens == 0 由 pipeline 得出。
    """

    messages: List[Dict[str, Any]]
    saved_tokens: int = 0
    note: str = ""
    applied: bool = True
    # 可选的持久化检查点和一次性摘要请求，均随结果返回，不修改输入 view。
    checkpoint: dict[str, Any] | None = None
    summary_request: SummaryRequest | SummaryCandidates | None = None

    @staticmethod
    def skip() -> "TierOutcome":
        """trigger 已过但本层实际未改动（用于幂等判定：saved_tokens=0）"""
        return TierOutcome(messages=[], saved_tokens=0, note="", applied=False)


@dataclass(frozen=True)
class BudgetResult:
    """预算解析器产出：budget 为可用预算，target_tokens 为 cascade 达标线。"""

    budget: int
    target_tokens: int
    # 整个请求的有效窗口（含系统提示和工具）。未声明时沿用宿主的输出预留。
    window_tokens: int | None = None
    compact_tokens: int | None = None  # 含固定开销的整请求触发线


@runtime_checkable
class ContextTier(Protocol):
    """上下文降级层。

    可选声明（为兼容旧插件，不增加 Protocol 必需属性）：
    历史策略可选 should_compact_early(view)，独立判断工具历史预算。只读且不能触发摘要调用，
    返回 True 仅允许进入正常过滤和投影，apply 仍须复核过滤后的历史。实时 UI 重放跳过该判断。
    default_enabled=False 仅显式加入后运行。pipeline_phase 仅建议初始位置（-1 前置、0 常规、1 后置），手动排序优先。
    preview_safe=True 可提供 preview_sample 文本、字典或函数(stage)。
    字典含 messages 列表及可选 system、context_limit，仅用于工作台试跑。
    cache_note 可说明特定缓存条件。on_request=True 允许在内置预算的续轮重复执行幂等步骤。

    四条硬约束（违反会导致 cascade 行为不可预测）：
      1. 只读输入：不得修改 view.llm_config / budget / target_tokens / stage
      2. 异常隔离：抛错由 pipeline 捕获并跳过（本层不吞异常，交给 pipeline）
      3. 幂等：同一 view 重复 apply 应产出 saved_tokens == 0
      4. 阈值外置：不得硬编码阈值，一律走 config（plugins.context_pipeline.core.context.config）
    """

    id: str  # 覆盖键；插件注册同 id 覆盖内置
    label: str
    order: int  # 10 起步步长 10；同 order 后注册者覆盖先注册者
    stages: FrozenSet[str]  # 该 tier 在哪些 stage 生效
    cache_impact: str  # CACHE_NONE / CACHE_PRESERVE / CACHE_INVALIDATE

    def should_apply(self, view: Any) -> bool:
        """trigger：当前 view 是否需要本层介入"""
        ...

    def apply(self, view: Any) -> TierOutcome:
        """执行降级，返回新消息列表与节省 token 数"""
        ...


@runtime_checkable
class ContextBudgetResolver(Protocol):
    """预算解析器 — cascade 的输入计算者（不是 tier：预算是输入而非步骤）。"""

    id: str

    def resolve(self, llm_config: Dict[str, Any], system_content: str = "") -> BudgetResult: ...
