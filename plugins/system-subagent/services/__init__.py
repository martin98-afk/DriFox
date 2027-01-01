"""按会话连接托管子任务。视图仅订阅进度、显示审批和查询日志。"""

from concurrent.futures import Future
from functools import partial

from drifox_zero.sdk import MainTimer, is_main_thread, post_to_main, use
from loguru import logger

from .manager_module import load_manager_module
from .thread_store import AgentThreadStore

child_session = use("service.tool_service:child_session")


class Managers:
    def __init__(self, pool, hold_reload):
        self.pool = pool
        self._hold_reload = hold_reload
        self._holds = {}
        self.module = None
        self.active = {}
        self.closed = False
        self.delivery = MainTimer(self._deliver, 1000, repeat=True)
        self.burst = MainTimer(self._deliver, 180)

    def _schedule_mail(self):
        # 从首封开始计时，后续到达不延长窗口。原心跳继续兜底重启恢复、补存和跨进程来信。
        if self.active and not self.closed and not self.burst.active:
            self.burst.start()

    def _mail_ready(self):
        try:
            post_to_main(self._schedule_mail)
        except Exception:  # 通知已落库，主循环退出时不能把成功汇报改判为失败。
            logger.debug("[system-subagent] 通知已保存，等待常规轮询")

    def _started(self, scope_id, *_):
        if scope_id in self.active and scope_id not in self._holds:
            self._holds[scope_id] = self._hold_reload()

    def _release(self, scope_id):
        release = self._holds.pop(scope_id, None)
        if release is not None:
            release()

    def _deliver(self):
        if self.burst.active:
            return
        for scope_id, (manager, _) in tuple(self.active.items()):
            try:
                # 结束信号早于父会话的保存回执。等收件箱交付完成再允许服务换代。
                pending = manager.deliver_parent_events()
                if not pending and scope_id in self._holds and not manager.get_running_tasks():
                    self._release(scope_id)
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
        module = self.module
        if module is None:
            module = load_manager_module()
        manager = module.create_manager(caps=self.pool, parent=parent)
        db = self.pool["storage.db"]
        store = module.SubAgentTaskStore(db)
        threads = (
            AgentThreadStore(db, module.SubAgentExecutor.process_id, on_mail=self._mail_ready)
            if db is not None else None
        )
        if first:
            if threads is not None:
                threads.prepare_with_tasks(store)
            store.import_legacy()
        manager.set_task_store(store)
        if threads is not None:
            manager.thread_store = threads
            if first:
                # 一个服务托管所有窗口。新开窗口不能清理其他窗口的在途任务。
                threads.recover_retired_service(store)
        self.module = module
        # 统一命令同时负责可靠投递和空闲唤醒。后台会话始终按原连接定向。
        manager.set_session_send(partial(self.pool["session.send"], window_id=scope_id))
        self.active[scope_id] = manager, parent.on_close(lambda: self.drop(scope_id))
        manager.task_started.connect(partial(self._started, scope_id))
        manager.start_stall_detector()
        if not self.delivery.active:
            self.delivery.start()
        return manager

    def drop(self, scope_id, *, persist=True):
        pair = self.active.pop(scope_id, None)
        if pair:
            manager, disconnect = pair
            try:
                disconnect()
                manager.cancel_all("父会话连接已关闭", persist=persist)
            finally:
                try:
                    manager.retired.emit()
                finally:
                    self._release(scope_id)
        if not self.active:
            self.delivery.stop()
            self.burst.stop()

    def close(self, *, persist=True):
        self.closed = True
        for scope_id in tuple(self.active):
            self.drop(scope_id, persist=persist)


def register_services(pool):
    def provide(ready):
        managers = Managers(ready, pool.hold_reload)
        # 服务撤销后数据库能力会立即失效。宿主停止时先归档仍在等待模型的任务。
        events = ready.branch("ui.events")
        events["ui.events"]()["subscribe"]("plugin.host.stopping", lambda _: managers.close())
        ready.on_dispose(partial(managers.close, persist=False))
        ready.provide("service.system-subagent:runtime", managers.get)

    pool.inject(
        ["plugin.config.read", "model.config", "model.config_for", "storage.db", "session.send", "ui.events"], provide
    )
