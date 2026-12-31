# -*- coding: utf-8 -*-
"""MainThreadWatchdog — 主线程阻塞看门狗。

问题背景：启动期主线程被无打点的同步任务占用时（实测一次 3.1s），现有日志
只能看到「让帧后等待 N ms」的结果（_load_ui_plugins_step 的 yield_at 机制），
指名不了占用者。心跳 QTimer 在阻塞期间不触发、阻塞结束后栈已消失，主线程
自证不可能；必须由后台线程在阻塞持续期间抓主线程栈。

机制：
- 主线程心跳：QTimer 每 200ms 更新一次 monotonic 时间戳（事件循环活着就跳）。
- 后台监控线程：等待最早可能超时的时刻；间隙 ≥ 阈值且未报告 → sys._current_frames()
  抓主线程当前栈写 WARNING（同一次阻塞只报一次，心跳恢复后复位）。
- 首次心跳到来前不检测：main() 的 exec_() 前是同步初始化段，没有事件循环，
  心跳本来就不跳，不计入（那段已有各自日志）。

监控线程在退出或计时器销毁时停止，避免把正常收尾当成界面阻塞。
"""

import linecache
import re
import sys
import threading
import time
import tokenize
import traceback
from collections import deque
from itertools import islice
from math import inf
from weakref import ref

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QTimer

from ..dependencies import perf_jsonl
from ..dispatch import _OwnerCleanup

_HEARTBEAT_INTERVAL_MS = 200  # 心跳间隔：事件循环正常调度抖动远小于此
_MAX_STACK_FRAMES = 30  # 单次报告栈帧上限（防日志爆炸）
# 裸栈判定：主线程 Python 栈帧数 ≤ 该值（只剩 exec_ 前的壳）＝阻塞在
# 原生代码（Qt/Chromium）或等 GIL，Python 栈自证不了元凶
_BARE_STACK_DEPTH = 3
# 裸栈全线程 dump 最小间隔（秒）：连续阻塞时防日志爆炸
_BARE_DUMP_MIN_INTERVAL_S = 10.0
# 同一栈指纹的完整报告间隔（秒）：同一处阻塞反复触发时只留首条完整栈，
# 其余压成一行计数。实测 41 分钟 144 次报告里 21k 行堆栈（占日志 83%），
# 其中绝大多数是同几处代码反复阻塞——重复栈对定位没有增量信息。
_REPEAT_STACK_WINDOW_S = 60.0
# 全线程 dump 时过滤的纯等待顶帧名（threading/queue/socket 的常规泊位）。
# _worker / _queued_writer 是 concurrent.futures 与 loguru 的包装帧：它们
# 阻塞在 C 实现的 queue.get 上，顶帧停在包装函数而非 get，只按函数名过滤会
# 漏掉整片空闲线程池（实测 dump 里 loguru-writer 460 次、tool_parallel 258 次）。
# _recv_bytes 是 multiprocessing 管道（loguru enqueue 的底层）的等待帧。
_IDLE_TOP_FRAMES = {
    "wait", "sleep", "get", "poll", "select", "accept", "recv", "acquire",
    "_worker", "_queued_writer", "_bootstrap", "_bootstrap_inner", "run",
    "_recv_bytes", "_send_bytes", "_readerthread", "communicate_in_thread",
}
# 顶帧源码行命中这些模式即视为阻塞在等待原语（补充函数名判定）。
# 不用裸 ``\.get\(``：dict.get 这类非阻塞调用会误伤，只认队列/事件/超时形态。
_IDLE_TOP_LINE_RE = re.compile(
    r"(queue\.get\(|\.get\(block=|\.get\(timeout=|\.wait\(|\.acquire\(|"
    r"\.recv\(|\.poll\(|\.select\(|\.join\(|time\.sleep\(|"
    r"WaitForMultipleObjects|\.recv_bytes\(|\.send_bytes\()"
)
# 全线程 dump 每线程帧数上限
_BARE_DUMP_FRAMES_PER_THREAD = 8

# [O2a] 阻塞事件 JSONL 落盘门控（默认关）：loguru WARNING 路径逐字不变，
# JSONL 只是增量旁路，供基线归档/自动化统计消费。
_WATCHDOG_JSONL_ENABLED = perf_jsonl.env_flag("DRIFOX_WATCHDOG_JSONL")
# [O2b] 事件循环延迟指标门控（默认关）。bare_ratio 与延迟分位数同源、同一次
# 落盘消费，故合并到这一个 env：分设 DRIFOX_BARE_RATIO 只会让同一行数据要配
# 两个开关，且缺了它 el_latency 就少了「阻塞性质」维度。
_EL_METRICS_ENABLED = perf_jsonl.env_flag("DRIFOX_EL_METRICS")
_EL_SAMPLE_MAXLEN = 1500  # 200ms × 1500 = 5min 滑窗
_EL_REPORT_INTERVAL_S = 300.0  # 5min 落一行 el_latency


