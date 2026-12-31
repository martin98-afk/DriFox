"""独立服务进程协议。父进程只接收有限长度的 JSON，不反序列化子进程对象。"""

import importlib.util
import inspect
import json
import os
import struct
import sys
import time
from pathlib import Path

_LIMIT = 4 * 1024 * 1024


def encode(value, *, default=None, limit=_LIMIT):
    data = json.dumps(value, default=default, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > limit:
        raise ValueError(f"服务消息超过 {limit // 1048576} MiB")
    return struct.pack("!I", len(data)) + data


def receive(channel, deadline=None, *, limit=_LIMIT):
    def read(length):
        data = bytearray(length)
        view = memoryview(data)
        while view:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("独立服务超时")
                channel.settimeout(remaining)
            count = channel.recv_into(view)
            if not count:
                raise EOFError("独立服务已退出")
            view = view[count:]
        return data

    (size,) = struct.unpack("!I", read(4))
    if size > limit:
        raise ValueError(f"服务消息超过 {limit // 1048576} MiB")
    return json.loads(read(size))


class _Exports:
    def __init__(self):
        self.actions = {}

    def provide(self, cid, callback):
        if not isinstance(cid, str) or not callable(callback) or cid in self.actions:
            raise TypeError("独立服务声明无效")
        self.actions[cid] = callback

    def provide_many(self, actions):
        for cid, callback in actions.items():
            self.provide(cid, callback)


def serve_restricted(channel, directory, ids):
    """macOS 纯计算服务。先降权再导入插件，任何初始化错误都拒绝执行。"""
    try:
        import ctypes
        import sysconfig

        from . import _entrypoint  # noqa: F401  降权后不可再从宿主目录读取入口辅助代码

        if sys.platform != "darwin" or getattr(sys, "frozen", False):
            raise PermissionError("本机没有可用的服务限制后端")
        directory = str(Path(directory).resolve())
        os.chdir(directory)
        roots = {Path(directory).resolve(), Path(sysconfig.get_path("stdlib")).resolve()}
        libraries = " ".join(f"(subpath {json.dumps(str(root), ensure_ascii=False)})" for root in sorted(roots))
        profile = (
            "(version 1)(deny default)(allow sysctl-read)"
            f'(allow file-read* {libraries} (subpath "/usr/lib") (subpath "/System/Library") (literal "/dev/urandom"))'
        )
        os.environ.clear()
        lib = ctypes.CDLL("/usr/lib/libsandbox.dylib")
        lib.sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p)]
        lib.sandbox_free_error.argtypes = [ctypes.c_char_p]
        lib.sandbox_free_error.restype = None
        error = ctypes.c_char_p()
        if lib.sandbox_init(profile.encode(), 0, ctypes.byref(error)):
            if error:
                lib.sandbox_free_error(error)
            raise PermissionError("服务限制初始化失败")
    except Exception as exc:
        channel.sendall(encode([False, type(exc).__name__]))
        return
    serve(channel, directory, ids)


def serve_wasi():
    """仅在客户机内运行。插件的普通打印不能写入宿主协议流。"""
    from io import BufferedReader
    from typing import cast

    reader, writer = cast(BufferedReader, sys.stdin.buffer), sys.stdout.buffer

    class Channel:
        def recv_into(self, view):
            return reader.readinto(view)

        def sendall(self, data):
            view = memoryview(data)
            while view:
                written = writer.write(view)
                if not written:
                    raise EOFError
                view = view[written:]

    sys.stdout = sys.stderr
    serve(Channel(), ".", json.loads(Path("_engine/actions.json").read_bytes()))


def serve(channel, directory, ids):
    from ._entrypoint import call_entry

    if sys.platform != "wasi":
        os.chdir(directory)
    sys.dont_write_bytecode = True
    services = Path(directory) / "services"
    spec = importlib.util.spec_from_file_location("_isolated_services", services / "__init__.py")
    if spec is None or spec.loader is None:
        raise ImportError("无独立服务入口")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    exports = _Exports()
    try:
        spec.loader.exec_module(module)
        call_entry(module.register_services, exports)
        if set(exports.actions) != set(ids):
            raise ValueError("服务和清单不一致")
    except BaseException as exc:
        channel.sendall(encode([False, type(exc).__name__]))
        return
    serve_actions(channel, module, exports.actions)


def serve_actions(channel, module, actions):
    """已校验的业务入口共用同一套有界 JSON 协议和健康检查。"""
    from ._entrypoint import check_health

    channel.sendall(encode([True, hasattr(module, "dump_live")]))
    while True:
        try:
            op, args, kwargs = receive(channel)
        except OSError, EOFError:
            return
        try:
            result = None
            if op == "health":
                check_health(module)
            elif op in ("dump", "checkpoint"):
                if hasattr(module, "dump_live"):
                    if op == "checkpoint" and not callable(getattr(module, "restore_live", None)):
                        raise ValueError("缺少恢复入口，保留活动服务")
                    result = [module.LIVE_SCHEMA, module.dump_live()]
            elif op == "restore":
                result = module.restore_live(*args)
                if result is not True:
                    raise ValueError("状态恢复未确认")
            else:
                result = actions[op](*args, **kwargs)
                if inspect.iscoroutine(result):
                    import asyncio

                    result = asyncio.run(result)
            data = encode([True, result])
        except BaseException as exc:
            data = encode([False, type(exc).__name__])
        channel.sendall(data)
