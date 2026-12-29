# -*- coding: utf-8 -*-
"""
模型能力字典 - 按模型名精确给 context_limit 和思考相关特性。

数据来源策略（每条都带 source 字段标注）：
    - "models.dev"        : OpenCode 用的真实模型元数据库 https://models.dev/api.json
    - "vendor_official"   : 模型厂商官方文档
    - "user_provided"     : 用户直接提供的资料
    - "industry_default"  : 行业通用认知（已交叉验证）

重要历史教训：
    2026-06 项目曾用 LLM 自动生成的"虚构"模型名（如 deepseek-v4-flash-free、
    nemotron-3-super-free、qwen3.5-plus 等）填入代码，导致预设值完全不靠谱。
    现在本字典只录"已通过真实数据源核实"的条目；找不到的模型一律走
    L3（服务商默认）/ L4（family 兜底），绝不写"看起来合理"的猜测值。

查找优先级（resolve_context_limit）：
    L1: 用户在 llm_config 显式填的最大Token / context_limit / 上下文长度
    L2: 模型能力（models.dev per-model，带 provider 走分区精确查；未命中降级
        全局扁平索引，再未命中落到本模块硬编码 MODEL_CAPABILITIES）
    L3: providers 插件声明默认 最大Token       ← 服务商默认
    L4: family 能力（PROVIDER_CAPABILITIES[family].context_limit）  ← family 兜底

get_model_capabilities 返回值的优先级：
    models.dev 动态数据 > 硬编码 MODEL_CAPABILITIES
    （动态数据更准确，同名 key 用动态值覆盖，硬编码独有字段保留）

用户自调节值：
    在 model_overrides 字典里按模型名持久化，UI 加载时叠加。
    该机制与本模块的"内置默认"是两个独立层：内置默认只是初值。
"""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import cached_property
from typing import Any, Dict, Optional

from ...dependencies import constants
from .provider_profile import get_provider_profile

# =============================================================================
# 字段名候选（按这个顺序查 llm_config 里的显式值）
# =============================================================================
_CONTEXT_LIMIT_KEYS = ("最大Token", "context_limit", "上下文长度", "max_context_tokens")
CONTEXT_WINDOW_KEYS = ("声明_上下文长度", *_CONTEXT_LIMIT_KEYS)

# 绝对输出上限兜底值（仅当插件未声明 absolute_limit **且** family 能力链也拿不到时生效）。
# 语义：防止用户填出明显错误的极值（如 99999999）打爆请求。
ABSOLUTE_FALLBACK_CEILING = 65536

# 表示"关闭思考"的 reasoning_effort 取值：不参与默认等级选择，也不作为
# 无效值的回退目标（models.dev 把 none/no_think 排在 values 首位，如
# hy4-preview 的 ["none", "high"]，按位置取中间值会静默关掉思考）。
_EFFORT_OFF_VALUES = {"none", "no_think", "nothink", "off", "disabled"}

# =============================================================================
# 硬编码兜底默认值
# 当 providers 插件没有这个服务商、MODEL_CAPABILITIES 也没覆盖该字段时，用这里
# =============================================================================
DEFAULT_MODEL_PARAMS: Dict[str, Any] = {
    "温度": 0.7,
    "top_p": 1.0,
    "frequency_penalty": 0.0,
    "presence_penalty": 0.0,
    "上下文长度": 128000,
    "最大Token": 128000,
    # 注：思考模式/思考等级/启用技能不在兜底里——
    # 这些字段对不支持的模型无意义，仅在 MODEL_CAPABILITIES 标记 supports_thinking=True 时才注入。
}

# =============================================================================
# 能力声明键（P1-9）：用户在模型参数卡显式声明的「声明_*」六键 → caps 字段映射。
# 声明键经 model_overrides["provider||model"] 落盘、发送链 config.update 灌入
# llm_config（main_widget._get_current_model_config）；本表是 resolve 链的 L0 层。
# 中文键名是双挡防护的第一挡：PARAM_SCHEMA 不给 api_param + 中文过不了
# _VALID_IDENTIFIER_PATTERN（openai_chat / subagent_worker 各挡一次），
# 声明键永远不会泄漏进 API 请求体。
# =============================================================================
DECLARED_CAPABILITY_KEYS: Dict[str, str] = {
    "声明_上下文长度": "context_limit",
    "声明_最大输出": "max_output_tokens",
    "声明_支持图像": "supports_vision",
    "声明_支持思考": "supports_thinking",
    "声明_思考参数": "thinking_param",
    "声明_思考强度": "reasoning_effort_values",
}


def _parse_declared_value(field: str, value: Any) -> Any:
    """按目标字段类型解析声明值；无法解析返回 None（调用方跳过走下一层）。"""
    if field in ("context_limit", "max_output_tokens"):
        try:
            parsed = int(value)
        except (ValueError, TypeError):
            return None
        return parsed if parsed > 0 else None
    if field in ("supports_vision", "supports_thinking"):
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("true", "1", "yes", "on", "是"):
                return True
            if low in ("false", "0", "no", "off", "否"):
                return False
        return None
    if field == "thinking_param":
        text = str(value).strip()
        return text or None
    if field == "reasoning_effort_values":
        # list 与 str 统一走分隔符拆分：弹窗回显用 / 连接（_fmt_effort），用户
        # 原样保存或手动输 low/ultra/max 都会塌成单元素 ["low/ultra/max"]，
        # 下拉/胶囊只剩一个非法档（实测 2026-11-06 hy4free）。
        if isinstance(value, (list, tuple)):
            raws = [str(v) for v in value]
        else:
            raws = [str(value)]
        items = []
        for raw in raws:
            normalized = (
                raw.replace("，", ",").replace("、", ",").replace("；", ";").replace(";", ",").replace("/", ",")
            )
            items.extend(p.strip() for p in normalized.split(","))
        return [p for p in items if p] or None
    return None


