"""保持主对话协议原样。Fox 驱动推理和工具轮次，原始数据与审批只由宿主处理。"""

import asyncio
import sys

from drifox_zero.sdk import AgentTurn
from fox_runtime import AgentEngine, AssistantResponse, RunStatus, ToolCall
from loguru import logger


class _BoundTurn:
    def __init__(self, turn: AgentTurn):
        self.turn = turn
        self.pending = None

    @property
    def failure(self):
        return self.turn.failure

    async def _host(self, operation):
        # 在 Fox 协程之外、原工作线程内执行同步端口。工具可自行 asyncio.run，
        # 并继承本轮的线程局部状态、取消信号与插件版本。
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.pending = operation, future
        loop.stop()
        return await future

    def drive(self, coroutine):
        with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
            loop = runner.get_loop()
            task = loop.create_task(coroutine)
            task.add_done_callback(lambda _: loop.stop())
            while not task.done():
                loop.run_forever()
                if self.pending is None:
                    continue
                operation, future = self.pending
                self.pending = None
                try:
                    value = operation()
                except Exception as exc:
                    future.set_exception(exc)
                else:
                    future.set_result(value)
            return task.result()

    @property
    def cancelled(self):
        return self.turn.cancelled

    async def complete(self, request, *, cancel_event):
        step = await self._host(self.turn.infer)
        if step is None:
            if self.cancelled:
                cancel_event.set()
            return AssistantResponse(metadata={"action": "done"})
        return AssistantResponse(
            tool_calls=[ToolCall(call_id, name) for call_id, name in step.calls],
            usage=step.usage or {},
            metadata={"action": step.kind, "context_tokens": step.context_tokens},
        )

    def execute_tools(self):
        return self._host(self.turn.execute_tools)

    def finish(self):
        return self._host(self.turn.finish)


class FoxRuntime:
    id = "fox-runtime"
    label = "Fox Runtime"
    description = "主智能体循环、运行事件及逐轮上下文用量"

    def run(self, turn: AgentTurn) -> None:
        port = _BoundTurn(turn)
        result = port.drive(self._drive(port))
        if turn.failure:
            # 宿主已发送错误终态。禁止重复结算或降级重跑。
            return
        if result.status is RunStatus.CANCELLED and turn.cancelled:
            return
        if not result.ok:
            raise RuntimeError(result.error or result.status.value)
        logger.debug("[Fox Runtime] run={} steps={} audits={}", result.run_id, result.steps, len(result.audits))

    @staticmethod
    async def _drive(port):
        # 轮数与总时限由宿主统一执行，不引入独立引擎默认的 32 步上限。
        engine = AgentEngine(model=port, bound_turn=port, max_steps=sys.maxsize, agent_id="fox-runtime")
        session = await engine.create_session(port.turn.session_id or "ephemeral")
        return await engine.run(session)


def register(registry):
    registry.register(FoxRuntime())