def _percentile(samples: list, q: float) -> float:
    """线性插值分位数（samples 非空）。"""
    s = sorted(samples)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _stack_summary(frame, limit: int) -> traceback.StackSummary:
    """同文件只读一次，保留命中的行。普通大模块不进入进程级 linecache。"""
    positions = []
    wanted: dict[str, set[int]] = {}
    namespaces = {}
    for current, number in islice(traceback.walk_stack(frame), limit):
        code = current.f_code
        positions.append((code.co_filename, number, code.co_name))
        if number is not None:
            wanted.setdefault(code.co_filename, set()).add(number)
            namespaces.setdefault(code.co_filename, current.f_globals)

    lines = {}
    for filename, numbers in wanted.items():
        # 虚拟源码和已缓存的文件仍经标准库解析，不改变其它诊断工具的缓存。
        if filename not in linecache.cache and not filename.startswith("<"):
            try:
                with tokenize.open(filename) as source:
                    previous = 0
                    for number in sorted(numbers):
                        if number > previous:
                            line = next(islice(source, number - previous - 1, None), "")
                            lines[filename, number] = line.rstrip()
                            previous = number
                continue
            except OSError, UnicodeError, SyntaxError, ValueError:
                pass
        # 打包模块和自定义加载器可能只通过 get_source 提供源码。
        linecache.checkcache(filename)
        for number in numbers:
            lines[filename, number] = linecache.getline(filename, number, namespaces[filename]).rstrip()

    stack = traceback.StackSummary()
    for filename, number, name in reversed(positions):
        stack.append(traceback.FrameSummary(filename, number, name, line=lines.get((filename, number), "")))
    return stack


