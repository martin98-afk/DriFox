# -*- coding: utf-8 -*-
"""mcp SDK 首次导入的串行化预热。

背景：mcp（1.28 / 1.30 均如此）的 ``mcp/__init__.py`` 顶层就
``from .server.session import ServerSession``。若线程 A 正在执行
``mcp/__init__``（持 ``mcp`` 包锁，等 ``mcp.server``），线程 B 同时
``import mcp.server``（持 ``mcp.server`` 锁，等 ``mcp`` 包锁），Python 3.14
直接抛 ``_DeadlockError: deadlock detected by _ModuleLock('mcp.server')``。
实测并发 40/40 复现；先 ``import mcp`` 再并发 0/30。

触发条件：mcp 的**首次**导入恰好发生在两个线程上。宿主 bili-scroll 这类插件
在模块导入期就 ``from mcp.server.fastmcp import FastMCP``，而 MCP 客户端在
``mcp-connect`` 后台线程首导 ``mcp.client.*``，两者一重叠就死锁。

修法：插件扫描（deps 注入 sys.path）完成后，起一个后台线程做一次
``import mcp``；插件组件加载与 MCP 连接前等待它完成。这样首次导入永远只有
一个线程，且预热与启动后续工作并行，不占关键路径。
"""
from __future__ import annotations

import threading
from typing import Optional

from loguru import logger

# 预热线程等待 deps 就绪与执行导入的上限（超时后退化为按需导入）
IMPORT_TIMEOUT = 15.0

_state_lock = threading.Lock()
_started = False
_deps_ready = threading.Event()
_done = threading.Event()
_ok: Optional[bool] = None


def mcp_sdk_available() -> bool:
    """mcp SDK 是否可用。只查 path spec，不触发导入。"""
    try:
        from importlib.util import find_spec

        return find_spec("mcp") is not None
    except Exception:
        return False


def start_warmup() -> None:
    """启动后台预热线程（幂等）。线程会等 deps 注入完成后才 import。"""
    global _started
    with _state_lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_run, name="mcp-sdk-warmup", daemon=True).start()


def mark_deps_ready() -> None:
    """插件 deps 已全部注入 sys.path，放行预热线程。

    必须在插件扫描结束后调用：提前导入会把 mcp 锁死成宿主 site-packages 版本，
    自带 deps 的插件（如 bili-scroll 的 1.30.0）就换不上了。
    """
    _deps_ready.set()


def wait_warmup(timeout: float = IMPORT_TIMEOUT) -> bool:
    """等待预热完成。未启动或 deps 未就绪时返回 False（调用方按需自行导入）。"""
    if not _started or not _deps_ready.is_set():
        return False
    return _done.wait(timeout) and bool(_ok)


def ensure_warmup(timeout: float = IMPORT_TIMEOUT) -> bool:
    """保证 mcp 已在本线程或预热线程完成首次导入（幂等，可在任意线程调用）。

    预热未启动时本线程同步导入；预热正在跑则等它结束；预热失败则本线程重试
    （此时预热线程已结束，不会有两个线程同时首导）。
    """
    global _started
    if _ok:
        return True
    if _started:
        if not _deps_ready.is_set():
            return False
        if _done.wait(timeout):
            return bool(_ok) or _import_now()
        return False
    owner = False
    with _state_lock:
        if not _started:
            _started = True
            _deps_ready.set()
            owner = True
    if owner:
        return _import_now()
    return _done.wait(timeout) and (bool(_ok) or _import_now())


def _run() -> None:
    global _ok
    _deps_ready.wait(IMPORT_TIMEOUT)
    _ok = _import_now()


def _import_now() -> bool:
    global _ok
    try:
        import mcp  # noqa: F401  # 导入包即覆盖 server/client.session/types（见模块注释）
        _ok = True
        return True
    except Exception as e:  # noqa: BLE001 - 预热失败只降级，不影响功能
        _ok = False
        logger.debug(f"[McpBootstrap] mcp SDK 导入失败（退化为按需导入）: {e}")
        return False
    finally:
        _done.set()
