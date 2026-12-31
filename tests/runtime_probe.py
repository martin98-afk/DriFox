"""测试经真实会话端口注入单次模型响应，等待插件自己结束执行。"""

import json
from threading import Event

from plugins.session_backend.core.conversation.config import PermissionCache
from plugins.model_backend.inference.session import SessionModel
from plugins.runtime_bridge.connection import RuntimeConnection
from plugins.runtime_service.registries.agent_runtime_registry import resolve_runtime


def runtime_port(messages, session_messages, llm_config, tools=None, session_id="", agent_runtime=None, **kwargs):
    kwargs.setdefault("tool_resources", None)
    kwargs.setdefault("permission_check_callback", None)
    kwargs.setdefault("permission_cache", PermissionCache())
    kwargs.setdefault("tool_start_callback", None)
    from plugins.session_backend.dependencies import tools_registry

    kwargs.setdefault("deferred_tools", tools_registry().names())
    runtime = agent_runtime or resolve_runtime(None, override="fox-runtime")
    conn = RuntimeConnection(
        runtime,
        messages=messages,
        session_messages=session_messages,
        llm_config=llm_config,
        tools=tools,
        session_id=session_id,
        **kwargs,
    )
    conn.runtime_temporary = not bool(session_id)
    conn.runtime_isolated = False
    return conn


def model_probe(messages, session_messages, llm_config, tools=None, session_id="", agent_runtime=None, **kwargs):
    conn = runtime_port(messages,session_messages,llm_config,tools,session_id,agent_runtime,**kwargs)
    client = SessionModel(conn)
    conn._client = client
    client.messages = messages
    client.tools = tools or []
    return client


def drive(model):
    conn = model._owner
    finished = Event()
    conn.finished.connect(finished.set, mode="direct")
    conn.start()
    try:
        assert finished.wait(15), "runtime session did not finish"
    finally:
        conn.cleanup()


def invoke_external(port, name, args, cid="p"):
    """外部工具的独立执行测试，每次使用新的调用批次。"""
    deny = []
    if not port._check_permission(name, args, cid, "round", deny) or deny:
        return deny[0]
    result, text, ok = port._call_external(name, args, cid)
    port.tool_result_received.emit(cid, name, args, result)
    return dict(tool_call_id=cid, content=text, success=ok, artifacts=getattr(result, "artifacts", None))


def call_payload(port):
    call = next(iter(port._current_tool_calls.values()))
    return invoke_external(port, call["function"]["name"], json.loads(call["function"]["arguments"]), call["id"])


def dispatch_calls(port):
    """以一次模型返回驱动实际插件，保留入队时的工具快照和预读约束。"""
    from plugins.session_backend.dependencies import tools_registry

    calls = dict(port._current_tool_calls)
    tools = port.tools or [r.schema for n in tools_registry().names() if (r := tools_registry().get(n))]
    model = model_probe(
        [{"role": "user", "content": "test"}],
        [],
        {},
        tools,
        session_id=port.session_id,
        tool_resources=port.tool_resources,
        permission_check_callback=port.permission_check_callback,
    )
    owner = model._owner
    for name in ("_sandbox_verdict", "_should_run_hook"):
        if name in vars(port):
            setattr(owner, name, getattr(port, name))
    if hasattr(port, "test_invoke"):
        owner._invoke = port.test_invoke
    batch = getattr(port, "_read_batch", None)

    def complete(messages, **kwargs):
        if model._owner._loop_round_count == 1:
            owner._read_batch = model._read_batch = batch
            model._current_tool_calls.update(calls)
            return True, False
        model._response_chunks.append("ok")
        return False, False

    model._make_api_call = complete
    errors = []
    owner.error_occurred.connect(errors.append, mode="direct")
    drive(model)
    assert not errors, errors
    return [row for row in owner._current_session_messages if row["role"] == "tool"]
