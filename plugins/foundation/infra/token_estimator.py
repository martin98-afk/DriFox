# -*- coding: utf-8 -*-
"""
Token 估算模块 - 提供精确的 token 计数功能

支持多种模型编码:
- GPT-4, GPT-3.5 (cl100k_base)
- GPT-3 (r50k_base)
- Claude (cl100k_base)

自动降级到快速估算算法如果 tiktoken 不可用。
"""

import re
import threading
import weakref
from functools import lru_cache
from operator import eq
from typing import Dict, List, Optional

from ..dependencies import context_policy

# tiktoken 优先，否则降级
try:
    import tiktoken
except ImportError:
    tiktoken = None


# 预编译正则表达式
_CHINESE_PATTERN = re.compile(r"[\u4e00-\u9fff]")
_CHINESE_RUN = re.compile(r"[\u4e00-\u9fff]+")


def _count_chinese_chars(text: str) -> int:
    if text.isascii() or not _CHINESE_PATTERN.search(text):
        return 0
    # 连续汉字整段删除，长度差就是汉字数；调用方已把输入限制在 50 Ki 字符内。
    return len(text) - len(_CHINESE_RUN.sub('', text))

# [PERF] G1 冷建档抽样参数（2026-11-19 #11）：>阈值走首/中/尾窗口抽样外推，
# 本就是字符/4 粗算口径，6×250KB 全量 finditer 实测 leader 环境 103ms
# （ingest 占 20%）；×1.05 保守系数向预算安全侧（宁略高估勿低估；
# #11 leader 裁决 1.02→1.05：估算服务预算门控，低估有溢出风险，
# 高估仅浪费少量预算且 tier cascade 有熔断兑底）。
# 阈值以下维持全量（小文本全量更快更准，行为零变化）。
_FAST_SAMPLE_THRESHOLD = 50 * 1024
_FAST_SAMPLE_WINDOW = 4 * 1024
_FAST_SAMPLE_SAFETY = 1.05

# 编码映射
ENCODING_MAPPING = {
    # OpenAI 模型
    "gpt-4": "cl100k_base",
    "gpt-3.5-turbo": "cl100k_base",
    "gpt-3.5": "cl100k_base",
    "gpt-35-turbo": "cl100k_base",
    # Claude 模型 (使用相同编码)
    "claude": "cl100k_base",
    "claude-2": "cl100k_base",
    "claude-3": "cl100k_base",
    "claude-3-5": "cl100k_base",
    # GPT-3 及更早
    "gpt-3": "r50k_base",
    "davinci": "r50k_base",
    # 默认
    "default": "cl100k_base",
}

# 模型 token 校正系数 — 本地估算（cl100k_base / 快估）与实际模型 tokenizer 的补偿
# 系数语义 = 实际模型分词器 token 数 / cl100k_base(或快估) token 数。
#
# ⚠️ 单一静态系数无法同时贴合「纯中文」与「混合内容」：
#    - 纯中文时部分中文模型（Qwen/DeepSeek 等）确实比 cl100k_base 高效；
#    - 但真实对话多为混合内容（代码+中文+JSON+系统提示），实测 MiniMax-M2.5
#      经 OpenCode 代理返回的 usage 与 cl100k_base 快估几乎一致
#      （OpenCode 50k ≈ 快估 53.5k），故 cl100k_base 基线本身已准确。
# 因此统一取 1.0（信任 cl100k_base/快估基线），避免对混合内容矫枉过正
# （曾误用「中文 2 倍高效」的测量值把系数写成 0.43，导致 MiniMax 估算比
#  真实占用低约 2 倍，见 2026-08-25 复盘）。
#
# 服务商级覆盖见 ProviderDef.capabilities["token_ratio"]
# （resolve_token_ratio 解析，优先级：app.config 覆盖 > 服务商能力 > 此处）。
# 如需针对某模型微调，改对应值或 app.config 的 "token_ratio" 即可。
# 根治方案是按 API 真实 usage 自动校准（校准因子），可消除内容混合带来的偏差。
_MODEL_TOKEN_RATIOS: Dict[str, float] = {
    "minimax": 1.00,
    "qwen": 1.00,
    "deepseek": 1.00,
    "kimi": 1.00,
    "glm": 1.00,
    "claude": 1.00,
    "gemini": 1.00,
    "gpt-4": 1.00,
    "gpt-3.5": 1.00,
    "gpt-3": 1.00,
    "default": 1.00,
}


