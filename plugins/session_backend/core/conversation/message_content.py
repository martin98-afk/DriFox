# -*- coding: utf-8 -*-
import codecs
import collections
import math
import re
import threading
import weakref
from copy import deepcopy
from itertools import islice
from sys import intern
from typing import Any, Dict, List, Optional

import orjson as json

from .subagent_quote import is_pending_mail

# ========== Gemini thought_signature 适配 ==========
# Gemini 2.5+/3 在多轮工具调用时，要求把模型返回 functionCall 时携带的
# thought_signature（思考签名）原样回传，否则报 400：
#   "Function call is missing a thought_signature in functionCall parts..."
# OpenAI 兼容端点把该签名放在 tool_call 的 extra_content.google.thought_signature。
# 内部消息用 tool_calls[i]["thought_signature"] 承载真实签名；只有从 Gemini 响应
# 解析出来的 tool call 才会带此字段，因此回传时注入是天然按厂商隔离的。
# 兜底：旧历史/迁移会话缺失真实签名时，用 Google 官方占位串绕过 400 校验
# （仅略微降低推理质量，不会中断对话）。
GEMINI_DUMMY_THOUGHT_SIGNATURE = "skip_thought_signature_validator"

# ========== consolidate_messages 多入口增量 LRU 缓存 ==========
# 旧实现为单入口缓存（key=None/result=None），交替处理不同消息列表时
# 互相踢出。升级为 4-entry LRU，覆盖多数场景（主消息列表 + 临时列表）。
# 主键：(id(list), 前 2 条特征)，逐出策略为最久未命中。
#
# [PERF] 旧主键是 (id, len, **全列表**指纹)，有两个严重后果：
#   1. **每追加一条消息必然 miss**（len 变化），于是每次都要 O(n) 重算指纹
#      + O(n) 全表 normalize → 长会话累计 O(n²)。n=3000 时是流式后期
#      越来越卡、内存持续上涨的隐性主因之一。
#   2. 4 个 LRU 条目各自持有一份**完整**归一化列表 → 同一会话最多 4 份副本
#      （3000 条 ≈ 12000 个 dict，5-7MB）。
#
# 新实现：主键只保留 id(list) + O(1) 的首部特征，值改为
# (长度, 尾部窗口特征, 归一化结果)，配合三级命中策略：
#   - 长度不变 → 仅重算最后 _TAIL_CHECK_W 条特征比对（O(W)），命中即复用同一对象；
#   - 纯追加   → 校验旧前缀尾部未变后，只 normalize 新增的 Δ 条，
#                旧结果用 list() 浅拷贝（只复制指针，不复制 dict）→
#                多个 LRU 条目共享同一批消息 dict，内存从 4 份降到 1 份；
#   - 同一会话尾部补写 → 保留窗口前的投影，重新规范化旧尾部和新增消息；
#   - 变短 / 来源不明或有过滤的尾部改写 → 全量重算。
#
# 正确性契约（与原实现一致）：消息列表「只追加或整体替换，不原地修改历史条目」。
# 原地补写元数据（Bug9：流式收尾写 model_name/elapsed/provider_name/config_id）
# 只发生在列表末尾几条，故尾部窗口 W=16 足以覆盖；窗口外的历史条目原地修改
# 不在支持范围内（原实现的全列表指纹能覆盖，但代价是 O(n²)，见上）。
_MAX_CONSOLIDATE_ENTRIES = 4
_TAIL_CHECK_W = 16  # 尾部校验窗口：检测流式收尾对末尾消息的原地补写
_consolidate_cache_local = threading.local()

# 每个线程只处理上次检查后新增的失效记录。避免列表地址被反复复用时，
# 新建的投影也被旧记录逐次清除。工作线程长时间不活跃而错过记录时整批失效。
_pending_invalidate: collections.OrderedDict[int, int] = collections.OrderedDict()
_invalidate_lock = threading.RLock()
_invalidation_version = 0
_PENDING_INVALIDATE_MAX = 256


class _ProjectionCache(dict):
    """支持弱引用，线程结束后登记项随本地缓存一起消失。"""


_projection_caches: weakref.WeakValueDictionary[int, _ProjectionCache] = weakref.WeakValueDictionary()


def invalidate_consolidate_cache(messages: list, *, release: bool = False) -> None:
    """普通编辑登记失效。会话释放时同时摘除空闲工作线程的投影。"""
    global _invalidation_version
    key = id(messages)
    with _invalidate_lock:
        _invalidation_version += 1
        _pending_invalidate[key] = _invalidation_version
        _pending_invalidate.move_to_end(key)
        if len(_pending_invalidate) > _PENDING_INVALIDATE_MAX:
            _pending_invalidate.popitem(last=False)
        if not release:
            return
        # 同一消息表可能先后在多个线程规范化，前一次的结果还可成为下一次的输入。
        # 每个线程至多四项，按输入建临时索引，避免依赖线程登记顺序和 LRU 顺序。
        sources: dict[int, list[tuple[dict, tuple]]] = {}
        for cache in tuple(_projection_caches.values()):
            entries = cache["_entries"]
            for cache_key in entries:
                sources.setdefault(cache_key[0], []).append((entries, cache_key))
        # 临时保留退役的列表，直到所有索引都摘除。避免长历史在锁内析构或地址提前复用。
        retired = []
        stale = {key}
        pending = [key]
        while pending:
            for entries, cache_key in sources.pop(pending.pop(), ()):
                retired.append(entries.pop(cache_key)[2])
                projected = id(retired[-1])
                if projected not in stale:
                    stale.add(projected)
                    pending.append(projected)
    # 不能持有会话锁进入其它插件。每个线程可能对同一原始列表生成了不同投影。
    from ...dependencies import base_tokens

    base_tokens.discard_message_tokens(stale, all_threads=True)


def _weak_owner_ref(owner: Any) -> Optional["weakref.ReferenceType"]:
    """[B1] 宿主探针：可弱引用宿主（如 ChatSession QObject）建 weakref。

    None / 不可弱引用对象（内建容器、str 等）返回 None → 条目退化为
    无探针模式（行为与旧实现一致，仅失去自动失效能力，容量仍封顶）。
    """
    if owner is None:
        return None
    try:
        return weakref.ref(owner)
    except TypeError:
        return None


# 只冻结会参与规范化的尾部字段。正文中的多模态块由 _BlockSnapshots 独立检查，
# 未落库的插件对象不能进入缓存，也不应触发复制或比较。
_TAIL_METADATA = frozenset(
    """
    role _turn_id _delivery_id _team_mail timestamp ts_ms _hook_event _hook_injected
    _interject_pending _interrupted_by_user _subagent_mail model_name provider_name config_id
    elapsed _context_ingested elapsed_ms ttft_ms token_usage _model_transport tool_calls _partial
    _output_phase _identity reasoning_content round_id _context_activity ptc_trace trace_phases
    _x_idx _x_ref tool_call_id name arguments success _parallel_ids _tool_projection diff anchors
    echarts artifacts params _image_attachments _input_attachments _session_refs _session_snapshots
    _raw_input_text _handoff_received _handoff_content
    """.split()
)


def _msg_feature(msg: Any, tail: bool = False):
    """尾部直接比较不可变正文，避免等长改写漏检。首部用作字典键，不哈希长文本。"""
    if isinstance(msg, dict):
        content = msg.get("content")
        if tail:
            metadata = {
                k: deepcopy(v) if isinstance(v, (dict, list, tuple)) else v
                for k, v in msg.items()
                if k in _TAIL_METADATA
            }
            return (content if isinstance(content, str) else id(content), metadata)
        reasoning = msg.get("reasoning_content")
        identity = msg.get("_identity")
        return (
            msg.get("role", ""),
            user_turn_id(msg),
            msg.get("_delivery_id", ""),
            (
                (team.get("id"), team.get("from_window"), team.get("to_window"))
                if isinstance(team := msg.get("_team_mail"), dict)
                else None
            ),
            str(msg.get("timestamp") or ""),
            msg.get("ts_ms") if isinstance(msg.get("ts_ms"), (int, str)) else None,
            msg.get("_hook_event", ""),
            msg.get("_hook_injected", False),
            msg.get("_interject_pending", False),
            msg.get("_interrupted_by_user", False),
            (
                (mail.get("pending"), mail.get("starts_reply"), mail.get("answered"))
                if isinstance(mail := msg.get("_subagent_mail"), dict)
                else None
            ),
            msg.get("model_name", ""),
            msg.get("provider_name", ""),
            msg.get("config_id", ""),
            elapsed if isinstance(elapsed := msg.get("elapsed"), (int, float, str)) else None,
            msg.get("_context_ingested", False),
            (id(content), len(content) if isinstance(content, (list, bytes)) else None, id(reasoning), id(identity)),
        )
    return None




def _msg_head_key(messages: list) -> tuple:
    """缓存主键第二段：前 2 条消息特征（O(1)）。

    key 里若只剩 id(list)，地址被 GC 复用后可能脏命中（这正是原实现引入
    指纹的原因）。但把「全列表指纹」放进 key 又会让每次追加都 miss（O(n²)）。
    折中：首部 2 条消息在整个会话生命周期内不变（system / 首条 user），
    用它们的特征做防复用的第二段 key，代价 O(1)。
    """
    if not messages:
        return ()
    head = [_msg_feature(messages[0])]
    if len(messages) > 1:
        head.append(_msg_feature(messages[1]))
    return tuple(head)


def _msg_tail_features(messages: list, end: int, count: int = _TAIL_CHECK_W) -> tuple:
    """messages[max(0, end-count):end] 的特征元组（O(W)，用于增量命中校验）。"""
    start = end - count
    if start < 0:
        start = 0
    return tuple(_msg_feature(m, True) for m in messages[start:end])


def _get_consolidate_cache() -> dict:
    """获取 thread-local 的 LRU 缓存（OrderedDict 模拟 LRU）"""
    cache = getattr(_consolidate_cache_local, "cache", None)
    if cache is None:
        cache = _ProjectionCache(_entries=collections.OrderedDict())
        _consolidate_cache_local.cache = cache
        with _invalidate_lock:
            _projection_caches[id(cache)] = cache
    return cache


class _BlockSnapshots:
    """可变内容块另按原始索引检查，图片正文不参与缓存键哈希。"""

    __slots__ = ("blocks", "version")

    def __init__(self, blocks: list[tuple[int, list]], version: int | None):
        self.blocks = blocks
        self.version = version

    def matches(self, messages: list, version: int | None) -> bool:
        checks = self.blocks
        if version is not None and version == self.version and len(checks) > _TAIL_CHECK_W + 2:
            # 会话未报告修改时只验证首尾窗口。无宿主或版本变化时完整核对所有块。
            checks = checks[:2] + checks[-_TAIL_CHECK_W:]
        for index, blocks in checks:
            msg = messages[index]
            if not isinstance(msg, dict) or msg.get("content") != blocks:
                return False
        self.version = version
        return True


def _set_consolidate_cache(
    cache_key: tuple,
    list_len: int,
    result: list,
    tail_features: tuple,
    owner_ref,
    first_pending: int,
    block_lists: _BlockSnapshots | None,
):
    """写入 LRU 缓存；超上限时逐出最久未命中条目

    [B1] ``owner_ref``：宿主探针（weakref.ref，可 None）。主表宿主释放后
    （release_messages / evict / GC），下次命中路径探测到 ref() is None
    即剔除条目，worker 线程 TLS 里的旧会话投影不再滞留到 FIFO 逐出。

    Args:
        cache_key: 完整主键 (id(list), 首部特征)
        list_len: 写入时列表长度
        result: 归一化结果
        tail_features: 写入时列表尾部窗口特征（下次命中校验用）
        owner_ref: 宿主弱引用探针（可 None）
        first_pending: 规范消息中第一条未消费来信或插话的位置，无占位时为 -1
        block_lists: 原始消息索引与可变内容块快照，复用已分离的多模态投影
    """
    cache = _get_consolidate_cache()
    entries = cache["_entries"]
    with _invalidate_lock:
        # 规范化期间发生过失效，不把正在释放的会话重新放回工作线程。
        if cache.get("version", 0) != _invalidation_version:
            return
        previous = entries.pop(cache_key, None)
        if len(entries) >= _MAX_CONSOLIDATE_ENTRIES:
            _, previous = entries.popitem(last=False)
        entries[cache_key] = (list_len, tail_features, result, owner_ref, first_pending, block_lists)
    if previous is not None:
        # 追加、重算或淘汰后，旧投影不再能通过会话列表定位，立即移除估算器中的引用。
        from ...dependencies import base_tokens

        base_tokens.discard_message_tokens({id(previous[2])})


