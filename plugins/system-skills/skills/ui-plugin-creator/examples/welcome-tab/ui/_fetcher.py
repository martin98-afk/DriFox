# -*- coding: utf-8 -*-
"""欢迎页 tab 后台采集 — ui/_fetcher.py（异步回填标准写法）

线程归属（照抄，勿改）：
- ``_Fetcher(QThread).run``：worker 线程，只做 DB / HTTP / 文件扫描；
  **不碰 QWidget、不碰共享 Servo QProcess、不调 UIEventBus.publish**。
- ``_Bridge(QObject)``：GUI 线程接收者，必须在 render_func / 主线程首次构造；
  跨线程信号显式 ``Qt.QueuedConnection``，slot 才会排到 GUI 线程。
- ``_schedule_deliver`` / ``_deliver``：GUI 线程。投递排到下一轮事件循环，
  优先直投 ``card.set_welcome_mode``，旧宿主回退事件总线。

单次通知：
- ``_pending`` 按 window_id 去重，同一轮只投递一次；
- 缓存签名比对，数据没变不重复刷新；
- ``done`` / ``failed`` 互斥，一次采集只发一个。

极速回填：采集可能在 render_func 返回前完成。此时不能当场 publish，
必须 ``QTimer.singleShot(0, ...)`` 出当前渲染栈，否则新 body 会被
``set_welcome_content`` 外层的旧 body 覆盖（详见 templates-welcome-tab.md §8.6.4）。
"""
from __future__ import annotations

import platform
import threading
import time
from datetime import datetime
from typing import Optional

from loguru import logger
from PyQt5.QtCore import QObject, QThread, Qt, pyqtSignal, pyqtSlot

# [改名] 与 ui/__init__.py 的 _MODE_KEY 保持一致
_MODE_KEY = "example"
_PLUGIN_NAME = "welcome-tab-example"

# 示例模拟慢采集；验收快路径时改成 0，验收慢路径时保留 1.2
_SIMULATED_DELAY_S = 1.2
_PROCESS_START = time.monotonic()

_cache: dict = {"data": None, "fetched_at": 0.0, "last_error": None}
_cache_lock = threading.Lock()

_active: Optional["_Fetcher"] = None
_fetcher_lock = threading.Lock()

_bridge: Optional["_Bridge"] = None
_bridge_lock = threading.Lock()

#: 已排队但尚未投递的窗口（单次通知去重）
_pending: set[str] = set()
#: 上次投递的数据签名（数据没变不重复刷新）
_last_signature: dict[str, tuple] = {}


def get_cached_state() -> dict:
    """GUI 线程读缓存（render_func 只读这里，绝不阻塞）。"""
    with _cache_lock:
        return dict(_cache)


def start_fetch(window_id: str) -> None:
    """GUI 线程调用：缓存未命中才启动采集；命中时只渲染不投递。

    只由 render_func 调用。缓存命中直接 return 可避免
    ``render_func → start_fetch → deliver → render_func`` 自激循环。
    """
    with _cache_lock:
        if _cache["data"] is not None or _cache["last_error"]:
            # 失败不自动重试：否则 render → fetch → fail → render 会自激循环。
            # 真实插件可提供手动重试按钮，重试前清 last_error。
            return
    try:
        _ensure_fetcher(window_id)
    except Exception as e:  # noqa: BLE001
        # render_func 在宿主 try/except 内，采集启动失败不能拖垮整张卡片
        logger.warning(f"[{_PLUGIN_NAME}] 启动后台采集失败: {e}")


def _ensure_fetcher(window_id: str) -> None:
    """GUI 线程：同一时刻只允许一个采集线程。"""
    global _active
    with _fetcher_lock:
        if _active is not None and _active.isRunning():
            return
        fetcher = _Fetcher(window_id)
        bridge = _get_bridge()
        # 显式 QueuedConnection：slot 必在 bridge 所属 GUI 线程执行
        fetcher.done.connect(bridge.on_done, Qt.QueuedConnection)
        fetcher.failed.connect(bridge.on_failed, Qt.QueuedConnection)
        _active = fetcher
    fetcher.start()


def _get_bridge() -> "_Bridge":
    """GUI 线程懒构造。首次调用必须发生在 render_func（主线程）。"""
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = _Bridge()
        return _bridge


