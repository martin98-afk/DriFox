# -*- coding: utf-8 -*-
"""
服务商插件 — Anthropic (OAuth)

Claude Pro/Max 订阅登录（PKCE + 本地回调），与 API Key 版「Anthropic」并存。
API Key 字段存长效 refresh_token，聊天请求自动换取短效 access_token。

协议参考 codefox 的 @earendil-works/pi-ai anthropic OAuth 实现：
- authorize  https://claude.ai/oauth/authorize
- token      https://platform.claude.com/v1/oauth/token（JSON）
- 回调         http://localhost:53692/callback（占用时回退随机端口）
- OAuth 请求头  Authorization: Bearer + anthropic-beta
               claude-code-20250219,oauth-2025-04-20 + claude-cli User-Agent
  （Anthropic 对 OAuth 请求校验 UA/beta，缺 beta 或浏览器 UA 会被拒/429）

独立 family：动态 Authorization / x-api-key 只作用于本配置，不串到 API Key 版。
"""

import threading
import time
import urllib.parse
from pathlib import Path

from app.plugins.registries.provider_registry import ProviderDef

CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
AUTHORIZE_URL = "https://claude.ai/oauth/authorize"
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CALLBACK_PORT = 53692
CALLBACK_PATH = "/callback"
SCOPES = (
    "org:create_api_key user:profile user:inference "
    "user:sessions:claude_code user:mcp_servers user:file_upload"
)
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_BETA = "claude-code-20250219,oauth-2025-04-20"
CLAUDE_CLI_UA = "claude-cli/2.1.251"

_CACHE_NAME = "anthropic"
_REFRESH_SKEW_SEC = 5 * 60
_REFRESH_LOCK = threading.Lock()
_SHARED = None


def _shared():
    """按路径显式 compile 加载共用 OAuth 工具模块（规避 .pyc mtime 缓存）。"""
    global _SHARED
    if _SHARED is None:
        import importlib.util

        path = Path(__file__).with_name("_oauth_client.py")
        spec = importlib.util.spec_from_file_location("_drifox_oauth_client_anthropic", path)
        mod = importlib.util.module_from_spec(spec)
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), mod.__dict__)
        _SHARED = mod
    return _SHARED


# ── 凭据缓存与刷新 ─────────────────────────────────────────────


