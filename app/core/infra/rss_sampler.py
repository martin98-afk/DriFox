"""进程 RSS 后台采样器（主线程零 psutil 调用）。

方案
----
把采样搬到后台 daemon 线程，主线程只读「最近一次采样结果」，永不执行
psutil 调用。采样间隔默认 3s：内存是慢变量，不会在 3s 内从 300MB 涨到
1400MB，3s 的陈旧度对阈值判定没有任何语义影响。

设计约束
--------
* **不依赖 Qt**：本模块在后台线程运行，禁止触碰任何 QWidget / QObject，
  避免跨线程访问 C++ 对象。纯 threading + psutil。
* **失败静默退化**：psutil 缺失或任何异常都返回 0.0，调用方按「不可用」
  走原有退化分支，绝不抛异常打断渲染路径。
* **进程级单例**：全应用共享一个采样线程，避免 N 个窗口开 N 个线程
  重复遍历进程表。
"""

from __future__ import annotations

import os
import sys
import threading
import time
from typing import Optional

from app.core.infra.telemetry.perf_jsonl import append_event, env_flag

# ── GDI/USER 句柄采样（DRIFOX_HANDLE_TRACE=1 门控，默认关） ──────────
# 首版只采主进程自身：GetGuiResources(GetCurrentProcess(), ...) 无需进程句柄，
# 不引入 OpenProcess 与权限问题；renderer 侧句柄留给后续按需扩展。
_HANDLE_API = None  # None=未探测 / False=不可用 / (user32, kernel32)


def _sample_handles() -> "dict | None":
    """读当前进程的 GDI/USER 对象数；非 Windows 或调用失败返回 None（不抛）。"""
    global _HANDLE_API
    if _HANDLE_API is None:
        try:
            import ctypes

            # use_last_error=True：GetGuiResources 失败返回 0 与「真 0 个对象」
            # 需靠 GetLastError 区分（见 _sample_handles 的加固分支）。
            _HANDLE_API = (
                (
                    ctypes.WinDLL("user32", use_last_error=True),
                    ctypes.WinDLL("kernel32", use_last_error=True),
                )
                if os.name == "nt"
                else False
            )
        except Exception:
            _HANDLE_API = False
    if not _HANDLE_API:
        return None
    try:
        import ctypes

        user32, kernel32 = _HANDLE_API
        # 照方抓药（2026-11-15）：零声明时 GetCurrentProcess 的伪句柄 -1 按
        # c_int 32 位传 64 位 API → 非法参数（lasterror=87）→ 失败 0 被当
        # 合法读数落盘（gdi_handles 恒 0 的根因）。
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        user32.GetGuiResources.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.GetGuiResources.restype = ctypes.c_uint
        hproc = kernel32.GetCurrentProcess()
        gdi = int(user32.GetGuiResources(hproc, 0))  # GR_GDIOBJECTS
        user = int(user32.GetGuiResources(hproc, 1))  # GR_USEROBJECTS
        # (0, 0) 且 GetLastError() != 0 → 调用失败而非真 0；退化为不采样，
        # 避免把失败 0 写进判据⑤（smoke_verdict 对行缺失有 SKIP 分支兜底）。
        last_err = ctypes.get_last_error()
        if gdi == 0 and user == 0 and last_err != 0:
            return None
        return {"gdi": gdi, "user": user}
    except Exception:
        return None


# 采样间隔（秒）。3s 兼顾「阈值判定新鲜度」与「后台 CPU 开销」。
# 单次采样约 20-80ms，3s 周期下后台开销 < 3%。
_DEFAULT_SAMPLE_INTERVAL_S = 3.0

# 结果有效期（秒）。超过该时长未刷新（线程被阻塞/首次调用）时，
# 调用方可以选择同步采样一次以避免读到过期数据。
_DEFAULT_MAX_STALE_S = 10.0


def _darwin_footprint_mb(pid: int) -> float:
    """读取指定进程的 macOS 物理占用，失败时返回 0。"""
    if sys.platform != "darwin":
        return 0.0
    try:
        from app.utils._startup_probe import footprint_mb

        return footprint_mb(pid)
    except Exception:
        return 0.0


