"""可编辑的会话投影，所有修改均按客户端归属和运行状态提交。"""

import json
from collections import deque
from contextlib import ExitStack
from copy import deepcopy
from functools import partial
from threading import RLock

from drifox_zero.application import needs_forwarding

from ..core.conversation import action_queue
from ..core.conversation.chat_session import ChatSession
from ..dependencies import dispatch, event_bus, tool_permission_controller
from . import clients
from .session_actions import MESSAGE_WRITES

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
    if name == "get_primary_agents":
        return [agent.to_dict() for agent in result]
    if name == "get_agent" and result is not None:
        return result.to_dict()
    if name == "sessions":
        return [session.to_dict(consolidated=False) for session in result]
    if isinstance(result, ChatSession):
        return result.to_dict(consolidated=False)
    return result


class Projection:
    """每个窗口只跟踪当前会话。切换或丢失版本时发全量，其余只发差异。"""

    def __init__(self, client):
        self.client = client
        self.version = 0
        self.message_version = 0
        self.last = None
        self.stats = None
        self.display = None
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
                if len(pending) == self.version - version and all(
                    v == i for i, (v, _) in enumerate(pending, version + 1)
                ):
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
            read_display = getattr(self.client, "display_state", None)
            display = read_display(sid) if callable(read_display) else None
            if full or previous is None or previous.get("session_id") != sid:
                messages_changed = (
                    previous is None
                    or previous.get("session_id") != sid
                    or previous.get("messages") != data.get("messages")
                )
                delta = {"record": data}
                self.last = deepcopy(data)
            else:
                changes = {k: v for k, v in data.items() if k != "message_count" and previous.get(k) != v}
                if not changes and self.stats == stats and self.display == display:
                    return None
                delta = {"changes": changes}
                messages_changed = "messages" in changes
                if messages_changed:
                    items = changes.pop("messages")
                    old = previous["messages"]
                    common = next((i for i, (a, b) in enumerate(zip(old, items)) if a != b), min(len(old), len(items)))
                    delta["tail"] = (common, items[common:])
                    old[common:] = deepcopy(items[common:])
                previous.update(deepcopy(changes))
            if display is not None and (display != self.display or "record" in delta):
                self.display = display
                delta["display"] = display
            if full or self.stats != stats or "record" in delta:
                self.stats = deepcopy(stats)
                delta["cache"] = stats
            self.version += 1
            if messages_changed:
                self.message_version = self.version
            packet = dict(version=self.version, sid=sid, **deepcopy(delta))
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
        for (handler, kind, sid, selection), pieces in pending:
            if sid is not None:
                # UI 服务事件有独立的序号。只合并投递，保留每一个事件和原会话。
                handler([sid, pieces], {}, ["events"])
            else:
                _event(scoped_callback(handler, selection), kind, "".join(pieces))

    def scoped_callback(callback, selection):
        if selection is None:
            return callback
        return lambda values, options, sessions: callback(values, options, sessions, selection)

    def deliver(callback, name, *args, scoped=False, settlement=False, **kwargs):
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
            selection = (client.state("selected"), projection.version) if scoped else None
            chunks.setdefault((callback, kind, sid, selection), []).append(piece)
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
        if scoped:
            selected = client.state("selected")
            selection = selected, projection.version
            if settlement and selected and name == "stream_finished":
                selection += (client.settlement(selected),)
            callback = scoped_callback(callback, selection)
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

    def check_live():
        if clients.by_scope(scope) is not client:
            raise LookupError("会话连接已关闭")

    def snapshot():
        check_live()
        return projection.update(full=True)

    def subscribe(name, callback, *, scoped=False, settlement=False):
        check_live()
        if name in ("notices", "turn"):
            # 仅无会话参数的前台回调需要附带归属。后台事件、终态和活动列表仍照常送达。
            foreground = {
                "stream_started",
                "stream_chunk",
                "reasoning_content",
                "stream_finished",
                "error_occurred",
                "tool_call_started",
                "tool_result_received",
                "permission_requested",
                "context_updated",
                "messages_updated",
            }
            return client.subscribe(
                name,
                {
                    k: partial(
                        deliver, cb, k, scoped=scoped and (name == "turn" or k in foreground),
                        settlement=settlement and name == "turn",
                    )
                    for k, cb in callback.items()
                },
            )
        if name == "prepare_attachments":
            return client.subscribe(name, callback)
        return client.subscribe(name, partial(deliver, callback, name))

    def permissions(snapshot):
        nonlocal controller
        check_live()
        if controller is None:
            controller = tool_permission_controller.ToolPermissionController()
            lifetime.callback(controller.close)
            client.command("set_tool_permission_controller", controller)
        controller.restore_snapshot(snapshot)

    def exchange(*, kind, name, args, kwargs, sessions, version, policy=None, replay=True):
        check_live()
        if kind not in ("command", "state") or type(version) is not int or version < 0:
            raise ValueError("无效的会话请求")
        if name in ("replace_sessions", "set_tool_permission_controller", "attach", "detach"):
            raise ValueError("未知客户端操作")
        if policy is not None and (name not in ("send_message_to_engine", "queue_message") or kind != "command"):
            raise ValueError("无效的权限快照")
        if chunks and kind == "command":
            flush()
        args, kwargs = list(args), dict(kwargs)
        for index in sessions:
            group = args if isinstance(index, int) else kwargs
            record = group[index]
            sid = record if isinstance(record, str) else record["session_id"]
            session = client.state("session_by_id", sid)
            if session is None:
                if isinstance(record, str):
                    raise LookupError("会话引用已失效")
                session = ChatSession.from_dict(deepcopy(record))
            group[index] = session
        if name == "edit_session" and kind == "command":
            sid, operation = args
            if operation in MESSAGE_WRITES:
                projection.update()
                if (
                    not projection.last
                    or projection.last["session_id"] != sid
                    or not getattr(projection, "message_version", projection.version) <= version <= projection.version
                ):
                    return None, {"conflict": sid}, snapshot()
                if (client.state("runner", sid) or {}).get("busy"):
                    return None, {"busy": sid}, snapshot()
        if policy is not None:
            permissions(policy)
        invoke = client.command if kind == "command" else client.state
        submitting = name == "send_message_to_engine" and kwargs.pop("_receipt", False)
        if submitting:
            sid = kwargs.get("_target_session_id")
            if location := kwargs.pop("_location", None):
                client.command("edit_session", sid, "location", **location)
            if kwargs.pop("_bind_tools", False) and sid and sid == client.state("selected") and client.state("tools_ready"):
                client.command("set_session_context", sid)
        result = invoke(name, *args, **kwargs)
        # 窗口投影只包含前台会话。后台交接必须在同一回执中带回启动钩子写入的消息，
        # 否则前端会把注入前的空消息列表持久化到历史。
        if name == "trigger_session_start_hook" and kwargs.get("handoff"):
            result = args[0] if args else kwargs["session"]
        if submitting:
            state = client.state("session_snapshot", kwargs.get("_target_session_id")) if result else {}
            result = bool(result), bool(state.get("queued") and not state.get("running"))
        # 同步命令可先于已排队的变更通知返回。用版本号保证返回时当前会话已经切换。
        delta = projection.reply(version, replay=replay) if kind == "command" or version < projection.version else None
        if (
            replay
            and isinstance(result, ChatSession)
            and projection.last
            and result.session_id == projection.last["session_id"]
        ):
            # 同一轮回执已有带版本的投影，避免再传一次完整历史。
            return {"session_id": result.session_id}, {}, delta
        return _project(name, result), {}, delta

    def request(name, args, kwargs, sessions, edits=None, version=0, policy=None, *, replay=False):
        # 热更新期间仅兼容旧的调用格式，拒绝旧客户端的隐式回写。
        if edits:
            raise ValueError("请更新前端并使用显式会话命令")
        return exchange(
            kind="state" if edits is None else "command",
            name=name,
            args=args,
            kwargs=kwargs,
            sessions=sessions,
            version=version,
            policy=policy,
            replay=replay,
        )

    with stack:
        stack.callback(clients.command, token, "detach")
        stack.callback(flush)
        # 同进程窗口直接使用同一队列。重复转发会将动作重新送入自身。
        if needs_forwarding(action):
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
        scoped_events=True,
        scoped_settlement=callable(getattr(client, "settlement", None)),
        context_usage_by_id=True,
        checked_session_switch=True,
        async_history_activation=True,
        snapshot=snapshot,
        exchange=exchange,
        request=request,
        subscribe=subscribe,
        permissions=permissions,
        close=lifetime.close,
    )


def observe(callback, ended=None):
    """每个前端进程只订阅一次。进程内连接已经共用总线，避免再次转发。"""
    stack = ExitStack()
    if needs_forwarding(callback) or needs_forwarding(ended):
        bus = event_bus()
        for name, listener in (("team.membership_changed", callback), ("session:turn_ended", ended)):
            if listener is not None:
                bus.subscribe(name, listener)
                stack.callback(bus.unsubscribe, name, listener)
    return stack.close