def _fresh(llm_config):
    api_key = str((llm_config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return ""
    entry = _shared().cache_get(_CACHE_NAME, api_key)
    access = str(entry.get("access_token") or "")
    if access and float(entry.get("expires_at") or 0) > time.time() + _REFRESH_SKEW_SEC:
        return access
    return ""


def _do_refresh(api_key):
    oa = _shared()
    entry = oa.cache_get(_CACHE_NAME, api_key)
    refresh = str(entry.get("refresh_token") or api_key)
    status, data = oa.request_json(
        TOKEN_URL,
        json_body={"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": refresh},
        headers={"User-Agent": CLAUDE_CLI_UA},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        err = data.get("error") if isinstance(data, dict) else "HTTP %s" % status
        raise RuntimeError(f"Anthropic 令牌刷新失败：{err or status}，请重新登录")
    access = str(data["access_token"])
    oa.cache_put(
        _CACHE_NAME,
        api_key,
        access_token=access,
        refresh_token=str(data.get("refresh_token") or refresh),
        expires_at=time.time() + float(data.get("expires_in") or 3600) - _REFRESH_SKEW_SEC,
    )
    return access


def _get_access(llm_config):
    access = _fresh(llm_config)
    if access:
        return access
    api_key = str((llm_config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return ""
    with _REFRESH_LOCK:
        access = _fresh(llm_config)
        if access:
            return access
        return _do_refresh(api_key)


def _authorization(llm_config):
    """动态 Authorization：按 refresh_token 取短效 access_token。不得抛异常。"""
    try:
        access = _get_access(llm_config)
    except Exception as e:
        from loguru import logger

        logger.warning(f"[Anthropic OAuth] 获取访问令牌失败：{e}")
        return ""
    return f"Bearer {access}" if access else ""


def _x_api_key(llm_config):
    """覆盖 anthropic transport 默认的 x-api-key（那是 refresh_token）。

    OAuth token 走 Authorization: Bearer；若 x-api-key 仍是长效续期令牌会被
    Anthropic 当无效 API key 拒绝，故一并换成 access_token。
    """
    try:
        return _get_access(llm_config) or None
    except Exception:
        return None


def _force_refresh(llm_config):
    """401 自愈：忽略本地过期时间强制换新 access_token。"""
    from loguru import logger

    api_key = str((llm_config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return False
    with _REFRESH_LOCK:
        entry = _shared().cache_get(_CACHE_NAME, api_key)
        if time.time() - float(entry.get("issued_at") or 0) < 10:
            return bool(entry.get("access_token"))
        try:
            _do_refresh(api_key)
            return True
        except Exception as e:
            logger.warning(f"[Anthropic OAuth] 401 后强制刷新失败：{e}")
            return False


_EXTRA_HEADERS = {
    "Authorization": _authorization,
    "x-api-key": _x_api_key,
    "anthropic-beta": ANTHROPIC_BETA,
    "x-app": "cli",
    "user-agent": CLAUDE_CLI_UA,
}


def _fetch_usage(config):
    """套餐用量钩子：GET /api/oauth/usage（five_hour → rolling，seven_day → weekly）。"""
    oa = _usage()
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    try:
        access = _get_access({"API_KEY": api_key})
    except Exception:
        return None
    if not access:
        return None
    return oa.fetch_anthropic_oauth_usage(access)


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


# ── 登录与模型列表 ─────────────────────────────────────────────


def _post_token(oa, body):
    """POST token 端点：429 按 Retry-After 重试两次（对齐 pi-ai 的重试规则）。"""
    for attempt in range(3):
        status, data = oa.request_json(
            TOKEN_URL, json_body=body, headers={"User-Agent": CLAUDE_CLI_UA}, allow_error=True
        )
        if status == 200 and isinstance(data, dict):
            return data
        if status == 429 and attempt < 2:
            oa.interruptible_sleep(1.0 * (2**attempt))
            continue
        err = data.get("error") if isinstance(data, dict) else None
        raise RuntimeError(f"Anthropic 令牌请求失败（HTTP {status}）：{err or '未知错误'}")
    raise RuntimeError("Anthropic 令牌请求失败：重试耗尽")


def _start_callback_server(oa):
    try:
        return oa.CallbackServer(path_prefix=CALLBACK_PATH, port=CALLBACK_PORT)
    except OSError:
        return oa.CallbackServer(path_prefix=CALLBACK_PATH, port=0)


def _do_login(oa, cancel_event):
    verifier, challenge = oa.pkce_pair()
    server = _start_callback_server(oa)
    redirect_uri = server.redirect_uri
    try:
        query = urllib.parse.urlencode(
            {
                "code": "true",
                "client_id": CLIENT_ID,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": SCOPES,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": verifier,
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
    state = str(result.get("state") or verifier)
    if state != verifier:
        raise RuntimeError("OAuth state 不匹配，请重新登录")
    data = _post_token(
        oa,
        {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": code,
            "state": state,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    access = str(data.get("access_token") or "")
    refresh = str(data.get("refresh_token") or "")
    if not access or not refresh:
        raise RuntimeError("Anthropic 令牌响应缺少字段")
    api_key = refresh
    oa.cache_put(
        _CACHE_NAME,
        api_key,
        access_token=access,
        refresh_token=refresh,
        expires_at=time.time() + float(data.get("expires_in") or 3600) - _REFRESH_SKEW_SEC,
    )
    return api_key


def _login(cancel_event=None):
    """登录钩子：PKCE + 本地回调 → 回填长效 refresh_token 到 API Key 输入框。"""
    oa = _shared()
    try:
        api_key = _do_login(oa, cancel_event)
    except oa.OAuthCancelled:
        raise RuntimeError("登录已中止") from None
    return {
        "api_key": api_key,
        "info": "登录成功（Claude 订阅）：API Key 为长效续期令牌，聊天自动换取访问令牌，请保存",
    }


def _fetch_models(config):
    """模型列表钩子：GET /v1/models（OAuth 头，对齐 codefox vendor-live-models）。"""
    oa = _shared()
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    access = _get_access({"API_KEY": api_key})
    if not access:
        raise RuntimeError("尚未登录或令牌已失效：请先点击「登录」")
    status, data = oa.request_json(
        "https://api.anthropic.com/v1/models?limit=1000",
        method="GET",
        headers={
            "Authorization": f"Bearer {access}",
            "anthropic-version": ANTHROPIC_VERSION,
            "anthropic-beta": ANTHROPIC_BETA,
            "x-app": "cli",
            "user-agent": CLAUDE_CLI_UA,
        },
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"获取模型列表失败（HTTP {status}）")
    return [str(m["id"]) for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]


def register(registry):
    """注册 Anthropic (OAuth) 服务商定义"""
    registry.register(
        ProviderDef(
            name="Anthropic (OAuth)",
            icon="anthropic",
            api_url="https://api.anthropic.com",
            auth_type="anthropic",
            default_model="claude-sonnet-5-5",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://claude.ai/",
            models=[
                "claude-sonnet-5-5",
                "claude-opus-5-5",
                "claude-haiku-5-5",
                "claude-fable-5-2",
                "claude-fable-5-1",
                "claude-opus-5",
            ],
            models_dev_id="anthropic",
            family="anthropic_oauth",
            capabilities={
                "token_ratio": 1.00,
                "context_limit": 200000,
                "max_output_tokens": 8192,
                "absolute_limit": 65536,
                "supports_vision": True,
                "supports_thinking": True,
                "extra_headers": _EXTRA_HEADERS,
                "login_hook": _login,
                "models_hook": _fetch_models,
                "auth_error_hook": _force_refresh,
                "login_hint": "已打开浏览器完成 Claude 登录：授权后自动回填（可点「中止」退出）",
            },
            coding_plan_fetcher=_fetch_usage,
        )
    )
