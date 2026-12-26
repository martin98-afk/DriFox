# -*- coding: utf-8 -*-
"""
服务商插件 — Meta (OAuth)

Meta Muse 订阅登录（RFC 8628 设备码流），与 API Key 版「Meta」并存。
协议参考 codefox 的 @earendil-works/pi-ai meta OAuth 实现：
- device code  POST https://auth.meta.com/oidc/device/authorization/（form，client_id）
- token        POST https://auth.meta.com/oidc/device/token/（form：device_code）
- 换取 API Key  POST https://api.meta.ai/muse-code/key（Bearer identity token）→ api_key（约 24h）
- 刷新          identity token 不可续期；短效 api_key 过期时用同一 identity token 重新 mint

API Key 字段存长效 identity token；短效 api_key 存插件自有缓存。
独立 family：动态 Authorization 只作用于本配置，不串到 API Key 版「Meta」。
"""

import threading
import time
from pathlib import Path

from app.plugins.registries.provider_registry import ProviderDef

# Muse Code CLI client id（pi-ai 同款）
CLIENT_ID = "1031625952748946"
DEVICE_AUTHORIZATION_URL = "https://auth.meta.com/oidc/device/authorization/"
DEVICE_TOKEN_URL = "https://auth.meta.com/oidc/device/token/"
API_KEY_MINT_URL = "https://api.meta.ai/muse-code/key"
MODELS_URL = "https://api.meta.ai/v1/models"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
SLOW_DOWN_PENALTY_SEC = 5

_CACHE_NAME = "meta"
_API_KEY_LIFETIME_SEC = 24 * 60 * 60  # minted API key 约一天有效
_REFRESH_SKEW_SEC = 5 * 60
_REFRESH_LOCK = threading.Lock()
_SHARED = None


def _shared():
    """按路径显式 compile 加载共用 OAuth 工具模块（规避 .pyc mtime 缓存）。"""
    global _SHARED
    if _SHARED is None:
        import importlib.util

        path = Path(__file__).with_name("_oauth_client.py")
        spec = importlib.util.spec_from_file_location("_drifox_oauth_client_meta", path)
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
    if access and float(entry.get("expires_at") or 0) > time.time():
        return access
    return ""


def _mint_api_key(oa, identity_token):
    """用 identity token 换 Model API key（约 24h）。401/403 = 会话已失效需重登。"""
    status, data = oa.request_json(
        API_KEY_MINT_URL,
        method="POST",
        json_body={},
        headers={
            "Authorization": f"Bearer {identity_token}",
            "x-api-version": "1.0.0",
        },
        allow_error=True,
    )
    if status in (401, 403):
        raise RuntimeError("Meta 会话已失效：请重新登录")
    if status != 200 or not isinstance(data, dict) or not data.get("api_key"):
        raise RuntimeError(f"Meta API Key 签发失败（HTTP {status}）")
    return str(data["api_key"])


def _do_refresh(api_key):
    oa = _shared()
    key = _mint_api_key(oa, api_key)
    now = time.time()
    oa.cache_put(
        _CACHE_NAME,
        api_key,
        access_token=key,
        expires_at=now + _API_KEY_LIFETIME_SEC - _REFRESH_SKEW_SEC,
        issued_at=now,
    )
    return key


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
    """动态 Authorization：按 identity token 取短效 api_key。不得抛异常。"""
    try:
        access = _get_access(llm_config)
    except Exception as e:
        from loguru import logger

        logger.warning(f"[Meta OAuth] 获取访问令牌失败：{e}")
        return ""
    return f"Bearer {access}" if access else ""


def _force_refresh(llm_config):
    """401 自愈：忽略本地过期时间强制重新签发（identity token 失效时返回 False）。"""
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
            logger.warning(f"[Meta OAuth] 401 后重新签发失败：{e}")
            return False


_EXTRA_HEADERS = {"Authorization": _authorization}


# ── 登录与模型列表 ─────────────────────────────────────────────


