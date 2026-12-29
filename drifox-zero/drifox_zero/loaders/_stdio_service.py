"""无状态跨语言服务。宿主选择运行时，子进程只接收逐行 JSON，不能反向调用宿主。"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import signal
import subprocess
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, SimpleQueue

from ._service_worker import _LIMIT

logger = logging.getLogger(__name__)

RUNTIME_ENV = "DRIFOX_SERVICE_RUNTIMES"


@dataclass(frozen=True, slots=True)
class StdioSpec:
    runtime: str
    entry: str
    _runtimes: Mapping[tuple[Path, str], str] | None = field(default=None, repr=False, compare=False)

    @classmethod
    def parse(cls, value, *, runtimes=None):
        if not isinstance(value, dict) or set(value) != {"runtime", "entry"}:
            raise ValueError("stdio 需要且仅允许 runtime 和 entry")
        runtime, entry = value["runtime"], value["entry"]
        if not isinstance(runtime, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", runtime):
            raise ValueError("stdio.runtime 必须是宿主配置的运行时标识")
        if (
            not isinstance(entry, str)
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", entry)
            or entry.endswith(".")
            or (os.name == "nt" and os.path.isreserved(entry))
        ):
            raise ValueError("stdio.entry 必须是组件目录内的单个普通文件名")
        return cls(runtime, entry, runtimes)

    def executable(self, directory):
        # 绑定到完整插件目录。另一个来源的同名插件不能继承授权。
        root = directory.resolve(strict=True)
        if self._runtimes is not None:
            configured = self._runtimes.get((root, self.runtime))
            if configured is None:
                raise PermissionError(f"未为 {root.name} 授权 {self.runtime}")
        else:
            try:
                configured = json.loads(os.environ.get(RUNTIME_ENV, "{}"))[str(root)][self.runtime]
            except (ValueError, KeyError, TypeError, RecursionError) as exc:
                raise PermissionError(f"请在 {RUNTIME_ENV} 为该插件配置 {self.runtime} 的绝对路径") from exc
        if not isinstance(configured, str) or not Path(configured).is_absolute():
            raise PermissionError("运行时需要宿主指定绝对路径")
        executable = Path(configured).resolve(strict=True)
        if (
            not executable.is_file()
            or executable.is_relative_to(root)
            or not os.access(executable, os.X_OK)
            or (os.name == "nt" and executable.suffix.lower() != ".exe")
        ):
            raise PermissionError("请指定插件目录之外的可信可执行文件")
        return executable


def encode_request(cid, args, kwargs):
    body = json.dumps([cid.rsplit(":", 1)[1], args, kwargs], ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    # 序号由持有调用锁的工作进程分配。先校验可序列化性，输入错误不能导致健康进程被回退。
    data = body[1:].encode()
    if len(data) + 22 > _LIMIT:
        raise ValueError("服务消息超过 4 MiB")
    return data


def _terminate(process):
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS 对已退出而尚未回收的进程组也可能返回 EPERM。
        if process.poll() is None:
            process.kill()


class StdioLifetime:
    """卸载时中断已启动的进程，并拒绝仍在准备的候选。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False
        self._children = set()

    def check_start(self):
        # 在复制完快照后才签发启动许可。已获许可的在途启动由 attach 再次核对。
        with self._lock:
            if self._closed:
                raise RuntimeError("服务已卸载")

    def attach(self, process):
        with self._lock:
            if self._closed:
                raise RuntimeError("服务已卸载")
            self._children.add(process)

    def release(self, process):
        with self._lock:
            self._children.discard(process)

    def close(self):
        with self._lock:
            self._closed = True
            for process in self._children:
                _terminate(process)


def _reject_constant(_):
    raise ValueError("只允许有限 JSON 数字")


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("只允许有限 JSON 数字")
    return result


