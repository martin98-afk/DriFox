"""主代理运行时按发送时的会话选择绑定，插件换代只影响后续回合。"""

import re
import threading
from typing import ClassVar

from drifox_zero import turns
from loguru import logger

from ..contracts.agent_runtime import AgentRuntime, AgentTurn
from ..dependencies import base_settings, extensions_components


class BuiltinRuntime:
    id = "builtin"
    label = "DriFox 内置"

    @staticmethod
    def run(turn: AgentTurn) -> None:
        while not turn.cancelled:
            step = turn.infer()
            if step is None:
                return
            if step.kind == "tools":
                if not turn.execute_tools():
                    return
            elif step.kind == "answer" and not turn.finish():
                return


BUILTIN = BuiltinRuntime()


class AgentRuntimeRegistry:
    reload_fields = ("_drivers",)
    _instance: ClassVar["AgentRuntimeRegistry | None"] = None
    _instance_lock = threading.Lock()

    def __init__(self):
        self._lock = threading.Lock()
        self._drivers: dict[str, tuple[AgentRuntime, str]] = {}

    @classmethod
    def get_instance(cls) -> "AgentRuntimeRegistry":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def register(self, runtime: AgentRuntime, source: str = "") -> None:
        if runtime.id == BUILTIN.id or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", runtime.id):
            raise ValueError(f"非法或保留的运行时标识 {runtime.id!r}")
        if not callable(runtime.run) or not isinstance(runtime.label, str) or not runtime.label.strip():
            raise ValueError("运行时必须声明 label 和 run(turn)")
        with self._lock:
            self._drivers[runtime.id] = (runtime, source)

    def unregister_source(self, source: str) -> None:
        with self._lock:
            self._drivers = {k: v for k, v in self._drivers.items() if v[1] != source}

    @turns.reader
    def drivers(self) -> dict[str, AgentRuntime]:
        with self._lock:
            return {BUILTIN.id: BUILTIN, **{k: v[0] for k, v in self._drivers.items()}}


def _available() -> dict[str, AgentRuntime]:
    try:
        extensions_components.warmup_component("agent_runtimes", wait_done=True)
    except KeyError as exc:
        # 旧扩展宿主还没有 agent_runtimes 组件，保留用户选择供下一次加载。
        logger.warning(f"[AgentRuntime] 运行时组件不可用，暂用内置运行时: {exc}")
        return {BUILTIN.id: BUILTIN}
    return AgentRuntimeRegistry.get_instance().drivers()


def runtime_options() -> list[dict[str, str]]:
    return [{"value": driver.id, "label": driver.label} for driver in _available().values()]


def resolve_runtime(session, *, override: str = "") -> AgentRuntime:
    meta = getattr(session, "metadata", None)
    selected = override or (meta.get("agent_runtime") if isinstance(meta, dict) else None)
    if not selected:
        # 基础服务可能因新增配置项需要重新装载，旧版没有这个设置。
        setting = getattr(base_settings(), "llm_agent_runtime", None)
        selected = (setting.value or setting.defaultValue) if setting is not None else BUILTIN.id
    if not selected or selected == BUILTIN.id:
        return BUILTIN
    if isinstance(selected, str):
        driver = _available().get(selected)
        if driver is not None:
            return driver
    logger.warning(f"[AgentRuntime] {selected!r} 未加载，本轮使用内置运行时")
    return BUILTIN
