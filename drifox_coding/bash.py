"""命令的执行与回收。调用方负责授权，并可提供带沙箱和配额的启动器。"""

import asyncio
import os
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import nullcontext

from .receipts import _pytest_clean_passes, _test_summary


def evidence(code, output, verify_tests=False):
    result = {"exit_code": code}
    if verify_tests:
        tail = output[-8192:]
        result["test_summary"] = _test_summary(tail)
        if result["test_summary"] == "passed":
            result["pytest_clean_passes"] = _pytest_clean_passes(tail)
    return result


def _terminate(process, job):
    try:
        if os.name != "nt":
            os.killpg(process.pid, signal.SIGKILL)
        elif not (job and job.kill()):
            process.kill()
    except OSError:
        if process.poll() is None:
            process.kill()
    process.wait()


def run(command, cwd, *, spawn, timeout, deadline=None, cancelled=None, job=None, tail_bytes=None):
    """以单调时钟限制运行时间。大输出可落临时文件，仅读取尾部。"""
    if not isinstance(command, str) or not command.strip():
        raise ValueError("缺少命令")
    start = time.monotonic()
    if timeout is not None:
        deadline = min(start + timeout, deadline) if deadline is not None else start + timeout

    def remaining():
        if cancelled and cancelled():
            raise InterruptedError("脚本已取消")
        left = None if deadline is None else deadline - time.monotonic()
        if left is not None and left <= 0:
            raise TimeoutError(f"Command timeout after {time.monotonic() - start:.1f}s (killed)")
        return min(0.1, left) if cancelled and left is not None else 0.1 if cancelled else left

    remaining()
    with tempfile.TemporaryFile() if tail_bytes else nullcontext() as output:
        process = spawn(
            command,
            cwd=str(cwd),
            start_new_session=os.name != "nt",
            stdout=output if output else subprocess.PIPE,
            stderr=subprocess.STDOUT if output else subprocess.PIPE,
        )
        try:
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=remaining())
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            _terminate(process, job)
            raise
        finally:
            for stream in (process.stdout, process.stderr):
                if stream:
                    stream.close()
        if output:
            size = output.tell()
            output.seek(max(0, size - tail_bytes))
            stdout = output.read()
            if size > tail_bytes:
                stdout = "[输出仅保留最后 1 MiB]\\n".encode() + stdout
        return process.returncode, stdout, stderr or b""


async def run_shell(cwd, args, cancelled, receipt):
    """已授权的原生命令。协程取消时先回收进程，再向上传递取消。"""
    from .compression import compress_output

    command = args["command"]
    seconds = float(args.get("timeout", 120))
    stop = threading.Event()

    def spawn(command, **options):
        return subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL, **options)

    task = asyncio.create_task(
        asyncio.to_thread(
            run,
            command,
            cwd,
            spawn=spawn,
            timeout=seconds if seconds > 0 else None,
            cancelled=lambda: stop.is_set() or cancelled(),
            tail_bytes=1024 * 1024,
        )
    )
    try:
        code, stdout, _ = await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.gather(task, return_exceptions=True)
        raise
    text = stdout.decode("utf-8", "replace")
    if receipt is not None:
        receipt.update(evidence(code, text, True))
    if code:
        raise RuntimeError(f"exit {code}\\n{text}")
    return compress_output(command, text) or text
