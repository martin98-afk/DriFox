"""对比两个官方模板从启动命令到开发检查成功的耗时。只运行本机已信任的源码及分发包。"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hana-server", type=Path, required=True, help="本机安装的 Hana Server 分发包目录")
    args = parser.parse_args()
    hana = args.hana_server.resolve(strict=True)
    python = sys.executable
    node = hana / ("node.exe" if os.name == "nt" else "node")
    with tempfile.TemporaryDirectory(prefix="plugin-validation-") as directory:
        temp = Path(directory).resolve()
        home = temp / "home"
        home.mkdir()
        (temp / "hana").mkdir()
        env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "HANA_HOME": str(home / ".hanako"),
            "DRIFOX_DATA_DIR": str(home / ".drifox"),
            "QT_QPA_PLATFORM": "offscreen",
        }

        def run(*command):
            return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, check=True, timeout=60).stdout

        name = "probe-process"
        service = temp / "drifox" / name
        app = temp / "hana" / name
        cli = [python, ROOT / "cli.py", "plugin"]
        run(*cli, "init", service, "--template", "process")
        run(
            python,
            hana / "skills2set/hana-app-creator/scripts/create_hana_app.py",
            "Probe Process",
            "--path",
            app.parent,
            "--icon",
            ROOT / "plugins/plugin-marketplace/icon.svg",
            "--kind",
            "tool",
        )
        commands = {
            "DriFox": [*cli, "test", service, "--strict", "--json"],
            "Hana": [node, hana / "scripts/validate-app.mjs", "--dir", app, "--smoke", "--json"],
        }
        samples = {key: [] for key in commands}
        for i in range(7):
            for key in commands if i % 2 == 0 else reversed(commands):
                started = time.perf_counter()
                output = run(*commands[key])
                elapsed = (time.perf_counter() - started) * 1000
                result = json.loads(output)
                if key == "Hana":
                    ready = result["smoke"]["ok"] and result["smoke"]["backend"]["status"] == "loaded"
                else:
                    process = result["process"]
                    ready = process["ready"] and not process["dormant"] and process["generation"] == 2
                if not result["ok"] or not ready:
                    raise RuntimeError(f"{key} 未完成试载")
                if i:
                    samples[key].append(round(elapsed, 2))
        for key, times in samples.items():
            print(json.dumps({"command": key, "samples_ms": times, "median_ms": statistics.median(times)}))


if __name__ == "__main__":
    main()
