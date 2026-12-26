# -*- coding: utf-8 -*-
"""上下文超线时只投递一份交接指令。优先定向注入当前轮，失败才返回钩子正文。"""

import json
import time
from pathlib import Path
from threading import Lock

_ACTIVE_TTL_S = 600
_MARKER_LOCK = Lock()

_HINT = (
    "【上下文交接】当前上下文已用 {ratio:.1%}，超过阈值 {threshold:.0%}。\n"
    "请立即调用一次 update_handoff，传 switch=true，按六节写完整工作记录，正文不限字数。"
    "保留用户约束、执行回执、失败位置及下一步。不要调用其他工具，成功后立即收尾。"
)


def _active_dir() -> Path | None:
    """防重入标记目录；storage.data_dir 不可用时返回 None"""
    from app.plugins.sdk import caps_for

    getter = caps_for("storage.data_dir")
    if getter is None:
        return None
    try:
        base = getter() if callable(getter) else getter
    except Exception:
        return None
    if not base:
        return None
    return Path(str(base)) / "plugin_data" / "system-handoff" / "active"


def _marker_key(context: dict) -> str:
    """防重入键按会话隔离。"""
    key = str((context or {}).get("session_id") or "").strip()
    # 键要当文件名用：会话 id 理论上安全，但外部来源不做假设，非法字符一律替换
    return "".join(c if (c.isalnum() or c in "._-") else "_" for c in key)


def _is_active(base: Path | None, key: str) -> bool:
    if base is None or not key:
        return False
    path = base / f"{key}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ts = float((data or {}).get("ts") or 0)
    except Exception:
        return False
    if time.time() - ts < _ACTIVE_TTL_S:
        return True
    # 过期标记就地清掉，避免目录长期堆积
    try:
        path.unlink()
    except Exception:
        pass
    return False


def _mark_active(base: Path | None, key: str) -> bool:
    if base is None or not key:
        return False
    try:
        base.mkdir(parents=True, exist_ok=True)
        (base / f"{key}.json").write_text(
            json.dumps({"ts": time.time(), "stage": "prompting"}, ensure_ascii=False),
            encoding="utf-8",
        )
        return True
    except OSError:
        return False


def hook(event: str, context: dict, threshold: float = 0.7) -> str:
    """返回空串表示已投递或无需交接，非空由当前工具执行器注入。"""
    context = context or {}
    if not str(context.get("session_id") or "").strip() or context.get("tool_name_native") == "update_handoff":
        return ""
    # 子智能体不参与：交接是会话级动作，触发只会污染父会话的交接文档
    if str(context.get("current_role") or "") == "subagent" or context.get("is_subagent_call"):
        return ""
    try:
        total = int(context.get("token_count") or 0)
        limit = int(context.get("token_limit") or 0)
    except Exception:
        return ""
    if total <= 0 or limit <= 0:
        return ""
    # 设置页是阈值的单一配置入口。保留 hook query 值作为旧配置的最后兜底。
    try:
        from app.plugins.sdk import caps_for

        read_config = caps_for("plugin.config.read")
        configured = read_config("handoff_threshold_percent", None) if read_config else None
        if configured not in (None, ""):
            threshold = max(0.50, min(0.99, float(configured) / 100.0))
    except Exception:
        threshold = max(0.50, min(0.99, float(threshold)))
    ratio = total / limit
    if ratio < threshold:
        # 接近阈值时留一条痕迹，否则 hook 静默返回、无法判断它是否在工作
        if ratio >= threshold * 0.8:
            try:
                from loguru import logger

                logger.debug(f"[handoff] 上下文 {ratio:.1%}，未到阈值 {threshold:.0%}")
            except Exception:
                pass
        return ""

    # 主 worker 优先传本次请求的投影或服务端用量，其他调用方回退到圆环快照。
    key = _marker_key(context)
    base = _active_dir()
    with _MARKER_LOCK:
        if _is_active(base, key):
            return ""
        if not _mark_active(base, key):
            # 存储不可用时无法可靠防重，也无法保证接下来能写交接文档。
            return ""

    wid = str(context.get("window_id") or "").strip()
    sid = str(context["session_id"]).strip()
    hint = _HINT.format(ratio=ratio, threshold=threshold)
    # 忙时使用宿主已有的定向 hook 队列。不能再排一次轮末 send，否则旧会话会再写一次交接。
    # 无窗口归属时只用调用方的返回通道，不回退到当前前台窗口。
    if wid:
        from app.plugins.sdk import caps_for

        try:
            send = caps_for("session.send")
            if callable(send) and send(
                hint,
                ephemeral=True,
                mode="hook",
                hook_event="PostToolUse",
                window_id=wid,
                expected_session_id=sid,
            ):
                return ""
        except Exception:
            pass
    return hint