class StdioWorker:
    """一问一答。管道读写放在同一个线程，超时覆盖写入和读取，最多一个在途请求。"""

    stateful = False

    def __init__(
        self, path, ids, timeout, spec, executable, lifetime, *, component="services", revisions=None, before_start=None
    ):
        from .process_service import _copy

        self.timeout = timeout
        self._sequence = 0
        self._lifetime = lifetime
        self._requests = SimpleQueue()
        self._responses = SimpleQueue()
        self._temp = tempfile.TemporaryDirectory(prefix="drifox-stdio-")
        self._thread = None
        self.process = None
        try:
            directory = Path(self._temp.name)
            if component not in ("services", "ui"):
                raise ValueError("未知独立进程组件")
            _copy(path, directory, component, private=True, revisions=revisions)
            folder = directory / component
            entry = folder / spec.entry
            if not entry.is_file():
                raise ValueError("缺少跨语言服务入口")
            env: dict[str, str] = {}
            if os.name == "nt":
                env.update({key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ})
            if before_start is not None:
                before_start()
            lifetime.check_start()
            self.process = subprocess.Popen(
                [str(executable), str(entry)],
                cwd=folder,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                close_fds=True,
                start_new_session=os.name == "posix",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            lifetime.attach(self.process)
            self._thread = threading.Thread(
                target=self._exchange, args=(self.process,), name="service-stdio", daemon=True
            )
            self._thread.start()
            actions = self._receive()
            expected = [cid.rsplit(":", 1)[1] for cid in ids]
            if not isinstance(actions, list) or sorted(actions) != sorted(expected):
                raise ValueError("跨语言服务操作与清单不一致")
        except BaseException:
            self.close()
            raise

    def is_alive(self):
        return self.process is not None and self.process.poll() is None

    def _exchange(self, process):
        try:
            with process.stdin as writer, process.stdout as reader:
                while True:
                    line = reader.readline(_LIMIT + 2)
                    if not line.endswith(b"\n") or len(line) > _LIMIT + 1:
                        raise ValueError("服务响应未结束或超过 4 MiB")
                    self._responses.put(line)
                    data = self._requests.get()
                    if data is None:
                        return
                    writer.write(data)
                    writer.flush()
        except OSError, ValueError:
            self._responses.put(None)

    def _receive(self):
        from .process_service import ServiceError

        try:
            line = self._responses.get(timeout=self.timeout)
        except Empty as exc:
            raise TimeoutError("跨语言服务超时") from exc
        if line is None:
            raise EOFError("跨语言服务通信中断")
        reply = json.loads(line.decode("utf-8"), parse_constant=_reject_constant, parse_float=_finite_float)
        if (
            not isinstance(reply, list)
            or len(reply) != 3
            or type(reply[0]) is not int
            or reply[0] != self._sequence
            or type(reply[1]) is not bool
        ):
            raise ValueError("跨语言服务响应或请求序号无效")
        if not reply[1]:
            raise ServiceError("跨语言服务拒绝本次操作")
        return reply[2]

    def request(self, data):
        self._sequence += 1
        self._requests.put(b"[" + str(self._sequence).encode() + b"," + data + b"\n")
        return self._receive()

    def call(self, operation, *args):
        if operation in {"dump", "checkpoint"}:
            return None
        if operation != "health" or self.request(b'"@health",[],{}]') is not True:
            raise ValueError("跨语言服务不支持状态迁移或未通过健康检查")

    def close(self):
        process = self.process
        try:
            if process is not None:
                self.process = None
                self._lifetime.release(process)
                self._requests.put(None)
                _terminate(process)
                process.wait(timeout=2)
                if self._thread is not None and self._thread.ident is not None:
                    self._thread.join(timeout=1)
                else:
                    for stream in (process.stdin, process.stdout):
                        if stream is not None:
                            stream.close()
        except OSError, subprocess.TimeoutExpired:
            logger.warning("外部服务进程清理失败", exc_info=True)
        finally:
            try:
                self._temp.cleanup()
            except OSError:
                logger.warning("外部服务工作目录清理失败", exc_info=True)