@lru_cache(maxsize=8)
def _get_model_token_ratio(model: str) -> float:
    """获取模型 token 校正系数。

    [PERF] lru_cache：纯函数（同输入恒同输出），每次调用做 11 项子串线性
    扫描 + model.lower()；count_messages_tokens 每条消息、快照每 2N 个文本
    各调一次，模型名会话内不变 → 缓存命中即免重复扫描。maxsize=8 覆盖
    单会话常用模型数（一般 1~2 个）。
    """
    model_lower = model.lower()
    for key, ratio in _MODEL_TOKEN_RATIOS.items():
        if key in model_lower:
            return ratio
    return _MODEL_TOKEN_RATIOS["default"]


# ========== API usage 自适应校准因子 ==========
# 背景：静态 ratio（上面全部 1.0）无法贴合各厂商真实分词器。实测本地
# cl100k_base/快估对中文会话常比 API 返回的 prompt_tokens 高 1.5~3 倍
# （中文模型分词更高效），而图片类又被固定 85 token 严重低估。用户看到
# 的"圆环/卡片 token 与真实差几倍"即由此而来。
#
# 根治方式：拿 API 真实 usage 反校准本地估算 —— 当「上次 API 调用时的消息
# 数 == 当前消息数」时，本地估算与 API 值覆盖的是同一份内容，二者比值即
# 校准因子。多轮观测用 EMA 平滑，避免单轮抖动（工具集/缓存命中波动）。
#
# 语义：calibrated = raw_local_estimate * calibration
#   calibration < 1 → 本地高估（中文模型常见）
#   calibration > 1 → 本地低估（图片/特殊内容常见）
CALIBRATION_MIN = 0.3
CALIBRATION_MAX = 3.0
# EMA 权重：旧值 0.6 / 新观测 0.4（单次观测不喧宾夺主，但 3 轮内收敛）
_CALIBRATION_OLD_WEIGHT = 0.6


def blend_calibration(old: Optional[float], observed_ratio: float) -> float:
    """把一次新观测的 raw 比值并入校准因子（EMA + clamp）。

    Args:
        old: 已有校准因子（None / <=0 视为无历史，直接采用新观测）
        observed_ratio: api_prompt_tokens / 本地原始估算（未校准）

    Returns:
        新的校准因子，恒在 [CALIBRATION_MIN, CALIBRATION_MAX] 内。
    """
    try:
        ratio = float(observed_ratio)
    except TypeError, ValueError:
        return 1.0
    if ratio <= 0 or ratio != ratio:  # 非正 / NaN
        return 1.0

    try:
        prev = float(old or 0.0)
    except TypeError, ValueError:
        prev = 0.0
    if prev <= 0:
        blended = ratio
    else:
        blended = prev * _CALIBRATION_OLD_WEIGHT + ratio * (1.0 - _CALIBRATION_OLD_WEIGHT)
    return max(CALIBRATION_MIN, min(CALIBRATION_MAX, blended))


def resolve_calibration(
    stored: Optional[float],
    stored_model: Optional[str],
    model: str,
) -> float:
    """读取会话级校准因子；模型变更（换模型即换分词器）时不予沿用。

    Returns:
        有效因子（[CALIBRATION_MIN, CALIBRATION_MAX]），无有效值时返回 1.0。
    """
    try:
        value = float(stored or 0.0)
    except TypeError, ValueError:
        return 1.0
    if value <= 0:
        return 1.0
    # 模型不匹配 → 因子不适用（不同分词器偏差方向可能相反）
    if (stored_model or "") and (str(stored_model) != str(model or "")):
        return 1.0
    return max(CALIBRATION_MIN, min(CALIBRATION_MAX, value))


def get_model_token_ratio(model: str) -> float:
    """获取模型 token 校正系数（公开接口）"""
    return _get_model_token_ratio(model)


@lru_cache(maxsize=8)
def _get_encoding_name(model: str = "gpt-4") -> str:
    """根据模型名称获取编码名称"""
    model = model.lower()
    for key, encoding in ENCODING_MAPPING.items():
        if key in model:
            return encoding
    return ENCODING_MAPPING["default"]


