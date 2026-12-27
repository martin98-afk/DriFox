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
        write(root/"ticks", repr(ticks))
        write(root/"ready", repr(ready))
        write(root/"probe_start", str(start))
        app.quit()
    QTimer.singleShot(0, advance)
"""


def verify(bundle, output):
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
        remote = root / "data/plugins/pack-ui"
        (remote / ".drifox-plugin").mkdir(parents=True)
        (remote / "ui").mkdir()
        write(
            remote / ".drifox-plugin/plugin.json",
            json.dumps(
                dict(
                    name="pack-ui",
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
    registry.register_window('pack-ui','probe-remote',Probe)
""",
        )
        with loopback(project, root):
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
            gaps = sorted((b - a) * 1000 for a, b in zip([registered, *ticks], ticks))
            live = [t for t in ticks if t >= float((root / "stream_start").read_text())]
            live_gaps = sorted((b - a) * 1000 for a, b in zip(live, live[1:]))
            result.update(
                stream_p99_ms=round(live_gaps[int(len(live_gaps) * 0.99)], 1), stream_max_ms=round(live_gaps[-1], 1)
            )
            result.update(
                first_chat_ready_ms=round((json.loads((root / "ready").read_bytes())[0] - start) * 1000, 1),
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
    args = parser.parse_args()
    verify(args.bundle, args.artifacts)