# =============================================================================
# 模型能力字典
# 格式：模型名（小写精确匹配）-> {
#     context_limit:    int,          # 上下文窗口（tokens）
#     supports_thinking: bool,        # 是否支持思考模式
#     thinking_param:   str|None,    # 思考控制字段名：
#                                    #   "reasoning_effort" -> 请求体 reasoning_effort 字段
#                                    #   "thinking"         -> extra_body.thinking
#                                    #   "thinking_budget"  -> extra_body.thinking_budget
#     reasoning_effort_values: list[str]
#                                    # effort 可选值（来自 models.dev reasoning_options，
#                                    # 如 ["high", "max"]）；"思考等级"下拉框按它渲染，
#                                    # 缺省回退 PARAM_SCHEMA 固定默认
#     thinking_enable_value: str = "enabled"
#                                    # thinking.type 的值。多数模型用 "enabled"，
#                                    # MiniMax 系列用 "adaptive"
#     supports_vision:  bool,         # 是否支持图像（默认 False）
#     source:           str,          # 数据来源（必填）
#     note:             str,          # 备注（可选）
# }
# 找不到的模型走 L3 服务商默认 / L4 family 兜底
# =============================================================================
MODEL_CAPABILITIES: Dict[str, Dict[str, Any]] = {
    # ========== OpenCode Go 真实模型（用户 2026-06-02 给出 + models.dev 验证） ==========
    # OpenCode Go 是付费服务（首月 $5，之后 $10/月），这些是它真实提供的模型。
    "kimi-k2.5": {
        "context_limit": 262144,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "supports_vision": True,
        "source": "models.dev",
        "note": "Moonshot Kimi K2.5，2026-01-27 发布；API 用 thinking:enabled/disabled",
    },
    "kimi-k2.6": {
        "context_limit": 262144,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "supports_vision": True,
        "source": "models.dev",
        "note": "Moonshot Kimi K2.6，2026-04-20/21 发布；API 用 thinking:enabled/disabled",
    },
    "glm-5": {
        "context_limit": 204800,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "supports_vision": True,
        "source": "models.dev",
        "note": "智谱 GLM-5，2026-02-12 发布，200K 上下文，interleaved reasoning_content",
    },
    "glm-5.1": {
        "context_limit": 204800,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "supports_vision": True,
        "source": "models.dev",
        "note": "智谱 GLM-5.1，2026-03-27/28 发布，200K 上下文",
    },
    "mimo-v2.5-pro": {
        "context_limit": 1000000,
        "supports_vision": True,
        "source": "vendor_official",
        "note": "小米 MiMo-V2.5-Pro，2026-04-23 公测，2026-04-27 开源；OpenCode Go 提供。思考控制参数未确认，暂不开放开关",
    },
    "mimo-v2.5": {
        "context_limit": 1000000,
        "supports_vision": True,
        "source": "vendor_official",
        "note": "小米 MiMo-V2.5 全模态通用模型，2026-04-23 公测；OpenCode Go 提供。思考控制参数未确认，暂不开放开关",
    },
    "minimax-m2.5": {
        "context_limit": 204800,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "thinking_enable_value": "adaptive",
        "source": "models.dev",
        "note": "MiniMax M2.5，2026-02-12 发布",
    },
    "minimax-m2.7": {
        "context_limit": 196608,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "thinking_enable_value": "adaptive",
        "source": "models.dev",
        "note": "MiniMax M2.7，2026-03-18 发布",
    },
    "minimax-m3": {
        "context_limit": 512000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "thinking_enable_value": "adaptive",
        "supports_vision": True,
        "source": "models.dev",
        "note": "MiniMax M3，2026-05-31 发布，全模态",
    },
    "qwen3.6-plus": {
        "context_limit": 128000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "supports_vision": True,
        "source": "models.dev",
        "note": "通义 Qwen3.6-Plus，2026-04-02 发布；API 格式同 DashScope 系",
    },
    "qwen3.7-max": {
        "context_limit": 1000000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "supports_vision": True,
        "source": "vendor_official",
        "note": "通义 Qwen3.7-Max，2026-05-20 阿里云峰会发布；API 格式同 DashScope 系",
    },
    "deepseek-v4-pro": {
        "context_limit": 1048576,
        "supports_thinking": True,
        "thinking_param": "reasoning_effort",
        "source": "models.dev",
        "note": "DeepSeek-V4-Pro，2026-04-24 发布，1.6T 总参 / 49B 激活",
    },
    "deepseek-v4-flash": {
        "context_limit": 1048576,
        "supports_thinking": True,
        "thinking_param": "reasoning_effort",
        "source": "models.dev",
        "note": "DeepSeek-V4-Flash，2026-04-24 发布",
    },
    # OpenCode Zen 免费模型（-free 后缀）的能力数据完全来自 models.dev 动态同步，
    # 不在此处硬编码。models.dev 查不到的免费模型由
    # PROVIDER_CAPABILITIES["opencode"] family 默认值兜底。
    # ========== OpenAI（Anthropic/Gemini/DeepSeek 同下） ==========
    "gpt-4o": {"context_limit": 128000, "supports_vision": True, "source": "openai_official"},
    "gpt-4o-mini": {"context_limit": 128000, "supports_vision": True, "source": "openai_official"},
    "gpt-4-turbo": {"context_limit": 128000, "supports_vision": True, "source": "openai_official"},
    "gpt-4": {"context_limit": 8192, "source": "openai_official"},
    "gpt-3.5-turbo": {"context_limit": 16385, "source": "openai_official"},
    # ========== Anthropic Claude ==========
    "claude-sonnet-4-20250514": {
        "context_limit": 200000,
        "supports_vision": True,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "anthropic_official",
        "note": "Claude Sonnet 4，支持 extended thinking",
    },
    "claude-3-5-sonnet-latest": {
        "context_limit": 200000,
        "supports_vision": True,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "anthropic_official",
        "note": "Claude 3.5 Sonnet，支持 extended thinking",
    },
    "claude-3-5-haiku-latest": {
        "context_limit": 200000,
        "supports_vision": True,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "anthropic_official",
        "note": "Claude 3.5 Haiku，支持 extended thinking",
    },
    "claude-3-opus-latest": {
        "context_limit": 200000,
        "supports_vision": True,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "anthropic_official",
        "note": "Claude 3 Opus，支持 extended thinking",
    },
    "claude-3-haiku-latest": {
        "context_limit": 200000,
        "supports_vision": True,
        "source": "anthropic_official",
        "note": "Claude 3 Haiku，**不支持** extended thinking（轻量型号，定位快速低成本）",
    },
    # ========== Google Gemini ==========
    "gemini-2.5-pro-preview-06-05": {"context_limit": 1000000, "supports_vision": True, "source": "google_official"},
    "gemini-2.0-flash": {"context_limit": 1000000, "supports_vision": True, "source": "google_official"},
    "gemini-1.5-pro": {"context_limit": 1000000, "supports_vision": True, "source": "google_official"},
    "gemini-1.5-flash": {"context_limit": 1000000, "supports_vision": True, "source": "google_official"},
    "gemini-1.5-flash-8b": {"context_limit": 1000000, "supports_vision": True, "source": "google_official"},
    # ========== DeepSeek（官方 API） ==========
    # 注意：2026-04-24 DeepSeek V4 已经发布（deepseek-v4-flash / deepseek-v4-pro，1M context）。
    # deepseek-chat（原 V3）和 deepseek-reasoner（原 R1）在当前 API 中的映射关系不明确，
    # 不在此录入，让它们走 L3（providers 插件声明 DeepSeek 默认值）或
    # L4（PROVIDER_CAPABILITIES["deepseek"]["context_limit"]=320000）兜底。
    # ========== 智谱 AI GLM-4 系列 ==========
    "glm-4-flash": {
        "context_limit": 128000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "zhipu_official",
    },
    "glm-4-flashx": {
        "context_limit": 128000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "zhipu_official",
    },
    "glm-4-plus": {
        "context_limit": 128000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "zhipu_official",
    },
    "glm-4-pro": {
        "context_limit": 128000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "zhipu_official",
    },
    "glm-4": {
        "context_limit": 128000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "source": "zhipu_official",
    },
    "glm-5-turbo": {
        "context_limit": 128000,
        "supports_thinking": True,
        "thinking_param": "thinking",
        "supports_vision": True,
        "source": "zhipu_official",
    },
    # ========== 通义千问 Qwen2.5（开源版） ==========
    "qwen2.5-7b-instruct": {"context_limit": 32768, "source": "alibaba_official"},
    "qwen2.5-14b-instruct": {"context_limit": 32768, "source": "alibaba_official"},
    "qwen2.5-72b-instruct": {"context_limit": 32768, "source": "alibaba_official"},
    "qwen2.5-7b-instruct-awq": {"context_limit": 32768, "source": "alibaba_official"},
    # ========== Meta Llama 3.1/3.3（Groq 等平台代理） ==========
    "llama-3.1-70b-versatile": {"context_limit": 131072, "source": "meta_official"},
    "llama-3.1-8b-versatile": {"context_limit": 131072, "source": "meta_official"},
    "llama-3.3-70b-versatile": {"context_limit": 131072, "source": "meta_official"},
    "llama-4-scout-17b-16e-instruct": {"context_limit": 131072, "source": "meta_official"},
    "meta-llama/llama-4-scout-17b-16e-instruct": {"context_limit": 131072, "source": "meta_official"},
    "meta-llama/meta-llama-3.1-70b-instruct": {"context_limit": 131072, "source": "meta_official"},
    "meta-llama/meta-llama-3.1-8b-instruct": {"context_limit": 131072, "source": "meta_official"},
    # ========== Groq 平台上的特殊模型 ==========
    "openai/gpt-oss-120b": {
        "context_limit": 131072,
        "supports_thinking": True,
        "source": "models.dev",
        "note": "OpenAI gpt-oss-120b 开源模型，2025-08-05 发布",
    },
    "openai/gpt-oss-20b": {"context_limit": 131072, "supports_thinking": True, "source": "models.dev"},
    "gpt-oss:120b": {"context_limit": 131072, "supports_thinking": True, "source": "models.dev"},
    "gpt-oss:20b": {"context_limit": 131072, "supports_thinking": True, "source": "models.dev"},
    "moonshotai/kimi-k2-instruct-0905": {"context_limit": 131072, "source": "models.dev"},
    "groq/compound": {"context_limit": 131072, "source": "models.dev"},
    # ========== 百度千帆（文心） ==========
    "ernie-3.5-8k": {"context_limit": 8192, "source": "baidu_official"},
    "ernie-3.5-4k": {"context_limit": 4096, "source": "baidu_official"},
    "ernie-speed-8k": {"context_limit": 8192, "source": "baidu_official"},
    "ernie-speed-128k": {"context_limit": 128000, "source": "baidu_official"},
    # ========== 火山方舟 Doubao ==========
    "doubao-seed-code": {"context_limit": 200000, "source": "vendor_official", "note": "火山方舟编程模型"},
    "doubao-pro-32k": {"context_limit": 32000, "source": "vendor_official"},
    # ========== SiliconFlow（硅基流动）上的 Qwen / GLM / DeepSeek ==========
    "deepseek-ai/deepseek-r1": {
        "context_limit": 200000,
        "supports_thinking": True,
        "thinking_param": "thinking_budget",
        "source": "vendor_official",
    },
    "deepseek-ai/deepseek-v2-chat": {"context_limit": 32000, "source": "vendor_official"},
    "thudm/glm4-9b-chat": {"context_limit": 32768, "source": "vendor_official"},
    "qwen/qwen2-72b-instruct": {"context_limit": 32768, "source": "vendor_official"},
    # ========== Ollama（本地模型） ==========
    "llama3": {"context_limit": 8192, "source": "ollama_official", "note": "Meta Llama 3 8B 默认 8k"},
    "llama3.1": {"context_limit": 131072, "source": "ollama_official", "note": "Meta Llama 3.1"},
    "qwen2.5": {"context_limit": 32768, "source": "ollama_official", "note": "Qwen2.5 默认 32k"},
    "qwen2.5-coder": {"context_limit": 32768, "source": "ollama_official"},
    "mistral": {"context_limit": 32768, "source": "ollama_official"},
    "phi3": {"context_limit": 4096, "source": "ollama_official"},
}