# ==========

VALID_MESSAGE_ROLES = frozenset({"system", "user", "assistant", "tool"})

# 渲染敏感标记（按长度降序排列，避免部分匹配）
# ⚠️ 表内**不得出现空串**：空分支会被 join 成正则 `|</think>|...` 的首个
# empty alternative，re.sub 在每个字符位置都能匹配成功并执行一次替换，
# 实测 185KB 普通文本从 1.2ms 涨到 40.6ms（33x），而 make_tool_result_block
# 在主线程对每条工具结果调用它 → 大输出工具（bash/read）每次完成都卡一拍。
_SENSITIVE_TAGS = (
    "</think>",
    "</tool>",
    "<tool>",
)
_SENSITIVE_MARKERS = (*_SENSITIVE_TAGS, "```")

# 性能优化：预编译正则表达式用于一次性替换所有敏感标记
_SANITIZE_PATTERN = re.compile('|'.join(re.escape(marker) for marker in _SENSITIVE_MARKERS))


# [候选4] render_mode 查询 memo：registry 单例 + version 号键，version 未变时
# 按 name 直取缓存（省掉每 block 一次 import 查找 + registry 锁读）。
# 失效钩子=版本号键：register/unregister/clear 自增 _version → key 不匹配整表
# 重建；含 id(registry) 防 reset_instance 后 version 归零的陈旧命中。
# 历史消息也可能携带未注册的工具名，不能按当前注册的工具数量估算上限。
_RENDER_MODE_LIMIT = 512
_render_mode_memo: tuple = (None, {})


def _lookup_render_mode(name: str) -> str:
    global _render_mode_memo
    try:
        from ...dependencies import tools_registry

        registry = tools_registry()
        if not isinstance(name, str) or len(name) > 256:
            return registry.get_render_mode(name)
        # 实际注册表用 version()，兼容直接提供版本号的服务。缓存绑定方法
        # 既看不到热更新后的版本变化，还会让已替换的注册表一直存活。
        version = registry.version
        key = (id(registry), version() if callable(version) else version)
        generation, modes = _render_mode_memo
        if key != generation:
            # 整体更换，旧查询即使稍后完成也只会写入旧字典。
            modes = {}
            _render_mode_memo = (key, modes)
        if name in modes:
            return modes[name]
        mode = registry.get_render_mode(name)
        if len(modes) < _RENDER_MODE_LIMIT:
            modes[name] = mode
        return mode
    except Exception:
        return ""

def _sanitize_rendering_string(text: str) -> str:
    """
    清理字符串中的渲染敏感标记。
    在字符串进入渲染流程前调用，防止标记被错误解析。

    注意：只清理完整的工具块标记，不要清理参数中的子串！

    性能优化：使用预编译的正则表达式一次性替换所有标记。
    """
    if not text or not isinstance(text, str):
        return str(text) if text is not None else ""

    # 源码和 HTML 经常含有普通尖括号。没有完整标签时只需一次字面替换。
    # 混合标记仍需同时匹配，避免分步删除拼出新标记。
    if "<" not in text or (len(text) >= 1024 and not any(tag in text for tag in _SENSITIVE_TAGS)):
        return text.replace("```", "")
    return _SANITIZE_PATTERN.sub("", text)


_IMAGE_BLOCK_TYPES = ("image_url", "input_image", "image", "image_ref")


def _has_image_content(content: Any) -> bool:
    """检查内容中是否包含图片块

    含 ``image_ref``（方案 1 落盘引用块）：落盘会话加载后必须先被识别为
    multimodal，否则 normalize_message 会走纯文本分支把它拍平成正文，
    撤销/分支/压缩路径回写即永久丢图（screenshots 文件成孤儿）。
    """
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") in _IMAGE_BLOCK_TYPES:
                return True
    return False


