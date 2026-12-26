# -*- coding: utf-8 -*-
"""
服务商插件 — Kimi For Coding (OAuth)

Kimi Code 订阅登录（RFC 8628 设备码流），与 API Key 版「Kimi For Coding」并存。
API Key 字段存长效 refresh_token，聊天请求自动换取短效 access_token；端点与
API Key 版同为 Anthropic Messages 协议（https://api.kimi.com/coding/v1），
OAuth 访问走 Authorization: Bearer。

协议参考 codefox 的 @earendil-works/pi-ai kimi-coding OAuth 实现：
- device  POST https://auth.kimi.com/api/oauth/device_authorization（form：client_id）
- token   POST https://auth.kimi.com/api/oauth/token（form：device_code / refresh_token）
- 模型列表 GET {base}/models?limit=1000（Bearer + anthropic-version）

独立 family：动态 Authorization / x-api-key 只作用于本配置，不串到 API Key 版。
"""

import threading
import time
from pathlib import Path

from app.plugins.registries.provider_registry import ProviderDef

CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
OAUTH_HOST = "https://auth.kimi.com"
DEVICE_URL = f"{OAUTH_HOST}/api/oauth/device_authorization"
TOKEN_URL = f"{OAUTH_HOST}/api/oauth/token"
DEFAULT_API_URL = "https://api.kimi.com/coding/v1"
ANTHROPIC_VERSION = "2023-06-01"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
SLOW_DOWN_PENALTY_SEC = 5

_CACHE_NAME = "kimi_coding"
_REFRESH_SKEW_SEC = 5 * 60
_REFRESH_LOCK = threading.Lock()
_SHARED = None


def _shared():
    """按路径显式 compile 加载共用 OAuth 工具模块（规避 .pyc mtime 缓存）。"""
    global _SHARED
    if _SHARED is None:
        import importlib.util

        path = Path(__file__).with_name("_oauth_client.py")
        spec = importlib.util.spec_from_file_location("_drifox_oauth_client_kimi", path)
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
        form_body={"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": refresh},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        raise RuntimeError(f"Kimi Code 令牌刷新失败：HTTP {status}，请重新登录")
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

        logger.warning(f"[Kimi Coding OAuth] 获取访问令牌失败：{e}")
        return ""
    return f"Bearer {access}" if access else ""


def _x_api_key(llm_config):
    """覆盖 anthropic transport 默认的 x-api-key（那是 refresh_token）。"""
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
            logger.warning(f"[Kimi Coding OAuth] 401 后强制刷新失败：{e}")
            return False


_EXTRA_HEADERS = {"Authorization": _authorization, "x-api-key": _x_api_key}


# ── 登录与模型列表 ─────────────────────────────────────────────


def _request_device(oa):
    status, data = oa.request_json(DEVICE_URL, form_body={"client_id": CLIENT_ID}, allow_error=True)
    if status != 200 or not isinstance(data, dict) or not data.get("device_code"):
        raise RuntimeError(f"Kimi Code 设备授权请求失败（HTTP {status}）")
    return data


def _poll_token(oa, device, cancel_event):
    interval = float(device.get("interval") or 5)
    deadline = time.time() + float(device.get("expires_in") or 900)
    oa.interruptible_sleep(interval, cancel_event)
    while time.time() < deadline:
        status, data = oa.request_json(
            TOKEN_URL,
            form_body={"client_id": CLIENT_ID, "device_code": device["device_code"], "grant_type": DEVICE_GRANT},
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
        if error == "expired_token":
            raise RuntimeError("Kimi Code 设备授权已过期，请重新登录")
        if error == "access_denied":
            raise RuntimeError("Kimi Code 登录被拒绝")
        raise RuntimeError(f"Kimi Code 设备令牌轮询失败：{error or 'HTTP %s' % status}")
    raise RuntimeError("登录超时：设备码已过期，请重新登录")


def _do_login(oa, cancel_event):
    device = _request_device(oa)
    user_code = str(device.get("user_code") or "")
    verify_url = str(device.get("verification_uri_complete") or device.get("verification_uri") or "")
    if not verify_url.startswith("https://"):
        raise RuntimeError("Kimi Code 设备授权返回了不可信的 verification_uri")
    oa.open_browser(verify_url)
    oa.copy_to_clipboard(user_code)
    data = _poll_token(oa, device, cancel_event)
    access = str(data.get("access_token") or "")
    refresh = str(data.get("refresh_token") or "")
    if not access or not refresh:
        raise RuntimeError("Kimi Code 令牌响应缺少字段")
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
        "info": "登录成功（Kimi Code）：API Key 为长效续期令牌，user_code 已复制到剪贴板，请保存",
    }