class _DisplayBatch:
    """只在一次同步构建展示目录期间复用。目录热更新后即使模型同名也重新解析。"""

    def __init__(self):
        self.profiles = {}
        self.defaults = {}
        self.partitions = {}
        self.providers = {}

    @cached_property
    def overrides(self):
        from ...dependencies import base_configuration

        return base_configuration.Settings.llm_model_overrides.value or {}

    @cached_property
    def catalog(self):
        # 同一轮同步构建共用一份目录，避免每行分别为服务商分区和全局表获取锁。
        from .models_dev_sync import get_dynamic_models

        return get_dynamic_models()

    @cached_property
    def provider_ids(self):
        return _get_models_dev_map()

    def lookup_alias(self, provider_id, partition, lower):
        cached = self.partitions.get(provider_id)
        if cached is None or cached[0] is not partition:
            aliases = {}
            for key, value in partition.items():
                # 与逐行扫描一样，重名时保留首个。精确名和全小写键仍优先。
                aliases.setdefault(str(key).lower(), value)
            cached = self.partitions[provider_id] = (partition, aliases)
        return cached[1].get(lower)


_display_batch: ContextVar[_DisplayBatch | None] = ContextVar("model_display_batch", default=None)


@contextmanager
def model_display_batch():
    """提供与单行相同的查询入口，避免 UI 为每个模型反复读取服务映射和服务商档案。"""
    token = _display_batch.set(_DisplayBatch())
    try:
        yield resolve_capabilities_for_model
    finally:
        _display_batch.reset(token)


