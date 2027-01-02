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

import os
import threading
import time
import weakref
from pathlib import Path

from drifox_zero.sdk import ProviderDef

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
_SHARED = None
_reauth_notice = threading.Lock()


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


def _do_refresh(api_key, store, entry):
    oa = _shared()
    refresh = store.renewal_key(api_key, entry)
    status, data = oa.request_json(
        TOKEN_URL,
        form_body={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": CLIENT_ID},
        allow_error=True,
    )
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        raise oa.refresh_error("OpenAI Codex", status, data)
    access = str(data["access_token"])
    account_id = _account_id_from_token(oa, access) or str(entry.get("account_id") or "")
    return store.put(
        api_key,
        access_token=access,
        refresh_token=str(data.get("refresh_token") or refresh),
        expires_at=time.time() + float(data.get("expires_in") or 3600),
        account_id=account_id,
        issued_at=time.time(),
    )


def _get_entry(llm_config):
    return _shared().session(_CACHE_NAME, llm_config, _do_refresh, _REFRESH_SKEW_SEC)


def _notify_reauth(*, access_valid=False):
    # 仅在发起请求时提示一次，避免用量轮询或多个并发请求反复弹窗。
    if not _reauth_notice.acquire(blocking=False):
        return
    if not _notify_desktop(
        "Codex 需要重新授权",
        ("当前仍可对话，但无法自动续期。" if access_valid else "登录已失效。")
        + "请在设置 → 供应商中登录 Codex，等 DriFox 显示授权成功后保存。",
        duration=10000,
    ):
        _reauth_notice.release()


def _authorization(llm_config):
    """动态 Authorization：按 refresh_token 取短效 access_token。不得抛异常。"""
    try:
        entry = _get_entry(llm_config)
    except Exception as e:
        from loguru import logger

        if getattr(e, "terminal", False):
            _notify_reauth()
        logger.warning(f"[OpenAI Codex OAuth] 获取访问令牌失败：{e}")
        return ""
    access = str(entry.get("access_token") or "")
    if entry.get("refresh_denied"):
        _notify_reauth(access_valid=bool(access))
    return f"Bearer {access}" if access else ""


def _account_id_header(llm_config):
    """动态 chatgpt-account-id：来自缓存（登录/刷新时从 access JWT 解析）。"""
    try:
        entry = _get_entry(llm_config)
    except Exception:
        return None
    return str(entry.get("account_id") or "") or None


def _force_refresh(llm_config):
    return _shared().force_refresh(_CACHE_NAME, llm_config, _do_refresh, _REFRESH_SKEW_SEC)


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


def _device_request(oa, url, cancel_event, *, deadline=None, interval=1, **body):
    """短暂断网不丢掉当前设备码。授权码只在代理确定尚未建隧道时重试。"""
    from loguru import logger

    exchange = url == TOKEN_URL
    delays = (2, 4, 8, 12, 16, 20)
    for attempt in range(len(delays) + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise oa.OAuthCancelled()
        if deadline is not None and time.monotonic() >= deadline:
            raise RuntimeError("设备码已过期，请重新登录")
        try:
            status, data = oa.request_json(url, allow_error=True, **body)
        except oa.OAuthTransportError as exc:
            if not exc.transient:
                raise
            if exchange and not exc.tunnel_status:
                raise RuntimeError("授权码已提交，但未收到确认。请检查网络后重新登录。") from None
            reason = f"代理连接失败（{exc.tunnel_status}）" if exc.tunnel_status else "网络连接中断"
        else:
            if exchange or status not in (408, 429, 500, 502, 503, 504):
                return status, data
            reason = f"授权服务暂不可用（HTTP {status}）"
            if status == 429:
                interval += SLOW_DOWN_PENALTY_SEC
        if attempt == len(delays):
            raise RuntimeError(f"{reason}，多次重试未成功。请检查网络后重新登录。")
        delay = max(interval, delays[attempt])
        if deadline is not None:
            delay = min(delay, max(0, deadline - time.monotonic()))
        logger.warning(f"[OpenAI Codex OAuth] {reason}，{delay:g} 秒后重试（第 {attempt + 1} 次）")
        oa.interruptible_sleep(delay, cancel_event)


def _request_device(oa, cancel_event=None):
    status, data = _device_request(oa, DEVICE_USER_CODE_URL, cancel_event, json_body={"client_id": CLIENT_ID})
    if status == 404:
        raise RuntimeError("OpenAI Codex 设备码登录未在该服务启用")
    if status != 200 or not isinstance(data, dict) or not data.get("device_auth_id"):
        raise RuntimeError(f"OpenAI Codex 设备授权请求失败（HTTP {status}）")
    return data


def _poll_device_token(oa, device, cancel_event):
    interval = max(1.0, float(_as_int(device.get("interval"), 5)))
    deadline = time.monotonic() + 15 * 60
    oa.interruptible_sleep(interval, cancel_event)
    while time.monotonic() < deadline:
        status, data = _device_request(
            oa,
            DEVICE_TOKEN_URL,
            cancel_event,
            interval=interval,
            deadline=deadline,
            json_body={"device_auth_id": device["device_auth_id"], "user_code": device["user_code"]},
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
    device = _request_device(oa, cancel_event)
    user_code = str(device.get("user_code") or "")
    oa.open_browser(DEVICE_VERIFICATION_URI)
    oa.copy_to_clipboard(user_code)
    polled = _poll_device_token(oa, device, cancel_event)
    status, data = _device_request(
        oa,
        TOKEN_URL,
        cancel_event,
        form_body={
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": polled["authorization_code"],
            "code_verifier": polled["code_verifier"],
            "redirect_uri": DEVICE_REDIRECT_URI,
        },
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
        expires_at=time.time() + float(data.get("expires_in") or 3600),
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
        "info": "DriFox 已收到 Codex 授权，请点击「保存」使新登录生效。",
    }


def _login_identity(oa, entry):
    # 仅比较本机 OAuth 客户端收到的两次登录。不能凭相同 workspace 推断是同一用户。
    claims = oa.jwt_payload(entry.get("access_token"))
    if not isinstance(claims, dict) or str(claims.get("iss", "")).rstrip("/") != AUTH_BASE:
        return None
    if claims.get("client_id") != CLIENT_ID or not claims.get("sub"):
        return None
    workspace = _account_id_from_token(oa, entry.get("access_token"))
    if not workspace or workspace != entry.get("account_id"):
        return None
    return claims["sub"], workspace


def _recover_login(previous, draft):
    """用户明确保存、原登录已被拒绝且同账号时，按一次本机轮换更新原配置。"""
    oa = _shared()
    store = oa._cache(_CACHE_NAME)
    if not previous or not draft or previous == draft or not store.get(previous).get("refresh_denied"):
        return False
    first, second = sorted((previous, draft), key=store.path)
    with store.locked(first), store.locked(second):
        old, new = store.get(previous), store.get(draft)
        if not old.get("refresh_denied") or new.get("refresh_denied") or not oa.fresh(new, 0):
            return False
        if not new.get("refresh_token") or new.get("issued_at", 0) <= old.get("issued_at", 0):
            return False
        identity = _login_identity(oa, old)
        if not identity or identity != _login_identity(oa, new):
            return False
        # 只有原配置负责续期。草稿不再持有令牌，排队中的模型查询也不能重用它。
        store.put(previous, **new)
        store.put(draft, access_token="", refresh_token="", expires_at=0, transferred=True)
        return True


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


# ── Tibo 不定时重置公告（codex-reset.com feed）───────────────────

_TIBO_FEED_URL = "https://codex-reset.com/api/feed"
_TIBO_ALERT_KINDS = ("signal", "candidate")  # signal=重置公告, candidate=重置动态
_TIBO_FEED_INTERVAL_S = 60.0
_TIBO_LOCK_STALE_S = 45.0
_TIBO_SEEN_MAX = 200
_tibo_lock = threading.Lock()
_tibo_seen = None  # set[str] | None，None = 尚未从磁盘加载
_tibo_watcher_started = False
_tibo_stop = threading.Event()


def _notify_desktop(title: str, message: str, *, duration: int = 0) -> bool:
    """经能力池 ui.notify（InfoBar）弹提示；返回是否已交给宿主。"""
    try:
        from drifox_zero.sdk import caps_for

        notify = caps_for("ui.notify", plugin="system-providers", surface="ui")
        if notify is not None:
            # 重置公告保留常驻行为，授权提示定时消失，避免重新登录后仍遮挡对话。
            notify(title, message, kind="info", duration=duration)
            return True
        from loguru import logger

        logger.debug("[OpenAI Codex OAuth] ui.notify 能力不可用，跳过通知")
    except Exception as e:
        from loguru import logger

        logger.debug(f"[OpenAI Codex OAuth] 通知发送失败: {e}")
    return False


def _tibo_state_path():
    from drifox_zero.sdk import get_app_data_dir

    return get_app_data_dir() / "codex_oauth_reset_feed_state.json"


def _tibo_load_seen():
    """加载已通知公告 id（模块缓存，无状态文件时为空集）。"""
    global _tibo_seen
    if _tibo_seen is not None:
        return _tibo_seen
    seen: set = set()
    try:
        import json

        data = json.loads(_tibo_state_path().read_text(encoding="utf-8"))
        raw = data.get("seen") if isinstance(data, dict) else None
        if isinstance(raw, list):
            seen = {str(x) for x in raw}
    except Exception:
        pass
    _tibo_seen = seen
    return seen


def _tibo_save_seen(seen) -> None:
    try:
        import json

        path = _tibo_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        ids = sorted(seen)[-_TIBO_SEEN_MAX:]
        path.write_text(json.dumps({"seen": ids}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _tibo_clean_text(text) -> str:
    import re

    cleaned = re.sub(r"https?://\S+", "", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:179] + "…" if len(cleaned) > 180 else cleaned


def _tibo_time_label(iso) -> str:
    """公告时间 → 本地时间 MM/DD HH:MM。"""
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone()
        return dt.strftime("%m/%d %H:%M")
    except Exception:
        return ""


def _tibo_lock_path():
    return _tibo_state_path().with_name("codex_oauth_reset_feed.lock")


def _tibo_acquire_check_slot() -> bool:
    """跨线程/跨实例（热重载遗留线程）去重：锁文件 mtime 在 45s 内视为本轮已查过。"""
    import os

    path = _tibo_lock_path()
    try:
        if path.exists() and time.time() - path.stat().st_mtime < _TIBO_LOCK_STALE_S:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
        os.utime(path, None)
        return True
    except Exception:
        return False


def _check_tibo_reset() -> None:
    """轮询 Tibo 的 Codex 重置公告 feed：新的 signal/candidate 经 ui.notify 提示。

    无状态文件（首次）只播种现有公告不补弹历史；发送失败不记 seen 下轮重试。
    """
    if os.environ.get("DRIFOX_NO_CODEX_RESET_FEED") == "1" or _tibo_stop.is_set() or not _tibo_acquire_check_slot():
        return

    # 公告无需登录，复用现有 JSON 客户端，避免空载轮询引入额外的 requests 依赖树。
    headers = {"Accept": "application/json", "User-Agent": "drifox-codex-oauth/1.0"}
    try:
        status, data = _shared().request_json(
            _TIBO_FEED_URL, method="GET", headers=headers, timeout=10.0, allow_error=True
        )
    except RuntimeError:
        # 自定义代理、证书等环境保留原请求路径。
        status, data = _usage().http_json(_TIBO_FEED_URL, headers=headers)
    if _tibo_stop.is_set() or status != 200 or not isinstance(data, dict):
        return
    tweets = data.get("tweets")
    if not isinstance(tweets, list):
        return
    alertable = [
        t
        for t in tweets
        if isinstance(t, dict)
        and isinstance(t.get("id"), str)
        and str(t.get("kind") or "") in _TIBO_ALERT_KINDS
    ]
    alertable.sort(key=lambda t: str(t.get("at") or ""))

    try:
        state_exists = _tibo_state_path().exists()
    except Exception:
        state_exists = False

    with _tibo_lock:
        seen = _tibo_load_seen()
        if not state_exists:
            seen.update(t["id"] for t in alertable)
            _tibo_save_seen(seen)
            return
        changed = False
        for t in alertable:
            tid = t["id"]
            if tid in seen:
                continue
            title = "Codex 重置公告" if str(t.get("kind")) == "signal" else "Codex 重置动态"
            text = _tibo_clean_text(t.get("text"))
            when = _tibo_time_label(t.get("at"))
            message = f"{when} · {text}" if when else text
            if _notify_desktop(title, message):
                seen.add(tid)
                changed = True
        if changed:
            _tibo_save_seen(seen)


def _start_tibo_watcher() -> None:
    """仅桌面启用，每次注册的后台轮询随入口卸载或回滚结束。"""
    global _tibo_watcher_started
    if os.environ.get("DRIFOX_NO_CODEX_RESET_FEED") == "1" or _tibo_watcher_started or _tibo_stop.is_set():
        return
    from drifox_zero.sdk import frontend_attached, pool_for

    if not frontend_attached():
        return
    pool = pool_for(surface="ui")
    if pool is None:
        return

    def _loop():
        delay = 10.0
        while not _tibo_stop.wait(delay):
            try:
                _check_tibo_reset()
            except Exception:
                pass
            delay = _TIBO_FEED_INTERVAL_S

    with _tibo_lock:
        if _tibo_watcher_started or _tibo_stop.is_set():
            return
        try:
            pool.on_dispose(_tibo_stop.set)
            threading.Thread(target=_loop, daemon=True, name="codex-tibo-reset-watch").start()
        except RuntimeError:
            # 入口已退役或解释器正在关闭，不影响服务商注册及手动查询。
            return
        _tibo_watcher_started = True


def _fetch_usage(config):
    """套餐用量钩子：GET /backend-api/wham/usage + Tibo 不定时重置公告检查。"""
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
    _start_tibo_watcher()
    _check_tibo_reset()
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


def _register_and_watch(registry, provider):
    if registry.register(provider) is not False:
        # 临时注册表也可能直接被丢弃。终结器仅持有退出信号，不反向持有定义或模块。
        weakref.finalize(provider, _tibo_stop.set)
        _start_tibo_watcher()


def register(registry):
    """注册 OpenAI Codex (OAuth) 服务商定义"""
    _register_and_watch(
        registry,
        ProviderDef(
            name="OpenAI Codex (OAuth)",
            icon="openai-codex",
            api_url=CODEX_BASE_URL,
            auth_type="bearer",
            default_model="gpt-6.2-sol",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://chatgpt.com/",
            # 订阅账号可用范围以登录后返回的模型为准。
            models=[
                "gpt-6.2-sol",
                "gpt-6.2-astra",
                "gpt-6.3-astra",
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
                "recover_login_hook": _recover_login,
                "models_hook": _fetch_models,
                "auth_error_hook": _force_refresh,
                "login_hint": "在浏览器粘贴设备码并授权。回到此页，等 DriFox 确认授权成功后再保存。",
            },
            coding_plan_fetcher=_fetch_usage,
        ),
    )
