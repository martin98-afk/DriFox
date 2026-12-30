"""会话运行时端口。执行任务由插件创建，宿主提供会话级服务。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RuntimeServices:
    """本轮有效的能力视图。插件按工具 ID 单次授权，宿主不接管模型或工具循环。"""

    emit: Callable[[dict], None]
    invoke: Callable[[str, str, dict], dict]
    authorize: Callable[[str, str, dict], dict]
    cancelled: Callable[[], bool]
    model_info: Callable[[], dict]
    complete: Callable[[list, list], dict]
    pending: Callable[[], list]
    close: Callable[[str], None]
    hook: Callable[[str, dict], dict]


class RuntimeSession(Protocol):
    def start(self) -> None: ...
    def interrupt(self) -> None: ...
    def dispose(self) -> None: ...


class SessionRuntimeProvider(Protocol):
    id: str
    label: str
    native_tools: tuple[str, ...]

    def create_session(self, config: dict, services: RuntimeServices) -> RuntimeSession: ...


AgentRuntime = SessionRuntimeProvider
