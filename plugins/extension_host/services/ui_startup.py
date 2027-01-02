"""宿主决定可装载的来源和时序，窗口只决定每帧装多少。"""

from contextlib import contextmanager
from threading import Thread

from loguru import logger

from . import _manager
from .api import _host_service
from .ui_mount import bind_ui_module as bind_ui_module, compile_child as compile_child
from .ui_mount import compile_entry as compile_entry, mount_plan as mount_plan


def _ui_candidates(pm):
    enabled = {p.name for p in pm.get_enabled_plugins()}
    disabled = pm.disabled_keys()
    return tuple(
        plugin
        for plugin in pm.iter_load_order()
        if plugin.name in enabled
        and not plugin.load_blocked
        and not plugin.disabled_by_user
        and f"{plugin.name}:ui" not in disabled
        and plugin.has_component("ui")
    )


def plan():
    pm = _manager()
    if not pm.is_initialized():
        return ()
    return tuple((plugin.name, plugin.path) for plugin in _ui_candidates(pm))


def load(name, path):
    # 从排队到实际执行之间可能发生禁用、替换或删除。
    return _manager().load_ui_if_current(name, path)


def finish_watcher_baseline():
    _host_service().finish_watcher_baseline()


def replay_config_cards():
    _manager().replay_config_cards()


def _prepare_context():
    """首次会话依赖两个组件，同时保留已有加载器的超时与补扫逻辑。"""
    from ..loaders.runtime_component_loader import warmup_component

    for component in ("context_tiers", "budget_resolvers"):
        try:
            warmup_component(component, wait_done=True, timeout=2.0)
        except Exception as exc:
            logger.warning(f"[PluginHost] {component} 预注册失败，继续装载界面 {exc}")


def hold(*, ready=None):
    """桌面在事件循环外等待上下文预热。同步调用方仍在返回前就绪。"""
    host = _host_service()
    if ready is None:
        _prepare_context()
    # 每轮装载取自己的清单对象。热更新替换实例后，旧结果随旧实例释放。
    plugins = _ui_candidates(_manager()) if ready is not None else ()
    host.pause_deferred("ui_plugin_load", only=["runtime_components", "net_preheat", "provider_warmup"])
    released = False

    def release():
        nonlocal released
        if not released:
            released = True
            host.resume_deferred("ui_plugin_load_done")

    if ready is None:
        return release

    def prepare():
        try:
            _prepare_context()
        finally:
            ready.set()
        # 不等图标即可装载。这里只解析文件路径，QIcon 和控件仍由 Qt 线程创建。
        for plugin in plugins:
            if released:
                return
            try:
                _ = plugin.icon_config
            except Exception as exc:
                logger.debug("[PluginHost] 跳过图标预读 {}: {}", plugin.name, exc)

    try:
        Thread(target=prepare, daemon=True, name="startup-ui-context").start()
    except RuntimeError:
        _prepare_context()
        ready.set()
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
