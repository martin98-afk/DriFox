"""前端使用的会话视图。保留显示对象身份。只有显式命令能写入后端。"""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
from weakref import WeakKeyDictionary, WeakValueDictionary

from drifox_zero.application import link, notification, submit

actions = link("service.session_service:action_queue")
agent_policy = link("service.session_service:agent_policy")
chat_session = link("service.session_service:chat_session")
open_client = link("service.session_service:open_client")
observe_members = link("service.session_service:observe_members")
event_bus = link("service.foundation:event_bus")
_workspace = link("service.tool_service:workspace")
_activity = link("service.session_service:activity")

_client = None
_listeners = {}


class _LocalActivityListener:
    """每次订阅拥有独立身份；退订再注册不可继承旧投递。"""


def connect():
    global _client
    if _client is None:
        _client = SessionViews()
    return _client


def _row(row):
    return SimpleNamespace(**row) if isinstance(row, dict) else row


def _schedule_sweep():
    """冷却回收的绑定和执行都是远端操作。定时器不消费结果，也不阻塞等待。"""
    from loguru import logger

    def finished(reply):
        try:
            reply.result()
        except Exception:
            logger.exception("会话冷却回收失败")

    def bound(reply):
        try:
            submit(reply.result(), finished)
        except Exception:
            logger.exception("无法提交会话冷却回收")

    submit(_activity, bound, "sweep")


def _public_state(row):
    """活动表是运行状态的唯一来源。空值通知消费者移除标记。"""
    state = getattr(row, "state", None)
    return {
        "running": "streaming",
        "waiting_answer": "question",
        "error": "error",
    }.get(getattr(state, "value", state), "")


def _activity_item_v1(sid, row):
    """活动栏快照和增量共用同一投影。空行表示移除，拒绝串会话或未知状态。"""
    if type(sid) is not str or not sid:
        return None
    if row is None:
        return {"version": 1, "session_id": sid, "removed": True}
    row = _row(row)
    if getattr(row, "session_id", None) != sid or not (indicator := _public_state(row)):
        return None
    return {
        "version": 1,
        "removed": False,
        "session_id": sid,
        "state": str(row.state),
        "indicator": indicator,
        "retain_unread": indicator in ("streaming", "question"),
        "title": row.title if isinstance(getattr(row, "title", None), str) else "",
        "project": row.project if isinstance(getattr(row, "project", None), str) else "",
        "seq": row.seq if type(getattr(row, "seq", None)) is int else 0,
    }


def _public_states():
    return {
        row.session_id: state
        for row in activity("list_active")()
        if row.session_id and (state := _public_state(row))
    }


def _subscribe_states(deliver):
    def forward(sid, row):
        if sid:
            deliver({"session_id": sid, "state": _public_state(row)})

    activity("add_activity_listener")(forward)
    return lambda: activity("remove_activity_listener")(forward)


# 仅公开现有客户端通知的安全子集。工具事件保持参数个数，不传参数、结果或内部消息。
_STREAM_TYPES = {
    "stream_started": (),
    "stream_chunk": (str,),
    "stream_finished": (str,),
    "messages_updated": (),
    "context_updated": (int, int),
    "session_created": (str,),
    "session_changed": (str,),
    "session_deleted": (int,),
    "error_occurred": (str,),
    "tool_call_started": (str, str, dict),
    "tool_result_received": (str, str, dict, object),
    "session_event": (str, str, dict),
}
_ERROR_FIELDS = ("window_id", "session_id", "provider", "model", "message", "error_type")


