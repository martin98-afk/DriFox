# -*- coding: utf-8 -*-
"""
服务商插件 — OpenRouter (OAuth)

OpenRouter OAuth 授权（PKCE + 本地回调）换到一把永久的用户 API Key，
与 API Key 版「OpenRouter」并存。换到的 key 直接作为 API_KEY 保存，
聊天请求与 API Key 版同形（Bearer），无需刷新流程。

协议参考 codefox 的 @earendil-works/pi-ai openrouter OAuth 实现：
- authorize  https://openrouter.ai/auth?callback_url=...&code_challenge=...
- 换 key      POST https://openrouter.ai/api/v1/auth/keys {code, code_verifier}
- 回调         http://127.0.0.1:<随机端口>/oauth/callback/<uuid>

独立 family：避免切模型 / 取能力时与 API Key 版互串。
"""

import urllib.parse
import uuid
from pathlib import Path

from app.plugins.registries.provider_registry import ProviderDef

AUTHORIZE_URL = "https://openrouter.ai/auth"
TOKEN_URL = "https://openrouter.ai/api/v1/auth/keys"
MODELS_URL = "https://openrouter.ai/api/v1/models"

_SHARED = None


def _shared():
    """按路径显式 compile 加载共用 OAuth 工具模块（规避 .pyc mtime 缓存）。"""
    global _SHARED
    if _SHARED is None:
        import importlib.util

        path = Path(__file__).with_name("_oauth_client.py")
        spec = importlib.util.spec_from_file_location("_drifox_oauth_client_openrouter", path)
        mod = importlib.util.module_from_spec(spec)
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), mod.__dict__)
        _SHARED = mod
    return _SHARED


def _do_login(oa, cancel_event):
    verifier, challenge = oa.pkce_pair()
    path = f"/oauth/callback/{uuid.uuid4().hex}"
    server = oa.CallbackServer(path_prefix=path, port=0)
    try:
        query = urllib.parse.urlencode(
            {
                "callback_url": server.redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        oa.open_browser(f"{AUTHORIZE_URL}?{query}")
        result = server.wait(280, cancel_event)
    finally:
        server.close()
    if result.get("error"):
        raise RuntimeError(f"授权失败：{result.get('error')} {result.get('error_description') or ''}".strip())
    code = str(result.get("code") or "")
    if not code:
        raise RuntimeError("未收到授权码")
    status, data = oa.request_json(
        TOKEN_URL,
        json_body={"code": code, "code_verifier": verifier, "code_challenge_method": "S256"},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("key"):
        detail = ""
        if isinstance(data, dict):
            detail = str(data.get("error_description") or data.get("message") or data.get("error") or "")
        raise RuntimeError(f"OpenRouter 换取 API Key 失败（HTTP {status}）{detail}")
    return str(data["key"])


def _login(cancel_event=None):
    """登录钩子：PKCE + 本地回调 → 换取永久 API Key 回填。"""
    oa = _shared()
    try:
        key = _do_login(oa, cancel_event)
    except oa.OAuthCancelled:
        raise RuntimeError("登录已中止") from None
    return {"api_key": key, "info": "登录成功（OpenRouter）：已获取永久 API Key，请保存"}


def _fetch_models(config):
    """模型列表钩子：GET /api/v1/models（只保留文本输出模型）。"""
    oa = _shared()
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    status, data = oa.request_json(MODELS_URL, method="GET", headers=headers, allow_error=True)
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"获取模型列表失败（HTTP {status}）")
    out = []
    for entry in data.get("data") or []:
        if not isinstance(entry, dict):
            continue
        mid = str(entry.get("id") or "")
        modality = str((entry.get("architecture") or {}).get("modality") or "").lower()
        if not mid or (modality and not modality.endswith("->text")):
            continue
        out.append(mid)
    return out


_USAGE_MOD = None


def _usage():
    """按路径显式 compile 加载共用用量解析模块（规避 .pyc mtime 缓存）。"""
    global _USAGE_MOD
    if _USAGE_MOD is None:
        import importlib.util

        path = Path(__file__).with_name("_usage_fetchers.py")
        spec = importlib.util.spec_from_file_location("_drifox_usage_fetchers", path)
        mod = importlib.util.module_from_spec(spec)
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), mod.__dict__)
        _USAGE_MOD = mod
    return _USAGE_MOD


def register(registry):
    """注册 OpenRouter (OAuth) 服务商定义"""
    registry.register(
        ProviderDef(
            name="OpenRouter (OAuth)",
            icon="openrouter",
            api_url="https://openrouter.ai/api/v1",
            auth_type="bearer",
            default_model="prime-intellect/intellect-4:free",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://openrouter.ai/keys",
            models=[
                "prime-intellect/intellect-4:free",
                "prime-intellect/intellect-4",
                "~google/gemini-helium-latest",
                "meta/muse-glimmer-1.5",
                "google/gemini-helium",
                "nex-agi/nex-ic",
            ],
            models_dev_id="openrouter",
            family="openrouter_oauth",
            capabilities={
                "token_ratio": 1.00,
                "context_limit": 200000,
                "max_output_tokens": 8192,
                "absolute_limit": 65536,
                "supports_vision": True,
                "supports_thinking": True,
                "login_hook": _login,
                "models_hook": _fetch_models,
                "login_hint": "已打开浏览器完成 OpenRouter 授权：完成后自动回填（可点「中止」退出）",
            },
            balance_fetcher=lambda config: _usage().fetch_openrouter_credits(config),
        )
    )
