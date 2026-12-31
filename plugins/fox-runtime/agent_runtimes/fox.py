"""Fox 完整会话驱动。"""

import asyncio
import os
import sqlite3
import sys
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from threading import Lock

import orjson

from drifox_zero.sdk import caps_for
from fox_runtime import AgentEngine, AssistantResponse, ToolCall
from fox_runtime.adaptive import AdaptiveAudit, DelegatedLease
from fox_runtime.governance import RunJournal
from fox_runtime.hooks import HookRegistry
from fox_runtime.observations import NATIVE, observe
from fox_runtime.ports import run_sync
from loguru import logger


def _estimate_output(reply):
    """供应商未上报用量时只计可见的模型输出，不计消息历史、工具返回值或等待时间。"""
    size = 0
    for part in (reply.get("text"), reply.get("reasoning")):
        if isinstance(part, str):
            size += len(part.encode("utf-8", "replace"))
    for call in reply.get("calls") or ():
        try:
            # 计模型生成的函数名和参数，不计协议 ID、宿主元数据和执行结果。
            size += len(orjson.dumps({"name": call["name"], "arguments": call["arguments"]}))
        except (KeyError, TypeError):
            continue
    return (size + 3) // 4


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


def _journal(stack, session_id, temporary):
    journal, parent = None, ""
    if session_id and not temporary:
        try:
            getter = caps_for("storage.data_dir", surface="tool") if callable(caps_for) else None
            directory = getter() if callable(getter) else getter
            if isinstance(directory, (str, Path)) and directory:
                path = Path(directory) / "plugin_data" / "fox-runtime" / "runs.sqlite3"
                journal = stack.enter_context(_archive(path))
                parent = journal.previous(session_id)
            else:
                logger.debug("[Fox Runtime] 未提供持久化目录，本轮只保留内存审计")
        except OSError, sqlite3.Error:
            logger.warning("[Fox Runtime] 无法打开审计库，本轮只保留内存审计")
    return journal, parent


def _observe(audit, temporary, child, message_turn_id=None):
    if audit.session and not temporary:
        try:
            describe = caps_for("service.fox-runtime:describe", surface="ui") if callable(caps_for) else None
            if callable(describe) and (info := describe()) and isinstance(info, dict):
                return observe(info["generation"], audit, child, message_turn_id)
        except Exception:
            logger.debug("[Fox Runtime] 只读服务不可用，继续驱动本轮")


def _save(audit, journal, status, view=None):
    audit.finish(status)
    if journal and audit.run_id:
        try:
            journal.put(audit.export(native=True), metrics=(view.turn, view.metrics()) if view else None)
        except OSError, sqlite3.Error, TypeError, ValueError:
            logger.warning("[Fox Runtime] 审计写入失败，原会话结算不受影响")