def _display_catalog():
    batch = _display_batch.get()
    if batch is not None:
        return batch.catalog
    from .models_dev_sync import get_dynamic_models

    return get_dynamic_models()


def _get_dynamic_model_capabilities(model_name: str) -> Optional[Dict[str, Any]]:
    """从 models.dev 动态缓存中查询模型能力，失败返回 None。"""
    try:
        dynamic = _display_catalog()
        return dynamic.model_capabilities.get(model_name) or dynamic.model_capabilities.get(model_name.lower())
    except Exception:
        return None


def _get_models_dev_map() -> Dict[str, str]:
    """服务商名 → models.dev provider id（运行时读插件声明；失败返回空表）"""
    try:
        from ...registries.provider_registry import ProviderRegistry

        return ProviderRegistry.get_instance().models_dev_map()
    except Exception:
        return {}


def _get_partitioned_model_capabilities(model_name: str, provider: str) -> Optional[Dict[str, Any]]:
    """按 (provider, model) 精确查 models.dev 分区索引；查不到返回 None。

    分区索引是 provider_id → model_id → caps 的嵌套 dict（不合并），
    先用插件声明的 models_dev_id 把服务商名换成 provider_id，再做两级精确匹配
    （精确 → 小写，与扁平索引同款宽松度）。分区缺失（老缓存）或未命中 → None。
    """
    try:
        dynamic = _display_catalog()
        partitioned = getattr(dynamic, "model_capabilities_partitioned", None) or {}
        if not partitioned:
            return None
        batch = _display_batch.get()
        mapping = batch.provider_ids if batch is not None else _get_models_dev_map()
        provider_id = mapping.get(provider, "")
        if not provider_id:
            return None
        partition = partitioned.get(provider_id)
        if not isinstance(partition, dict):
            return None
        name = model_name.strip()
        found = partition.get(name)
        if found is None:
            found = partition.get(name.lower())
        if found is None:
            # 分区键大小写不一（models.dev 偶有大写混写）→ 做一次归一化扫描
            lower = name.lower()
            if batch is not None:
                found = batch.lookup_alias(provider_id, partition, lower)
            else:
                for key, value in partition.items():
                    if str(key).lower() == lower:
                        found = value
                        break
        return found if isinstance(found, dict) else None
    except Exception:
        return None


def _get_provider_model_caps(name: str, provider: str) -> Dict[str, Any]:
    """查服务商插件的 per-model 能力声明（ProviderDef.model_capabilities）。

    命中条件：provider 名精确对应已注册 ProviderDef，且其 model_capabilities
    含该模型（strip 后全等；再兜一次小写）。返回副本防调用方改写声明。
    """
    if not provider:
        return {}
    try:
        batch = _display_batch.get()
        if batch is not None and provider in batch.providers:
            pdef = batch.providers[provider]
        else:
            from ...registries.provider_registry import ProviderRegistry

            pdef = ProviderRegistry.get_instance().get(provider)
            # 私有网关可能没有插件声明，同一批里也只查询一次。
            if batch is not None:
                batch.providers[provider] = pdef
    except Exception:
        return {}
    declared = getattr(pdef, "model_capabilities", None)
    if not isinstance(declared, dict) or not declared:
        return {}
    caps = declared.get(name)
    if not isinstance(caps, dict):
        caps = declared.get(name.lower())
    return dict(caps) if isinstance(caps, dict) else {}


