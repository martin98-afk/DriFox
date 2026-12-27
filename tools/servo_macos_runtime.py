"""从 Servo 固定的 GStreamer 运行包提取 macOS 宿主所需文件，不安装到系统。"""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile

MANIFEST = Path(__file__).resolve().parents[1] / "plugins/qt_frontend/resources/servo/macos-runtime.txt"
URL = "https://github.com/servo/servo-build-deps/releases/download/macOS/gstreamer-1.0-1.22.3-universal.pkg"
SHA256 = "fd26efa445a9bb4404f491458535b140b0f546d337fe76f98287c67609012699"


def extract_runtime(package: Path, destination: Path) -> None:
    """清单包含 Servo 动态加载的插件，以及宿主、插件的递归依赖。"""
    with package.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != SHA256:
            raise ValueError("GStreamer 安装包 SHA-256 校验失败")
    required = {name for name in MANIFEST.read_text(encoding="utf-8").splitlines() if name}
    with tempfile.TemporaryDirectory() as tmp:
        # pkgutil 要求目标目录尚不存在。只展开文件，不执行安装包内的脚本。
        expanded = Path(tmp) / "expanded"
        subprocess.run(["/usr/sbin/pkgutil", "--expand-full", package.resolve(), expanded], check=True)
        copy_libraries(expanded, destination, required)


def copy_libraries(expanded: Path, destination: Path, required: set[str]) -> None:
    """从组件的 Payload/lib 提取清单文件，插件与其依赖同层放置。"""
    sources = {}
    for library in expanded.rglob("*.dylib"):
        if "Payload" not in library.parts or not library.is_file():
            continue
        name = library.name
        if library.parent.name == "gstreamer-1.0":
            name = f"gstreamer-1.0/{name}"
        if name in required:
            sources[name] = library
    if missing := required - sources.keys():
        raise FileNotFoundError(f"GStreamer 运行包缺少 {sorted(missing)}")
    destination.mkdir(exist_ok=True, parents=True)
    for name in sorted(sources):
        source = sources[name]
        shutil.copy2(source, destination / source.name)
    print(f"已提取 {len(sources)} 个 GStreamer 运行库及插件")


def fetch_runtime(destination: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / "gstreamer.pkg"
        subprocess.run(["curl", "-fLsS", "--retry", "3", "--max-time", "300", "-o", package, URL], check=True)
        extract_runtime(package, destination)
