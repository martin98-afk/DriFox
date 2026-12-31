"""兼容系统工具插件的热加载入口，算法由drifox_coding 提供。"""
from drifox_coding import compression as _impl


def __getattr__(name):
    return getattr(_impl, name)
