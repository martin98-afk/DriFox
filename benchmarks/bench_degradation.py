# -*- coding: utf-8 -*-
"""长时间使用后的操作延迟退化探针。

问题背景：用户报「用久了越来越卡」。内存泄漏已有 longrun/ops 覆盖，但
**延迟退化**是另一条独立通道：即使内存不涨，信号重复连接、定时器累积、
缓存变慢都会让同一操作越做越慢。现有基准只测「第 1 次的耗时」，测不到
「第 1000 次变成多少」。

本脚本反复执行典型操作 N 轮，每 K 轮采样一次：
1. ``switch_ms``  —— 侧栏会话切换（含渲染落地）
2. ``scroll_ms``  —— 滚动到底再回顶
3. ``hb_p95_ms``  —— 主线程心跳 p95（用户输入排队程度）
4. ``rss_mb``     —— 进程内存（对照，排除「只是内存涨」的解释）

输出每项的**斜率**（ms/百轮）与 R²：斜率显著为正说明存在退化。

运行：
    uv run --active python benchmarks/bench_degradation.py --cycles 600 --sample-every 100
    uv run --active python benchmarks/bench_degradation.py --cycles 2000 --sample-every 200 --live

判据：
    switch_slope_ms_per_100 <= 1.0   切换延迟不该随使用轮次增长
    scroll_slope_ms_per_100 <= 1.0   滚动延迟不该随使用轮次增长
    hb_p95_slope_ms_per_100 <= 1.0   主线程响应不该随使用轮次变钝
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from benchmarks.bench_common import rss_mb, save_result, set_result_tag, setup_isolation, slope  # noqa: E402

SLOPE_MAX = 1.0  # ms / 100 轮


class Heartbeat:
    """8ms 心跳，统计 p95 抖动。"""

    def __init__(self) -> None:
        from PyQt5.QtCore import Qt, QTimer

        self._beat = time.perf_counter()
        self._gaps: list[float] = []
        self._timer = QTimer()
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def reset(self) -> None:
        self._gaps.clear()
        self._beat = time.perf_counter()

    def _tick(self) -> None:
        now = time.perf_counter()
        self._gaps.append((now - self._beat) * 1000.0)
        self._beat = now

    def p95(self) -> float:
        gaps = [g for g in self._gaps if g > 0]
        if not gaps:
            return 0.0
        s = sorted(gaps)
        idx = min(len(s) - 1, int(round((len(s) - 1) * 0.95)))
        return round(s[idx], 2)


def _pump(ms: int) -> None:
    """泵事件循环。

    ⚠️ 必须显式处理 DeferredDelete：``processEvents()`` 默认**不**投递
    DeferredDelete 事件，``deleteLater()`` 排队的对象会一直留在内存里。
    真实应用走 ``app.exec_()`` 会自然处理，探针只调 processEvents 时若不
    指定标志，会把「待删除」误测成「泄漏」（实测 QLabel 每轮 +1）。
    """
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.001)


def _measure_switch(tm, wins, rounds: int = 5) -> float:
    """测一次会话切换的耗时中位数。"""
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    times: list[float] = []
    for i in range(rounds):
        idx = i % max(1, len(wins))
        t0 = time.perf_counter()
        try:
            tm._on_tab_selected(idx)
        except Exception:  # noqa: BLE001
            return -1.0
        app.processEvents()
        times.append((time.perf_counter() - t0) * 1000.0)
    times.sort()
    return round(times[len(times) // 2], 2)


def _measure_scroll(mw, rounds: int = 3) -> float:
    """测一次「滚到底再回顶」的耗时。"""
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    area = getattr(mw, "chat_scroll_area", None)
    if area is None:
        return -1.0
    bar = area.verticalScrollBar()
    if bar is None or bar.maximum() <= bar.minimum():
        return -1.0
    times: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        bar.setValue(bar.maximum())
        app.processEvents()
        bar.setValue(bar.minimum())
        app.processEvents()
        times.append((time.perf_counter() - t0) * 1000.0)
    times.sort()
    return round(times[len(times) // 2], 2)


def main() -> int:
    ap = argparse.ArgumentParser(description="长时间使用后的操作延迟退化探针")
    ap.add_argument("--cycles", type=int, default=600, help="总操作轮数")
    ap.add_argument("--sample-every", type=int, default=100, help="每 N 轮采样一次")
    ap.add_argument("--live", action="store_true", help="真窗口（默认 offscreen）")
    ap.add_argument(
        "--only",
        default="switch,scroll,workbench",
        help="只跑指定推进操作（逗号分隔），用于隔离内存增长来源",
    )
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("degradation")
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    if not args.live:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["DRIFOX_PAINT_PROFILE"] = "0"

    from PyQt5.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication(["degradation"])

    from plugins.qt_frontend.qt import Theme, setFontFamilies, setTheme

    from plugins.foundation.utils.config import Settings

    settings = Settings.get_instance()
    try:
        setTheme(Theme.LIGHT if settings.theme_mode.value == "light" else Theme.DARK)
    except Exception:  # noqa: BLE001
        setTheme(Theme.DARK)
    setFontFamilies([settings.llm_font_family.value])

    class _FakePage(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = settings

        def isActiveWindow(self):  # noqa: N802
            return True

        @property
        def workflow_name(self):
            return "degradation_probe"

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

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    tm = TabManagerWindow.create_instance()
    tm.complete_construction()
    wins = []
    for i in range(3):
        win = OpenAIChatToolWindow(_FakePage())
        tm.add_window(win)
        wins.append(win)
        try:
            from benchmarks.bench_scene_fluency import _make_messages

            win.history_manager.save_session(
                messages=_make_messages(8, 700, f"退化探针{i}"),
                title=f"退化探针{i}",
                session_id=f"degrade-{i}",
                project="退化探针",
            )
            win.history_manager.flush()
        except Exception:  # noqa: BLE001
            pass
    tm.show()
    _pump(1200)

    drive_ops = {x.strip() for x in args.only.split(",") if x.strip()}
    print(f"[drive] 推进操作: {sorted(drive_ops)}", flush=True)

    hb = Heartbeat()
    hb.start()
    _pump(120)

    # tracemalloc 快照：RSS 涨不等于 Python 堆涨，两者分开看才能定位是
    # Python 对象累积还是 Qt/C++ 侧（样式、字体、绘制缓存）累积。
    import gc
    import tracemalloc

    if not tracemalloc.is_tracing():
        tracemalloc.start(5)
    gc.collect()
    gc.collect()
    snap_before = tracemalloc.take_snapshot()

    samples: list[dict] = []
    for cycle in range(0, args.cycles + 1, max(1, args.sample_every)):
        hb.reset()
        _pump(200)
        switch_ms = _measure_switch(tm, wins)
        scroll_ms = _measure_scroll(wins[0])
        p95 = hb.p95()
        rss = round(rss_mb(), 1)
        # Qt 侧对象计数：RSS 涨而 Python 堆不涨时，看 QWidget/QObject 数量
        # 是否累积（控件树泄漏）与 QPixmap 缓存大小。
        from PyQt5.QtCore import QObject
        from PyQt5.QtWidgets import QWidget

        widget_count = len([o for o in QObject.__subclasses__()]) if False else None
        widget_types: dict[str, int] = {}
        label_sigs: dict[str, int] = {}
        # QTimer / QObject 计数：控件数稳定但延迟退化时，常见原因是定时器或
        # 信号连接累积（每次操作新建一个 QTimer 却不 stop/delete）。
        try:
            import gc as _gc

            from PyQt5.QtCore import QTimer as _QTimer

            timer_count = sum(1 for o in _gc.get_objects() if isinstance(o, _QTimer))
        except Exception:  # noqa: BLE001
            timer_count = -1
        try:
            from PyQt5.QtWidgets import QApplication as _QA, QLabel

            all_widgets = _QA.allWidgets()
            widget_count = len(all_widgets)
            for w in all_widgets:
                cls = type(w).__name__
                widget_types[cls] = widget_types.get(cls, 0) + 1
                if isinstance(w, QLabel):
                    # 泄漏的 QLabel 靠父链 + objectName 指认来源
                    parent = w.parentWidget()
                    pname = f"{type(parent).__name__}#{parent.objectName()}" if parent else "(无父)"
                    sig = f"{pname}/{w.objectName() or '-'}"
                    label_sigs[sig] = label_sigs.get(sig, 0) + 1
        except Exception:  # noqa: BLE001
            widget_count = -1
        samples.append(
            {
                "cycle": cycle,
                "switch_ms": switch_ms,
                "scroll_ms": scroll_ms,
                "hb_p95_ms": p95,
                "rss_mb": rss,
                "widgets": widget_count,
                "widget_types": widget_types,
                "label_sigs": label_sigs,
                "timers": timer_count,
            }
        )
        print(
            f"[cycle {cycle:>5d}] switch={switch_ms:>7.2f}ms scroll={scroll_ms:>7.2f}ms "
            f"hb_p95={p95:>6.2f}ms rss={rss:>7.1f}MB widgets={widget_count} timers={timer_count}",
            flush=True,
        )
        # 推进轮次：按 --only 选择的动作组合，模拟真实使用
        for i in range(max(1, args.sample_every)):
            try:
                if "switch" in drive_ops:
                    tm._on_tab_selected(i % len(wins))
                if "scroll" in drive_ops:
                    area = getattr(wins[0], "chat_scroll_area", None)
                    if area is not None:
                        bar = area.verticalScrollBar()
                        if bar is not None and bar.maximum() > bar.minimum():
                            bar.setValue(bar.maximum() if i % 2 else bar.minimum())
                if "workbench" in drive_ops:
                    tm.set_workbench_visible(i % 4 == 0, persist=False)
            except Exception:  # noqa: BLE001
                pass
            if i % 10 == 0:
                _pump(8)

    hb.stop()

    gc.collect()
    gc.collect()
    snap_after = tracemalloc.take_snapshot()
    top_diff = []
    for stat in snap_after.compare_to(snap_before, "lineno")[:12]:
        frame = stat.traceback[0] if stat.traceback else None
        top_diff.append(
            {
                "kb": round(stat.size_diff / 1024.0, 1),
                "where": f"{Path(frame.filename).name}:{frame.lineno}" if frame else "?",
            }
        )
    print("\n=== Python 堆增长 Top12（KB）===")
    for d in top_diff:
        print(f"  {d['kb']:>9.1f}KB  {d['where']}")

    xs = [s["cycle"] for s in samples]
    def _slope(key: str) -> tuple[float, float]:
        ys = [s[key] for s in samples if s[key] is not None and s[key] >= 0]
        xv = [x for x, s in zip(xs, samples) if s[key] is not None and s[key] >= 0]
        if len(ys) < 2:
            return 0.0, 0.0
        raw, r2 = slope(xv, ys)
        return round(raw * 100.0, 3), round(r2, 3)  # 换算成 ms/百轮

    sw_slope, sw_r2 = _slope("switch_ms")
    sc_slope, sc_r2 = _slope("scroll_ms")
    hb_slope, hb_r2 = _slope("hb_p95_ms")
    rss_slope, rss_r2 = _slope("rss_mb")

    # 控件类型增量：直接指认泄漏的是哪一类 widget
    if len(samples) >= 2:
        first = samples[0].get("widget_types") or {}
        last = samples[-1].get("widget_types") or {}
        delta = []
        for cls in set(first) | set(last):
            d = last.get(cls, 0) - first.get(cls, 0)
            if d > 0:
                delta.append((d, cls))
        delta.sort(reverse=True)
        print("\n=== QWidget 增量 Top10 ===")
        for d, cls in delta[:10]:
            print(f"  +{d:>4d}  {cls}")
        lf = samples[0].get("label_sigs") or {}
        ll = samples[-1].get("label_sigs") or {}
        ldelta = sorted(
            ((ll.get(k, 0) - lf.get(k, 0), k) for k in set(lf) | set(ll)),
            reverse=True,
        )
        print("\n=== QLabel 增量 Top8（父链/对象名）===")
        for d, k in ldelta[:8]:
            if d > 0:
                print(f"  +{d:>4d}  {k}")

    print(f"\n=== 退化斜率（ms/百轮）===")
    print(f"  switch : {sw_slope:+.3f}  R²={sw_r2}")
    print(f"  scroll : {sc_slope:+.3f}  R²={sc_r2}")
    print(f"  hb_p95 : {hb_slope:+.3f}  R²={hb_r2}")
    print(f"  rss    : {rss_slope:+.3f} MB/百轮  R²={rss_r2}")

    verdict = {
        "switch_ok": sw_slope <= SLOPE_MAX,
        "scroll_ok": sc_slope <= SLOPE_MAX,
        "hb_ok": hb_slope <= SLOPE_MAX,
    }
    verdict["pass"] = all(verdict.values())
    print(
        f"\n[verdict] {'PASS' if verdict['pass'] else 'FAIL'} "
        f"(switch {sw_slope:+.3f} <= {SLOPE_MAX} ? {verdict['switch_ok']}; "
        f"scroll {sc_slope:+.3f} <= {SLOPE_MAX} ? {verdict['scroll_ok']}; "
        f"hb_p95 {hb_slope:+.3f} <= {SLOPE_MAX} ? {verdict['hb_ok']})",
        flush=True,
    )

    set_result_tag(args.tag)
    save_result(
        "degradation",
        {
            "metric": "degradation",
            "settings": {
                "cycles": args.cycles,
                "sample_every": args.sample_every,
                "live": args.live,
                "only": sorted(drive_ops),
            },
            "samples": samples,
            "python_heap_top": top_diff,
            "slopes": {
                "switch_ms_per_100": sw_slope,
                "switch_r2": sw_r2,
                "scroll_ms_per_100": sc_slope,
                "scroll_r2": sc_r2,
                "hb_p95_ms_per_100": hb_slope,
                "hb_r2": hb_r2,
                "rss_mb_per_100": rss_slope,
                "rss_r2": rss_r2,
            },
            "thresholds": {"slope_max_ms_per_100": SLOPE_MAX},
            "verdict": verdict,
        },
    )
    try:
        tm.close()
    except Exception:  # noqa: BLE001
        pass
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
