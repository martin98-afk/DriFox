"""终端插件拥有的后台 PTY。每次运行有独立的进程树和可回放的原始终端流。"""

import codecs
import os
import queue
import re
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from loguru import logger

from drifox_zero.sdk import caps_for

from . import TaskStore, shared_store
from .shell import PlatformPty


class TerminalTask:
    def __init__(self, command, workspace, cwd, policy, window_id):
        self.task_id = f"bg_{uuid.uuid4().hex[:8]}"
        self.command = command
        self.window_id = window_id
        self.started_at = time.monotonic()
        self.workspace = workspace
        self.cwd = cwd
        self.finished_at = 0.0
        self.status = "running"
        self.returncode = None
        self._lock = threading.Lock()
        self._input = queue.SimpleQueue()
        self.stopping = threading.Event()
        shell, args = policy["prepare"](command, cwd, workspace)
        self._record = tempfile.TemporaryFile("w+b")
        try:
            self.terminal = PlatformPty(shell, str(cwd), 100, 30, args=args, policy=policy)
        except BaseException:
            self._record.close()
            raise
        self.pid = self.terminal.pid

    def discard_record(self):
        with self._lock:
            self._record.close()

    def read(self, offset):
        with self._lock:
            if self._record.closed:
                return b"", True
            self._record.seek(offset)
            data = self._record.read(32768)
            return data, not data and self.status != "running"

    def tail(self, lines):
        with self._lock:
            if self._record.closed:
                return ""
            pos = self._record.seek(0, os.SEEK_END)
            blocks = []
            newlines = 0
            while pos and newlines <= lines:
                size = min(32768, pos)
                pos -= size
                self._record.seek(pos)
                block = self._record.read(size)
                blocks.append(block)
                newlines += block.count(b"\n")
        text = b"".join(reversed(blocks)).decode("utf-8", "replace")
        text = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))", "", text)
        return "\n".join(text.splitlines()[-lines:])

    def transcript(self):
        offset = 0
        decoder = codecs.getincrementaldecoder("utf-8")()
        while True:
            data, done = self.read(offset)
            if done:
                return
            offset += len(data)
            yield decoder.decode(data)

    def write(self, text):
        if self.status == "running":
            self._input.put(text)

    def resize(self, cols, rows):
        if self.status == "running":
            self._input.put((cols, rows))

    def _append(self, data):
        with self._lock:
            self._record.seek(0, os.SEEK_END)
            self._record.write(data.encode("utf-8", "replace"))

    def run(self, notify):
        pending = ""
        outcome = "completed"
        try:
            while not self.stopping.is_set():
                try:
                    action = self._input.get_nowait()
                except queue.Empty:
                    action = None
                if isinstance(action, str):
                    self.terminal.write(action)
                elif action is not None:
                    self.terminal.resize(*action)
                data = self.terminal.read()
                if data:
                    if sys.platform == "win32":
                        # ConPTY 首次启动会等待 DA1 应答，此时工作台可能尚未打开。
                        data = pending + data
                        pending = ""
                        if "\x1b[c" in data:
                            self.terminal.write("\x1b[?1;2c")
                            data = data.replace("\x1b[c", "")
                        for prefix in ("\x1b[", "\x1b"):
                            if data.endswith(prefix):
                                pending = prefix
                                data = data[: -len(prefix)]
                                break
                    self._append(data)
                elif action is None:
                    self.stopping.wait(0.015)
        except EOFError as exc:
            self.returncode = exc.args[0] if exc.args else None
        except Exception as exc:
            outcome = "failed"
            self._append(f"\r\n[终端错误：{exc}]\r\n")
        finally:
            try:
                self.terminal.close()
                del self.terminal
            finally:
                with self._lock:
                    self.status = "stopped" if self.stopping.is_set() else outcome
                    self.finished_at = time.monotonic()
                notify(self.status, self, "")


