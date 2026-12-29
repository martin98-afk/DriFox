"""保持主对话协议原样。Fox 驱动推理和工具轮次，原始数据与审批只由宿主处理。"""

import asyncio
import sqlite3
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Lock

import orjson

from drifox_zero.sdk import AgentTurn, caps_for
from fox_runtime import AgentEngine, AssistantResponse, RunStatus, ToolCall
from fox_runtime.adaptive import AdaptiveAudit, DelegatedLease
from fox_runtime.governance import RunJournal
from fox_runtime.hooks import HookRegistry
from fox_runtime.observations import NATIVE, observe
from loguru import logger


_archive_lock = Lock()
_archives: dict[Path, tuple[RunJournal, int]] = {}


@contextmanager
def _archive(path: Path):
    """仅并发回合共享同一连接。最后一个回合结束即释放 SQLite、WAL 和共享内存句柄。"""
    with _archive_lock:
        entry = _archives.get(path)
        if entry is None:
            journal, users = RunJournal(path, encode=orjson.dumps), 0
        else:
            journal, users = entry
        _archives[path] = journal, users + 1
    try:
        yield journal
    finally:
        with _archive_lock:
            _, users = _archives[path]
            if users > 1:
                _archives[path] = journal, users - 1
            else:
                del _archives[path]
                try:
                    journal.close()
                except sqlite3.Error:
                    logger.warning("[Fox Runtime] 审计库关闭失败")


class _BoundTurn:
    def __init__(self, turn: AgentTurn, audit):
        self.turn = turn
        self.audit = audit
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
        self.audit.usage(step.usage or {})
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
    description = "主对话、工具租约、证据验收与本地执行策略学习"
    delegate = staticmethod(DelegatedLease)

    def run(self, turn: AgentTurn) -> None:
        with ExitStack() as stack:
            journal, parent = None, ""
            if turn.session_id and not turn.temporary:
                try:
                    getter = caps_for("storage.data_dir", surface="tool") if callable(caps_for) else None
                    directory = getter() if callable(getter) else getter
                    if isinstance(directory, (str, Path)) and directory:
                        path = Path(directory) / "plugin_data" / self.id / "runs.sqlite3"
                        journal = stack.enter_context(_archive(path))
                        parent = journal.previous(turn.session_id)
                    else:
                        logger.debug("[Fox Runtime] 未提供持久化目录，本轮只保留内存审计")
                except OSError, sqlite3.Error:
                    logger.warning("[Fox Runtime] 无法打开审计库，本轮只保留内存审计")
            audit = AdaptiveAudit(turn.session_id, turn.turn_id, parent, journal)
            self._run_bound(turn, audit, journal)

    def run_child(self, turn: AgentTurn, grant: DelegatedLease) -> None:
        audit = grant.bind(turn.session_id, turn.turn_id)
        self._run_bound(turn, audit, child=True)

    def _run_bound(self, turn, audit, journal=None, *, child=False):
        turn.bind_audit(audit)
        if turn.session_id and not turn.temporary:
            try:
                describe = caps_for("service.fox-runtime:describe", surface="ui") if callable(caps_for) else None
                if callable(describe) and (info := describe()) and isinstance(info, dict):
                    observe(info["generation"], audit, child)
            except Exception:
                logger.debug("[Fox Runtime] 只读服务不可用，继续驱动本轮")

        port = _BoundTurn(turn, audit)
        status = "failed"
        try:
            result = port.drive(self._drive(port, child))
            status = result.status.value
        finally:
            audit.finish(status)
            if journal and audit.run_id:
                try:
                    journal.put(audit.export(native=True))
                except OSError, sqlite3.Error, TypeError, ValueError:
                    logger.warning("[Fox Runtime] 审计写入失败，原会话结算不受影响")
        if turn.failure:
            # 宿主已发送错误终态。禁止重复结算或降级重跑。
            return
        if result.status is RunStatus.CANCELLED and turn.cancelled:
            return
        if not result.ok:
            raise RuntimeError(result.error or result.status.value)
        logger.debug("[Fox Runtime] run={} steps={} audits={}", result.run_id, result.steps, len(result.audits))

    @staticmethod
    async def _drive(port, child):
        def record(ctx):
            name = ctx.event.value
            if name == "run_error" and ctx.payload.get("status") == "cancelled":
                name = "run_cancelled"
            if child and name == "run_start":
                port.audit.hook("delegation_start")
            port.audit.hook(name)
            if child and name in ("run_end", "run_error", "run_cancelled"):
                port.audit.hook("delegation_end")

        hooks = HookRegistry()
        for event in NATIVE:
            hooks.register(event, record, source="fox-runtime")

        # 轮数与总时限由宿主统一执行，不引入独立引擎默认的 32 步上限。
        engine = AgentEngine(
            model=port,
            bound_turn=port,
            hooks=hooks,
            max_steps=sys.maxsize,
            agent_id=port.audit.agent_id or "fox-runtime",
        )
        session = await engine.create_session(port.turn.session_id or "ephemeral")
        return await engine.run(session, on_event=port.audit.event, parent_run_id=port.audit.parent)


def register(registry):
    registry.register(FoxRuntime())
