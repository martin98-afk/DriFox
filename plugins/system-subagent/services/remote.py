"""桌面任务投影。执行器、任务库和授权请求由后端服务持有。"""

from functools import partial
from uuid import uuid4

from drifox_zero.sdk import ServiceEvent

_SIGNALS = ("batch_finished", "permission_requested", "task_started", "task_finished", "delivery_status")
_HISTORY = frozenset({"history", "log_headers", "log_page", "thread_for_turn", "turn_headers", "find_turn"})
_METHODS = frozenset({
    "inherited_turn",
    "execute_task", "get_running_tasks", "get_finished_tasks", "get_task_logs", "latest_task_for_session",
    "respond_permission", "task_failed", "task_snapshot", "running_snapshot", "stop_task", "cancel_task",
    "get_tasks_status_with_details", "get_all_active_tasks_with_details", "list_profiles", "list_model_profiles",
    "control_thread", "send_result", "received", "list_active_tasks",
})


class Backend:
    def __init__(self, port, managers):
        self.port = port
        self.managers = managers
        self.release = port.bind(self.invoke)
        self.connected = {}
        self.subscriptions = {}

    def invoke(self, name, scope, *args, **kwargs):
        manager = self.managers.get(scope)
        if manager is None:
            raise LookupError("子任务所属会话已关闭")
        if name == "attach":
            if self.connected.get(scope) is not manager:
                self.connected[scope] = manager
                for event in _SIGNALS:
                    getattr(manager, event).connect(partial(self.port.notify, event, scope))
            return True
        if name == "subscribe":
            key, task, names = args
            stop = manager.subscribe_task(task, **{n: partial(self.port.notify, "progress", scope, key, n) for n in names})
            if stop:
                self.subscriptions[scope, key] = stop
            return bool(stop)
        if name == "unsubscribe":
            if stop := self.subscriptions.pop((scope, args[0]), None):
                stop()
            return
        if name in _HISTORY:
            return getattr(manager.thread_store, name)(*args, **kwargs)
        if name not in _METHODS:
            raise ValueError("未知子任务操作")
        return getattr(manager, name)(*args, **kwargs)

    def close(self):
        self.release()
        for stop in self.subscriptions.values():
            stop()
        self.connected.clear()
        self.subscriptions.clear()


class TaskHistory:
    def __init__(self, port, scope):
        self.port = port
        self.scope = scope

    def __getattr__(self, name):
        if name not in _HISTORY:
            raise AttributeError(name)
        return partial(self.port.call, name, self.scope)


class TaskView:
    batch_finished = ServiceEvent()
    permission_requested = ServiceEvent()
    task_started = ServiceEvent()
    task_finished = ServiceEvent()
    delivery_status = ServiceEvent()

    def __init__(self, port, scope):
        self.port = port
        self.scope = scope
        self.thread_store = TaskHistory(port, scope)
        self.callbacks = {}

    def __getattr__(self, name):
        if name not in _METHODS:
            raise AttributeError(name)
        return partial(self.port.call, name, self.scope)

    def subscribe_task(self, task, **callbacks):
        key = uuid4().hex
        if not self.port.call("subscribe", self.scope, key, task, list(callbacks)):
            return None
        self.callbacks[key] = callbacks

        def stop():
            if self.callbacks.pop(key, None):
                self.port.call("unsubscribe", self.scope, key)

        return stop


class Frontend:
    def __init__(self, port, hold):
        self.port = port
        self.hold = hold
        self.views = {}
        self.holds = {}
        self.release = port.bind(self.event)

    def get(self, scope):
        if scope not in self.views:
            try:
                self.port.call("attach", scope)
            except (LookupError, ConnectionError):
                return None
            self.views[scope] = TaskView(self.port, scope)
        return self.views[scope]

    def event(self, name, scope, *args):
        view = self.views.get(scope)
        if view is None:
            return
        if name == "progress":
            key, event, *values = args
            if callback := view.callbacks.get(key, {}).get(event):
                callback(*values)
        elif name in _SIGNALS:
            if name == "task_started" and scope not in self.holds:
                self.holds[scope] = self.hold()
            getattr(view, name).emit(*args)
            if name == "task_finished" and scope in self.holds and not view.get_running_tasks():
                self.holds.pop(scope)()

    def close(self, **_):
        self.release()
        for release in self.holds.values():
            release()
        self.holds.clear()
        self.views.clear()
