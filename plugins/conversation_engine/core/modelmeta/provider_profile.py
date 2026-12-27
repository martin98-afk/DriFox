# -*- coding: utf-8 -*-
"""
Provider profile helpers.

These helpers intentionally derive capabilities from the application's
live provider config (`API_URL`, `模型名称`, `认证方式`) so the chatter layer
stays aligned with software-level provider settings.
"""

import hashlib
import uuid as _uuid
from typing import Any, Dict, List, Optional


class ProviderConfigCollision(Exception):
    """保存时 (API_URL, API_KEY) 组合与已有条目冲突"""

    def __init__(self, existing_config_id: str, existing_name: str = ""):
        self.existing_config_id = existing_config_id
        self.existing_name = existing_name
        super().__init__(
            f"该 (API_URL, API_KEY) 组合已被「{existing_name or existing_config_id}」占用，请修改后重试"
        )


def compute_provider_config_id(provider_info: Dict[str, Any]) -> str:
    """用 (API_URL, API_KEY) 的稳定 hash 作为 config_id（替代旧 uuid）。

    返回 SHA-256(f"{url}\\x00{apikey}") 的前 8 位 hex；
    url 和 apikey 都为空时兜底用随机 uuid。

    用 (URL, apikey) 而非纯 apikey 的目的：同一服务商常会有「coding plan
    vs 普通 plan」之类走不同 base_url 的配置，URL 参与 hash 才能正确区分。
    用 hash 而非 uuid 的目的：编辑同一 (URL, apikey) 的服务商时始终命中
    同一条目，避免「保存后产生重复条目」的 bug。
    """
    api_url = (provider_info.get("API_URL", "") or "").strip()
    api_key = (provider_info.get("API_KEY", "") or "").strip()
    if not api_url and not api_key:
        return _uuid.uuid4().hex[:8]
    return hashlib.sha256(f"{api_url}\x00{api_key}".encode("utf-8")).hexdigest()[:8]


def apply_provider_save(
    saved_providers: Dict[str, Dict[str, Any]],
    provider_info: Dict[str, Any],
    provider_name: str,
    is_new: bool = False,
) -> str:
    """把一次服务商保存应用到 saved_providers 字典上，返回新的 config_id。

    - 新建（is_new=True）：按 (URL, apikey) hash 落新条目；如果 hash 撞到已有条目则拒绝。
    - 编辑且 (URL, apikey) 没变：原位更新同一条目。
    - 编辑且 (URL, apikey) 变了：删旧条目，按新组合落新位置（新 hash 撞到别的条目则拒绝）。
    - 编辑模式 + 兜底（provider_info 没带 config_id 字段的老数据）：
      按 (URL, apikey) 在 saved_providers 里反查，查到多条则合并，查不到则落新位置。

    该函数会就地修改 saved_providers 和 provider_info（写入 config_id 字段）。
    发生冲突时抛出 ProviderConfigCollision。
    """
    new_config_id = compute_provider_config_id(provider_info)
    old_config_id = provider_info.get("config_id", "")

    # ---- 兜底：编辑模式 + 老数据（无 config_id 字段）按 (URL, KEY) 反查 ----
    # 新建模式不走此兜底（正常情况新建表单不带 config_id）
    if not old_config_id and not is_new:
        api_url = (provider_info.get("API_URL", "") or "").strip()
        api_key = (provider_info.get("API_KEY", "") or "").strip()
        duplicates: List[str] = [
            k
            for k, v in saved_providers.items()
            if (v.get("API_URL", "") or "").strip() == api_url
            and (v.get("API_KEY", "") or "").strip() == api_key
        ]
        if duplicates:
            old_config_id = duplicates[0]
            for dup in duplicates[1:]:
                saved_providers.pop(dup, None)

    # ---- 写入 hash 到 provider_info ----
    provider_info["config_id"] = new_config_id
    provider_info["provider_name"] = provider_name

    # ---- 撞 id 冲突检测 ----
    # new_config_id 已经是别人家的 key 了 → 拒绝保存，抛出异常
    if new_config_id != old_config_id and new_config_id in saved_providers:
        existing = saved_providers[new_config_id]
        existing_name = (
            existing.get("name", "")
            or existing.get("provider_name", "")
            or new_config_id
        )
        raise ProviderConfigCollision(new_config_id, existing_name)

    # ---- 写入 saved_providers ----
    # merge 而非整体赋值：provider_info 显式含某键（含空串）→ 覆盖；未含 → 保留
    # 既有未知键（插件新增元数据不会因用户编辑一次就丢）
    if is_new and old_config_id == new_config_id:
        saved_providers[new_config_id] = {**saved_providers.get(new_config_id, {}), **provider_info}
        return new_config_id

    if is_new or not old_config_id:
        saved_providers[new_config_id] = {**saved_providers.get(new_config_id, {}), **provider_info}
        return new_config_id

    if old_config_id == new_config_id:
        saved_providers[new_config_id] = {**saved_providers.get(new_config_id, {}), **provider_info}
        return new_config_id

    # (URL, apikey) 变了：旧条目删掉，按新组合落新位置
    if old_config_id in saved_providers:
        del saved_providers[old_config_id]
    saved_providers[new_config_id] = {**saved_providers.get(new_config_id, {}), **provider_info}
    return new_config_id


