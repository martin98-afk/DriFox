# -*- coding: utf-8 -*-
"""全场景流畅性探针：真实主窗 + 主线程心跳 + 阻塞栈抓取。

运行：
    .venv\\Scripts\\python.exe benchmarks/bench_scene_fluency.py
    .venv\\Scripts\\python.exe benchmarks/bench_scene_fluency.py --scenes switch,scroll --rounds 1
    .venv\\Scripts\\python.exe benchmarks/bench_scene_fluency.py --live --scenes first_paint,scroll,layout

口径
----
* 主线程心跳：QTimer(8ms, PreciseTimer) 每跳记录一次与上一跳的间隔（帧节奏，
  含事件循环空闲期）。间隔 ≥ 50ms 记「长任务」，≥ 100ms 记「卡顿」。
* 后台线程每 5ms 检查心跳时间戳：主线程被占期间心跳不跳，此时用
  ``sys._current_frames()`` 抓主线程栈并聚合指纹 —— 阻塞期间栈还在，能直接
  指认占用者（同 MainThreadWatchdog 手法，不靠事后推断）。
* 场景 = 用户动作 + 必要落地等待：用户感知的卡顿发生在内容落地时，故动作
  内部的泵事件等待计入该场景。
* 内存用 ``memory_info().private``（Windows = PrivateUsage），不用 psutil.rss
  （共享 DLL 每进程重复计入，会虚高）。

数据隔离：chdir 到临时目录并预置 .drifox，绝不读写用户真实数据。
"""

from __future__ import annotations

import argparse
import gc
import inspect
import json
import os
import statistics
import sys
import threading
import time
import traceback
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from benchmarks.bench_common import save_result, set_result_tag, setup_isolation  # noqa: E402

LONG_TASK_MS = 50.0  # 长任务阈值（用户可感知）
JANK_MS = 100.0  # 卡顿阈值
TICK_MS = 8
CHECK_S = 0.005


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(round((len(s) - 1) * q)))
    return round(s[idx], 1)


class JankMonitor:
    """主线程心跳 + 阻塞栈抓取。"""

    def __init__(self) -> None:
        from PyQt5.QtCore import QObject, Qt, QTimer

        self._beat = time.perf_counter()
        self._main_ident = threading.main_thread().ident
        self._gaps: list[float] = []
        self._cpu_beat = time.thread_time()
        self._cpu_gaps: list[float] = []
        self._gc_start = 0.0
        self._full_gc_ms: list[float] = []
        self._blocks: dict[str, dict] = {}  # 指纹 -> {count, max_ms, stack}
        self._reported = False
        self._stop = False
        self._pending_scene = "(setup)"

        self._timer = QTimer()
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)

        self._thread = threading.Thread(target=self._monitor, daemon=True, name="SceneJankMonitor")

    # ── 生命周期 ──
    def start(self) -> None:
        self._timer.start()
        self._thread.start()
        gc.callbacks.append(self._record_gc)

    def stop(self) -> None:
        self._stop = True
        self._timer.stop()
        gc.callbacks.remove(self._record_gc)

    def mark(self, scene: str) -> None:
        """切换场景：清空本场采样。"""
        # 从操作开始重新计时。首跳前可能正是同步建卡最慢的一段，不能整段丢弃。
        self._beat = time.perf_counter()
        self._pending_scene = scene
        self._cpu_beat = time.thread_time()
        self._gaps.clear()
        self._cpu_gaps.clear()
        self._full_gc_ms.clear()
        self._blocks.clear()
        self._reported = False

    # ── 采样 ──
    def _record_gc(self, phase: str, info: dict) -> None:
        # 全代回收也可能从后台线程发起，此时只有主线程栈无法判断停顿来源。
        if info["generation"] != 2:
            return
        if phase == "start":
            self._gc_start = time.perf_counter()
        elif self._gc_start:
            self._full_gc_ms.append(round((time.perf_counter() - self._gc_start) * 1000, 1))
            self._gc_start = 0.0

    def _tick(self) -> None:
        now = time.perf_counter()
        gap_ms = (now - self._beat) * 1000.0
        # 只计 Qt 主线程。长间隔可能包含调度、锁和原生等待，采样栈不能单独说明瓶颈。
        cpu = time.thread_time()
        self._cpu_gaps.append((cpu - self._cpu_beat) * 1000)
        self._cpu_beat = cpu
        self._gaps.append(gap_ms)
        self._beat = now
        self._reported = False

    def _stack_key(self) -> tuple[str, str]:
        frame = sys._current_frames().get(self._main_ident)
        if frame is None:
            return "(无主线栈)", "#0"
        chain = []
        while frame is not None and len(chain) < 12:
            code = frame.f_code
            chain.append(f"{Path(code.co_filename).name}:{frame.f_lineno} {code.co_name}")
            frame = frame.f_back
        tail = chain[:6]
        return " <- ".join(tail), "#" + "|".join(chain[:3])

    def _monitor(self) -> None:
        while not self._stop:
            time.sleep(CHECK_S)
            gap_ms = (time.perf_counter() - self._beat) * 1000.0
            if gap_ms < LONG_TASK_MS or self._reported:
                continue
            self._reported = True
            scene = self._pending_scene
            text, key = self._stack_key()
            slot = self._blocks.get(key)
            if slot is None:
                self._blocks[key] = {"count": 1, "max_ms": round(gap_ms, 1), "stack": text, "scene": scene}
            else:
                slot["count"] += 1
                slot["max_ms"] = max(slot["max_ms"], round(gap_ms, 1))

    # ── 结果 ──
    def result(self, extra: dict | None = None) -> dict:
        samples = [g for g in self._gaps if g > 0]
        long_cpu = [cpu for gap, cpu in zip(self._gaps, self._cpu_gaps) if gap >= LONG_TASK_MS]
        out = {
            "samples": len(samples),
            "ui_cpu_total_ms": round(sum(self._cpu_gaps), 1),
            "ui_cpu_p95_ms": _pct(self._cpu_gaps, 0.95),
            "long_task_cpu_total_ms": round(sum(long_cpu), 1),
            "long_task_cpu_max_ms": round(max(long_cpu, default=0.0), 1),
            "first_gap_ms": round(samples[0], 1) if samples else 0.0,
            "full_gc_ms": self._full_gc_ms.copy(),
            "frame_p50_ms": _pct(samples, 0.50),
            "frame_p95_ms": _pct(samples, 0.95),
            "frame_max_ms": round(max(samples), 1) if samples else 0.0,
            "long_tasks": sum(1 for g in samples if g >= LONG_TASK_MS),
            "janks": sum(1 for g in samples if g >= JANK_MS),
            "blocked_total_ms": round(sum(g for g in samples if g >= LONG_TASK_MS), 1),
            "block_sources": sorted(
                self._blocks.values(), key=lambda v: v["max_ms"], reverse=True
            )[:5],
        }
        if extra:
            out.update(extra)
        return out