def _request_device(oa):
    status, data = oa.request_json(
        DEVICE_AUTHORIZATION_URL,
        form_body={"client_id": CLIENT_ID},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("device_code"):
        raise RuntimeError(f"Meta 设备授权请求失败（HTTP {status}）")
    return data


def _poll_identity_token(oa, device, cancel_event):
    interval = float(device.get("interval") or 5)
    deadline = time.time() + float(device.get("expires_in") or 900)
    # 先等一个间隔（RFC 8628 要求设备码生效后开始轮询）
    oa.interruptible_sleep(interval, cancel_event)
    while time.time() < deadline:
        status, data = oa.request_json(
            DEVICE_TOKEN_URL,
            form_body={
                "grant_type": DEVICE_GRANT,
                "device_code": device["device_code"],
                "client_id": CLIENT_ID,
            },
            allow_error=True,
        )
        if status == 200 and isinstance(data, dict) and data.get("access_token"):
            return str(data["access_token"])
        error = str(data.get("error") if isinstance(data, dict) else "")
        if error == "authorization_pending":
            oa.interruptible_sleep(interval, cancel_event)
            continue
        if error == "slow_down":
            interval += SLOW_DOWN_PENALTY_SEC
            oa.interruptible_sleep(interval, cancel_event)
            continue
        if error in ("access_denied", "authorization_denied"):
            raise RuntimeError("Meta 授权被拒绝")
        if error == "expired_token":
            raise RuntimeError("Meta 设备码已过期，请重新登录")
        raise RuntimeError(f"Meta 设备令牌轮询失败：{error or 'HTTP %s' % status}")
    raise RuntimeError("登录超时：设备码已过期，请重新登录")


def _do_login(oa, cancel_event):
    device = _request_device(oa)
    user_code = str(device.get("user_code") or "")
    verify_url = str(device.get("verification_uri_complete") or device.get("verification_uri") or "")
    if not verify_url.startswith("https://"):
        raise RuntimeError("Meta 设备授权返回了不可信的 verification_uri")
    oa.open_browser(verify_url)
    oa.copy_to_clipboard(user_code)
    identity_token = _poll_identity_token(oa, device, cancel_event)
    key = _mint_api_key(oa, identity_token)
    now = time.time()
    oa.cache_put(
        _CACHE_NAME,
        identity_token,
        access_token=key,
        expires_at=now + _API_KEY_LIFETIME_SEC - _REFRESH_SKEW_SEC,
        issued_at=now,
    )
    return identity_token


def _login(cancel_event=None):
    """登录钩子：设备码授权 → mint API Key → 回填 identity token 到 API Key 输入框。"""
    oa = _shared()
    try:
        api_key = _do_login(oa, cancel_event)
    except oa.OAuthCancelled:
        raise RuntimeError("登录已中止") from None
    return {
        "api_key": api_key,
        "info": "登录成功（Meta）：API Key 为长效身份令牌，user_code 已复制到剪贴板，请保存",
    }


def _fetch_models(config):
    """模型列表钩子：GET https://api.meta.ai/v1/models（Bearer minted key）。"""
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
    rows = data.get("data") if isinstance(data.get("data"), list) else data.get("models")
    return [str(m["id"]) for m in (rows or []) if isinstance(m, dict) and m.get("id")]


def register(registry):
    """注册 Meta (OAuth) 服务商定义"""
    registry.register(
        ProviderDef(
            name="Meta (OAuth)",
            icon="meta",
            api_url="https://api.meta.ai/v1",
            auth_type="bearer",
            default_model="muse-ember-1.1",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://api.meta.ai/",
            models=[
                "muse-ember-1.1",
                "muse-ember-1.0",
                "muse-wonder-1.0",
                "muse-spark-1.3",
                "muse-spark-1.2",
                "muse-spark-1.1",
            ],
            models_dev_id="meta",
            family="meta_oauth",
            capabilities={
                "extra_headers": _EXTRA_HEADERS,
                "login_hook": _login,
                "models_hook": _fetch_models,
                "auth_error_hook": _force_refresh,
                "login_hint": "已打开 Meta 授权页并复制 user_code 到剪贴板：粘贴授权后自动回填（可点「中止」退出）",
            },
        )
    )