# 合理的输出 token 上限（基于各模型已知的 API 限制）
# 这些值作为用户未指定 max_tokens 时的默认值，
# 不再作为硬性截断上限（具体截断逻辑在 chat_worker 中处理）
# 注：PROVIDER_CAPABILITIES 已迁移至 providers 插件
# （ProviderDef.capabilities / family 字段），运行时经 ProviderRegistry
# 的 family_capabilities() 聚合，不再存在硬编码能力表。


def detect_provider_family(llm_config: Dict[str, Any]) -> str:
    # 插件声明优先：providers 插件 ProviderDef.family 是权威来源
    # （消除「声明层与运行时探测双源」这个最大漂移点）。
    # 未声明 / 未注册的服务商（自定义、老配置别名）落回下方 if 链。
    """按 llm_config 判定服务商家族标识（如 openai / anthropic / gemini / deepseek）。

    matches() 里做「是否我该接管」判断时常用。
    """
    from ...registries.provider_registry import ProviderRegistry

    name = str(llm_config.get("provider_name", "") or "")
    try:
        provider = ProviderRegistry.get_instance().get(name)
        declared = str(getattr(provider, "family", "") or "")
    except Exception:
        declared = ""
    if declared:
        return declared

    api_url = str(llm_config.get("API_URL", "") or "").lower()
    model = str(llm_config.get("模型名称", "") or "").lower()
    auth = str(llm_config.get("认证方式", "") or "").lower()

    # CodeBuddy 网关必须先于 glm/deepseek 等模型名前缀判断：
    # 其模型池含 glm-*/deepseek-* 系，按模型名会误判成 zhipu/deepseek 族
    if "copilot.tencent.com" in api_url:
        return "codebuddy"
    if "anthropic" in api_url or model.startswith("claude"):
        return "anthropic"
    if "generativelanguage.googleapis.com" in api_url or model.startswith("gemini"):
        return "gemini"
    if "dashscope.aliyuncs.com" in api_url or "maas.aliyuncs.com" in api_url or model.startswith("qwen"):
        return "dashscope"
    if "bigmodel.cn" in api_url or model.startswith("glm"):
        return "zhipu"
    if "opencode.ai" in api_url:
        return "opencode"
    if "deepseek.com" in api_url or model.startswith("deepseek"):
        return "deepseek"
    if "api.groq.com" in api_url or "groq/" in model:
        return "groq"
    if "siliconflow.cn" in api_url:
        return "siliconflow"
    if "minimax" in api_url or model.startswith("minimax"):
        return "minimax"
    if "volces.com" in api_url or "ark.cn-beijing" in api_url or model.startswith("doubao"):
        return "volcengine"
    if "qianfan.baidubce.com" in api_url or auth == "bce":
        return "baidu_qianfan"
    if "localhost:11434" in api_url or auth == "none":
        return "ollama"
    if "localhost:1234" in api_url:
        return "lmstudio"
    if "api.openai.com" in api_url or model.startswith(("gpt-", "o1", "o3")):
        return "openai"
    return "custom"


