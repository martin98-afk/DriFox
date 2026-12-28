# -*- coding: utf-8 -*-
"""
服务商插件 — Google Gemini

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
"""

from drifox_zero.sdk import ProviderDef


def _fetch_models(config):
    """模型列表获取钩子：原生 GET /v1beta/models（OpenAI 兼容端点无 /models，实测 404）。"""
    import requests

    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return []
    base = str((config or {}).get("API_URL", "") or "").strip().rstrip("/")
    if base.endswith("/openai"):
        # OpenAI 兼容 base .../v1beta/openai → 原生 base .../v1beta
        base = base[: -len("/openai")]
    if not base:
        base = "https://generativelanguage.googleapis.com/v1beta"
    params = {"key": api_key, "pageSize": 1000}
    seen_pages = set()
    rows = []
    # 兼容网关可能限制单页大小。重复页标记不能造成永久加载。
    for _ in range(20):
        try:
            resp = requests.get(f"{base}/models", params=params.copy(), timeout=10)
            if resp.status_code != 200:
                break
            data = resp.json()
        except (requests.RequestException, ValueError):
            break
        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            break
        rows.extend(data["models"])
        token = data.get("nextPageToken")
        if not isinstance(token, str) or not token or token in seen_pages:
            break
        seen_pages.add(token)
        params["pageToken"] = token
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name", "") or "")
        if name.startswith("models/"):
            name = name[len("models/") :]
        if not name:
            continue
        methods = row.get("supportedGenerationMethods")
        if isinstance(methods, list) and methods and not any(
            m in ("generateContent", "streamGenerateContent") for m in methods
        ):
            continue  # 过滤 embedding / 计数等非对话模型
        out.append(name)
    return list(dict.fromkeys(out))


def register(registry):
    """注册 Google Gemini 服务商定义"""
    registry.register(
        ProviderDef(
            name="Google Gemini",
            icon="gemini-ai",
            api_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            auth_type="bearer",
            default_model="gemini-2.0-flash",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://aistudio.google.com/app/apikey",
            models=[
                "gemini-2.5-pro-preview-06-05",
                "gemini-2.0-flash",
                "gemini-1.5-pro",
                "gemini-1.5-flash",
                "gemini-1.5-flash-8b",
            ],
            models_dev_id="google",
            family="gemini",
            capabilities={
                "token_ratio": 1.00,  # 本地 token 估算校正系数（除数）；cl100k_base 基线经 OpenCode 验证已准确，统一 1.0；见 token_estimator._MODEL_TOKEN_RATIOS
                "context_limit": 1000000,
                "max_output_tokens": 8192,
                "absolute_limit": 65536,
                "supports_vision": True,
                "supports_thinking": True,
                # 端点只认 reasoning_effort（内部映射到 thinking_level / thinking_budget）。
                # 顶层 thinking_budget 会被 protobuf 直接拒：Unknown name "thinking_budget"
                # （2026-11-19 实测）；预算只能放进 google.thinking_config。
                "thinking_param": "reasoning_effort",
                # 服务商级请求参数黑名单（transport 通用读取 capabilities.unsupported_params）：
                # Gemini 原生 generateContent 无 frequency/presence penalty 概念，OpenAI
                # 兼容层会把未知字段透传给 protobuf 解析，整请求 400 Unknown name
                "unsupported_params": ["frequency_penalty", "presence_penalty"],
                "models_hook": _fetch_models,
            },
        )
    )