class FoxSession:
    """插件拥有执行任务和智能体，宿主仅提供单次推理、外部工具和交互端口。"""

    from fox_runtime.inference import project

    project_messages = staticmethod(project)

    def __init__(self, config, services):
        from fox_runtime.inference import InferencePolicy

        self.inference_policy = InferencePolicy()
        self.config = config
        self.services = services
        self._loop = self._session = None
        self._native = {}
        self._details = {}
        self._batch_locks = {}
        self._repeated = None
        self._replays = 0
        self.audit = None

    def start(self):
        from contextvars import copy_context
        from threading import Thread

        context = copy_context()
        self.thread = Thread(target=context.run, args=(self._run,), name="FoxSession", daemon=True)
        self.thread.start()

    def interrupt(self):
        loop, session = self._loop, self._session
        if session and loop and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(session.cancel)
            except RuntimeError:
                pass

    def dispose(self):
        self.interrupt()

    def _run(self):
        error = ""
        try:
            with ExitStack() as stack:
                sid = self.config["session_id"]
                grant = self.config.get("grant")
                if grant is not None:
                    journal = None
                    self.audit = grant.bind(sid, self.config["turn_id"])
                else:
                    journal, parent = _journal(stack, sid, self.config["temporary"])
                    self.audit = AdaptiveAudit(sid, self.config["turn_id"], parent, journal)
                view = _observe(
                    self.audit, self.config["temporary"], grant is not None, self.config.get("message_turn_id")
                )
                self._end_turn = False
                status = "failed"
                try:
                    result = asyncio.run(self._drive())
                    status = result.status.value
                    if not result.ok and not self.services.cancelled():
                        error = result.error or status
                finally:
                    self._session = self._loop = None
                    _save(self.audit, journal, status, view)
        except Exception as exc:
            logger.exception("[Fox Runtime] 会话执行失败")
            error = str(exc) or type(exc).__name__
        finally:
            try:
                if error and not self.services.cancelled():
                    self.services.hook("PostAssistantMessage", {"error": error, "assistant_response": ""})
                if self.services.cancelled():
                    self.services.hook("Stop", {"reason": "cancelled"})
            finally:
                self.services.close(error)

    @staticmethod
    def _message(data):
        from fox_runtime import Message

        calls = []
        for raw in data.get("tool_calls") or ():
            fn = raw.get("function", raw)
            args = fn.get("arguments") or {}
            calls.append(ToolCall(raw["id"], fn["name"], orjson.loads(args) if isinstance(args, str) else args))
        extra = {k: v for k, v in data.items() if k not in ("role", "content", "tool_calls", "tool_call_id", "name")}
        return Message(
            data["role"],
            data.get("content", ""),
            name=data.get("name"),
            tool_call_id=data.get("tool_call_id"),
            tool_calls=calls,
            metadata=extra,
        )

    @staticmethod
    def _wire(msg):
        raw = msg.to_dict()
        raw.update(raw.pop("metadata", {}))
        if msg.role == "tool" and "is_error" in raw:
            raw["success"] = not raw.pop("is_error")
        if msg.tool_calls:
            raw["tool_calls"] = [
                dict(id=c.id, type="function", function=dict(name=c.name, arguments=orjson.dumps(c.arguments).decode()))
                for c in msg.tool_calls
            ]
        return raw

    async def complete(self, request, *, cancel_event):
        if self.services.cancelled():
            cancel_event.set()
            return AssistantResponse()
        if self._end_turn:
            return AssistantResponse()
        if self._replays >= 2:
            raise RuntimeError("[loop_stalled] 已连续拦截两次相同调用，请换方案后继续")
        self.services.hook("PreAssistantMessage", {})
        self.services.emit(dict(type="thinking"))
        pending = [self._message(m) for m in self.services.pending()]
        if pending:
            self._session.messages.extend(pending)
        messages = [self._wire(m) for m in [*request.messages, *pending]]
        reply = self.services.complete(messages, request.tools)
        while reply.pop("retry", False):
            if self.services.cancelled():
                cancel_event.set()
                return AssistantResponse()
            if reply.get("interjected") and (partial := reply.get("partial")):
                self.services.emit(dict(type="assistant", text=partial, calls=[]))
                self._session.messages.append(self._message(dict(role="assistant", content=partial)))
            self.services.hook("PreAssistantMessage", {})
            # 用户可以在请求准备、重试退避或验收期间插话。重发前必须取新输入，
            # 不复用上次请求的 messages，也不把让出重试当作一次模型失败。
            self._session.messages.extend(self._message(m) for m in self.services.pending())
            reply = self.services.complete([self._wire(m) for m in self._session.messages], request.tools)
        if reply.pop("redirect", False):
            self._repeated = reply.pop("previous_calls")
        replay = bool(self._repeated) and self._repeated == [(c["name"], c["arguments"]) for c in reply["calls"]]
        self._replays = self._replays + 1 if replay else 0
        if not replay:
            self._repeated = None
        # 独立使用本驱动的宿主可能没有统一模型计量，保留私有审计的缺省估算。
        completion = (reply.get("usage") or {}).get("completion_tokens")
        if type(completion) is int and completion > 0:
            reply.pop("estimated_output", None)
        elif "estimated_output" not in reply:
            reply["estimated_output"] = _estimate_output(reply)
        self.services.emit(dict(type="assistant", **reply))
        self.services.hook("PostAssistantMessage", {"assistant_response": reply["text"]})
        calls = [ToolCall.from_dict(c) for c in reply["calls"]]
        self._batch_locks.clear()
        # 独立记录本次模型计时，不把工具执行时间或运行时字段写入供应商 usage。
        self.audit.usage({
            **(reply.get("usage") or {}),
            "elapsed_ms": reply.get("elapsed_ms"),
            "ttft_ms": reply.get("ttft_ms"),
            "estimated_output": reply.get("estimated_output"),
        })
        metadata = {"reasoning_content": reply["reasoning"]} if reply.get("reasoning") else {}
        return AssistantResponse(reply["text"], calls, reply["usage"], metadata)

    def _target_lock(self, name, args):
        # 同一文件的读改写按模型顺序进入授权与执行，其他目标互不等待。
        if name == "question" or name in self.config.get("ordered_tools", ()):
            key = name
        elif name in ("read", "write", "edit", "multi_edit") and isinstance(path := args.get("path"), str):
            root = Path(self.config.get("cwd") or ".")
            key = (root / Path(os.path.expandvars(path)).expanduser()).resolve()
        else:
            return nullcontext()
        return self._batch_locks.setdefault(key, asyncio.Lock())

    def _bind(self, fn):
        from fox_runtime import ToolSpec

        name = fn["name"]
        native = self._native.get(name)

        async def execute(args, *, metadata, cancel_event):
            cid = metadata["call_id"]
            if self.services.cancelled():
                cancel_event.set()
                raise InterruptedError("已中止")
            if self._replays:
                raise RuntimeError("未执行重复调用，请换方案")
            before = self.services.hook("PreToolUse", {"id": cid})
            if reason := before.get("blocked"):
                raise PermissionError(reason)
            route = before.get("target", {})
            target = route.get("name", name)
            args = route.get("arguments", args)
            guard = self._target_lock(target, args) if metadata.get("parallel_batch") else nullcontext()
            async with guard:
                if self.services.cancelled() or cancel_event.is_set():
                    raise InterruptedError("已中止")
                impl = self._native.get(target)
                if impl:
                    approval = await run_sync(metadata, cancel_event, self.services.authorize, cid, target, args)
                    if not approval["ok"]:
                        raise PermissionError(approval["content"])
                    try:
                        metadata = dict(metadata, context=approval.get("context", {}))
                        value = await impl.execute(args, metadata=metadata, cancel_event=cancel_event)
                        result = {"ok": True, "content": value}
                    except Exception as exc:
                        result = {"ok": False, "content": str(exc)}
                else:
                    result = await run_sync(metadata, cancel_event, self.services.invoke, cid, target, args)
            after = self.services.hook("PostToolUse", {"id": cid, **result})
            if not result["ok"]:
                raise RuntimeError(result["content"])
            self._end_turn |= bool(result.get("end_turn"))
            return after.get("content", result["content"])

        return ToolSpec(
            name,
            fn.get("description", ""),
            fn.get("parameters", {"type": "object"}),
            execute,
            source="fox-runtime" if native else "drifox",
        )

    def _event(self, event):
        from fox_runtime import EventType

        # 执行许可由工具服务按实际目标记账，不能将引擎的初筛重复计为授权。
        if event.type not in (EventType.PERMISSION_REQUESTED, EventType.PERMISSION_RESOLVED):
            self.audit.event(event)
        if event.type == EventType.TOOL_COMPLETED:
            data = event.data
            self.services.emit(
                dict(
                    type="result",
                    id=data["call_id"],
                    text=data["content"],
                    ok=not data["is_error"],
                    details=self._details.pop(data["call_id"], {}),
                )
            )

    def _record_hook(self, ctx):
        name = ctx.event.value
        if self.config.get("grant") and name == "run_start":
            self.audit.hook("delegation_start")
        if name == "run_error" and self.services.cancelled():
            name = "run_cancelled"
        self.audit.hook(name)
        if self.config.get("grant") and name in ("run_end", "run_cancelled", "run_error"):
            self.audit.hook("delegation_end")

    def _record_result(self, metadata, result):
        self._details[metadata["call_id"]] = {
            k: v for k in ("diff", "image_data", "data") if (v := getattr(result, k, None))
        }

    async def _drive(self):
        from fox_runtime import ToolRegistry, create_coding_tools

        self._loop = asyncio.get_running_loop()
        cfg = self.config
        if cfg["native"]:
            tools = create_coding_tools(
                cfg["cwd"],
                names=cfg["native"],
                session_id=cfg["session_id"],
                cancelled=self.services.cancelled,
                state=cfg["state"],
                on_result=self._record_result,
            )
            self._native = {tool.name: tool for tool in tools}
        # 延迟工具支持按名称精确调用，不扩大模型看到的 schema 前缀。
        deferred = {name: self._bind({"name": name}) for name in cfg.get("deferred", ())}

        class SessionTools(ToolRegistry):
            def get(self, name):
                return super().get(name) or deferred.get(name)

        registry = SessionTools([self._bind(fn) for fn in cfg["tools"]])
        hooks = HookRegistry()
        for event in NATIVE:
            hooks.register(event, self._record_hook, source="fox-runtime")
        engine = AgentEngine(model=self, tools=registry, hooks=hooks, agent_id="fox-runtime", max_steps=sys.maxsize)
        self._session = await engine.create_session(cfg["session_id"] or "ephemeral")
        messages = cfg["messages"]
        stop_active = False
        while True:
            result = await engine.run(
                self._session,
                messages=[self._message(m) for m in messages],
                on_event=self._event,
                parent_run_id=self.audit.parent,
            )
            if not result.ok or self.services.cancelled():
                return result
            if not stop_active:
                self.services.hook(
                    "Stop",
                    {
                        "reason": "completed",
                        "stop_hook_active": False,
                        "last_assistant_message": result.text,
                    },
                )
            messages = self.services.pending()
            user_input = any(
                m.get("role") == "user" and not m.get("_hook_injected") and not m.get("_hook_event") for m in messages
            )
            if self._end_turn or not messages or (stop_active and not user_input):
                return result
            stop_active = True


class FoxRuntime:
    from fox_runtime.coding import CODING_TOOLS as native_tools

    @staticmethod
    def prepare_input(prepare):
        from threading import Thread
        from contextvars import copy_context

        events = ("UserPromptSubmit", "PreUserMessage", "PostUserMessage")
        Thread(target=copy_context().run, args=(prepare, events), daemon=True, name="RuntimeInput").start()

    @staticmethod
    def get_archived_turn_metrics(session_id, turn_id):
        """供管理插件按消息轮次回读旧版统计。"""
        reader = caps_for("service.fox-runtime:turn", surface="ui")
        return reader(session_id, turn_id) if callable(reader) else None

    create_session = staticmethod(FoxSession)
    parallel_tool_calls = True
    id = "fox-runtime"
    label = "Fox Runtime"
    description = "主对话、工具租约、证据验收与本地执行策略学习"
    delegate = staticmethod(DelegatedLease)


def register(registry):
    registry["runtime.register"](FoxRuntime())