# ── 布局链插桩（仅 --instrument-layout）──
def _install_layout_probes(stack_for: str = "") -> dict:
    """包装布局相关 Python 回调，统计次数 / 累计 / 最大耗时。

    Qt 的布局全量重排发生在 C++ 层（cProfile 抓不到），所以按「容器
    setGeometry / 卡片 resizeEvent / 高度上报 / 全局 eventFilter」分层计时：
    回答「一次 70ms 重排花在多少次回调、平均每次多少」。计时有嵌套（外层
    包含内层），看的是分布而非求和。

    stack_for: 指定标签时额外采样其 Python 调用栈指纹（前 800 次），
        用于回答「同一渲染后为何会连锁多次重排」。
    """
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout
    from plugins.qt_frontend.widgets.splitter_corners import SplitterCornerController

    stats: dict[str, dict] = {}
    stacks: dict[str, int] = {}
    geom_gaps: list[float] = []
    last_geom = {"t": None}

    def wrap(cls, name: str) -> None:
        orig = getattr(cls, name)
        label = f"{cls.__name__}.{name}"

        def inner(*args, **kwargs):
            if label == "ChatMessageLayout.setGeometry":
                _now = time.perf_counter()
                if last_geom["t"] is not None:
                    geom_gaps.append((_now - last_geom["t"]) * 1000.0)
                last_geom["t"] = _now
            if label == stack_for:
                frame = sys._getframe(1)
                chain = []
                while frame is not None and len(chain) < 7:
                    chain.append(f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}")
                    frame = frame.f_back
                key = " <- ".join(chain)
                stacks[key] = stacks.get(key, 0) + 1
            t0 = time.perf_counter()
            try:
                return orig(*args, **kwargs)
            finally:
                dt = (time.perf_counter() - t0) * 1000.0
                slot = stats.setdefault(label, {"count": 0, "total_ms": 0.0, "max_ms": 0.0})
                slot["count"] += 1
                slot["total_ms"] += dt
                slot["max_ms"] = max(slot["max_ms"], dt)

        setattr(cls, name, inner)

    wrap(ChatMessageLayout, "setGeometry")
    wrap(MessageCard, "resizeEvent")
    wrap(MessageCard, "_on_qt_viewer_height")
    wrap(MessageCard, "append_text")
    wrap(MarkdownBlockViewer, "resizeEvent")
    wrap(MarkdownBlockViewer, "_reconcile")
    wrap(MarkdownBlockViewer, "_perform_update")
    wrap(SplitterCornerController, "eventFilter")
    stats["__stacks__"] = stacks  # dict 引用：report 时再排序（构造时还为空）
    stats["__gaps__"] = geom_gaps
    return stats


def _install_warmup() -> None:
    """实验：进程启动后预建一块代码块/正文标签，把 pygments/字体/QTextEdit
    的首次冷启动成本从首帧挪到启动期（仅诊断用）。"""
    from PyQt5.QtWidgets import QApplication

    from plugins.qt_frontend.widgets.markdown_block_viewer import CodeBlockWidget, RichTextLabel

    t0 = time.perf_counter()
    warm_code = CodeBlockWidget("def warm(x):\n    return x + 1\n", "python")
    warm_text = RichTextLabel("<p>预热正文标签</p>")
    QApplication.processEvents()
    warm_code.deleteLater()
    warm_text.deleteLater()
    print(f"[probe] warmup = {round((time.perf_counter() - t0) * 1000, 1)}ms", flush=True)

def _install_page_toggle(enabled: bool) -> None:
    """实验：关掉首帧分片渲染，对比同步一次性建块（仅诊断用）。"""
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer

    if not enabled:
        MarkdownBlockViewer._should_page_body = lambda self, items: False
    print(f"[probe] paged render = {enabled}", flush=True)

def _install_height_throttle(interval_ms: int) -> None:
    """实验：把卡片高度上报改为按间隔提交（setFixedHeight），定位「同帧连锁重排」。"""
    from PyQt5.QtCore import QTimer

    from plugins.qt_frontend.widgets.message_card import MessageCard

    def _throttled(self, h):
        self._unpin_layout_height()
        self._last_height_delta = 0
        pend = self.__dict__.setdefault("_pending_qt_h", {"v": None})
        pend["v"] = max(40, int(h))
        timer = self.__dict__.get("_qt_h_timer")
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: _flush(self))
            self.__dict__["_qt_h_timer"] = timer
        if not timer.isActive():
            timer.start(interval_ms)

    def _flush(self):
        pend = self.__dict__.get("_pending_qt_h")
        value = pend.get("v") if pend else None
        if value is None:
            return
        viewer = getattr(self, "viewer", None)
        if viewer is not None and hasattr(viewer, "setFixedHeight"):
            viewer.setFixedHeight(int(value))
        self.heightChanged.emit(max(40, int(value)))

    MessageCard._on_qt_viewer_height = _throttled


# ── 块控件插桩（仅 --instrument-blocks）──
_BLOCK_PROBES: dict[str, dict] = {}


def _reset_block_probes() -> None:
    for slot in _BLOCK_PROBES.values():
        slot["count"] = 0
        slot["total_ms"] = 0.0
        slot["max_ms"] = 0.0


def _snapshot_block_probes() -> dict:
    """取走当前累计值并清零（供单次布局采样）。"""
    snap = {label: dict(slot) for label, slot in _BLOCK_PROBES.items() if slot["count"]}
    _reset_block_probes()
    return snap


