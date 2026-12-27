# -*- coding: utf-8 -*-
"""@ 文件提及卡片打开路径的主线程阻塞探针。

问题背景（真实日志证据）：
    [MainThreadWatchdog] 主线程阻塞 ≥500ms（当前间隙 1228ms）
      file_mention_card.py:1478 _on_scan_finished → self._fs_watcher.addPath(d)

macOS 上 QFileSystemWatcher.addPath 为每条路径建独立 FSEvents 流，实测
约 30ms/个。本仓 1009 个非忽略目录 = 主线程冻结约 30 秒；watchdog 每次
阻塞只报一次，日志里的 1022/1104/1204/1228/1454ms 只是同一段冻结的碎片。

本脚本复现「用户按 @ 打开卡片」的完整链路并量化主线程阻塞：
    show_card(root_dir) → 后台线程 _scan_tree → 主线程 _on_scan_finished
    → 渲染 → 容器展开

输出三层证据：
1. ``block_sources``  —— 主线程心跳 gap ≥50ms 的阻塞栈指纹（谁冻的）
2. ``stage_ms``       —— show_card / 扫描线程 / 主线程落地 / 首渲染 分段耗时
3. ``watcher``        —— addPath 调用次数与累计耗时（直接量化 FSEvents 成本）

运行：
    uv run --active python benchmarks/bench_mention_open.py
    uv run --active python benchmarks/bench_mention_open.py --root . --rounds 3
    uv run --active python benchmarks/bench_mention_open.py --live

判据：
    main_block_max_ms <= 100   单次主线程阻塞不应超过一帧抖动可感知阈值
    addpath_total_ms  <= 50    打开卡片不该在主线程注册成百上千条监视路径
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
JANK_MS = 100.0
MAIN_BLOCK_MAX_MS = 100.0
ADDPATH_TOTAL_MS = 50.0


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(round((len(s) - 1) * q)))
    return round(s[idx], 1)


class JankMonitor:
    """主线程心跳 + 阻塞栈抓取（与 bench_scene_fluency 同口径）。"""

    def __init__(self) -> None:
        from PyQt5.QtCore import QObject, Qt, QTimer  # noqa: F401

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
        self._thread = threading.Thread(target=self._monitor, daemon=True, name="MentionJankMonitor")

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
            "samples": len(samples),
            "frame_p50_ms": _pct(samples, 0.50),
            "frame_p95_ms": _pct(samples, 0.95),
            "frame_max_ms": round(max(samples), 1) if samples else 0.0,
            "long_tasks": sum(1 for g in samples if g >= LONG_TASK_MS),
            "janks": sum(1 for g in samples if g >= JANK_MS),
            "blocked_total_ms": round(sum(g for g in samples if g >= LONG_TASK_MS), 1),
            "block_sources": sorted(self._blocks.values(), key=lambda v: -v["max_ms"])[:5],
        }


class WatcherProbe:
    """给 QFileSystemWatcher.addPath / removePaths 计时。"""

    def __init__(self) -> None:
        from PyQt5.QtCore import QFileSystemWatcher

        self.calls: list[dict] = []
        self.total_ms = 0.0
        self.paths = 0
        orig_add = QFileSystemWatcher.addPath
        orig_adds = QFileSystemWatcher.addPaths
        probe = self

        def add_path(wself, path):
            t0 = time.perf_counter()
            try:
                return orig_add(wself, path)
            finally:
                dt = (time.perf_counter() - t0) * 1000.0
                probe.total_ms += dt
                probe.paths += 1
                probe.calls.append({"op": "addPath", "ms": round(dt, 2), "path": str(path)[-60:]})

        def add_paths(wself, paths):
            t0 = time.perf_counter()
            try:
                return orig_adds(wself, paths)
            finally:
                dt = (time.perf_counter() - t0) * 1000.0
                n = len(paths)
                probe.total_ms += dt
                probe.paths += n
                probe.calls.append({"op": f"addPaths({n})", "ms": round(dt, 2), "path": ""})

        QFileSystemWatcher.addPath = add_path
        QFileSystemWatcher.addPaths = add_paths

    def result(self) -> dict:
        slow = sorted(self.calls, key=lambda c: -c["ms"])[:5]
        return {
            "addpath_calls": len(self.calls),
            "addpath_paths": self.paths,
            "addpath_total_ms": round(self.total_ms, 1),
            "slowest": slow,
        }


def _pump(ms: int) -> None:
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.002)


def _wait_until(pred, timeout_s: float) -> bool:
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.perf_counter() + timeout_s
    while time.perf_counter() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.002)
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="@ 文件提及卡片打开阻塞探针")
    ap.add_argument("--root", default=str(PROJECT_ROOT), help="扫描根目录（默认本仓库）")
    ap.add_argument("--rounds", type=int, default=3, help="重复打开次数")
    ap.add_argument("--live", action="store_true", help="真窗口（默认 offscreen）")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("mention_open")
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    if not args.live:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["DRIFOX_PAINT_PROFILE"] = "0"

    from plugins.qt_frontend.utils.render_env import apply_render_env, default_config_path

    render_settings = apply_render_env(default_config_path())
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication

    if render_settings.get("use_open_gles", True):
        QApplication.setAttribute(Qt.AA_UseOpenGLES)
    if render_settings.get("share_gl_contexts", True):
        QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication.instance() or QApplication(["mention-open"])

    from plugins.qt_frontend.qt import Theme, setFontFamilies, setTheme

    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard

    settings = Settings.get_instance()
    try:
        setTheme(Theme.LIGHT if settings.theme_mode.value == "light" else Theme.DARK)
    except Exception:  # noqa: BLE001
        setTheme(Theme.DARK)
    setFontFamilies([settings.llm_font_family.value])

    root = os.path.abspath(args.root)
    dir_count = 0
    for _dirpath, _dirnames, _filenames in os.walk(root):
        dir_count += 1
        if dir_count > 20000:
            break

    monitor = JankMonitor()
    watcher_probe = WatcherProbe()
    monitor.start()
    _pump(200)

    rounds: list[dict] = []
    for i in range(max(1, args.rounds)):
        card = FileMentionCard()
        if args.live:
            card.resize(520, 380)
            card.show()
        _pump(30)
        monitor.reset()

        t0 = time.perf_counter()
        card.show_card(root, query="")
        t_show = (time.perf_counter() - t0) * 1000.0

        # 等后台扫描线程结束
        t_scan0 = time.perf_counter()
        _wait_until(lambda: card._scan_thread is None, 60.0)
        t_scan = (time.perf_counter() - t_scan0) * 1000.0

        # 等主线程落地（_on_scan_finished 已执行完 => _cache_dirty False）
        _wait_until(lambda: not card._cache_dirty, 20.0)
        _pump(120)
        t_total = (time.perf_counter() - t0) * 1000.0

        res = monitor.result()
        rounds.append(
            {
                "round": i + 1,
                "show_card_ms": round(t_show, 1),
                "scan_wait_ms": round(t_scan, 1),
                "total_ms": round(t_total, 1),
                "cache_items": len(card._file_cache),
                "watched_dirs": len(card._watched_dirs),
                **res,
            }
        )
        print(
            f"[round {i + 1}] show={t_show:.1f}ms scan={t_scan:.1f}ms total={t_total:.1f}ms "
            f"items={len(card._file_cache)} watched={len(card._watched_dirs)} "
            f"main_block_max={res['frame_max_ms']:.1f}ms long={res['long_tasks']}",
            flush=True,
        )
        for b in res["block_sources"]:
            print(f"    {b['max_ms']:>7.1f}ms x{b['count']:<3d} {b['stack']}", flush=True)
        card.dismiss()
        card.deleteLater()
        _pump(60)

    monitor.stop()
    watcher = watcher_probe.result()
    worst_block = max((r["frame_max_ms"] for r in rounds), default=0.0)
    print(f"\n=== watcher === addPath calls={watcher['addpath_calls']} "
          f"paths={watcher['addpath_paths']} total={watcher['addpath_total_ms']}ms", flush=True)
    for c in watcher["slowest"]:
        print(f"    {c['ms']:>7.2f}ms {c['op']} {c['path']}", flush=True)

    verdict = {
        "main_block_ok": worst_block <= MAIN_BLOCK_MAX_MS,
        "addpath_ok": watcher["addpath_total_ms"] <= ADDPATH_TOTAL_MS,
    }
    verdict["pass"] = all(verdict.values())
    print(
        f"\n[verdict] {'PASS' if verdict['pass'] else 'FAIL'} "
        f"(main_block {worst_block:.1f}ms <= {MAIN_BLOCK_MAX_MS}ms ? {verdict['main_block_ok']}; "
        f"addPath {watcher['addpath_total_ms']}ms <= {ADDPATH_TOTAL_MS}ms ? {verdict['addpath_ok']})",
        flush=True,
    )

    set_result_tag(args.tag)
    save_result(
        "mention_open",
        {
            "metric": "mention_open",
            "settings": {"root": root, "rounds": args.rounds, "live": args.live},
            "root_dir_count": dir_count,
            "rounds": rounds,
            "watcher": watcher,
            "thresholds": {"main_block_max_ms": MAIN_BLOCK_MAX_MS, "addpath_total_ms": ADDPATH_TOTAL_MS},
            "verdict": verdict,
        },
    )
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
