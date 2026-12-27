"""按会话连接托管子任务。视图仅订阅进度、显示审批和查询日志。"""

from concurrent.futures import Future
from functools import partial

from drifox_zero.sdk import MainTimer, is_main_thread, post_to_main, use
from loguru import logger

from .manager_module import load_manager_module
from .thread_store import AgentThreadStore

child_session = use("service.tool_runtime:child_session")


class Managers:
    def __init__(self, pool):
        self.pool = pool
        self.module = None
        self.active = {}
        self.closed = False
        self.delivery = MainTimer(self._deliver, 1000, repeat=True)

    def _deliver(self):
        for manager, _ in tuple(self.active.values()):
            try:
                manager.deliver_parent_events()
            except Exception:
                logger.exception("[system-subagent] 父会话通知暂缓投递")

    def get(self, scope_id):
        # 工具也可以从工作线程首次请求。主循环负责创建实例和连接事件。
        if is_main_thread():
            return self._get(scope_id)
        pending = Future()

        def run():
            if not pending.set_running_or_notify_cancel():
                return
            try:
                pending.set_result(self._get(scope_id))
            except Exception as exc:
                pending.set_exception(exc)

        if not post_to_main(run):
            return None
        try:
            return pending.result(timeout=10)
        except TimeoutError:
            pending.cancel()
            return None

    def _get(self, scope_id):
        if self.closed or not scope_id:
            return None
        if scope_id in self.active:
            return self.active[scope_id][0]
        try:
            parent = child_session(scope_id)
        except PermissionError:
            # 组件可能先于提供进程完成热更新。稍后绑定，避免每个刷新节拍重复报错。
            if not getattr(self, "_waiting", False):
                logger.warning("[system-subagent] 正在等待工具运行时发布子任务服务")
                self._waiting = True
            return None
        self._waiting = False
        if parent is None:
            return None
        first = self.module is None
        if first:
            self.module = load_manager_module()
        module = self.module
        manager = module.create_manager(caps=self.pool, parent=parent)
        db = self.pool["storage.db"]
        store = module.SubAgentTaskStore(db)
        if first:
            store.import_legacy()
        manager.set_task_store(store)
        if db is not None:
            manager.thread_store = AgentThreadStore(db, module.SubAgentExecutor.process_id)
        # 统一命令同时负责可靠投递和空闲唤醒。后台会话始终按原连接定向。
        manager.set_session_send(partial(self.pool["session.send"], window_id=scope_id))
        self.active[scope_id] = manager, parent.on_close(lambda: self.drop(scope_id))
        manager.start_stall_detector()
        if not self.delivery.active:
            self.delivery.start()
        return manager

    def drop(self, scope_id):
        pair = self.active.pop(scope_id, None)
        if pair:
            manager, disconnect = pair
            disconnect()
            manager.cancel_all("父会话连接已关闭")
        if not self.active:
            self.delivery.stop()

    def close(self):
        self.closed = True
        for scope_id in tuple(self.active):
            self.drop(scope_id)


def register_services(pool):
    def provide(ready):
        managers = Managers(ready)
        # 服务撤销后数据库能力会立即失效。宿主停止时先归档仍在等待模型的任务。
        events = ready.branch("ui.events")
        events["ui.events"]()["subscribe"]("plugin.host.stopping", lambda _: managers.close())
        ready.on_dispose(managers.close)
        ready.provide("service.system-subagent:runtime", managers.get)

    pool.inject(["plugin.config.read", "model.config", "model.config_for", "storage.db", "session.send", "ui.events"], provide)
