"""随应用分发的插件。仅系统服务插件使用 Python 包名，用户插件由各组件加载器隔离加载。"""

from pathlib import Path
import sys

from drifox_zero import configure

_bundle = getattr(sys, "_MEIPASS", None)
configure(_bundle if _bundle and Path(_bundle, "plugins").is_dir() else Path(__file__).resolve().parents[1])
