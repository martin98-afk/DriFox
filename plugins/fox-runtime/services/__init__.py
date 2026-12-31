"""只读服务随能力池换代和卸载，不暴露可写审计器。"""

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from drifox_zero.capabilities.references import RemoteCall
from fox_runtime.governance import RunJournal
from fox_runtime.observations import SECTIONS, RuntimeViews


class HookSubscriptions:
    """按游标读取最近一轮。插件回调只在主循环执行，不能阻塞运行线程或参与审批。"""

    def __init__(self, read):
        self.read = read
        self.listeners = {}
        self.timer: Any = None
        self.closed = False

    def subscribe(self, session_id, callback, *, task_id=""):
        from drifox_zero.sdk import MainTimer, is_main_thread

        if self.closed or not callable(is_main_thread) or not is_main_thread() or not callable(MainTimer):
            raise RuntimeError("请在主线程订阅已加载的 Fox 服务")
        if not isinstance(session_id, str) or not session_id or not isinstance(task_id, str) or not callable(callback):
            raise ValueError("需要会话 ID、可选任务 ID 和回调")
        handle = object()
        run_id, after = "", 0
        check = callback.check if isinstance(callback, RemoteCall) else None

        def deliver():
            nonlocal run_id, after
            # 即使没有新事件，也不能让被撤权的远端监听一直空转。
            if check:
                check()
            row = self.read(session_id, task_id=task_id, run_id=run_id, after=after)
            if row and row["events"]:
                run_id, after = row["run_id"], row["events"][-1]["seq"]
                callback(row)

        def disconnect():
            if self.listeners.pop(handle, None) is not None and not self.listeners and self.timer:
                self.timer.stop()

        if self.timer is None:
            self.timer = MainTimer(self.flush, 150, repeat=True)
        if not self.listeners:
            self.timer.start()
        self.listeners[handle] = deliver, disconnect
        try:
            if check:
                # 跨进程订阅的退订函数也有权限保护。宿主作用域关闭时，客户端
                # 未必还能调用它，因此必须在远端本次租约上登记同一清理动作。
                check()
                scope = getattr(check, "scope", None)
                if scope is not None:
                    stop = scope.on_dispose(disconnect)
                    if handle in self.listeners:
                        self.listeners[handle] = deliver, stop
                    else:
                        stop()
                    # 观察回调没有返回值契约。不要让前端回调阻塞运行进程主循环。
                    callback.notify = True
                    return stop
            return disconnect
        except BaseException:
            disconnect()
            raise

    def flush(self):
        for handle in tuple(self.listeners):
            if item := self.listeners.get(handle):
                deliver, stop = item
                try:
                    deliver()
                except Exception:
                    stop()

    def close(self):
        self.closed = True
        for _, stop in tuple(self.listeners.values()):
            stop()
        if self.timer:
            self.timer.stop()


def register_services(pool):
    views = RuntimeViews()
    pool.on_dispose(views.close)
    services: dict[str, Callable] = {f"service.fox-runtime:{key}": views.reader(key) for key in SECTIONS}
    def turn(session_id, turn_id):
        if views.closed or not all(isinstance(s, str) and 0 < len(s) <= 512 for s in (session_id, turn_id)):
            return None
        if data := views.turn(session_id, turn_id):
            return data
        try:
            getter = pool["storage.data_dir"]
            root = getter() if callable(getter) else getter
            if root:
                path = Path(root) / "plugin_data" / "fox-runtime" / "runs.sqlite3"
                return RunJournal.read_metrics(path, session_id, turn_id)
        except (KeyError, OSError, sqlite3.Error, ValueError):
            # 老版本审计库没有轮次投影，不回退到其他轮次。
            return None
        return None

    services["service.fox-runtime:turn"] = turn
    services["service.fox-runtime:describe"] = views.describe
    services["service.fox-runtime:receipts"] = views.receipts
    services["service.fox-runtime:totals"] = views.totals
    subscriptions = HookSubscriptions(services["service.fox-runtime:hooks"])
    pool.on_dispose(subscriptions.close)
    services["service.fox-runtime:subscribe"] = subscriptions.subscribe
    pool.provide_many(services)
