# -*- mode: python ; coding: utf-8 -*-
"""DriFox 桌面发行包。"""
import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, SPECPATH)
from build import _analysis_pathex, _exclude_modules, build_native_webviews, bundle_data, hidden_imports

# pywinpty 的两个后端会从 DLL 所在目录启动各自的控制台宿主。
binaries = []
if sys.platform == "win32":
    from PyInstaller.utils.hooks import get_package_paths

    _, winpty_dir = get_package_paths("winpty")
    binaries.extend((str(Path(winpty_dir) / name), "winpty") for name in ("OpenConsole.exe", "winpty-agent.exe"))

root = Path(SPECPATH)

native_binaries, media_runtime = build_native_webviews(root)
binaries.extend(native_binaries)

a = Analysis(
    [str(root / "main.py")],
    pathex=_analysis_pathex(root),
    hookspath=[str(root / "tools" / "pyinstaller_hooks")],
    binaries=binaries,
    datas=bundle_data,
    hiddenimports=hidden_imports(),
    excludes=_exclude_modules,
)
# 仍让 Analysis 收齐依赖，但插件由文件系统提供唯一实现。避免 PYZ 中的旧副本
# 抢先于 plugins/ 下的源码导入，导致重启后又看见打包时的界面。
a.pure[:] = [item for item in a.pure if item[0].split(".", 1)[0] != "plugins"]
# 扫描与 BUNDLE 之间缓存可能已被热更新清除。插件只分发源码，避免缓存污染签名和启动。
a.datas[:] = [
    item for item in a.datas
    if not (Path(item[0]).parts[0] == "plugins" and "__pycache__" in Path(item[0]).parts)
    # macOS 生成 Bundle 后，Frameworks 中的翻译目录只是一条指向 Resources 的链接。
    and not Path(item[0]).is_relative_to("PyQt5/Qt5/translations")
]
pyz = PYZ(a.pure)

icon = str(root / "icons" / "drifox.ico") if sys.platform in ("win32", "darwin") else None
arch = os.environ.get("PYINSTALLER_ARCH") or platform.machine()
options = dict(exclude_binaries=True, icon=icon, target_arch=arch if sys.platform == "darwin" else None)
gui = EXE(pyz, a.scripts, [], name="Drifox", console=False, **options)
# 只对 Linux ELF 使用 PyInstaller 的 strip，保留其对 .hmac/.chk 校验库的保护。
coll = COLLECT(gui, a.binaries, a.datas, media_runtime, name="Drifox", strip=sys.platform.startswith("linux"))

if sys.platform == "darwin":
    app = BUNDLE(gui, coll, name="Drifox.app", icon=icon)