def _install_block_probes() -> dict:
    """把正文块控件替换为带计时的子类，按「类名.方法」聚合布局回调成本。

    为什么必须子类替换：Qt 的 sizeHint / heightForWidth / resizeEvent 由 C++
    布局引擎虚调用，运行时给类 setattr 进不了 sip 的虚分派表（C++ 侧仍调原
    实现）；只有类定义期存在的方法才被调到。替换的是模块级类符号——
    `_build_block_widget` 调用时按模块全局名取类，且仓库内无对这些类的
    isinstance 反向依赖（grep 验证）。

    注意：插桩本身给每次回调加 ~0.5µs Python 开销，块多时累计可达百 µs 级；
    看占比可以，看绝对值要和无插桩基线对照。
    """
    import plugins.qt_frontend.widgets.markdown_block_viewer as mbv

    def make_probe(base, methods):
        ns = {}
        for name in methods:
            orig = getattr(base, name)
            label = f"{base.__name__}.{name}"

            def inner(self, *a, __orig=orig, __label=label, **kw):
                t0 = time.perf_counter()
                try:
                    return __orig(self, *a, **kw)
                finally:
                    dt = (time.perf_counter() - t0) * 1000.0
                    slot = _BLOCK_PROBES.setdefault(
                        __label, {"count": 0, "total_ms": 0.0, "max_ms": 0.0}
                    )
                    slot["count"] += 1
                    slot["total_ms"] += dt
                    if dt > slot["max_ms"]:
                        slot["max_ms"] = dt

            ns[name] = inner
        return type(f"_Probe{base.__name__}", (base,), ns)

    spec = {
        "RichTextLabel": ("sizeHint", "heightForWidth", "resizeEvent", "update_content"),
        "CodeBlockWidget": ("sizeHint", "resizeEvent", "update_content", "_update_height"),
        "TableBlockWidget": ("sizeHint", "heightForWidth", "resizeEvent", "update_content"),
        "QuoteCard": ("sizeHint", "heightForWidth", "resizeEvent", "update_content"),
        "HRSeparator": ("sizeHint", "resizeEvent"),
    }
    replaced = []
    for cls_name, methods in spec.items():
        base = getattr(mbv, cls_name, None)
        if base is None:
            continue
        methods = tuple(m for m in methods if hasattr(base, m))
        if not methods:
            continue
        setattr(mbv, cls_name, make_probe(base, methods))
        replaced.append(f"{cls_name}({','.join(methods)})")

    # ── 函数/方法级插桩：拆 _perform_update 内部（解析/槽映射/协调/建块）──
    def wrap_fn(owner, name, label, static=False):
        orig = getattr(owner, name)

        def inner(*a, **kw):
            t0 = time.perf_counter()
            try:
                return orig(*a, **kw)
            finally:
                dt = (time.perf_counter() - t0) * 1000.0
                slot = _BLOCK_PROBES.setdefault(label, {"count": 0, "total_ms": 0.0, "max_ms": 0.0})
                slot["count"] += 1
                slot["total_ms"] += dt
                if dt > slot["max_ms"]:
                    slot["max_ms"] = dt

        setattr(owner, name, staticmethod(inner) if static else inner)

    for fname in (
        "parse_blocks",
        "_parse_blocks_incremental",
        "_slot_items",
        "reconcile_widgets",
        "_block_key",
        "_md_to_html",
    ):
        if hasattr(mbv, fname):
            wrap_fn(mbv, fname, f"fn.{fname}")
            replaced.append(f"fn.{fname}")
    wrap_fn(mbv.MarkdownBlockViewer, "_grouped_items", "m._grouped_items")
    wrap_fn(mbv.MarkdownBlockViewer, "_build_block_widget", "m._build_block_widget", static=True)
    replaced.append("m._grouped_items; m._build_block_widget")
    print(f"[probe] block widgets instrumented: {'; '.join(replaced)}", flush=True)
    return _BLOCK_PROBES

def _report_layout_probes(stats: dict) -> list[dict]:
    if not stats:
        return []
    print("\n=== layout probes（累计 ms / 次数 / 平均 / 最大）===", flush=True)
    rows = []
    stack_info = stats.pop("__stacks__", None)
    gaps = stats.pop("__gaps__", None)
    for label, s in sorted(stats.items(), key=lambda kv: kv[1]["total_ms"], reverse=True):
        avg = s["total_ms"] / s["count"] if s["count"] else 0.0
        row = {"label": label, "total_ms": round(s["total_ms"], 1), "count": s["count"],
               "avg_ms": round(avg, 2), "max_ms": round(s["max_ms"], 1)}
        rows.append(row)
        print(f"  {label}: {row['total_ms']} / {row['count']} = {row['avg_ms']} avg, max {row['max_ms']}", flush=True)
    if gaps:
        buckets = {"<5ms（同帧连锁）": 0, "5~20ms": 0, "20~60ms": 0, ">60ms": 0}
        for gap in gaps:
            if gap < 5:
                buckets["<5ms（同帧连锁）"] += 1
            elif gap < 20:
                buckets["5~20ms"] += 1
            elif gap < 60:
                buckets["20~60ms"] += 1
            else:
                buckets[">60ms"] += 1
        print(f"\n=== setGeometry 间隔分布（共 {len(gaps)}）===", flush=True)
        for bname, cnt in buckets.items():
            print(f"  {bname}: {cnt}", flush=True)
    if stack_info and stack_info:
        print("\n=== stack fingerprints（top 8）===", flush=True)
        for chain, cnt in sorted(stack_info.items(), key=lambda kv: kv[1], reverse=True)[:8]:
            print(f"  x{cnt}: {chain}", flush=True)
    return rows


def _mem_private_mb() -> float:
    try:
        import psutil

        mem = psutil.Process().memory_info()
        private = getattr(mem, "private", None) or mem.rss
        return round(private / 1048576, 1)
    except Exception:  # noqa: BLE001 — 采样失败不影响场景
        return -1.0


# ── 数据种子 ──
_LONG_MD_UNIT = (
    "这是一段用于模拟大语言模型输出的中文正文，句子以句号分隔，段落之间留有空行以触发自然边界全量渲染。"
    "流式渲染管线会在软边界处合并派发渲染任务，在自然边界处立即刷新。\n\n"
    "- 列表项一：块级 reconcile 只重建尾部变化块，key 指纹命中直接复用\n"
    "- 列表项二：增量注入经节流合并，避免每 chunk 都打穿渲染层\n\n"
    "```python\n"
    "def bench_point(cards: list[str]) -> int:\n"
    "    return sum(len(c) for c in cards)\n"
    "```\n\n"
)


def _long_md(chars: int) -> str:
    n, rem = divmod(chars, len(_LONG_MD_UNIT))
    return _LONG_MD_UNIT * n + _LONG_MD_UNIT[:rem]


def _make_messages(rounds: int, answer_chars: int, tag: str) -> list[dict]:
    answer = _long_md(answer_chars) if answer_chars else "短回复，用于构造首屏一屏可容纳的历史层。"
    messages: list[dict] = []
    for i in range(rounds):
        messages.append({"role": "user", "content": f"第 {i + 1} 个问题（{tag}）：请说明当前实现。", "timestamp": "2026-12-12 10:00:00"})
        messages.append(
            {
                "role": "assistant",
                "content": f"第 {i + 1} 个回答：\n\n{answer}",
                "model_name": "scene-probe",
                "timestamp": "2026-12-12 10:00:05",
            }
        )
    return messages


def _seed(mw, title: str, rounds: int, answer_chars: int) -> str:
    sid = f"scene-{title}"
    mw.history_manager.save_session(
        messages=_make_messages(rounds, answer_chars, title),
        title=title,
        session_id=sid,
        project="场景探针",
    )
    mw.history_manager.flush()
    return sid


# ── 场景实现（每个返回 extra dict）──
def scene_first_paint(ctx: dict) -> dict:
    """主窗口（含标签宿主）首次 show 到首帧（进程内口径，不含解释器冷启动）。"""
    from PyQt5.QtCore import QEventLoop, QTimer

    mw = ctx["mw"]
    tm = ctx.get("tm")
    t0 = time.perf_counter()
    if tm is not None:
        tm.show()
    mw.show()
    loop = QEventLoop()
    QTimer.singleShot(120, loop.quit)
    loop.exec_()
    if ctx.get("live"):
        # 硬断言：顶层窗口未暴露（被遮挡/最小化/平台非真实桌面）时绘制被跳过，
        # 采到的帧节奏不代表真实体验。QWidget 无 isExposed，走顶层 QWindow。
        from PyQt5.QtWidgets import QApplication

        top = mw.window()
        handle = top.windowHandle()
        deadline = time.perf_counter() + 2.0
        while (handle is None or not handle.isExposed()) and time.perf_counter() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
            handle = top.windowHandle()
        if handle is None or not handle.isExposed():
            raise RuntimeError(
                "--live 主窗口未暴露（QWindow.isExposed()=False）：请确认窗口在屏内且未被遮挡"
            )
    return {"action_ms": round((time.perf_counter() - t0) * 1000, 1)}


