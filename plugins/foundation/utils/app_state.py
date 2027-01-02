# -*- coding: utf-8 -*-
"""应用临时状态存储（app_state.json）

存放「上次状态」类数据（上次所在项目、上次欢迎 tab、工作区树折叠态）。
这些值只描述「上一次会话停在哪」，不是用户偏好，与系统配置（app.config）分离：
不进入设置界面、不参与云端配置同步、不污染用户手改的配置文件。

存储位置：<app_data_dir>/cache/app_state.json（与 commands_cache.json 同目录同模式）。
迁移：state 文件不存在时，从旧 app.config 对应字段一次性迁入（幂等）。
"""

from copy import deepcopy
import json
import threading
from typing import Any, Optional

from loguru import logger

from .app_paths import get_app_data_dir
from .file_transaction import exclusive, replace_bytes, stamp

_lock = threading.Lock()
_writes = threading.Lock()
_cache: Optional[dict] = None

# 旧 app.config 字段迁移表：state key → (group, name)
_MIGRATE_FROM_CONFIG = {
    "current_project": ("Session", "CurrentProject"),
    "welcome_plugin_tab": ("UI", "WelcomePluginTab"),
    "workspace_tree_expansion": ("UI", "WorkspaceTreeExpansion"),
}


def _state_file():
    return get_app_data_dir() / "cache" / "app_state.json"


_UNREAD = object()
_version = _UNREAD
_pending: dict = {}
_submit = None


def _read(path):
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("app_state.json 需要对象")
    return data


def _load_locked() -> dict:
    global _cache, _version
    path = _state_file()
    try:
        version = stamp(path)
        if _cache is not None and _version == version:
            return _cache
        data = _read(path)
    except (OSError, ValueError) as exc:
        # 未能读取不意味着没有待保存内容。下次访问重试，同时保留最近一次可用的值。
        _version = _UNREAD
        logger.warning(f"[AppState] 读取失败，保留未保存的状态: {exc}")
        return {**(_cache or {}), **_pending}
    if version is None and _submit is None:
        _migrate_from_config_locked(data)
    _cache = {**data, **_pending}
    _version = version
    return _cache


def _migrate_from_config_locked(data: dict) -> None:
    """state 文件不存在时，从旧 app.config 一次性迁入（文件已存在则跳过）"""
    if _state_file().exists():
        return
    try:
        config_file = get_app_data_dir() / "app.config"
        if not config_file.exists():
            return
        old = json.loads(config_file.read_text(encoding="utf-8"))
        changed = False
        for key, (group, name) in _MIGRATE_FROM_CONFIG.items():
            if key in data:
                continue
            try:
                value = (old.get(group) or {}).get(name)
            except Exception:  # noqa: BLE001
                value = None
            if value is not None:
                data[key] = value
                changed = True
        if changed:
            _commit(data, migrate=True)
            logger.info("[AppState] 已从 app.config 迁移上次状态字段")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[AppState] 旧配置迁移失败（忽略）: {e}")


def _commit(changes: dict, *, migrate=False):
    """桌面由主进程提交。独立 CLI 也必须锁内读取最新文件，只合并本次的键。"""
    path = _state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(path.with_suffix(".lock")):
        data = _read(path)
        if migrate and path.exists():
            return
        data.update(changes)
        replace_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode())


def get(key: str, default: Any = None) -> Any:
    with _lock:
        return deepcopy(_load_locked().get(key, default))


def set(key: str, value: Any, save: bool = True) -> None:
    """save=False 累积本地修改，下一次保存一并提交。跨进程调用期间不持有缓存锁。"""
    with _writes:
        _set(key, value, save)


def _set(key, value, save):
    global _version
    with _lock:
        data = _load_locked()
        previous = data.get(key)
        if key not in data or type(previous) is not type(value) or previous != value:
            data[key] = _pending[key] = deepcopy(value)
        if not save or not _pending:
            return
        changes = _pending.copy()
    if _submit is not None:
        _submit(changes)
    else:
        _commit(changes)
    with _lock:
        _pending.clear()
        # None 是文件确实不存在的版本，不能拿它代表刚刚写完后尚未确认的版本。
        _version = _UNREAD


_DEFAULT_PROJECT = "默认项目"


def last_project() -> str:
    """恢复桌面上次选择，不改变任何窗口的会话绑定。"""
    name = get("current_project")
    return name if isinstance(name, str) and name else _DEFAULT_PROJECT


def remember_project(name: str) -> None:
    set("current_project", name)


def project_renamed(old: str, new: str) -> None:
    """只跟随被改名的选择，避免覆盖另一窗口最近选择的项目。"""
    with _writes:
        if old != new and get("current_project", "") == old:
            _set("current_project", new, True)


def project_removed(removed: str, active: str) -> str | None:
    """归档或删除成功后，只有受影响的窗口需要切回默认项目。"""
    if removed != active:
        return None
    remember_project(_DEFAULT_PROJECT)
    return _DEFAULT_PROJECT