def _extract_content_for_api(content: Any, supports_vision: bool = True) -> Any:
    """
    提取适合 API 调用的内容格式。
    纯文本返回 str，含图片块返回 list。

    Args:
        content: 消息内容
        supports_vision: 当前模型是否支持视觉输入。若为 False，
            图片块将被替换为 [图片] 文本占位符。

    Returns:
        str 或 list，保持图片块的原样传递
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if not _has_image_content(content):
            # 纯文本块，合并为字符串
            return _extract_text_content(content)
        # 含图片块但不支持视觉 → 将图片块替换为 [图片] 文本
        if not supports_vision:
            return _strip_image_blocks(content)
        # 支持视觉，返回完整的 multimodal list
        return _clean_multimodal_blocks(content)
    return str(content)


def _strip_image_blocks(content: list) -> str:
    """将含图片块的内容列表转为纯文本，图片块替换为 [图片] 占位符。

    用于不支持视觉输入的模型：发送请求前过滤掉
    image_url/input_image/image/image_ref 块。
    """
    parts: List[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = str(block.get("text", ""))
            if text:
                parts.append(text)
        elif btype in _IMAGE_BLOCK_TYPES:
            parts.append("[图片]")
    return "\n".join(parts) if parts else ""


def _clean_multimodal_blocks(blocks: List[Dict]) -> List[Dict]:
    """
    清理 multimodal 内容块列表，去掉空文本块。
    """
    cleaned = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = str(block.get("text", ""))
            if text:
                cleaned.append({"type": "text", "text": text})
        else:
            # 图片引用等嵌套元数据不能与已交付的快照共享。不可变的图片正文仍按引用复用。
            cleaned.append(deepcopy(dict(block)))
    return cleaned


_TOOL_JSON_LIMIT = 50000


def _tool_argument_json(value: Any) -> str:
    """只解码截断判断所需的前缀，额外一个字符区分刚好装满和超限。"""
    try:
        encoded = json.dumps(value)
    except (AttributeError, TypeError):
        serialized = str(value)
    else:
        # UTF-8 每个字符最多四字节。末尾不完整的字符留给解码器，不进入预览。
        budget = 4 * (_TOOL_JSON_LIMIT + 1)
        if len(encoded) > budget:
            serialized, _ = codecs.utf_8_decode(memoryview(encoded)[:budget], "strict", False)
        else:
            serialized = encoded.decode("utf-8")
    if len(serialized) > _TOOL_JSON_LIMIT:
        return _safe_truncate_json_array_or_object(serialized)
    return serialized


def _safe_truncate_json_array_or_object(serialized: str, max_len: int = _TOOL_JSON_LIMIT) -> str:
    """安全截断 JSON 数组/对象，保持 JSON 合法性。

    当序列化后的 JSON 超过 max_len 时，截断到最后一个完整元素后补闭合括号。
    例如：[1,2,3,4,5] 截断到 3 个元素 → [1,2,3]。
    """
    if len(serialized) <= max_len:
        return serialized

    if max_len < 2:
        raise ValueError("JSON 容器至少需要两个字符")

    # 每个未闭合容器保留最后一个能与祖先一起闭合的位置。优先保留完整的顶层
    # 成员；第一项本身太大时，可保留其内部已完成的成员。只扫描显示预算内的字符。
    closers = []
    cuts = []
    starts = []
    in_string = escaped = False
    for pos, char in enumerate(serialized[:max_len]):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            # 当前容器若连空壳都容不下，祖先已记录可用的截断点。
            if pos + 2 + len(closers) > max_len:
                break
            closers.append("]" if char == "[" else "}")
            cuts.append(pos + 1)
            starts.append(pos + 1)
        elif char == "," and closers:
            if pos + len(closers) <= max_len:
                cuts[-1] = pos
        elif char in "]}":
            if not closers or char != closers[-1]:
                break
            closers.pop()
            cuts.pop()
            starts.pop()
            if not closers:
                return serialized[: pos + 1]
            # 完整的子容器也是一个完整值，不必等到后续的逗号才记录。
            if pos + 1 + len(closers) <= max_len:
                cuts[-1] = pos + 1

    if not closers:
        return "{}"
    depth = 1
    for i, cut in enumerate(cuts):
        # 数组中的行必须完整；连第一行都装不下时只显示空数组。
        if cut > starts[i] or closers[i] == "]":
            depth = i + 1
            break
    return serialized[:cuts[depth - 1]] + "".join(reversed(closers[:depth]))


def _sanitize_tool_args(args: Any) -> Any:
    """
    递归清理工具参数中的渲染敏感标记。
    """
    if args is None:
        return {}

    if isinstance(args, dict):
        return {k: _sanitize_tool_args(v) for k, v in args.items()}

    if isinstance(args, list):
        return [_sanitize_tool_args(item) for item in args]

    if isinstance(args, str):
        return _sanitize_rendering_string(args)

    return args


def _tool_result_preview(text: str, limit: int = 300) -> str:
    """只清理预览范围，跨边界的标记也要完整移除，结果等于先全量清理再截取。"""
    if len(text) <= limit:
        return _sanitize_rendering_string(text)
    # 每次删除标记后，补足预览并额外查看最长标记的尾部。
    offset = 0
    pieces = []
    lookahead = max(map(len, _SENSITIVE_MARKERS)) - 1
    while match := _SANITIZE_PATTERN.search(text, offset, offset + limit + lookahead):
        if match.start() >= offset + limit:
            break
        if match.start() > offset:
            pieces.append(text[offset : match.start()])
            limit -= match.start() - offset
        offset = match.end()
    pieces.append(text[offset : offset + limit])
    return "".join(pieces)


def _sanitize_result(result: Any) -> str:
    """
    清理工具结果中的渲染敏感标记。
    """
    if result is None:
        return ""
    if isinstance(result, str):
        return _sanitize_rendering_string(result)
    return str(result)


def make_text_block(text: Any) -> Dict[str, Any]:
    return {
        "type": "text",
        "text": str(text or ""),
    }


def make_tool_result_block(
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        result: Any = None,
        success: bool = True,
        tool_call_id: Optional[str] = None,
        diff: Optional[str] = None,
        echarts: Optional[str] = None,
) -> Dict[str, Any]:
    block = {
        "type": "tool_result",
        "name": str(tool_name or "tool"),
        "arguments": _sanitize_tool_args(arguments),
        "result": _sanitize_rendering_string("") if result is None else _sanitize_rendering_string(str(result)),
        "success": bool(success),
    }
    if tool_call_id:
        block["tool_call_id"] = str(tool_call_id)
    if diff:
        block["diff"] = diff
    if echarts:
        block["echarts"] = echarts
    return block


def ensure_content_blocks(content: Any) -> List[Dict[str, Any]]:
    """
    将任意格式的内容转换为标准 blocks 列表。

    支持类型：text, reasoning, tool_result, image_url, input_image, image, image_ref

    性能优化：简化类型检查逻辑，减少重复代码。
    """
    if content is None:
        return []

    if isinstance(content, list):
        blocks: List[Dict[str, Any]] = []
        for item in content:
            if isinstance(item, dict):
                item_type = item.get("type")
                if item_type == "text":
                    text = str(item.get("text", ""))
                    if text:
                        block = {"type": "text", "text": text}
                        if item.get("_output_phase") in ("process", "final", "stop_continuation"):
                            block["_output_phase"] = item["_output_phase"]
                        blocks.append(block)
                elif item_type in _IMAGE_BLOCK_TYPES:
                    # 图片块直接透传（含方案 1 落盘引用块，导出链不丢图）
                    blocks.append(dict(item))
                elif item_type == "reasoning":
                    reasoning_content = str(item.get("content", "") or "")
                    blocks.append({"type": "reasoning", "content": reasoning_content})
                elif item_type == "tool_result":
                    blocks.append(
                        make_tool_result_block(
                            tool_name=item.get("name", "tool"),
                            arguments=item.get("arguments", {}),
                            result=item.get("result", ""),
                            success=item.get("success", True),
                            tool_call_id=item.get("tool_call_id"),
                            diff=item.get("diff"),
                            echarts=item.get("echarts"),
                        )
                    )
                elif item_type == "context_activity":
                    from ...dependencies import activity_api
                    clean_activity = activity_api.clean_activity

                    if event := clean_activity(item.get("event")):
                        blocks.append({"type": "context_activity", "_output_phase": "process", "event": event})
                elif item_type == "custom":
                    # 自定义内容块：{ "type": "custom", "custom_type": "<type>", "data": {...} }
                    custom_type = item.get("custom_type", "")
                    data = item.get("data", {}) or {}
                    if custom_type:
                        blocks.append({
                            "type": "custom",
                            "custom_type": custom_type,
                            "data": data,
                        })
                else:
                    # 其他类型也当作文本处理
                    text = str(item.get("text", ""))
                    if text:
                        blocks.append({"type": "text", "text": text})
            elif item is not None:
                text = str(item)
                if text:
                    blocks.append({"type": "text", "text": text})
        return blocks

    text = str(content or "")
    return [make_text_block(text)] if text else []


def build_assistant_content(
        text: Any = "",
        tool_results: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    blocks: List[Dict[str, Any]] = []
    text_value = str(text or "")
    if text_value:
        blocks.append(make_text_block(text_value))

    for item in tool_results or []:
        if not isinstance(item, dict):
            continue
        blocks.append(
            make_tool_result_block(
                tool_name=item.get("name", "tool"),
                arguments=item.get("arguments", {}),
                result=item.get("result", item.get("content", "")),
                success=item.get("success", True),
                tool_call_id=item.get("tool_call_id"),
                diff=item.get("diff"),
            )
        )

    return blocks


def append_text_block(content: Any, text: Any) -> List[Dict[str, Any]]:
    """向 content 追加一段文本块，返回新的 block 列表。

    content 为 None 或空时返回只含该文本的列表；已是 list 且末项是 text block 时就地追加
    （流式高频调用，避免整体复制）。text 为空时原样返回规范化后的 content。
    """
    text_value = str(text or "")
    if not text_value:
        return ensure_content_blocks(content)

    # 性能优化：如果 content 已是 list 且末尾为 text block，就地追加避免重建列表
    # 流式输出时高频调用，避免每次复制全部 block
    if isinstance(content, list) and content and isinstance(content[-1], dict) and content[-1].get("type") == "text":
        content[-1]["text"] = str(content[-1].get("text", "")) + text_value
        return content

    blocks = ensure_content_blocks(content)
    blocks.append(make_text_block(text_value))
    return blocks


def content_to_text(
    content: Any, include_tool_results: bool = False, include_image_placeholder: bool = True
) -> str:
    if isinstance(content, str):
        return content

    texts: List[str] = []
    if type(content) is list:
        # 历史纯文本块只需读原文。遇到图片、工具或旧格式就整条交回原转换链。
        for block in content:
            if type(block) is not dict or block.get("type") != "text":
                break
            text = block.get("text", "")
            if type(text) is not str:
                break
            if text:
                texts.append(text)
        else:
            return "\n\n".join(texts).strip()
        texts.clear()

    for block in ensure_content_blocks(content):
        block_type = block.get("type")
        if block_type == "text":
            text = str(block.get("text", ""))
            if text:
                texts.append(text)
        elif include_image_placeholder and block_type in _IMAGE_BLOCK_TYPES:
            # 图片块输出占位符（导出/纯文本视图不丢图）。
            # include_image_placeholder=False：语义消费者（如审批弹窗的
            # user_goal）只要目标文本，占位符反而污染断言/展示（C2-3）。
            texts.append("[图片]")
        elif include_tool_results and block_type == "tool_result":
            name = str(block.get("name", "tool"))
            result = str(block.get("result", ""))
            snippet = result[:500]
            texts.append(f"[tool:{name}] {snippet}")
    return "\n\n".join(texts).strip()


def content_to_markdown(content: Any, *, render_custom=None) -> str:
    if isinstance(content, str):
        return content

    parts: List[str] = []
    # 性能优化：content 已为 list 时跳过 ensure_content_blocks 二次拷贝
    blocks = content if isinstance(content, list) else ensure_content_blocks(content)
    for block in blocks:
        block_type = block.get("type")
        if block_type == "context_activity":
            from ...dependencies import activity_api
            activity_label = activity_api.activity_label
            clean_activity = activity_api.clean_activity

            if event := clean_activity(block.get("event")):
                parts.append(activity_label(event))
        elif block_type == "custom":
            custom_type = block.get("custom_type", "")
            data = block.get("data", {}) or {}
            rendered = render_custom(custom_type, data) if render_custom is not None else None
            parts.append(rendered if rendered is not None else f"[自定义内容块: {custom_type}]")
        elif block_type == "reasoning":
            # 思考内容：输出为 <think> 标签，由渲染器 _inject_think_cards 处理
            reasoning_content = str(block.get("content", "") or "")
            if reasoning_content:
                parts.append(f"<think>{reasoning_content}</think>")
        elif block_type in _IMAGE_BLOCK_TYPES:
            # 图片块转为 markdown 图片引用（image_ref 无 url 走 [图片] 占位）
            image_url = ""
            if block_type == "image_url":
                image_data = block.get("image_url", {}) or {}
                image_url = str(image_data.get("url", ""))
            if image_url:
                if image_url.startswith("data:image"):
                    parts.append("![image](uploaded_image)")
                else:
                    parts.append(f"![image]({image_url})")
            else:
                parts.append("[图片]")
        elif block_type == "text":
            text = str(block.get("text", ""))
            if text:
                parts.append(text)
        elif block_type == "tool_result":
            # 渲染源瘦身：inline（单行卡：无折叠、无 body）与 none（不渲染）形态的块，
            # UI 完全不展示结果内容 —— 结果只服务模型上下文。这类字段（result/diff/
            # echarts）不进渲染用 markdown：markdown 变短 → 每轮重渲染少扫一遍。
            # 形态由插件注册的 render_mode 声明，主程序不按工具名写死。
            _render_mode = _lookup_render_mode(block.get("name", ""))
            if _render_mode == "none":
                continue
            _hide_payload = _render_mode == "inline"
            # 直接从 block 中提取关键参数，避免 JSON 序列化问题
            args = block.get("arguments", {}) or {}

            # 生成安全的参数字符串表示
            if isinstance(args, dict) and args:
                # 按 value 类型排序：字符串优先显示（如 path），复杂类型（list/dict）放后面
                # 这样即使 JSON 被截断，关键短字段如 path 也不会丢失
                strings = []
                others = []
                for item in args.items():
                    (strings if isinstance(item[1], str) else others).append(item)
                strings.sort(key=lambda item: len(item[1]))
                # path + 大型 payload 很常见。仅在多个非字符串字段之间需要比较长度。
                if len(others) > 1:
                    others.sort(key=lambda item: len(str(item[1])))
                args_parts = []
                for k, v in (*strings, *others):
                    if isinstance(v, str):
                        if len(v) > 200:
                            # 截断长字符串但保留 JSON 合法性
                            truncated = v[:200].replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
                            truncated = _sanitize_result(truncated)
                            args_parts.append(f'"{k}": "{truncated}..."')
                        else:
                            # 短字符串完整保留（如 path）
                            safe_v = v.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
                            safe_v = _sanitize_result(safe_v)
                            args_parts.append(f'"{k}": "{safe_v}"')
                    else:
                        # 非字符串类型（list/dict）：完整序列化，不截断
                        # 原因：截断会产生非法 JSON，导致 _render_tool_block_content
                        # 解析失败，参数预览信息（如"更新待办（3项）"的计数）丢失。
                        # 仅在极端异常大时（>50KB）做安全截断。
                        serialized = _tool_argument_json(v)
                        args_parts.append(f'"{k}": {_sanitize_result(serialized)}')
                args_json = "{" + ", ".join(args_parts) + "}"
            else:
                args_json = "{}"

            # 处理 result：清理可能影响渲染的标签
            result_raw = str(block.get("result", ""))
            # question 工具的回答可能包含多个问题，不截断
            if block.get("name") == "question":
                result_escaped = _sanitize_result(result_raw)
            elif _hide_payload:
                result_escaped = ""
            else:
                result_escaped = _tool_result_preview(result_raw)

            success = bool(block.get("success", True))
            tool_call_id = block.get("tool_call_id", "")

            # 读取 diff 字段（用于 inline diff 展示）
            diff_raw = "" if _hide_payload else (block.get("diff", "") or "")
            diff_escaped = ""  # 显式初始化，避免 LSP 误报未绑定
            if diff_raw:
                # diff 多行内容，直接嵌入
                diff_escaped = _sanitize_result(str(diff_raw))

            # 读取 echarts 字段（用于 DAG 图展示）
            echarts_raw = "" if _hide_payload else (block.get("echarts", "") or "")

            tool_lines = [
                "<tool>",
                f"name: {block.get('name', 'tool')}",
                f"args: {args_json}",
                f"result: {result_escaped}",
            ]
            if diff_raw:
                tool_lines.append("diff:")
                tool_lines.append(diff_escaped)
            tool_lines.append(f"success: {success}")
            # 保留 tool_call_id 用于差异对比功能
            if tool_call_id:
                tool_lines.append(f"tool_call_id: {tool_call_id}")
            # echarts 图表：嵌入 tool 块内部，由 _render_tool_block_content 渲染
            if echarts_raw:
                tool_lines.append("echarts:")
                tool_lines.append(echarts_raw)
            tool_lines.append("</tool>")
            parts.append("\n".join(tool_lines))
    return "\n\n".join(part for part in parts if part).strip()






def normalize_tool_call(tool_call: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(tool_call, dict):
        return None

    function = tool_call.get("function", {})
    if not isinstance(function, dict):
        return None
    function_name = str(function.get("name", "") or "").strip()
    function_arguments = function.get("arguments", "{}")
    if isinstance(function_arguments, dict):
        # [候选1] dict 入参直用：跳过 dumps→loads round-trip（序列化次数 2→1）。
        # 等价性：原链路 dumps(dict)→loads 的 JSON round-trip 对 int/float/str/
        # None/bool/嵌套容器/键序均幂等；tuple 经 dumps 已转 array，直用同结果。
        # 非法值（如 datetime）原链路在首个 dumps 即抛 TypeError，现推迟到最终
        # dumps 处抛出，异常类型与消息一致。
        parsed_arguments = function_arguments
    else:
        function_arguments = str(function_arguments or "{}")
        try:
            parsed_arguments = json.loads(function_arguments)
        except Exception:
            parsed_arguments = {}

    if not isinstance(parsed_arguments, dict):
        parsed_arguments = {}

    normalized = {
        "id": str(tool_call.get("id", "") or ""),
        "type": str(tool_call.get("type", "function") or "function"),
        "function": {
            "name": function_name,
            "arguments": json.dumps(parsed_arguments).decode("utf-8"),
        },
    }
    # 🔧 透传 Gemini thought_signature（历史存档/加载也走 normalize_message，必须保留）
    sig = tool_call.get("thought_signature")
    if sig:
        normalized["thought_signature"] = deepcopy(sig)
    return normalized


# 工具成果条目的落库上限：条目来自任意插件 dict，原样写入会让 messages BLOB 无限膨胀
_ARTIFACT_MAX_ITEMS = 50
_ARTIFACT_TEXT_LIMIT = 300
_ARTIFACT_META_LIMIT = 8


def normalize_artifact_items(raw: Any) -> List[Dict[str, Any]]:
    """工具成果条目白名单归一化（落库与历史恢复共用）

    只保留展示所需字段并封顶条数/长度：成果栏只需要 path/kind/name/description/
    caption/尺寸/meta，其他字段（插件私有数据、大文本）不落库。坏条目静默丢弃。
    """
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw[:_ARTIFACT_MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        if not path:
            continue
        clean: Dict[str, Any] = {"path": path[:1024]}
        for key in ("kind", "name", "description", "caption"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                clean[key] = value.strip()[:_ARTIFACT_TEXT_LIMIT]
        for key in ("width", "height", "size"):
            value = item.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                clean[key] = value
        meta = item.get("meta")
        if isinstance(meta, dict):
            clean_meta: Dict[str, Any] = {}
            for k, v in islice(meta.items(), _ARTIFACT_META_LIMIT):
                if not isinstance(k, str):
                    continue
                if isinstance(v, str):
                    clean_meta[k] = v[:200]
                elif isinstance(v, (int, float, bool)):
                    clean_meta[k] = v
            if clean_meta:
                clean["meta"] = clean_meta
        out.append(clean)
    return out


def user_turn_id(message) -> str | None:
    """读取用户提问的持久标识，兼容没有标识的历史消息。"""
    if isinstance(message, dict) and message.get("role") == "user":
        value = message.get("_turn_id")
        if isinstance(value, str) and value:
            return value
    return None


def counts_as_session_input(msg: dict) -> bool:
    """统计真实会话输入，系统投递的上下文事件不占用户轮次。"""
    if msg.get("role") != "user" or msg.get("_hook_injected") is True:
        return False
    return not msg.get("_hook_event") or msg.get("_hook_event") == "TeamMail" or user_turn_id(msg) is not None


def find_turn_index(messages, turn_id: str) -> int | None:
    """在规范消息中解析当前轮号；失效或重复的标识都无法唯一定位。"""
    found = None
    index = 0
    for message in messages:
        if message.get("role") != "user" or _is_hook_message(message):
            continue
        if user_turn_id(message) == turn_id:
            if found is not None:
                return None
            found = index
        index += 1
    return found


# 只对字段已知的普通文本跳过工具、轨迹、附件等扩展字段检查。新增字段自动回到完整路径。
_PLAIN_TEXT_FIELDS = frozenset(
    {"role", "content", "timestamp", "ts_ms", "_turn_id", "params", "model_name", "provider_name", "_output_phase"}
)
_OUTPUT_PHASES = ("process", "final", "stop_continuation")


def _restore_legacy_hook(message: dict, normalized: dict, *, include_team_mail: bool) -> None:
    event = _check_hook_content(normalized.get("content", ""), include_team_mail=include_team_mail)
    if event is not None:
        # 同步补写原记录，下次持久化不必再从正文识别。
        normalized["_hook_event"] = message["_hook_event"] = event


def normalize_message(message: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(message, dict):
        return None

    role = message.get("role", "")
    if type(role) is not str or role not in VALID_MESSAGE_ROLES:
        role = str(role or "").strip()
        if role not in VALID_MESSAGE_ROLES:
            return None

    # 只共享白名单中的固定标识，用户正文和自定义模型名不进入全局字符串表。
    normalized: Dict[str, Any] = {"role": intern(role) if type(role) is str else role}
    hook_event = message.get("_hook_event")
    if not isinstance(hook_event, str):
        # 旧记录中损坏的可选标记不应阻止整段历史打开。
        hook_event = None
    turn_id = user_turn_id(message) if role == "user" else None
    # 子代理完成/进展事件本身就代表内部投递。旧版不同版本的文案前缀并不
    # 稳定，因此迁移依据事件身份，避免依赖正文格式再次漏判。
    raw_content = message.get("content", "")
    legacy_text = None
    internal_subagent = False
    if role == "user" and hook_event in {"SubAgentFinished", "SubAgentMessage"}:
        internal_subagent = message.get("_hook_injected") is True
        if not internal_subagent:
            legacy_text = content_to_text(raw_content)
            internal_subagent = legacy_text.startswith(("子代理任务完成", "子代理进展", "子代理提问"))
    if turn_id and not internal_subagent:
        normalized["_turn_id"] = turn_id
    delivery_id = message.get("_delivery_id")
    if isinstance(delivery_id, str) and delivery_id:
        normalized["_delivery_id"] = delivery_id
    elif internal_subagent and turn_id:
        normalized["_delivery_id"] = turn_id
    if message.get("_hook_injected") is True:
        normalized["_hook_injected"] = True
    elif internal_subagent:
        normalized["_hook_injected"] = True
    if message.get("_interject_pending") is True:
        normalized["_interject_pending"] = True
    if role == "assistant" and message.get("_interrupted_by_user") is True and not message.get("tool_calls"):
        normalized["_interrupted_by_user"] = True

    if stamp := message.get("timestamp"):
        normalized["timestamp"] = str(stamp)

    # 毫秒级时间戳（所有 role 通用）。``timestamp`` 只有秒级精度，同秒连发的
    # 多条消息（hook 注入、并行工具结果）排不出先后 → 轨迹分析必需的字段。
    # ⚠️ 新字段必须加进这个白名单，否则会被 consolidate_messages 剥掉。
    ts_ms = message.get("ts_ms")
    if type(ts_ms) is int:
        if ts_ms > 0:
            normalized["ts_ms"] = ts_ms
    elif ts_ms is not None and isinstance(ts_ms, (int, float)) and not isinstance(ts_ms, bool) and ts_ms > 0:
        normalized["ts_ms"] = int(ts_ms)

    if (
        type(message) is dict
        and role in ("user", "assistant")
        and type(raw_content) is str
        and len(message) <= len(_PLAIN_TEXT_FIELDS)
        and _PLAIN_TEXT_FIELDS.issuperset(message)
    ):
        if role == "assistant" and not raw_content:
            return None
        normalized["content"] = raw_content
        if role == "user":
            params = message.get("params")
            normalized["params"] = deepcopy(params) if params and isinstance(params, dict) else {}
        elif (phase := message.get("_output_phase")) in _OUTPUT_PHASES:
            normalized["_output_phase"] = intern(phase) if type(phase) is str else phase
        if model := message.get("model_name"):
            normalized["model_name"] = str(model)
        if role == "assistant" and (provider := message.get("provider_name")):
            normalized["provider_name"] = str(provider)
        _restore_legacy_hook(message, normalized, include_team_mail=role == "user" and not turn_id)
        return normalized

    # 工具执行分阶段耗时 {perm, exec, other, total}（毫秒，运行时 写入）
    ptc_trace = message.get("ptc_trace")
    if isinstance(ptc_trace, dict):
        normalized["ptc_trace"] = deepcopy(ptc_trace)

    phases = message.get("trace_phases")
    if isinstance(phases, dict) and phases:
        normalized["trace_phases"] = {str(k): float(v) for k, v in phases.items() if isinstance(v, (int, float))}

    # message_extras 剥离哨兵（session_repository 写库时打上的绝对索引）。
    # 历史会话加载后渲染前会经本函数重建消息，若在此剥掉哨兵，
    # materialize_batch_with_extras 找不到索引 → 剥离的 arguments/diff/
    # reasoning_content 永远补不回 → 工具折叠框预览参数全空（2026-09-08 回归）。
    x_idx = message.get("_x_idx")
    if isinstance(x_idx, int) and not isinstance(x_idx, bool):
        normalized["_x_idx"] = x_idx
        if isinstance(message.get("_x_ref"), str):
            normalized["_x_ref"] = message["_x_ref"]

    # 消息身份快照（发送者头像 + 名称）。与 `_x_idx` 同理：白名单外字段会被
    # 本函数剥掉，而身份必须随消息落库并在历史加载后原样回显（切助手不改写旧消息）。
    # 不进 API 请求：serializer 显式构造 role/content/tool_calls 等字段，不整体拷贝。
    identity = message.get("_identity")
    if isinstance(identity, dict):
        clean_identity = {
            str(k): str(v) for k, v in identity.items() if isinstance(k, str) and isinstance(v, str) and v
        }
        if clean_identity.get("name"):
            normalized["_identity"] = clean_identity
    if isinstance(message.get("_subagent_mail"), dict) and message["_subagent_mail"]:
        normalized["_subagent_mail"] = deepcopy(message["_subagent_mail"])
    if role == "user" and message.get("_hook_event") == "TeamMail" and message.get("_team_mail"):
        normalized["_team_mail"] = team_mail_envelope(message["_team_mail"])

    if role == "assistant":
        content = content_to_text(raw_content)
        if content:
            normalized["content"] = content
        if isinstance(calls := message.get("tool_calls"), (list, tuple)):
            tool_calls = [item for call in calls if (item := normalize_tool_call(call))]
            if tool_calls:
                normalized["tool_calls"] = tool_calls
        if isinstance(message.get("_context_activity"), list):
            from ...dependencies import activity_api
            clean_activity = activity_api.clean_activity

            events = [event for item in message["_context_activity"][-8:] if (event := clean_activity(item))]
            if events:
                normalized["_context_activity"] = events
        if (phase := message.get("_output_phase")) in _OUTPUT_PHASES:
            normalized["_output_phase"] = intern(phase) if type(phase) is str else phase
        # DeepSeek V4 thinking mode: 保留 reasoning_content
        reasoning = message.get("reasoning_content")
        # 保留显式空值：DeepSeek/Console thinking + tool_calls 协议要求字段存在。
        if reasoning is not None:
            normalized["reasoning_content"] = str(reasoning)
        if message.get("round_id"):
            normalized["round_id"] = str(message.get("round_id"))
        if message.get("model_name"):
            normalized["model_name"] = str(message.get("model_name"))
        if message.get("provider_name"):
            normalized["provider_name"] = str(message.get("provider_name"))
        if message.get("config_id"):
            normalized["config_id"] = str(message.get("config_id"))
        if (elapsed := message.get("elapsed")) is not None and not isinstance(elapsed, bool):
            # 老记录可能以字符串保存秒数。无效的可选耗时不能阻止整段历史打开。
            try:
                seconds = float(elapsed)
            except (TypeError, ValueError, OverflowError):
                pass
            else:
                if math.isfinite(seconds):
                    normalized["elapsed"] = seconds
        # 单次 LLM 调用耗时（毫秒，运行时 写入）—— 持久化后重新加载
        # 会话也能看到真实耗时，不再依赖只存在于内存里的实时信号。
        llm_ms = message.get("elapsed_ms")
        if isinstance(llm_ms, (int, float)) and not isinstance(llm_ms, bool) and llm_ms > 0:
            normalized["elapsed_ms"] = float(llm_ms)
        # 首 token 延迟（毫秒，运行时 写入）—— 轨迹统计（吞吐量/生成时长）用
        ttft_ms = message.get("ttft_ms")
        if isinstance(ttft_ms, (int, float)) and not isinstance(ttft_ms, bool) and ttft_ms > 0:
            normalized["ttft_ms"] = float(ttft_ms)
        if isinstance(message.get("token_usage"), dict):
            normalized["token_usage"] = deepcopy(message["token_usage"])
        if isinstance(transport := message.get("_model_transport"), dict):
            normalized["_model_transport"] = deepcopy(transport)
        # 保留 _hook_event 标记，确保能通过 save/load 持久化
        if hook_event is not None:
            normalized["_hook_event"] = hook_event
        else:
            # 迁移旧数据：无 _hook_event 但内容格式匹配的 → 自动补上标记
            _restore_legacy_hook(message, normalized, include_team_mail=False)

        # 流式中途周期落盘的「残缺回复」标记（main_widget._flush_partial_reply）。
        # 崩溃恢复后这条消息仍在（正常结束会被 worker 的完整消息整体替换掉），
        # 发送前必须剔除，否则把半截回复当正常历史发给模型。
        # 与 _x_idx / _identity 同理：白名单外字段会被本函数剥掉，标记一丢就
        # 再也分不清「模型真说完了」和「进程死在半路」。
        if message.get("_partial"):
            normalized["_partial"] = True

        # 轻量读出的旧消息只有 _x_idx/_x_ref 哨兵、正文和剥离字段待补载：
        # 仅凭当前缺 reasoning_content 判定为空会丢弃消息并让后续 extras 索引错位。
        if (
            not normalized.get("content")
            and not normalized.get("tool_calls")
            and not normalized.get("reasoning_content")
            and "_x_idx" not in normalized
        ):
            return None
        return normalized

    if role == "tool":
        tool_call_id = str(message.get("tool_call_id", "") or "").strip()
        if not tool_call_id:
            return None
        normalized["tool_call_id"] = tool_call_id
        normalized["content"] = content_to_text(raw_content)
        normalized["name"] = str(message.get("name", "tool") or "tool")
        # 🛡️ 不伪造空 arguments：轻量剥离消息（无 arguments 键）normalize 后
        # 若带上空 dict，extract_offload_fields 会误判「无剥离字段」，配合
        # _write_extras 全删全插造成历史参数数据静默丢失（2026-09-12 回归）。
        # 保留「键缺失」语义，让剥离状态穿透保存链可见。
        if "arguments" in message:
            normalized["arguments"] = deepcopy(message["arguments"])
        normalized["success"] = bool(message.get("success", True))
        if message.get("_context_ingested"):
            normalized["_context_ingested"] = True
        # 仅保留工具组 ID 和投影类别/指纹，不保存发送副本或临时指令。
        ids = message.get("_parallel_ids")
        if isinstance(ids, list) and len(ids) >= 2 and all(isinstance(v, str) and v for v in ids):
            normalized["_parallel_ids"] = list(ids)
        choice = message.get("_tool_projection")
        if isinstance(choice, list) and len(choice) == 3 and all(isinstance(v, str) and len(v) <= 64 for v in choice):
            normalized["_tool_projection"] = list(choice)
        if message.get("round_id"):
            normalized["round_id"] = str(message.get("round_id"))
        if message.get("diff"):
            normalized["diff"] = str(message.get("diff"))
        if message.get("anchors"):
            normalized["anchors"] = str(message.get("anchors"))
        if message.get("echarts"):
            normalized["echarts"] = str(message.get("echarts"))
        # 成果条目：重开会话时卡片成果栏据此重建（旧实现只在内存里挂栏，
        # 切会话/重启后成果不可追溯）
        artifacts = normalize_artifact_items(message.get("artifacts"))
        if artifacts:
            normalized["artifacts"] = artifacts
        return normalized

    # 用户消息：如果含图片块，保留原始 list 格式；否则转为文本
    if role == "user":
        if isinstance(raw_content, list) and _has_image_content(raw_content):
            normalized["content"] = _clean_multimodal_blocks(raw_content)
        else:
            normalized["content"] = legacy_text if legacy_text is not None else content_to_text(raw_content)
        if (internal_subagent or "_subagent_mail" in normalized) and isinstance(normalized["content"], str):
            from .subagent_quote import public_mail_content

            normalized["content"], mail = public_mail_content(normalized["content"], normalized.get("_subagent_mail"))
            if mail is not None:
                normalized["_subagent_mail"] = mail
        params = message.get("params")
        normalized["params"] = deepcopy(params) if params and isinstance(params, dict) else {}
        # 图片附件路径标记（UI 恢复会话时渲染缩略图预览用），同 _hook_event 一样
        # 必须显式保留，否则会被 consolidate_messages 剥掉
        atts = message.get("_image_attachments")
        if isinstance(atts, list) and atts:
            normalized["_image_attachments"] = [str(p) for p in atts if p]
        # 原始输入元数据（全量附件 + 占位符正文）：「撤销到这里」保真回填依赖，
        # 同样必须显式保留
        input_atts = message.get("_input_attachments")
        if isinstance(input_atts, list) and input_atts:
            normalized["_input_attachments"] = [str(p) for p in input_atts if p]
        if isinstance(message.get("_session_refs"), list) and message["_session_refs"]:
            normalized["_session_refs"] = deepcopy(message["_session_refs"])
            if isinstance(message.get("_session_snapshots"), dict):
                normalized["_session_snapshots"] = deepcopy(message["_session_snapshots"])
        raw_input = message.get("_raw_input_text")
        if isinstance(raw_input, str) and (raw_input or normalized.get("_input_attachments")):
            normalized["_raw_input_text"] = raw_input
    else:
        normalized["content"] = content_to_text(raw_content)

    if message.get("model_name"):
        normalized["model_name"] = str(message.get("model_name"))
    # 保留 _hook_event 标记，确保能通过 save/load 持久化
    if hook_event is not None:
        normalized["_hook_event"] = hook_event
        if hook_event == "SessionStart" and message.get("_handoff_received") is True:
            normalized["_handoff_received"] = True
            handoff_content = message.get("_handoff_content")
            if isinstance(handoff_content, str) and handoff_content.strip():
                normalized["_handoff_content"] = handoff_content
    else:
        # 迁移旧数据：为 user 角色的 hook 格式消息补上 _hook_event。
        # include_team_mail=True（Bug11）：TeamMail 是 user 角色，历史数据
        # （内容为 📨 + 任务邮件 但无标记）在此补 _hook_event="TeamMail"，
        # 使 F2/F4 统一的 round 口径对旧数据生效。assistant 分支（L725 前）
        # 不启用 TeamMail 识别，避免 AI 回复引用邮件文本被误标。
        # 现代输入已有独立 turn_id。用户粘贴一封邮件的原文不能变成可跳转的来信。
        _restore_legacy_hook(message, normalized, include_team_mail=not turn_id)
    return normalized


def _purge_invalidated(cache: dict) -> None:
    """清理当前线程的原始消息和规范化投影，保留其余会话的缓存。"""
    last = cache.get("version", 0)
    if last == _invalidation_version:
        return
    from ...dependencies import base_tokens

    entries = cache["_entries"]
    with _invalidate_lock:
        version = _invalidation_version
        reset = version - last > _PENDING_INVALIDATE_MAX
        stale = set()
        for key, stamp in reversed(_pending_invalidate.items()):
            if stamp <= last:
                break
            stale.add(key)
        cache["version"] = version
        retired = []
        if reset:
            retired.extend(entries.values())
            entries.clear()
        else:
            for cache_key in tuple(entries):
                if cache_key[0] in stale:
                    retired.append(entries.pop(cache_key))
                    stale.add(id(retired[-1][2]))
    if reset:
        base_tokens.clear_session_token_caches(keep_text_estimates=True)
    else:
        base_tokens.discard_message_tokens(stale)


def _without_pending(messages: list, first: int) -> list:
    """规范化时已记录第一条占位，发送时只筛选它之后的消息。"""
    if first < 0:
        return messages
    ready = messages[:first]
    for index in range(first + 1, len(messages)):
        item = messages[index]
        if not item.get("_interject_pending") and not is_pending_mail(item):
            ready.append(item)
    return ready


def consolidate_messages(
    messages: List[Dict[str, Any]], *, owner: Any = None, exclude_pending: bool = False
) -> List[Dict[str, Any]]:
    """
    保持消息列表平坦，不再合并。
    每个 assistant 消息只包含自己的内容和 tool_calls。
    每个 tool 结果独立为一条 tool 消息。

    使用增量缓存：调用方传入同一个列表对象时，只 normalize 新增的消息；
    对末尾消息元数据的原地补写（流式收尾）至少重建整个尾部窗口。
    消息列表只追加（长度增加）或整体替换（id 变化），不原地修改历史条目。

    [B1] ``owner``：主表宿主（如持有 messages 的 ChatSession）。提供后缓存
    条目挂 weakref 探针，宿主释放后条目自动失效（下次访问即剔除），消除
    worker 线程 TLS 里的旧会话投影滞留。不传时行为与旧实现完全一致。

    ``exclude_pending``：仅请求上下文跳过尚未交付的插话和子代理来信，持久化仍保留全部消息。
    """
    if messages is None:
        return []
    cache = _get_consolidate_cache()
    _purge_invalidated(cache)
    entries = cache["_entries"]
    cache_key = (id(messages), _msg_head_key(messages))
    n = len(messages)

    cached = entries.get(cache_key)
    if cached is not None:
        # [B1] 宿主探针失效检查：宿主已释放 → 条目即刻剔除（视为未命中）
        cached_owner_ref = cached[3]
        if cached_owner_ref is not None and cached_owner_ref() is None:
            # 由 _set_consolidate_cache 在重算后统一移除旧投影和相应的估算缓存。
            cached = None
    # 等长替换及深层图片引用编辑无法仅通过地址或长度识别。
    if cached is not None and cached[5] is not None and n >= cached[0]:
        same_owner = cached[3] is not None and cached[3]() is owner and getattr(owner, "_messages", None) is messages
        version = getattr(owner, "_messages_version", None) if same_owner else None
        if not cached[5].matches(messages, version):
            cached = None

    start = 0
    first_pending = -1
    block_lists = []
    normalized: List[Dict[str, Any]] = []
    if cached is not None and n >= cached[0]:
        cached_n, cached_tail, cached_norm, owner_ref, pending, cached_blocks = cached
        if _msg_tail_features(messages, cached_n) == cached_tail:
            if n == cached_n:
                with _invalidate_lock:
                    if entries.get(cache_key) is cached:
                        entries.move_to_end(cache_key)
                return _without_pending(cached_norm, pending) if exclude_pending else cached_norm
            start = cached_n
            normalized = list(cached_norm)
        elif (
            cached_n > _TAIL_CHECK_W
            and len(cached_norm) == cached_n
            and owner is not None
            and owner_ref is not None
            and owner_ref() is owner
            and getattr(owner, "_messages", None) is messages
        ):
            # 流式收尾可能同时补写多条元数据。按会话的追加约定重算整个可变窗口，
            # 不修改此前发给工作线程的快照。有无效消息被过滤时，原始位置不能直接用于切片。
            start = cached_n - _TAIL_CHECK_W
            normalized = cached_norm[:start]
        if 0 <= pending < len(normalized):
            first_pending = pending
        if start and cached_blocks:
            block_lists = [entry for entry in cached_blocks.blocks if entry[0] < start]

    for index, message in enumerate(messages[start:] if start else messages, start):
        item = normalize_message(message)
        if isinstance(message, dict) and isinstance(raw_blocks := message.get("content"), list):
            projected = item.get("content") if item else None
            block_lists.append((index, projected if projected == raw_blocks else deepcopy(raw_blocks)))
        if item:
            if first_pending < 0 and (
                "_interject_pending" in item or ("_subagent_mail" in item and is_pending_mail(item))
            ):
                first_pending = len(normalized)
            normalized.append(item)

    snapshots = _BlockSnapshots(block_lists, getattr(owner, "_messages_version", None)) if block_lists else None
    _set_consolidate_cache(
        cache_key, n, normalized, _msg_tail_features(messages, n), _weak_owner_ref(owner), first_pending, snapshots
    )
    return _without_pending(normalized, first_pending) if exclude_pending else normalized


def truncate_messages_at(messages: List[Dict[str, Any]], index: int) -> List[Dict[str, Any]]:
    """把消息列表截断到 ``index``（**含**该条），并修好工具调用配对。

    用于「从这里分支」的消息级截断。OpenAI 协议要求每个 ``tool`` 消息前面必须有
    声明它的 ``assistant(tool_calls[i].id)``，且每个已声明的 tool_call 都应有
    对应结果；否则后续请求被 API 拒绝（"tool_call_id not found" /
    "missing tool response"）。因此单纯切片不够，必须补齐：

    1. **补齐缺失的调用方**：``index`` 落在某条 ``tool`` 上，而声明它的
       assistant 位于更前面（正常情形，天然包含）—— 无需处理；但若该 tool 的
       ``tool_call_id`` 在截断结果里找不到声明者（历史数据异常 / hook 注入的
       孤立结果），则该 tool 一并丢弃。
    2. **剥掉悬空的声明**：``index`` 落在某条 ``assistant`` 上，而它的
       ``tool_calls`` 结果落在截断点之后 → 从该条 assistant 里移除这些还没有
       结果的 tool_call；全部被移除且正文为空时，整条丢弃（避免空 assistant）。
       保留 ``multiple_edit`` / 并行工具的**已有结果的那部分**调用，其余剥掉。

    Args:
        messages: 已 ``consolidate_messages`` 的规范消息（角色 / tool_calls 结构完整）。
        index: 截断点（含）。越界自动夹到 ``[0, len-1]``。

    Returns:
        截断并修复配对后的新列表（元素为浅引用，调用方需 deepcopy）。
    """
    if not messages:
        return []
    index = max(0, min(int(index), len(messages) - 1))
    # 调用 ID 可能跨轮复用，只在当前助手的调用组内配对。保留组内交错的 hook。
    out: List[Dict[str, Any]] = []
    declared: dict[str, dict] = {}
    answered: set[str] = set()
    active = -1

    def close_group():
        message = out[active]
        if len(answered) != len(message["tool_calls"]):
            kept = [call for tid, call in declared.items() if tid in answered]
            if kept:
                out[active] = {**message, "tool_calls": kept}
            elif message.get("content") or message.get("reasoning_content"):
                out[active] = dict(message)
                del out[active]["tool_calls"]
            else:
                del out[active]
        declared.clear()
        answered.clear()

    single = ""
    for msg in islice(messages, index + 1):
        role = msg.get("role")
        if role == "tool":
            tid = str(msg.get("tool_call_id") or "")
            if single and tid == single:
                single = ""
                active = -1
            elif tid in declared and tid not in answered:
                answered.add(tid)
            else:
                continue
        elif role == "assistant" or (active >= 0 and role == "user" and not _is_hook_message(msg)):
            if active >= 0:
                close_group()
                active = -1
                single = ""
            if role == "assistant" and (calls := msg.get("tool_calls")):
                if not isinstance(calls, (list, tuple)):
                    if msg.get("content") or msg.get("reasoning_content"):
                        out.append({key: value for key, value in msg.items() if key != "tool_calls"})
                    continue
                active = len(out)
                # 最常见的单个调用直接消费，无需建表或回看助手消息。
                if len(calls) == 1 and isinstance(calls[0], dict):
                    single = str(calls[0].get("id") or "")
                else:
                    for call in calls:
                        if isinstance(call, dict) and call.get("id"):
                            declared.setdefault(str(call["id"]), call)
        out.append(msg)
    if active >= 0:
        close_group()
    return out


def get_user_round_ranges(
    messages: List[Dict[str, Any]], *, consolidated: bool = False
) -> List[tuple[int, int]]:
    """
    计算每个 user round 的起止索引。

    Round 范围向前扩展：包含 user 消息之前的所有 hook 消息
    （PreUserMessage、PreToolUse 等除 SessionStart 外的 hook），
    删除 round 时这些 hook 会被一起删除，避免重复堆叠。

    SessionStart 视为会话级上下文，不纳入任何 round 范围，
    删除首个 round 时不会连带删除。

    关键设计：先计算每个 round 的 start（向前回溯 hook），
    再用下一个 round 的 start 作为本 round 的 end，
    避免 hook 消息同时属于两个 round。
    """
    canonical_messages = messages if consolidated else consolidate_messages(messages or [])
    # 跳过 hook 合成消息（如 Stop block 续命注入的 user 消息），
    # 不作为 round 起点。续命回复纳入前一个真实 user round 范围，
    # 与 build_node_preview_data 的节点过滤保持一致。
    # TeamMail 分两种形态：流式 hook 注入的邮件只渲染引用、不占 round（口径与
    # 渲染 batch 一致，否则撤回/删除按 round_index 定位会错删）；非流式的
    # 普通任务邮件是真实用户消息，照常占 round。判据见 _is_hook_message。
    # 连续 hook 中第一个非 SessionStart 消息可能属于下一个用户轮次。
    # 真正遇到该轮时才能确定上一轮的终点，不另外保存两份索引。
    ranges: List[tuple[int, int]] = []
    previous = pending = None
    for idx, msg in enumerate(canonical_messages):
        if msg.get("role") == "user" and not _is_hook_message(msg):
            start = idx if pending is None else pending
            if previous is not None:
                ranges.append((previous, start))
            previous = start
            pending = None
        elif event := msg.get("_hook_event"):
            if pending is None and event != "SessionStart":
                pending = idx
        else:
            pending = None
    if previous is not None:
        ranges.append((previous, len(canonical_messages)))
    return ranges


# 预编译 hook 内容格式正则（模块级复用，避免重复编译）
_HOOK_CONTENT_PATTERN = re.compile(
    r'<system-reminder>\s*<([a-z0-9-]+-hook)>.*?</\1>\s*</system-reminder>',
    re.DOTALL
)

# 宽匹配：剥除混入消息内容里的整段 system-reminder 注入
# （覆盖无内层 hook 标签的裸注入形态，_HOOK_CONTENT_PATTERN 只认双标签）
_SYSTEM_REMINDER_BLOCK_PATTERN = re.compile(
    r"<system-reminder>.*?</system-reminder>",
    re.DOTALL,
)

# 流式 hook 注入的团队邮件标签：_format_hook_output("TeamMail", ..., 
# wrap_system_reminder=False) 生成 `<team-mail-hook>…</team-mail-hook>`。
# 非流式的普通任务邮件是纯文本 `📨 …`，不带该标签（仍应渲染）。
_TEAM_MAIL_HOOK_TAG = re.compile(r"<team-?mail-hook>", re.IGNORECASE)
_TEAM_HEADER = re.compile(r"^📨\s*(?:\*\*)?来自\s*\[([^\]\n]+)\]\s*的任务邮件[：:](?:\*\*)?\s*")
_TEAM_INSTRUCTION = "（以上是系统自动注入的团队成员任务邮件，请根据上下文酌情处理）"


# ── 团队邮件正文注入上限 ──
# 单封邮件正文（含团队任务前缀）超过上限即截断：保留头尾，模型可通过
# team_task(read_mail) 按页读取完整正文，避免依赖成员不一定拥有的文件 read 工具。
# 0 = 不截断（回退开关）。实测 709 条邮件：限 4000 省 19.9%，限 3000 省 28.6%。
_TEAM_MAIL_INJECT_MAX = 4000
_TEAM_MAIL_HEAD_KEEP = 3200
_TEAM_MAIL_TAIL_KEEP = 800


def _clip_team_mail_desc(task_desc: str, mail: dict) -> str:
    """按注入上限截断邮件正文，并给出可用工具分页读取的邮件编号。"""
    limit = _TEAM_MAIL_INJECT_MAX
    if not limit or len(task_desc) <= limit:
        return task_desc
    head = task_desc[: _TEAM_MAIL_HEAD_KEEP]
    tail = task_desc[-_TEAM_MAIL_TAIL_KEEP :]
    read_hint = f'team_task(action="read_mail", task_id="{mail.get("id", "")}")'
    return (
        f"{head}\n\n...[邮件正文已截断，完整内容可调用 {read_hint} 分页读取]...\n\n{tail}"
    )


def team_mail_content(mail: dict, *, injected: bool = False) -> str:
    """成员前台、后台和工作线程兜底共用收信格式和分页读取入口。"""
    from ...dependencies import tools_team_members

    sender = tools_team_members.member_label(mail.get("from_agent", "?"), mail.get("from_window", "?"))
    body = mail.get("body", mail.get("subject", ""))
    if mail.get("team_task_id"):
        body = f"[团队任务 {mail['team_task_id']}]\n{body}"
    text = f"📨 **来自 [{sender}] 的任务邮件：**\n\n{_clip_team_mail_desc(body, mail)}"
    return f"{text}\n\n{_TEAM_INSTRUCTION}" if injected else text



def team_mail_hook_content(mail: dict) -> str:
    """Canonical projection of a team mail already authorized for an active turn.

    This is deliberately not a generic hook formatter or a delivery operation.
    """
    from .backend import _format_hook_output

    return _format_hook_output("TeamMail", team_mail_content(mail, injected=True), wrap_system_reminder=False)


def team_mail_envelope(mail: Any) -> dict:
    """保留会话路由和任务类型。模型仍收到原来的短标签，正文不在信封里重复落库。"""
    if not isinstance(mail, dict):
        return {}
    keys = ("id", "from_agent", "from_window", "from_run_id", "to_window", "to_run_id", "team_task_id")
    envelope: dict[str, str | bool] = {key: str(mail[key]) for key in keys if mail.get(key)}
    if "team_task_id" in envelope:
        for key in ("assignment", "completion_report"):
            if mail.get(key) is True:
                envelope[key] = True
    return envelope


def unanswered_team_mail(messages, mail) -> dict | None:
    """只复用紧邻末尾、尚未获答的独立来信。插话、同文新信和已开始的工具轮各自保留。"""
    expected = team_mail_envelope(mail)
    if not expected.get("id"):
        return None
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            return None
        if message.get("_hook_event") == "PostUserMessage":
            continue
        if (
            message.get("_hook_event") == "TeamMail"
            and not message.get("_hook_injected")
            and team_mail_envelope(message.get("_team_mail")) == expected
        ):
            return message
        return None
    return None


def extract_team_quote_meta(message: dict) -> dict | None:
    """普通任务和流式投递使用相同的公开正文，原始输入仍供模型和撤销使用。"""
    if message.get("role") != "user" or message.get("_hook_event") != "TeamMail":
        return None
    text = content_to_text(message.get("content", "")).strip()
    if tag := _TEAM_MAIL_HOOK_TAG.match(text):
        text = text[tag.end() :].removesuffix("</" + tag[0][1:]).strip()
        text = text.removesuffix(_TEAM_INSTRUCTION).strip()
    header = _TEAM_HEADER.match(text)
    if not header or not (body := text[header.end() :].strip()):
        return None
    meta = team_mail_envelope(message.get("_team_mail"))
    if meta.get("id", "").startswith("approval_"):
        # 审批指令只交给 Leader。展示投影提供结构化参数，不复制令牌、提示或成员上下文。
        parts = body.split("\n", 2)
        body = parts[0]
        try:
            payload = json.loads(parts[2]) if len(parts) == 3 else None
        except ValueError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("arguments"), dict):
            meta["review"] = {key: payload.get(key) for key in ("tool", "arguments", "workdir")}
    event = message.get("_delivery_id") or (f"team-mail:{meta['id']}" if "id" in meta else user_turn_id(message))
    return {**meta, "label": header[1], "body": body, "event_id": str(event or "")}


def strip_system_reminder(text: str) -> str:
    """剥除文本中混入的 <system-reminder>...</system-reminder> 注入段

    用于摘要 / 预览等只应展示用户实际内容的场景（如撤销卡片 tooltip）。
    """
    if not text:
        return ""
    return _SYSTEM_REMINDER_BLOCK_PATTERN.sub("", text)


def _is_team_mail_text(text: str) -> bool:
    """判断文本是否为 TeamMail 消息内容（Bug11 迁移识别特征）。

    新消息注入路径已带 `_hook_event="TeamMail"` 标记（F1 相关），此处仅用于
    迁移**无标记的历史 TeamMail 消息**（恢复/加载旧数据时），让其 round 口径
    与显示/保存判定一致：非流式普通邮件计入 user round；流式注入形态另由
    内容里的 `<team-mail-hook>` 标签识别为 hook（只显示引用、不占 round）。

    实际消息格式（两种已知变体均以 📨 开头 + 含"任务邮件"）：
    - main_widget._process_team_task（非流式）：`📨 **来自 [build@win_01] 的任务邮件：**`
    - main_widget._inject_team_mail_as_hook（流式）：`📨 **来自 [build@win_01] 的任务邮件：**\n...`
    - 测试/历史变体：`📨 来自 team 的任务邮件`

    取 📨 + "任务邮件" 双特征（避免与普通用户消息误判；assistant 分支不启用
    该识别，AI 回复引用邮件文本不会误标）。
    """
    return "📨" in text and "任务邮件" in text


def _check_hook_content(content: Any, include_team_mail: bool = False) -> Optional[str]:
    """检查内容是否为 hook 格式，若是则返回提取的 event_name

    用于迁移旧数据：当消息没有 _hook_event 字段但内容匹配 hook 格式时，
    自动推断出 event_name 并补上 _hook_event。

    Args:
        content: 消息内容（str 或 list）
        include_team_mail: True 时额外识别 TeamMail 消息格式（📨 + 任务邮件）。
            仅 user 角色消息应启用——TeamMail 是 user 角色（Bug11）；assistant
            回复可能引用邮件文本，若启用会把 assistant 误标 TeamMail。

    Returns:
        event_name 字符串（如 "pre-user-message-hook" / "TeamMail"），
        或 None（不匹配 hook 格式）
    """
    if isinstance(content, str):
        m = _HOOK_CONTENT_PATTERN.search(content) if "<system-reminder>" in content else None
        if m:
            tag = m.group(1)  # e.g., "pre-user-message-hook"
            return tag
        if include_team_mail and _is_team_mail_text(content):
            return "TeamMail"
        return None
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = str(block.get("text", ""))
                m = _HOOK_CONTENT_PATTERN.search(text) if "<system-reminder>" in text else None
                if m:
                    tag = m.group(1)  # e.g., "pre-user-message-hook"
                    return tag
                if include_team_mail and _is_team_mail_text(text):
                    return "TeamMail"
        return None
    return None


def _is_hook_injected_team_mail(msg: Dict[str, Any]) -> bool:
    """是否为流式 hook 注入的团队邮件（内容带 <team-mail-hook> 包裹）。

    TeamMail 标记同时用于两种形态，显示语义相反：
    - _inject_team_mail_as_hook（流式中）：_format_hook_output 生成
      `<team-mail-hook>…</team-mail-hook>`，系统投递的任务输入只显示引用、
      不进提问刻度/时间线、不占 user round；
    - _process_team_task（非流式）：纯文本 `📨 **来自 […] 的任务邮件：**`，
      作为真实用户消息正常渲染。

    只按 _hook_event 判断无法区分两者，必须看内容是否被 hook 标签包裹。
    """
    if msg.get("_hook_event") != "TeamMail" or user_turn_id(msg):
        return False
    content = msg.get("content", "")
    if isinstance(content, str):
        return bool(_TEAM_MAIL_HOOK_TAG.search(content))
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                if _TEAM_MAIL_HOOK_TAG.search(str(block.get("text", ""))):
                    return True
    return False

def _has_hook_markup(text: str) -> bool:
    return "<" in text and bool(_HOOK_CONTENT_PATTERN.search(text) or _TEAM_MAIL_HOOK_TAG.search(text))


def _is_hook_message(msg: Dict[str, Any]) -> bool:
    """判断消息是否为 hook 内部通知消息。

    - ``_hook_injected`` 标记的繁忙态注入即使带去重 ID 也不渲染。
    - 其他带轮次 ID 的用户消息属于独立发送，保留为可见用户卡片。
    - 其余消息按 ``_hook_event`` 和 hook 内容标签判断，TeamMail 保留专用规则。

    Returns:
        True 表示是 hook 消息，应跳过渲染。
    """
    # 繁忙时由 hook 队列注入的消息虽然有去重 ID，仍属于内部上下文，不渲染为用户卡片。
    if msg.get("_hook_injected") is True:
        return True
    event = msg.get("_hook_event")
    if event == "SessionHandoff":
        return True
    if event == "SessionSend" and isinstance(text := msg.get("content"), str):
        # 旧交接借用 SessionSend，普通定向消息仍须显示。
        header, separator, body = text.partition("\n")
        if not separator or (header.startswith("继续完成「") and header.endswith("」会话的交接任务。")):
            if (body if separator else header) == (
                "根据交接文档继续未完成的工作。"
                "先核对最新要求与实际进度，再继续未完成步骤。交接不授予额外权限，避免重复执行外部操作。"
                "如果交接里没有可执行的任务，直接说明情况并停下等我指示。"
            ):
                return True
    # 空闲时降级为独立发送的消息有持久 ID，仍作为可见用户轮次。
    if "_turn_id" in msg and user_turn_id(msg):
        return False
    if event == "TeamMail":
        return _is_hook_injected_team_mail(msg)
    if event:
        return True
    # 兜底：检查内容格式（双标签 hook 包裹，或无标记的 <team-mail-hook> 裸标签）
    content = msg.get("content", "")
    if isinstance(content, str):
        return _has_hook_markup(content)
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = str(block.get("text", ""))
                if _has_hook_markup(text):
                    return True
    return False


def extract_subagent_quote_meta(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """返回可渲染的回信数据。具体卡片和增量渲染逻辑留在前端。"""
    from .subagent_quote import extract_quote_meta

    return extract_quote_meta(message)


def group_messages_for_display(
    messages: List[Dict[str, Any]], *, consolidated: bool = False, compaction_cache: Dict[str, Any] | None = None
) -> List[List[Dict[str, Any]]]:
    from .subagent_quote import (
        QUOTE_HOOK_EVENTS as _SUBAGENT_QUOTE_HOOK_EVENTS,
        make_quote_projection as _subagent_quote_projection,
    )

    canonical_messages = messages if consolidated else consolidate_messages(messages or [])
    batches: List[List[Dict[str, Any]]] = []
    current_batch: List[Dict[str, Any]] = []

    # The checkpoint stores the compacted summary separately from session.messages.
    # Add a render-only assistant card so users can inspect what the model retained.
    summary_message = (compaction_cache or {}).get("summary_message") or {}
    summary = summary_message.get("content") if isinstance(summary_message, dict) else ""
    if (compaction_cache or {}).get("active"):
        import html

        state = (compaction_cache or {}).get("state") or {}
        summary_text = summary.strip() if isinstance(summary, str) else ""
        summary_kind = (
            "模型摘要"
            if "模型摘要" in str(state.get("note") or "")
            else "本地摘录"
            if summary_text
            else "仅保留近期上下文"
        )
        compacted_count = max(0, int(state.get("summarized_count", 0) or 0))
        clips = (compaction_cache or {}).get("clips") or {}
        clip_limits = clips.get("limits") if isinstance(clips, dict) else []
        clip_count = len(clip_limits) if isinstance(clip_limits, list) else 0
        pipeline_stats = (compaction_cache or {}).get("pipeline_stats") or []
        label_parts = ["上下文处理记录", summary_kind]
        if compacted_count:
            label_parts.append(f"收纳 {compacted_count} 条旧消息")
        if clip_count:
            label_parts.append(f"截断 {clip_count} 个工具结果")
        label = " · ".join(label_parts)
        body_parts = []
        if summary_text:
            body_parts.append(f"<h4>摘要正文</h4><pre>{html.escape(summary_text)}</pre>")
        else:
            body_parts.append("<p>未生成模型摘要，本次只调整了历史消息保留窗口。</p>")
        if clip_count:
            body_parts.append(f"<p>物理工具结果截断：{clip_count} 个结果按预算保留首尾内容。</p>")
        if pipeline_stats:
            rows = []
            for stat in pipeline_stats:
                if not isinstance(stat, dict):
                    continue
                name = html.escape(str(stat.get("label") or stat.get("tier_id") or "处理步骤"))
                saved = int(stat.get("saved_tokens", 0) or 0)
                note = html.escape(str(stat.get("note") or ""))
                suffix = f"，节省 {saved:,} tokens" if saved > 0 else ""
                rows.append(f"<li>{name}{suffix}{(' · ' + note) if note else ''}</li>")
            if rows:
                body_parts.append("<h4>处理步骤</h4><ul>" + "".join(rows) + "</ul>")
        body = "".join(body_parts)
        details = (
            f'<details class="dfx-compaction-record"><summary>{html.escape(label)} · 查看结果</summary>{body}</details>'
        )
        batches.append(
            [
                {
                    "role": "assistant",
                    "content": details,
                    "timestamp": "压缩记录",
                    "_compaction_record": True,
                }
            ]
        )

    pending_quotes: List[Dict[str, Any]] = []

    handoff_projected = False
    for msg in canonical_messages:
        if not handoff_projected and msg.get("_handoff_received") and msg.get("_hook_event") == "SessionStart":
            handoff_projected = True
            # 收到交接是会话事件，不依赖模型是否产出首段回复。旧历史可能已保存活动行。
            if not any(
                event.get("kind") == "handoff"
                for item in canonical_messages
                for event in (item.get("_context_activity") or ())
                if isinstance(event, dict)
            ):
                from ...dependencies import activity_api

                event = {"kind": "handoff"}
                if body := activity_api.handoff_content_from_message(msg):
                    event["content"] = body
                current_batch.append({"role": "assistant", "content": "", "_context_activity": [event]})
        role = msg.get("role")
        if role == "system":
            continue
        if msg.get("_hook_event") == "TeamMail" and _is_hook_injected_team_mail(msg):
            # 仍以流式来信划分回复批次。引用放在回复前，不新增提问或撤回轮次。
            if current_batch:
                batches.append(current_batch)
                current_batch = []
            if meta := extract_team_quote_meta(msg):
                pending_quotes.append({
                    "role": "assistant",
                    "content": "",
                    "timestamp": msg.get("timestamp", ""),
                    "_team_quote": True,
                    "_quote_meta": meta,
                    "_quote_delivery_id": meta["event_id"],
                })
            continue
        # 子代理投递给主智能体的消息：在上下文原位插为「内联引用段」块，
        # 不切分前后 OPEN assistant 批次（复用同一张助手卡渲染 custom 块），
        # 也不再触发当前的 output_phase 聚合将其归为过程文本。
        if role == "user" and (
            msg.get("_subagent_mail") or (msg.get("_hook_event") in _SUBAGENT_QUOTE_HOOK_EVENTS and _is_hook_message(msg))
        ):
            if is_pending_mail(msg):
                continue
            meta = extract_subagent_quote_meta(msg)
            if meta is not None:
                proj = _subagent_quote_projection(meta, msg)
                if meta.get("starts_reply"):
                    # 空闲时来信唤醒主会话，引用和这次回复共用一张卡，不占用户轮次。
                    if current_batch:
                        batches.append(current_batch)
                    current_batch = [*pending_quotes, proj]
                    pending_quotes = []
                elif current_batch:
                    current_batch.append(proj)
                else:
                    pending_quotes.append(proj)
            continue
        # 跳过 hook 内部通知消息（如 SessionStart、PostToolUse 等），
        # 不显示为消息卡片。
        if _is_hook_message(msg):
            continue
        if role == "user":
            if pending_quotes:
                _flush_orphan_quotes(batches, pending_quotes)
            if current_batch:
                batches.append(current_batch)
                current_batch = []
            batches.append([msg])
            continue
        if pending_quotes and not current_batch:
            current_batch.extend(pending_quotes)
            pending_quotes = []
        current_batch.append(msg)

    if current_batch:
        batches.append(current_batch)
    if pending_quotes:
        _flush_orphan_quotes(batches, pending_quotes)
    return batches


def _flush_orphan_quotes(batches: List[List[Dict[str, Any]]], pending: List[Dict[str, Any]]) -> None:
    """尚无回复正文时也保持来信的回复边界，避免下一次补写覆盖上一张卡。"""
    if any(proj.get("_team_quote") for proj in pending):
        # 相邻团队来信共享下一段回复。即使还没收到第一个 token，也必须先给它们独立的批次。
        batches.append(list(pending))
        pending.clear()
        return
    for proj in pending:
        if batches and batches[-1] and batches[-1][0].get("role") != "user":
            batches[-1].append(proj)
        else:
            batches.append([proj])
    pending.clear()


def _prune_tool_content_for_api(content: str) -> str:
    """发送给 API 前对工具结果应用 S1 截断（与 context_builder.build_messages 同参数）。

    动机：运行时 工具迭代路径（发送全量）与 build_messages 路径（S1 截断）对同一
    工具结果产生不同 content，导致 prompt 前缀分叉、缓存命中失效。统一在此转换层截断后，
    两条路径字节一致（build_messages 已截断内容 < 阈值，再截断为 no-op）。

    延迟 import 避免循环依赖：context_builder 顶部 import 本模块。
    仅作用于发送内容；session / UI 存储保持全量。
    """
    if not isinstance(content, str) or not content:
        return content
    from ...dependencies import tool_prune_api
    prune_tool_result = tool_prune_api.prune_tool_result

    return prune_tool_result(content)


def _resolve_serializer(serializer_id=None):
    """经 SerializerRegistry 解析适配器选择的序列化器，缺省使用 openai。

    冷启动防御（P3 修正）：resolve 已改为永不抛错（空时降级内置 passthrough），
    无法再靠 except RuntimeError 驱动冷启动重载。故这里前置探测：registry 空
    则幂等触发系统插件扫描再取，确保真实环境拿到 openai serializer 而非
    passthrough（passthrough 不做协议特判，特性会丢）。函数体内 import
    注册表，避免与 plugins/session_backend/core/__init__.py LazyLoader 循环导入。
    """
    from ...dependencies import serializer_registry_api
    SerializerRegistry = serializer_registry_api.SerializerRegistry

    registry = SerializerRegistry.get_instance()
    if not registry.serializers():
        try:
            # [PERF 2026-10-24] 只补扫 serializers（原 warmup 全量 11 类）。
            from ...dependencies import extensions_components

            extensions_components.persistent_loader("serializers").scan_roots()
        except Exception as e:
            # 收窄后 warmup 内部日志不再覆盖此处，失败静默难排查
            from loguru import logger

            logger.debug(f"[message_content] serializers 补扫失败: {e}")
    return registry.resolve(serializer_id)


def _default_ctx(supports_vision: bool = True, is_gemini: bool = False, requires_reasoning_content: bool = False):
    """由旧 kwargs 组 SerializeContext（serializer_id 保持默认 openai — Phase B 走覆盖式替换）"""
    from ...dependencies import message_serializer_api
    SerializeContext = message_serializer_api.SerializeContext
    from ...dependencies import model_adapter_api
    ProtocolFlags = model_adapter_api.ProtocolFlags

    return SerializeContext(
        supports_vision=supports_vision,
        flags=ProtocolFlags(
            is_gemini=is_gemini,
            requires_reasoning_content=requires_reasoning_content,
            use_responses_api=False,
        ),
    )


def to_api_message(
    message: Dict[str, Any],
    supports_vision: bool = True,
    is_gemini: bool = False,
    requires_reasoning_content: bool = False,
) -> Dict[str, Any]:
    """
    将内部消息格式转换为标准API请求格式（薄壳：委托 SerializerRegistry 默认序列化器）。

    签名与导出不变（plugins/session_backend/core/__init__.py LazyLoader 兼容），逻辑等价旧实现：
    序列化器 serialize_messages 按列表语义过滤空 user 消息后，此处补回单条语义
    （normalize 失败 → {}；空 user → {"role":"user","content":""}），保证逐点等价。
    """
    serializer = _resolve_serializer()
    result = serializer.serialize(
        [message], _default_ctx(supports_vision, is_gemini, requires_reasoning_content)
    )
    if result.messages:
        return result.messages[0]
    # 空 user 消息被列表语义过滤 → 复刻旧 to_api_message 单条语义
    normalized = normalize_message(message)
    if normalized and normalized.get("role") == "user":
        return {"role": "user", "content": ""}
    return {}


def messages_to_api(
    messages: List[Dict[str, Any]],
    supports_vision: bool = True,
    is_gemini: bool = False,
    requires_reasoning_content: bool = False,
) -> List[Dict[str, Any]]:
    """将内部消息列表转换为标准API请求格式列表（薄壳：委托默认序列化器单入口）。

    签名与导出不变；返回形态 List[Dict] 不变；内部转发序列化器单入口
    serialize() → result.messages（与旧实现逐点等价）。
    """
    serializer = _resolve_serializer()
    result = serializer.serialize(
        messages, _default_ctx(supports_vision, is_gemini, requires_reasoning_content)
    )
    return result.messages


def _build_api_tool_call(tc: Dict[str, Any], is_gemini: bool = False) -> Dict[str, Any]:
    """将内部 tool_call 转换为标准 API tool_call 格式。

    会剥离内部专用字段（如 _args_parsed），并按需注入 Gemini thought_signature：
    - 内部携带真实 thought_signature → 用真实签名
    - 未携带且目标为 Gemini → 用官方占位串兜底
    """
    func = tc.get("function") or {}
    out: Dict[str, Any] = {
        "id": tc.get("id"),
        "type": tc.get("type", "function"),
        "function": {
            "name": func.get("name"),
            "arguments": func.get("arguments", "{}"),
        },
    }
    sig = tc.get("thought_signature")
    if sig:
        out["extra_content"] = {"google": {"thought_signature": sig}}
    elif is_gemini:
        out["extra_content"] = {"google": {"thought_signature": GEMINI_DUMMY_THOUGHT_SIGNATURE}}
    return out


def _extract_text_content(content: Any) -> str:
    """从复杂内容中提取纯文本"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    txt = str(block.get("text", ""))
                    if txt:
                        parts.append(txt)
        return " ".join(parts)
    return str(content)


