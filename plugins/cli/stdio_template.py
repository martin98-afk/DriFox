"""兼容既有界面模板和调用方。服务模板由 Zero 维护。"""

from drifox_zero.dev.templates import NODE_BRIDGE as _MAIN
from drifox_zero.dev.templates import node_template, swift_template

__all__ = ["_MAIN", "node_template", "swift_template"]
