"""检查分发包边界、服务发现与跨插件依赖。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from drifox_zero import application, sdk
from drifox_zero.distribution import bundled, trusted_path


@pytest.mark.parametrize(
    "lookup", [application.link, application.optional, application.service, application.extension, sdk.use]
)
def test_untrusted_callers_cannot_self_assign_a_runtime_binding(lookup):
    with pytest.raises(PermissionError):
        lookup("service.qt_frontend:inspect")


def test_installed_copy_cannot_act_as_a_system_service(tmp_path):
    for name in bundled():
        directory = tmp_path / "plugins" / name
        manifest = directory / ".drifox-plugin/plugin.json"
        entry = directory / "services/__init__.py"
        manifest.parent.mkdir(parents=True)
        entry.parent.mkdir()
        manifest.write_bytes(b'{"system_services": {}}')
        entry.touch()
        assert not trusted_path(directory)


def test_discovery_and_runtime_boot_are_lazy_and_published_contracts_resolve(tmp_path):
    # 单独进程才能检测导入时机，并避免影响其他测试中的注册表和当前窗口。
    source = """
import sys
import plugins
from drifox_zero import sdk
from drifox_zero.application import _resolve
from drifox_zero.capabilities.bootstrap import ensure_registered, ensure_runtime
from drifox_zero.capabilities.catalog import service_owner
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.distribution import bundled

assert 'app' not in sys.modules
assert 'PyQt5' not in sys.modules
assert 'plugins.qt_frontend.main_widget' not in sys.modules
ensure_runtime()
assert 'PyQt5' not in sys.modules
assert 'plugins.qt_frontend.main_widget' not in sys.modules
assert 'plugins.session_backend.core.conversation.backend' not in sys.modules
ensure_registered("ui")
ensure_registered("tool")
assert sdk.__all__
for name in sdk.__all__:
    getattr(sdk, name)
for plugin, manifest in bundled().items():
    for cid in manifest['capabilities']:
        # 普通服务组件在 PluginManager 启动后才发布，运行时引导只装配分发服务。
        owner = bundled().get(service_owner(cid))
        if owner is None:
            continue
        # 未限定入口的分发服务仍逐项核对运行时。专属 UI 等契约在各自声明的入口核对。
        contract = owner.get("service_contracts", {}).get(cid, {})
        surfaces = contract.get("surfaces", ["runtime"])
        assert surfaces, (plugin, cid)
        for surface in surfaces:
            if surface == "runtime":
                assert callable(_resolve(cid, plugin)), (plugin, cid)
            else:
                ensure_registered(surface)
                pool = CapabilityRegistry.get_instance().build_pool(
                    host=None, surface=surface, plugin=plugin, declared={cid}
                )
                assert callable(pool[cid]), (plugin, cid, surface)
assert 'app' not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", source],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "DRIFOX_DATA_DIR": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"},
        check=True,
        timeout=60,
    )


def test_contract_survives_rescan_and_tracks_actual_grants(monkeypatch, tmp_path):
    from copy import deepcopy
    from types import SimpleNamespace

    from drifox_zero import manager
    from drifox_zero.capabilities.bootstrap import ensure_runtime, reload_system
    from drifox_zero.capabilities.pool import CapabilityDenied
    from drifox_zero.capabilities.registry import CapabilityRegistry

    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    ensure_runtime()
    name = "extension_host"
    path = Path(__file__).resolve().parents[2] / "plugins" / name
    info = SimpleNamespace(is_system=True, manifest=deepcopy(bundled()[name]), path=path)
    monkeypatch.setattr(manager, "get_manager", lambda: SimpleNamespace(get_plugin=lambda _: info))
    role = "frontend.active_view"
    service_id = "service.qt_frontend:active_view"
    link = application._Contract(role, name)
    saved = link._resolve()
    assert callable(saved)
    reg.invalidate_declared(name)
    assert link and callable(link._resolve())
    assert service_id not in reg.resolve_declared(name)
    assert service_id in reg.resolve_declared(name, runtime=True)
    assert reload_system("qt_frontend", enabled=False)
    assert not link
    with pytest.raises(CapabilityDenied):
        saved()
    assert reload_system("qt_frontend") and link
    current = link._resolve()
    info.manifest["system_services"]["uses"].remove(role)
    reg.invalidate_declared(name)
    assert not link
    assert not application._Contract(role, name)
    with pytest.raises(CapabilityDenied):
        current()
    info.manifest["system_services"]["uses"].append(role)
    reg.invalidate_declared(name)
    assert link
    with pytest.raises(CapabilityDenied):
        current()
    info.path = tmp_path / name
    reg.invalidate_declared(name)
    assert not link
    with pytest.raises(PermissionError):
        application._Contract("frontend.process_confirmation", name)
