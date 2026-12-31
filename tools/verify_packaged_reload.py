"""在发行包的临时副本运行离屏桌面、回环模型与并行版本探针。"""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write
from tools.verify_zero_stream import loopback

_SAMPLER = """
import gc
import threading
def _sample_main():
    samples = sys._drifox_samples
    identity = threading.main_thread().ident
    while not sys.is_finalizing():
        time.sleep(0.005)
        frame = sys._current_frames().get(identity)
        stack = []
        while frame and len(stack) < 40:
            code = frame.f_code
            stack.append((code.co_filename.split("/")[-1], code.co_name, frame.f_lineno))
            frame = frame.f_back
        samples.append((time.monotonic(), stack))
sys._drifox_samples = []
sys._drifox_gc = []
def _gc_event(phase, info):
    if info["generation"] == 2:
        sys._drifox_gc.append((time.monotonic(), phase, threading.current_thread().name))
gc.callbacks.append(_gc_event)
threading.Thread(target=_sample_main, daemon=True).start()
"""

_PROBE = """
import os, sys, time, traceback
from pathlib import Path
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication

def register_services(pool):
    root = Path(os.environ["DRIFOX_DATA_DIR"]).parent
    from .eol_guard import write_text_keep_eol as write
    from .verify_zero_stream import drive_stream
    app = QApplication.instance()
    steps = drive_stream(app, root)
    start = time.monotonic()
    early = getattr(app, "_early_ticks", [])
    if early:
        app._early_timer.stop()
        write(root/"early.json", repr(early))
    ticks = []
    ready = []
    def tick():
        ticks.append(time.monotonic())
        if not ready and any(getattr(w, "_first_window_ready", False) for w in app.topLevelWidgets()):
            ready.append(ticks[-1])
    timer = QTimer(app)
    timer.timeout.connect(tick)
    timer.start(10)
    def advance():
        try:
            if time.monotonic() - start > 70:
                raise TimeoutError("packaged desktop")
            delay = next(steps)
            QTimer.singleShot(delay, advance)
            return
        except StopIteration:
            pass
        except BaseException:
            write(root/"failure.txt", traceback.format_exc())
        timer.stop()
        if hasattr(sys, "_drifox_samples"):
            import json
            write(root/"gc.json", json.dumps(sys._drifox_gc))
            write(root/"samples.json", json.dumps(list(sys._drifox_samples)))
        write(root/"ticks", repr(ticks))
        write(root/"ready", repr(ready))
        write(root/"probe_start", str(start))
        app.quit()
    QTimer.singleShot(0, advance)
"""


def _prepare_backend_probe(project, root):
    # 发行包的 main.py 已冻结。在验收副本的独立后台入口中接入版本观测，保持正式包不变。
    entry = root / "plugins/backend_host/services/__init__.py"
    source = entry.read_text(encoding="utf-8")
    marker = "    from drifox_zero.process_pool import ProcessPool"
    if source.count(marker) != 1:
        raise RuntimeError("未找到唯一的后台进程入口，无法安装版本观测")
    shutil.copy2(project / "tools/verify_zero_bridge.py", entry.with_name("_verify_bridge.py"))
    write(entry, source.replace(marker, "    from ._verify_bridge import BridgePool as ProcessPool"))


