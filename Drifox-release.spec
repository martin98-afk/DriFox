# -*- mode: python ; coding: utf-8 -*-
"""DriFox 桌面发行包。"""
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, SPECPATH)
from build import _exclude_modules, bundle_data, hidden_imports

# pywinpty 的两个后端会从 DLL 所在目录启动各自的控制台宿主。
binaries = []
if sys.platform == "win32":
    from PyInstaller.utils.hooks import get_package_paths

    _, winpty_dir = get_package_paths("winpty")
    binaries = [(str(Path(winpty_dir) / name), "winpty") for name in ("OpenConsole.exe", "winpty-agent.exe")]

root = Path(SPECPATH)

# Cargo 的产物消息包含实际可执行文件路径，兼容 CARGO_TARGET_DIR。
manifest = root / "native" / "servo-host" / "Cargo.toml"
build_env = os.environ.copy()
build_env.setdefault("PYTHON3", sys.executable)
build_env.setdefault("PYTHON", sys.executable)
cargo_args = ["cargo", "build", "--release", "--locked", "--manifest-path", str(manifest),
              "--message-format=json-render-diagnostics"]
windows_gst = os.environ.get("GSTREAMER_1_0_ROOT_MSVC_X86_64") if sys.platform == "win32" else None
media_runtime = []
if windows_gst:
    sdk = Path(windows_gst).resolve()
    build_env["PATH"] = str(sdk / "bin") + os.pathsep + build_env["PATH"]
    build_env["PKG_CONFIG"] = str(sdk / "bin" / "pkg-config.exe")
    build_env["PKG_CONFIG_PATH"] = str(sdk / "lib" / "pkgconfig")
    cargo_args.extend(["--features", "media-gstreamer"])
if sys.platform == "linux":
    # 带开发库的构建机使用同一个 Servo 宿主渲染聊天和视频。
    pkg_config = shutil.which("pkg-config")
    media_modules = ["gstreamer-play-1.0", "gstreamer-webrtc-1.0", "gstreamer-gl-egl-1.0",
                     "gstreamer-app-1.0", "gstreamer-audio-1.0", "gstreamer-video-1.0"]
    if pkg_config and subprocess.run([pkg_config, "--exists", *media_modules]).returncode == 0:
        cargo_args.extend(["--features", "media-gstreamer"])
        print("Servo 宿主启用系统 GStreamer 媒体后端", flush=True)
    else:
        print("未检测到 GStreamer 开发库，Servo 宿主使用无视频解码的构建", flush=True)
artifacts = subprocess.run(
    cargo_args,
    check=True, stdout=subprocess.PIPE, encoding="utf-8", env=build_env,
)
packages = [json.loads(line) for line in artifacts.stdout.splitlines()]
host = next((p["executable"] for p in packages if p.get("executable") and p["target"]["name"] == "drifox-servo-host"), None)
if not host:
    raise RuntimeError("Cargo 未生成 drifox-servo-host")
if windows_gst:
    from tools.windows_servo_media import collect_media_runtime

    servo_source = next(Path(p["manifest_path"]).parent for p in packages if p.get("target", {}).get("name") == "servo")
    media_runtime = collect_media_runtime(Path(host), sdk, servo_source)
else:
    binaries.append((host, "native/bin"))
if sys.platform in ("win32", "darwin"):
    player_manifest = root / "native" / "browser-webview2" / "Cargo.toml"
    player_build = subprocess.run(
        ["cargo", "build", "--release", "--locked", "--manifest-path", str(player_manifest),
         "--message-format=json-render-diagnostics"],
        check=True, stdout=subprocess.PIPE, encoding="utf-8", env=build_env,
    )
    player_dll = next(
        name for line in player_build.stdout.splitlines()
        for name in json.loads(line).get("filenames", [])
        if Path(name).name in {"drifox_browser_webview2.dll", "libdrifox_browser_webview2.dylib"}
    )
    binaries.append((player_dll, "native/bin"))

a = Analysis(
    [str(root / "main.py")],
    pathex=[SPECPATH],
    binaries=binaries,
    datas=bundle_data,
    hiddenimports=hidden_imports(),
    excludes=_exclude_modules,
)
pyz = PYZ(a.pure)

icon = str(root / "icons" / "drifox.ico") if sys.platform in ("win32", "darwin") else None
arch = os.environ.get("PYINSTALLER_ARCH") or platform.machine()
options = dict(exclude_binaries=True, icon=icon, target_arch=arch if sys.platform == "darwin" else None)
gui = EXE(pyz, a.scripts, [], name="Drifox", console=False, **options)
coll = COLLECT(gui, a.binaries, a.datas, media_runtime, name="Drifox")

if sys.platform == "darwin":
    app = BUNDLE(gui, coll, name="Drifox.app", icon=icon)