def _pressure_memory_mb(pid: int, rss_mb: float) -> float:
    """回收闸门用的物理占用，macOS 使用 footprint，其它平台使用 RSS。"""
    footprint_mb = _darwin_footprint_mb(pid)
    return footprint_mb if footprint_mb > 0 else rss_mb


class _RssSample:
    """一次采样的结果快照（不可变语义，便于无锁读取）。"""

    __slots__ = (
        "rss_mb",
        "web_rss_mb",
        "at",
        "web_by_pid",
        "pressure_mb",
        "web_pressure_mb",
        "web_pressure_by_pid",
    )

    def __init__(
        self,
        rss_mb: float,
        web_rss_mb: float,
        at: float,
        web_by_pid: Optional[dict] = None,
        pressure_mb: Optional[float] = None,
        web_pressure_mb: Optional[float] = None,
        web_pressure_by_pid: Optional[dict] = None,
    ):
        self.rss_mb = rss_mb
        self.web_rss_mb = web_rss_mb
        self.at = at
        # T22 动态阈值闸门用：每个 WebEngine 子进程的 RSS（MB），{pid: mb}。
        # 与 web_rss_mb 同一次遍历顺带记录，零额外采样成本；不可用时为 None。
        self.web_by_pid = web_by_pid
        # macOS 图形内存可能不进入 RSS，闸门使用 phys_footprint；其它平台沿用 RSS。
        self.pressure_mb = rss_mb if pressure_mb is None else pressure_mb
        self.web_pressure_mb = web_rss_mb if web_pressure_mb is None else web_pressure_mb
        self.web_pressure_by_pid = web_pressure_by_pid


