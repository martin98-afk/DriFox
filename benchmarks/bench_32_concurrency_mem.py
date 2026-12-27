# -*- coding: utf-8 -*-
"""基准 7：32 并发会话资源占用对比（统一单后端 vs 老架构 32 个后端）

场景（每个场景独立子进程，避免同一进程堆增量互相污染）：
  baseline  只起 QApplication + 导入后端模块，不构造任何后端
  unified   1 个 ChatBackend（统一后端）+ 32 个会话 runner（每会话一份 UIEngine）
  legacy    32 个 ChatBackend（老架构：每窗口/标签一份后端，各 1 个会话 + 1 个 UIEngine）

每个场景在 gc 后采样 Windows GetProcessMemoryInfo 的 PrivateUsage / WorkingSetSize，
并统计关键组件实例数（ChatBackend / UIEngine / HookManager / ToolExecutor / SessionManager …）。

运行
----
  uv run python benchmarks/bench_32_concurrency_mem.py            # 起 3 个子进程并汇总
  uv run python benchmarks/bench_32_concurrency_mem.py --mode unified   # 单场景（子进程用）
输出
----
JSON(benchmarks/results/32_concurrency_mem.json) + 终端对比表。
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import subprocess
import sys
import time
from collections import Counter

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
os.environ["PYTHONIOENCODING"] = "utf-8"

import bench_common as bc  # noqa: E402

N_SESSIONS = 32

_WATCH = (
    "ChatBackend",
    "UIEngine",
    "HookManager",
    "ToolExecutor",
    "SessionManager",
    "BoundSessionManager",
    "SessionRunner",
    "SessionStore",
    "QThreadPool",
)


def _mem_mb() -> dict:
    """PrivateUsage / WorkingSetSize（MB），Windows 走 psapi，其余落 psutil。"""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        pmc = _PMC()
        pmc.cb = ctypes.sizeof(pmc)
        ok = ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb
        )
        if ok:
            return {
                "private_mb": pmc.PrivateUsage / 1024**2,
                "ws_mb": pmc.WorkingSetSize / 1024**2,
            }
    return {"private_mb": bc.private_mb(), "ws_mb": bc.rss_mb()}


def _instances() -> dict:
    c: Counter = Counter()
    for o in gc.get_objects():
        try:
            n = type(o).__name__
        except Exception:
            continue
        if n in _WATCH:
            c[n] += 1
    return dict(c)


def _build_sessions(backend, n: int):
    """把 backend 的会话数补到 n（initialize 已建 1 个）。"""
    sm = backend._session_manager
    if sm.max_cached_sessions < n:
        sm.max_cached_sessions = n
    guard = 0
    while len(sm.get_all_sessions()) < n and guard < n * 2:
        backend.create_session(trigger_hook=False)
        guard += 1
    return list(sm.get_all_sessions())


def _run_scene(mode: str, out_path: str) -> None:
    import logging

    bc.setup_isolation(f"32conc_{mode}")
    logging.disable(logging.INFO)

    from PyQt5.QtCore import QCoreApplication, Qt
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        QCoreApplication.setAttribute(Qt.AA_UseOpenGLES)
        QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        app = QApplication([])

    # 导入段（所有场景一致，算进基线）
    from plugins.conversation_engine.core.conversation.backend import ChatBackend  # noqa: F401
    from plugins.conversation_engine.core.conversation.service import ConversationService  # noqa: F401
    from plugins.extension_host.loaders.runtime_component_loader import ensure_engine_watcher

    ensure_engine_watcher()

    bc.full_gc(2)
    bc.spin_qt_events(app, 50)
    bc.full_gc(2)
    m0 = _mem_mb()
    t0 = time.perf_counter()

    if mode == "unified":
        backend = ChatBackend(window_id="unified")
        backend.initialize(get_model_config=lambda: {}, workdir="")
        sessions = _build_sessions(backend, N_SESSIONS)
        backend._ui_session_id = sessions[0].session_id
        backend.ensure_deferred_components()
        for s in sessions[1:]:
            backend.ensure_session_runner(s.session_id, s)
        n_runners = len(backend._session_runners)
        svc = ConversationService.get_instance()
        policy = svc.policy
    elif mode == "legacy":
        backends = []
        for i in range(N_SESSIONS):
            b = ChatBackend(window_id=f"legacy-{i}")
            b.initialize(get_model_config=lambda: {}, workdir="")
            b.ensure_deferred_components()
            backends.append(b)
        n_runners = sum(1 for b in backends if b._chat_engine is not None)
        policy = None
    elif mode == "baseline":
        n_runners = 0
        policy = None
    elif mode == "window":
        # 完整主窗口（TabManagerWindow + OpenAIChatToolWindow + 插件栈），
        # 与 tests/ui/conftest.py 的 ui_app 同链，代表老架构「单个窗口」的 UI 成本。
        from PyQt5.QtWidgets import QWidget
        from plugins.foundation.utils.config import Settings
        from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        settings = Settings.get_instance()
        try:
            from plugins.qt_frontend.qt import setFontFamilies, setTheme, Theme

            setTheme(Theme.LIGHT if settings.theme_mode.value == "light" else Theme.DARK)
            setFontFamilies([settings.llm_font_family.value])
        except Exception:
            pass

        class _FakePage(QWidget):
            def __init__(self):
                super().__init__()
                self.cfg = Settings.get_instance()

            def isActiveWindow(self):
                return True

            @property
            def workflow_name(self):
                return "bench_window"

            @property
            def global_variables_changed(self):
                class _S:
                    def connect(self, *a, **k):
                        pass

                return _S()

            def setUpdatesEnabled(self, e):
                pass

            def update(self):
                pass

            def show_splitter(self):
                pass

            def hide_splitter(self):
                pass

        page = _FakePage()
        tm = TabManagerWindow.create_instance()
        tm.complete_construction()
        window = OpenAIChatToolWindow(page)
        tm.add_window(window)
        tm.show()
        deadline = time.perf_counter() + 120
        while getattr(window, "_initialization_in_progress", False) and time.perf_counter() < deadline:
            bc.spin_qt_events(app, 50)
        bc.spin_qt_events(app, 800)  # 600ms 延迟批（引擎 / git 预热等）落地
        n_runners = 0
        policy = None
    else:
        raise SystemExit(f"unknown mode: {mode}")

    bc.full_gc(2)
    bc.spin_qt_events(app, 100)
    bc.full_gc(2)
    m1 = _mem_mb()
    elapsed = time.perf_counter() - t0

    result = {
        "mode": mode,
        "n_sessions": N_SESSIONS,
        "engines": n_runners,
        "baseline": m0,
        "after": m1,
        "delta_private_mb": round(m1["private_mb"] - m0["private_mb"], 1),
        "delta_ws_mb": round(m1["ws_mb"] - m0["ws_mb"], 1),
        "after_private_mb": round(m1["private_mb"], 1),
        "after_ws_mb": round(m1["ws_mb"], 1),
        "elapsed_s": round(elapsed, 2),
        "instances": _instances(),
        "max_parallel_runs": getattr(policy, "max_parallel_runs", None),
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)


def _spawn(mode: str, out_path: str) -> dict:
    cmd = [
        bc.real_python(),
        "-X",
        "utf8",
        os.path.abspath(__file__),
        "--mode",
        mode,
        "--out",
        out_path,
    ]
    env = bc.spawn_env()
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=900)
    if p.returncode != 0 or not os.path.exists(out_path):
        raise SystemExit(
            f"[{mode}] 子进程失败 rc={p.returncode}\nSTDOUT:\n{p.stdout[-3000:]}\nSTDERR:\n{p.stderr[-3000:]}"
        )
    with open(out_path, "r", encoding="utf-8") as f:
        return json.load(f)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["baseline", "unified", "legacy", "window"])
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    if args.mode:
        out_path = args.out or os.path.join(str(bc.RESULTS_DIR), f"32conc_{args.mode}.json")
        _run_scene(args.mode, os.path.abspath(out_path))
        return

    bc.warn_if_drifox_running("32_concurrency_mem")
    results = {}
    for mode in ("baseline", "unified", "legacy", "window"):
        out = os.path.join(str(bc.RESULTS_DIR), f"32conc_{mode}.json")
        results[mode] = _spawn(mode, out)
        print(f"[{mode}] done")

    base = results["baseline"]["after_private_mb"]
    uni = results["unified"]
    leg = results["legacy"]
    summary = {
        "n_sessions": N_SESSIONS,
        "results": results,
        "unified_extra_private_mb": round(uni["after_private_mb"] - base, 1),
        "legacy_extra_private_mb": round(leg["after_private_mb"] - base, 1),
        "unified_extra_ws_mb": round(uni["after_ws_mb"] - results["baseline"]["after_ws_mb"], 1),
        "legacy_extra_ws_mb": round(leg["after_ws_mb"] - results["baseline"]["after_ws_mb"], 1),
    }
    win = results["window"]
    win_private = round(win["after_private_mb"] - base, 1)
    summary["window_ui_private_mb"] = win_private
    summary["window_ui_ws_mb"] = round(win["after_ws_mb"] - results["baseline"]["after_ws_mb"], 1)
    # 老架构 32 个标签页 = 32 份完整窗口 UI + 32 份后端（本基准测得 legacy 后端增量）
    summary["legacy_32_windows_ui_estimate_private_mb"] = round(win_private * N_SESSIONS, 1)
    summary["legacy_over_unified_private"] = round(
        summary["legacy_extra_private_mb"] / max(summary["unified_extra_private_mb"], 0.1), 2
    )
    bc.save_result("32_concurrency_mem", summary)

    print("\n=== 32 并发资源占用（PrivateUsage / WorkingSet，MB）===")
    print(f"{'mode':<10}{'delta_private':>14}{'delta_ws':>12}{'after_private':>14}{'elapsed_s':>11}")
    for m in ("baseline", "unified", "legacy", "window"):
        r = results[m]
        print(
            f"{m:<10}{r['delta_private_mb']:>14.1f}{r['delta_ws_mb']:>12.1f}"
            f"{r['after_private_mb']:>14.1f}{r['elapsed_s']:>11.2f}"
        )
    print(
        f"\nunified +{summary['unified_extra_private_mb']}MB vs legacy +{summary['legacy_extra_private_mb']}MB "
        f"→ legacy/unified = {summary['legacy_over_unified_private']}x"
    )
    print(
        f"单窗口 UI 增量 {summary['window_ui_private_mb']}MB（Private）/ {summary['window_ui_ws_mb']}MB（WS）"
        f" → 老架构 32 窗口 UI 估算 +{summary['legacy_32_windows_ui_estimate_private_mb']}MB"
    )
    for m in ("unified", "legacy"):
        print(f"{m} instances: {json.dumps(results[m]['instances'], ensure_ascii=False)}")


if __name__ == "__main__":
    main()
