"""主代理运行时按发送时的会话选择绑定，插件换代只影响后续回合。"""

import re
import threading
from typing import ClassVar

from drifox_zero import turns
from loguru import logger

from ..contracts.agent_runtime import SessionRuntimeProvider
from ..dependencies import base_settings, extensions_components


def _configured_runtime(*, default_only: bool = False) -> str:
    # 分批热更新时，旧配置可能还没有此项或默认值。只在此时沿用旧版约定。
    setting = getattr(base_settings(), "llm_agent_runtime", None)
    if not default_only:
        value = getattr(setting, "value", None)
        if isinstance(value, str) and value and value != "builtin":
            return value
    default = getattr(setting, "defaultValue", None)
    return default if isinstance(default, str) and default and default != "builtin" else "fox-runtime"


class AgentRuntimeRegistry:
    reload_fields = ("_drivers",)
    _instance: ClassVar["AgentRuntimeRegistry | None"] = None
    _instance_lock = threading.Lock()

    def __init__(self):
        self._lock = threading.Lock()
        self._drivers: dict[str, tuple[SessionRuntimeProvider, str]] = {}

    @classmethod
    def get_instance(cls) -> "AgentRuntimeRegistry":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def register(self, runtime: SessionRuntimeProvider, source: str = "") -> None:
        if runtime.id == "builtin" or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", runtime.id):
            raise ValueError(f"非法或保留的运行时标识 {runtime.id!r}")
        label = getattr(runtime, "label", None)
        if not callable(getattr(runtime, "create_session", None)) or not (isinstance(label, str) and label.strip()):
            raise ValueError("运行时必须声明 label 和 create_session(config, services)")
        with self._lock:
            self._drivers[runtime.id] = (runtime, source)

    def unregister_source(self, source: str) -> None:
        with self._lock:
            self._drivers = {k: v for k, v in self._drivers.items() if v[1] != source}

    @turns.reader
    def drivers(self) -> dict[str, SessionRuntimeProvider]:
        with self._lock:
            return {k: v[0] for k, v in self._drivers.items()}


def _available() -> dict[str, SessionRuntimeProvider]:
    try:
        extensions_components.warmup_component("agent_runtimes", wait_done=True)
    except KeyError as exc:
        logger.warning(f"[AgentRuntime] 运行时组件未就绪: {exc}")
    return AgentRuntimeRegistry.get_instance().drivers()


def normalize_id(value, *, global_choice=False) -> str:
    choice = value if isinstance(value, str) else ""
    if choice == "builtin" or (global_choice and not choice):
        return _configured_runtime(default_only=True)
    return choice


def session_choice(metadata) -> str:
    return normalize_id(metadata.get("agent_runtime")) if isinstance(metadata, dict) else ""


def runtime_options() -> list[dict[str, str]]:
    return [{"value": driver.id, "label": driver.label} for driver in _available().values()]


def selection(global_id, metadata=None) -> dict:
    """供设置、会话和其他前端共用。保留缺席插件的选择，但不允许新选它。"""
    labels = {row["value"]: row["label"] for row in runtime_options()}
    global_id = normalize_id(global_id, global_choice=True)
    fallback = labels.get(_configured_runtime(default_only=True))
    missing = f"运行时不可用 · 暂用{fallback}" if fallback else "运行时不可用"
    value = global_id
    if metadata is not None:
        value = session_choice(metadata)
        labels = {"": f"跟随全局 · {labels.get(global_id, missing)}", **labels}
    if value not in labels:
        labels[value] = missing
    return {"value": value, "labels": labels}


def selectable(value) -> bool:
    return isinstance(value, str) and value in _available()


def inherit(metadata, choice, *, replace=False) -> None:
    if not isinstance(metadata, dict):
        return
    selected = normalize_id(choice)
    if selected:
        metadata["agent_runtime"] = selected
    elif replace:
        metadata.pop("agent_runtime", None)


def set_session_choice(session, session_id: str, value: str) -> bool:
    if not session_id or getattr(session, "session_id", None) != session_id:
        return False
    if value != "" and not selectable(value):
        raise ValueError("运行时不可用")
    if session_choice(session.metadata) == value:
        return False
    inherit(session.metadata, value, replace=True)
    return True


def team_choice(manager, backend, run_id: str, origin: str = "") -> str:
    if not run_id:
        return ""
    try:
        source = origin or manager.get_leader_window_id(run_id=run_id) or manager.origin_session(run_id)
        session = backend.get_current_session(source) if source else None
        return session_choice(getattr(session, "metadata", None))
    except AttributeError, KeyError, TypeError:
        return ""


def resolve_runtime(session, *, override: str = "") -> SessionRuntimeProvider:
    selected = normalize_id(override) or session_choice(getattr(session, "metadata", None)) or _configured_runtime()
    drivers = _available()
    if selected in drivers:
        return drivers[selected]
    default = _configured_runtime(default_only=True)
    if default in drivers:
        logger.warning(f"[AgentRuntime] {selected!r} 未加载，本轮使用 {default}")
        return drivers[default]
    label = selected.replace("-", " ").title()
    raise RuntimeError(f"运行时 {label} ({selected}) 未加载，请选择可用的运行时插件")
