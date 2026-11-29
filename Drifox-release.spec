# -*- mode: python ; coding: utf-8 -*-
"""DriFox 桌面发行包。"""
import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, SPECPATH)
from build import _exclude_modules, bundle_data, hidden_imports

root = Path(SPECPATH)
a = Analysis(
    [str(root / "main.py")],
    pathex=[SPECPATH],
    datas=bundle_data,
    hiddenimports=hidden_imports(),
    excludes=_exclude_modules,
)
pyz = PYZ(a.pure)

icon = str(root / "icons" / "drifox.ico") if sys.platform in ("win32", "darwin") else None
arch = os.environ.get("PYINSTALLER_ARCH") or platform.machine()
options = dict(exclude_binaries=True, icon=icon, target_arch=arch if sys.platform == "darwin" else None)
gui = EXE(pyz, a.scripts, [], name="Drifox", console=False, **options)
coll = COLLECT(gui, a.binaries, a.datas, name="Drifox")

if sys.platform == "darwin":
    app = BUNDLE(gui, coll, name="Drifox.app", icon=icon)