def _pump(mw, ms: int) -> None:
    from PyQt5.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def scene_switch(ctx: dict) -> dict:
    """会话切换：在 3 个会话间来回切（含长历史重建）。"""
    mw = ctx["mw"]
    ids = ctx["session_ids"]
    per: list[float] = []
    for i in range(ctx["rounds"]):
        sid = ids[i % len(ids)]
        t0 = time.perf_counter()
        mw._switch_to_session_by_id(sid)
        _pump(mw, 180)
        per.append(round((time.perf_counter() - t0) * 1000, 1))
    return {"action_ms": round(statistics.median(per), 1), "action_max_ms": max(per), "switches": len(per)}


def scene_navigation(ctx: dict) -> dict:
    """交替调用同一会话的同步和交互入口，计入点击到第一次心跳的停顿。"""
    from PyQt5.QtCore import QEventLoop, Qt, QTimer

    from plugins.qt_frontend.capabilities.history_core import _session_manage

    mw = ctx["mw"]
    api = _session_manage(mw)
    target, _, short = ctx["session_ids"]
    _pump(mw, 1200)
    expected = 2 * ctx["session_rounds"]
    methods = ("select", "request_select")
    samples = {method: [] for method in methods}
    for i in range(ctx["rounds"]):
        for method in (methods if i % 2 == 0 else methods[::-1]):
            if not api["select"](short) or mw._current_session_id != short:
                raise RuntimeError("未能回到短会话")
            _pump(mw, 300)
            ticks = []
            timer = QTimer()
            timer.setTimerType(Qt.PreciseTimer)
            timer.timeout.connect(lambda ticks=ticks: ticks.append(time.perf_counter()))
            timer.start(8)
            start = time.perf_counter()
            ticks.append(start)
            if not api[method](target):
                raise RuntimeError("会话选择失败")
            returned = time.perf_counter()
            if mw._current_session_id != target:
                # 使用现有完成信号，避免轮询反复唤醒主线程影响后台解压。
                loop = QEventLoop()
                mw._history_load_ready.connect(loop.quit)
                try:
                    QTimer.singleShot(5000, loop.quit)
                    loop.exec_()
                finally:
                    mw._history_load_ready.disconnect(loop.quit)
            bound = time.perf_counter()
            if mw._displayed_session_id != target or len(mw._message_batch) != expected:
                raise RuntimeError("目标会话未完整绑定")
            _pump(mw, 350)
            timer.stop()
            gap = max(b - a for a, b in zip(ticks, ticks[1:]))
            samples[method].append([round(ms * 1000, 2) for ms in (returned - start, bound - start, gap)])
    for method, rows in samples.items():
        print(f"[navigation] {method} return/bind/gap ms {rows}", flush=True)
    return {"navigation_ms": samples}


def scene_scroll(ctx: dict) -> dict:
    """长会话滚动：滚到底再回顶，逐步推进（模拟滚轮连续输入）。"""
    mw = ctx["mw"]
    mw._switch_to_session_by_id(ctx["session_ids"][0])
    _pump(mw, 300)
    bar = mw.chat_scroll_area.verticalScrollBar()
    t0 = time.perf_counter()
    span = bar.maximum() - bar.minimum()
    for step in range(0, 21):
        bar.setValue(bar.minimum() + int(span * step / 20))
        _pump(mw, 16)
    for step in range(20, -1, -2):
        bar.setValue(bar.minimum() + int(span * step / 20))
        _pump(mw, 16)
    return {"action_ms": round((time.perf_counter() - t0) * 1000, 1), "scroll_span_px": span}


def _wait_landed(card, timeout_ms: int = 8000) -> float:
    """等卡片内容高度稳定，返回从调用起的耗时（ms）。无 viewer 返回 -1。

    两条通道分开测：Web（有 _is_js_ready）走文档 scrollHeight；Qt 渲染器无 JS，
    读 viewer 自身高度（contentHeightChanged 已把它落到 widget 上）。
    """
    viewer = getattr(card, "viewer", None)
    if viewer is None:
        return -1.0
    from PyQt5.QtCore import QEventLoop, QTimer

    use_js = hasattr(viewer, "_is_js_ready")
    t0 = time.perf_counter()
    deadline = t0 + timeout_ms / 1000.0
    last = -1
    probe: list[int] = []
    while time.perf_counter() < deadline:
        probe.clear()
        try:
            if use_js:
                viewer.runJavaScript("document.body.scrollHeight", lambda v: probe.append(int(v or 0)))
            else:
                probe.append(int(viewer.height()))
        except Exception:  # noqa: BLE001 — 页面已死则视为不可测
            return -1.0
        if use_js:
            loop = QEventLoop()
            QTimer.singleShot(60, loop.quit)
            loop.exec_()
        cur = probe[0] if probe else -1
        if cur > 0 and cur == last:
            return round((time.perf_counter() - t0) * 1000, 1)
        last = cur
        return_pump = QEventLoop()
        QTimer.singleShot(40, return_pump.quit)
        return_pump.exec_()
    return round((time.perf_counter() - t0) * 1000, 1)


def _ensure_visible(mw, tm=None, ms: int = 200) -> None:
    """确保主窗可见：卡片懒渲染要求顶层窗口可见且在 QStackedWidget 当前页。"""
    if tm is not None and not tm.isVisible():
        tm.show()
    if not mw.isVisible():
        mw.show()
    _pump(mw, ms)


def scene_stream(ctx: dict) -> dict:
    """流式输出：新卡逐 chunk 投递（40 字符/chunk，贴近真实吞字粒度）。"""
    from PyQt5.QtCore import QEventLoop, QTimer

    mw = ctx["mw"]
    # 流式场景可能单独跑：不可见窗口会把渲染推成 deferred，测不到任何渲染成本。
    _ensure_visible(mw, ctx.get("tm"))
    card = mw._append_assistant_message(timestamp="2026-12-12 10:10:00", model_name="scene-probe")
    card.start_streaming_anim()
    _pump(mw, 100)
    if hasattr(card, "ensure_rendered"):
        card.ensure_rendered()
    t_ready = time.perf_counter()
    viewer_ready_ms = -1.0
    for _ in range(200):  # 最多 20s：Web 通道要等 Servo 骨架注入（含进程冷启动）
        viewer = getattr(card, "viewer", None)
        if viewer is not None and (
            (not hasattr(viewer, "_is_js_ready")) or getattr(viewer, "_is_js_ready", False)
        ):
            viewer_ready_ms = round((time.perf_counter() - t_ready) * 1000, 1)
            break
        _pump(mw, 100)
    _pump(mw, 200)
    viewer_kind = type(getattr(card, "viewer", None)).__name__
    diag = {
        "lazy_rendered": bool(getattr(card, "_lazy_rendered", False)),
        "render_deferred": bool(getattr(card, "_render_deferred", False)),
        "visible": bool(card.isVisible()),
        "effectively_visible": bool(card._is_effectively_visible())
        if hasattr(card, "_is_effectively_visible")
        else None,
    }
    payload = _long_md(ctx["stream_chars"])
    chunk = 40
    t0 = time.perf_counter()
    for off in range(0, len(payload), chunk):
        if not ctx.get("no_append"):
            card.append_text(payload[off : off + chunk])
        loop = QEventLoop()
        QTimer.singleShot(ctx.get("chunk_interval_ms", 8), loop.quit)
        loop.exec_()
    feed_ms = round((time.perf_counter() - t0) * 1000, 1)
    t_finish = time.perf_counter()
    card.finish_streaming()
    finish_ms = round((time.perf_counter() - t_finish) * 1000, 1)
    land_ms = _wait_landed(card)
    total_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "action_ms": total_ms,
        "feed_ms": feed_ms,
        "finish_ms": finish_ms,
        "land_ms": land_ms,
        "viewer_ready_ms": viewer_ready_ms,
        "viewer_kind": viewer_kind,
        "diag": diag,
        "chars": len(payload),
    }


