"""原生前端只消费启动序列、空闲检测与索引预热。"""

from . import _manager
from .api import _host_service


def steps(ready=None):
    return _host_service().desktop_steps(ready)


def reload_idle_ms():
    return _host_service().reload_idle_ms()


def prepare_indexes():
    from ..dependencies import base_resources

    if _manager().is_initialized():
        base_resources.get_local_skills()