class BackgroundTaskManager:
    def __init__(self, store=None):
        store = store if store is not None else TaskStore()
        self._tasks = store.tasks
        self._lock = store.lock
        self._callbacks = store.callbacks
        self.shutdown = store.shutdown

    def on_task_event(self, callback):
        with self._lock:
            self._callbacks.append(callback)

    def _emit(self, event, task, detail):
        with self._lock:
            callbacks = tuple(self._callbacks)
        for callback in callbacks:
            try:
                callback(event, task.task_id, task.status, detail)
            except Exception:
                logger.exception("终端任务状态回调失败")

    def start(self, command, cwd=None, *, workspace=None, policy=None, window_id=""):
        try:
            if policy is None:
                policy = caps_for("process.policy", plugin="terminal", surface="tool")
            if policy is None:
                raise RuntimeError("终端插件缺少 process.policy 能力")
            root = Path(workspace or Path.cwd()).resolve()
            with self._lock:
                task = TerminalTask(command, root, (root / (cwd or ".")).resolve(), policy, window_id)
                task.thread = threading.Thread(target=task.run, args=(self._emit,), daemon=True)
                self._tasks[task.task_id] = task
                try:
                    task.thread.start()
                except RuntimeError:
                    del self._tasks[task.task_id]
                    try:
                        task.terminal.close()
                    finally:
                        task.discard_record()
                    raise
                self._emit("started", task, command)
            self.tasks_for_window(window_id)
            return task.task_id, f"✅ 后台任务已启动\n- 任务ID: {task.task_id}\n- PID: {task.pid}\n- 命令: {command}"
        except Exception as exc:
            return "", f"❌ 启动失败: {exc}"

    def get(self, task_id, window_id=""):
        with self._lock:
            task = self._tasks.get(task_id)
            return task if task and task.window_id == window_id else None

    def forget_finished(self, task_id, window_id):
        with self._lock:
            task = self.get(task_id, window_id)
            if task is None or task.status == "running":
                return False
            del self._tasks[task_id]
            task.discard_record()
            return True

    def tasks_for_window(self, window_id):
        with self._lock:
            finished = sorted((t for t in self._tasks.values() if t.finished_at), key=lambda t: t.finished_at)
            for task in finished[:-20]:
                if time.monotonic() - task.finished_at > 1800:
                    self.forget_finished(task.task_id, task.window_id)
            return [task for task in reversed(self._tasks.values()) if task.window_id == window_id]

    def stop(self, task_id, window_id=""):
        task = self.get(task_id, window_id)
        if task is None:
            return False, f"❌ 任务不存在: {task_id}"
        if task.status != "running":
            return False, f"❌ 任务已结束 (状态: {task.status})"
        task.stopping.set()
        task.thread.join(5)
        if task.thread.is_alive():
            return False, f"❌ 等待终端停止超时: {task_id}"
        return True, f"✅ 已终止任务: {task_id} (PID: {task.pid})"

    def list_tasks(self, window_id=""):
        tasks = self.tasks_for_window(window_id)
        if not tasks:
            return "📭 暂无后台任务"
        return "\n".join(f"{t.task_id}  {t.status}  PID {t.pid}  {t.command}" for t in tasks)

    def snapshot(self, window_id=""):
        """运行中在前、其余按结束时间倒序；带时长与输出尾部预览。"""
        now = time.monotonic()
        tasks = self.tasks_for_window(window_id)
        running = sorted((t for t in tasks if t.status == "running"), key=lambda t: t.started_at, reverse=True)
        finished = sorted((t for t in tasks if t.status != "running"), key=lambda t: t.finished_at, reverse=True)
        summary = []
        for task in running + finished:
            end = task.finished_at or now
            summary.append({
                "id": task.task_id,
                "command": task.command,
                "dir": task.cwd.name or str(task.cwd),
                "cwd": str(task.cwd),
                "pid": task.pid,
                "status": task.status,
                "failed": task.status == "failed" or (task.status == "completed" and task.returncode not in (0, None)),
                "returncode": task.returncode,
                "elapsed": max(0.0, end - task.started_at),
                "tail": task.tail(2),
            })
        return summary

    def get_logs(self, task_id, lines=100, window_id=""):
        task = self.get(task_id, window_id)
        if task is None:
            return f"❌ 任务不存在: {task_id}"
        output = task.tail(max(1, int(lines or 100)))
        return f"任务: {task_id}\n状态: {task.status}\nPID: {task.pid}\n命令: {task.command}\n---\n{output}"


manager = BackgroundTaskManager(shared_store)
