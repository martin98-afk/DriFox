# -*- coding: utf-8 -*-
"""空闲燃烧探针：静置时谁在持续重绘 / 烧 CPU。

问题背景：用户「不操作也卡、越用越卡」的常见根因不是单次操作慢，而是
空闲期仍有定时器按帧驱动重绘 —— 主线程被 paint 占住，任何用户输入都要
排队，表现为「点一下要等一下」。PAINT-PROF 只能给出**类名**总量，无法
回答「哪个实例、由哪段 Python 代码驱动」。

本脚本在隔离实例里搭真实主窗，静置 N 秒，输出三层证据：
1. ``paint_by_class``   —— 类名维度（与 PAINT-PROF 同口径，可交叉验证）
2. ``paint_by_instance``—— 实例维度（类名 + objectName + 父链 3 层），
   直接指认「就是这一个控件在每帧重绘」
3. ``update_callers``   —— ``--trace-update`` 时给 ``QWidget.update`` 打
   Python 层补丁，聚合调用栈指纹，指出驱动重绘的代码位置

同时给出空闲 CPU%（进程级 cpu_times 差值 / 墙钟），判定「静置是否该为 0」。

运行：
    uv run python benchmarks/bench_idle_burn.py --seconds 20
    uv run python benchmarks/bench_idle_burn.py --seconds 20 --live
    uv run python benchmarks/bench_idle_burn.py --seconds 20 --trace-update
    uv run python benchmarks/bench_idle_burn.py --seconds 60 --watch 5

判据（``--seconds`` 窗口内）：
    idle_cpu_pct <= 5.0   静置时进程不该持续吃 CPU
    paint_cps    <= 60.0  **纯空闲**（无 streaming/question/error 动画）不该有
                          按帧空转的重绘
    hb_p95_ms    <= 16.0  主线程心跳 p95 不超过一帧（用户输入不排队）
    hb_max_ms    <= 50.0  心跳最长间隔（长任务阈值）

关于 paint_cps 的双口径：``--stream-index`` / ``--question-index`` 打开时
状态环动画是**预期行为**（15fps 推进相位），此时 paint 事件必然上百次/秒。
判据改为看心跳抖动——实测 211 paint/s 与 7.7 paint/s 的 hb_p95 都是 10.0ms，
说明这些绘制轻到不影响主线程调度。真正该拦的是「没有动画却按帧重绘」。

口径说明：
- CPU 用 ``psutil.Process().cpu_times()`` 差值，是**全进程**（含后台线程）；
  主线程单独占比由 paint 频率与栈采样侧证，不在这里硬拆。
- 必须真窗口才有真实绘制；``--live`` 会短暂弹窗。offscreen 下 Qt 仍会
  产生 paint 事件，但部分特效路径不生效，仅作快速回归。
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import traceback
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from benchmarks.bench_common import save_result, set_result_tag, setup_isolation  # noqa: E402

# 判据阈值
IDLE_CPU_PCT_MAX = 5.0
PAINT_CPS_MAX = 60.0
# 有动画时的 paint 上限：15fps × 每帧约 13 个控件重绘 ≈ 200/s 属预期
PAINT_CPS_MAX_ANIMATED = 400.0
HB_P95_MS_MAX = 16.0
HB_MAX_MS_MAX = 50.0

_CPU_PCT_MAX = IDLE_CPU_PCT_MAX


def _parent_chain(widget, depth: int = 3) -> str:
    """父链签名：类名(对象名) ← 类名(对象名) …，用于区分同类多实例。"""
    parts: list[str] = []
    cur = widget
    for _ in range(depth):
        if cur is None:
            break
        name = type(cur).__name__
        oname = ""
        try:
            oname = cur.objectName() or ""
        except Exception:  # noqa: BLE001 — 已销毁对象
            break
        parts.append(f"{name}#{oname}" if oname else name)
        try:
            cur = cur.parentWidget()
        except Exception:  # noqa: BLE001
            break
    return " ← ".join(parts)


class PaintCounter:
    """按类名 + 实例聚合 Paint 事件。"""

    def __init__(self) -> None:
        from PyQt5.QtCore import QEvent, QObject
        from PyQt5.QtWidgets import QApplication, QWidget

        self._by_class: dict[str, int] = {}
        self._by_instance: dict[str, int] = {}
        self._extra: dict[str, int] = {}
        self._QEvent = QEvent
        self._QWidget = QWidget
        outer = self

        class _Filter(QObject):
            def eventFilter(self, obj, ev):  # noqa: N802 - Qt 命名
                try:
                    if ev.type() == outer._QEvent.Paint and isinstance(obj, outer._QWidget):
                        cls = type(obj).__name__
                        cur = outer._by_class
                        cur[cls] = cur.get(cls, 0) + 1
                        sig = _parent_chain(obj)
                        cur2 = outer._by_instance
                        cur2[sig] = cur2.get(sig, 0) + 1
                    else:
                        et = ev.type()
                        if et in (outer._QEvent.UpdateRequest, outer._QEvent.LayoutRequest):
                            key = "UpdateRequest" if et == outer._QEvent.UpdateRequest else "LayoutRequest"
                            cur3 = outer._extra
                            cur3[key] = cur3.get(key, 0) + 1
                except RuntimeError:
                    pass
                return False

        self._filter = _Filter()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._filter)

    def snapshot(self) -> dict:
        return {
            "by_class": dict(self._by_class),
            "by_instance": dict(self._by_instance),
            "extra": dict(self._extra),
        }

    def reset(self) -> None:
        self._by_class.clear()
        self._by_instance.clear()
        self._extra.clear()


class HeartbeatJitter:
    """主线程 8ms 心跳抖动：回答「空转重绘是否让主线程变钝」。

    PaintCounter 只数事件次数，不回答「用户此刻点一下要等多久」。本监视器
    用 PreciseTimer 定 8ms 心跳，统计实际间隔分布：静置时若 p95 明显超过
    8ms，说明主线程被绘制/动画占住，任何输入都要排队。
    """

    def __init__(self) -> None:
        from PyQt5.QtCore import Qt, QTimer

        self._beat = time.perf_counter()
        self._gaps: list[float] = []
        self._timer = QTimer()
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._beat = time.perf_counter()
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

    def result(self) -> dict:
        gaps = [g for g in self._gaps if g > 0]
        samples = gaps[1:] if len(gaps) > 2 else gaps
        if not samples:
            return {"samples": 0}
        s = sorted(samples)
        def q(v: float) -> float:
            idx = min(len(s) - 1, int(round((len(s) - 1) * v)))
            return round(s[idx], 1)
        return {
            "samples": len(samples),
            "p50_ms": q(0.50),
            "p95_ms": q(0.95),
            "p99_ms": q(0.99),
            "max_ms": round(s[-1], 1),
            "over_16ms": sum(1 for g in samples if g >= 16.0),
        }


class UpdateTracer:
    """给 QWidget.update 打 Python 层补丁，聚合调用栈指纹。

    只统计**从 Python 发起**的 update（C++ 内部触发的重绘不经过这里），
    因此它给出的是「哪段业务代码在驱动重绘」，正是定位元凶需要的口径。
    """

    def __init__(self) -> None:
        from PyQt5.QtWidgets import QWidget

        # 必须取类字典里的原始 descriptor：通过 QWidget.update 访问会触发
        # __get__ 返回「未绑定方法」，赋回去会破坏 sip 的绑定语义（实测
        # 恢复后 self.titleBar.update() 报 unbound method TypeError）。
        self._orig = QWidget.__dict__["update"]
        self._stats: dict[str, int] = {}
        outer = self
        orig_desc = self._orig

        def _patched(self, *args, **kwargs):  # noqa: ANN001
            try:
                st = traceback.extract_stack(limit=9)
                # 去掉本补丁与 Qt 包装帧，保留业务调用点
                frames = [f for f in st[:-1] if "bench_idle_burn" not in f.filename]
                sig = " <- ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(frames[-4:]))
                cur = outer._stats
                cur[sig] = cur.get(sig, 0) + 1
            except Exception:  # noqa: BLE001 — 追踪失败不影响测量
                pass
            # descriptor 必须显式 __get__ 绑定：直接调用 methoddescriptor 会
            # 报 'sip.methoddescriptor' object is not callable
            return orig_desc.__get__(self, type(self))(*args, **kwargs)

        QWidget.update = _patched  # type: ignore[assignment]

    def snapshot(self) -> dict[str, int]:
        return dict(self._stats)

    def stop(self) -> None:
        from PyQt5.QtWidgets import QWidget

        QWidget.update = self._orig  # type: ignore[assignment]


def _cpu_time() -> float:
    import psutil

    t = psutil.Process().cpu_times()
    return float(t.user + t.system)


def _pump(ms: int) -> None:
    from PyQt5.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def _seed(mw, title: str, rounds: int, answer_chars: int) -> str:
    from benchmarks.bench_scene_fluency import _make_messages

    sid = f"idle-{title}"
    mw.history_manager.save_session(
        messages=_make_messages(rounds, answer_chars, title),
        title=title,
        session_id=sid,
        project="空闲探针",
    )
    mw.history_manager.flush()
    return sid


def main() -> int:
    ap = argparse.ArgumentParser(description="空闲燃烧探针")
    ap.add_argument("--seconds", type=float, default=20.0, help="静置测量窗口（秒）")
    ap.add_argument("--warmup", type=float, default=3.0, help="show 后预热（秒），不计入窗口")
    ap.add_argument("--watch", type=float, default=0.0, help="每 N 秒打印一次实时频率（0=关）")
    ap.add_argument("--live", action="store_true", help="真窗口（默认 offscreen）")
    ap.add_argument("--trace-update", action="store_true", help="追踪 QWidget.update 调用栈")
    ap.add_argument("--sessions", type=int, default=3, help="种子会话数（每个 6 轮）")
    ap.add_argument("--stream-index", type=int, default=-1,
                    help="把该下标的 tab 置为 streaming（复现动画空转），-1=关")
    ap.add_argument("--question-index", type=int, default=-1,
                    help="把该下标的 tab 置为 question，-1=关")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("idle_burn")
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    if not args.live:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    # 关掉 PAINT-PROF 自身：本脚本自带计数器，避免两套 eventFilter 互相干扰
    os.environ["DRIFOX_PAINT_PROFILE"] = "0"

    from plugins.qt_frontend.utils.render_env import apply_render_env, default_config_path

    render_settings = apply_render_env(default_config_path())
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication, QWidget

    if render_settings.get("use_open_gles", True):
        QApplication.setAttribute(Qt.AA_UseOpenGLES)
    if render_settings.get("share_gl_contexts", True):
        QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication.instance() or QApplication(["idle-burn"])

    from plugins.qt_frontend.qt import Theme, setFontFamilies, setTheme

    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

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
            return "idle_probe"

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
    win = OpenAIChatToolWindow(page)
    _mark("chat_window_ctor")
    if args.live:
        win.resize(1000, 700)
    tm.add_window(win)
    _mark("add_window")

    session_ids = []
    for i in range(max(1, args.sessions)):
        session_ids.append(_seed(win, f"会话{i + 1}", 6, 800))
    _mark("seed")

    if args.stream_index >= 0:
        tm._tab_panel.update_tab_streaming(args.stream_index, True, False)
    if args.question_index >= 0:
        tm._tab_panel.update_tab_question(args.question_index, True)

    counter = PaintCounter()
    heartbeat = HeartbeatJitter()
    tracer = UpdateTracer() if args.trace_update else None
    _mark("probe_install")

    tm.show()
    win.show()
    _pump(int(args.warmup * 1000))
    # 预热期统计清空：show 首帧、布局收敛不算空闲燃烧
    counter.reset()
    heartbeat.start()
    heartbeat.reset()
    if tracer is not None:
        tracer._stats.clear()

    threads_before = sorted(t.name for t in threading.enumerate())
    cpu0 = _cpu_time()
    w0 = time.perf_counter()
    samples: list[dict] = []
    next_watch = w0 + args.watch if args.watch > 0 else 0.0
    last_cpu = cpu0
    last_w = w0
    while True:
        now = time.perf_counter()
        if now - w0 >= args.seconds:
            break
        _pump(50)
        if next_watch and time.perf_counter() >= next_watch:
            _pump(0)
            cur_cpu = _cpu_time()
            cur_w = time.perf_counter()
            snap = counter.snapshot()
            total = sum(snap["by_class"].values())
            samples.append(
                {
                    "t_s": round(cur_w - w0, 1),
                    "cpu_pct": round((cur_cpu - last_cpu) / max(1e-6, cur_w - last_w) * 100, 1),
                    "paint_cps": round(total / max(1e-6, cur_w - last_w), 1),
                }
            )
            print(
                f"[watch] t={samples[-1]['t_s']:>5.1f}s cpu={samples[-1]['cpu_pct']:>5.1f}% "
                f"paint={samples[-1]['paint_cps']:>7.1f}/s",
                flush=True,
            )
            last_cpu, last_w = cur_cpu, cur_w
            next_watch += args.watch

    wall = time.perf_counter() - w0
    heartbeat.stop()
    hb = heartbeat.result()
    cpu1 = _cpu_time()
    snap = counter.snapshot()
    total_paint = sum(snap["by_class"].values())
    cpu_pct = round((cpu1 - cpu0) / max(1e-6, wall) * 100, 1)
    paint_cps = round(total_paint / max(1e-6, wall), 1)

    # 后台线程快照：区分「主线程重绘」与「后台轮询」
    threads_after = sorted(t.name for t in threading.enumerate())
    new_threads = [n for n in threads_after if n not in threads_before]

    print(f"\n=== idle ===  wall={wall:.1f}s cpu={cpu_pct:.1f}% paint={total_paint} ({paint_cps:.1f}/s)", flush=True)
    top_class = sorted(snap["by_class"].items(), key=lambda kv: -kv[1])[:12]
    print("--- by class ---", flush=True)
    for name, cnt in top_class:
        print(f"  {name:<38s}{cnt:>8d}{cnt / wall:>9.1f}/s", flush=True)
    top_inst = sorted(snap["by_instance"].items(), key=lambda kv: -kv[1])[:12]
    print("--- by instance ---", flush=True)
    for sig, cnt in top_inst:
        print(f"  {cnt / wall:>8.1f}/s  {sig}", flush=True)
    extra = snap.get("extra") or {}
    if extra:
        print("--- event counts ---", flush=True)
        for k, v in sorted(extra.items(), key=lambda kv: -kv[1]):
            print(f"  {k:<38s}{v:>8d}{v / wall:>9.1f}/s", flush=True)
    callers = tracer.snapshot() if tracer is not None else {}
    if callers:
        print("--- update callers (python) ---", flush=True)
        for sig, cnt in sorted(callers.items(), key=lambda kv: -kv[1])[:10]:
            print(f"  x{cnt:<6d}{cnt / wall:>8.1f}/s  {sig}", flush=True)
    if hb.get("samples"):
        print(
            f"--- 主线程心跳（8ms 定时）--- p50={hb['p50_ms']}ms p95={hb['p95_ms']}ms "
            f"p99={hb['p99_ms']}ms max={hb['max_ms']}ms 超 16ms={hb['over_16ms']} 次",
            flush=True,
        )
    if new_threads:
        print(f"--- threads appeared: {new_threads}", flush=True)

    animated = args.stream_index >= 0 or args.question_index >= 0
    paint_limit = PAINT_CPS_MAX_ANIMATED if animated else PAINT_CPS_MAX
    verdict = {
        "cpu_ok": cpu_pct <= IDLE_CPU_PCT_MAX,
        "paint_ok": paint_cps <= paint_limit,
        "hb_p95_ok": (hb.get("p95_ms", 0.0) or 0.0) <= HB_P95_MS_MAX,
        "hb_max_ok": (hb.get("max_ms", 0.0) or 0.0) <= HB_MAX_MS_MAX,
    }
    verdict["pass"] = all(verdict.values())
    print(
        f"\n[verdict] {'PASS' if verdict['pass'] else 'FAIL'} "
        f"(cpu {cpu_pct:.1f}% <= {IDLE_CPU_PCT_MAX}% ? {verdict['cpu_ok']}; "
        f"paint {paint_cps:.1f}/s <= {paint_limit}/s{'（动画场景）' if animated else ''} ? {verdict['paint_ok']}; "
        f"hb_p95 {hb.get('p95_ms', '-')}ms <= {HB_P95_MS_MAX}ms ? {verdict['hb_p95_ok']}; "
        f"hb_max {hb.get('max_ms', '-')}ms <= {HB_MAX_MS_MAX}ms ? {verdict['hb_max_ok']})",
        flush=True,
    )

    if tracer is not None:
        tracer.stop()
    set_result_tag(args.tag)
    save_result(
        "idle_burn",
        {
            "metric": "idle_burn",
            "boot_stages_ms": stage,
            "settings": {
                "seconds": args.seconds,
                "warmup": args.warmup,
                "live": args.live,
                "trace_update": args.trace_update,
                "sessions": args.sessions,
            },
            "wall_s": round(wall, 2),
            "idle_cpu_pct": cpu_pct,
            "paint_total": total_paint,
            "paint_cps": paint_cps,
            "paint_by_class": dict(top_class),
            "paint_by_instance": dict(top_inst),
            "event_counts": extra,
            "update_callers": dict(sorted(callers.items(), key=lambda kv: -kv[1])[:20]),
            "watch_samples": samples,
            "heartbeat": hb,
            "new_threads": new_threads,
            "thresholds": {
                "idle_cpu_pct": IDLE_CPU_PCT_MAX,
                "paint_cps": paint_limit,
                "animated": animated,
                "hb_p95_ms": HB_P95_MS_MAX,
                "hb_max_ms": HB_MAX_MS_MAX,
            },
            "verdict": verdict,
        },
    )

    try:
        win.close()
        tm.close()
    except Exception:  # noqa: BLE001
        pass
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