def scene_layout(ctx: dict) -> dict:
    """单张长卡布局成本拆解（需 --instrument-blocks 才有块内构成）。

    两个度量层：
    - body：只让正文布局失效再 activate，测「一张卡正文重排」的独立成本；
    - full：正文 + 聊天容器同时失效，activate 容器，走真实级联
      （容器 setGeometry → 卡片 resize → viewer resize → 正文布局 → 高度上报）。

    每拍前清零块控件计时，拍后快照累计，预热 3 拍后开始采样。
    """
    from collections import Counter

    mw = ctx["mw"]
    _ensure_visible(mw, ctx.get("tm"))
    card = mw._append_assistant_message(timestamp="2026-12-12 10:20:00", model_name="scene-probe")
    if hasattr(card, "ensure_rendered"):
        card.ensure_rendered()
    viewer = getattr(card, "viewer", None)
    if viewer is None:
        return {"error": "no viewer"}
    if not hasattr(viewer, "set_markdown"):
        # Servo 正文由独立进程排版。分别记录整窗改宽的同步派发时间和恢复原宽后的稳定等待。
        card.append_text(_long_md(ctx["stream_chars"]))
        card.finish_streaming()
        _pump(mw, 500)
        window = mw.window()
        size = window.size()
        initial_width = viewer.width()
        widths = {initial_width}
        dispatch = []
        try:
            for i in range(max(3, ctx["layout_iters"])):
                start = time.perf_counter()
                window.resize(size.width() + 8 + (i % 2) * 24, size.height())
                dispatch.append((time.perf_counter() - start) * 1000)
                _pump(mw, 16)
                widths.add(viewer.width())
            # 拖动预览期间正文允许冻结，松开后应跟上最终宽度。
            _pump(mw, 450)
            widths.add(viewer.width())
        finally:
            window.resize(size)
        _pump(mw, 300)
        widths.add(viewer.width())
        if len(widths) < 2:
            raise RuntimeError(f"正文宽度未发生变化，初始宽度 {initial_width}")
        timeout_ms = 8000
        wait_ms = _wait_landed(card, timeout_ms=timeout_ms)
        return {
            "viewer": type(viewer).__name__,
            "widths": sorted(widths),
            "resize_dispatch_p95_ms": _pct(dispatch, 0.95),
            "settle_ms": wait_ms,
            "settled": 0 <= wait_ms < timeout_ms,
        }
    _reset_block_probes()
    t_first = time.perf_counter()
    viewer.set_markdown(_long_md(ctx["stream_chars"]))
    first_ms = (time.perf_counter() - t_first) * 1000.0
    first_snap = _snapshot_block_probes()
    first_rows = sorted(
        (
            {
                "label": label,
                "count": s["count"],
                "total_ms": round(s["total_ms"], 1),
                "avg_ms": round(s["total_ms"] / max(1, s["count"]), 3),
            }
            for label, s in first_snap.items()
        ),
        key=lambda r: r["total_ms"],
        reverse=True,
    )
    print(f"[probe] first render: {round(first_ms, 1)}ms", flush=True)
    for row in first_rows[:10]:
        print(
            f"    {row['label']}: {row['total_ms']}ms / {row['count']} 次 = {row['avg_ms']}ms",
            flush=True,
        )
    _pump(mw, 500)
    # 布局只在几何真变化时才算：invalidate()+activate() 对未被 resize 的
    # 容器是空操作（实测块回调 0 次），必须交替改宽 1px 触发布局链。
    base_w = max(200, viewer._body_box.width())
    probe_diag = {
        "viewer_size": [viewer.width(), viewer.height()],
        "body_size": [viewer._body_box.width(), viewer._body_box.height()],
        "layout_count": viewer._body_lay.count(),
        "visible": bool(viewer.isVisible()),
        "activate_ret": bool(viewer._body_lay.activate()),
    }
    print(f"[probe] layout diag: {probe_diag}", flush=True)
    body_times: list[float] = []
    full_times: list[float] = []
    tail_times: list[float] = []
    engine_times: dict[str, list[float]] = {"sizeHint": [], "totalHeightForWidth": []}
    body_snaps: list[dict] = []
    full_snaps: list[dict] = []
    tail_snaps: list[dict] = []
    iters = max(3, int(ctx.get("layout_iters", 30)))
    chat_w = max(200, mw.chat_container.width())
    from PyQt5.QtCore import QCoreApplication

    for i in range(iters + 3):
        sample = i >= 3
        w = base_w + (1 if i % 2 == 0 else 0)
        _reset_block_probes()
        t0 = time.perf_counter()
        viewer._body_box.resize(w, viewer._body_box.height())
        dt_body = (time.perf_counter() - t0) * 1000.0
        snap_body = _snapshot_block_probes()
        # 0ms 高度定时器尾随：CodeBlockWidget.resizeEvent 里 start() 的那批
        # _height_timer 会在本拍事件循环里跑（document().size()+setFixedHeight），
        # 是「同帧连锁重排」的候选来源。
        _reset_block_probes()
        t0 = time.perf_counter()
        QCoreApplication.processEvents()
        dt_tail = (time.perf_counter() - t0) * 1000.0
        snap_tail = _snapshot_block_probes()
        # 布局引擎算术：C++ QLayout 内部实现，只能整体计时（同时会触发块回调）
        for name, fn in (
            ("sizeHint", lambda: viewer._body_lay.sizeHint()),
            ("totalHeightForWidth", lambda: viewer._body_lay.totalHeightForWidth(w)),
        ):
            _reset_block_probes()
            t0 = time.perf_counter()
            fn()
            engine_times[name].append((time.perf_counter() - t0) * 1000.0)
            _snapshot_block_probes()
        # 容器级：resize 后立即 activate（widgetResizable 滚动区会在事件循环里
        # 把尺寸改回，必须同步强制布局落定）
        _reset_block_probes()
        t0 = time.perf_counter()
        mw.chat_container.resize(
            chat_w + (1 if i % 2 == 0 else 0), mw.chat_container.height()
        )
        mw.chat_layout.activate()
        dt_full = (time.perf_counter() - t0) * 1000.0
        snap_full = _snapshot_block_probes()
        if i < 6:
            print(
                f"[probe] tick#{i} body={dt_body:.1f} tail={dt_tail:.1f} "
                f"full={dt_full:.1f}",
                flush=True,
            )
        if sample:
            body_times.append(dt_body)
            full_times.append(dt_full)
            tail_times.append(dt_tail)
            body_snaps.append(snap_body)
            full_snaps.append(snap_full)
            tail_snaps.append(snap_tail)

    def _merge(snaps):
        out: dict[str, dict] = {}
        for snap in snaps:
            for label, s in snap.items():
                slot = out.setdefault(label, {"count": 0, "total_ms": 0.0, "max_ms": 0.0})
                slot["count"] += s["count"]
                slot["total_ms"] += s["total_ms"]
                slot["max_ms"] = max(slot["max_ms"], s["max_ms"])
        return out

    def _rows(merged):
        return [
            {
                "label": label,
                "count": s["count"],
                "per_layout": round(s["count"] / max(1, len(body_times)), 1),
                "total_ms": round(s["total_ms"], 1),
                "per_layout_ms": round(s["total_ms"] / max(1, len(body_times)), 3),
                "avg_us": round(s["total_ms"] * 1000 / max(1, s["count"]), 1),
                "max_ms": round(s["max_ms"], 2),
            }
            for label, s in sorted(merged.items(), key=lambda kv: kv[1]["total_ms"], reverse=True)
        ]

    widgets = list(getattr(viewer, "_widgets", []))
    # ── 消融：逐类摘除/缩短块控件，定位正文布局成本落在哪类控件 ──
    import plugins.qt_frontend.widgets.markdown_block_viewer as _mbv

    def _measure_body(rounds: int = 8) -> float:
        times = []
        for k in range(rounds):
            wid = base_w + (1 if k % 2 == 0 else 0)
            t0 = time.perf_counter()
            viewer._body_box.resize(wid, viewer._body_box.height())
            times.append((time.perf_counter() - t0) * 1000.0)
            QCoreApplication.processEvents()
        return _pct(times, 0.5)

    rich = [w for w in widgets if isinstance(w, _mbv.RichTextLabel)]
    codes = [w for w in widgets if isinstance(w, _mbv.CodeBlockWidget)]
    ablate: dict = {"rich": len(rich), "code": len(codes)}
    ablate["baseline"] = _measure_body()
    saved = [(w, w.text()) for w in rich]
    for w, _ in saved:
        w.setText("短文本")
    ablate["rich_short"] = _measure_body()
    for w, html in saved:
        w.setText(html)
    _measure_body(2)
    for w in codes:
        w.hide()
    ablate["code_hidden"] = _measure_body()
    for w in codes:
        w.show()
    _measure_body(2)
    for w in rich:
        w.hide()
    ablate["rich_hidden"] = _measure_body()
    for w in rich:
        w.show()
    _measure_body(2)
    for w in rich + codes:
        w.hide()
    ablate["all_hidden"] = _measure_body()
    for w in rich + codes:
        w.show()
    _measure_body(2)
    print(f"[probe] ablation: {ablate}", flush=True)

    body_rows = _rows(_merge(body_snaps))
    full_rows = _rows(_merge(full_snaps))
    tail_rows = _rows(_merge(tail_snaps))
    block_types = dict(Counter(type(w).__name__ for w in widgets))
    print(f"\n=== layout breakdown（{iters} 拍，{len(widgets)} 块 {block_types}）===", flush=True)
    print(f"  body: {_pct(body_times, 0.5)}ms p50 / {_pct(body_times, 0.95)}ms p95", flush=True)
    for row in body_rows:
        print(
            f"    {row['label']}: {row['count']} 次/拍 {row['per_layout']}，"
            f"{row['per_layout_ms']}ms/拍，avg {row['avg_us']}µs，max {row['max_ms']}ms",
            flush=True,
        )
    print(
        f"  engine: sizeHint {_pct(engine_times['sizeHint'], 0.5)}ms p50，"
        f"totalHeightForWidth {_pct(engine_times['totalHeightForWidth'], 0.5)}ms p50",
        flush=True,
    )
    print(f"  tail(processEvents): {_pct(tail_times, 0.5)}ms p50 / {_pct(tail_times, 0.95)}ms p95", flush=True)
    for row in tail_rows:
        print(
            f"    {row['label']}: {row['count']} 次/拍 {row['per_layout']}，"
            f"{row['per_layout_ms']}ms/拍，avg {row['avg_us']}µs，max {row['max_ms']}ms",
            flush=True,
        )
    print(f"  full: {_pct(full_times, 0.5)}ms p50 / {_pct(full_times, 0.95)}ms p95", flush=True)
    for row in full_rows:
        print(
            f"    {row['label']}: {row['count']} 次/拍 {row['per_layout']}，"
            f"{row['per_layout_ms']}ms/拍，avg {row['avg_us']}µs，max {row['max_ms']}ms",
            flush=True,
        )
    return {
        "action_ms": round(sum(full_times), 1),
        "chars": ctx["stream_chars"],
        "first_render_ms": round(first_ms, 1),
        "first_rows": first_rows,
        "block_count": len(widgets),
        "block_types": block_types,
        "body_p50_ms": _pct(body_times, 0.5),
        "body_p95_ms": _pct(body_times, 0.95),
        "engine_sizehint_p50_ms": _pct(engine_times["sizeHint"], 0.5),
        "engine_hfw_p50_ms": _pct(engine_times["totalHeightForWidth"], 0.5),
        "tail_p50_ms": _pct(tail_times, 0.5),
        "tail_p95_ms": _pct(tail_times, 0.95),
        "full_p50_ms": _pct(full_times, 0.5),
        "full_p95_ms": _pct(full_times, 0.95),
        "body_rows": body_rows,
        "tail_rows": tail_rows,
        "full_rows": full_rows,
    }