# ========== Responses API（OpenAI GPT-5.x 系列）消息转换 ==========
# GPT-5.x 系列（如 gpt-5.6-luna）的思考内容只在 Responses API
# （/v1/responses）的 reasoning_summary_text 事件中返回，chat/completions
# 端点的流式 delta 不含任何 reasoning 字段（OpenCode Go 网关实测剥离）。
# 因此对该系列模型切换 Responses API：消息需转换为 input items 格式。


def _block_to_responses_content(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """将内部 multimodal 块转换为 Responses API content part。

    返回 None 表示无法转换（跳过该块）。
    """
    if not isinstance(block, dict):
        return None
    btype = block.get("type")
    if btype == "text":
        text = str(block.get("text", ""))
        return {"type": "input_text", "text": text} if text else None
    if btype == "input_image":
        # Responses API 的 input_image.image_url 是字符串（chat/completions 是对象）
        url = block.get("image_url")
        if isinstance(url, dict):
            url = url.get("url", "")
        return {"type": "input_image", "image_url": str(url or "")} if url else None
    if btype == "image_url":
        img = block.get("image_url", {}) or {}
        url = img.get("url", "") if isinstance(img, dict) else img
        return {"type": "input_image", "image_url": str(url or "")} if url else None
    if btype == "image":
        # Anthropic 格式 image 块 → data URI
        src = block.get("source", {}) or {}
        if isinstance(src, dict) and src.get("type") == "base64":
            media = src.get("media_type", "image/png")
            data = src.get("data", "")
            if data:
                return {"type": "input_image", "image_url": f"data:{media};base64,{data}"}
        return None
    return None


def _extract_responses_content(content: Any, supports_vision: bool = True) -> List[Dict[str, Any]]:
    """将内部消息 content 转换为 Responses API content parts 列表。

    纯文本返回单段 input_text；含图片块返回多段。不支持视觉时图片替换为文本占位。
    """
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "input_text", "text": content}] if content else []
    if isinstance(content, list):
        parts: List[Dict[str, Any]] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if not supports_vision and block.get("type") in _IMAGE_BLOCK_TYPES:
                parts.append({"type": "input_text", "text": "[图片]"})
            elif part := _block_to_responses_content(block):
                parts.append(part)
        return parts
    text = str(content)
    return [{"type": "input_text", "text": text}] if text else []


