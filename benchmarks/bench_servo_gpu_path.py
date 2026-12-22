# -*- coding: utf-8 -*-
"""Servo GPU 共生渲染（共享纹理）与像素帧管线的性能对比探针。

每个配置在独立子进程中运行（Qt 的 GL 后端与 ANGLE 平台无法运行时切换）：

    prod_sw_pixel    当前生产配置：QT_OPENGL=software（software_gl 档）→ 像素帧
    hw_angle_shared  硬件 ANGLE(D3D11) + 共享纹理 auto → GPU 共生渲染（若协商成功）
    hw_angle_pixel   硬件 ANGLE(D3D11) + DRIFOX_SERVO_SHARED_TEXTURE=0 → 像素帧对照

用法（仓库根目录）：
    .venv/Scripts/python.exe benchmarks/bench_servo_gpu_path.py
    .venv/Scripts/python.exe benchmarks/bench_servo_gpu_path.py --config hw_angle_shared --seconds 10
    .venv/Scripts/python.exe benchmarks/bench_servo_gpu_path.py --_worker hw_angle_shared  # 内部工作进程

测量项：
    steady   连续动画 N 秒：帧率、宿主/Qt 分阶段帧链指标（DRIFOX_SERVO_FRAME_METRICS=1）
    latency  动画停稳后 滚动 / 可见内容变化 → 首帧到达 的单帧延迟（p50/p95/max）
    evidence 宿主 ready 事件、_surface_capable、debug_stats 判定实际生效管线
    cpu/rss  宿主与探针进程的 CPU 时间、宿主峰值 RSS
"""

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

