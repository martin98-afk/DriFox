"""按 plugins/qt_frontend/resources/servo/VERSION 下载 DriFox-Servo 的发行版宿主到 native/bin。

CI 用它在打包前替换本地 cargo 编译；本地开发想省一次 servo 构建时也可手动跑。
下载完成后由 build.py 的 DRIFOX_SERVO_HOST_PREBUILT 分支直接取用。
"""

import os
import platform
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "martin98-afk/DriFox-Servo"


def asset_name() -> str:
    machine = platform.machine().lower()
    if sys.platform == "win32":
        if machine not in ("amd64", "x86_64"):
            raise SystemExit(f"不支持的 Windows 架构: {machine}")
        return "drifox-servo-host-windows-x86_64.zip"
    if sys.platform == "darwin":
        if machine not in ("arm64", "aarch64"):
            raise SystemExit(f"不支持的 macOS 架构: {machine}")
        return "drifox-servo-host-macos-arm64"
    if sys.platform.startswith("linux"):
        if machine not in ("x86_64", "amd64"):
            raise SystemExit(f"不支持的 Linux 架构: {machine}")
        return "drifox-servo-host-linux-x86_64"
    raise SystemExit(f"不支持的平台: {sys.platform}")


def fetch(directory: Path) -> Path:
    tag = (ROOT / "plugins/qt_frontend/resources/servo/VERSION").read_text(encoding="utf-8").strip()
    if not tag:
        raise SystemExit("plugins/qt_frontend/resources/servo/VERSION 为空")
    asset = asset_name()
    target = directory / ("drifox-servo-host.exe" if sys.platform == "win32" else "drifox-servo-host")
    url = f"https://github.com/{REPO}/releases/download/{tag}/{asset}"
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"下载 Servo 宿主 {tag}: {url}", flush=True)
    # CI 与本地都可能挂着系统代理，显式走默认环境变量走不通时直接失败更易诊断。
    request = urllib.request.Request(url, headers={"User-Agent": "drifox-build"})
    if asset.endswith(".zip"):
        archive_path = target.with_suffix(".zip")
        with urllib.request.urlopen(request, timeout=300) as response, archive_path.open("wb") as handle:
            while chunk := response.read(1 << 20):
                handle.write(chunk)
        with zipfile.ZipFile(archive_path) as archive:
            archive.extractall(target.parent)
        archive_path.unlink()
    else:
        with urllib.request.urlopen(request, timeout=300) as response, target.open("wb") as handle:
            while chunk := response.read(1 << 20):
                handle.write(chunk)
    if target.stat().st_size == 0:
        raise SystemExit(f"下载为空: {url}")
    if sys.platform != "win32":
        os.chmod(target, 0o755)
    if sys.platform == "darwin":
        if __package__:
            from .servo_macos_runtime import fetch_runtime
        else:
            from servo_macos_runtime import fetch_runtime

        fetch_runtime(directory / "lib")
    print(f"✅ {target}  {target.stat().st_size / (1 << 20):.1f} MB", flush=True)
    return target


def main() -> None:
    fetch(ROOT / "native" / "bin")


if __name__ == "__main__":
    main()
