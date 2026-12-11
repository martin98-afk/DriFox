# -*- coding: utf-8 -*-
"""独立工作树会话级开关状态

UI（欢迎页复选框）写入，hook（UserPromptSubmit）读取并推进阶段。
两侧分属不同模块加载路径（UI 走插件包，hook 走独立文件加载），
故状态落文件而非进程内变量：``<app_data>/plugin_data/worktree-manager/independent_worktree.json``。

结构::

    {"sessions": {"<session_id>": "pending" | "active"}}

阶段推进（由 hook 自愈，不需要模型配合写状态）：
- ``pending``：用户已勾选，尚未建树（cwd 不在工作树）
- ``active``：cwd 已落在工作树中，任务进行中
- 合并后模型切回主仓库 → hook 观察到 ``active`` 但 cwd 不在工作树 → 清标记

写入用「临时文件 + os.replace」原子替换；读失败一律按未开启处理——
状态丢失只会让模型不进入独立工作树，不会破坏仓库。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Dict

_LOCK = threading.RLock()
_FILE_NAME = "independent_worktree.json"

PHASE_PENDING = "pending"
PHASE_ACTIVE = "active"
_VALID_PHASES = (PHASE_PENDING, PHASE_ACTIVE)


def state_path() -> Path:
    """状态文件路径（每用户一份，随 plugin_data 迁移/备份）"""
    from app.plugins.sdk import get_app_data_dir

    return Path(get_app_data_dir()) / "plugin_data" / "worktree-manager" / _FILE_NAME


def _read_all() -> Dict[str, str]:
    try:
        raw = state_path().read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return {}
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, dict):
        return {}
    return {str(k): str(v) for k, v in sessions.items() if str(v) in _VALID_PHASES}


def _write_all(sessions: Dict[str, str]) -> bool:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 临时名带 pid：UI 侧与 hook 侧各持一份模块（互不共享 _LOCK），
        # 固定 .tmp 名会在并发写入时互相覆盖/撞车
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"sessions": sessions}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def phase(session_id: str) -> str:
    """该会话当前阶段；未开启返回空串"""
    sid = str(session_id or "")
    if not sid:
        return ""
    with _LOCK:
        return _read_all().get(sid, "")


def is_enabled(session_id: str) -> bool:
    """该会话是否处于独立工作树模式（任意阶段）"""
    return bool(phase(session_id))


def set_phase(session_id: str, new_phase: str) -> bool:
    """写入阶段；``new_phase`` 为空/非法值 = 清除该会话标记"""
    sid = str(session_id or "")
    if not sid:
        return False
    with _LOCK:
        sessions = _read_all()
        if new_phase in _VALID_PHASES:
            sessions[sid] = new_phase
        else:
            sessions.pop(sid, None)
        return _write_all(sessions)


def set_enabled(session_id: str, enabled: bool) -> bool:
    """UI 勾选入口：True→``pending``，False→清除"""
    return set_phase(session_id, PHASE_PENDING if enabled else "")


def clear(session_id: str) -> None:
    """任务完成后清除标记（等同 set_enabled(..., False)）"""
    set_enabled(session_id, False)