CONFIGS = {
    "prod_sw_pixel": {
        "desc": "当前生产：QT_OPENGL=software（software_gl 档）",
        "QT_OPENGL": "software",
        "AA_UseOpenGLES": False,
        "shared": None,
    },
    "hw_angle_shared": {
        "desc": "硬件 ANGLE(D3D11) + 共享纹理 auto",
        "QT_OPENGL": "angle",
        "QT_ANGLE_PLATFORM": "d3d11",
        "AA_UseOpenGLES": True,
        "shared": None,
    },
    "hw_angle_pixel": {
        "desc": "硬件 ANGLE(D3D11) + 共享纹理关（对照）",
        "QT_OPENGL": "angle",
        "QT_ANGLE_PLATFORM": "d3d11",
        "AA_UseOpenGLES": True,
        "shared": "0",
    },
}

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><style>
html,body{margin:0;padding:0;background:#20242c}
#box{position:absolute;left:0;top:0;width:320px;height:200px;background:#16704a}
.spacer{height:6000px;background:linear-gradient(#262b35,#3a4150)}
</style></head><body>
<div id="box"></div>
<div class="spacer"></div>
<script>
var n=0, box=document.getElementById('box');
function tick(){
  if(window.__bench_stop) return;
  n++;
  box.style.transform='translate('+(n*13%420)+'px,'+(n*7%260)+'px)';
  box.style.background='hsl('+((n*17)%360)+',62%,44%)';
  requestAnimationFrame(tick);
}
requestAnimationFrame(tick);
</script></body></html>
"""


def _pct(values, q):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def latency_stats(values):
    ok = [v for v in values if v is not None]
    result = {"samples": len(ok), "timeouts": len(values) - len(ok)}
    if ok:
        result.update(
            p50_ms=round(statistics.median(ok), 2),
            p95_ms=round(_pct(ok, 0.95), 2),
            max_ms=round(max(ok), 2),
        )
    return result


def aggregate_metrics(summaries):
    """frame_metrics 摘要按批（≥120 帧）发出：取各批 avg 的中位、p95/max 的最差值。"""
    stages = {}
    for summary in summaries:
        for key, value in summary.items():
            if isinstance(value, dict) and "avg_us" in value:
                stages.setdefault(key, []).append(value)
    out = {}
    for key, values in stages.items():
        out[key] = {
            "reports": len(values),
            "frames": sum(int(v.get("count", 0)) for v in values),
            "avg_typical_us": round(statistics.median(v["avg_us"] for v in values), 2),
            "p95_worst_us": round(max(v["p95_us"] for v in values), 2),
            "max_us": round(max(v["max_us"] for v in values), 2),
        }
    return out


def run_worker(name, seconds, rounds):
    import psutil
    from PyQt5.QtCore import QT_VERSION_STR, QCoreApplication, QEventLoop, QTimer, Qt
    from PyQt5.QtGui import QOpenGLContext
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

    sys.path.insert(0, str(PROJECT_ROOT))
    spec = CONFIGS[name]
    result = {"config": name, "desc": spec["desc"]}
    result["env"] = {
        "QT_OPENGL": os.environ.get("QT_OPENGL", ""),
        "QT_ANGLE_PLATFORM": os.environ.get("QT_ANGLE_PLATFORM", ""),
        "QT_QPA_PLATFORM": os.environ.get("QT_QPA_PLATFORM", ""),
        "DRIFOX_SERVO_SHARED_TEXTURE": os.environ.get("DRIFOX_SERVO_SHARED_TEXTURE", ""),
        "DRIFOX_SERVO_GRAPHICS": os.environ.get("DRIFOX_SERVO_GRAPHICS", ""),
    }

    if spec.get("AA_UseOpenGLES"):
        QApplication.setAttribute(Qt.AA_UseOpenGLES)
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication([])
    result["platform"] = app.platformName()
    result["qt"] = QT_VERSION_STR

    gl = {"angle_env": result["env"]["QT_OPENGL"] == "angle"}
    keep_alive = None
    if gl["angle_env"]:
        keep_alive = QOpenGLContext()
        gl["bare_create"] = bool(keep_alive.create())
        gl["global_share_after_bare"] = QOpenGLContext.globalShareContext() is not None
    result["gl"] = gl

    from app.widgets.servo_view import ServoView, servo_host_path

    host = servo_host_path()
    if host is None:
        raise RuntimeError("未找到 Servo 宿主（native/bin/drifox-servo-host.exe）")
    result["host_binary"] = str(host)

    window = QWidget()
    window.setAttribute(Qt.WA_ShowWithoutActivating)
    window.setWindowTitle(f"bench_servo_gpu_path {name}")
    layout = QVBoxLayout(window)
    layout.setContentsMargins(0, 0, 0, 0)
    view = ServoView()
    layout.addWidget(view)
    window.resize(720, 520)
    window.show()
    if not QTest.qWaitForWindowExposed(window, 8000):
        raise RuntimeError("探针窗口未呈现")

    frames = [0]
    view.framePresented.connect(lambda: frames.__setitem__(0, frames[0] + 1))
    metrics = []
    view.diagnosticMessage.connect(
        lambda level, text: metrics.append(json.loads(text)) if level == "frame_metrics" else None
    )
    ready = {}
    original_dispatch = view._dispatch

    def spy(event):
        if event.get("event") == "ready" and not ready:
            ready.update(event)
        return original_dispatch(event)

    view._dispatch = spy

    view.setHtml(PAGE)
    loaded = [False]
    view.loadFinished.connect(lambda ok: loaded.__setitem__(0, bool(ok)))
    loop = QEventLoop()
    QTimer.singleShot(30000, loop.quit)
    view.loadFinished.connect(loop.quit)
    loop.exec_()
    if not loaded[0]:
        raise RuntimeError("页面加载未在 30 秒内完成")
    QTest.qWait(1500)

    result["dpr"] = view.devicePixelRatioF()
    result["negotiation"] = {
        "ready": ready,
        "surface_capable": bool(view._surface_capable),
        "receiver": view._surface_receiver is not None,
        "surface_widget": view._surface_widget is not None,
        "qimage": not view._image.isNull(),
    }

    proc_main = psutil.Process()
    proc_host = psutil.Process(int(view._process.processId()))

    def cpu_seconds(process):
        times = process.cpu_times()
        return times.user + times.system

    rss_samples = []
    sampler = QTimer()
    sampler.timeout.connect(lambda: rss_samples.append(proc_host.memory_info().rss))
    sampler.start(250)

    frames[0] = 0
    metrics.clear()
    cpu_main_0, cpu_host_0 = cpu_seconds(proc_main), cpu_seconds(proc_host)
    rss_start = proc_host.memory_info().rss
    started = time.perf_counter()
    loop = QEventLoop()
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec_()
    elapsed = time.perf_counter() - started
    sampler.stop()

    result["steady"] = {
        "seconds": round(elapsed, 2),
        "frames": frames[0],
        "fps": round(frames[0] / elapsed, 1) if elapsed > 0 else 0,
        "host_cpu_pct_one_core": round(100 * (cpu_seconds(proc_host) - cpu_host_0) / elapsed, 1),
        "main_cpu_pct_one_core": round(100 * (cpu_seconds(proc_main) - cpu_main_0) / elapsed, 1),
        "host_rss_start_mb": round(rss_start / 2**20, 1),
        "host_rss_max_mb": round(max(rss_samples) / 2**20, 1) if rss_samples else None,
        "metrics": aggregate_metrics(metrics),
    }

    view.runJavaScript("window.__bench_stop=true")

    def wait_quiet(stable_s=0.5):
        last, since = frames[0], time.perf_counter()
        while time.perf_counter() - since < stable_s:
            QTest.qWait(50)
            if frames[0] != last:
                last, since = frames[0], time.perf_counter()

    wait_quiet()
    latency = {"scroll": [], "repaint": []}
    for i in range(rounds):
        wait_quiet()
        frames[0] = 0
        if i % 2 == 0:
            key = "scroll"
            script = "window.scrollBy(0, 600)"
        else:
            key = "repaint"
            script = (
                "var s=document.querySelector('.spacer');var n=(+(s.dataset.n||0))+1;"
                "s.dataset.n=n;s.style.background=n%2?'#335db5':'#851a65';1"
            )
        started = time.perf_counter()
        view.runJavaScript(script)
        deadline = started + 3.0
        while frames[0] == 0 and time.perf_counter() < deadline:
            QTest.qWait(1)
        latency[key].append(round((time.perf_counter() - started) * 1000, 2) if frames[0] else None)
    result["latency"] = {key: latency_stats(values) for key, values in latency.items()}

    stats = {}

    def on_stats(value):
        if isinstance(value, dict):
            stats.update(value)

    view.requestDebugStats(on_stats)
    loop = QEventLoop()
    QTimer.singleShot(5000, loop.quit)
    loop.exec_()
    result["debug_stats"] = stats

    view.shutdownRenderer()
    view._process.waitForFinished(5000)
    window.close()
    return result


def child_env(name, data_dir):
    spec = CONFIGS[name]
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    env.pop("DRIFOX_SERVO_GRAPHICS", None)
    env.pop("DRIFOX_SERVO_SHARED_TEXTURE", None)
    env.pop("QT_ANGLE_PLATFORM", None)
    env["QT_OPENGL"] = spec["QT_OPENGL"]
    if spec.get("QT_ANGLE_PLATFORM"):
        env["QT_ANGLE_PLATFORM"] = spec["QT_ANGLE_PLATFORM"]
    if spec.get("QT_ANGLE_PLATFORM"):
        env["QT_ANGLE_PLATFORM"] = spec["QT_ANGLE_PLATFORM"]
    if spec["QT_OPENGL"] == "angle":
        env["DRIFOX_SERVO_GRAPHICS"] = "accelerated"
        env["DRIFOX_SERVO_SHARED_TEXTURE"] = spec["shared"]
    env["DRIFOX_SERVO_FRAME_METRICS"] = "1"
    env["DRIFOX_DATA_DIR"] = data_dir
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_config_subprocess(name, seconds, rounds, data_dir):
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--_worker",
        name,
        "--seconds",
        str(seconds),
        "--rounds",
        str(rounds),
    ]
    proc = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=child_env(name, data_dir),
        cwd=str(PROJECT_ROOT),
        timeout=300,
    )
    stdout = proc.stdout.strip()
    if stdout:
        try:
            return json.loads(stdout.splitlines()[-1])
        except ValueError:
            pass
    return {
        "config": name,
        "error": f"退出码 {proc.returncode}",
        "stderr_tail": (proc.stderr or "")[-2000:],
    }


def format_table(results):
    lines = []
    header = f"{'配置':<16} {'管线':<8} {'fps':>6} {'滚动p50/p95':>16} {'重绘p50/p95':>16} {'宿主CPU%':>8} {'探针CPU%':>8} {'宿主RSS峰':>9}"
    lines.append(header)
    lines.append("-" * len(header))
    for name in CONFIGS:
        entry = results.get(name) or {}
        if "error" in entry:
            lines.append(f"{name:<16} ERROR {str(entry.get('error'))[:60]}")
            continue
        steady = entry["steady"]
        latency = entry["latency"]
        pipeline = "surface" if entry["negotiation"]["surface_widget"] else "pixel"

        def fmt(stats):
            if not stats.get("samples"):
                return "全部超时"
            return f"{stats['p50_ms']:.1f}/{stats['p95_ms']:.1f}ms"

        lines.append(
            f"{name:<16} {pipeline:<8} {steady['fps']:>6.1f} "
            f"{fmt(latency['scroll']):>16} {fmt(latency['repaint']):>16} "
            f"{steady['host_cpu_pct_one_core']:>8.1f} {steady['main_cpu_pct_one_core']:>8.1f} "
            f"{str(steady['host_rss_max_mb']) + 'MB':>9}"
        )
    return "\n".join(lines)


def orchestrate(seconds, rounds, tag):
    import platform

    import psutil

    results = {}
    for name in CONFIGS:
        with tempfile.TemporaryDirectory(prefix=f"drifox-bench-{name}-") as data_dir:
            results[name] = run_config_subprocess(name, seconds, rounds, data_dir)
        print(f"[bench] {name} 完成", file=sys.stderr, flush=True)
        time.sleep(2)

    machine = {
        "python": platform.python_version(),
        "cpu_count": psutil.cpu_count(logical=True),
        "ram_total_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "ram_available_gb": round(psutil.virtual_memory().available / 2**30, 1),
        "timestamp": datetime.now().isoformat(timespec="seconds"),
    }
    print(format_table(results))
    print()
    for name in CONFIGS:
        entry = results.get(name) or {}
        if "error" in entry:
            print(f"== {name}: ERROR {entry['error']}")
            if entry.get("stderr_tail"):
                print(entry["stderr_tail"][-800:])
            continue
        negotiation = entry["negotiation"]
        print(f"== {name}（{entry['desc']}）")
        print(f"   协商: ready.shared_texture={negotiation['ready'].get('shared_texture')} "
              f"surface_capable={negotiation['surface_capable']} receiver={negotiation['receiver']} "
              f"surface_widget={negotiation['surface_widget']}")
        if negotiation["ready"]:
            extra = {k: v for k, v in negotiation["ready"].items() if k != "event"}
            print(f"   ready 事件其余字段: {json.dumps(extra, ensure_ascii=False)[:300]}")
        print(f"   GL: {json.dumps(entry['gl'], ensure_ascii=False)}")
        views = (entry.get("debug_stats") or {}).get("views") or []
        if views:
            print(f"   debug_stats: {json.dumps(views, ensure_ascii=False)[:300]}")
        print(f"   稳态: {json.dumps({k: v for k, v in entry['steady'].items() if k != 'metrics'}, ensure_ascii=False)}")
        for stage, values in sorted(entry["steady"]["metrics"].items()):
            print(f"   指标 {stage}: {json.dumps(values, ensure_ascii=False)}")
        print(f"   延迟: {json.dumps(entry['latency'], ensure_ascii=False)}")
        print()

    tag = tag or datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = PROJECT_ROOT / "benchmarks" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"servo_gpu_path_{tag}.json"
    out_path.write_text(
        json.dumps({"machine": machine, "configs": CONFIGS, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"结果已写入 {out_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", choices=sorted(CONFIGS))
    parser.add_argument("--_worker", choices=sorted(CONFIGS), help=argparse.SUPPRESS)
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--tag", default="")
    args = parser.parse_args()
    if args._worker:
        try:
            result = run_worker(args._worker, args.seconds, args.rounds)
        except Exception as exc:
            import traceback

            result = {
                "config": args._worker,
                "error": str(exc),
                "trace_tail": traceback.format_exc()[-3000:],
            }
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.config:
        with tempfile.TemporaryDirectory(prefix=f"drifox-bench-{args.config}-") as data_dir:
            result = run_config_subprocess(args.config, args.seconds, args.rounds, data_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    orchestrate(args.seconds, args.rounds, args.tag)


if __name__ == "__main__":
    main()