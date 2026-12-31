"""市场安装、记录、代理和源配置共用的数据目录。"""

import os
import sys
from pathlib import Path


def _drifox_dir() -> Path:
    if override := os.environ.get("DRIFOX_DATA_DIR"):
        return Path(override).resolve()
    if not hasattr(sys, "_MEIPASS") and not getattr(sys, "frozen", False):
        # 开发目录固定为 <repo>/plugins/plugin-marketplace/ui，原生文件对话框可能改变 cwd。
        return Path(__file__).resolve().parents[3] / ".drifox"
    if sys.platform == "darwin":
        try:
            from PyQt5.QtCore import QStandardPaths

            # macOS 的通用数据目录即用户 Library/Application Support，不附加 Qt 应用名。
            root = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
            if root:
                app_support = Path(root) / "Drifox"
                app_support.mkdir(parents=True, exist_ok=True)
                return app_support / ".drifox"
        except ImportError, OSError, RuntimeError:
            pass
    return Path.home() / ".drifox"
