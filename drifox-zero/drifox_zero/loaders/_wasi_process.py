"""独立 WASI 运行时的标准库启动器。宿主只接触有长度上限的服务协议。"""

import io
import json
import os
import shutil
import socket
import subprocess
import threading
from pathlib import Path
from typing import cast


def runtime_root() -> Path:
    # 不能由插件清单指定解释器、命令、目录映射或附加参数。
    root = Path(os.environ.get("DRIFOX_WASI_RUNTIME", ""))
    if not root.is_absolute():
        raise PermissionError("WASI 服务需要宿主配置绝对路径 DRIFOX_WASI_RUNTIME")
    try:
        root = root.resolve(strict=True)
    except OSError as exc:
        raise PermissionError("WASI 运行时目录不可用") from exc
    for path in (_python(root), root / "runner.py", root / "guest/python.wasm"):
        if not path.is_file():
            raise PermissionError(f"WASI 运行时不完整，缺少 {path.name}")
    if not (root / "guest/lib/python3.14").is_dir():
        raise PermissionError("缺少 WASI Python 3.14 标准库")
    return root


def _python(root):
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _spawn(root, snapshot, reader, env):
    # 只有读端可继承。宿主意外终止时，写端由操作系统关闭，不依赖插件主动读取请求。
    options = {}
    if os.name == "nt":
        import msvcrt

        handle = msvcrt.get_osfhandle(reader)
        info = subprocess.STARTUPINFO()
        info.lpAttributeList = {"handle_list": [handle]}
        options["startupinfo"] = info
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
        os.set_handle_inheritable(handle, True)
    else:
        handle = reader
        options["pass_fds"] = (reader,)
    return subprocess.Popen(
        [str(_python(root)), "-I", "-B", str(root / "runner.py"), f"--lifeline={handle}", str(snapshot)],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        close_fds=True,
        **options,
    )


class WasiLifetime:
    """同一服务的所有代共用卸载信号。仅操作存活管道，不等待业务锁或进程退出。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False
        self._pipes = set()

    def attach(self, pipe):
        with self._lock:
            if self._closed:
                pipe.close()
                raise RuntimeError("服务已经卸载，拒绝启动客户机")
            self._pipes.add(pipe)
            pipe.write(b"1")

    def release(self, pipe):
        with self._lock:
            if pipe in self._pipes:
                self._pipes.remove(pipe)
                pipe.close()

    def close(self):
        with self._lock:
            self._closed = True
            pipes, self._pipes = self._pipes, set()
        for pipe in pipes:
            pipe.close()


class WasiProcess:
    """把子进程的双向管道接到原有套接字上，沿用请求超时与故障回退。"""

    def __init__(self, channel, directory, ids, runtime, *, lifetime=None):
        self._lifetime = lifetime or WasiLifetime()
        self.pid = None
        self._threads = []
        self._channel = channel
        self._root = runtime
        self._snapshot = Path(directory)
        self._ids = ids

    def start(self):
        # 只复制固定的引擎源码。快照中来自插件的文件只能位于 services/ 下。
        support = self._snapshot / "_engine"
        support.mkdir()
        for name in ("_service_worker.py", "_entrypoint.py"):
            shutil.copyfile(Path(__file__).with_name(name), support / name)
        (support / "actions.json").write_bytes(json.dumps(self._ids).encode())
        env: dict[str, str] = {}
        if os.name == "nt":
            env.update({key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ})
        reader, writer = os.pipe()
        try:
            self._lifeline = os.fdopen(writer, "wb", buffering=0)
            try:
                self._process = _spawn(self._root, self._snapshot, reader, env)
            except BaseException:
                self._lifeline.close()
                raise
        finally:
            os.close(reader)
        self.pid = self._process.pid
        # 子进程须读到启动字节后才可加载客户机，传递失败时拒绝运行。
        self._lifetime.attach(self._lifeline)
        for direction in (self._send, self._receive):
            thread = threading.Thread(target=direction, name="service-wasi-pipe", daemon=True)
            thread.start()
            self._threads.append(thread)

    def _send(self):
        try:
            with cast(io.BufferedWriter, self._process.stdin) as stream:
                while data := self._channel.recv(65536):
                    stream.write(data)
                    stream.flush()
        except OSError:
            pass

    def _receive(self):
        try:
            with cast(io.BufferedReader, self._process.stdout) as stream:
                while data := stream.read1(65536):
                    self._channel.sendall(data)
        except OSError:
            pass
        finally:
            self._close_channel()

    def _close_channel(self):
        # wait 可能先于管道读线程返回。先唤醒阻塞中的另一端，再关闭句柄。
        try:
            self._channel.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._channel.close()

    def is_alive(self):
        return self._process.poll() is None

    def kill(self):
        self._process.kill()

    def join(self, timeout):
        try:
            self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return
        self._lifetime.release(self._lifeline)
        self._close_channel()
        for thread in self._threads:
            thread.join(timeout=timeout)
