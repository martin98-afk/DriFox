"""服务商模型发现和按能力过滤。"""

from urllib.parse import urlsplit

import requests
from loguru import logger


def is_text_chat_model(model_id: str) -> bool:
    """判断模型是否为文本聊天模型，过滤掉图片、音频、词嵌入等非文本模型"""
    if not model_id:
        return False
    model_lower = model_id.lower()
    non_text_keywords = [
        # 图片生成/视觉模型
        "dall-e",
        "dalle",
        "stable-diffusion",
        "sd-",
        "imagen",
        "flux",
        "image",
        "diffusion",
        "kandinsky",
        "midjourney",
        "wan",
        "vision",
        "vl",
        "llava",
        "seance",
        "cogview",
        "cogvideo",
        "pixart",
        "visual",
        # 音频模型
        "whisper",
        "tts",
        "speech",
        "audio",
        "piper",
        "voice",
        # 词嵌入模型
        "embedding",
        "embed",
        "text-embedding",
        "bge",
        # 其他非聊天模型
        "moderation",
        "rerank",
        "search",
        "retrieval",
    ]
    for keyword in non_text_keywords:
        if keyword in model_lower:
            return False
    return True


def filter_fetched_models(all_models: list, capability_type: str = "chat") -> tuple:
    """(保留, 被过滤)。chat 走既有文本模型关键词规则；其它能力全量放行。"""
    all_models = [m for m in (all_models or []) if m]
    if str(capability_type or "chat") != "chat":
        return all_models, []
    kept, removed = [], []
    for m in all_models:
        (kept if is_text_chat_model(m) else removed).append(m)
    return kept, removed


def fetch_provider_models(
    api_url: str, api_key: str, provider_name: str, auth_type: str = "bearer", capability_type: str = "chat"
) -> tuple:
    """Fetch model list from provider API.

    Returns ``(text_chat_models, filtered_out_models, status)``：

    - ``text_chat_models``：通过关键词规则的对话模型
    - ``filtered_out_models``：被关键词规则过滤掉的非对话模型（UI 展示、可点回）
    - ``status``：``"ok"`` 成功且有模型 / ``"empty"`` 成功但无模型 /
      ``"auth_failed"`` 401/403 / ``"unreachable"`` 网络异常或超时

    status 供定时刷新服务判定「健康检查」结果（三元组向后兼容：旧调用方按
    二元组解包会忽略第三项）。
    """
    base = api_url.rstrip("/")
    auth = str(auth_type or "").lower()
    headers: dict = {}
    params = None
    if auth == "bearer":
        headers["Authorization"] = f"Bearer {api_key}"
    elif auth == "anthropic":
        # Anthropic 风格模型列表（codefox anthropic_models）：x-api-key + 版本头。
        # 缺头时官方 /v1/models 必 401；limit 默认只有 20 条，显式放大。
        headers["x-api-key"] = api_key
        headers["Authorization"] = f"Bearer {api_key}"
        headers["anthropic-version"] = "2023-06-01"
        params = {"limit": 1000}

    urls_to_try = []
    if provider_name == "DeepSeek":
        urls_to_try = [f"{base}/models"]
    elif auth == "anthropic" and not base.endswith("/v1"):
        # Anthropic 端点惯例 base 不含 /v1，模型列表路径需要补 /v1
        urls_to_try = [f"{base}/v1/models", f"{base}/models"]
    else:
        urls_to_try = [
            f"{base}/models",
            f"{base}/v1/models",
        ]

    # 某些系统代理未排除回环地址。本机模型发现和对话保持一致，不改进程的代理环境。
    try:
        host = urlsplit(base).hostname
    except ValueError:
        return [], [], "unreachable"
    options = {"proxies": {"no_proxy": host}} if host in {"localhost", "127.0.0.1", "::1"} else {}
    last_error = ""
    last_status = "unreachable"
    for url in urls_to_try:
        try:
            response = requests.get(url, headers=headers, timeout=10, params=params, **options)

            if response.status_code == 200:
                data = response.json()

                if isinstance(data, dict):
                    if "data" in data:
                        all_models = [
                            m.get("id") or m.get("name", "") or m.get("model", "")
                            for m in data["data"]
                            if isinstance(m, dict)
                        ]
                    elif "models" in data:
                        all_models = [
                            m.get("id") or m.get("name", "") or m.get("model", "")
                            for m in data["models"]
                            if isinstance(m, dict)
                        ]
                    else:
                        all_models = []
                elif isinstance(data, list):
                    all_models = data
                else:
                    all_models = []

                filtered, removed = filter_fetched_models(all_models, capability_type)
                return filtered, removed, ("ok" if (filtered or removed) else "empty")

            last_error = f"HTTP {response.status_code}"
            last_status = "auth_failed" if response.status_code in (401, 403) else "unreachable"
        except Exception as e:
            last_error = str(e)

    logger.warning(f"[ProviderModels] All attempts failed. Last error: {last_error}")
    return [], [], last_status