class MainThreadWatchdog:
    """主线程阻塞观测器：QTimer 心跳 + 后台线程抓栈。进程级一份。"""

    def __init__(self, threshold_ms: int = 500, parent=None):
        self._threshold_s = threshold_ms / 1000.0
        self._last_tick = time.monotonic()
        self._heartbeating = False  # 首次心跳前不检测（exec_ 前无事件循环）
        self._reported = False  # 同一次阻塞只报一次
        self._suspended = False  # 已知合法阻塞期间（SC_MOVE 模态循环）暂停判定
        self._main_ident = threading.main_thread().ident
        self._last_bare_dump = 0.0  # 上次裸栈全线程 dump 时间（monotonic）
        # 同一栈指纹去重：重复阻塞只留首条完整栈，其余压成一行计数
        self._last_stack_fp = 0
        self._last_stack_at = 0.0
        self._repeat_count = 0

        # [O2b] 事件循环延迟样本（gap_ms - 心跳本底）与裸栈率计数
        self._el_samples: deque = deque(maxlen=_EL_SAMPLE_MAXLEN)
        self._el_last_report = time.monotonic()
        self._bare_count = 0
        self._total_reports = 0

        self._changed = threading.Condition()
        self._stopped = False
        self._timer = QTimer(parent)
        owner = ref(self)

        def stop_monitor():
            if monitor := owner():
                monitor._stop_monitor()

        _OwnerCleanup(self._timer, stop_monitor)
        self._timer.setInterval(_HEARTBEAT_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

        self._monitor = threading.Thread(
            target=self._monitor_loop, daemon=True, name="MainThreadWatchdog"
        )

    def start(self) -> None:
        """启动心跳与监控线程（主线程调用）。"""
        self._monitor.start()
        self._timer.start()

    def _tick(self) -> None:
        now = time.monotonic()
        if _EL_METRICS_ENABLED and self._heartbeating:
            # 减心跳本底：静置时只剩调度抖动，否则 p95 恒 ≈200ms 全是噪音。
            # 首次心跳不采样（构造到首跳的间隔含启动期同步段，不是 EL 延迟）。
            self._el_samples.append(round((now - self._last_tick) * 1000.0 - _HEARTBEAT_INTERVAL_MS, 1))
        with self._changed:
            # 正常心跳只会推迟截止时间，不需要唤醒监控线程。
            if not self._heartbeating or self._reported:
                self._changed.notify()
            self._last_tick = now
            self._heartbeating = True
            self._reported = False

    def set_suspended(self, value: bool) -> None:
        """暂停/恢复阻塞判定（主线程或任意线程调用均可）。

        恢复时重置心跳基线：暂停期间心跳 QTimer 可能长时间未跳，
        不重置会把暂停期整段计入 gap 造成恢复后误报一次。
        """
        with self._changed:
            self._suspended = value
            if not value:
                self._last_tick = time.monotonic()
                self._reported = False
            self._changed.notify()

    def _stop_monitor(self):
        with self._changed:
            self._stopped = True
            self._changed.notify()

    def stop(self):
        """在主线程停止检测。唤醒后台线程即可，无需在退出时等待抓栈结束。"""
        if not sip.isdeleted(self._timer):
            self._timer.stop()
        self._stop_monitor()

    def _monitor_loop(self) -> None:
        while True:
            with self._changed:
                if self._stopped:
                    return
                armed = self._heartbeating and not self._suspended and not self._reported
                report_at = self._last_tick + self._threshold_s if armed else inf
                metrics_at = self._el_last_report + _EL_REPORT_INTERVAL_S if _EL_METRICS_ENABLED else inf
                deadline = min(report_at, metrics_at)
                now = time.monotonic()
                if now < deadline:
                    self._changed.wait(None if deadline == inf else min(deadline - now, threading.TIMEOUT_MAX))
                    continue
                if report_at <= metrics_at:
                    self._reported = True
                    gap_s = now - self._last_tick
                else:
                    self._el_last_report = now
                    gap_s = None
            # 采集与写盘不持有心跳锁，主线程可以随时继续报到。
            if gap_s is not None:
                self._report(gap_s)
            else:
                self._emit_metrics()

    def _report(self, gap_s: float) -> None:
        stack_lines = []
        is_bare = False
        all_frames: dict = {}
        other_threads = 0
        try:
            all_frames = sys._current_frames()
            other_threads = len(all_frames) - 1
            # 字典也含监控线程自己的 _report 帧。断开自引用，避免所有线程的局部对象滞留到 GC。
            frame = all_frames.get(self._main_ident)
            all_frames.pop(threading.get_ident(), None)
            if frame is not None:
                stack_lines = _stack_summary(frame, _MAX_STACK_FRAMES).format()
                is_bare = len(stack_lines) <= _BARE_STACK_DEPTH
        except Exception:  # noqa: BLE001 — 抓栈失败不掩盖阻塞事实本身
            pass
        finally:
            frame = None
            if not is_bare:
                all_frames.clear()
        body = "".join(stack_lines).rstrip() or "<无法抓取主线程栈>"

        # [O2a] 结构化旁路：上面的 WARNING 逐字保持，JSONL 只做增量（默认关）。
        self._total_reports += 1
        if is_bare:
            self._bare_count += 1

        # 同一栈指纹去重：同一处代码反复阻塞时，重复栈对定位没有增量信息，
        # 只留首条完整栈，其余压成一行计数。重复路径同时跳过全线程 dump——
        # extract_stack/format_list 要读源码并持 GIL，本身会加重主线程阻塞。
        fp = hash(body)
        now = time.monotonic()
        repeated = fp == self._last_stack_fp and now - self._last_stack_at < _REPEAT_STACK_WINDOW_S
        if repeated:
            self._repeat_count += 1
            logger.warning(
                f"[MainThreadWatchdog] 主线程阻塞 ≥{self._threshold_s * 1000:.0f}ms"
                f"（当前间隙 {gap_s * 1000:.0f}ms），与上次同一栈，"
                f"本窗口内第 {self._repeat_count + 1} 次（栈见首次报告）"
            )
        else:
            self._last_stack_fp = fp
            self._last_stack_at = now
            self._repeat_count = 0
            if is_bare:
                # 裸栈：主线程卡在原生代码或等 GIL，主线程栈看不到元凶。
                # 补全线程 dump 找持 GIL 干活的后台线程（2026-10-31 长会话
                # watchdog 20 条裸栈无法归因，GIL 争抢 vs Chromium 布局存疑）。
                body += "\n" + self._dump_other_threads(all_frames)
                all_frames.clear()
            logger.warning(
                f"[MainThreadWatchdog] 主线程阻塞 ≥{self._threshold_s * 1000:.0f}ms"
                f"（当前间隙 {gap_s * 1000:.0f}ms），阻塞期调用栈：\n{body}"
            )

        if _WATCHDOG_JSONL_ENABLED:
            try:
                perf_jsonl.append_event(
                    "watchdog_block",
                    round(gap_s * 1000, 1),
                    {
                        "threshold_ms": int(self._threshold_s * 1000),
                        "bare": is_bare,
                        "other_threads": other_threads,
                    },
                )
            except Exception:  # noqa: BLE001 — 观测不得反噬看门狗主路径
                pass

    def _emit_metrics(self) -> None:
        """落一行 el_latency（5min 周期，监控线程调用；门控在调用侧）。"""
        try:
            samples = list(self._el_samples)
            if not samples:
                return
            p95 = _percentile(samples, 0.95)
            bare_ratio = round(self._bare_count / self._total_reports, 4) if self._total_reports else 0.0
            perf_jsonl.append_event(
                "el_latency",
                round(p95, 1),
                {
                    "p50": round(_percentile(samples, 0.50), 1),
                    "p95": round(p95, 1),
                    "p99": round(_percentile(samples, 0.99), 1),
                    "max": round(max(samples), 1),
                    "samples": len(samples),
                    "bare_ratio": bare_ratio,
                },
            )
        except Exception:  # noqa: BLE001 — 观测不得反噬看门狗主路径
            pass

    def _dump_other_threads(self, all_frames: dict) -> str:
        """裸栈辅助现场：格式化除主线程与监控线程外的活动线程栈。

        过滤纯等待线程（wait/sleep/queue.get 等顶帧），聚焦真正持 GIL 跑代码的
        线程；10s 限频防连续阻塞时日志爆炸。抓取失败返回占位说明。
        """
        now = time.monotonic()
        if now - self._last_bare_dump < _BARE_DUMP_MIN_INTERVAL_S:
            return "(裸栈：主线程阻塞在原生代码或等 GIL；全线程 dump 限频中)"
        self._last_bare_dump = now
        try:
            names = {t.ident: t.name for t in threading.enumerate()}
            my_ident = threading.get_ident()
            parts = []
            for tid, frm in all_frames.items():
                if tid in (self._main_ident, my_ident):
                    continue
                # 零成本预判：顶帧函数名直接取自 code 对象，不读源码。
                # extract_stack 会对每帧调 linecache 读文件，是 dump 的主要成本；
                # 空闲线程池 / loguru writer 全部在这一步就能刷掉。
                if frm.f_code.co_name in _IDLE_TOP_FRAMES:
                    continue
                stack = _stack_summary(frm, _BARE_DUMP_FRAMES_PER_THREAD)
                top = stack[-1] if stack else None
                if top is not None and (
                    top.name in _IDLE_TOP_FRAMES
                    or (top.line and _IDLE_TOP_LINE_RE.search(top.line))
                ):
                    continue  # 纯等待线程，非 GIL 持有者嫌疑
                text = "".join(traceback.format_list(stack))
                parts.append(f"── 线程 [{names.get(tid, tid)}] ──\n{text}")
            return (
                "(裸栈：主线程阻塞在原生代码或等 GIL；以下为仍在跑代码的线程）\n"
                + "\n".join(parts)
                if parts
                else "(裸栈：主线程阻塞在原生代码或等 GIL；无活动后台线程 → 指向原生阻塞)"
            )
        except Exception:  # noqa: BLE001 — dump 失败不掩盖阻塞事实
            return "(裸栈：主线程阻塞在原生代码或等 GIL；全线程 dump 失败)"


_watchdog = None


def install_watchdog(threshold_ms: int = 500) -> None:
    """主线程调用：启动阻塞观测（QApplication 创建后、事件循环启动前均可）。"""
    global _watchdog
    if _watchdog is not None:
        return
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    _watchdog = MainThreadWatchdog(threshold_ms=threshold_ms, parent=app)
    if app is not None:
        app.aboutToQuit.connect(_watchdog.stop)
    _watchdog.start()

def suspend_reporting() -> None:
    """暂停阻塞上报：已知合法阻塞段（如 Windows SC_MOVE 模态拖动循环）调用。

    模态循环期间 Windows 在泵消息、窗口正常移动，属「合法占用」；
    心跳 QTimer 在循环内派发延迟会让看门狗误报（2026-10-30 实证）。
    未安装看门狗时 no-op。必须与 resume_reporting 成对使用。
    """
    if _watchdog is not None:
        _watchdog.set_suspended(True)

def resume_reporting() -> None:
    """恢复阻塞上报（与 suspend_reporting 成对）。未安装看门狗时 no-op。"""
    if _watchdog is not None:
        _watchdog.set_suspended(False)