def verify(bundle, output, *, profile=False, migrate=False, community=None, chunks=40):
    project = Path(__file__).resolve().parents[1]
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="drifox-pack-") as tmp:
        package = Path(tmp).resolve() / bundle.name
        shutil.copytree(bundle, package, symlinks=True)
        if bundle.suffix == ".app":
            root, exe = package / "Contents/Resources", package / "Contents/MacOS/Drifox"
        else:
            root = package / "_internal"
            exe = package / ("Drifox.exe" if os.name == "nt" else "Drifox")
        _prepare_backend_probe(project, root)
        desktop = root / "plugins/qt_frontend/desktop.py"
        source = desktop.read_text(encoding="utf-8")
        if profile:
            source = source.replace("_SM_SEG = time.perf_counter()", _SAMPLER + "\n_SM_SEG = time.perf_counter()", 1)
        marker = "    app = QApplication(sys.argv)"
        assert source.count(marker) == 1
        write(
            desktop,
            source.replace(
                marker,
                marker
                + """
    import time as _probe_clock
    from PyQt5.QtCore import QTimer as _EarlyTimer
    app._early_ticks = [_probe_clock.monotonic()]
    app._early_timer = _EarlyTimer(app)
    app._early_timer.timeout.connect(lambda: app._early_ticks.append(_probe_clock.monotonic()))
    app._early_timer.start(10)
""",
            ),
        )
        (root / "home").mkdir()
        (root / "tools").mkdir(exist_ok=True)
        write(root / "tools/__init__.py", "")
        shutil.copy2(project / "tools/eol_guard.py", root / "tools")
        probe = root / "data/plugins/pack-probe"
        (probe / ".drifox-plugin").mkdir(parents=True)
        (probe / "services").mkdir()
        write(
            probe / ".drifox-plugin/plugin.json",
            json.dumps(
                dict(
                    name="pack-probe",
                    version="1.0.0",
                    api_version=2,
                    components=dict(services=True),
                )
            ),
        )
        write(probe / "services/__init__.py", _PROBE)
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "PATH",
                "SYSTEMROOT",
                "WINDIR",
                "COMSPEC",
                "PATHEXT",
                "LANG",
                "LC_ALL",
                "LC_CTYPE",
                "TMP",
                "TEMP",
                "TMPDIR",
            }
        }
        env.update(
            QT_QPA_PLATFORM="offscreen",
            HOME=str(root / "home"),
            USERPROFILE=str(root / "home"),
            DRIFOX_DATA_DIR=str(root / "data"),
            DRIFOX_NO_CODEBUDDY_REFRESH="1",
            DRIFOX_SERVO_SWEEP="0",
            DRIFOX_STARTUP_PROBE="1",
            PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring",
            NO_PROXY="localhost,127.0.0.1,::1",
        )
        if community:
            names = []
            for name in "game2048 breakout snake tetris memory-match minesweeper solitaire calendar sky-glide context-stats".split():
                path = community / "plugins" / name
                manifest = json.loads((path / ".drifox-plugin/plugin.json").read_bytes())
                if "ui_worker" not in manifest and not manifest.get("ui_process", {}).get("lazy"):
                    raise ValueError(f"{name} 未声明按需进程隔离")
                destination = root / "data/plugins" / name
                for folder in (".drifox-plugin", "ui"):
                    shutil.copytree(path / folder, destination / folder, ignore=shutil.ignore_patterns("__pycache__"))
                names.append(name)
            env["DRIFOX_PROBE_COMMUNITY"] = ",".join(names)
        if migrate:
            env["DRIFOX_PROBE_MIGRATE"] = "1"
        remote = root / "data/plugins/pack-ui"
        (remote / ".drifox-plugin").mkdir(parents=True)
        (remote / "ui").mkdir()
        write(
            remote / ".drifox-plugin/plugin.json",
            json.dumps(
                dict(
                    name="pack-ui",
                    capabilities=["ui.slots"],
                    version="1.0.0",
                    api_version=2,
                    components=dict(ui=True),
                    ui_process={"windows": [{"id": "probe-remote"}]},
                )
            ),
        )
        write(
            remote / "ui/__init__.py",
            """import os
from PyQt5.QtWidgets import QPushButton
class Probe(QPushButton):
    def __init__(self):
        super().__init__('UI')
        self.clicked.connect(lambda: os._exit(38))
def register_ui(registry):
    registry["ui.slots"]("register", slot="window", entry_id="probe-remote", widget_class=Probe)
""",
        )
        write(root / "probe_chunks", str(chunks))
        with loopback(project, root, chunks_count=chunks):
            for helper in ("fake_llm.py", "verify_zero_stream.py", "eol_guard.py"):
                source = (root / "tools" / helper).read_text(encoding="utf-8")
                write(probe / "services" / helper, source.replace("from tools.", "from ."))
            start = time.monotonic()
            try:
                run = subprocess.run(
                    [str(exe)], cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=95
                )
                write(output / "console.log", run.stdout.decode(errors="replace"))
            finally:
                for file in (
                    "failure.txt",
                    "result.json",
                    "ticks",
                    "early.json",
                    "samples.json",
                    "gc.json",
                    "stage-stream-live.png",
                    "stage-stream-finished.png",
                ):
                    if (root / file).exists():
                        shutil.copy2(root / file, output)
                for log in root.rglob("*.log"):
                    shutil.copy2(log, output / log.name)
            if (root / "failure.txt").exists():
                raise RuntimeError((root / "failure.txt").read_text())
            run.check_returncode()
            result = json.loads((root / "result.json").read_bytes())
            ticks = json.loads((root / "ticks").read_bytes())
            registered = float((root / "probe_start").read_text())
            early = json.loads((root / "early.json").read_bytes())
            timeline = early + ticks
            gaps = sorted((b - a) * 1000 for a, b in zip(timeline, timeline[1:]))
            stream_start = float((root / "stream_start").read_text())
            live = [t for t in ticks if t >= stream_start]
            if profile:
                samples = json.loads((root / "samples.json").read_bytes())
                gc_events = json.loads((root / "gc.json").read_bytes())
                stalls = []
                for a, b in zip([start, *timeline], timeline):
                    if b - a >= 0.045:
                        stalls.append(
                            dict(
                                at_ms=round((a - start) * 1000),
                                duration_ms=round((b - a) * 1000, 1),
                                streaming=b >= stream_start,
                                gc=[
                                    (round((t - a) * 1000, 1), phase, name)
                                    for t, phase, name in gc_events
                                    if a <= t < b
                                ],
                                stacks=[stack for t, stack in samples if a <= t < b],
                            )
                        )
                write(output / "stalls.json", json.dumps(stalls, ensure_ascii=False))
            live_gaps = sorted((b - a) * 1000 for a, b in zip(live, live[1:]))
            result.update(
                stream_p99_ms=round(live_gaps[int(len(live_gaps) * 0.99)], 1), stream_max_ms=round(live_gaps[-1], 1)
            )
            result.update(
                first_chat_ready_ms=round((json.loads((root / "ready").read_bytes())[0] - start) * 1000, 1),
                process_to_qapp_ms=round((early[0] - start) * 1000, 1),
                startup_max_ms=round(
                    max((b - a) * 1000 for a, b in zip(timeline, timeline[1:]) if a < stream_start), 1
                ),
                stalls_over_100=sum(gap > 100 for gap in gaps),
                stream_over_100=sum(gap > 100 for gap in live_gaps),
                startup_first_gap_ms=round((ticks[0] - registered) * 1000, 1),
                p99_tick_ms=round(gaps[int(len(gaps) * 0.99)], 1),
                max_tick_ms=round(gaps[-1], 1),
            )
            write(output / "metrics.json", json.dumps(result, indent=2))
            print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--community", type=Path)
    parser.add_argument("--chunks", type=int, default=40)
    args = parser.parse_args()
    if not 1 <= args.chunks <= 2000:
        parser.error("--chunks 需要在 1 到 2000 之间")
    verify(args.bundle, args.artifacts, profile=args.profile, migrate=args.migrate, community=args.community, chunks=args.chunks)
