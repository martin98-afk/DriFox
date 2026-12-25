# -*- coding: utf-8 -*-
"""只接收宿主为本次目标会话直接提供的交接正文。"""

from pathlib import Path

_PREFIX = """另一个语言模型此前在处理同一个任务，留下了这份交接文档。它使用的工具与你共享，
已完成的工作不需要重做。基于下面的交接继续推进；交接里写明的用户偏好与约束同样对你有效。
从「剩余任务与下一步」的第一项开始执行，不要复述交接内容；交接里没有可执行任务时，
直接说明情况并停下等用户指示。

"""


def _data_dir():
    """插件数据根目录；storage.data_dir 不可用时返回 None"""
    from app.plugins.sdk import caps_for

    getter = caps_for("storage.data_dir")
    if getter is None:
        return None
    try:
        base = getter() if callable(getter) else getter
    except Exception:
        return None
    return Path(str(base)) if base else None


def _clear_active(source_session_id: str = ""):
    """清除源会话的自动交接防重入标记。"""
    sid = str(source_session_id or "").strip()
    base = _data_dir()
    if base is not None and sid and Path(sid).name == sid:
        try:
            (base / "plugin_data" / "system-handoff" / "active" / f"{sid}.json").unlink()
        except Exception:
            pass


def hook(event: str, context: dict) -> str:
    """宿主只在交接新建时写入目标 ID，普通 SessionStart 不读取任何交接文件。"""
    pending = context.get("handoff")
    if not isinstance(pending, dict) or not context.get("session_id"):
        return ""
    if pending.get("target_session_id") != context["session_id"]:
        return ""
    source = str(pending.get("source_session_id") or "")
    content = str(pending.get("content") or "").strip()
    if not source or not content or source == context["session_id"]:
        return ""
    _clear_active(source)
    tail = f"\n\n（源会话 ID：{source}，可在历史面板回查原始对话）" if source else ""
    return _PREFIX + content + tail
