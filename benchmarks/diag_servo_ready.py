# -*- coding: utf-8 -*-
"""快速诊断：dump Servo 宿主 ready 事件原文、宿主 stderr、共享纹理协商埋点。

用法（仓库根目录）：
    .venv/Scripts/python.exe benchmarks/diag_servo_ready.py [--config hw_angle_shared]
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from benchmarks.bench_servo_gpu_path import CONFIGS, child_env  # noqa: E402


def log(msg):
    print(f"[diag] {msg}", file=sys.stderr, flush=True)


_EXPERIMENT_DONE = {"done": False}


def patch_windows_experiments(receiver, c):
    """首帧时用真实 DXGI 句柄试多组 pbuffer 属性，定位 eglCreatePbufferFromClientBuffer 失败原因。"""
    orig = receiver._receive_windows

    def experimental(width, height, event):
        handle = int(event.get("handle", 0))
        if handle and not _EXPERIMENT_DONE["done"]:
            _EXPERIMENT_DONE["done"] = True
            egl = receiver._egl
            display = receiver._display
            config = receiver._config
            egl.eglCreatePbufferFromClientBuffer.restype = c.c_void_p
            egl.eglCreatePbufferFromClientBuffer.argtypes = [
                c.c_void_p, c.c_uint, c.c_void_p, c.c_void_p, c.POINTER(c.c_int),
            ]
            egl.eglGetError.restype = c.c_uint
            egl.eglDestroySurface.argtypes = [c.c_void_p, c.c_void_p]
            egl.eglDestroySurface.restype = c.c_uint
            log(f"  raw event keys={sorted(event.keys())} handle=0x{handle:X} ({handle})")
            attrs = (c.c_int * 9)(0x3057, width, 0x3056, height, 0x3080, 0x305E, 0x3081, 0x305F, 0x3038)
            for buftype in (0x33A0, 0x33A1, 0x33A2, 0x33A3, 0x33A8, 0x3400, 0x3500, 0x30001):
                egl.eglGetError()
                surf = egl.eglCreatePbufferFromClientBuffer(
                    display, buftype, c.c_void_p(handle), config, attrs,
                )
                err = egl.eglGetError()
                log(f"  buftype=0x{buftype:X}: surf={surf} err=0x{err:04X}")
                if surf:
                    egl.eglDestroySurface(display, surf)
        return orig(width, height, event)

    receiver._receive_windows = experimental


def worker(name):
    import ctypes as c
    from PyQt5.QtCore import QCoreApplication, QEventLoop, QTimer, Qt
    from PyQt5.QtGui import QOpenGLContext
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

    log("worker start")

    spec = CONFIGS[name]
    out = {"config": name, "env": {
        "QT_OPENGL": os.environ.get("QT_OPENGL", ""),
        "QT_ANGLE_PLATFORM": os.environ.get("QT_ANGLE_PLATFORM", ""),
        "DRIFOX_SERVO_GRAPHICS": os.environ.get("DRIFOX_SERVO_GRAPHICS", ""),
        "DRIFOX_SERVO_SHARED_TEXTURE": os.environ.get("DRIFOX_SERVO_SHARED_TEXTURE", ""),
    }}

    if spec.get("AA_UseOpenGLES"):
        QApplication.setAttribute(Qt.AA_UseOpenGLES)
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication([])
    out["platform"] = app.platformName()

    keep_alive = None
    if out["env"]["QT_OPENGL"] == "angle":
        keep_alive = QOpenGLContext()
        out["gl_bare_create"] = bool(keep_alive.create())

    from plugins.qt_frontend.widgets import servo_view as sv

    # 埋点 1：_allow_shared_surfaces 每次调用的输入与结果
    allow_trace = []
    orig_allow = sv._allow_shared_surfaces

    def traced_allow():
        value = orig_allow()
        allow_trace.append({
            "value": value,
            "graphics": os.environ.get("DRIFOX_SERVO_GRAPHICS", ""),
            "shared_texture_env": os.environ.get("DRIFOX_SERVO_SHARED_TEXTURE", ""),
            "qt_opengl": os.environ.get("QT_OPENGL", ""),
            "platform": QCoreApplication.instance().platformName() if QCoreApplication.instance() else "?",
            "soft_gl_attr": bool(QApplication.testAttribute(Qt.AA_UseSoftwareOpenGL)),
        })
        return value

    sv._allow_shared_surfaces = traced_allow
    log("allow trace patched")

    # 埋点 2：SurfaceReceiver 构造结果
    receiver_trace = []
    try:
        from plugins.qt_frontend.widgets import servo_iosurface
        orig_init = servo_iosurface.SurfaceReceiver.__init__

        def traced_init(self, *a, **k):
            try:
                log("SurfaceReceiver.__init__ start")
                orig_init(self, *a, **k)
                receiver_trace.append("ok")
                log("SurfaceReceiver.__init__ ok")
                if getattr(self, "_kind", "") == "win32":
                    patch_windows_experiments(self, c)
            except Exception as exc:
                receiver_trace.append(f"{type(exc).__name__}: {exc}")
                log(f"SurfaceReceiver.__init__ failed: {exc}")
                raise

        servo_iosurface.SurfaceReceiver.__init__ = traced_init
    except ImportError:
        receiver_trace.append("import failed")

    # 埋点 3：loguru WARNING 捕获
    warnings = []
    try:
        from loguru import logger
        logger.add(lambda m: warnings.append(str(m)), level="WARNING")
    except Exception:
        pass

    host = sv.servo_host_path()
    out["host_binary"] = str(host) if host else None

    window = QWidget()
    window.setAttribute(Qt.WA_ShowWithoutActivating)
    layout = QVBoxLayout(window)
    layout.setContentsMargins(0, 0, 0, 0)
    view = sv.ServoView()
    layout.addWidget(view)
    window.resize(720, 520)
    window.show()
    QTest.qWaitForWindowExposed(window, 8000)

    ready = {}
    orig_dispatch = view._dispatch

    def spy(event):
        if event.get("event") == "ready" and not ready:
            ready.update(event)
        return orig_dispatch(event)

    view._dispatch = spy
    log("dispatch spy installed")

    # 进度钩子：surface 帧接收与呈现
    orig_receive_surface = view._receive_surface

    def traced_receive_surface(event):
        log(f"surface frame: {event.get('width')}x{event.get('height')}")
        return orig_receive_surface(event)

    view._receive_surface = traced_receive_surface
    orig_present = view._present_frame

    def traced_present(*a, **k):
        if k.get("surface") is not None:
            log("present_frame with surface")
        return orig_present(*a, **k)

    view._present_frame = traced_present

    loaded = [False]
    view.loadFinished.connect(lambda ok: loaded.__setitem__(0, bool(ok)))
    view.setHtml("<!doctype html><title>diag</title><body style='background:#123'>diag</body>")
    log("setHtml done, waiting loadFinished")
    loop = QEventLoop()
    QTimer.singleShot(20000, loop.quit)
    view.loadFinished.connect(loop.quit)
    loop.exec_()
    log(f"loadFinished loop done, loaded={loaded[0]}")

    QTest.qWait(1000)
    log("warmup done")

    out["ready_event"] = ready
    out["loaded"] = loaded[0]
    out["surface_capable"] = bool(view._surface_capable)
    out["receiver"] = view._surface_receiver is not None
    out["surface_widget"] = view._surface_widget is not None
    out["allow_trace"] = allow_trace
    out["receiver_trace"] = receiver_trace
    out["loguru_warnings"] = warnings[-10:]

    # 宿主 stderr 全量
    proc = view._process
    stderr_bytes = proc.readAllStandardError()
    out["host_stderr"] = bytes(stderr_bytes).decode(errors="replace")[-4000:] if stderr_bytes else ""

    view.shutdownRenderer()
    log("shutdownRenderer done")
    view._process.waitForFinished(5000)
    window.close()
    log("worker done")
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="hw_angle_shared", choices=sorted(CONFIGS))
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="drifox-diag-") as data_dir:
        env = child_env(args.config, data_dir)
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--_worker", args.config],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=60,
        )
    if proc.returncode != 0:
        print("WORKER FAILED", proc.returncode)
        print(proc.stderr[-3000:])
        return
    if proc.stderr:
        print("--- worker stderr ---", file=sys.stderr)
        print(proc.stderr[-4000:], file=sys.stderr)
    result = json.loads(proc.stdout)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    # 子进程模式：直接跑 worker
    if len(sys.argv) > 2 and sys.argv[1] == "--_worker":
        print(json.dumps(worker(sys.argv[2]), ensure_ascii=False))
    else:
        main()