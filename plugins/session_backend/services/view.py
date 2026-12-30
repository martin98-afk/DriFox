"""可编辑的会话投影，所有修改均按客户端归属和运行状态提交。"""

from contextlib import ExitStack
from functools import partial

from ..core.conversation import action_queue
from ..core.conversation.chat_session import ChatSession
from ..dependencies import base_settings, event_bus, tool_permission_controller
from . import clients

_RESULT_FIELDS = (
    "success",
    "content",
    "error",
    "diff",
    "anchors",
    "echarts",
    "image_data",
    "todos",
    "data",
    "artifacts",
    "end_turn",
)


def tool_result(value):
    """原生工具和旧插件可能返回不同类型的回执。只提取公开展示字段。"""
    if isinstance(value, dict):
        return {key: value[key] for key in _RESULT_FIELDS if key in value}
    if hasattr(value, "success"):
        return {key: getattr(value, key) for key in _RESULT_FIELDS if hasattr(value, key)}
    return {"success": True, "content": value}


def _event(callback, name, *args, **kwargs):
    values = list(args)
    if name in ("tool_result_received", "background_tool_result") and len(values) >= 4:
        values[3] = tool_result(values[3])
    sessions = []
    for index, value in enumerate(values):
        if isinstance(value, ChatSession):
            sessions.append(index)
            values[index] = value.to_dict(consolidated=False)
    callback(values, kwargs, sessions)


def _project(name, result):
    if name == "trigger_hook" and result:
        return [
            dict(success=entry.success, output=entry.output, status_message=entry.status_message) for entry in result
        ]
    if name == "get_primary_agents":
        return [agent.to_dict() for agent in result]
    if name == "get_agent" and result is not None:
        return result.to_dict()
    if name == "sessions":
        return [session.to_dict(consolidated=False) for session in result]
    if isinstance(result, ChatSession):
        return result.to_dict(consolidated=False)
    return result


def _apply(client, edits):
    skipped = {}
    for sid, changes in edits.items():
        current = client.state("session_by_id", sid)
        if current is None:
            skipped[sid] = list(changes)
            continue
        fields = current.to_dict(consolidated=False)
        for key, value in changes.items():
            if key not in fields or key in ("session_id", "message_count"):
                raise ValueError("未知会话字段")
            if key == "messages" and (client.state("runner", sid) or {}).get("busy"):
                skipped[sid] = [key]
                continue
            setattr(current, key, value)
    return skipped


def open_client(scope, action):
    if not scope:
        raise ValueError("会话客户端需要作用域")
    stack = ExitStack()
    token = clients.command("", "attach", scope_id=scope)
    client = clients.by_scope(scope)
    if client is None:
        clients.command(token, "detach")
        raise LookupError("未找到刚创建的会话客户端")
    controller = None

    def transfer(target):
        if target == scope:
            for item in action_queue.get_action_queue().take_pending(scope):
                action(**item)

    def immediate(name, target, payload):
        if target != scope:
            return False
        action(action=name, payload=payload, immediate=True)
        return True

    def subscribe(name, callback):
        if name == "turn":
            return client.subscribe(name, {k: partial(_event, cb, k) for k, cb in callback.items()})
        if name == "prepare_attachments":
            return client.subscribe(name, callback)
        return client.subscribe(name, partial(_event, callback, name))

    def permissions(snapshot):
        nonlocal controller
        if controller is None:
            controller = tool_permission_controller.ToolPermissionController()
            lifetime.callback(controller.close)
            client.command("set_tool_permission_controller", controller)
        controller.restore_snapshot(snapshot)

    def request(name, args, kwargs, sessions, edits=None):
        if clients.by_scope(scope) is not client:
            raise LookupError("会话连接已关闭")
        if name in ("replace_sessions", "set_tool_permission_controller", "attach", "detach"):
            raise ValueError("未知客户端操作")
        skipped = _apply(client, edits) if edits else {}
        for index in sessions:
            group = args if isinstance(index, int) else kwargs
            record = group[index]
            group[index] = client.state("session_by_id", record["session_id"]) or ChatSession.from_dict(record)
        invoke = client.command if edits is not None else client.state
        return _project(name, invoke(name, *args, **kwargs)), skipped

    with stack:
        stack.callback(clients.command, token, "detach")
        action_queue.add_enqueue_observer(transfer)
        stack.callback(action_queue.remove_enqueue_observer, transfer)
        for name in ("team_spawn", "team_leave"):
            handler = partial(immediate, name)
            action_queue.register_immediate_handler(name, handler)
            stack.callback(action_queue.unregister_immediate_handler, name, handler)
        lifetime = stack.pop_all()
    # 客户端仅保留操作和标识，不持有执行器。
    return dict(token=token, request=request, subscribe=subscribe, permissions=permissions, close=lifetime.close)


def observe(callback):
    bus = event_bus()
    bus.subscribe("team.membership_changed", callback)
    return MODEL_SETTINGS, lambda: bus.unsubscribe("team.membership_changed", callback)


MODEL_SETTINGS = (
    "llm_model_overrides",
    "llm_saved_providers",
    "llm_selected_model",
    "llm_subagent_default_model",
    "llm_enabled_skills",
    "llm_primary_agent",
    "llm_agent_runtime",
    "llm_visual_preference",
    "llm_desktop_automation_enabled",
)


def update_setting(name, value):
    if name not in MODEL_SETTINGS:
        raise PermissionError("未知模型设置")
    getattr(base_settings(), name).value = value