def messages_to_responses_input(
    messages: List[Dict[str, Any]],
    supports_vision: bool = True,
    flags: Any = None,
) -> tuple:
    """将内部消息列表转换为 Responses API 请求参数，沿用适配器的序列化器选择。

    返回形态 (input_items, instructions) 不变；use_responses_api=True 语义
    注入 ctx.flags；逻辑与旧实现逐点等价（instructions 提取 / function_call /
    function_call_output / images→文本 / S1 截断）。

    ``flags`` 可传 adapter 解析出的 ProtocolFlags（transport 侧注入），用于
    replay_reasoning_text 等协议开关；缺省按默认 flags（全部关闭）。
    """
    from copy import copy

    from ...dependencies import message_serializer_api
    SerializeContext = message_serializer_api.SerializeContext

    serializer = _resolve_serializer(getattr(flags, "serializer_id", None))
    # 协议形态只属于本次请求；同一适配器还可能为其他会话或 chat 缓存提供这份配置。
    ctx = (
        _default_ctx(supports_vision)
        if flags is None
        else SerializeContext(supports_vision=supports_vision, flags=copy(flags))
    )
    ctx.flags.use_responses_api = True
    result = serializer.serialize(messages, ctx)
    return result.input_items, result.instructions


def tools_to_responses(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """chat/completions 工具格式 → Responses API 扁平格式（纯函数）。

    chat:      ``{"type":"function","function":{"name","description","parameters"}}``
    responses: ``{"type":"function","name","description","parameters"}``

    从 ModelExchange._tools_to_responses 原地搬出（2026-11-07 Phase 3 插件化），
    供 worker 与 responses transport 插件共用同一实现。
    """
    out: List[Dict[str, Any]] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        func = tool.get("function") or {}
        if not isinstance(func, dict) or not func.get("name"):
            continue
        out.append(
            {
                "type": "function",
                "name": func.get("name"),
                "description": func.get("description", ""),
                "parameters": func.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return out


def extract_reasoning_delta(obj: Any) -> str:
    """从流式 delta / message 对象里提取思考增量，兼容各厂商字段名。

    厂商差异（2025-2026 官方文档与网关实测）：
        - ``reasoning_content`` : DeepSeek / DashScope Qwen3 / GLM / 混元 / Kimi /
          硅基流动 / vLLM 旧 reasoning-parser
        - ``reasoning``         : OpenRouter、vLLM 新版（旧字段已改名）、兼容网关；
          标量为文本，少数网关给 ``{"text"/"content"/"summary": ...}`` 对象
        - ``reasoning_details`` : OpenRouter / Vercel AI Gateway 结构化数组，
          明文 type 为 ``reasoning.text``（text）与 ``reasoning.summary``（summary）
        - ``thinking``          : Anthropic thinking_delta 经 OpenAI 兼容层的常见别名

    不显示的内容（返回空）：``reasoning.encrypted`` 密文、``thought_signature``
    签名、只有 signature 无文本的 details 项。这些是服务端限制，客户端解不出明文。

    只取第一个命中的字段，避免同一段思考被重复计入（网关通常同时下发
    ``reasoning`` 与 ``reasoning_details``，两者内容一致）。

    Args:
        obj: openai SDK 的 ``ChoiceDelta`` / ``ChatCompletionMessage``，或等价 dict。

    Returns:
        思考文本增量；无思考内容时返回空字符串。
    """

    def _pick(container, key):
        if isinstance(container, dict):
            return container.get(key)
        return getattr(container, key, None)

    def _text(value):
        """标量文本原样返回；对象取明文键；密文/签名/容器一律忽略。"""
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict):
            for key in ("text", "content", "summary"):
                piece = value.get(key)
                if isinstance(piece, str) and piece:
                    return piece
            return ""
        if value and not isinstance(value, (dict, list, tuple)):
            return str(value)
        return ""

    for key in ("reasoning_content", "reasoning", "thinking"):
        piece = _text(_pick(obj, key))
        if piece:
            return piece

    details = _pick(obj, "reasoning_details")
    if isinstance(details, list) and details:
        parts = []
        for item in details:
            if isinstance(item, str):
                piece = item
            elif isinstance(item, dict):
                # 密文项不显示：解不出明文，塞进思考框只会是乱码
                if str(item.get("type", "")).endswith(".encrypted"):
                    continue
                piece = item.get("text") or item.get("summary") or item.get("content") or ""
            else:
                piece = getattr(item, "text", None) or getattr(item, "summary", None) or ""
            if isinstance(piece, str) and piece:
                parts.append(piece)
        if parts:
            return "".join(parts)
    return ""
