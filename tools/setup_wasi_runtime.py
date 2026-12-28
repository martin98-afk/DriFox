"""用本地校验过的 CPython WASI 压缩包建立独立运行时，不修改宿主依赖。"""

import argparse
import hashlib
import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path

from tools.eol_guard import write_text_keep_eol

# brettcannon/cpython-wasi-build v3.14.11 / python-3.14.11-wasi_sdk-24.zip
_SHA256 = "b14b2a33a64ab8b48cc21ab0fcc87d6164de8b60edb174d75a031ccea5112a81"


def setup(archive: Path, destination: Path):
    with archive.open("rb") as stream:
        data = stream.read(20 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != _SHA256:
        raise ValueError("CPython WASI 压缩包校验失败")
    # 必须为新目录，不能向现有解释器或用户插件目录写入文件。
    root = destination.expanduser().absolute()
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    subprocess.run(["uv", "venv", "--python", sys.executable, str(root)], check=True)
    python = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(["uv", "pip", "install", "--python", str(python), "wasmtime==51.0.0"], check=True)
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        package.extractall(root / "guest")
    runner = Path(__file__).with_name("wasi_service_runner.py")
    write_text_keep_eol(root / "runner.py", runner.read_text(encoding="utf-8"))
    print(f"DRIFOX_WASI_RUNTIME={root}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    setup(args.archive, args.destination)