class RssSampler:
    """后台 RSS 采样器。

    典型用法::

        from app.core.infra.rss_sampler import rss_sampler
        rss_sampler.ensure_started()          # 一般在应用启动时调用一次
        if rss_sampler.web_rss_mb() > 300:   # 主线程读取，零 psutil 开销
            ...
    """

    def __init__(
        self,
        interval_s: float = _DEFAULT_SAMPLE_INTERVAL_S,
        max_stale_s: float = _DEFAULT_MAX_STALE_S,
    ) -> None:
        self._interval_s = interval_s
        self._max_stale_s = max_stale_s
        self._lock = threading.RLock()
        self._sample: Optional[_RssSample] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        # 上一次同步采样的时间戳：避免主线程在后台线程卡住时反复同步采样
        self._last_sync_sample_at = 0.0

    # ── 生命周期 ──────────────────────────────────────────────
    def ensure_started(self, interval_s=None) -> None:
        """启动采样线程（幂等）。可在任意线程调用。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if interval_s is not None:
                self._interval_s = interval_s
            self._stop_event.clear()
            t = threading.Thread(
                target=self._run,
                name="rss-sampler",
                daemon=True,  # 不阻塞进程退出
            )
            self._thread = t
            t.start()

    def stop(self) -> None:
        """停止采样线程（一般不需要调用；进程退出时 daemon 线程自动结束）。"""
        self._stop_event.set()

    # ── 读取接口（主线程调用，零 psutil）────────────────────────
    def cached_totals(self) -> tuple[float, float]:
        snapshot = self._sample
        if snapshot is None or time.monotonic() - snapshot.at > 2 * self._interval_s:
            return 0.0, 0.0
        return snapshot.rss_mb, snapshot.web_rss_mb

    def cached_pressure_totals(self) -> tuple[float, float]:
        """返回最近一次主进程与 Servo 宿主物理占用快照，主线程零 psutil 调用。"""
        snapshot = self._sample
        if snapshot is None or time.monotonic() - snapshot.at > 2 * self._interval_s:
            return 0.0, 0.0
        return snapshot.pressure_mb, snapshot.web_pressure_mb

    def rss_mb(self) -> float:
        """主进程 RSS（MB）。不可用时返回 0.0。"""
        s = self._current_sample()
        return s.rss_mb if s else 0.0

    def web_rss_mb(self) -> float:
        """WebEngine 相关子进程 RSS 合计（MB）。不可用时返回 0.0。"""
        s = self._current_sample()
        return s.web_rss_mb if s else 0.0

    def web_rss_by_pid(self) -> dict:
        """按 pid 的 WebEngine 子进程 RSS 映射（MB）。

        T22 动态阈值闸门用：回收排序需要「重的 renderer 优先」。与
        web_rss_mb 同一次采样产出，主线程读取零 psutil 开销。
        不可用时返回空 dict（调用方退化为不按权重排序）。
        """
        s = self._current_sample()
        if s and s.web_by_pid:
            return dict(s.web_by_pid)
        return {}

    def web_pressure_by_pid(self) -> dict:
        """按 PID 返回闸门使用的物理占用快照。"""
        s = self._current_sample()
        if s and s.web_pressure_by_pid:
            return dict(s.web_pressure_by_pid)
        return {}

    # ── 内部实现 ──────────────────────────────────────────────
    def _current_sample(self) -> Optional[_RssSample]:
        """返回有效快照；无快照或过期时按需同步补采（带节流）。"""
        s = self._sample  # 原子读取，无需加锁
        now = time.monotonic()
        if s is not None and (now - s.at) <= self._max_stale_s:
            return s

        # 无快照 / 已过期：同步补采一次，但限制频率，防止后台线程故障时
        # 主线程退化成「每 chunk 采样」（即本次要修复的问题本身）。
        with self._lock:
            now = time.monotonic()
            s = self._sample
            if s is not None and (now - s.at) <= self._max_stale_s:
                return s
            if now - self._last_sync_sample_at < self._interval_s:
                # 节流窗口内：返回已有快照（哪怕陈旧），绝不重复采样
                return s
            self._last_sync_sample_at = now
            fresh = self._sample_once()
            self._sample = fresh
            return fresh

    def _run(self) -> None:
        """采样线程主循环。"""
        # 首帧立即采样，避免启动后 3s 内无数据
        try:
            self._sample = self._sample_once()
        except Exception:
            pass
        while not self._stop_event.wait(self._interval_s):
            try:
                self._sample = self._sample_once()
            except Exception:
                # 采样失败不能杀死后台线程：退避一个周期后重试
                continue

    @staticmethod
    def _sample_once() -> _RssSample:
        """执行一次完整采样。失败时返回全 0 快照（表示「不可用」）。"""
        now = time.monotonic()
        try:
            import psutil

            self_proc = psutil.Process()
            main_rss_mb = self_proc.memory_info().rss / (1024 * 1024)
            main_pressure_mb = _pressure_memory_mb(self_proc.pid, main_rss_mb)

            web_total = 0.0
            web_pressure_total = 0.0
            web_by_pid = {}
            web_pressure_by_pid = {}
            for child in self_proc.children(recursive=True):
                try:
                    name = (child.name() or "").lower()
                    if name.removesuffix(".exe") == "drifox-servo-host":
                        child_rss_mb = child.memory_info().rss / (1024 * 1024)
                        child_pressure_mb = _pressure_memory_mb(child.pid, child_rss_mb)
                        web_total += child_rss_mb
                        web_pressure_total += child_pressure_mb
                        web_by_pid[child.pid] = child_rss_mb
                        web_pressure_by_pid[child.pid] = child_pressure_mb
                except Exception:
                    continue
            if env_flag("DRIFOX_HANDLE_TRACE"):
                handles = _sample_handles()
                if handles:
                    append_event("gdi_handles", handles["gdi"], handles)
            return _RssSample(
                main_rss_mb,
                web_total,
                now,
                web_by_pid,
                main_pressure_mb,
                web_pressure_total,
                web_pressure_by_pid,
            )
        except Exception:
            return _RssSample(0.0, 0.0, now, {})


# 进程级单例
rss_sampler = RssSampler()