def _schedule_deliver(window_id: str) -> None:
    """GUI 线程：同一窗口每轮只排一次，且排到当前渲染栈之后。"""
    if window_id in _pending:
        return
    _pending.add(window_id)
    from PyQt5.QtCore import QTimer

    QTimer.singleShot(0, lambda wid=window_id: _run_deliver(wid))


def _run_deliver(window_id: str) -> None:
    _pending.discard(window_id)
    with _cache_lock:
        data = _cache.get("data")
        signature = (
            data.get("generated_at"),
            data.get("python"),
            data.get("uptime_s"),
        ) if isinstance(data, dict) else None
    if signature is not None and _last_signature.get(window_id) == signature:
        return  # 数据没变，不重复刷新
    _last_signature[window_id] = signature
    _deliver(window_id)


def _deliver(window_id: str) -> None:
    """GUI 线程：优先直投卡片，旧宿主回退事件总线。

    ``_welcome_card_cache`` / ``set_welcome_mode`` 是宿主半公开契约，
    全部 getattr 守卫；拿不到就走事件通道，旧宿主回调不失效。
    """
    from app.plugins.sdk import alive_window_instances

    saw_card = False
    for win in alive_window_instances():
        wid = str(getattr(win, "_window_id", "") or "")
        if window_id and wid != window_id:
            continue
        card = (getattr(win, "_welcome_card_cache", None) or {}).get(wid)
        if card is None:
            continue
        saw_card = True
        if getattr(card, "_welcome_mode", None) != _MODE_KEY:
            continue  # 不在本 tab：数据已缓存，切回时 render_func 自然读到
        try:
            # 走卡片自身队列：viewer 未就绪时写 _pending_welcome_md，
            # 占位 DOM 挂载后由 ensure_rendered 消费，不会被初始渲染覆盖。
            card.set_welcome_mode(_MODE_KEY)
            return
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[{_PLUGIN_NAME}] 直投欢迎卡片失败，回退事件: {e}")
            _publish_refresh(window_id)
            return
    if saw_card:
        return  # 卡片存在但不在本 tab，无需广播
    _publish_refresh(window_id)


def _publish_refresh(window_id: str) -> None:
    """GUI 线程：旧宿主兼容通道（publish 同步直调，绝不能在 worker 线程调）。"""
    try:
        from app.plugins.sdk import EV_WELCOME_TAB_REFRESHED, UIEventBus

        UIEventBus.get_instance().publish(
            EV_WELCOME_TAB_REFRESHED,
            mode_key=_MODE_KEY,
            window_id=window_id,
        )
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[{_PLUGIN_NAME}] 欢迎卡片刷新事件发送失败: {e}")


class _Bridge(QObject):
    """GUI 线程接收者：构造于主线程，slot 只在这里碰缓存与 UI。"""

    @pyqtSlot(dict)
    def on_done(self, payload: dict) -> None:
        global _active
        with _fetcher_lock:
            _active = None
        with _cache_lock:
            _cache["data"] = payload.get("data")
            _cache["fetched_at"] = float(payload.get("fetched_at") or 0.0)
            _cache["last_error"] = None
        # 全窗口：其他标签页可能也在等同一份采集，只投发起窗口会让它们永远占位
        _schedule_deliver("")

    @pyqtSlot(str)
    def on_failed(self, msg: str) -> None:
        global _active
        with _fetcher_lock:
            _active = None
        with _cache_lock:
            _cache["last_error"] = msg
        _schedule_deliver("")  # 空 = 全窗口


class _Fetcher(QThread):
    """worker 线程：只做采集，结果经信号交给 GUI 线程的 _Bridge。"""

    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, window_id: str, parent=None) -> None:
        super().__init__(parent)
        self._window_id = window_id

    def run(self) -> None:
        try:
            if _SIMULATED_DELAY_S > 0:
                time.sleep(_SIMULATED_DELAY_S)  # 替换为真实 DB / HTTP 采集
            data = {
                "generated_at": datetime.now().strftime("%H:%M:%S"),
                "python": platform.python_version(),
                "uptime_s": int(time.monotonic() - _PROCESS_START),
            }
            self.done.emit(
                {
                    "window_id": self._window_id,
                    "data": data,
                    "fetched_at": time.time(),
                }
            )
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))
