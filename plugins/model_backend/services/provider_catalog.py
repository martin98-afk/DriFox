"""桌面模型查询。每次解析当前注册表，界面不能注册或卸载服务商。"""


def _current():
    from ..registries.provider_registry import ProviderRegistry

    return ProviderRegistry.get_instance()


def all_providers():
    return _current().all()


def get(name):
    return _current().get(name)


def names():
    return _current().names()


def capability_types():
    return _current().capability_types()


def has_balance_support(name):
    return _current().has_balance_support(name)


def ensure_loaded():
    """复用当前注册表的线程安全预热，不向界面暴露注册表实例。"""
    _current().ensure_loaded()


def is_ready():
    return _current().is_ready()


def add_ready_listener(callback):
    _current().add_ready_listener(callback)
