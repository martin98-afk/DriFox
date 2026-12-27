# -*- coding: utf-8 -*-
"""GC 全代回收的主线程阻塞探针。

问题背景（真实日志证据）：
    [MainThreadWatchdog] 主线程阻塞 ≥500ms（当前间隙 524ms）
      engine.py:1022 deliver → adapters/ui.py:80 on_finished
      → engine.py:1062 _on_worker_finished → engine.py:203 cleanup
      → memory_governor.py:147 _compact_process_heap_after_cleanup
      → gc.collect()          ← 全代回收，栈顶

``memory_governor`` 已有节流（每 8 次清理 + 至少 120s 间隔才做全代），但
用户连续对话 8 轮就会撞上一次，表现为「用着用着卡一下」。

本脚本在真实主窗对象图下量化：
1. ``gc.collect()`` 全代 / ``gc.collect(1)`` 年轻代 / ``gc.collect(0)`` 的实际耗时
2. ``gc.freeze()`` 把启动期常驻对象移出扫描范围后的收益
3. 对象图规模（gc.get_count / gc.get_objects 数）与耗时的关系

运行：
    uv run --active python benchmarks/bench_gc_cost.py
    uv run --active python benchmarks/bench_gc_cost.py --cards 40 --rounds 5

判据：
    full_gc_ms  <= 100   全代回收不该让主线程卡过一帧的 6 倍
    young_gc_ms <= 20    年轻代回收应接近无感
"""
from __future__ import annotations

import argparse
import gc
import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from benchmarks.bench_common import save_result, set_result_tag, setup_isolation  # noqa: E402

FULL_GC_MS_MAX = 100.0
YOUNG_GC_MS_MAX = 20.0


def _pump(ms: int) -> None:
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.002)


def _time_gc(gen: int | None, rounds: int) -> dict:
    """测指定代 gc 的耗时分布。gen=None 表示全代。"""
    times: list[float] = []
    for _ in range(max(1, rounds)):
        t0 = time.perf_counter()
        if gen is None:
            gc.collect()
        else:
            gc.collect(gen)
        times.append(round((time.perf_counter() - t0) * 1000.0, 1))
    times.sort()
    return {
        "n": len(times),
        "median_ms": times[len(times) // 2],
        "max_ms": max(times),
        "samples": times,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="GC 全代回收阻塞探针")
    ap.add_argument("--cards", type=int, default=30, help="种子消息轮数（决定对象图规模）")
    ap.add_argument("--rounds", type=int, default=3, help="每种 gc 重复次数")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("gc_cost")
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["DRIFOX_PAINT_PROFILE"] = "0"

    from PyQt5.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication(["gc-cost"])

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
            return "gc_cost_probe"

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

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    tm = TabManagerWindow.create_instance()
    tm.complete_construction()

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    win = OpenAIChatToolWindow(_FakePage())
    tm.add_window(win)
    try:
        from benchmarks.bench_scene_fluency import _make_messages

        win.history_manager.save_session(
            messages=_make_messages(args.cards, 900, "GC 探针"),
            title="GC 探针",
            session_id="gc-probe",
            project="GC 探针",
        )
        win.history_manager.flush()
    except Exception:  # noqa: BLE001
        pass
    tm.show()
    _pump(800)

    obj_count = len(gc.get_objects())
    print(f"对象图规模: {obj_count} 个对象，gc count={gc.get_count()}", flush=True)

    # 基线：未 freeze
    full_before = _time_gc(None, args.rounds)
    young_before = _time_gc(1, args.rounds)
    gen0_before = _time_gc(0, args.rounds)
    print(
        f"[未 freeze] 全代 median={full_before['median_ms']}ms max={full_before['max_ms']}ms | "
        f"gen1 median={young_before['median_ms']}ms | gen0 median={gen0_before['median_ms']}ms",
        flush=True,
    )

    # freeze：把启动期常驻对象移入永久代，后续 gc 不再扫描它们。
    # gc.freeze() 返回 None（CPython 3.7+），移出数量用 get_objects 前后差算。
    gc.collect()
    before_freeze = len(gc.get_objects())
    gc.freeze()
    after_freeze = len(gc.get_objects())
    frozen = before_freeze - after_freeze
    # freeze 后必须重新造运行期对象：真实场景 freeze 之后仍会持续创建消息卡片、
    # 历史缓存等，只测「空图」会得到 0ms 的假数据。
    churn: list[dict] = []
    for i in range(20000):
        churn.append({"i": i, "payload": [j for j in range(5)]})
    obj_after = len(gc.get_objects())
    print(
        f"gc.freeze() 移出 {frozen} 个常驻对象；再造 {len(churn)} 个运行期对象，"
        f"当前扫描 {obj_after}",
        flush=True,
    )

    full_after = _time_gc(None, args.rounds)
    young_after = _time_gc(1, args.rounds)
    gen0_after = _time_gc(0, args.rounds)
    print(
        f"[freeze 后] 全代 median={full_after['median_ms']}ms max={full_after['max_ms']}ms | "
        f"gen1 median={young_after['median_ms']}ms | gen0 median={gen0_after['median_ms']}ms",
        flush=True,
    )
    gc.unfreeze()
    del churn

    speedup = full_before["median_ms"] / max(0.01, full_after["median_ms"])
    print(f"\n全代 GC {full_before['median_ms']}ms → {full_after['median_ms']}ms（{speedup:.1f}× 改善）")

    verdict = {
        "full_ok": full_after["max_ms"] <= FULL_GC_MS_MAX,
        "young_ok": young_after["max_ms"] <= YOUNG_GC_MS_MAX,
    }
    verdict["pass"] = all(verdict.values())
    print(
        f"\n[verdict] {'PASS' if verdict['pass'] else 'FAIL'} "
        f"(full_gc max {full_after['max_ms']}ms <= {FULL_GC_MS_MAX}ms ? {verdict['full_ok']}; "
        f"young_gc max {young_after['max_ms']}ms <= {YOUNG_GC_MS_MAX}ms ? {verdict['young_ok']})",
        flush=True,
    )

    set_result_tag(args.tag)
    save_result(
        "gc_cost",
        {
            "metric": "gc_cost",
            "settings": {"cards": args.cards, "rounds": args.rounds},
            "objects": obj_count,
            "objects_after_freeze": obj_after,
            "frozen": frozen,
            "before": {"full": full_before, "gen1": young_before, "gen0": gen0_before},
            "after": {"full": full_after, "gen1": young_after, "gen0": gen0_after},
            "speedup": round(speedup, 2),
            "thresholds": {"full_gc_ms": FULL_GC_MS_MAX, "young_gc_ms": YOUNG_GC_MS_MAX},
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
