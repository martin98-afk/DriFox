# -*- coding: utf-8 -*-
"""套餐用量 / 余额查询共用实现（纯解析 + 轻量 HTTP）。

文件名以下划线开头：provider loader 会跳过（不当作服务商定义加载），由各
provider 文件按路径显式 ``compile`` 加载，规避 SourceFileLoader 的 .pyc
秒级 mtime 缓存坑（与 _oauth_client.py / _opencode_oauth.py 同模式）。

返回契约对齐 ProviderDef.balance_fetcher / coding_plan_fetcher：
- 套餐用量：``{"rolling": {...}, "weekly": {...}, "monthly": {...}} | None``
  每层 ``{"percent": 0-100 int, "reset_sec": int}``
- 余额：``{"balance": float, "currency": str}`` / ``{"hide": True, "tooltip": str}`` / None
"""

import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

_UA = "DriFox/1.0"
_MINIMAX_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/148.0.0.0 Safari/537.36"
)


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _clamp_pct(value: float) -> int:
    if value <= 0:
        return 0
    if value >= 100:
        return 100
    return int(value + 0.5)  # 四舍五入（round() 是银行家舍入，12.5 → 12）


def _iso_reset_sec(value: Any) -> int:
    """ISO8601 重置时刻 → 距现在秒数；解析失败/已过期 → 0。"""
    if not isinstance(value, str) or not value.strip():
        return 0
    try:
        reset_at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return 0
    if reset_at.tzinfo is None:
        reset_at = reset_at.replace(tzinfo=timezone.utc)
    return max(0, int((reset_at - datetime.now(timezone.utc)).total_seconds()))


def http_json(url: str, *, headers: Optional[dict] = None, timeout: float = 10.0):
    """GET JSON。返回 ``(status, data)``；网络异常返回 ``(0, None)``。"""
    import requests

    try:
        resp = requests.get(url, headers=headers or {}, timeout=timeout)
    except Exception:
        return 0, None
    if resp.status_code != 200:
        return resp.status_code, None
    try:
        return 200, resp.json()
    except Exception:
        return 200, None


# ── Kimi For Coding：GET {base}/usages ───────────────────────────


def parse_kimi_usages(data: Any) -> Optional[Dict[str, Any]]:
    """解析 Kimi Code usages 响应（兼容新 usages 比例池 + 旧 counts 形状）。

    新形状：``{"usages": {"limit_5h": {"used_ratio": 0-1, "reset_time": ISO},
    "limit_7d": ..., "limit_month_total": ...}}``
    旧形状：``{"usage": {limit, used, remaining, resetTime},
    "limits": [{"window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
    "detail": {...}}]}``（usage=周额度，limits 里 300 分钟项=5 小时窗口）
    """
    if not isinstance(data, dict):
        return None
    result: Dict[str, Optional[Dict[str, Any]]] = {"rolling": None, "weekly": None, "monthly": None}

    usages = data.get("usages")
    if isinstance(usages, dict):
        for field, slot in (
            ("limit_5h", "rolling"),
            ("limit_7d", "weekly"),
            ("limit_month_total", "monthly"),
        ):
            entry = usages.get(field)
            if not isinstance(entry, dict):
                continue
            ratio = _num(entry.get("used_ratio"))
            if ratio is None:
                continue
            result[slot] = {
                "percent": _clamp_pct(max(0.0, min(1.0, ratio)) * 100),
                "reset_sec": _iso_reset_sec(entry.get("reset_time")),
            }

    def _count_pct(used_raw, limit_raw) -> Optional[int]:
        used = _num(used_raw)
        limit = _num(limit_raw)
        if used is None or limit is None or limit <= 0:
            return None
        return _clamp_pct(used / limit * 100)

    if result["weekly"] is None and isinstance(data.get("usage"), dict):
        usage = data["usage"]
        pct = _count_pct(usage.get("used"), usage.get("limit"))
        if pct is not None:
            result["weekly"] = {
                "percent": pct,
                "reset_sec": _iso_reset_sec(usage.get("resetTime") or usage.get("reset_time")),
            }
    if result["rolling"] is None and isinstance(data.get("limits"), list):
        for item in data["limits"]:
            if not isinstance(item, dict):
                continue
            window = item.get("window") or {}
            detail = item.get("detail") or {}
            if not isinstance(window, dict) or not isinstance(detail, dict):
                continue
            duration = _num(window.get("duration"))
            unit = str(window.get("timeUnit") or "").upper()
            minutes = None
            if duration is not None:
                if "MINUTE" in unit:
                    minutes = duration
                elif "HOUR" in unit:
                    minutes = duration * 60
            if minutes is not None and minutes <= 360:
                pct = _count_pct(detail.get("used"), detail.get("limit"))
                if pct is not None:
                    result["rolling"] = {
                        "percent": pct,
                        "reset_sec": _iso_reset_sec(detail.get("resetTime") or detail.get("reset_time")),
                    }
                    break

    if any(v is not None for v in result.values()):
        return result
    return None


