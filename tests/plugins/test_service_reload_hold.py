"""服务任务只推迟同一插件的源码换代。撤销授权和关闭永远优先。"""

from types import SimpleNamespace

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.loaders import service_loader


@pytest.fixture
def service(monkeypatch, tmp_path):
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    plugin = SimpleNamespace(name="delivery", path=tmp_path, _manifest_revision=b"v1")
    scope = PluginScope(plugin.name, "services")
    scope._service_revision = plugin._manifest_revision
    scope._service_sources = {tmp_path / "services/__init__.py": b"entry"}
    reg._service_scopes[plugin.name] = scope
    pool = reg.runtime_pool(scope, plugin.name, "tool", None, declared=frozenset())
    try:
        yield plugin, scope, pool
    finally:
        reg.clear()


def test_only_last_save_resumes_when_all_service_tasks_finish(service):
    plugin, scope, pool = service
    seen = []
    branch = pool.branch()
    release = pool.hold_reload()
    child_release = branch.hold_reload()
    assert service_loader.defer_source_reload(plugin, lambda: seen.append(1))
    assert service_loader.defer_source_reload(plugin, lambda: seen.append(2))
    other = SimpleNamespace(name="other", path=plugin.path, _manifest_revision=b"v1")
    assert not service_loader.defer_source_reload(other, lambda: seen.append(-1))
    release()
    release()
    assert not seen
    branch.close()
    child_release()
    assert seen == [2]
    assert not scope.closed
    assert not service_loader.defer_source_reload(plugin, lambda: seen.append(3))


def test_changed_identity_or_retired_service_never_waits_or_wakes(service, tmp_path):
    plugin, scope, pool = service
    seen = []
    release = pool.hold_reload()
    assert service_loader.defer_source_reload(plugin, lambda: seen.append(1))
    plugin._manifest_revision = b"v2"
    assert not service_loader.defer_source_reload(plugin, lambda: seen.append(2))
    plugin.path = tmp_path / "override"
    plugin._manifest_revision = b"v1"
    assert not service_loader.defer_source_reload(plugin, lambda: seen.append(3))
    scope.close()
    release()
    assert not seen
    with pytest.raises(RuntimeError):
        pool.hold_reload()