@lru_cache(maxsize=8)
def _get_encoder(encoding_name: str):
    """获取编码器实例 (带缓存)"""
    if tiktoken is None:
        return None

    try:
        return tiktoken.get_encoding(encoding_name)
    except Exception:
        return None


def _fast_estimate_tokens(text: str) -> int:
    """
    快速估算算法 - 当 tiktoken 不可用时的降级方案

    基于 cl100k_base 类分词器的经验近似（覆盖 GPT / DeepSeek / Qwen / Claude 等的近似行为）:
    - 中文（CJK）约 1.2 token/字（实测区间 1.0~1.6，取略偏高的中值以避免低估触发上下文溢出）
    - 英文/代码/符号约 1 token / 4 字符

    ⚠️ 旧实现按「中文 2 字符 = 1 token」估算，对中文严重低估约 3 倍，
    导致本地上下文占用与 API 返回的 prompt_tokens 相差数万 token。现已修正。

    适用于 tiktoken 不可用时的降级。
    """
    if not text:
        return 0

    text_len = len(text)

    if text_len > _FAST_SAMPLE_THRESHOLD:
        if text.isascii():
            return max(1, int((text_len / 4.0) * _FAST_SAMPLE_SAFETY))
        # [PERF] G1 分层抽样：均匀 9 处各 4 Ki 字符统计中文占比按比例外推总量。
        # est 对中文占比线性（est ≈ L/4 + ch×0.95），占比误差直接映射为估算
        # 误差。9 窗口 = 每窗口代表 11% 区间的分层采样：均匀混合文本占比
        # 误差 ~±1%，分段不均匀（多语言块拼接）时窗口覆盖偏差 bounded 于
        # ±1 个窗口（11%），实测病理样本转为轻度高估（预算安全侧）；
        # 三窗口 4KB 版病理样本曾低估 -16%（2026-11-19 #11 验证）。
        w = _FAST_SAMPLE_WINDOW
        sampled = "".join(text[i * (text_len - w) // 8 : i * (text_len - w) // 8 + w] for i in range(9))
        ratio = _count_chinese_chars(sampled) / len(sampled)
        chinese_chars = int(text_len * ratio)
        estimated = int((chinese_chars * 1.2 + (text_len - chinese_chars) / 4.0) * _FAST_SAMPLE_SAFETY)
        return max(1, estimated)

    chinese_chars = _count_chinese_chars(text)
    non_chinese = text_len - chinese_chars

    # 中文 ~1.2 token/字；英文/其他 ~1 token/4 字符
    estimated = int(chinese_chars * 1.2 + non_chinese / 4.0)

    # 极短文本至少 1 token，避免 0 值
    return max(1, estimated)


class _Estimate:
    """只保存数字。未完成的计算可以并发重试，清空缓存后旧计算只能写回旧对象。"""

    __slots__ = ("tokens",)

    def __init__(self) -> None:
        self.tokens: int | None = None


@lru_cache(maxsize=8192)
def _estimate_tokens_cached(text_hash: int, text_len: int, model: str) -> _Estimate:
    # 缓存只持有指纹、模型和结果。8192 项覆盖约 4000 条带推理的消息，避免长对话逐轮失效。
    return _Estimate()


def estimate_tokens(text: str, model: str = "gpt-4") -> int:
    """估算文本的 token 数量。命中时无需写线程局部变量，未命中时直接使用本次调用的原文。"""
    if not text:
        return 0
    entry = _estimate_tokens_cached(hash(text), len(text), model)
    if entry.tokens is not None:
        return entry.tokens

    encoder = _get_encoder(_get_encoding_name(model))
    if encoder:
        try:
            count = len(encoder.encode(text, disallowed_special=()))
        except Exception:
            count = _fast_estimate_tokens(text)
    else:
        count = _fast_estimate_tokens(text)
    entry.tokens = count
    return count


# ========== count_messages_tokens 多入口 is 缓存 ==========
# 旧实现为单入口 `is` 身份比较缓存（obj=None/result=0）。
# 升级为 4-entry 列表缓存，保留 `is` 身份比较彻底防 id 复用脏命中。
# 每轮对话中循环 `count_messages_tokens([msg])` 时，[msg] 是全新列表 →
# 必然 MISS，不会被上一条同角色消息的旧结果污染。
# 列表扫描 O(4)=O(1)，逐出策略 FIFO。
_MAX_TOKEN_CACHE_ENTRIES = 4
_token_count_cache_local = threading.local()


class _TokenState:
    """每个存活的线程一份。登记表不延长工作线程及其缓存的生命周期。"""

    def __init__(self):
        self.cache = []
        self.cursors = {}


_token_states: weakref.WeakValueDictionary[int, _TokenState] = weakref.WeakValueDictionary()
_token_lock = threading.RLock()
_release_version = 0


def _token_state() -> _TokenState:
    state = getattr(_token_count_cache_local, "state", None)
    if state is None:
        state = _token_count_cache_local.state = _TokenState()
        with _token_lock:
            _token_states[id(state)] = state
    return state


def _get_token_cache() -> list:
    return _token_state().cache


def _content_sig(messages: list, model: str = "") -> tuple:
    """内容敏感签名：消息数 + 末条消息对象身份 + 末条内容指纹（与
    usage.py:_snapshot_sig 同法）。

    is 身份缓存的正确性补丁：同列表对象 in-place 累积（运行时 的
    current_messages 跨工具迭代 extend）时对象身份不变、内容已变，仅靠 `is`
    判定会恒命中首轮旧值 → 圆环/token_usage 全程旧值（2026-11-17 诊断证实）。
    [B4] 第三维末条 raw：原地改写（流式更新同对象同 id，len 也不变）
    用 id 检测不到 → 重算末条 token 对比（O(末条)，微秒级）兜住该盲区。
    """
    return (
        len(messages),
        id(messages[-1]) if messages else 0,
        _compute_message_tokens(messages[-1], model) if messages else 0,
    )


def _set_token_cache(cache: list, messages: list, model: str, tools_sig: int, result: int, last_raw: int, ratio: float):
    """调用方持锁。连续追加通常只需替换最近一项，不复制整张表。"""
    sig = (len(messages), id(messages[-1]), last_raw)
    entry = (messages, model, tools_sig, sig, result, ratio)
    if cache and cache[-1][0] is messages:
        cache[-1] = entry
        return
    for index, previous in enumerate(cache):
        if previous[0] is messages:
            cache.pop(index)
            break
    cache.append(entry)
    if len(cache) > _MAX_TOKEN_CACHE_ENTRIES:
        cache.pop(0)


def _lookup_token_cache(messages: list, model: str, tools_sig: int, ratio: float | None = None) -> int | None:
    """is 身份扫描 + 内容签名校验；命中时返回缓存结果。

    [正确性] 同列表对象内容增长（append/extend）后签名失配 → 视为 MISS
    走重算，由 _set 刷新条目；内容未变的重复查询仍命中（缓存语义不变）。
    """
    if ratio is None:
        ratio = _get_model_token_ratio(model)
    cache = _get_token_cache()
    with _token_lock:
        for index, entry in enumerate(cache):
            obj, m, ts, sig, result, cached_ratio = entry
            if obj is messages and m == model and ts == tools_sig and cached_ratio == ratio:
                cache.append(cache.pop(index))
                break
        else:
            return None
    # 分词和插件调用都在锁外。释放缓存时不等待大段文本的估算。
    if _content_sig(messages, model) == sig:
        return result
    return None


# ==========


# ========== [B4] 前缀游标增量估算（无 usage 供应商场景）==========
# 现状（T3-C）：运行时 每轮 extend 后 content_sig 必 MISS → 每轮 O(全部
# 消息) 重分词，已算前缀无增量复用（MiniMax 类不返 usage 的供应商每轮付出）。
# 方案（T4f）：按「已计前缀 id 列表 + raw 累计」记游标，新请求前缀一致时仅对
# 新增段增量分词；缩短/前缀位变化/末条被原地改写（id 不变内容变——流式更新
# 场景，用「末条重算对比游标值」检测）一律全量重算兜底。
# 等价性红线：游标存 ratio 应用前、tools 之外的 raw 前缀和——与全量路径同一
# 累加顺序（从头按序），浮点位模式一致，增量续加与全量重算严格同值；
# tools tokens 每次重算（有 P1 指纹缓存，廉价）。
# 已知边界：非末条的原地改写检测不到（append-only 场景不存在该形态，
# T4g 定论接受）；游标挂 estimator 内部 thread-local，对调用方透明，
# 运行时 / SubAgentExecutor 的全量估算调用点自动受益。
_PREFIX_CURSOR_MAX_ENTRIES = 4  # 活跃 messages 列表数少，与 is 缓存同级


def _get_prefix_cursors() -> dict:
    """thread-local 游标表：键 (id(messages), model, tools_sig) → (ids 列表, raw 前缀和, 末条 raw)"""
    return _token_state().cursors


def discard_message_tokens(message_ids: set[int], *, all_threads: bool = False) -> None:
    """普通逐出只操作当前线程。显式释放会话时同步摘除空闲线程的引用。"""
    _retire_message_tokens(message_ids, all_threads)


def _retire_message_tokens(message_ids: set[int] | None, all_threads: bool) -> None:
    global _release_version
    # 不在共享锁内析构长消息表和游标。无关线程也无需重新分配整张缓存。
    retired = []
    with _token_lock:
        if all_threads:
            _release_version += 1
            states = tuple(_token_states.values())
        else:
            local = getattr(_token_count_cache_local, "state", None)
            states = (local,) if local is not None else ()
        for state in states:
            cache = state.cache
            for index in range(len(cache) - 1, -1, -1):
                if message_ids is None or id(cache[index][0]) in message_ids:
                    retired.append(cache.pop(index))
            for key in tuple(state.cursors):
                if message_ids is None or key[0] in message_ids:
                    retired.append(state.cursors.pop(key))


def clear_session_token_caches(*, keep_text_estimates: bool = False, all_threads: bool = False) -> None:
    """会话切换只清理本线程，显式清理还可释放空闲工作线程的消息引用和游标。"""
    _retire_message_tokens(None, all_threads)
    if not keep_text_estimates:
        _estimate_tokens_cached.cache_clear()


def _prefix_cursor_lookup(
    messages: list,
    model: str,
    tools_sig: int,
    tools: Optional[List[Dict]],
    ratio: Optional[float],
) -> Optional[int]:
    """前缀游标命中：增量估算最终结果（含 tools 与 ratio，与全量同式）。

    Returns:
        int  = 增量成功（游标已推进）
        None = 任一兜底条件命中（缩短/前缀位变化/末条改写/无游标），
               调用方走全量重算并由全量路径重建游标。
    """
    state = _token_state()
    cursors = state.cursors
    key = (id(messages), model, tools_sig)
    cur = cursors.get(key)
    if cur is None:
        return None
    ids, raw_total, last_raw = cur
    n = len(ids)
    if len(messages) < n:
        return None
    # 以较短的 ids 为界，惰性比对每个旧位置，首处变化立即回退，不复制整段历史。
    if not all(map(eq, ids, map(id, messages))):
        return None
    # 末条改写检测：重算末条 raw 与游标值对比（O(末条)，微秒级）
    if n:
        if _compute_message_tokens(messages[n - 1], model) != last_raw:
            return None
    added_ids = []
    for i in range(n, len(messages)):
        msg = messages[i]
        added_ids.append(id(msg))
        last_raw = _compute_message_tokens(msg, model)
        raw_total += last_raw
    total_raw = raw_total
    if ratio is None:
        ratio = _get_model_token_ratio(model)
    if tools:
        total_raw += count_tools_tokens(tools, model, ratio)
    result = max(0, int(total_raw * ratio))
    # 游标推进（只在计数成功后追加新增段 + raw 累计；无新增时末条未变，last_raw 保持）
    if added_ids:
        with _token_lock:
            # 估算期间会话可能已释放。结果仍交给调用方，但不能把旧游标装回缓存。
            if cursors.get(key) is cur:
                ids.extend(added_ids)
                cursors[key] = (ids, raw_total, last_raw)
                _set_token_cache(state.cache, messages, model, tools_sig, result, last_raw, ratio)
    return result


# ========== 工具 schema 指纹缓存（P1）==========
# 旧实现 count_messages_tokens 每次调用都 hash(str(tools))：对 35+ 工具的
# 100KB 级 schema 全量序列化只为算缓存键，每轮固定多付 5-30ms + 等量临时字符串。
# 快照对象在会话内不变（engine 的 _tools_snap 同一思路），故按对象身份缓存指纹：
# id 做不了键（复用脏命中风险），沿用上方 4-entry `is` 身份比较模式，FIFO 逐出。
_tools_sig_cache_local = threading.local()
_MAX_TOOLS_SIG_CACHE_ENTRIES = 4


def _tools_signature(tools: Optional[List[Dict]]) -> int:
    """工具列表指纹（带 is 身份缓存）：同一列表对象重复调用不再 str() 全量序列化。"""
    if not tools:
        return 0
    cache = getattr(_tools_sig_cache_local, "cache", None)
    if cache is None:
        cache = []
        _tools_sig_cache_local.cache = cache
    for i, entry in enumerate(cache):
        obj, sig = entry
        if obj is tools:
            # 命中后移到末尾保活（LRU）
            cache.append(cache.pop(i))
            return sig
    sig = hash(str(tools))
    cache.append((tools, sig))
    if len(cache) > _MAX_TOOLS_SIG_CACHE_ENTRIES:
        cache.pop(0)
    return sig


# ========== 工具定义 tokens 缓存（P2）==========
# count_tools_tokens 逐工具对 name/description/parameters 跑 tiktoken 编码，
# 35+ 工具单次约 10-50ms；worker 兜底估算路径每轮调用且此前无缓存下沉
# （engine.py 的快照级缓存只覆盖 UI 快照）。键 (指纹, 模型, ratio)，
# 快照换代或切模型自动错开；指纹相等即内容等价（与旧 hash(str) 口径一致），数值不变。
_tools_tokens_cache_local = threading.local()
_MAX_TOOLS_TOKENS_CACHE_ENTRIES = 4


def _lookup_tools_tokens_cache(sig: int, model: str, ratio: float) -> Optional[int]:
    """按 (指纹, 模型, ratio) 查工具 tokens 缓存；thread-local 无锁。"""
    cache = getattr(_tools_tokens_cache_local, "cache", None)
    if not cache:
        return None
    for i, entry in enumerate(cache):
        s, m, r, tokens = entry
        if s == sig and m == model and r == ratio:
            cache.append(cache.pop(i))  # LRU 保活
            return tokens
    return None


def _set_tools_tokens_cache(sig: int, model: str, ratio: float, tokens: int) -> None:
    """写入工具 tokens 缓存；超上限 FIFO 逐出最旧条目。"""
    cache = getattr(_tools_tokens_cache_local, "cache", None)
    if cache is None:
        cache = []
        _tools_tokens_cache_local.cache = cache
    cache.append((sig, model, ratio, tokens))
    if len(cache) > _MAX_TOOLS_TOKENS_CACHE_ENTRIES:
        cache.pop(0)


def _compute_message_tokens(msg: Dict, model: str) -> int:
    """计算单条消息的 token（不含模型校正系数）

    内部辅助：从原 count_messages_tokens 循环体抽出，便于：
    1. 公共 API per_message_tokens() 单条计算时复用
    2. count_messages_tokens() 列表循环累加时复用，避免代码重复

    算法与原 count_messages_tokens 内联循环完全一致（4 overhead + role +
    content + reasoning + tool_calls + tool_call_id），返回未应用 ratio 的 raw 值。
    """
    if not isinstance(msg, dict):
        return 0

    total = 4  # 单条消息的 overhead（与原 len(messages) * 4 一致）

    role = msg.get("role", "")
    if role:
        total += estimate_tokens(str(role), model)

    # content 处理
    content = msg.get("content")
    if content is None:
        pass  # 无 content，跳过
    elif isinstance(content, str):
        if role == "user" and msg.get("params"):
            content = context_policy.user_text(msg, content)
        if content:  # 确保非空字符串
            total += estimate_tokens(content, model)
    elif isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") in ("text", "input_text", "output_text"):
                text = item.get("text", "")
                if text:
                    total += estimate_tokens(text, model)
            elif item.get("type") in ("image_url", "image_ref", "image", "input_image"):
                # 图片 token 估算 (简化版)
                total += 85  # 图片基准开销

    # reasoning_content 处理 (DeepSeek V4 / GLM-5 thinking mode)
    reasoning = msg.get("reasoning_content")
    if reasoning and isinstance(reasoning, str):
        total += estimate_tokens(reasoning, model)

    # tool_calls 处理
    tool_calls = msg.get("tool_calls")
    if tool_calls and isinstance(tool_calls, list):
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            total += 3  # tool_call overhead
            function = tool_call.get("function") or {}
            name = function.get("name") if isinstance(function, dict) else ""
            args = function.get("arguments") if isinstance(function, dict) else ""
            if name:
                total += estimate_tokens(str(name), model)
            if args:
                total += estimate_tokens(str(args), model)

    # tool_call_id 处理
    tool_call_id = msg.get("tool_call_id")
    if tool_call_id:
        total += estimate_tokens(str(tool_call_id), model)

    return total


def per_message_tokens(
    msg: Dict,
    model: str = "gpt-4",
    ratio: Optional[float] = None,
) -> int:
    """计算单条消息的 token 数（与 count_messages_tokens([msg], model, ratio) 等价）

    性能优化（O-01）：在循环中按角色累加 token 时使用本函数，避免：
    1. 每次为单条消息构造临时 [msg] 列表（list 分配开销）
    2. 触发 count_messages_tokens 的 is 身份缓存必然 MISS（[msg] 是新列表）

    旧实现场景：UI 上下文快照 100 条消息 → ~102 次 count_messages_tokens 调用
    新实现：单次扫描 + 直接累加，~N+1 次 per_message_tokens 调用但无 list 分配/缓存查找

    Args:
        msg: 消息字典
        model: 模型名称
        ratio: 模型校正系数（除数）。None → 按模型名子串取 _MODEL_TOKEN_RATIOS 兜底；
            通常由 provider_profile.resolve_token_ratio 解析后传入，优先用服务商级覆盖。

    Returns:
        token 数（最小 0，含消息 overhead + 模型校正系数）
    """
    raw = _compute_message_tokens(msg, model)
    if raw <= 0:
        return 0
    if ratio is None:
        ratio = _get_model_token_ratio(model)
    total = int(raw * ratio)
    return max(0, total)


def count_messages_tokens(
    messages: List[Dict],
    model: str = "gpt-4",
    tools: Optional[List[Dict]] = None,
    ratio: Optional[float] = None,
) -> int:
    """
    计算消息列表的总 token 数

    OpenAI 消息格式费用计算:
    - 每条消息: 4 tokens (overhead)
    - role 字段: + tokens
    - content: + tokens
    - tool_calls: + tokens
    - tool_call_id: + tokens

    Args:
        messages: 消息列表
        model: 模型名称
        tools: 工具定义列表

    Returns:
        总 token 数 (最小为 0)
    """
    if not messages:
        return 0

    # 多入口 is 缓存：身份比较，彻底防 id 复用脏命中
    # 循环内 [msg] 临时列表每次全新对象 → 必然 MISS → 正确
    # P1：指纹经 is 身份缓存，同一 tools 列表对象不再每轮 str() 全量序列化
    version = _release_version
    tools_sig = _tools_signature(tools)
    # [B4] 游标先于 is 缓存：content_sig（len+id(last)）检测不到末条原地
    # 改写（流式更新同对象同 id），游标的末条重算对比能兜住该盲区；
    # is 缓存退为游标表 FIFO 挤出场景的兜底。
    incremental = _prefix_cursor_lookup(messages, model, tools_sig, tools, ratio)
    if incremental is not None:
        return incremental
    if ratio is None:
        ratio = _get_model_token_ratio(model)
    # 只有游标被逐出才用备用缓存；游标明确拒绝时必须全量重算。
    if (id(messages), model, tools_sig) not in _get_prefix_cursors():
        cached = _lookup_token_cache(messages, model, tools_sig, ratio)
        if cached is not None:
            return cached

    total = 0

    # 消息 overhead + 累加：单条消息 token 计算已抽到 _compute_message_tokens
    # 避免内联 ~70 行循环体在两处（count_messages_tokens 与 per_message_tokens）重复
    last_raw = 0
    for msg in messages:
        last_raw = _compute_message_tokens(msg, model)
        total += last_raw

    # [B4] ratio 前的纯消息 raw 和（游标重建材料；游标不含 tools、未乘 ratio）
    raw_msgs_total = total

    # 工具定义 tokens
    if tools:
        total += count_tools_tokens(tools, model, ratio)

    total = int(total * ratio)

    # 确保返回值非负（防御性编程）
    result = max(0, total)
    ids = list(map(id, messages))
    with _token_lock:
        if version == _release_version:
            state = _token_state()
            _set_token_cache(state.cache, messages, model, tools_sig, result, last_raw, ratio)
            cursors = state.cursors
            cursors[(id(messages), model, tools_sig)] = (ids, raw_msgs_total, last_raw)
            while len(cursors) > _PREFIX_CURSOR_MAX_ENTRIES:
                cursors.pop(next(iter(cursors)))
    return result


def count_tools_tokens(
    tools: List[Dict],
    model: str = "gpt-4",
    ratio: Optional[float] = None,
) -> int:
    """
    计算工具定义的总 token 数

    工具格式 (参考 OpenAI 文档):
    - type: 8 tokens
    - function: 14 tokens
    - name: + tokens
    - description: + tokens
    - parameters: + tokens

    Args:
        ratio: 模型校正系数（除数）。None → 按模型名子串取 _MODEL_TOKEN_RATIOS 兜底。
    """
    if not tools:
        return 0

    # P2：先解析 ratio（兜底值确定），再按 (指纹, 模型, ratio) 查缓存；
    # tools 列表即便每轮重建（内容等价），指纹相等也直接命中，不再全量重分词
    if ratio is None:
        ratio = _get_model_token_ratio(model)
    sig = _tools_signature(tools)
    cached_tokens = _lookup_tools_tokens_cache(sig, model, ratio)
    if cached_tokens is not None:
        return cached_tokens

    total = 0

    for tool in tools:
        if not isinstance(tool, dict):
            continue

        tool_type = tool.get("type", "function")
        total += 8 if tool_type else 0

        function = tool.get("function", {})
        if function:
            total += 14

            name = function.get("name", "")
            if name:
                total += estimate_tokens(name, model)

            desc = function.get("description", "")
            if desc:
                total += estimate_tokens(desc, model)

            # parameters JSON string
            params = function.get("parameters")
            if params:
                params_str = str(params)
                total += estimate_tokens(params_str, model)

    # 应用模型校正系数并写入缓存（P2）：同一 (指纹, 模型, ratio) 直接复用
    result = int(total * ratio)
    _set_tools_tokens_cache(sig, model, ratio, result)
    return result


def truncate_text_to_token_limit(text: str, max_tokens: int, model: str = "gpt-4", suffix: str = "...") -> str:
    """
    将文本截断到指定的 token 限制

    Args:
        text: 原始文本
        max_tokens: 最大 token 数
        model: 模型名称
        suffix: 截断后缀

    Returns:
        截断后的文本
    """
    if not text:
        return text

    current_tokens = estimate_tokens(text, model)
    if current_tokens <= max_tokens:
        return text

    # 二分查找截断点
    left, right = 0, len(text)

    while left < right:
        mid = (left + right) // 2
        truncated = text[:mid]
        tokens = estimate_tokens(truncated, model)

        if tokens > max_tokens:
            right = mid - 1
        else:
            left = mid + 1

    result = text[:left]
    if suffix and left < len(text):
        # 保留 suffix 的空间
        suffix_tokens = estimate_tokens(suffix, model)
        available = max_tokens - suffix_tokens
        if available > 0:
            while estimate_tokens(result, model) > available:
                result = result[:-10]
            result += suffix
        else:
            result = suffix

    return result


class TokenCounter:
    """Token 计数器类 - 带状态和缓存"""

    def __init__(self, model: str = "gpt-4"):
        self.model = model
        self._cache: Dict[int, int] = {}
        self._cache_enabled = True
        self._miss_count = 0
        self._hit_count = 0

    def count(self, text: str, use_cache: bool = True) -> int:
        """计数 (带可选缓存)"""
        if not text:
            return 0

        if use_cache and self._cache_enabled:
            cache_key = hash(text)
            if cache_key in self._cache:
                self._hit_count += 1
                return self._cache[cache_key]
            self._miss_count += 1

        tokens = estimate_tokens(text, self.model)

        if use_cache and self._cache_enabled and self._miss_count < 100:
            self._cache[hash(text)] = tokens

        return tokens

    def count_messages(self, messages: List[Dict], tools: Optional[List[Dict]] = None) -> int:
        """计数消息列表"""
        return count_messages_tokens(messages, self.model, tools)

    def clear_cache(self):
        """清空缓存"""
        self._cache.clear()
        self._miss_count = 0
        self._hit_count = 0


# 全局默认实例
