"""兼容系统工具插件的热加载入口，算法由独立 Fox Runtime 提供。"""
from fox_runtime.coding import compression as _impl


def __getattr__(name):
    return getattr(_impl, name)