def _stream_projection(name, *, errors=False):
    """一次绑定只解析一次事件类型。None 表示丢弃事件，() 是合法的无参通知。"""
    if errors:
        if name != "conversation_error":
            return None
        types = (dict,)
    else:
        types = _STREAM_TYPES.get(name)
        if types is None:
            return None

    def project(values, window_id, owns):
        if len(values) != len(types) or any(
            expected is not object and type(value) is not expected for value, expected in zip(values, types)
        ):
            return None
        if errors:
            row = values[0]
            if any(key in row and type(row[key]) is not str for key in _ERROR_FIELDS):
                return None
            if window_id and row.get("window_id") != window_id:
                return None
            sid = row.get("session_id")
            if sid and not owns(sid):
                return None
            data = {key: row[key] for key in _ERROR_FIELDS if key in row}
            if type(row.get("timestamp")) in (float, int):
                data["timestamp"] = row["timestamp"]
            return (data,)
        if name == "session_event":
            sid, event, row = values
            if event not in ("stream_started", "messages_updated", "stream_finished", "error_occurred"):
                return None
            if not sid or row.get("session_id", sid) != sid or row.get("dropped") or not owns(sid):
                return None
            data = {"session_id": sid} if "session_id" in row else {}
            if event == "stream_finished" and type(row.get("response")) is str:
                data["response"] = row["response"]
            if event == "error_occurred" and type(row.get("error")) is str:
                data["error"] = row["error"]
            return sid, event, data
        if name in ("session_created", "session_changed") and not owns(values[0]):
            return None
        if name == "tool_call_started":
            return values[0], values[1], {}
        if name == "tool_result_received":
            return values[0], values[1], {}, {}
        return values

    return project


def _contains_activity(sid):
    return bool(sid) and any(row.session_id == sid for row in activity("list_active")())


def _close_activity(sid, discard, stop_visible):
    """只清目标会话。已结束的未读行由前端移除，错误行不再触发停止。"""
    row = activity("activity")(sid) if sid else None
    if row is None:
        return "absent"
    discard(sid)
    if _public_state(row) == "error":
        activity("dismiss_error")(sid)
        return "dismissed"
    stop_visible(sid)
    if activity("snapshot")(sid).get("running") or activity("pending_count")(sid):
        activity("stop")(sid)
    return "closed"


def activity(name):
    if name == "item_v1":
        return _activity_item_v1
    if name == "contains":
        return _contains_activity
    if name == "close_activity":
        return _close_activity
    if name == "stream_projection":
        return _stream_projection
    if name == "public_states":
        return _public_states
    if name == "subscribe_states":
        return _subscribe_states
    if name == "schedule_sweep":
        return _schedule_sweep

    def invoke(*args, **kwargs):
        if name == "add_activity_listener":
            callback = args[0]
            if callback not in _listeners:
                if _client is not None and _client.activity_watch is not None:
                    # 连接已持有权威活动订阅。页面只登记本地监听，不另建远端回调。
                    _listeners[callback] = _LocalActivityListener()
                else:
                    _listeners[callback] = _activity(name)(notification(lambda sid, row: callback(sid, _row(row))))
            return
        if name == "remove_activity_listener":
            if args[0] in _listeners:
                close = _listeners.pop(args[0])
                if isinstance(close, _LocalActivityListener):
                    if _client is not None:
                        _client._release_activity_watch()
                elif callable(close):
                    close()
            return
        if name == "list_active" and _client is not None and _client.clients:
            return sorted(_client.active.values(), key=lambda row: (row.updated_at, row.seq), reverse=True)
        result = _activity(name)(*args, **kwargs)
        if name == "list_active":
            return [_row(row) for row in result]
        return _row(result) if name == "activity" else result

    return invoke


def _new_session_view(record):
    # from_dict 规范化时已复制消息内的可变字段。只需隔离旧消息迁移会补写标记的外层字典。
    data = deepcopy({key: value for key, value in record.items() if key != "messages"})
    data["messages"] = [dict(row) for row in record.get("messages") or () if isinstance(row, dict)]
    return chat_session.ChatSession.from_dict(data)


def _view_value(session, key, value):
    result = deepcopy(value)
    if key == "metadata":
        # 输入框已选但尚未随本轮提交的命令/技能只属于窗口。
        for field in ("_pending_command", "_pending_skill"):
            if field in session.metadata:
                result[field] = session.metadata[field]
    return result


_STARTUP_PREPARATIONS = frozenset(("prepare_memory", "warm_lsp", "prepare_tools", "prepare_engines", "warm_git"))