def get_model_capabilities(model_name: str, provider: str = "") -> Dict[str, Any]:
    """按模型名查表，返回能力 dict；查不到返回空 dict。

    匹配规则：先按 strip 后的精确匹配，再按小写精确匹配。
    优先级：插件 per-model 声明 > models.dev 动态数据 > 硬编码 MODEL_CAPABILITIES。
    插件 per-model（ProviderDef.model_capabilities）是服务商对自家模型在自家
    网关下的权威声明：能力/限额/思考字段以插件为准（网关限额与官方 API 各自
    成立，不反向拉回）；插件未声明的展示性字段（cost 等）从下层补缺——否则
    私有 ID 命中插件层后价格信息丢失（2026-10-13 用户实测回归）。models.dev
    动态数据次之（可修正硬编码错误），同名 key 用动态值覆盖，硬编码独有字段
    （如 thinking_enable_value）保留作为补充。

    Args:
        model_name: 模型名
        provider: 服务商名（ProviderDef.name）。**给了就走 provider 维度的精确查**
            （先查插件 per-model 声明，再查 models.dev 分区索引，命中即用）；
            未命中或未给则降级到原有的「全局扁平索引」行为。15 处既有调用
            不传该参 → 行为不变。
    """
    if not model_name:
        return {}
    name = model_name.strip()
    if not name:
        return {}

    # L-1: 服务商插件 per-model 声明（provider 维度最精确）：能力/限额/思考
    # 以插件为准；插件未声明的展示性字段（cost 等）从下层链补缺
    provider_caps = _get_provider_model_caps(name, provider)
    if provider_caps:
        lower = _lower_chain_caps(name, provider)
        merged = dict(provider_caps)
        for k, v in lower.items():
            if k not in merged:
                merged[k] = v
        return merged

    return _lower_chain_caps(name, provider)


def _lower_chain_caps(name: str, provider: str) -> Dict[str, Any]:
    """下层链（硬编码 MODEL_CAPABILITIES ← models.dev 动态覆盖），供 L-1 补缺复用。"""
    # 先从硬编码取
    result: Dict[str, Any] = {}
    if name in MODEL_CAPABILITIES:
        result = MODEL_CAPABILITIES[name]
    else:
        name_lower = name.lower()
        if name_lower in MODEL_CAPABILITIES:
            result = MODEL_CAPABILITIES[name_lower]

    # models.dev 动态数据覆盖硬编码（动态数据是唯一权威）
    # 给了 provider → 先试分区精确查（同名模型跨服务商不串味）；未命中降级扁平查
    dynamic_caps = None
    if provider:
        dynamic_caps = _get_partitioned_model_capabilities(name, provider)
    if dynamic_caps is None:
        dynamic_caps = _get_dynamic_model_capabilities(name)
    if dynamic_caps is not None:
        # models.dev 完全为准：思考相关字段（supports_thinking / thinking_param）
        # 直接用动态值，不与本地硬编码做 OR 拉回。
        # 本地硬编码只在"models.dev 查不到该模型"（dynamic_caps is None）时才兜底，
        # 不能把动态明确的"不支持思考开关"又标回"支持"。
        # 非思考字段（context_limit / cost 等）动态缺省时保留硬编码补充。
        # 例外：thinking_enable_value 是 DriFox 私有扩展字段（models.dev 不提供，
        # 语义为"thinking.type 的具体取值"，如 MiniMax 系列用 "adaptive"），
        # 不参与动态剔除，作为硬编码补充保留，否则会回退成默认 "enabled" 导致
        # MiniMax 等厂商 400（只接受 adaptive/disabled）。
        thinking_keys = {"supports_thinking", "thinking_param"}
        hc_fallback = {k: v for k, v in result.items() if k not in thinking_keys and k not in dynamic_caps}
        result = {**dynamic_caps, **hc_fallback}

    return result


