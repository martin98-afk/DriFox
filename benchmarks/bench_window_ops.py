# -*- coding: utf-8 -*-
"""窗口状态切换（最大化/还原/全屏/最小化）的主线程阻塞探针。

问题背景（真实日志证据）：
    [MainThreadWatchdog] 主线程阻塞 ≥500ms（当前间隙 537ms）
      custom_title_bar.py:1104 eventFilter → _toggle_max_state
      → tab_manager_window.py:7491 showMaximized → super().showMaximized()
      → qframelesswindow/mac/__init__.py:81 paintEvent
      → _hideSystemTitleBar → 栈顶停在 AppKit 原生调用
同一天 showNormal 513ms、showMaximized 527ms。用户点最大化/还原按钮时
窗口要重绘多帧，每帧都重摊 7 次 AppKit 调用设置幂等窗口属性。

本脚本在真窗口下反复切换窗口状态，量化每次操作的主线程阻塞与耗时：
    - action_ms        单次调用的 Python 侧耗时（不含后续重绘）
    - block_max_ms     操作期间主线程最长卡顿（含重绘）
    - block_sources    阻塞栈指纹

运行（必须真窗口，offscreen 不触发 MacFramelessWindow.paintEvent）：
    uv run --active python benchmarks/bench_window_ops.py --rounds 5
    uv run --active python benchmarks/bench_window_ops.py --rounds 5 --no-patch

判据：
    action_max_ms <= 100   单次窗口状态切换的同步成本
    block_max_ms  <= 150   切换期间主线程最长卡顿（含一帧重绘）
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

from benchmarks.bench_common import save_result, set_result_tag, setup_isolation  # noqa: E402

LONG_TASK_MS = 50.0
ACTION_MAX_MS = 100.0
BLOCK_MAX_MS = 150.0


class JankMonitor:
    """主线程心跳 + 阻塞栈抓取（与 bench_scene_fluency 同口径）。"""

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
        self._thread = threading.Thread(target=self._monitor, daemon=True, name="WinJankMonitor")

    def start(self) -> None:
        self._timer.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop = True
        self._timer.stop()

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
            "frame_max_ms": round(max(samples), 1) if samples else 0.0,
            "long_tasks": sum(1 for g in samples if g >= LONG_TASK_MS),
            "blocked_total_ms": round(sum(g for g in samples if g >= LONG_TASK_MS), 1),
            "block_sources": sorted(self._blocks.values(), key=lambda v: -v["max_ms"])[:5],
        }


def _pump(ms: int) -> None:
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.002)


def main() -> int:
    ap = argparse.ArgumentParser(description="窗口状态切换阻塞探针")
    ap.add_argument("--rounds", type=int, default=5, help="每种切换重复次数")
    ap.add_argument("--no-patch", action="store_true", help="不装 qframelesswindow 补丁（对照基线）")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("window_ops")
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    os.environ["DRIFOX_PAINT_PROFILE"] = "0"

    from plugins.qt_frontend.utils.render_env import apply_render_env, default_config_path

    render_settings = apply_render_env(default_config_path())
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication, QWidget

    if render_settings.get("use_open_gles", True):
        QApplication.setAttribute(Qt.AA_UseOpenGLES)
    if render_settings.get("share_gl_contexts", True):
        QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication.instance() or QApplication(["window-ops"])

    if not args.no_patch:
        from plugins.foundation.infra.qframelesswindow_compat import patch_qframelesswindow_mac

        patch_qframelesswindow_mac()

    from plugins.qt_frontend.qt import Theme, setFontFamilies, setTheme

    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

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
            return "window_ops_probe"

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

    tm = TabManagerWindow.create_instance()
    tm.complete_construction()
    # 装真实对话窗口：空窗口的重绘成本远低于真实场景（无卡片、无滚动区），
    # 只有带内容的窗口才能量出 paintEvent 里的真实开销。
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    win = OpenAIChatToolWindow(_FakePage())
    tm.add_window(win)
    try:
        from benchmarks.bench_scene_fluency import _make_messages

        win.history_manager.save_session(
            messages=_make_messages(6, 900, "窗口探针"),
            title="窗口探针",
            session_id="win-ops-probe",
            project="窗口探针",
        )
        win.history_manager.flush()
    except Exception:  # noqa: BLE001
        pass
    tm.show()
    _pump(600)

    # 统计标题栏重设调用次数：这是 qframelesswindow.paintEvent 里每帧都跑的
    # 7 次 AppKit 调用入口，补丁生效后应只在状态真变化时进入。
    tb_calls = {"n": 0, "total_ms": 0.0, "max_ms": 0.0}
    try:
        from qframelesswindow.mac import MacFramelessWindow

        _orig_tb = MacFramelessWindow._hideSystemTitleBar

        def _counting_tb(self, showButton=False):
            t0 = time.perf_counter()
            try:
                return _orig_tb(self, showButton)
            finally:
                dt = (time.perf_counter() - t0) * 1000.0
                tb_calls["n"] += 1
                tb_calls["total_ms"] += dt
                tb_calls["max_ms"] = max(tb_calls["max_ms"], dt)

        MacFramelessWindow._hideSystemTitleBar = _counting_tb
    except Exception:  # noqa: BLE001
        pass

    monitor = JankMonitor()
    monitor.start()
    _pump(150)

    ops = {
        "maximize": lambda: tm.showMaximized(),
        "restore": lambda: tm.showNormal(),
    }
    results: dict[str, dict] = {}
    for name, fn in ops.items():
        timings: list[float] = []
        blocks: list[float] = []
        sources: list[dict] = []
        for _ in range(max(1, args.rounds)):
            monitor.reset()
            t0 = time.perf_counter()
            fn()
            dt = (time.perf_counter() - t0) * 1000.0
            timings.append(round(dt, 1))
            _pump(220)
            res = monitor.result()
            blocks.append(res["frame_max_ms"])
            if res["block_sources"]:
                sources.extend(res["block_sources"])
        sources.sort(key=lambda v: -v["max_ms"])
        results[name] = {
            "n": len(timings),
            "action_ms": timings,
            "action_median_ms": round(sorted(timings)[len(timings) // 2], 1),
            "action_max_ms": max(timings),
            "block_max_ms": max(blocks),
            "block_sources": sources[:3],
        }
        print(
            f"[{name}] action median={results[name]['action_median_ms']}ms "
            f"max={results[name]['action_max_ms']}ms  block_max={results[name]['block_max_ms']}ms",
            flush=True,
        )
        for b in results[name]["block_sources"]:
            print(f"    {b['max_ms']:>7.1f}ms x{b['count']:<3d} {b['stack']}", flush=True)

    monitor.stop()
    print(f"\n[titlebar] _hideSystemTitleBar 调用 {tb_calls['n']} 次"
          f"（{args.rounds * 2} 次状态切换）  total={tb_calls['total_ms']:.1f}ms"
          f"  max={tb_calls['max_ms']:.2f}ms/次", flush=True)
    worst_action = max((r["action_max_ms"] for r in results.values()), default=0.0)
    worst_block = max((r["block_max_ms"] for r in results.values()), default=0.0)
    verdict = {
        "action_ok": worst_action <= ACTION_MAX_MS,
        "block_ok": worst_block <= BLOCK_MAX_MS,
    }
    verdict["pass"] = all(verdict.values())
    print(
        f"\n[verdict] {'PASS' if verdict['pass'] else 'FAIL'} "
        f"(action_max {worst_action}ms <= {ACTION_MAX_MS}ms ? {verdict['action_ok']}; "
        f"block_max {worst_block}ms <= {BLOCK_MAX_MS}ms ? {verdict['block_ok']})",
        flush=True,
    )

    set_result_tag(args.tag)
    save_result(
        "window_ops",
        {
            "metric": "window_ops",
            "settings": {"rounds": args.rounds, "patched": not args.no_patch},
            "titlebar_calls": tb_calls["n"],
            "titlebar_total_ms": round(tb_calls["total_ms"], 1),
            "titlebar_max_ms": round(tb_calls["max_ms"], 2),
            "ops": results,
            "thresholds": {"action_max_ms": ACTION_MAX_MS, "block_max_ms": BLOCK_MAX_MS},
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