class SessionViews:
    def __init__(self):
        self.views = {}
        self.clients = {}
        self.current = {}
        self.versions = {}
        self.stats = {}
        self.watches = []
        self.activity_watch = None
        self.active = {}

    def _activity_changed(self, sid, row):
        if row is None:
            self.active.pop(sid, None)
        else:
            self.active[sid] = _row(row)
        if self is _client:
            # 允许监听在通知中退订/卸载；只投递给此次调用仍然存在的本地订阅。
            for callback, close in tuple(_listeners.items()):
                if not isinstance(close, _LocalActivityListener) or _listeners.get(callback) is not close:
                    continue
                try:
                    callback(sid, _row(row))
                except Exception:
                    from loguru import logger

                    logger.exception("活动投影监听失败")

    def _release_activity_watch(self):
        # 客户端暂时全部解绑时，仍打开的页面可能持有本地订阅。
        if self.clients or (
            self is _client and any(isinstance(close, _LocalActivityListener) for close in _listeners.values())
        ):
            return
        stop, self.activity_watch = self.activity_watch, None
        if stop is not None:
            stop()

    def _watch(self):
        if self.activity_watch is None:
            self.activity_watch = _activity("add_activity_listener")(notification(self._activity_changed))
        self.active = {row.session_id: row for row in map(_row, _activity("list_active")())}
        stop = observe_members(
            notification(lambda payload: event_bus().publish("team.membership_changed", **payload)),
            notification(lambda payload: event_bus().publish("session:turn_ended", **payload)),
        )
        self.watches.append(stop)

    def _action(self, scope, action, payload, immediate=False):
        if not immediate or not actions.submit_immediate(scope, action, payload):
            actions.get_action_queue().enqueue(scope, action, payload)

    def workspace(self, scope, name, *args, **kwargs):
        return _workspace(scope, name, *args, **kwargs)

    def subscribe(self, token, name, callback):
        active = True

        def wrap(handler):
            @notification
            def deliver(values, options, sessions, selection=None):
                if not active or token not in self.clients:
                    return
                if selection is not None:
                    sid, version = selection[:2]
                    if sid != self.current.get(token) or version < self.clients[token].get("selected_since", 0):
                        return
                for index in sessions:
                    if index == "events":
                        for event in values[1]:
                            if not active or token not in self.clients:
                                break
                            handler(values[0], event)
                        return
                    if index == "messages":
                        view = self.views[token].get(values[0])
                        if view is None or self.current.get(token) != values[0]:
                            return
                        values[0] = deepcopy(view[1]["messages"])
                    elif isinstance(values[index], str):
                        view = self.views[token].get(values[index])
                        if view is None:
                            return
                        values[index] = view[0]
                    else:
                        values[index] = self._mirror(token, values[index])
                if selection and len(selection) == 3:
                    # 空队列提示只在对应的收尾回调中有效，不写入可重放的长期状态。
                    previous = client.get("settlement")
                    client["settlement"] = selection[2]
                    try:
                        handler(*values, **options)
                    finally:
                        client["settlement"] = previous
                else:
                    handler(*values, **options)

            return deliver

        if name in ("turn", "notices"):
            callback = {k: wrap(v) for k, v in callback.items()}
        elif name != "prepare_attachments":
            callback = wrap(callback)
        client = self.clients[token]
        options = {"scoped": True} if client.get("scoped_events") and name in ("turn", "notices") else {}
        if name == "turn" and client.get("scoped_settlement"):
            options["settlement"] = True
        release = client["subscribe"](name, callback, **options)

        def stop():
            nonlocal active
            if active:
                active = False
                release()

        return stop

    def _retire_views(self, token, session_ids):
        # 只有前台会话接收消息增量。切走后由界面持有需要复用的对象，连接不再钉住两份长历史。
        views, client = self.views[token], self.clients[token]
        if "inactive" not in client:
            client["inactive"] = WeakValueDictionary(), WeakKeyDictionary()
        sessions, baselines = client["inactive"]
        for sid in session_ids:
            session, base = views[sid]
            base["messages"] = []
            if (
                session.is_temp
                or getattr(session, "pin_on_first_save", False)
                or getattr(session, "sidebar_section_draft", "")
                or "_pending_command" in session.metadata
                or "_pending_skill" in session.metadata
            ):
                continue
            sessions[sid] = session
            baselines[session] = base
            del views[sid]

    def _known_session(self, token, sid):
        if view := self.views[token].get(sid):
            return view[0]
        if inactive := self.clients[token].get("inactive"):
            return inactive[0].get(sid)
        return None

    def _mirror(self, token, record, *, history=False):
        if not record:
            return None
        sid = record["session_id"]
        views = self.views[token]
        inactive = self.clients[token].get("inactive")
        if sid not in views and inactive:
            sessions, baselines = inactive
            session = sessions.pop(sid, None)
            if session is not None:
                views[sid] = session, baselines.pop(session)
        if sid not in views:
            session = _new_session_view(record)
            base = session.to_dict(consolidated=False)
            # 非当前会话只收到完整记录，等切回前台再建立独立的消息基线。
            if history:
                base["messages"] = []
            views[sid] = session, deepcopy(base)
            return session
        session, base = views[sid]
        # 在界面编辑期间到达的旧快照不能覆盖本地编辑。只合并未改动的字段。
        current = session.to_dict(consolidated=False)
        for key in current.keys() & record.keys():
            if key in ("session_id", "message_count"):
                continue
            if current[key] != record[key] and (key in ("messages", "metadata") or current[key] == base[key]):
                setattr(session, key, _view_value(session, key, record[key]))
            if key == "messages":
                session.message_count = base["message_count"] = len(record[key])
                if history:
                    continue
            if base[key] != record[key]:
                base[key] = deepcopy(record[key])
        return session

    def _valid(self, token, packets):
        """先检查完整重放链，不能应用一半后才发现跨会话或错误偏移。"""
        last = self.versions.get(token, 0)
        sid = self.current.get(token)
        base = self.views[token][sid][1] if sid else {}
        size = len(base.get("messages", ()))
        if not isinstance(packets, (list, tuple)) or not packets:
            return False
        for packet in packets:
            if not isinstance(packet, dict) or type(packet.get("version")) is not int:
                return False
            version = packet["version"]
            if version <= last:
                continue
            if "sid" not in packet:
                return False
            if "record" in packet:
                base = packet["record"]
                sid = packet["sid"]
                if not isinstance(base, dict) or (base.get("session_id") != sid) or (not sid and base):
                    return False
                if sid and (not isinstance(sid, str) or not isinstance(base.get("messages"), list)):
                    return False
                size = len(base.get("messages", ()))
            else:
                changes = packet.get("changes")
                if version != last + 1 or packet["sid"] != sid or not sid or not isinstance(changes, dict):
                    return False
                if changes.keys() - base.keys() or changes.keys() & {"session_id", "messages", "message_count"}:
                    return False
                if "tail" in packet:
                    part = packet["tail"]
                    if not isinstance(part, (tuple, list)) or len(part) != 2:
                        return False
                    offset, tail = part
                    if type(offset) is not int or not 0 <= offset <= size or not isinstance(tail, list):
                        return False
                    if not all(isinstance(item, dict) for item in tail):
                        return False
                    size = offset + len(tail)
            last = version
        return True

    def _refresh(self, token, delta):
        if delta is None or token not in self.clients:
            return
        packets = delta.get("replay", [delta]) if isinstance(delta, dict) else []
        if not self._valid(token, packets):
            snapshot = self.clients[token]["snapshot"]()
            if token not in self.clients:
                return
            if not self._valid(token, [snapshot]) or "record" not in snapshot:
                raise ValueError("无效的会话恢复快照")
            packets = [snapshot]
        for packet in packets:
            if packet["version"] > self.versions.get(token, 0):
                self._apply_packet(token, packet)

    def _apply_packet(self, token, delta):
        version = delta["version"]
        sid = delta["sid"]
        if "record" in delta:
            self._mirror(token, delta["record"])
            if sid != self.current.get(token):
                self.clients[token]["selected_since"] = version
                self._retire_views(token, self.views[token].keys() - {sid})
            self.current[token] = sid
            self.clients[token].pop("display", None)
            self.stats.pop(token, None)
        else:
            session, base = self.views[token][sid]
            for key, value in delta["changes"].items():
                if key == "metadata" or getattr(session, key) == base[key]:
                    setattr(session, key, _view_value(session, key, value))
                base[key] = deepcopy(value)
            if "tail" in delta:
                offset, tail = delta["tail"]
                base["messages"][offset:] = deepcopy(tail)
                session.message_count = base["message_count"] = len(base["messages"])
                local = session.messages
                if local != base["messages"]:
                    # 保留会话自己持有且未变化的前缀，只复制新尾部。基线仍独立，
                    # 若本地曾修改前缀则沿用全量权威回填，原来的冲突规则不变。
                    prefix = local[:offset]
                    if prefix == base["messages"][:offset]:
                        session.messages = prefix + deepcopy(base["messages"][offset:])
                    else:
                        session.messages = deepcopy(base["messages"])
        if "display" in delta:
            self.clients[token]["display"] = deepcopy(delta["display"])
        if "cache" in delta:
            self.stats[token] = deepcopy(delta["cache"])
        self.versions[token] = version

    def _request(self, op, token, name, args, kwargs, *, settled=None):
        client = self.clients[token]
        positions = []
        args = list(args)
        for group in (args, kwargs):
            for index in range(len(group)) if group is args else group:
                if isinstance(group[index], chat_session.ChatSession):
                    session = group[index]
                    positions.append(index)
                    if (
                        client.get("exchange")
                        and self.current.get(token) == session.session_id
                        and name != "get_context_usage_snapshot"
                    ):
                        group[index] = session.session_id
                        continue
                    group[index] = session.to_dict(consolidated=False)
                    sid = session.session_id
                    if sid not in self.views[token] and self._known_session(token, sid) is not session:
                        self.views[token][sid] = session, deepcopy(group[index])
        # 只压缩调用者明确提交的消息替换，不探测窗口对象或隐式附带其它字段。
        if client.get("exchange") and name == "edit_session" and args == [self.current.get(token), "replace_messages"]:
            previous = self.views[token][args[0]][1]["messages"]
            messages = kwargs.get("messages")
            if isinstance(messages, list) and previous:
                offset = next(
                    (i for i, (a, b) in enumerate(zip(previous, messages)) if a != b), min(len(previous), len(messages))
                )
                if offset:
                    args[1] = "splice_messages"
                    kwargs["offset"] = offset
                    kwargs["tail"] = kwargs.pop("messages")[offset:]
        version = self.versions.get(token, 0)
        policy = kwargs.pop("_permission_snapshot", None) if name in ("send_message_to_engine", "queue_message") else None
        if request := client.get("exchange"):
            payload = ()
            options = dict(
                kind=op, name=name, args=args, kwargs=kwargs, sessions=positions, version=version, policy=policy
            )
        else:
            request = client["request"]
            options = {"replay": True} if op == "command" and client.get("delta_replay") else {}
            payload = name, args, kwargs, positions, {} if op == "command" else None, version, policy
        if settled is not None:
            single_result = name in _STARTUP_PREPARATIONS or name in (
                "activate_history", "is_session_pinned", "team_view_snapshot", "team_management_snapshot",
                "workspace_team_scope", "create_session", "select", "session_todos", "sync_startup_workdir",
                "apply_shared_project",
                "start_team_navigation", "leave_team_navigation", "team_template_action",
                "composer_history", "cleanup_subagent_history",
                "team_inbox_v1", "team_activity_v1", "team_retry_v1",
            )

            def complete(reply):
                if token not in self.clients:
                    return
                try:
                    result = self._accept(token, name, args, None, reply.result())
                    if name == "activate_history":
                        if isinstance(result, dict) and result.get("status") == "activated":
                            result = {**result, "view_revision": self.versions.get(token, 0)}
                        sent, queued = result, None
                    elif name == "is_session_pinned":
                        sent, queued = bool(result), None
                    elif single_result:
                        sent, queued = result, None
                    elif name in ("commit_generated_title", "refresh_management_session"):
                        sent, queued = bool(result), False
                    else:
                        if not isinstance(result, tuple | list) or len(result) != 2:
                            raise ValueError("无效的会话提交回执")
                        sent, queued = result
                except Exception as error:
                    settled(None if single_result else False, error)
                else:
                    if single_result:
                        settled(sent, None)
                    else:
                        settled(sent, None, queued)

            submit(request, complete, *payload, **options)
            return
        return self._accept(token, name, args, None, request(*payload, **options))

    def _accept(self, token, name, args, _legacy, reply):
        if token not in self.clients:
            return None
        result, error, delta = reply
        self._refresh(token, delta)
        if error:
            if "busy" in error:
                raise BlockingIOError("生成中不能替换消息")
            raise RuntimeError("会话已更新，请检查最新消息后重试")
        if name == "edit_session" and args[0] == self.current.get(token) and args[1] == "rename":
            session, base = self.views[token][args[0]]
            for field in ("name", "topic_summary", "user_edited_title"):
                setattr(session, field, base[field])
        if isinstance(result, dict) and result.get("session_id") == self.current.get(token) and self.current.get(token):
            if name == "trigger_session_start_hook":
                return None
            if name in (
                "restore_history",
                "create_session",
                "get_current_session",
                "resolve_session_for_runner",
                "session_by_id",
            ):
                return self.views[token][self.current[token]][0]
        if name == "trigger_session_start_hook" and result:
            self._mirror(token, result)
            return None
        if name == "get_primary_agents":
            return [agent_policy.Agent.from_dict(item) for item in result]
        if name == "get_agent" and result:
            return agent_policy.Agent.from_dict(result)
        if name == "sessions":
            # 列表没有版本信息，不能覆盖当前会话的增量或未提交编辑。
            current = self.current.get(token)
            items = [
                self.views[token][current][0]
                if item["session_id"] == current
                else self._mirror(token, item, history=True)
                for item in result
            ]
            self._retire_views(token, self.views[token].keys() - {current})
            return items
        if name in ("get_current_session", "session_by_id"):
            # 按 ID 读取后台历史和列表读取使用相同的弱引用策略，避免查询一次就钉住整段历史。
            session = self._mirror(token, result, history=True)
            if session:
                self._retire_views(token, (session.session_id,))
            return session
        if name in (
            "restore_history",
            "create_session",
            "create_team_member",
            "create_detached_session",
            "resolve_session_for_runner",
        ):
            return self._mirror(token, result)
        if name == "forget_session" and args:
            self.views[token].pop(args[0], None)
            if inactive := self.clients[token].get("inactive"):
                session = inactive[0].pop(args[0], None)
                if session is not None:
                    inactive[1].pop(session, None)
            if self.current.get(token) == args[0]:
                self.current.pop(token, None)
        if name == "owned":
            return frozenset(result)
        return result

    def command(self, token, name, *args, **kwargs):
        if name == "attach":
            scope = kwargs.get("scope_id") or uuid4().hex
            try:
                if not self.clients:
                    self._watch()

                def refresh(delta):
                    self._refresh(token, delta)

                def receive_action(**kwargs):
                    if token in self.clients:
                        self._action(scope, **kwargs)

                client = open_client(scope, notification(receive_action), notification(refresh))
            except BaseException:
                if not self.clients:
                    self._unwatch()
                raise
            token = client["token"]
            self.clients[token] = client
            self.views[token] = {}
            return token
        if name == "detach":
            self.current.pop(token, None)
            self.versions.pop(token, None)
            self.stats.pop(token, None)
            self.views.pop(token, None)
            try:
                if client := self.clients.pop(token, None):
                    client["close"]()
            finally:
                if not self.clients:
                    self._unwatch()
            return
        if (
            name == "switch_session"
            and "expected_session_id" in kwargs
            and not self.clients[token].get("checked_session_switch")
        ):
            # 旧执行进程只接受下标。沿用旧版的列表读取，在发命令前核对一次目标。
            expected = kwargs.pop("expected_session_id")
            index = args[0] if args else kwargs.get("index")
            sessions = self.state(token, "sessions")
            if not sessions or not isinstance(index, int) or not 0 <= index < len(sessions):
                return False
            if sessions[index].session_id != expected:
                return False
        if name == "query_composer_history":
            (settled,) = args
            return self._request("state", token, "composer_history", (), {}, settled=settled)
        if name == "submit_subagent_history_cleanup":
            (settled,) = args
            return self._request("command", token, "cleanup_subagent_history", (), {}, settled=settled)
        if name == "query_history_pinned":
            settled, sid = args
            return self._request("state", token, "is_session_pinned", (sid,), {}, settled=settled)
        async_reads = {
            "query_team_inbox": "team_inbox_v1",
            "query_team_view": "team_view_snapshot",
            "query_team_management": "team_management_snapshot",
            "query_workspace_team_scope": "workspace_team_scope",
            "query_session_todos": "session_todos",
        }
        if name in async_reads:
            settled, sid = args
            read = async_reads[name]
            return self._request("state", token, read, (sid,), {}, settled=settled)
        if name == "submit_history_activation":
            settled, *payload = args
            client = self.clients[token]
            if not client.get("async_history_activation"):
                settled(None, RuntimeError("执行端版本不支持异步历史绑定"))
                return
            generation = client.get("history_activation_generation", 0) + 1
            client["history_activation_generation"] = generation
            kwargs["generation"] = generation
            return self._request("command", token, "activate_history", payload, kwargs, settled=settled)
        if name == "submit_shared_project":
            settled, *payload = args
            return self._request("command", token, "apply_shared_project", payload, kwargs, settled=settled)
        if name == "submit_startup_preparation":
            settled, preparation = args
            if preparation not in _STARTUP_PREPARATIONS:
                raise ValueError(f"无效的启动准备操作: {preparation}")
            return self._request("command", token, preparation, (), {}, settled=settled)
        if name == "submit_startup_workdir":
            settled, *payload = args
            return self._request("command", token, "sync_startup_workdir", payload, kwargs, settled=settled)
        if name in ("start_team_navigation", "leave_team_navigation", "team_template_action",
                    "team_activity_v1", "team_retry_v1"):
            settled, *payload = args
            return self._request("command", token, name, payload, kwargs, settled=settled)
        if name in ("submit_create_session", "submit_select_session"):
            settled, *payload = args
            command = "create_session" if name == "submit_create_session" else "select"
            return self._request("command", token, command, payload, kwargs, settled=settled)
        if name in ("commit_generated_title", "refresh_management_session"):
            settled, *payload = args
            return self._request("command", token, name, payload, kwargs, settled=settled)
        if name == "queue_message":
            settled, *payload = args
            return self._request("command", token, name, payload, kwargs, settled=settled)
        if name == "submit_message":
            settled, text = args
            kwargs["_receipt"] = True
            return self._request("command", token, "send_message_to_engine", (text,), kwargs, settled=settled)
        if name == "permissions":
            return self.clients[token]["permissions"](args[0])
        if name == "finalize_stop":
            args = (notification(args[0]),)
        return self._request("command", token, name, args, kwargs)

    def _unwatch(self):
        try:
            while self.watches:
                self.watches.pop()()
        finally:
            self._release_activity_watch()

    def state(self, token, name, *args, **kwargs):
        display = self.clients[token].get("display", {})
        if name == "supports_history_activation":
            return bool(self.clients[token].get("async_history_activation"))
        if name == "navigation_projection_current":
            return self.current.get(token) == args[0] and self.versions.get(token, 0) == args[1]
        if name == "display":
            if args and args[0] and args[0] == self.current.get(token) == display.get("selected"):
                return deepcopy({**display, **(self.clients[token].get("settlement") or {})})
            return {}
        if name == "selected" and "selected" in display and token in self.current:
            return display["selected"]
        if args and args[0] == self.current.get(token) and token in self.stats:
            if name == "worker" and kwargs.get("details") == "cache":
                return self.stats[token][0]
            if name == "get_last_cache_stats":
                return self.stats[token][1]
        if name in ("session_by_id", "get_current_session") and args and args[0] and args[0] == self.current.get(token):
            return self.views[token][args[0]][0]
        if name == "get_current_session" and not args and not kwargs:
            if token not in self.current:
                self._refresh(token, self.clients[token]["snapshot"]())
            sid = self.current.get(token)
            return self.views[token][sid][0] if sid else None
        if (
            name == "get_context_usage_snapshot"
            and args
            and isinstance(args[0], chat_session.ChatSession)
            and self.clients[token].get("context_usage_by_id")
        ):
            session = args[0]
            if self._known_session(token, session.session_id) is session:
                reply = self._request("state", token, "context_usage_by_id", (session.session_id, *args[1:]), kwargs)
                if reply is not None and reply[0]:
                    return reply[1]
                # 后端可能刚淘汰了会话，保持原来从完整记录构造临时视图的语义。
        return self._request("state", token, name, args, kwargs)