def get_provider_profile(llm_config: Dict[str, Any]) -> Dict[str, Any]:
    """按 llm_config 推断服务商档案（family / 显示名 / 特性标记）。

    写 model adapter 时用它判家族；返回 dict，键随服务商家族不同。
    """
    family = detect_provider_family(llm_config)

    # family 能力由 providers 插件聚合（ProviderRegistry.family_capabilities），
    # 插件未声明的 family（如自定义 lmstudio）回退内置 custom 兜底
    from ...registries.provider_registry import ProviderRegistry

    try:
        capabilities = ProviderRegistry.get_instance().family_capabilities(family)
    except Exception:
        capabilities = {}
    profile = dict(capabilities)
    profile["family"] = family
    profile["auth_type"] = str(llm_config.get("认证方式", "bearer") or "bearer").lower()
    return profile


def resolve_extra_headers(
    llm_config: Optional[Dict[str, Any]] = None,
    session_id: str = "",
) -> Dict[str, str]:
    """解析服务商插件声明的请求头（capabilities），两通道合并：

    - extra_headers：静态自定义头 dict（伪装 UA / X-Product 等），声明即注入，
      不依赖会话；同名键覆盖 openai SDK 默认头（如 User-Agent）。
      值为 callable 时按当前 llm_config 求值（如 CodeBuddy 按各配置的
      refresh_token 换 access_token）。
    - session_header：网关会话标识头名，值=传入的 session_id。OpenCode Zen/Go
      等网关要求每个 LLM 请求携带稳定会话标识（2026-09 起缺失报 400
      MissingSessionID）。

    头名/头值均由 providers 插件按 family 声明，本函数只做通用求值。
    所有发 LLM 请求的执行层（chat_worker / subagent_worker / 摘要 / 审批审核）
    统一走此入口，避免各链路自行实现导致漂移。

    Returns:
        头 dict；无声明或无值时返回空 dict。
    """
    llm_config = llm_config or {}
    headers: Dict[str, str] = {}
    try:
        profile = get_provider_profile(llm_config)
    except Exception:
        return headers
    extra = profile.get("extra_headers")
    if isinstance(extra, dict):
        for name, value in extra.items():
            if value is None:
                continue
            # 可调用值 = 动态头：按当前请求的 llm_config 取值
            # （如 CodeBuddy 按各配置的 refresh_token 换 access_token）。
            # 求值后为 None = 本次请求不发送该头：OpenCode Go 无 workspace 时
            # 空值 x-opencode-org-id 会被网关判 400 且响应体为空（2026-11-08 实测），
            # 日志只剩 "Error response body:" 无法归因。空串仍照发（保留
            # 「空 Authorization → 网关 401」的既有语义）。
            resolved = value(llm_config) if callable(value) else value
            if resolved is None:
                continue
            headers[str(name)] = str(resolved)
    if session_id:
        header = profile.get("session_header")
        if header:
            headers[str(header)] = session_id
    return headers


def resolve_auth_error_hook(llm_config: Optional[Dict[str, Any]] = None) -> Optional[Any]:
    """服务商插件声明的 401 自愈钩子（capabilities.auth_error_hook）；无声明返回 None。

    钩子签名 ``hook(llm_config) -> bool``：True = 已换到新凭据，调用方可重试；
    False = 无法自愈，调用方按原错误抛出。OAuth 类服务商的 access_token 可能
    在本地过期时间之前被服务端吊销（OpenCode 实测），仅靠时间判定刷新永远
    等不到，故由执行层在收到 401 时回调。
    """
    try:
        profile = get_provider_profile(llm_config or {})
    except Exception:
        return None
    hook = profile.get("auth_error_hook")
    return hook if callable(hook) else None

