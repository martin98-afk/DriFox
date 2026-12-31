"""导入时注册 Qt 图标，保持原有资源路径和初始化接口。"""

from functools import partial
from pathlib import Path

from PyQt5.QtCore import QResource

_archive = str(Path(__file__).with_name("icons_light.rcc"))
qInitResources = partial(QResource.registerResource, _archive)
qCleanupResources = partial(QResource.unregisterResource, _archive)

if not qInitResources():
    raise RuntimeError(f"无法加载 Qt 图标资源 {_archive}")
