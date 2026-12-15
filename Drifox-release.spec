# -*- mode: python ; coding: utf-8 -*-
"""DriFox 桌面发行包。"""
import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, SPECPATH)
from build import _exclude_modules, build_native_webviews, bundle_data, computer_use_binaries, hidden_imports

# pywinpty 的两个后端会从 DLL 所在目录启动各自的控制台宿主。
binaries = computer_use_binaries()
if sys.platform == "win32":
    from PyInstaller.utils.hooks import get_package_paths

    _, winpty_dir = get_package_paths("winpty")
    binaries.extend((str(Path(winpty_dir) / name), "winpty") for name in ("OpenConsole.exe", "winpty-agent.exe"))

root = Path(SPECPATH)

native_binaries, media_runtime = build_native_webviews(root)
binaries.extend(native_binaries)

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
