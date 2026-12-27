"""定义 UI 服务的插件持有实现。其它组件只拿到按调用者授权、随发布者撤销的操作。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry

from plugins.extension_host.capabilities.resolve import _early_ui_grants
from plugins.extension_host.managers.plugin_manager import PluginManager
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

HISTORY = "service.history-manager:history"


@pytest.fixture
def services(monkeypatch, fresh_registry):
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(PluginManager, "_instance", PluginManager())
    yield fresh_registry, reg
    fresh_registry._remove_services()
    reg.clear()


def _pool(reg, owner, *ids, surface="ui"):
    return reg.build_pool(surface=surface, plugin=owner, host=None, declared=set(ids))


def _publish(ui, reg, label, owner="history-manager"):
    cap_id = f"service.{owner}:history"
    obj = SimpleNamespace(page=label, refresh=Mock(return_value=label), private=Mock())
    pool = _pool(reg, owner, cap_id)
    ui.publish_service(cap_id, pool, obj, methods=("refresh",), properties=("page",))
    return obj


def test_surface_and_caller_authorization(services):
    ui, reg = services
    instance = _publish(ui, reg, "page")
    assert HISTORY not in _pool(reg, "viewer")
    assert HISTORY not in _pool(reg, "viewer", HISTORY, surface="tool")
    # 测试模块未安装，没有 Qt 前端的声明。
    assert ui.get_service(HISTORY) is None
    assert ui.get_service("history") is None
    lookup = _pool(reg, "viewer", HISTORY)[HISTORY]
    assert lookup("page") == "page"
    assert lookup("refresh") == "page"
    for operation in ("private", "__dict__", "_registry"):
        with pytest.raises(AttributeError):
            lookup(operation)
    with pytest.raises(AttributeError):
        lookup("page", "new")
    instance.private.assert_not_called()
    with pytest.raises(PermissionError):
        ui.publish_service(HISTORY, _pool(reg, "other", HISTORY), instance, methods=("refresh",))
    with pytest.raises(CapabilityDenied):
        ui.publish_service("service.viewer:page", _pool(reg, "viewer"), instance, methods=("refresh",))


def test_unloading_revokes_old_handles_and_rebinds_existing_window(services):
    ui, reg = services
    consumer = _pool(reg, "viewer", HISTORY)
    _publish(ui, reg, "another plugin", "unrelated")
    _publish(ui, reg, "before")
    old = OpenAIChatToolWindow._history_service(None)
    assert old is not None and old.page == "before"
    saved = old.refresh
    original = consumer[HISTORY]
    assert saved() == original("refresh") == "before"
    assert ui.unload_plugin("history-manager")
    assert HISTORY not in consumer
    assert OpenAIChatToolWindow._history_service(None) is None
    _publish(ui, reg, "after")
    assert consumer[HISTORY]("refresh") == "after"
    assert OpenAIChatToolWindow._history_service(None).refresh() == "after"
    for callback in (saved, lambda: old.page, lambda: original("refresh")):
        with pytest.raises(CapabilityDenied):
            callback()
    ui.reset()
    assert HISTORY not in consumer


def test_before_discovery_only_the_owning_ui_uses_the_bundled_manifest(services, tmp_path):
    pm = PluginManager.get_instance()
    path = pm._SYSTEM_PLUGIN_DIR / "history-manager/ui/__init__.py"
    assert HISTORY in _early_ui_grants("history-manager", {"__file__": path})["declared"]
    assert not _early_ui_grants("worktree-manager", {"__file__": path})
    assert not _early_ui_grants("history-manager", {"__file__": tmp_path / "history-manager/ui/__init__.py"})
    pm._initialized = True
    assert not _early_ui_grants("history-manager", {"__file__": path})
