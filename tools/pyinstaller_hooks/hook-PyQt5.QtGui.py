"""沿用 PyInstaller 的 QtGui 收集逻辑，排除仅供远程显示的 WebGL 平台插件。"""

from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt5_dependencies

hiddenimports, binaries, datas = add_qt5_dependencies(__file__)
# 依赖分析前排除入口，其他插件仍可按需带入 QtQuick、QtQmlModels 和 QtWebSockets。
# 这与 Servo 中的 WebGL、Windows ANGLE 以及桌面的 offscreen 平台无关。
binaries = [
    item for item in binaries if Path(item[0]).name.lower() not in {"qwebgl.dll", "libqwebgl.so", "libqwebgl.dylib"}
]
