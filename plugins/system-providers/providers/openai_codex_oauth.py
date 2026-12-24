# -*- coding: utf-8 -*-
"""
服务商插件 — OpenAI Codex (OAuth)

ChatGPT Plus/Pro 订阅登录（设备码流），走 ChatGPT backend 的 Responses API：
- 设备码      POST https://auth.openai.com/api/accounts/deviceauth/usercode（JSON）
- 轮询        POST https://auth.openai.com/api/accounts/deviceauth/token（JSON）
- 换 token    POST https://auth.openai.com/oauth/token（form，grant_type=authorization_code）
- 刷新        POST https://auth.openai.com/oauth/token（form，grant_type=refresh_token）
- 推理        https://chatgpt.com/backend-api/codex/responses
              （Responses 协议由同目录 model adapter codex_oauth_family 强制接管）
- 必需头      Authorization: Bearer <access>、chatgpt-account-id（access JWT 里的
              chatgpt_account_id）、OpenAI-Beta: responses=experimental、originator

API Key 字段存长效 refresh_token，聊天请求自动换取短效 access_token。
协议参考 codefox 的 @earendil-works/pi-ai openai-codex OAuth 实现。

独立 family：动态 Authorization / chatgpt-account-id 只作用于本配置。
"""

import threading
import time
from pathlib import Path

from app.plugins.registries.provider_registry import ProviderDef

CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
AUTH_BASE = "https://auth.openai.com"
DEVICE_USER_CODE_URL = f"{AUTH_BASE}/api/accounts/deviceauth/usercode"
DEVICE_TOKEN_URL = f"{AUTH_BASE}/api/accounts/deviceauth/token"
DEVICE_VERIFICATION_URI = f"{AUTH_BASE}/codex/device"
DEVICE_REDIRECT_URI = f"{AUTH_BASE}/deviceauth/callback"
TOKEN_URL = f"{AUTH_BASE}/oauth/token"
CODEX_BASE_URL = "https://chatgpt.com/backend-api/codex"
MODELS_URL = f"{CODEX_BASE_URL}/models"
CLIENT_VERSION = "0.177.1"
JWT_CLAIM_PATH = "https://api.openai.com/auth"
SLOW_DOWN_PENALTY_SEC = 5

_CACHE_NAME = "openai_codex"
_REFRESH_SKEW_SEC = 5 * 60
_REFRESH_LOCK = threading.Lock()
_SHARED = None


def _shared():
    """按路径显式 compile 加载共用 OAuth 工具模块（规避 .pyc mtime 缓存）。"""
    global _SHARED
    if _SHARED is None:
        import importlib.util

        path = Path(__file__).with_name("_oauth_client.py")
        spec = importlib.util.spec_from_file_location("_drifox_oauth_client_codex", path)
        mod = importlib.util.module_from_spec(spec)
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), mod.__dict__)
        _SHARED = mod
    return _SHARED


def _account_id_from_token(oa, access):
    payload = oa.jwt_payload(access)
    auth = payload.get(JWT_CLAIM_PATH) if isinstance(payload, dict) else None
    account_id = auth.get("chatgpt_account_id") if isinstance(auth, dict) else None
    return str(account_id or "")


# ── 凭据缓存与刷新 ─────────────────────────────────────────────


