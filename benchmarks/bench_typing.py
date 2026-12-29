# -*- coding: utf-8 -*-
"""输入框打字路径的主线程阻塞探针。

问题背景：输入框是最高频的交互面（每个按键都要过事件链：keyPress →
文本插入 → 高度自适应 → 提及卡过滤 → 布局）。这条路径上的任何同步开销
都会直接表现为「打字发涩」。

本脚本在真实主窗里逐字符插入文本，量化：
1. ``per_key_ms``    单次按键的同步耗时分布（p50/p95/max）
2. ``block_sources`` 打字期间主线程阻塞栈（谁在按键路径上做重活）
3. ``mention_ms``    输入 @ 触发文件提及卡过滤的成本
4. ``cpu_p95_ms``    同一批按键的主线程 CPU 耗时，辅助区分计算与等待，判据仍用实际耗时

运行：
    uv run --active python benchmarks/bench_typing.py --chars 200
    uv run --active python benchmarks/bench_typing.py --chars 200 --with-mention

判据：
    per_key_p95_ms <= 16   单键 p95 不超过一帧
    per_key_max_ms <= 50   单键最长不超过长任务阈值
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from benchmarks.bench_common import save_result, set_result_tag, setup_isolation  # noqa: E402

LONG_TASK_MS = 50.0
PER_KEY_P95_MAX = 16.0
PER_KEY_MAX = 50.0


class JankMonitor:
    """主线程心跳 + 阻塞栈抓取。"""

    def __init__(self) -> None:
        from PyQt5.QtCore import Qt, QTimer

        self._beat = time.perf_counter()
        self._main_ident = threading.main_thread().ident
        self._gaps: list[float] = []
        self._blocks: dict[str, dict] = {}
        self._reported = False
        self._stop = False
        self._timer = QTimer()
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)
        self._thread = threading.Thread(target=self._monitor, daemon=True, name="TypingJankMonitor")

    def start(self) -> None:
        self._timer.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop = True
        self._timer.stop()
        self._thread.join(timeout=1)

    def reset(self) -> None:
        self._gaps.clear()
        self._blocks.clear()
        self._reported = False
        self._beat = time.perf_counter()

    def _tick(self) -> None:
        now = time.perf_counter()
        self._gaps.append((now - self._beat) * 1000.0)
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
        return " <- ".join(chain[:6]), "#" + "|".join(chain[:3])

    def _monitor(self) -> None:
        while not self._stop:
            time.sleep(0.005)
            gap_ms = (time.perf_counter() - self._beat) * 1000.0
            if gap_ms < LONG_TASK_MS or self._reported:
                continue
            self._reported = True
            text, key = self._stack_key()
            slot = self._blocks.get(key)
            if slot is None:
                self._blocks[key] = {"count": 1, "max_ms": round(gap_ms, 1), "stack": text}
            else:
                slot["count"] += 1
                slot["max_ms"] = max(slot["max_ms"], round(gap_ms, 1))

    def result(self) -> dict:
        gaps = [g for g in self._gaps if g > 0]
        samples = gaps[1:] if len(gaps) > 2 else gaps
        return {
            "hb_max_ms": round(max(samples), 1) if samples else 0.0,
            "long_tasks": sum(1 for g in samples if g >= LONG_TASK_MS),
            "block_sources": sorted(self._blocks.values(), key=lambda v: -v["max_ms"])[:5],
        }


def _pump(ms: int) -> None:
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.001)


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(round((len(s) - 1) * q)))
    return round(s[idx], 2)


def main() -> int:
    ap = argparse.ArgumentParser(description="输入框打字路径阻塞探针")
    ap.add_argument("--chars", type=int, default=200, help="逐字符插入的数量")
    ap.add_argument("--with-mention", action="store_true", help="额外测 @ 触发提及卡过滤")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("typing")
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["DRIFOX_PAINT_PROFILE"] = "0"

    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication(["typing"])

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
            return "typing_probe"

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
    page = _FakePage()
    try:
        # 和整窗 UI 测试隔离策略一致。短探针不要启动退出时可能仍在联网的更新线程。
        with patch.object(OpenAIChatToolWindow, "_global_auto_update_checked", True):
            win = OpenAIChatToolWindow(page)
        tm.add_window(win)
        tm.show()
        return _measure(app, win, args)
    finally:
        try:
            tm.cleanup()
        finally:
            # 在 QApplication 存活时完成窗口及池化页面的延迟销毁。
            tm.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _measure(app, win, args) -> int:
    _pump(900)

    edit = getattr(win, "input_area", None)
    if edit is None:
        print("[error] 找不到 input_area", flush=True)
        return 2

    monitor = JankMonitor()
    monitor.start()
    _pump(100)

    # ── 逐字符插入 ──
    monitor.reset()
    per_key: list[float] = []
    cpu: list[float] = []
    text = "这是一段用于测量打字路径开销的文本，包含中文与 english words 以及数字 12345。"
    for i in range(max(1, args.chars)):
        ch = text[i % len(text)]
        t0 = time.perf_counter()
        cpu_start = time.thread_time_ns()
        cursor = edit.textCursor()
        cursor.insertText(ch)
        edit.setTextCursor(cursor)
        app.processEvents()
        cpu.append((time.thread_time_ns() - cpu_start) / 1e6)
        per_key.append((time.perf_counter() - t0) * 1000.0)
    typing_res = monitor.result()
    typing = {
        "n": len(per_key),
        "p50_ms": _pct(per_key, 0.50),
        "p95_ms": _pct(per_key, 0.95),
        "max_ms": round(max(per_key), 2),
        "total_ms": round(sum(per_key), 1),
        "cpu_p95_ms": _pct(cpu, 0.95),
        "cpu_total_ms": round(sum(cpu), 1),
        **typing_res,
    }
    print(
        f"[typing] {typing['n']} 键 p50={typing['p50_ms']}ms p95={typing['p95_ms']}ms "
        f"max={typing['max_ms']}ms total={typing['total_ms']}ms hb_max={typing['hb_max_ms']}ms "
        f"cpu_p95={typing['cpu_p95_ms']}ms cpu_total={typing['cpu_total_ms']}ms",
        flush=True,
    )
    for b in typing["block_sources"]:
        print(f"    {b['max_ms']:>7.1f}ms x{b['count']:<3d} {b['stack']}", flush=True)

    # ── @ 提及卡过滤 ──
    mention = None
    if args.with_mention:
        edit.clear()
        _pump(60)
        monitor.reset()
        per_char: list[float] = []
        for ch in "@app":
            t0 = time.perf_counter()
            cursor = edit.textCursor()
            cursor.insertText(ch)
            edit.setTextCursor(cursor)
            app.processEvents()
            per_char.append((time.perf_counter() - t0) * 1000.0)
        _pump(200)
        mention_res = monitor.result()
        mention = {
            "n": len(per_char),
            "p50_ms": _pct(per_char, 0.50),
            "max_ms": round(max(per_char), 2),
            **mention_res,
        }
        print(
            f"[mention] @app 逐键 p50={mention['p50_ms']}ms max={mention['max_ms']}ms "
            f"hb_max={mention['hb_max_ms']}ms",
            flush=True,
        )
        for b in mention["block_sources"]:
            print(f"    {b['max_ms']:>7.1f}ms x{b['count']:<3d} {b['stack']}", flush=True)

    monitor.stop()

    verdict = {
        "p95_ok": typing["p95_ms"] <= PER_KEY_P95_MAX,
        "max_ok": typing["max_ms"] <= PER_KEY_MAX,
    }
    verdict["pass"] = all(verdict.values())
    print(
        f"\n[verdict] {'PASS' if verdict['pass'] else 'FAIL'} "
        f"(p95 {typing['p95_ms']}ms <= {PER_KEY_P95_MAX}ms ? {verdict['p95_ok']}; "
        f"max {typing['max_ms']}ms <= {PER_KEY_MAX}ms ? {verdict['max_ok']})",
        flush=True,
    )

    set_result_tag(args.tag)
    save_result(
        "typing",
        {
            "metric": "typing",
            "settings": {"chars": args.chars, "with_mention": args.with_mention},
            "typing": typing,
            "mention": mention,
            "thresholds": {"per_key_p95_ms": PER_KEY_P95_MAX, "per_key_max_ms": PER_KEY_MAX},
            "verdict": verdict,
        },
    )
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
