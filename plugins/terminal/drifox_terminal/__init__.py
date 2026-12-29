"""终端插件私有的 PTY 与任务管理。"""

import atexit
import threading


class TaskStore:
    """保留正在运行的 PTY 及其锁。换代的实现继续使用同一份任务表和卸载回调。"""

    def __init__(self):
        self.tasks = {}
        self.lock = threading.RLock()
        self.callbacks = []

    def shutdown(self):
        with self.lock:
            tasks = tuple(self.tasks.values())
            self.tasks.clear()
            for task in tasks:
                task.stopping.set()
        for task in tasks:
            task.thread.join(5)


shared_store = TaskStore()
atexit.register(shared_store.shutdown)