def _wait_history_landed(mw, session_id: str) -> float:
    """冷切换异步建立卡片。等待当前会话的正文，不能对旧卡或空骨架立即结束计时。"""
    start = time.perf_counter()
    while time.perf_counter() - start < 10:
        _pump(mw, 16)
        if mw._current_session_id != session_id or mw._loading_session or mw._history_first_paint_gate().is_waiting:
            continue
        card = next(
            (c for batch in reversed(mw._batch_cards) for c in reversed(batch or []) if c.role == "assistant"),
            None,
        )
        viewer = getattr(card, "viewer", None)
        if viewer is None:
            continue
        if hasattr(viewer, "_is_js_ready") and (
            not viewer._is_js_ready
            or viewer.__dict__.get("_history_text_job")
            or viewer.__dict__.get("_document_height", 0) <= 0
        ):
            continue
        if _wait_landed(card) < 0:
            return -1.0
        return (time.perf_counter() - start) * 1000
    return -1.0


def scene_history(ctx: dict) -> dict:
    """历史会话加载：在短会话与「巨型单卡」会话间切换，测到内容落定。

    这条路径与流式不同：整段内容一次性 set_content → 全量 reconcile + 建块，
    是「打开含超长单卡的旧会话」的真实成本（vs 流式逐批增量）。
    """
    mw = ctx["mw"]
    heavy = ctx.get("heavy_session_id")
    if not heavy:
        return {"error": "no heavy session"}
    _ensure_visible(mw, ctx.get("tm"))
    per: list[float] = []
    switch_ms: list[float] = []
    lands: list[float] = []
    for _ in range(max(1, int(ctx["rounds"]))):
        mw._switch_to_session_by_id(ctx["session_ids"][-1])
        _pump(mw, 350)
        t0 = time.perf_counter()
        mw._switch_to_session_by_id(heavy)
        switch_ms.append(round((time.perf_counter() - t0) * 1000, 1))
        land = _wait_history_landed(mw, heavy)
        lands.append(round(land, 1))
        per.append(round((time.perf_counter() - t0) * 1000, 1))
    return {
        "action_ms": round(statistics.median(per), 1),
        "action_max_ms": max(per),
        "switch_median_ms": round(statistics.median(switch_ms), 1),
        "land_median_ms": round(statistics.median(lands), 1) if min(lands) >= 0 else -1.0,
        "unmeasured_rounds": sum(t < 0 for t in lands),
        "rounds": len(per),
    }


