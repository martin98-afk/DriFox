"""独立会话工具，和子代理共用工具分组。"""

from contextlib import ExitStack
from threading import Event
from time import monotonic

from app.plugins.sdk import ToolResult

_WAIT_TIMEOUT_SECONDS = 120


def _create(api, _tool_ctx, *, prompt: str, title: str = "", environment: str = "local"):
    prompt = str(prompt or "").strip()
    if not prompt:
        raise ValueError("首条任务不能为空")
    if environment not in {"local", "worktree"}:
        raise ValueError("environment 必须是 local 或 worktree")
    title = " ".join(str(title or "").split())[:120] or prompt.splitlines()[0][:60]
    return api["create"](prompt=prompt, title=title, isolated_worktree=environment == "worktree")


def _read(api, _tool_ctx, *, thread_id: str, offset: int = 0, limit: int = 20):
    if offset < 0 or not 1 <= limit <= 50:
        raise ValueError("offset 必须为非负数，limit 必须在 1 到 50 之间")
    record = api["messages"](thread_id)
    messages = record["messages"]
    end = offset + limit
    return {
        **api["status"](thread_id),
        "title": record["title"],
        "messages": [{**m, "content": m["content"][:8000]} for m in messages[offset:end]],
        "next_offset": end if end < len(messages) else None,
    }


def _wait(api, tool_ctx, *, thread_ids: list[str], timeout: int = _WAIT_TIMEOUT_SECONDS):
    if not isinstance(thread_ids, list) or not 1 <= len(thread_ids) <= 16 or not 0 <= timeout <= _WAIT_TIMEOUT_SECONDS:
        raise ValueError(f"请传入 1 到 16 个会话 ID，等待时间范围为 0 到 {_WAIT_TIMEOUT_SECONDS} 秒")
    ids = list(dict.fromkeys(thread_ids))
    changed = Event()
    cancelled = tool_ctx.get("is_cancelled")
    deadline = monotonic() + timeout
    with ExitStack() as subscriptions:
        for sid in ids:
            subscriptions.callback(api["subscribe"](sid, changed.set))
        while True:
            changed.clear()
            states = [api["status"](sid) for sid in ids]
            ready = next((state for state in states if state["status"] not in {"running", "queued"}), None)
            if ready is not None:
                return ready
            if callable(cancelled) and cancelled():
                raise RuntimeError("等待已取消")
            remaining = deadline - monotonic()
            if remaining <= 0:
                return {"status": "timeout", "threads": states}
            changed.wait(min(remaining, 0.25) if callable(cancelled) else remaining)


def _register(registry, name, handler, label, description, properties, required):
    def run(tool_ctx, **arguments):
        capabilities = tool_ctx.get("capabilities")
        if capabilities is None:
            return ToolResult(False, error="缺少工具能力池，请在 DriFox 会话中运行")
        try:
            if capabilities.status("session.thread") in {"unknown", "unavailable"}:
                return ToolResult(False, error="当前 DriFox 进程尚未加载独立会话能力，请重启应用后重试")
            api = capabilities["session.thread"]
            if not isinstance(api, dict):
                return ToolResult(False, error="当前 DriFox 进程仍运行旧版会话能力，请重启应用后重试")
            return ToolResult(True, content=handler(api, tool_ctx, **arguments))
        except (PermissionError, RuntimeError, ValueError, TypeError) as exc:
            return ToolResult(False, error=str(exc))

    registry.register(
        name,
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                },
            },
        },
        impl=run,
        danger="dangerous" if handler is _create else "safe",
        icon="设置-subagent",
        cn_name=label,
        group="子代理",
        description=description,
        metadata={"legacy_services": [], "cancellable": handler is _wait},
    )


def register(registry):
    _register(
        registry,
        "create_thread",
        _create,
        "创建独立会话",
        "在用户明确要求另开会话时创建普通会话并提交首条任务，在工作区侧栏可找到。"
        "首条任务须包含所需背景。当前会话内的子任务用 subagent。",
        {
            "prompt": {"type": "string", "description": "首条任务及必要上下文"},
            "title": {"type": "string", "description": "工作区侧栏显示的会话标题"},
            "environment": {
                "type": "string",
                "enum": ["local", "worktree"],
                "description": "默认 local 使用当前目录，worktree 从当前 Git HEAD 新建工作树",
            },
        },
        ["prompt"],
    )
    _register(
        registry,
        "wait_threads",
        _wait,
        "等待独立会话",
        "等待本会话创建的独立会话空闲、报错或需要用户处理，任一目标就绪即返回。",
        {
            "thread_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16},
            "timeout": {
                "type": "integer",
                "minimum": 0,
                "maximum": _WAIT_TIMEOUT_SECONDS,
                "default": _WAIT_TIMEOUT_SECONDS,
                "description": "单次等待上限，单位为秒。任一目标就绪即返回。",
            },
        },
        ["thread_ids"],
    )
    _register(
        registry,
        "read_thread",
        _read,
        "读取独立会话",
        "分页读取本会话创建的独立会话中的任务与回复正文。",
        {
            "thread_id": {"type": "string", "description": "create_thread 返回的 thread_id"},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        ["thread_id"],
    )