def normalize_reasoning_effort(effort, values=None) -> str:
    """校验思考等级：不在模型支持的 values 中时回退到中间值。

    不同模型的 reasoning_effort_values 不同（如 ["low","medium","high"]、
    ["high","max"]），用户保存的等级切模型后可能失效（如 "high" 对仅支持
    low/medium 的模型无效）。统一在此收敛：

    - values 为空（模型无该能力数据）→ 原样返回，保持默认兜底
    - effort 在 values 中 → 返回（保留原大小写）
    - effort 不在 values 中 → 取 values 中间值（models.dev 顺序即强度升序，
      偶数个取偏保守项，如 ["high","max"] → "high"）
    """
    values = [str(v) for v in (values or [])]
    if not values:
        return str(effort) if effort else "medium"
    eff = str(effort or "")
    lowers = [v.lower() for v in values]
    if eff.lower() in lowers:
        return values[lowers.index(eff.lower())]
    # 回退目标剔除关闭态：否则无效等级会退化成"不思考"（hy4-preview 等
    # 只有 ["none", "high"] 两档的模型首当其冲）
    effective = [v for v in values if v.lower() not in _EFFORT_OFF_VALUES] or values
    return effective[(len(effective) - 1) // 2]


def resolve_context_limit(llm_config: Dict[str, Any], default: int = 128000) -> int:
    """统一查找上下文窗口（tokens）。

    优先级（高 -> 低）：
        L0: 声明_上下文长度（能力弹窗的用户显式声明，模型级最高优先）
        L1: llm_config 显式填的 最大Token / context_limit / 上下文长度 / max_context_tokens
        L2: 模型能力（models.dev per-model，带 provider 精确查；降级链见模块 docstring）
        L3: providers 插件声明默认 最大Token
        L4: family 能力（PROVIDER_CAPABILITIES[family].context_limit）
        兜底: default

    L0 与 L1 必须并存：UI 能力胶囊走 resolve_model_capabilities（含声明层），
    预算走本函数。漏掉 L0 会让用户在能力弹窗里填的上下文长度只改标签不改实际
    预算（2026-11-16 用户实测「改完不生效」）。

    返回值始终 >= 1。
    """
    if not isinstance(llm_config, dict):
        return max(1, int(default))

    # L0: 能力声明（声明_上下文长度）
    declared_value = llm_config.get("声明_上下文长度")
    if declared_value not in (None, ""):
        try:
            declared_limit = int(declared_value)
        except (ValueError, TypeError):
            declared_limit = 0
        if declared_limit > 0:
            return declared_limit

    # L1: 显式值
    for key in _CONTEXT_LIMIT_KEYS:
        value = llm_config.get(key)
        if value not in (None, ""):
            try:
                return max(1, int(value))
            except (ValueError, TypeError):
                continue

    # L2: 模型名查表（带 provider 走分区精确查，防同名模型跨服务商串味）
    model = str(llm_config.get("模型名称", "") or "").strip()
    provider_for_l2 = str(llm_config.get("provider_name", "") or "").strip()
    caps = get_model_capabilities(model, provider_for_l2)
    if caps.get("context_limit"):
        try:
            return max(1, int(caps["context_limit"]))
        except (ValueError, TypeError):
            pass

    # L3: 服务商默认
    provider = str(llm_config.get("provider_name", "") or "").strip()
    if provider:
        default_config = constants.provider_default_config(provider)
        if default_config:
            v = default_config.get("最大Token")
            if v not in (None, ""):
                try:
                    return max(1, int(v))
                except (ValueError, TypeError):
                    pass

    # L4: family 兜底
    profile = get_provider_profile(llm_config)
    try:
        return max(1, int(profile.get("context_limit", default)))
    except (ValueError, TypeError):
        return max(1, int(default))


def resolve_max_output_tokens(llm_config: Dict[str, Any], default: int = 4096) -> int:
    """统一查找「最大输出 tokens」。

    优先级：
        L1: llm_config 显式填的 最大输出 / 最大新Token / max_tokens / max_output_tokens
        L2: 模型真实输出上限（models.dev caps.max_output_tokens，带 provider 分区精确查）
        L3: provider_profile.max_output_tokens（family 级）
        兜底: default

    语义拆分（P1-21）：「最大输出」是新键（api_param="max_tokens"），「最大Token」
    只作上下文窗口，不再在这里被读成输出上限——旧行为把"最大Token"一键双语义，
    用户填 200000（窗口）会被当 max_tokens 发出。
    """
    if not isinstance(llm_config, dict):
        return max(1, int(default))

    for key in ("最大输出", "最大新Token", "max_tokens", "max_output_tokens"):
        value = llm_config.get(key)
        if value not in (None, ""):
            try:
                return max(1, int(value))
            except (ValueError, TypeError):
                continue

    # L2: 模型真实输出上限（models.dev per-model，带 provider 走分区精确查）
    model = str(llm_config.get("模型名称", "") or "").strip()
    provider = str(llm_config.get("provider_name", "") or "").strip()
    caps = get_model_capabilities(model, provider)
    caps_max = caps.get("max_output_tokens")
    if caps_max not in (None, ""):
        try:
            return max(1, int(caps_max))
        except (ValueError, TypeError):
            pass

    profile = get_provider_profile(llm_config)
    try:
        return max(1, int(profile.get("max_output_tokens", default)))
    except (ValueError, TypeError):
        return max(1, int(default))


def get_caps_max_output_tokens(model: str, llm_config: Optional[Dict[str, Any]] = None) -> Optional[int]:
    """查模型真实输出上限（models.dev per-model 的 max_output_tokens）。

    这是 `_cap_max_output_tokens` 的 L0 层数据源：命中即返回该上限（供
    ``min(用户值, caps 上限)`` 使用），未命中返回 None 表示调用方应继续走
    原有的 family / absolute_limit 链。

    带 provider（llm_config["provider_name"]）时走分区精确查，防同名模型串味。

    Returns:
        正整数上限，或 None（无 caps 数据 / 值非法）。
    """
    if not model:
        return None
    cfg = llm_config or {}
    provider = str(cfg.get("provider_name", "") or "").strip()
    caps = get_model_capabilities(model, provider)
    value = caps.get("max_output_tokens")
    if value in (None, ""):
        return None
    try:
        parsed = int(value)
    except (ValueError, TypeError):
        return None
    return parsed if parsed > 0 else None


def apply_model_defaults(
    config: Dict[str, Any],
    model_name: str,
    declared: Optional[Dict[str, Any]] = None,
    provider: str = "",
) -> Dict[str, Any]:
    """对 config 字典叠加上模型默认值，返回新 dict（不修改原对象）。

    合并顺序（低 → 高）：
        L1: DEFAULT_MODEL_PARAMS        （硬编码兜底）
        L2: config 中已有的值           （已保存/saved_providers/插件默认）
        L3: MODEL_CAPABILITIES[模型名]  （模型固有能力，覆盖 L1/L2 中对应的键）
        ─ 后续在 _load_model_config_to_card 中还有 model_overrides（最高）

    所以最终优先级：model_overrides > 模型能力 > config > 硬编码兜底

    用途：当服务商不在 providers 插件（自定义服务商）时，
    确保 UI 能看到合理的默认值（温度 0.7、top_p 1.0 等）。
    当服务商已知但模型能力更强时，模型能力会覆盖服务商默认（最大Token 等）。

    Args:
        declared: 「声明_*」六键子集（P1-9 批 b，来自 model_overrides 的用户
            显式声明）。调用点的 overrides 在本函数之后才灌入 config，故需
            提前传入。规则：declared["声明_支持思考"] 非空时**以声明为准**——
            模型能力说不支持也不摘思考字段（声明 True 场景）；同时跳过思考
            字段的默认补值（声明 False / True 场景都不替用户做主）。
            只不摘、不补，不改其余行为。缺省 None = 无声明，原行为。
    """
    result = {}
    # L1: 硬编码兜底
    result.update(DEFAULT_MODEL_PARAMS)
    # L2: config 已有值（saved_providers + 插件默认）
    result.update(config)
    # 声明层判定（批 b）：声明_支持思考非空 = 用户显式声明思考能力
    declared_present = False
    if declared:
        declared_thinking = declared.get("声明_支持思考")
        declared_present = declared_thinking not in (None, "")
    # 声明了强度档位（声明_思考强度非空）→ effort 型思考是用户的显式意图，
    # 需补「思考模式/思考等级」默认值：否则参数卡 config 无「思考等级」键
    # 整行不渲染、思考胶囊 raw_effort 为空恒隐藏（实测 hy4free 2026-11-06）。
    # 「批 b 不补」针对的是声明_支持思考（能力声明），档位声明自带参数语义，
    # 与 L3 自动链 effort 型补值规则对称。
    if declared and declared.get("声明_支持思考") is not False:
        # 声明 False（不支持思考）优先：档位与 False 并存同属矛盾组合，尊重显式否定
        declared_effort = _parse_declared_value("reasoning_effort_values", declared.get("声明_思考强度"))
        if declared_effort:
            if "思考模式" not in result:
                result["思考模式"] = True
            if "思考等级" not in result:
                # 默认取第一个"非关闭"档位（对齐 L3 自动链同款规则）
                default_effort = next((v for v in declared_effort if str(v).lower() not in _EFFORT_OFF_VALUES), None)
                result["思考等级"] = default_effort or (declared_effort[0] if declared_effort else "medium")
    # L3: 模型能力（覆盖前两层，之后 model_overrides 还会覆盖回来）
    # provider 走 L-1 插件 per-model 层：私有模型 ID 在 models.dev 不存在，
    # 不带 provider 查 caps 全链落空 → 思考字段默认值整段跳过（参数卡无思考配置）
    caps = get_model_capabilities(model_name, provider)
    if caps.get("context_limit"):
        result["最大Token"] = caps["context_limit"]
        result["上下文长度"] = caps["context_limit"]
        if caps.get("supports_thinking"):
            # 仅在 config 还没显式设置时填默认（避免覆盖用户的 model_overrides）；
            # 有声明时不补——思考字段的最终归属由声明场景全权决定
            if not declared_present:
                if "思考模式" not in result:
                    result["思考模式"] = True
                # 思考等级只对 reasoning_effort 型模型有意义（toggle/budget 型无强度概念）
                if "思考等级" not in result and caps.get("thinking_param") == "reasoning_effort":
                    # 默认等级优先取 models.dev 给出的 effort 可选值第一个，
                    # 否则回退固定默认（如 deepseek 等无 values 数据的模型）
                    effort_values = caps.get("reasoning_effort_values") or []
                    # 默认取第一个"非关闭"档位：values 首项常是 none/no_think
                    default_effort = next((v for v in effort_values if str(v).lower() not in _EFFORT_OFF_VALUES), None)
                    result["思考等级"] = default_effort or (effort_values[0] if effort_values else "medium")
        elif not declared_present:
            # 模型不支持思考 → 主动移除思考相关字段。
            # 声明_支持思考 非空时跳过摘除：用户显式声明支持思考，models.dev
            # 数据缺失/错误不得反向覆盖（补回由 _ensure_thinking_fields 按
            # effective 判定收口）。
            result.pop("思考模式", None)
            result.pop("思考等级", None)
            result.pop("思考预算", None)
    return result


def resolve_model_capabilities(
    llm_config: Dict[str, Any],
    provider_name: str = "",
    sources: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """模型能力的统一解析入口：声明层优先，自动链兜底（P1-9）。

    层链（每键独立，高 → 低）：
        L0 声明_*   llm_config 里的「声明_*」六键（model_overrides 灌入的用户显式声明）
        L1 caps     get_model_capabilities(model, provider)
                    （内部已按 models.dev 动态 > 硬编码 MODEL_CAPABILITIES 归并）
        L3 family   providers 插件聚合的 family 能力（get_provider_profile）
        L4 default  DEFAULT_MODEL_PARAMS 兜底（仅 context_limit；max_output_tokens
                    语义拆分后无兜底——「最大Token」是窗口键，当输出上限兜底会
                    让 max_tokens 恒发默认值，违背 P1-21 拆分意图）

    六键映射：声明_上下文长度→context_limit、声明_最大输出→max_output_tokens、
    声明_支持图像→supports_vision、声明_支持思考→supports_thinking、
    声明_思考参数→thinking_param、声明_思考强度→reasoning_effort_values。

    声明值判空规则：v not in (None, "") 才算声明；空串/None = 自动（走自动链）。
    声明值解析失败（如上下文长度填了非数字）→ 跳过该层走自动链，不抛错。

    Args:
        llm_config: 发送链 llm_config（含「模型名称」/「provider_name」/声明键）。
        provider_name: 服务商名；缺省从 llm_config["provider_name"] 取。
        sources: 可选输出参数——调用方传 dict 进来，本函数按 caps 字段名
            就地填每键生效层（"declared"/"caps"/"family"/"default"，无值 None）。
            供段三来源标注复用一次解析的结果。

    Returns:
        caps 同构 dict（只含有值的键），消费方可直接替换
        get_model_capabilities 的返回值使用。
    """
    cfg = llm_config or {}
    model = str(cfg.get("模型名称", "") or "")
    provider = str(provider_name or cfg.get("provider_name", "") or "").strip()

    caps = get_model_capabilities(model, provider) if model else {}
    # 仅本轮展示目录内，未命中模型表、没有声明的行共享服务商默认值。
    # 每行仍查模型表。来源追踪、匿名服务商和任何额外配置均走完整解析。
    batch = _display_batch.get() if provider else None
    use_defaults = (
        batch is not None and not caps and sources is None
        and len(cfg) == 2 and "模型名称" in cfg and "provider_name" in cfg
    )
    if use_defaults and provider in batch.defaults:
        return batch.defaults[provider].copy()

    fields = list(DECLARED_CAPABILITY_KEYS.values())
    out: Dict[str, Any] = {}
    src = sources if sources is not None else None
    if src is None:
        src = {}
    for field in fields:
        src[field] = None

    # L0：声明层（空 = 自动，走链；解析失败同空处理）
    for decl_key, field in DECLARED_CAPABILITY_KEYS.items():
        raw = cfg.get(decl_key)
        if raw in (None, ""):
            continue
        parsed = _parse_declared_value(field, raw)
        if parsed is None:
            continue
        out[field] = parsed
        src[field] = "declared"

    # L1：模型能力（动态 models.dev > 硬编码，已在 get_model_capabilities 内归并）
    for field in fields:
        if field in out:
            continue
        if field in caps and caps[field] not in (None, ""):
            out[field] = caps[field]
            src[field] = "caps"
    # 辅助字段透传（非六键、无声明层/family/default）：thinking.type 的具体取值
    # （如 MiniMax 系 "adaptive"），思考发送链（_apply_thinking）与 caps 同构消费
    if "thinking_enable_value" in caps and caps["thinking_enable_value"] not in (None, ""):
        out.setdefault("thinking_enable_value", caps["thinking_enable_value"])
    # 展示性字段透传（cost / note 等）：本函数契约是「caps 同构 dict」，只返回六键
    # 会让消费方（模型列表价格列 / 选择卡金额）整块变空
    for key, value in caps.items():
        if key in out or key in fields:
            continue
        out[key] = value

    # L3：family 能力（providers 插件按 family 聚合声明）
    if any(src.get(f) is None for f in fields):
        # 未指定服务商时按模型配置推断，不能在不同模型之间共用档案。
        if batch is not None and provider in batch.profiles:
            profile = batch.profiles[provider]
        else:
            try:
                profile = get_provider_profile({"provider_name": provider} if provider else dict(cfg))
                if batch is not None:
                    batch.profiles[provider] = profile
            except Exception:
                profile = {}
        for field in fields:
            if field in out:
                continue
            if field in profile and profile[field] not in (None, ""):
                out[field] = profile[field]
                src[field] = "family"

    # L4：DEFAULT_MODEL_PARAMS 兜底（仅 context_limit，见 docstring）
    if "context_limit" not in out:
        fallback = DEFAULT_MODEL_PARAMS.get("上下文长度")
        if fallback not in (None, ""):
            out["context_limit"] = fallback
            src["context_limit"] = "default"

    # 一致性归一：档位列表存在 → thinking_param 必为 reasoning_effort。
    # 声明层 L0 逐键独立解析，用户可声明出 thinking + effort_values 并存的
    # 自相矛盾组合（实测 hy4free：UI 参数卡/思考胶囊全隐藏、发送链只发
    # thinking 布尔而强度不生效）。models_dev_sync 自动链已有同规则
    # （effort 型优先，见其 reasoning_options 解析段），此处对最终合并结果
    # 收口，声明/能力/族三层来源一视同仁。
    if (
        out.get("reasoning_effort_values")
        and out.get("thinking_param") != "reasoning_effort"
        and cfg.get("声明_支持思考") is not False  # 显式声明不支持思考 → 档位视为误填，不归一
    ):
        out["thinking_param"] = "reasoning_effort"
        # 生效层跟随档位来源：归一由档位声明触发，弹窗来源列与档位一致
        src["thinking_param"] = src.get("reasoning_effort_values") or "declared"

    if use_defaults and provider in batch.profiles:
        batch.defaults[provider] = out.copy()
    return out


def resolve_capabilities_for_model(
    model: str,
    provider: str = "",
    sources: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """UI 展示统一入口：用户声明（ModelOverrides 六键）+ resolve 链合成。

    展示点（服务商模型列表 / 模型选择卡 / 模型按钮 tooltip / 思考强度胶囊）
    必须走本函数。只用 ``get_model_capabilities`` 会让用户在能力面板里声明的
    多模态 / 思考 / 上下文「看起来没生效」（2026-10-30 用户实测）。

    Args:
        model: 模型名
        provider: ``ProviderDef.name``（与 ModelOverrides 的键前缀一致）
        sources: 可选输出参数，透传给 ``resolve_model_capabilities``
    """
    declared: Dict[str, Any] = {}
    try:
        # 延迟导入：model_declarations 顶层依赖本模块的六键表，避免循环 import
        from .model_declarations import read_declarations

        batch = _display_batch.get()
        if batch is not None:
            overrides = batch.overrides
        else:
            from ...dependencies import base_configuration

            overrides = base_configuration.Settings.llm_model_overrides.value
        if overrides:
            declared = read_declarations(overrides, provider, model)
    except Exception:
        declared = {}
    cfg: Dict[str, Any] = {"模型名称": model, "provider_name": provider}
    cfg.update(declared)
    return resolve_model_capabilities(cfg, provider, sources)


def get_model_capability_sources(model: str, provider: str = "") -> Dict[str, str]:
    """查六键能力的自动链生效层（无声明场景，段三来源标注用）。

    Returns:
        {caps 字段名: 生效层}。层取值 "caps"/"family"/"default"，
        全链无值的键为 None。声明层（"declared"）只会在带 llm_config 的
        resolve_model_capabilities 里出现——本函数专查静态自动链。
    """
    sources: Dict[str, str] = {}
    resolve_model_capabilities({"模型名称": model or "", "provider_name": provider or ""}, provider, sources)
    return sources