def _fresh_entry(llm_config):
    """返回未临期的缓存条目 dict；过期/未登录返回 {}。"""
    api_key = str((llm_config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return {}
    entry = _shared().cache_get(_CACHE_NAME, api_key)
    access = str(entry.get("access_token") or "")
    if access and float(entry.get("expires_at") or 0) > time.time() + _REFRESH_SKEW_SEC:
        return entry
    return {}


def _do_refresh(api_key):
    oa = _shared()
    entry = oa.cache_get(_CACHE_NAME, api_key)
    refresh = str(entry.get("refresh_token") or api_key)
    status, data = oa.request_json(
        TOKEN_URL,
        form_body={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": CLIENT_ID},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        raise RuntimeError(f"OpenAI Codex 令牌刷新失败：HTTP {status}，请重新登录")
    access = str(data["access_token"])
    account_id = _account_id_from_token(oa, access) or str(entry.get("account_id") or "")
    new_entry = oa.cache_put(
        _CACHE_NAME,
        api_key,
        access_token=access,
        refresh_token=str(data.get("refresh_token") or refresh),
        expires_at=time.time() + float(data.get("expires_in") or 3600) - _REFRESH_SKEW_SEC,
        account_id=account_id,
        issued_at=time.time(),
    )
    return new_entry


def _get_entry(llm_config):
    entry = _fresh_entry(llm_config)
    if entry:
        return entry
    api_key = str((llm_config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return {}
    with _REFRESH_LOCK:
        entry = _fresh_entry(llm_config)
        if entry:
            return entry
        return _do_refresh(api_key)


def _authorization(llm_config):
    """动态 Authorization：按 refresh_token 取短效 access_token。不得抛异常。"""
    try:
        entry = _get_entry(llm_config)
    except Exception as e:
        from loguru import logger

        logger.warning(f"[OpenAI Codex OAuth] 获取访问令牌失败：{e}")
        return ""
    access = str(entry.get("access_token") or "")
    return f"Bearer {access}" if access else ""


def _account_id_header(llm_config):
    """动态 chatgpt-account-id：来自缓存（登录/刷新时从 access JWT 解析）。"""
    try:
        entry = _get_entry(llm_config)
    except Exception:
        return None
    return str(entry.get("account_id") or "") or None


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
            logger.warning(f"[OpenAI Codex OAuth] 401 后强制刷新失败：{e}")
            return False


_EXTRA_HEADERS = {
    "Authorization": _authorization,
    "chatgpt-account-id": _account_id_header,
    "OpenAI-Beta": "responses=experimental",
    "originator": "pi",
}


# ── 登录与模型列表 ─────────────────────────────────────────────


def _as_int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _request_device(oa):
    status, data = oa.request_json(DEVICE_USER_CODE_URL, json_body={"client_id": CLIENT_ID}, allow_error=True)
    if status == 404:
        raise RuntimeError("OpenAI Codex 设备码登录未在该服务启用")
    if status != 200 or not isinstance(data, dict) or not data.get("device_auth_id"):
        raise RuntimeError(f"OpenAI Codex 设备授权请求失败（HTTP {status}）")
    return data


def _poll_device_token(oa, device, cancel_event):
    interval = max(1.0, float(_as_int(device.get("interval"), 5)))
    deadline = time.time() + 15 * 60
    oa.interruptible_sleep(interval, cancel_event)
    while time.time() < deadline:
        status, data = oa.request_json(
            DEVICE_TOKEN_URL,
            json_body={"device_auth_id": device["device_auth_id"], "user_code": device["user_code"]},
            allow_error=True,
        )
        if status == 200 and isinstance(data, dict):
            if data.get("authorization_code") and data.get("code_verifier"):
                return data
            raise RuntimeError("OpenAI Codex 设备令牌响应缺少字段")
        if status in (403, 404):
            oa.interruptible_sleep(interval, cancel_event)
            continue
        error = ""
        if isinstance(data, dict):
            raw_error = data.get("error")
            error = str(
                raw_error.get("code") if isinstance(raw_error, dict) else (raw_error or "")
            )
        if error == "deviceauth_authorization_pending":
            oa.interruptible_sleep(interval, cancel_event)
            continue
        if error == "slow_down":
            interval += SLOW_DOWN_PENALTY_SEC
            oa.interruptible_sleep(interval, cancel_event)
            continue
        raise RuntimeError(f"OpenAI Codex 设备授权失败（HTTP {status}）：{error or '未知错误'}")
    raise RuntimeError("登录超时：设备码已过期，请重新登录")


def _do_login(oa, cancel_event):
    device = _request_device(oa)
    user_code = str(device.get("user_code") or "")
    oa.open_browser(DEVICE_VERIFICATION_URI)
    oa.copy_to_clipboard(user_code)
    polled = _poll_device_token(oa, device, cancel_event)
    status, data = oa.request_json(
        TOKEN_URL,
        form_body={
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": polled["authorization_code"],
            "code_verifier": polled["code_verifier"],
            "redirect_uri": DEVICE_REDIRECT_URI,
        },
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        raise RuntimeError(f"OpenAI Codex 换取令牌失败（HTTP {status}）")
    access = str(data.get("access_token") or "")
    refresh = str(data.get("refresh_token") or "")
    if not access or not refresh:
        raise RuntimeError("OpenAI Codex 令牌响应缺少字段")
    account_id = _account_id_from_token(oa, access)
    api_key = refresh
    oa.cache_put(
        _CACHE_NAME,
        api_key,
        access_token=access,
        refresh_token=refresh,
        expires_at=time.time() + float(data.get("expires_in") or 3600) - _REFRESH_SKEW_SEC,
        account_id=account_id,
        issued_at=time.time(),
    )
    return api_key


def _login(cancel_event=None):
    """登录钩子：设备码授权 → 回填长效 refresh_token 到 API Key 输入框。"""
    oa = _shared()
    try:
        api_key = _do_login(oa, cancel_event)
    except oa.OAuthCancelled:
        raise RuntimeError("登录已中止") from None
    return {
        "api_key": api_key,
        "info": "登录成功（ChatGPT 订阅）：API Key 为长效续期令牌，user_code 已复制到剪贴板，请保存",
    }


def _fetch_models(config):
    """模型列表钩子：GET /backend-api/codex/models?client_version=...（Bearer + account-id）。"""
    oa = _shared()
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    try:
        entry = _get_entry({"API_KEY": api_key})
    except Exception as e:
        raise RuntimeError(f"获取访问令牌失败：{e}") from None
    access = str(entry.get("access_token") or "")
    account_id = str(entry.get("account_id") or "")
    if not access or not account_id:
        raise RuntimeError("尚未登录或令牌已失效：请先点击「登录」")
    status, data = oa.request_json(
        f"{MODELS_URL}?client_version={CLIENT_VERSION}",
        method="GET",
        headers={
            "Authorization": f"Bearer {access}",
            "chatgpt-account-id": account_id,
            "originator": "pi",
        },
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"获取模型列表失败（HTTP {status}）")
    out = []
    for item in data.get("models") or []:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or item.get("id") or "")
        if not slug or str(item.get("visibility") or "").lower() in ("hide", "hidden"):
            continue
        out.append(slug)
    return out


def _fetch_usage(config):
    """套餐用量钩子：GET /backend-api/wham/usage（primary → rolling，secondary → weekly）。"""
    oa = _usage()
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    try:
        entry = _get_entry({"API_KEY": api_key})
    except Exception:
        return None
    access = str(entry.get("access_token") or "")
    account_id = str(entry.get("account_id") or "")
    if not access:
        return None
    return oa.fetch_codex_wham_usage(access, account_id)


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
    """注册 OpenAI Codex (OAuth) 服务商定义"""
    registry.register(
        ProviderDef(
            name="OpenAI Codex (OAuth)",
            icon="openai-codex",
            api_url=CODEX_BASE_URL,
            auth_type="bearer",
            default_model="gpt-6.1-sol",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://chatgpt.com/",
            # 兜底池（未拉取模型列表时）：对齐 ChatGPT 订阅 /models 当前在售型号，
            # 旧 gpt-5.3-codex / gpt-5.2 已被 ChatGPT 订阅通道下线（400 model_not_found）。
            models=[
                "gpt-6.1-sol",
                "gpt-6.1-terra",
                "gpt-6.2-sol",
                "gpt-6.3-astra",
                "gpt-6-sol",
                "gpt-6-luna",
                "gpt-5.6-luna",
            ],
            models_dev_id="openai",
            family="openai_codex_oauth",
            capabilities={
                "token_ratio": 1.00,
                "context_limit": 200000,
                "max_output_tokens": 8192,
                "absolute_limit": 65536,
                "supports_vision": True,
                "supports_thinking": True,
                "session_header": "session-id",
                "extra_headers": _EXTRA_HEADERS,
                "login_hook": _login,
                "models_hook": _fetch_models,
                "auth_error_hook": _force_refresh,
                "login_hint": "已打开浏览器并复制 user_code 到剪贴板：粘贴后自动回填（可点「中止」退出）",
            },
            coding_plan_fetcher=_fetch_usage,
        )
    )
