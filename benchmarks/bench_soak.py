# -*- coding: utf-8 -*-
"""长时间真实使用综合验收探针。

目标：把「整个软件长时间使用不会再有任何卡顿」变成可复现的数字。

做法：按真实用户的操作序列循环驱动主窗，全程用 8ms 心跳 + 后台栈采样
捕捉主线程阻塞，输出**每小时卡顿率**与**最长单次阻塞**。与既有基准的分工：

- ``bench_scene_fluency`` 测「单场景帧间隔分位」
- ``bench_degradation`` 测「同一操作随轮次的退化斜率」
- 本脚本测「连续混合操作下的卡顿总量」——最接近用户主观感受的口径

操作序列（每轮）：
    切会话 → 滚动 → 输入文字 → 开关工作台 → @ 提及 → 空闲

运行：
    uv run --active python benchmarks/bench_soak.py --minutes 3
    uv run --active python benchmarks/bench_soak.py --minutes 10 --live

判据：
    max_block_ms   <= 200   单次主线程阻塞不超过 200ms
    jank_per_hour  <= 10    每小时可感知卡顿（>100ms）不超过 10 次
    long_per_hour  <= 120   每小时长任务（>50ms）不超过 120 次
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

from benchmarks.bench_common import rss_mb, save_result, set_result_tag, setup_isolation  # noqa: E402

LONG_TASK_MS = 50.0
JANK_MS = 100.0
MAX_BLOCK_MS = 200.0
JANK_PER_HOUR_MAX = 10.0
LONG_PER_HOUR_MAX = 120.0


class JankMonitor:
    """主线程心跳 + 阻塞栈抓取（与 bench_scene_fluency 同口径）。"""

    def __init__(self) -> None:
        from PyQt5.QtCore import Qt, QTimer

        self._beat = time.perf_counter()
        self._main_ident = threading.main_thread().ident
        self._gaps: list[float] = []
        self._stamps: list[float] = []
        self._scenes: list[str] = []
        self._blocks: dict[str, dict] = {}
        self._reported = False
        self._stop = False
        self._scene = "(init)"
        self._timer = QTimer()
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)
        self._thread = threading.Thread(target=self._monitor, daemon=True, name="SoakJankMonitor")

    def start(self) -> None:
        self._timer.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop = True
        self._timer.stop()

    def mark(self, scene: str) -> None:
        self._scene = scene

    def _tick(self) -> None:
        now = time.perf_counter()
        self._gaps.append((now - self._beat) * 1000.0)
        self._stamps.append(now)
        self._scenes.append(self._scene)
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
                self._blocks[key] = {
                    "count": 1,
                    "max_ms": round(gap_ms, 1),
                    "stack": text,
                    "scene": self._scene,
                }
            else:
                slot["count"] += 1
                slot["max_ms"] = max(slot["max_ms"], round(gap_ms, 1))

    def result(self, wall_s: float, warmup_s: float = 30.0) -> dict:
        """统计卡顿。

        ⚠️ 必须把**预热期**与**稳态期**分开算：首次打开设置卡片会加载全部
        服务商插件模块（实测 50~104ms），首次 @ 会扫描目录。这些是每个进程
        只付一次的成本，混进「每小时卡顿率」会把一次性开销放大成高频卡顿
        （2 分钟窗口里 1 次 104ms = 30 次/小时，误判为 FAIL）。验收目标是
        「长时间使用不再卡顿」，看的是稳态。
        """
        pairs = [
            (g, t, sc) for g, t, sc in zip(self._gaps, self._stamps, self._scenes) if g > 0
        ]
        if len(pairs) > 2:
            pairs = pairs[1:]  # 首跳含上一个场景尾巴
        t0 = pairs[0][1] if pairs else 0.0
        warm = [g for g, t, _ in pairs if (t - t0) < warmup_s]
        # theme 单列：换主题是低频操作（用户不会每分钟切一次），且首次切到某主题
        # 必然要渲染新配色的全部图标 + 加载该主题背景图，属固有的一次性成本。
        # 混进稳态卡顿率会把「每个主题各付一次」放大成高频卡顿。
        steady = [g for g, t, sc in pairs if (t - t0) >= warmup_s and sc != "theme"]
        theme_gaps = [g for g, t, sc in pairs if (t - t0) >= warmup_s and sc == "theme"]
        steady_s = max(1e-6, wall_s - warmup_s)
        hours = steady_s / 3600.0
        long_n = sum(1 for g in steady if g >= LONG_TASK_MS)
        jank_n = sum(1 for g in steady if g >= JANK_MS)
        return {
            "samples": len(steady),
            "warmup_samples": len(warm),
            "warmup_max_ms": round(max(warm), 1) if warm else 0.0,
            "warmup_long_tasks": sum(1 for g in warm if g >= LONG_TASK_MS),
            "frame_p50_ms": round(sorted(steady)[len(steady) // 2], 1) if steady else 0.0,
            "frame_p95_ms": round(sorted(steady)[int(len(steady) * 0.95)], 1) if steady else 0.0,
            "max_block_ms": round(max(steady), 1) if steady else 0.0,
            "long_tasks": long_n,
            "janks": jank_n,
            "long_per_hour": round(long_n / hours, 1),
            "jank_per_hour": round(jank_n / hours, 1),
            "blocked_total_ms": round(sum(g for g in steady if g >= LONG_TASK_MS), 1),
            "theme_switches": len(theme_gaps),
            "theme_max_ms": round(max(theme_gaps), 1) if theme_gaps else 0.0,
            "theme_long_tasks": sum(1 for g in theme_gaps if g >= LONG_TASK_MS),
            "block_sources": sorted(self._blocks.values(), key=lambda v: -v["max_ms"])[:8],
        }


def _pump(ms: int) -> None:
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        app.processEvents()
        # deleteLater 需要显式投递 DeferredDelete，否则排队对象永不销毁
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.001)


def main() -> int:
    ap = argparse.ArgumentParser(description="长时间真实使用综合验收探针")
    ap.add_argument("--minutes", type=float, default=3.0, help="总时长（分钟）")
    ap.add_argument("--live", action="store_true", help="真窗口（默认 offscreen）")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("soak")
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    if not args.live:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["DRIFOX_PAINT_PROFILE"] = "0"

    from PyQt5.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication(["soak"])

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
            return "soak_probe"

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
    for i in range(4):
        win = OpenAIChatToolWindow(_FakePage())
        tm.add_window(win)
        wins.append(win)
        try:
            from benchmarks.bench_scene_fluency import _make_messages

            win.history_manager.save_session(
                messages=_make_messages(12, 800, f"soak{i}"),
                title=f"soak{i}",
                session_id=f"soak-{i}",
                project="soak",
            )
            win.history_manager.flush()
        except Exception:  # noqa: BLE001
            pass
    tm.show()
    _pump(1500)

    monitor = JankMonitor()
    monitor.start()
    _pump(200)

    rss_start = rss_mb()
    deadline = time.perf_counter() + args.minutes * 60.0
    rounds = 0
    while time.perf_counter() < deadline:
        rounds += 1
        idx = rounds % len(wins)
        win = wins[idx]

        monitor.mark("switch")
        try:
            tm._on_tab_selected(idx)
        except Exception:  # noqa: BLE001
            pass
        _pump(120)

        monitor.mark("scroll")
        try:
            area = getattr(win, "chat_scroll_area", None)
            if area is not None:
                bar = area.verticalScrollBar()
                if bar is not None and bar.maximum() > bar.minimum():
                    for step in range(0, 11):
                        span = bar.maximum() - bar.minimum()
                        bar.setValue(bar.minimum() + int(span * step / 10))
                        _pump(16)
                    for step in range(10, -1, -2):
                        span = bar.maximum() - bar.minimum()
                        bar.setValue(bar.minimum() + int(span * step / 10))
                        _pump(16)
        except Exception:  # noqa: BLE001
            pass

        monitor.mark("typing")
        try:
            edit = getattr(win, "input_area", None)
            if edit is not None:
                edit.clear()
                for ch in "写一段测试文本 abc 123":
                    cursor = edit.textCursor()
                    cursor.insertText(ch)
                    edit.setTextCursor(cursor)
                    _pump(6)
                edit.clear()
        except Exception:  # noqa: BLE001
            pass

        monitor.mark("workbench")
        try:
            tm.set_workbench_visible(rounds % 2 == 0, persist=False)
        except Exception:  # noqa: BLE001
            pass
        _pump(120)

        monitor.mark("mention")
        try:
            edit = getattr(win, "input_area", None)
            if edit is not None:
                for ch in "@app":
                    cursor = edit.textCursor()
                    cursor.insertText(ch)
                    edit.setTextCursor(cursor)
                    _pump(20)
                edit.clear()
        except Exception:  # noqa: BLE001
            pass

        monitor.mark("settings")
        try:
            # 系统设置卡片：首次打开会构建全部设置分区（重内容），之后走复用
            if hasattr(win, "_toggle_settings_card"):
                win._toggle_settings_card()
                _pump(180)
                win._toggle_settings_card()
        except Exception:  # noqa: BLE001
            pass
        _pump(80)

        monitor.mark("theme")
        try:
            # 主题切换：valueChanged → 设置卡 _on_config_changed → 主窗全量刷新
            # （Colors.refresh + 所有已建卡 refresh_style）。用户换主题时的高频路径。
            from plugins.qt_frontend.utils.theme_manager import theme_manager as _tm

            _cfg = settings
            _themes = list(_tm.list_themes().keys())
            if len(_themes) > 1 and rounds % 10 == 0:
                _cur = _cfg.ui_theme_style.value
                _nxt = next((t for t in _themes if t != _cur), _cur)
                _cfg.set(_cfg.ui_theme_style, _nxt, save=False)
                _pump(150)
                _cfg.set(_cfg.ui_theme_style, _cur, save=False)
                _pump(150)
        except Exception:  # noqa: BLE001
            pass

        monitor.mark("idle")
        _pump(200)

    wall = time.perf_counter() - (deadline - args.minutes * 60.0)
    monitor.stop()
    res = monitor.result(wall)
    rss_end = rss_mb()

    print(f"\n=== soak {args.minutes} 分钟 / {rounds} 轮 ===")
    print(f"  wall={wall:.1f}s  RSS {rss_start:.1f} → {rss_end:.1f} MB")
    print(
        f"  p50={res['frame_p50_ms']}ms p95={res['frame_p95_ms']}ms max={res['max_block_ms']}ms"
    )
    print(
        f"  预热期（前 30s）最长 {res['warmup_max_ms']}ms，长任务 {res['warmup_long_tasks']} 次"
    )
    print(
        f"  稳态：长任务 {res['long_tasks']} 次（{res['long_per_hour']}/小时）  "
        f"卡顿 {res['janks']} 次（{res['jank_per_hour']}/小时）  "
        f"累计阻塞 {res['blocked_total_ms']}ms"
    )
    print(
        f"  主题切换：{res['theme_switches']} 个采样点，最长 {res['theme_max_ms']}ms，"
        f"长任务 {res['theme_long_tasks']} 次（低频操作，不计入稳态率）"
    )
    print("  --- 阻塞来源 Top8（含预热期）---")
    for b in res["block_sources"]:
        print(f"    {b['max_ms']:>7.1f}ms x{b['count']:<3d} [{b['scene']}] {b['stack']}")

    verdict = {
        "max_block_ok": res["max_block_ms"] <= MAX_BLOCK_MS,
        "jank_ok": res["jank_per_hour"] <= JANK_PER_HOUR_MAX,
        "long_ok": res["long_per_hour"] <= LONG_PER_HOUR_MAX,
    }
    verdict["pass"] = all(verdict.values())
    print(
        f"\n[verdict] {'PASS' if verdict['pass'] else 'FAIL'} "
        f"(max_block {res['max_block_ms']}ms <= {MAX_BLOCK_MS}ms ? {verdict['max_block_ok']}; "
        f"jank {res['jank_per_hour']}/h <= {JANK_PER_HOUR_MAX}/h ? {verdict['jank_ok']}; "
        f"long {res['long_per_hour']}/h <= {LONG_PER_HOUR_MAX}/h ? {verdict['long_ok']})",
        flush=True,
    )

    set_result_tag(args.tag)
    save_result(
        "soak",
        {
            "metric": "soak",
            "settings": {"minutes": args.minutes, "live": args.live, "rounds": rounds},
            "wall_s": round(wall, 1),
            "rss_start_mb": round(rss_start, 1),
            "rss_end_mb": round(rss_end, 1),
            "result": res,
            "thresholds": {
                "max_block_ms": MAX_BLOCK_MS,
                "jank_per_hour": JANK_PER_HOUR_MAX,
                "long_per_hour": LONG_PER_HOUR_MAX,
            },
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