def scene_startup_input(ctx: dict) -> dict:
    """离屏输入覆盖启动后第八秒，分别记录键入间隔和一次性回收的成本。须独立进程运行。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication

    from plugins.qt_frontend.utils.memory_governor import freeze_startup_objects
    from plugins.qt_frontend.utils.startup_idle import StartupFreezeTimer

    if QApplication.platformName() != "offscreen":
        raise RuntimeError("启动输入探针仅在离屏平台运行")
    mw = ctx["mw"]
    _ensure_visible(mw, ctx["tm"])
    editor = mw.input_area
    editor.setFocus()
    marks = []
    results = {}
    start = time.perf_counter()

    def collect():
        t0 = time.perf_counter()
        results["freeze_at_ms"] = round((t0 - start) * 1000, 1)
        results["objects"] = freeze_startup_objects()
        results["freeze_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    StartupFreezeTimer(ctx["tm"], collect)
    _pump(mw, 7150)
    duration = max(0, ctx.get("startup_typing_ms", 0))
    until = time.perf_counter() + duration / 1000
    minimum = 2 if duration else 65
    while len(marks) < minimum or time.perf_counter() < until:
        marks.append(time.perf_counter())
        QTest.keyClick(editor, Qt.Key_A)
        _pump(mw, 32)
    assert editor.toPlainText().endswith("a" * len(marks))
    results["keys"] = len(marks)
    results["typing_end_ms"] = round((time.perf_counter() - start) * 1000, 1)
    results["max_key_gap_ms"] = round(max(b - a for a, b in zip(marks, marks[1:])) * 1000, 1)
    timeout = max(start + 13, until + 2)
    while "freeze_ms" not in results and time.perf_counter() < timeout:
        _pump(mw, 100)
    print("[startup_input]", results, flush=True)
    assert "freeze_ms" in results and results["freeze_at_ms"] >= results["typing_end_ms"], results
    return results


SCENES = {
    "startup_input": scene_startup_input,
    "first_paint": scene_first_paint,
    "switch": scene_switch,
    "navigation": scene_navigation,
    "scroll": scene_scroll,
    "stream": scene_stream,
    "layout": scene_layout,
    "history": scene_history,
}


def main() -> int:
    ap = argparse.ArgumentParser(description="全场景流畅性探针")
    ap.add_argument("--scenes", default="first_paint,switch,scroll,stream")
    ap.add_argument("--rounds", type=int, default=2, help="切换场景轮数（其他场景 1 轮）")
    ap.add_argument("--stream-chars", type=int, default=96000, help="流式场景总字符数")
    ap.add_argument("--chunk-interval-ms", type=int, default=8, help="流式每批间隔（真实模型 20~60ms）")
    ap.add_argument("--live", action="store_true", help="真窗口模式（默认 offscreen，无桌面环境可跑）")
    ap.add_argument("--repeat", type=int, default=1, help="每个场景重复次数（区分首次/稳态成本）")
    ap.add_argument("--instrument-layout", action="store_true", help="插桩布局链（容器 setGeometry / 卡片 resizeEvent / 高度上报）")
    ap.add_argument("--stream-no-append", action="store_true", help="流式场景不投递文本（测布局基线噪声，仅诊断用）")
    ap.add_argument("--no-height-report", action="store_true", help="重掉卡片高度上报（定位布局自激源，仅诊断用）")
    ap.add_argument("--stack-for", default="", help="采样该插桩标签的调用栈指纹（如 ChatMessageLayout.setGeometry）")
    ap.add_argument("--throttle-height-ms", type=int, default=0, help="实验：卡片高度改为按该间隔提交（0=关）")
    ap.add_argument("--session-rounds", type=int, default=24, help="种子长会话轮数（测布局成本与卡片数的关系）")
    ap.add_argument("--instrument-blocks", action="store_true", help="插桩正文块控件（sizeHint/heightForWidth/resizeEvent/update_content）")
    ap.add_argument("--layout-iters", type=int, default=30, help="layout 场景采样拍数")
    ap.add_argument("--no-paged-render", action="store_true", help="实验：关掉首帧分片渲染（同步一次性建块）")
    ap.add_argument("--warmup", action="store_true", help="实验：预建代码块/正文标签，把冷启动从首帧挪到启动期")
    ap.add_argument("--startup-idle", action="store_true", help="和桌面入口一样在建窗后调度启动空闲回收")
    ap.add_argument("--startup-typing-ms", type=int, default=0, help="启动输入持续时间，默认按 65 键。6000 覆盖第 12 秒")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("scene_fluency", live=args.live)
    # DRIFOX_DATA_DIR 必须显式指向隔离目录：只 chdir 不够，工作区/会话会把
    # Path.home()/.drifox 当默认落点（实测误写用户目录）。
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    if args.live:
        # 真窗口模式：清掉外部可能残留的离屏设置（setup_isolation 已做，防御性保留）
        os.environ.pop("QT_QPA_PLATFORM", None)
    else:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    from plugins.qt_frontend.utils.render_env import apply_render_env, default_config_path

    render_settings = apply_render_env(default_config_path())

    from PyQt5.QtCore import QCoreApplication, QEvent, Qt
    from PyQt5.QtWidgets import QApplication, QWidget

    if render_settings.get("use_open_gles", True):
        QCoreApplication.setAttribute(Qt.AA_UseOpenGLES)
    if render_settings.get("share_gl_contexts", True):
        QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication.instance() or QApplication(["scene-probe"])
    from plugins.qt_frontend.dispatch import install_dispatcher

    install_dispatcher()
    platform_name = QApplication.platformName()
    print(f"[platform] platformName={platform_name}", flush=True)
    native_platform = "cocoa" if sys.platform == "darwin" else "windows"
    if args.live and platform_name != native_platform:
        raise RuntimeError(f"--live 需要 {native_platform}，当前 platformName={platform_name!r}")

    from plugins.qt_frontend.qt import Theme, setFontFamilies, setTheme
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    settings = Settings.get_instance()
    try:
        setTheme(Theme.LIGHT if settings.theme_mode.value == "light" else Theme.DARK)
    except Exception:  # noqa: BLE001 — 主题取值失败不阻断探针
        setTheme(Theme.DARK)
    setFontFamilies([settings.llm_font_family.value])

    class _FakePage(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = settings

        def isActiveWindow(self):
            return True

        @property
        def workflow_name(self):
            return "scene_probe"

        @property
        def global_variables_changed(self):
            class _FakeSignal:
                def connect(self, *a, **kw):
                    pass

            return _FakeSignal()

        def setUpdatesEnabled(self, enabled):
            pass

        def update(self):
            pass

        def show_splitter(self):
            pass

        def hide_splitter(self):
            pass

    stage: list[tuple[str, float]] = []
    t_boot = time.perf_counter()

    def _mark(name: str) -> None:
        stage.append((name, round((time.perf_counter() - t_boot) * 1000, 1)))

    page = _FakePage()
    tm = TabManagerWindow.create_instance()
    _mark("tab_manager")
    tm.complete_construction()
    _mark("tab_manager_done")
    if not args.live:
        # 与整窗回归一致，隔离测量时禁用联网更新检查。
        OpenAIChatToolWindow._global_auto_update_checked = True
    win = OpenAIChatToolWindow(page)
    _mark("chat_window_ctor")
    if args.live:
        # 真窗口模式：必须真可见才有真实绘制/合成，屏幕外窗口会被跳过渲染。
        # 用小尺寸窗口降低干扰，测完即 cleanup。
        win.resize(1000, 700)
    tm.add_window(win)
    _mark("add_window")

    # startup_input 场景自己记录回收时刻，避免重复安装。
    if args.startup_idle and "startup_input" not in {s.strip() for s in args.scenes.split(",")}:
        from plugins.qt_frontend.utils.memory_governor import freeze_startup_objects
        from plugins.qt_frontend.utils.startup_idle import StartupFreezeTimer

        def collect_startup() -> None:
            freeze_startup_objects()

        StartupFreezeTimer(tm, collect_startup)

    monitor = JankMonitor()
    monitor.start()
    layout_stats = _install_layout_probes(args.stack_for) if args.instrument_layout else {}
    block_stats = _install_block_probes() if args.instrument_blocks else {}
    if args.no_paged_render:
        _install_page_toggle(False)
    if args.warmup:
        _install_warmup()
    if args.no_height_report:
        from plugins.qt_frontend.widgets.message_card import MessageCard as _MC

        def _skip_height(self, h):
            self._unpin_layout_height()
            self._last_height_delta = 0

        _MC._on_qt_viewer_height = _skip_height
    elif args.throttle_height_ms > 0:
        _install_height_throttle(args.throttle_height_ms)
        from plugins.qt_frontend.widgets.message_card import MessageCard as _MC2

        _orig_h = _MC2._on_qt_viewer_height
        print(f"[probe] height throttle = {args.throttle_height_ms}ms", flush=True)

    # 数据种子：长会话（24 轮 × 6k 字符）/ 中会话 / 短会话 / 巨型单卡（历史加载用）
    session_ids = [
        _seed(win, "长历史", args.session_rounds, 6000),
        _seed(win, "多轮", 12, 1200),
        _seed(win, "短", 4, 0),
    ]
    heavy_sid = _seed(win, "巨型单卡", 1, args.stream_chars)

    ctx = {
        "mw": win,
        "tm": tm,
        "session_ids": session_ids,
        "heavy_session_id": heavy_sid,
        "session_rounds": args.session_rounds,
        "rounds": args.rounds,
        "stream_chars": args.stream_chars,
        "chunk_interval_ms": args.chunk_interval_ms,
        "no_append": args.stream_no_append,
        "layout_iters": args.layout_iters,
        "startup_typing_ms": args.startup_typing_ms,
        "live": args.live,
    }
    report: dict = {
        "metric": "scene_fluency",
        "boot_stages_ms": stage,
        "boot_total_ms": round((time.perf_counter() - t_boot) * 1000, 1),
        "settings": {
            "rounds": args.rounds,
            "stream_chars": args.stream_chars,
            "live": args.live,
            "chunk_interval_ms": args.chunk_interval_ms,
            "session_rounds": args.session_rounds,
            "startup_idle": args.startup_idle,
            "startup_typing_ms": args.startup_typing_ms,
        },
        "scenes": {},
        "env": {"python": sys.version.split()[0], "platform": sys.platform},
    }

    try:
        for name in [s.strip() for s in args.scenes.split(",") if s.strip()]:
            fn = SCENES.get(name)
            if fn is None:
                print(f"[skip] 未知场景 {name}", flush=True)
                continue
            for rep in range(1, max(1, args.repeat) + 1):
                scene_key = name if args.repeat <= 1 else f"{name}#{rep}"
                mem_before = _mem_private_mb()
                monitor.mark(scene_key)
                err = ""
                extra: dict = {}
                try:
                    extra = fn(ctx) or {}
                except Exception as exc:  # noqa: BLE001 — 单场景失败不终止全量
                    err = f"{type(exc).__name__}: {exc}"
                    traceback.print_exc()
                _pump(win, 250)
                res = monitor.result(extra)
                res["mem_private_mb"] = [_mem_private_mb(), mem_before]
                if err:
                    res["error"] = err
                report["scenes"][scene_key] = res
                print(
                    f"\n=== {scene_key} ===  p50={res['frame_p50_ms']}ms p95={res['frame_p95_ms']}ms "
                    f"max={res['frame_max_ms']}ms  long={res['long_tasks']} jank={res['janks']} "
                    f"blocked={res['blocked_total_ms']}ms mem={res['mem_private_mb'][0]}MB {err}",
                    flush=True,
                )
                if res["long_tasks"]:
                    print(
                        f"    长间隔内主线程 CPU 共 {res['long_task_cpu_total_ms']}ms，"
                        f"单次最高 {res['long_task_cpu_max_ms']}ms",
                        flush=True,
                    )
                if res["full_gc_ms"]:
                    print(f"    全代回收耗时 ms {res['full_gc_ms']}", flush=True)
                for src in res["block_sources"]:
                    print(f"    [{src['max_ms']}ms x{src['count']}] {src['stack'][:220]}", flush=True)
    finally:
        monitor.stop()
        try:
            tm.cleanup()
        except Exception:  # noqa: BLE001 — 清理失败不掩盖测量结果
            traceback.print_exc()
        finally:
            # 探针只运行局部事件循环。像桌面退出一样，在 Qt 运行时仍存活时销毁窗口和渲染视图。
            tm.deleteLater()
            page.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    set_result_tag(args.tag or None)
    if args.instrument_layout:
        report["layout_probes"] = _report_layout_probes(layout_stats)
    if args.instrument_blocks:
        # 场景外（建卡/落定）的累计值，仅用于判断采样边界是否干净
        report["block_probes_leftover"] = {
            k: {"count": v["count"], "total_ms": round(v["total_ms"], 1)}
            for k, v in block_stats.items()
            if v["count"]
        }
    path = save_result("scene_fluency", report)
    print(f"\n结果已写入 {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
