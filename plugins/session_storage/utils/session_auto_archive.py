# -*- coding: utf-8 -*-
"""闲置会话自动归档：天数解析与候选筛选（纯函数，不依赖 Qt / 存储层）。

规则对齐 codefox 的会话自动归档，但按 DriFox 的数据模型调整：
- 只按「最后一条消息时间」（last_time，缺失回退 saved_at）判断闲置；
  无法解析时间的记录保守跳过，不归档。
- 跳过：置顶、空会话（message_count <= 0）、团队会话（team_run_id 非空，
  恢复/合并依赖库内记录）、运行中会话（streaming_ids）、当前打开的会话
  （exclude_ids，由窗口层传入）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

# 配置取值（OptionsConfigItem 字符串值）与天数
AUTO_ARCHIVE_DAY_OPTIONS = ("off", "7", "14", "30")
AUTO_ARCHIVE_DEFAULT = "off"


def resolve_auto_archive_days(value: Any) -> Optional[int]:
    """把配置值解析为闲置天数；``off`` 或非法值返回 None（不启用）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        text = value.strip().lower()
        if not text or text == "off":
            return None
        try:
            days = int(text)
        except ValueError:
            return None
        return days if days > 0 else None
    return None


def parse_activity_time(value: Any) -> Optional[float]:
    """解析会话活动时间字符串 → epoch 秒；解析失败返回 None（保守不归档）。

    兼容 DriFox 本地时间格式 ``YYYY-MM-DD HH:MM:SS`` 与 ISO-8601（``T`` 分隔、
    可带毫秒/时区后缀）。无时区的时间按本地时区解释（与 datetime.now() 同源）。
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    iso = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        dt = None
    if dt is None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text[:19], fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    try:
        return dt.timestamp()
    except (OSError, OverflowError, ValueError):
        return None


def select_auto_archive_sessions(
    sessions: Iterable[Dict[str, Any]],
    *,
    now: float,
    days: int,
    exclude_ids: Optional[Iterable[str]] = None,
    streaming_ids: Optional[Iterable[str]] = None,
) -> List[str]:
    """筛出超过 ``days`` 天无活动、可自动归档的会话 id 列表（保持输入顺序）。"""
    if not days or days <= 0:
        return []
    cutoff = now - days * 86400
    exclude = {str(sid) for sid in (exclude_ids or ()) if sid}
    streaming = {str(sid) for sid in (streaming_ids or ()) if sid}
    candidates: List[str] = []
    for session in sessions:
        if not isinstance(session, dict):
            continue
        sid = str(session.get("session_id") or "")
        if not sid or sid in exclude or sid in streaming:
            continue
        if session.get("pinned"):
            continue
        if session.get("team_run_id"):
            continue  # 团队会话不自动归档
        try:
            message_count = int(session.get("message_count") or 0)
        except (TypeError, ValueError):
            message_count = 0
        if message_count <= 0:
            continue
        activity = parse_activity_time(session.get("last_time") or session.get("saved_at"))
        if activity is None:
            continue
        if activity < cutoff:
            candidates.append(sid)
    return candidates
