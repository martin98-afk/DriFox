"""主对话运行时端口。一次推理只允许消费一次，审批及会话状态始终归宿主。"""

from collections.abc import Callable
from dataclasses import dataclass
from threading import get_ident
from typing import Literal, Protocol


@dataclass(frozen=True, slots=True)
class AgentStep:
    kind: Literal["retry", "answer", "tools"]
    calls: tuple[tuple[str, str], ...] = ()
    usage: dict | None = None
    context_tokens: int = 0


class AgentTurn:
    """只在当前工作线程的本次 run() 内有效，不向运行时提供凭据或裸工具执行器。"""

    def __init__(
        self,
        session_id: str,
        infer: Callable[[], AgentStep | None],
        execute_tools: Callable[[], bool | None],
        finish: Callable[[], bool | None],
        cancelled: Callable[[], bool],
        *,
        temporary: bool = False,
        turn_id: str = "",
    ):
        self.session_id = session_id
        self.temporary = temporary
        self.turn_id = turn_id
        self.audit = None
        self._infer = infer
        self._execute_tools = execute_tools
        self._finish = finish
        self._cancelled = cancelled
        self._next = "infer"
        self._owner = get_ident()
        self.steps = 0
        self.failure = ""

    @property
    def cancelled(self) -> bool:
        return self._cancelled()

    @property
    def done(self) -> bool:
        return self._next == "done"

    def _take(self, action: str) -> None:
        if get_ident() != self._owner:
            raise RuntimeError("只能在当前工作线程驱动对话")
        if self._next != action:
            raise RuntimeError(f"本轮应执行 {self._next}，无法调用 {action}")
        self._next = "busy"

    def bind_audit(self, audit) -> None:
        """在首次推理前绑定本轮的上下文、工具审批及结果观察器。"""
        if get_ident() != self._owner or self.steps or self._next != "infer" or self.audit is not None:
            raise RuntimeError("本回合已经开始或已绑定审计")
        self.audit = audit

    def infer(self) -> AgentStep | None:
        self._take("infer")
        step = self._infer()
        self.steps += 1
        self._next = "done" if step is None else "infer" if step.kind == "retry" else step.kind
        return step

    def execute_tools(self) -> bool:
        """提交本次推理请求的原始工具批次。返回是否需要下一轮推理。"""
        self._take("tools")
        self._next = "infer" if self._execute_tools() else "done"
        return not self.done

    def finish(self) -> bool:
        """提交原始回复。Stop 钩子或排队的消息可要求续轮。"""
        self._take("answer")
        self._next = "infer" if self._finish() else "done"
        return not self.done

    def close(self) -> None:
        # 防止插件保留 turn 时连带保留整段上下文、工具执行器和上个窗口。
        self._next = "done"
        self._infer = lambda: None
        self._execute_tools = self._finish = lambda: False
        self._cancelled = lambda: True
        self.audit = None


class AgentRuntime(Protocol):
    id: str
    label: str

    def run(self, turn: AgentTurn) -> None: ...
