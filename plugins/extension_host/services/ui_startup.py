"""宿主决定可装载的来源和时序，窗口只决定每帧装多少。"""

from contextlib import contextmanager

from loguru import logger

from . import _manager
from .api import _host_service


def plan():
    pm = _manager()
    if not pm.is_initialized():
        return ()
    enabled = {p.name for p in pm.get_enabled_plugins()}
    disabled = pm.disabled_keys()
    return tuple(
        (plugin.name, plugin.path)
        for plugin in pm.iter_load_order()
        if plugin.name in enabled
        and not plugin.load_blocked
        and not plugin.disabled_by_user
        and f"{plugin.name}:ui" not in disabled
        and plugin.has_component("ui")
    )


def load(name, path):
    # 从排队到实际执行之间可能发生禁用、替换或删除。
    return _manager().load_ui_if_current(name, path)


def finish_watcher_baseline():
    _host_service().finish_watcher_baseline()


def replay_config_cards():
    _manager().replay_config_cards()


def hold():
    """返回仅生效一次的释放操作。已经结束的窗口不能解开下一轮暂停。"""
    from ..loaders.runtime_component_loader import warmup_component

    host = _host_service()
    # 首次会话即需要上下文策略，先等它就绪再错开争用解释器导入锁的任务。
    for component in ("context_tiers", "budget_resolvers"):
        try:
            warmup_component(component, wait_done=True, timeout=2.0)
        except Exception as exc:
            logger.warning(f"[PluginHost] {component} 预注册失败，继续装载界面 {exc}")
    host.pause_deferred("ui_plugin_load", only=["runtime_components", "net_preheat", "provider_warmup"])
    released = False

    def release():
        nonlocal released
        if not released:
            released = True
            host.resume_deferred("ui_plugin_load_done")

    return release


@contextmanager
def preview(root, name):
    """仅供独立草稿预览。临时清单的写入、身份检查和清理由同一插件管理。"""
    from drifox_zero.capabilities import catalog

    manager = _manager()
    info = manager._scan_one_plugin_dir(root, "user", activate=False)
    if not info or info.name != name or info.load_blocked or not info.has_component("ui"):
        raise ValueError("宿主拒绝加载，请检查插件名、清单、API 版本和 UI 目录")
    if info.manifest_warnings:
        raise ValueError(f"清单有问题 {info.manifest_warnings}")
    unknown = catalog.unknown_declared(info.manifest.get("capabilities", []))
    if unknown:
        raise ValueError(f"未识别的能力 {unknown}")
    if manager.get_plugin(name) is not None:
        raise ValueError(f"预览需要独立的加载环境 {name}")
    manager._plugins[name] = info
    try:
        yield
    finally:
        if manager.get_plugin(name) is info:
            manager._plugins.pop(name, None)