def fetch_kimi_usages(config: Dict[str, Any], access_token: Optional[str] = None) -> Optional[Dict[str, Any]]:
    token = str(access_token or (config or {}).get("API_KEY", "") or "").strip()
    if not token:
        return None
    base = str((config or {}).get("API_URL") or "https://api.kimi.com/coding/v1").strip().rstrip("/")
    status, data = http_json(
        f"{base}/usages",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    if status != 200:
        return None
    return parse_kimi_usages(data)


# ── StepFun Plan：GET {base}/usage ───────────────────────────────


def parse_stepfun_usage(data: Any, now_ms: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """解析 StepFun Step Plan 官方用量（schema_version 1）。

    ``quota.credit_buckets[]`` 每项 {total, remaining, used_percent,
    resets_at_ms, expires_at_ms} → 周期额度，映射到 monthly 槽。
    """
    if not isinstance(data, dict):
        return None
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    quota = data.get("quota") if isinstance(data.get("quota"), dict) else {}

    buckets = quota.get("credit_buckets")
    if not isinstance(buckets, list) or not buckets:
        return None
    total = 0.0
    remaining = 0.0
    resets = []
    expires = []
    first_used_pct = None
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        b_total = _num(bucket.get("total"))
        b_rem = _num(bucket.get("remaining"))
        if b_total is not None:
            total += b_total
        if b_rem is not None:
            remaining += b_rem
        if first_used_pct is None:
            first_used_pct = _num(bucket.get("used_percent"))
        r = _num(bucket.get("resets_at_ms"))
        if r and r > 0:
            resets.append(r)
        e = _num(bucket.get("expires_at_ms"))
        if e and e > 0:
            expires.append(e)

    if total > 0:
        pct = _clamp_pct((total - remaining) / total * 100)
    elif first_used_pct is not None:
        pct = _clamp_pct(first_used_pct)
    else:
        return None

    reset_ms = None
    if resets:
        reset_ms = min(resets)
    elif expires:
        reset_ms = min(expires)
    else:
        plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}
        sub = plan.get("subscription") if isinstance(plan.get("subscription"), dict) else {}
        reset_ms = _num(sub.get("expires_at_ms"))
    reset_sec = max(0, int((reset_ms - now_ms) / 1000)) if reset_ms else 0
    return {"rolling": None, "weekly": None, "monthly": {"percent": pct, "reset_sec": reset_sec}}


def fetch_stepfun_usage(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return None
    base = str((config or {}).get("API_URL") or "https://api.stepfun.com/step_plan/v1").strip().rstrip("/")
    status, data = http_json(
        f"{base}/usage",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    if status != 200:
        return None
    return parse_stepfun_usage(data)


# ── Xiaomi Token Plan：GET {base}/platform/token_plan ────────────


def parse_xiaomi_token_plan(data: Any, now_ms: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if not isinstance(data, dict) or data.get("object") != "token_plan":
        return None
    quota = data.get("quota") if isinstance(data.get("quota"), dict) else {}
    total = _num(quota.get("total_credits"))
    used = _num(quota.get("used_credits"))
    if total is None or used is None or total <= 0:
        return None
    reset_sec = 0
    period = data.get("period") if isinstance(data.get("period"), dict) else {}
    end_at = period.get("end_at")
    if isinstance(end_at, str) and end_at.strip():
        try:
            end = datetime.strptime(end_at.strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc) if now_ms is None else datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
            reset_sec = max(0, int((end - now).total_seconds()))
        except ValueError:
            reset_sec = 0
    return {
        "rolling": None,
        "weekly": None,
        "monthly": {"percent": _clamp_pct(used / total * 100), "reset_sec": reset_sec},
    }


def fetch_xiaomi_token_plan(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    import urllib.parse

    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return None
    api_url = str((config or {}).get("API_URL") or "https://token-plan-cn.xiaomimimo.com/v1").strip()
    parts = urllib.parse.urlsplit(api_url)
    base = f"{parts.scheme}://{parts.netloc}"
    status, data = http_json(
        f"{base}/v1/platform/token_plan",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    if status != 200:
        return None
    return parse_xiaomi_token_plan(data)


# ── Anthropic OAuth：GET /api/oauth/usage ────────────────────────


def parse_anthropic_oauth_usage(data: Any) -> Optional[Dict[str, Any]]:
    """Claude 订阅用量：five_hour → rolling，seven_day → weekly（值为 0-100）。"""
    if not isinstance(data, dict):
        return None
    result: Dict[str, Optional[Dict[str, Any]]] = {"rolling": None, "weekly": None, "monthly": None}
    five = data.get("five_hour")
    if isinstance(five, dict):
        util = _num(five.get("utilization"))
        if util is not None:
            result["rolling"] = {"percent": _clamp_pct(util), "reset_sec": _iso_reset_sec(five.get("resets_at"))}
    seven = data.get("seven_day") or data.get("seven_day_oauth_apps")
    if isinstance(seven, dict):
        util = _num(seven.get("utilization"))
        if util is not None:
            result["weekly"] = {"percent": _clamp_pct(util), "reset_sec": _iso_reset_sec(seven.get("resets_at"))}
    if any(v is not None for v in result.values()):
        return result
    return None


def fetch_anthropic_oauth_usage(access_token: str) -> Optional[Dict[str, Any]]:
    token = str(access_token or "").strip()
    if not token:
        return None
    status, data = http_json(
        "https://api.anthropic.com/api/oauth/usage",
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "Accept": "application/json",
        },
    )
    if status != 200:
        return None
    return parse_anthropic_oauth_usage(data)


# ── OpenAI Codex (ChatGPT)：GET /backend-api/wham/usage ──────────


def parse_codex_wham_usage(data: Any, now_sec: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """ChatGPT 用量：按 limit_window_seconds 归类（约 5h → rolling，约 7d → weekly）。

    不能按字段名硬编码 primary→rolling：Pro 账号的 primary_window 可能就是
    7 天窗口（limit_window_seconds=604800），字段顺序不固定。缺窗口长度时
    才回退旧口径（primary→rolling，secondary→weekly）。
    """
    if not isinstance(data, dict):
        return None
    rate = data.get("rate_limit") if isinstance(data.get("rate_limit"), dict) else {}
    now = time.time() if now_sec is None else now_sec
    result: Dict[str, Optional[Dict[str, Any]]] = {"rolling": None, "weekly": None, "monthly": None}
    for field in ("primary_window", "secondary_window"):
        window = rate.get(field)
        if not isinstance(window, dict):
            continue
        pct = _num(window.get("used_percent"))
        if pct is None:
            continue
        span = _num(window.get("limit_window_seconds"))
        if span is not None and span > 0:
            slot = "weekly" if span >= 3 * 86400 else "rolling"
        else:
            slot = "rolling" if field == "primary_window" else "weekly"
        if result[slot] is not None:
            continue  # 两字段指向同一窗口时保留先到的
        reset_at = _num(window.get("reset_at"))
        entry = {
            "percent": _clamp_pct(pct),
            "reset_sec": max(0, int(reset_at - now)) if reset_at else 0,
        }
        if reset_at:
            entry["reset_at"] = int(reset_at)
        result[slot] = entry
    if any(v is not None for v in result.values()):
        return result
    return None


def fetch_codex_wham_usage(access_token: str, account_id: str = "") -> Optional[Dict[str, Any]]:
    token = str(access_token or "").strip()
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if account_id:
        headers["ChatGPT-Account-Id"] = str(account_id)
    status, data = http_json("https://chatgpt.com/backend-api/wham/usage", headers=headers)
    if status != 200:
        return None
    return parse_codex_wham_usage(data)


# ── OpenRouter 余额：GET /api/v1/credits ─────────────────────────


def fetch_openrouter_credits(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """余额 = total_credits - total_usage（美元）。"""
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return None
    status, body = http_json(
        "https://openrouter.ai/api/v1/credits",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    if status == 0:
        return {"hide": True}
    if status != 200:
        return {"hide": True, "tooltip": f"余额查询失败 (HTTP {status})"}
    if not isinstance(body, dict):
        return {"hide": True, "tooltip": "余额查询异常: 响应不是 JSON"}
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    total = _num(data.get("total_credits"))
    usage = _num(data.get("total_usage"))
    if total is None or usage is None:
        return {"hide": True}
    return {"balance": round(total - usage, 2), "currency": "$"}


# ── Vercel AI Gateway 余额：GET /v1/credits ──────────────────────


def fetch_vercel_credits(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """余额 = 响应 balance 十进制字符串（美元）；total_used 为累计已用，不参与余额。"""
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return None
    api_url = str((config or {}).get("API_URL") or "https://ai-gateway.vercel.sh/v1").strip().rstrip("/")
    status, body = http_json(
        f"{api_url}/credits",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    if status == 0:
        return {"hide": True}
    if status == 403:
        return {"hide": True, "tooltip": "余额查询失败（HTTP 403）：需要团队级 AI Gateway Key"}
    if status != 200:
        return {"hide": True, "tooltip": f"余额查询失败 (HTTP {status})"}
    if not isinstance(body, dict):
        return {"hide": True, "tooltip": "余额查询异常: 响应不是 JSON"}
    balance = _num(body.get("balance"))
    if balance is None:
        return {"hide": True}
    return {"balance": round(balance, 2), "currency": "$"}


# ── MiniMax Coding Plan：remains ─────────────────────────────────


def fetch_minimax_coding_plan(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """移植 minimax.py 的 remains 解析；按 API_URL 选国内/国际 host。"""
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    if not api_key:
        return None
    api_url = str((config or {}).get("API_URL", "") or "").lower()
    host = "www.minimax.io" if "minimax.io" in api_url else "www.minimaxi.com"
    url = f"https://{host}/v1/api/openplatform/coding_plan/remains"
    status, data = http_json(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": _MINIMAX_UA,
            "Accept": "application/json, text/plain, */*",
        },
    )
    if status != 200 or not isinstance(data, dict):
        return None
    if (data.get("base_resp") or {}).get("status_code", -1) != 0:
        return None
    model_remains = data.get("model_remains") or []
    if not isinstance(model_remains, list):
        return None
    result: Dict[str, Optional[Dict[str, Any]]] = {"rolling": None, "weekly": None, "monthly": None}
    for item in model_remains:
        if not isinstance(item, dict):
            continue
        if item.get("model_name") != "general":
            continue
        if item.get("current_interval_status", 3) == 1:
            remaining_pct = _num(item.get("current_interval_remaining_percent"))
            reset_sec = max(0, int((_num(item.get("remains_time")) or 0) / 1000))
            if remaining_pct is not None and reset_sec > 0:
                result["rolling"] = {
                    "percent": _clamp_pct(100 - remaining_pct),
                    "reset_sec": reset_sec,
                }
        if item.get("current_weekly_status", 3) == 1:
            weekly_remaining_pct = _num(item.get("current_weekly_remaining_percent"))
            weekly_reset_sec = max(0, int((_num(item.get("weekly_remains_time")) or 0) / 1000))
            if weekly_remaining_pct is not None and weekly_reset_sec > 0:
                result["weekly"] = {
                    "percent": _clamp_pct(100 - weekly_remaining_pct),
                    "reset_sec": weekly_reset_sec,
                }
        break
    if any(v is not None for v in result.values()):
        return result
    return None
