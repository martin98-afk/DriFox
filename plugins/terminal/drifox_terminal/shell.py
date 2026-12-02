"""工作台使用的交互式 PTY；所有启动和读写都在会话线程内完成。"""

from __future__ import annotations

import codecs
import errno
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading

import psutil


def default_shell() -> str:
    if sys.platform == "win32":
        return shutil.which("pwsh.exe") or shutil.which("powershell.exe") or os.environ.get("COMSPEC", "cmd.exe")
    return os.environ.get("SHELL") or "/bin/sh"


if sys.platform == "win32":

    class PlatformPty:
        def __init__(self, shell, cwd, cols, rows, *, policy, args=None):
            from winpty import PTY

            self.job = policy["create_job"]()
            if self.job is None:
                raise OSError("无法创建终端进程组")
            self.pty = PTY(cols, rows)
            if args is None:
                args = " /D" if Path(shell).stem.lower() == "cmd" else " -NoLogo"
            try:
                if not self.pty.spawn(shell, cwd=cwd, cmdline=args):
                    raise OSError("无法启动 shell")
                if self.pty.pid is None or not self.job.assign(self.pty.pid):
                    raise OSError("无法管理终端进程")
                self.pid = self.pty.pid
            except Exception:
                self.close()
                raise

        def read(self):
            try:
                data = self.pty.read(blocking=False)
            except Exception:
                if self.pty.isalive():
                    raise
                data = ""
            if not data and not self.pty.isalive():
                raise EOFError(self.pty.get_exitstatus())
            return data

        def write(self, data):
            self.pty.write(data)

        def resize(self, cols, rows):
            self.pty.set_size(cols, rows)

        def close(self):
            try:
                process = psutil.Process(self.pty.pid) if self.pty.pid and self.pty.isalive() else None
            except psutil.NoSuchProcess:
                process = None
            self.job.close()
            if process is not None:
                try:
                    process.kill()
                    process.wait(timeout=3)
                except psutil.NoSuchProcess:
                    pass


else:

    class PlatformPty:
        def __init__(self, shell, cwd, cols, rows, *, policy, args=None):
            import pty

            self.fd, slave = pty.openpty()
            self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
            self.pending = bytearray()
            try:
                self.resize(cols, rows)
                os.set_blocking(self.fd, False)
                # 在新会话里重新打开 slave，使它成为控制终端（作业控制、Ctrl+C）。
                # 通过位置参数传递路径，避免在 GUI 进程 fork 后运行 Python 回调。
                self.proc = subprocess.Popen(
                    [
                        "/bin/sh",
                        "-c",
                        'exec <"$1"; shift; exec "$@"',
                        "terminal",
                        os.ttyname(slave),
                        shell,
                        *(["-i"] if args is None else args),
                    ],
                    stdin=slave,
                    stdout=slave,
                    stderr=slave,
                    cwd=cwd,
                    env={**os.environ, "TERM": "xterm-256color"},
                    start_new_session=True,
                )
                self.pid = self.proc.pid
            except Exception:
                os.close(self.fd)
                raise
            finally:
                os.close(slave)

        def read(self):
            if self.pending:
                try:
                    del self.pending[: os.write(self.fd, self.pending)]
                except BlockingIOError:
                    pass
            try:
                data = os.read(self.fd, 32768)
            except BlockingIOError:
                if self.proc.poll() is None:
                    return ""
                data = b""
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b""
            if not data:
                tail = self.decoder.decode(b"", final=True)
                if tail:
                    return tail
                code = self.proc.poll()
                if code is None:
                    return ""
                raise EOFError(code)
            return self.decoder.decode(data)

        def write(self, data):
            self.pending.extend(data.encode("utf-8"))

        def resize(self, cols, rows):
            import termios

            termios.tcsetwinsize(self.fd, (rows, cols))

        def close(self):
            try:
                # 前台和后台作业各有进程组，shell 先 exit 时后台作业还可能已被重新托管。
                # 按本终端独占的 POSIX session 清理，覆盖上述两种情形。
                self.proc.kill()
                for process in psutil.process_iter():
                    try:
                        if os.getsid(process.pid) == self.proc.pid:
                            process.kill()
                    except ProcessLookupError, PermissionError, psutil.NoSuchProcess, psutil.AccessDenied:
                        continue
            finally:
                os.close(self.fd)
                self.proc.wait()


class ShellSession:
    """有界输出队列对高速输出实施背压，关闭及输入不依赖 WebEngine 消费速度。"""

    def __init__(self, cwd, shell, cols, rows, notify):
        from app.plugins.sdk import caps_for

        self.policy = caps_for("process.policy", plugin="terminal", surface="ui")
        self.output: queue.Queue[tuple[str, bool]] = queue.Queue(maxsize=32)
        self._notify = notify
        self._input = queue.SimpleQueue()
        self._stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(cwd, shell, cols, rows), daemon=True)
        self.thread.start()

    def write(self, text):
        for i in range(0, len(text), 2048):
            self._input.put(text[i : i + 2048])

    def resize(self, cols, rows):
        self._input.put((cols, rows))

    def _run(self, cwd, shell, cols, rows):
        terminal = None
        try:
            if self.policy is None:
                raise RuntimeError("终端插件缺少 process.policy 能力")
            terminal = PlatformPty(shell, cwd, cols, rows, policy=self.policy)
            while not self._stopped.is_set():
                try:
                    action = self._input.get_nowait()
                except queue.Empty:
                    action = None
                if isinstance(action, str):
                    terminal.write(action)
                elif action is not None:
                    terminal.resize(*action)
                if not self.output.full():
                    data = terminal.read()
                    if data:
                        self.output.put_nowait((data, False))
                        self._notify()
                        continue
                if action is None:
                    self._stopped.wait(0.015)
        except EOFError as exc:
            code = exc.args[0]
            status = "进程已退出" if code is None else f"进程已退出，退出码 {code}"
        except Exception as exc:
            status = f"终端错误：{exc}"
        else:
            return
        finally:
            if terminal is not None:
                terminal.close()
        while not self._stopped.is_set():
            try:
                self.output.put(("\r\n[" + status + "]\r\n", True), timeout=0.05)
                try:
                    self._notify()
                except RuntimeError:
                    pass  # 宿主可能已销毁 Qt 信号的发送对象。
                break
            except queue.Full:
                continue

    def close(self):
        self._stopped.set()

    def shutdown(self):
        self.close()
        self.thread.join(timeout=2)