def resolve_token_ratio(llm_config: Optional[Dict[str, Any]] = None, model: Optional[str] = None) -> float:
    """解析本地 token 估算的模型校正系数（除数）。

    优先级（高 → 低）：
      1. llm_config["token_ratio"]                 —— 服务商配置 / app.config 手动覆盖（用户可调）
      2. ProviderDef.capabilities["token_ratio"]   —— 服务商插件声明的能力（按 family 聚合）
      3. _MODEL_TOKEN_RATIOS[model]                —— 按模型名子串的兜底默认值

    系数语义 = 实际模型分词器 token 数 / cl100k_base(或快估) token 数。
    中文模型（Qwen/DeepSeek/GLM/MiniMax/Kimi）对中文远比 cl100k_base 高效，
    故为除数（< 1）。详见 token_estimator._MODEL_TOKEN_RATIOS 注释。

    背景：MiniMax 等部分厂商的 API 不返回 usage（prompt_tokens），本地估算是唯一口径；
    旧实现把中文模型系数写成乘数 1.04~1.08，导致本地估算比 API 真实值高约 2 倍。
    """
    llm_config = llm_config or {}
    override = llm_config.get("token_ratio")
    if isinstance(override, (int, float)) and override > 0:
        return float(override)
    try:
        profile = get_provider_profile(llm_config)
        cap = profile.get("token_ratio")
        if isinstance(cap, (int, float)) and cap > 0:
            return float(cap)
    except Exception:
        pass
    from ...dependencies import base_tokens

    return base_tokens.get_model_token_ratio(model or str(llm_config.get("模型名称", "gpt-4") or "gpt-4"))


def resolve_capability_type(provider_info: Dict[str, Any]) -> str:
    """配置 dict → 能力类型。两级解析：
    1. provider_name 反查 ProviderDef.capability_type 命中 → 声明优先
       （预置实例的权威来源；UI 禁止手改，插件升级改声明后跟随新声明）
    2. 反查 miss（自定义实例）→ 磁盘键 capability_type（编辑卡下拉落盘的权威来源）
    3. 均未命中（老配置无键 + 未注册）→ 兜底 chat
    """
    info = provider_info or {}
    name = str(info.get("provider_name", "") or "").strip()
    if name:
        try:
            # 函数内延迟 import：测试 monkeypatch 的是 provider_registry 模块属性，
            # 顶层 import 会绕过补丁；同时避免 provider_profile ↔ provider_registry 顶层环
            from ...registries.provider_registry import ProviderRegistry

            definition = ProviderRegistry.get_instance().get(name)
            if definition is not None:
                return str(getattr(definition, "capability_type", "chat") or "chat").strip() or "chat"
        except Exception:
            pass
    disk_value = str(info.get("capability_type", "") or "").strip()
    if disk_value:
        return disk_value
    return "chat"


def chat_fallback_candidate(valid_configs: Dict[str, Dict[str, Any]]) -> str:
    """当前选择失效时，从 chat 实例里取首个 config_id；无 chat 返回空串。

    「首个」依赖 valid_configs 的 dict 插入序（即配置列表构建顺序）；
    未来重构若换容器或重排键，回退目标会随之静默漂移，需重新确认确定性。
    """
    for config_id, info in (valid_configs or {}).items():
        if str((info or {}).get("capability_type", "chat") or "chat") == "chat":
            return str(config_id)
    return ""


# re-export：selector_data 属 provider_profile 同链既有导入入口，测试与调用方从此处取
from .selector_data import build_selector_provider_data  # noqa: E402,F401
