"""从 Servo 固定的 GStreamer 运行包提取 macOS 宿主所需文件，不安装到系统。"""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile

MANIFEST = Path(__file__).resolve().parents[1] / "native" / "servo-host" / "macos-runtime.txt"
URL = "https://github.com/servo/servo-build-deps/releases/download/macOS/gstreamer-1.0-1.22.3-universal.pkg"
SHA256 = "fd26efa445a9bb4404f491458535b140b0f546d337fe76f98287c67609012699"


def extract_runtime(package: Path, destination: Path) -> None:
    """清单包含 Servo 动态加载的插件，以及宿主、插件的递归依赖。"""
    with package.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != SHA256:
            raise ValueError("GStreamer 安装包 SHA-256 校验失败")
    required = {f"lib/{name}" for name in MANIFEST.read_text(encoding="utf-8").splitlines() if name}
    with tempfile.TemporaryDirectory() as tmp:
        # macOS 自带的 bsdtar 同时支持外层 xar 和各组件的 cpio。
        subprocess.run(["tar", "-xf", package.resolve(), "-C", tmp, "*/Payload"], check=True)
        for payload in sorted(Path(tmp).glob("*.pkg/Payload")):
            members = subprocess.check_output(["tar", "-tf", payload], text=True).splitlines()
            selected = {name.removeprefix("./"): name for name in members if name.removeprefix("./") in required}
            if not selected:
                continue
            subprocess.run(["tar", "-xf", payload, "-C", tmp, *sorted(selected.values())], check=True)
            required.difference_update(selected)
        if required:
            raise FileNotFoundError(f"GStreamer 运行包缺少 {sorted(required)}")
        destination.mkdir(exist_ok=True, parents=True)
        for source in sorted((Path(tmp) / "lib").rglob("*.dylib")):
            shutil.copy2(source, destination / source.name)
        print(f"已提取 {len(list(destination.glob('*.dylib')))} 个 GStreamer 运行库及插件")


def fetch_runtime(destination: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / "gstreamer.pkg"
        subprocess.run(["curl", "-fLsS", "--retry", "3", "--max-time", "300", "-o", package, URL], check=True)
        extract_runtime(package, destination)
