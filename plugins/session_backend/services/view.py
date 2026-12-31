"""可编辑的会话投影，所有修改均按客户端归属和运行状态提交。"""

import json
from collections import deque
from contextlib import ExitStack
from copy import deepcopy
from functools import partial
from os import getpid
from threading import RLock

from ..core.conversation import action_queue
from ..core.conversation.chat_session import ChatSession
from ..dependencies import base_settings, dispatch, event_bus, tool_permission_controller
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


class Projection:
    """每个窗口只跟踪当前会话。切换或丢失版本时发全量，其余只发差异。"""

    def __init__(self, client):
        self.client = client
        self.version = 0
        self.last = None
        self.stats = None
        self.lock = RLock()
        # 通知已发送但 UI 正在同步调用时尚未派发：缓存短小的增量回执，
        # 不为每个版本保留全量历史。编码预算 8 × 64 KiB，超限退回原快照。
        self.recent = deque(maxlen=8)
        self.replay_enabled = False

    def _remember(self, delta):
        if not self.replay_enabled:
            return
        if "record" in delta:
            self.recent.clear()
            return
        try:
            encoded = json.dumps(delta, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        except (TypeError, ValueError, OverflowError):
            self.recent.clear()
            return
        if len(encoded) <= 64 * 1024:
            self.recent.append((delta["version"], deepcopy(delta)))
        else:
            self.recent.clear()

    def reply(self, version, *, replay=False):
        with self.lock:
            if replay:
                self.replay_enabled = True
            if version == self.version:
                return self.update()
            if replay and self.recent and self.recent[0][0] <= version + 1 <= self.version:
                # 同步命令也可能引入新的变更，先生成当前版本再判断回执是否连续。
                self.update()
                pending = [(v, data) for v, data in self.recent if v > version]
                if pending and pending[0][0] == version + 1 and pending[-1][0] == self.version:
                    return {"replay": [deepcopy(packet) for _, packet in pending]}
            return self.update(full=True)

    def update(self, *, full=False):
        with self.lock:
            current = self.client.state("get_current_session")
            data = current.to_dict(consolidated=False) if current else {}
            sid = data.get("session_id")
            previous = self.last
            delta: dict[str, object]
            stats = (
                (self.client.state("worker", sid, details="cache"), self.client.state("get_last_cache_stats", sid))
                if sid
                else (None, None)
            )
            if full or previous is None or previous.get("session_id") != sid:
                delta = {"record": data}
                self.last = deepcopy(data)
            else:
                changes = {k: v for k, v in data.items() if k != "message_count" and previous.get(k) != v}
                if not changes and self.stats == stats:
                    return None
                delta = {"changes": changes}
                if "messages" in changes:
                    items = changes.pop("messages")
                    old = previous["messages"]
                    common = next((i for i, (a, b) in enumerate(zip(old, items)) if a != b), min(len(old), len(items)))
                    delta["tail"] = (common, items[common:])
                    old[common:] = deepcopy(items[common:])
                previous.update(deepcopy(changes))
            if full or self.stats != stats or "record" in delta:
                self.stats = deepcopy(stats)
                delta["cache"] = stats
            self.version += 1
            packet = dict(version=self.version, sid=sid, **delta)
            self._remember(packet)
            return packet


def open_client(scope, action, refresh):
    if not scope:
        raise ValueError("会话客户端需要作用域")
    stack = ExitStack()
    token = clients.command("", "attach", scope_id=scope)
    client = clients.by_scope(scope)
    if client is None:
        clients.command(token, "detach")
        raise LookupError("未找到刚创建的会话客户端")
    projection = Projection(client)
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

    # 同一轮的正文和推理分别聚合，遇到控制事件、切换或关闭前先交付已有片段。
    chunks = {}
    deadline = None

    def flush():
        nonlocal deadline
        if deadline is not None:
            deadline.cancel()
            deadline = None
        pending = list(chunks.items())
        chunks.clear()
        for (handler, kind, sid), pieces in pending:
            if sid is not None:
                # UI 服务事件有独立的序号。只合并投递，保留每一个事件和原会话。
                handler([sid, pieces], {}, ["events"])
            else:
                _event(handler, kind, "".join(pieces))

    def deliver(callback, name, *args, **kwargs):
        nonlocal deadline
        if (
            name == "ui_session_event"
            and len(args) == 2
            and isinstance(args[1], dict)
            and args[1].get("type") in ("stream_chunk", "reasoning")
            and not kwargs
        ):
            kind = args[1]["type"]
            sid, piece = args
        elif (
            name in {"content_received", "stream_chunk", "reasoning_content_received", "reasoning_content"}
            and len(args) == 1
            and isinstance(args[0], str)
            and not kwargs
        ):
            kind, sid, piece = name, None, args[0]
        else:
            kind = sid = piece = None
        if kind is not None:
            if chunks and (kind.startswith("reasoning") != next(iter(chunks))[1].startswith("reasoning")):
                flush()
            chunks.setdefault((callback, kind, sid), []).append(piece)
            if deadline is None:
                deadline = dispatch.call_later(6, flush)
            return
        state_event = (
            name == "ui_session_event"
            and len(args) > 1
            and isinstance(args[1], dict)
            and args[1].get("type") not in {"stream_chunk", "reasoning"}
        )
        if chunks and (name != "ui_session_event" or state_event):
            flush()
        if state_event or name in {
            "user_added",
            "session_created",
            "session_changed",
            "session_deleted",
            "session_run_finished",
            "stream_started",
            "messages_updated",
            "stream_finished",
            "error",
            "context_updated",
            "session_event",
        }:
            if delta := projection.update():
                refresh(delta)
        if (
            name == "user_added"
            and len(args) == 1
            and isinstance(args[0], ChatSession)
            and projection.last
            and args[0].session_id == projection.last["session_id"]
        ):
            callback([args[0].session_id], kwargs, [0])
            return
        if name == "messages_updated" and len(args) == 1 and projection.last and args[0] == projection.last["messages"]:
            callback([projection.last["session_id"]], kwargs, ["messages"])
            return
        _event(callback, name, *args, **kwargs)

    def subscribe(name, callback):
        if name in ("notices", "turn"):
            return client.subscribe(name, {k: partial(deliver, cb, k) for k, cb in callback.items()})
        if name == "prepare_attachments":
            return client.subscribe(name, callback)
        return client.subscribe(name, partial(deliver, callback, name))

    def permissions(snapshot):
        nonlocal controller
        if controller is None:
            controller = tool_permission_controller.ToolPermissionController()
            lifetime.callback(controller.close)
            client.command("set_tool_permission_controller", controller)
        controller.restore_snapshot(snapshot)

    def request(name, args, kwargs, sessions, edits=None, version=0, policy=None, *, replay=False):
        if clients.by_scope(scope) is not client:
            raise LookupError("会话连接已关闭")
        if name in ("replace_sessions", "set_tool_permission_controller", "attach", "detach"):
            raise ValueError("未知客户端操作")
        if chunks and edits is not None:
            flush()
        if policy is not None:
            permissions(policy)
        skipped = _apply(client, edits) if edits else {}
        for index in sessions:
            group = args if isinstance(index, int) else kwargs
            record = group[index]
            group[index] = client.state("session_by_id", record["session_id"]) or ChatSession.from_dict(record)
        invoke = client.command if edits is not None else client.state
        submitting = name == "send_message_to_engine" and kwargs.pop("_receipt", False)
        result = invoke(name, *args, **kwargs)
        if submitting:
            state = client.state("session_snapshot", kwargs.get("_target_session_id")) if result else {}
            result = bool(result), bool(state.get("queued") and not state.get("running"))
        # 同步命令可先于已排队的变更通知返回。用版本号保证返回时当前会话已经切换。
        delta = projection.reply(version, replay=replay) if edits is not None else None
        return _project(name, result), skipped, delta

    with stack:
        stack.callback(clients.command, token, "detach")
        stack.callback(flush)
        action_queue.add_enqueue_observer(transfer)
        stack.callback(action_queue.remove_enqueue_observer, transfer)
        for name in ("team_spawn", "team_leave"):
            handler = partial(immediate, name)
            action_queue.register_immediate_handler(name, handler)
            stack.callback(action_queue.unregister_immediate_handler, name, handler)
        lifetime = stack.pop_all()
    # 客户端仅保留操作和标识，不持有执行器。
    return dict(
        token=token,
        delta_replay=True,
        context_usage_by_id=True,
        snapshot=partial(projection.update, full=True),
        request=request,
        subscribe=subscribe,
        permissions=permissions,
        close=lifetime.close,
    )


def observe(callback, ended=None, origin=None):
    """每个前端进程只订阅一次。进程内连接已经共用总线，避免再次转发。"""
    stack = ExitStack()
    if origin != getpid():
        bus = event_bus()
        for name, listener in (("team.membership_changed", callback), ("session:turn_ended", ended)):
            if listener is not None:
                bus.subscribe(name, listener)
                stack.callback(bus.unsubscribe, name, listener)
    return MODEL_SETTINGS, stack.close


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
