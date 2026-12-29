"""回收宿主自己为工具服务创建的本地进程，绝不按进程名或整机子进程扫描。"""

import asyncio
import os
import signal
import subprocess

from loguru import logger

from .process_job import ProcessJob


def launch_options() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def attach_job(pid: int):
    if ProcessJob.is_supported():
        try:
            job = ProcessJob()
            if job.assign(pid):
                return job
            job.close()
        except OSError as exc:
            logger.warning(f"无法为工具进程 {pid} 建立 Job: {exc}")
    return None


def signal_group(pid: int, *, force: bool, leader_exited: bool = False) -> None:
    """仅用于 start_new_session=True 创建的独立组，不使用父进程所在组。"""
    if os.name == "posix" and pid > 1 and pid != os.getpgrp():
        # 旧组长已被 wait，若 PID 又存在则已被复用，禁止向新进程组发信号。
        if leader_exited:
            try:
                os.getpgid(pid)
                return
            except ProcessLookupError:
                pass
        try:
            os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass


async def reap_server(process, job, *, graceful: bool = False) -> None:
    """已通知正常关闭的服务优先自行退出。超时后终止并 wait，避免残留僵尸。"""
    try:
        if graceful and process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=0.1)
            except TimeoutError:
                pass
        if process.returncode is None:
            try:
                if os.name == "posix":
                    signal_group(process.pid, force=False)
                else:
                    process.terminate()
                await asyncio.wait_for(process.wait(), timeout=0.2)
            except (TimeoutError, ProcessLookupError):
                pass
    finally:
        if job is not None:
            job.close()
        # 启动器先退出的情况下，仍要收掉同组中持有管道的后代。
        signal_group(process.pid, force=True, leader_exited=process.returncode is not None)
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await asyncio.wait_for(process.wait(), timeout=1.0)
