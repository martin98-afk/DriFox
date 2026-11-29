# -*- mode: python ; coding: utf-8 -*-
"""桌面与控制台入口共用运行库、Qt 和内置插件。"""
import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, SPECPATH)
from build import _exclude_modules, bundle_data, hidden_imports

root = Path(SPECPATH)
a = Analysis(
    [str(root / "main.py"), str(root / "cli.py")],
    pathex=[SPECPATH],
    datas=bundle_data,
    hiddenimports=hidden_imports(),
    excludes=_exclude_modules,
)
pyz = PYZ(a.pure)

icon = str(root / "icons" / "drifox.ico") if sys.platform in ("win32", "darwin") else None
arch = os.environ.get("PYINSTALLER_ARCH") or platform.machine()
options = dict(exclude_binaries=True, icon=icon, target_arch=arch if sys.platform == "darwin" else None)
# Analysis 在入口前插入 runtime hooks，两个 bootloader 都需要这些 hooks。
def entry(script):
    hooks = [item for item in a.scripts if Path(item[1]).name not in ("main.py", "cli.py")]
    return hooks + [next(item for item in a.scripts if Path(item[1]) == root / script)]

gui = EXE(pyz, entry("main.py"), [], name="Drifox", console=False, **options)
cli = EXE(pyz, entry("cli.py"), [], name="drifox-cli", console=True, **options)
coll = COLLECT(gui, cli, a.binaries, a.datas, name="Drifox")

if sys.platform == "darwin":
    app = BUNDLE(gui, coll, name="Drifox.app", icon=icon)
