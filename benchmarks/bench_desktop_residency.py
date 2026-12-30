"""离屏启动真实入口，分开测量主进程内存和 Qt 事件循环的连续间隔。

在仓库根执行 python -m benchmarks.bench_desktop_residency --seconds 180。
Windows 记录私有提交量和工作集，其他平台只记录 RSS。进程内不加载测试框架。
"""

import argparse
import os
import runpy
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PREFIX = "[QtInterval]"


def _run_desktop(seconds: int) -> None:
    # 由 tests._desktop_isolation 引导，作用域仅限新进程。首个事件之前启动计时。
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtWidgets import QApplication

    original = QApplication.exec_

    def observed(app):
        assert app.platformName() == "offscreen"
        timer = QTimer(app)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.setInterval(16)
        gaps = []
        start = previous = time.perf_counter()
        windows = iter((5, 20, seconds))
        end = next(windows)

        def sample():
            nonlocal previous, end
            now = time.perf_counter()
            gaps.append((now - previous) * 1000)
            previous = now
            if now - start < end:
                return
            gaps.sort()
            print(
                f"{_PREFIX} end={end}s n={len(gaps)} p99={gaps[int(len(gaps) * 0.99)]:.2f}ms "
                f"max={gaps[-1]:.2f}ms over50ms={sum(g > 50 for g in gaps)}",
                flush=True,
            )
            gaps.clear()
            if end == seconds:
                timer.stop()
            else:
                end = next(windows)

        timer.timeout.connect(sample)
        timer.start()
        return original()

    setattr(QApplication, "exec_", observed)
    sys.argv = [str(_ROOT / "main.py")]
    runpy.run_path(sys.argv[0], run_name="__main__")


def measure(seconds: int) -> None:
    import psutil

    # 从空数据目录启动，不复制本机配置。输出写到匿名临时文件，防止管道塞满阻塞 GUI。
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data, tempfile.TemporaryFile() as logs:
        env = dict(
            os.environ,
            PYTHONPATH=str(_ROOT),
            PYTHONUTF8="1",
            PYTHONUNBUFFERED="1",
            QT_QPA_PLATFORM="offscreen",
            DRIFOX_DATA_DIR=data,
            DRIFOX_STARTUP_PROBE="1",
            DRIFOX_STARTUP_PROBE_EXIT_MS=str((seconds + 1) * 1000),
            DRIFOX_NO_CODEBUDDY_REFRESH="1",
            DRIFOX_SERVO_SWEEP="0",
        )
        cmd = [sys.executable, "-m", "tests._desktop_isolation", str(Path(__file__).resolve()), "--child", str(seconds)]
        start = time.perf_counter()
        with subprocess.Popen(cmd, cwd=data, env=env, stdout=logs, stderr=subprocess.STDOUT) as proc:
            try:
                process = psutil.Process(proc.pid)
                while proc.poll() is None:
                    elapsed = time.perf_counter() - start
                    if elapsed > seconds + 35:
                        raise TimeoutError("离屏启动探针未按时退出")
                    try:
                        info = process.memory_info()
                    except psutil.NoSuchProcess:
                        break
                    private = getattr(info, "private", None)
                    extra = f" private={private / 2**20:.1f}" if private is not None else ""
                    print(f"[MiB] t={elapsed:.2f}s{extra} rss={info.rss / 2**20:.1f}", flush=True)
                    try:
                        proc.wait(timeout=1 if elapsed < 5 else 5)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    proc.kill()
        logs.seek(0)
        lines = [line.decode("utf-8", "replace").strip() for line in logs if line.startswith(_PREFIX.encode())]
        for line in lines:
            print(line)
        if proc.returncode or not any(line.startswith(f"{_PREFIX} end={seconds}s ") for line in lines):
            raise RuntimeError(f"事件循环采样不完整，离屏进程退出码 {proc.returncode}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen" or not os.environ.get("DRIFOX_STARTUP_PROBE"):
            raise RuntimeError("请从探针入口启动隔离进程")
        _run_desktop(int(sys.argv[2]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--seconds", type=int, default=60)
        args = parser.parse_args()
        if args.seconds <= 20:
            parser.error("--seconds 需大于 20，便于区分启动期与空闲期")
        measure(args.seconds)
