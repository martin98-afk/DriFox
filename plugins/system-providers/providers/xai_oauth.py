# -*- coding: utf-8 -*-
"""
服务商插件 — xAI (OAuth)

xAI SuperGrok / X Premium 订阅登录（RFC 8628 设备码流），与 API Key 版
「xAI」并存。API Key 字段存长效 refresh_token，聊天请求自动换取短效
access_token。

协议参考 codefox 的 @earendil-works/pi-ai xai OAuth 实现：
- device code  POST https://auth.x.ai/oauth2/device/code（form）
- token        POST https://auth.x.ai/oauth2/token（form：device_code / refresh_token）
- 验证页         https://accounts.x.ai/...（device 响应给出的 verification_uri_complete）
- 刷新          同 token 端点，grant_type=refresh_token

独立 family：动态 Authorization 只作用于本配置，不串到 API Key 版。
"""

import threading
import time
from pathlib import Path

from app.plugins.registries.provider_registry import ProviderDef

CLIENT_ID = "b1a00492-073a-47ea-816f-4c329264a828"
SCOPE = "openid profile email offline_access grok-cli:access api:access"
DEVICE_CODE_URL = "https://auth.x.ai/oauth2/device/code"
TOKEN_URL = "https://auth.x.ai/oauth2/token"
MODELS_URL = "https://api.x.ai/v1/models"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
SLOW_DOWN_PENALTY_SEC = 5

_CACHE_NAME = "xai"
_REFRESH_SKEW_SEC = 5 * 60
_REFRESH_LOCK = threading.Lock()
_SHARED = None


def _shared():
    """按路径显式 compile 加载共用 OAuth 工具模块（规避 .pyc mtime 缓存）。"""
    global _SHARED
    if _SHARED is None:
        import importlib.util

        path = Path(__file__).with_name("_oauth_client.py")
        spec = importlib.util.spec_from_file_location("_drifox_oauth_client_xai", path)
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
        form_body={"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": refresh},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        raise RuntimeError(f"xAI 令牌刷新失败：HTTP {status}，请重新登录")
    access = str(data["access_token"])
    oa.cache_put(
        _CACHE_NAME,
        api_key,
        access_token=access,
        refresh_token=str(data.get("refresh_token") or refresh),
        expires_at=time.time() + float(data.get("expires_in") or 3600) - _REFRESH_SKEW_SEC,
        issued_at=time.time(),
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

        logger.warning(f"[xAI OAuth] 获取访问令牌失败：{e}")
        return ""
    return f"Bearer {access}" if access else ""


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
            logger.warning(f"[xAI OAuth] 401 后强制刷新失败：{e}")
            return False


_EXTRA_HEADERS = {"Authorization": _authorization}


# ── 登录与模型列表 ─────────────────────────────────────────────


def _request_device(oa):
    status, data = oa.request_json(
        DEVICE_CODE_URL,
        form_body={"client_id": CLIENT_ID, "scope": SCOPE, "referrer": "pi"},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("device_code"):
        raise RuntimeError(f"xAI 设备授权请求失败（HTTP {status}）")
    return data


def _poll_token(oa, device, cancel_event):
    interval = float(device.get("interval") or 5)
    deadline = time.time() + float(device.get("expires_in") or 900)
    # 先等一个间隔（RFC 8628 要求设备码生效后开始轮询）
    oa.interruptible_sleep(interval, cancel_event)
    while time.time() < deadline:
        status, data = oa.request_json(
            TOKEN_URL,
            form_body={"grant_type": DEVICE_GRANT, "client_id": CLIENT_ID, "device_code": device["device_code"]},
            allow_error=True,
        )
        if status == 200 and isinstance(data, dict) and data.get("access_token"):
            return data
        error = str(data.get("error") if isinstance(data, dict) else "")
        if error == "authorization_pending":
            oa.interruptible_sleep(interval, cancel_event)
            continue
        if error == "slow_down":
            interval += SLOW_DOWN_PENALTY_SEC
            oa.interruptible_sleep(interval, cancel_event)
            continue
        if error in ("access_denied", "authorization_denied"):
            raise RuntimeError("xAI 授权被拒绝")
        if error == "expired_token":
            raise RuntimeError("xAI 设备码已过期，请重新登录")
        raise RuntimeError(f"xAI 设备令牌轮询失败：{error or 'HTTP %s' % status}")
    raise RuntimeError("登录超时：设备码已过期，请重新登录")


def _do_login(oa, cancel_event):
    device = _request_device(oa)
    user_code = str(device.get("user_code") or "")
    verify_url = str(device.get("verification_uri_complete") or device.get("verification_uri") or "")
    if not verify_url.startswith("https://"):
        raise RuntimeError("xAI 设备授权返回了不可信的 verification_uri")
    oa.open_browser(verify_url)
    oa.copy_to_clipboard(user_code)
    data = _poll_token(oa, device, cancel_event)
    access = str(data.get("access_token") or "")
    refresh = str(data.get("refresh_token") or "")
    if not access or not refresh:
        raise RuntimeError("xAI 令牌响应缺少字段")
    api_key = refresh
    oa.cache_put(
        _CACHE_NAME,
        api_key,
        access_token=access,
        refresh_token=refresh,
        expires_at=time.time() + float(data.get("expires_in") or 3600) - _REFRESH_SKEW_SEC,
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
        "info": "登录成功（xAI）：API Key 为长效续期令牌，user_code 已复制到剪贴板，请保存",
    }


def _fetch_models(config):
    """模型列表钩子：GET https://api.x.ai/v1/models（Bearer access）。"""
    oa = _shared()
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    try:
        access = _get_access({"API_KEY": api_key})
    except Exception as e:
        raise RuntimeError(f"获取访问令牌失败：{e}") from None
    if not access:
        raise RuntimeError("尚未登录或令牌已失效：请先点击「登录」")
    status, data = oa.request_json(
        MODELS_URL, method="GET", headers={"Authorization": f"Bearer {access}"}, allow_error=True
    )
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"获取模型列表失败（HTTP {status}）")
    return [str(m["id"]) for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]


def register(registry):
    """注册 xAI (OAuth) 服务商定义"""
    registry.register(
        ProviderDef(
            name="xAI (OAuth)",
            icon="xai",
            api_url="https://api.x.ai/v1",
            auth_type="bearer",
            default_model="grok-4.7",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://accounts.x.ai/",
            models=[
                "grok-4.7",
                "grok-4.6",
                "grok-4.5",
                "grok-4.3",
                "grok-4.20-multi-agent-0309",
                "grok-4.20-0309-reasoning",
            ],
            models_dev_id="xai",
            family="xai_oauth",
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
                "login_hint": "已打开浏览器并复制 user_code 到剪贴板：粘贴授权后自动回填（可点「中止」退出）",
            },
        )
    )