def _fetch_models(config):
    """模型列表钩子：GET {base}/models?limit=1000（Bearer + anthropic-version）。"""
    oa = _shared()
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    try:
        access = _get_access({"API_KEY": api_key})
    except Exception as e:
        raise RuntimeError(f"获取访问令牌失败：{e}") from None
    if not access:
        raise RuntimeError("尚未登录或令牌已失效：请先点击「登录」")
    base = str((config or {}).get("API_URL") or DEFAULT_API_URL).strip().rstrip("/")
    status, data = oa.request_json(
        f"{base}/models?limit=1000",
        method="GET",
        headers={"Authorization": f"Bearer {access}", "anthropic-version": ANTHROPIC_VERSION},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"获取模型列表失败（HTTP {status}）")
    return [str(m["id"]) for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]


def _fetch_usage(config):
    """套餐用量钩子：优先 OAuth access_token，失败回退 API_KEY 直查。

    /usages 对 refresh_token 本身（Bearer）同样放行；跨机云同步配置时 OAuth 缓存
    不随配置同步，可能出现「刷新会话失效（400）但配置里 refresh_token 的 JWT 仍有效」，
    直接放弃会导致聊天正常而套餐圆环一直空白。
    """
    from loguru import logger

    config = config or {}
    if not str(config.get("API_KEY", "") or "").strip():
        return None
    oa = _usage()
    api_key = str(config.get("API_KEY", "") or "").strip()
    access = ""
    try:
        access = _get_access({"API_KEY": api_key}) or ""
    except Exception as e:
        logger.warning(f"[Kimi Coding OAuth] 用量查询刷新令牌失败：{e}，尝试 API_KEY 直查")

    if access:
        result = oa.fetch_kimi_usages(config, access_token=access)
        if result is not None:
            return result

    # access_token 换取失败，或持 access_token 查询失败（如 401 / 解析不到用量）→
    # 不传 access_token，由 fetch_kimi_usages 拿 config["API_KEY"] 直查。
    result = oa.fetch_kimi_usages(config)
    if result is None:
        logger.warning("[Kimi Coding OAuth] 套餐用量查询失败（API_KEY 直查也未取到有效数据），请尝试重新登录")
    return result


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
    """注册 Kimi For Coding (OAuth) 服务商定义"""
    registry.register(
        ProviderDef(
            name="Kimi For Coding (OAuth)",
            icon="kimi-coding",
            api_url=DEFAULT_API_URL,
            auth_type="anthropic",
            default_model="k3.1-pro-highspeed",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://platform.moonshot.cn/console/api-keys",
            models=[
                "k3.1-pro-highspeed",
                "k3.1-pro",
                "kimi-for-coding",
                "k3-256k",
                "k3",
                "kimi-for-coding-highspeed",
            ],
            models_dev_id="kimi-code-plan-cn",
            family="kimi_coding_oauth",
            capabilities={
                "token_ratio": 1.00,
                "context_limit": 200000,
                "max_output_tokens": 8192,
                "absolute_limit": 65536,
                "supports_vision": False,
                "supports_thinking": True,
                "extra_headers": _EXTRA_HEADERS,
                "login_hook": _login,
                "models_hook": _fetch_models,
                "auth_error_hook": _force_refresh,
                "login_hint": "已打开浏览器并复制 user_code 到剪贴板：粘贴授权后自动回填（可点「中止」退出）",
            },
            coding_plan_fetcher=_fetch_usage,
        )
    )
