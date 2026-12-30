"""私有套接字上双向传输 JSON 帧。读线程只做解帧和唤醒，应用代码由所属进程调度。"""

import itertools
import json
import socket
import struct
import threading
from concurrent.futures import Future
from dataclasses import asdict, is_dataclass
from enum import Enum
from pathlib import Path

from .dependencies import dispatch

_LIMIT = 128 * 1024 * 1024
_ERRORS = {cls.__name__: cls for cls in (ValueError, KeyError, TypeError, PermissionError, LookupError, RuntimeError)}


def _encode(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, set | frozenset):
        return list(value)
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"不支持传输 {type(value).__name__}")


class Channel:
    def __init__(self, sock, handler, disconnected):
        self.socket = sock
        self.handler = handler
        self.disconnected = disconnected
        self.pending = {}
        self.sequence = itertools.count(1)
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.writing = threading.Lock()

    def start(self):
        threading.Thread(target=self._read, name="backend-reader", daemon=True).start()

    def close(self):
        with self.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            pending, self.pending = self.pending, {}
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()
        for future in pending.values():
            future.set_exception(ConnectionError("后端连接已断开"))
        dispatch.post(self.disconnected)

    def send(self, **frame):
        raw = json.dumps(frame, default=_encode, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(raw) > _LIMIT:
            raise ValueError("消息超出进程通信上限")
        with self.writing:
            self.socket.sendall(struct.pack("!I", len(raw)) + raw)

    def call(self, operation, *, timeout=30, **data):
        request = next(self.sequence)
        future = Future()
        with self.lock:
            if self.closed.is_set():
                raise ConnectionError("后端连接已断开")
            self.pending[request] = future
        try:
            self.send(request=request, op=operation, data=data)
            return future.result(timeout)
        except TimeoutError:
            raise TimeoutError(f"等待后端 {operation} 超时") from None
        finally:
            with self.lock:
                self.pending.pop(request, None)

    def _read(self):
        try:
            with self.socket.makefile("rb") as stream:
                while header := stream.read(4):
                    length, = struct.unpack("!I", header)
                    if length > _LIMIT:
                        break
                    frame = json.loads(stream.read(length))
                    if "reply" not in frame:
                        dispatch.post(lambda packet=frame: self._deliver(packet))
                        continue
                    with self.lock:
                        future = self.pending.pop(frame["reply"], None)
                    if future is not None:
                        if error := frame.get("error"):
                            future.set_exception(_ERRORS.get(error, RuntimeError)(frame["message"]))
                        else:
                            future.set_result(frame["result"])
        except (OSError, ValueError, struct.error):
            pass
        finally:
            self.close()

    def _deliver(self, frame):
        if self.closed.is_set():
            return
        request = frame.get("request")
        try:
            result = self.handler(frame["op"], **frame["data"])
            if request:
                self.send(reply=request, result=result)
        except Exception as exc:
            if not request:
                raise
            self.send(reply=request, error=type(exc).__name__, message=str(exc))
