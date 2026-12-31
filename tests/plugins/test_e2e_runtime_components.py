# -*- coding: utf-8 -*-
"""E2E：三个运行时组件类型进入 kernel 体系（KNOWN_COMPONENTS / PROBES / reloader 分派）"""

from unittest.mock import MagicMock

import pytest


def test_kernel_known_components_contains_runtime_types():
    from drifox_zero.kernel import KNOWN_COMPONENTS

    assert {"model_adapters", "loop_policies", "storages"} <= KNOWN_COMPONENTS


def test_component_probes_detect_runtime_dirs(tmp_path):
    from plugins.extension_host.managers.plugin_manager import _detect_components

    (tmp_path / "model_adapters").mkdir()
    (tmp_path / "model_adapters" / "anthropic.py").write_text("", encoding="utf-8")
    (tmp_path / "loop_policies").mkdir()
    (tmp_path / "loop_policies" / "minimal.py").write_text("", encoding="utf-8")
    (tmp_path / "storages").mkdir()
    (tmp_path / "storages" / "memory.py").write_text("", encoding="utf-8")
    comps = _detect_components(tmp_path)
    assert {"model_adapters", "loop_policies", "storages"} <= set(comps)
    # 空目录不算（与 tools/providers 探测语义一致）
    empty = tmp_path / "storages_empty_dir"
    empty.mkdir()
    assert "storages_empty_dir" not in comps


def test_tools_probe_requires_register_entry(tmp_path):
    from plugins.extension_host.managers.plugin_manager import _detect_components

    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "helper.py").write_text("def build_schema():\n    return {}\n", encoding="utf-8")
    assert "tools" not in _detect_components(tmp_path)

    (tools / "entry.py").write_text("def register(registry):\n    return None\n", encoding="utf-8")
    assert _detect_components(tmp_path).get("tools") is True

    (tools / "nested.py").write_text(
        "def helper():\n    def register(registry):\n        return None\n",
        encoding="utf-8",
    )
    (tools / "entry.py").unlink()
    assert "tools" not in _detect_components(tmp_path)


def test_reloaders_dispatch_runtime_components(monkeypatch, plugin_reload_host):
    """reloader 分派链：model_adapters → runtime loader scan"""
    from drifox_zero import kernel

    reg = kernel.ComponentReloaderRegistry()
    calls = []

    def _fake_reloader(ctx):
        calls.append((ctx.component, ctx.plugin_name))
        return True

    for comp in ("model_adapters", "loop_policies", "storages"):
        reg.register(comp, _fake_reloader)
    monkeypatch.setattr(kernel, "get_reloader_registry", lambda: reg)

    _, host = plugin_reload_host
    fake_pm = MagicMock()
    fake_pm.is_initialized.return_value = True
    fake_pm.get_plugin.return_value.components = {"model_adapters": True}
    fake_pm.get_plugin.return_value.has_component = lambda c: c == "model_adapters"
    fake_pm.get_plugin.return_value.manifest = {}
    fake_pm.rescan_plugin = MagicMock()
    monkeypatch.setattr(
        "plugins.extension_host.managers.plugin_manager.PluginManager.get_instance",
        staticmethod(lambda: fake_pm),
    )
    result = host._reload_single_plugin("demo-plugin", "model_adapters")
    assert result["model_adapters"] is True
    assert ("model_adapters", "demo-plugin") in calls


def test_builtin_reloaders_cover_runtime_types():
    from drifox_zero.kernel import ComponentReloaderRegistry
    from drifox_zero.loaders.registration import registrations
    from plugins.extension_host.builtin_reloaders import register_builtin_reloaders

    registry = ComponentReloaderRegistry()
    register_builtin_reloaders(registry)
    assert set(registrations()) <= set(registry.known_components())


def test_kernel_known_components_contains_engines():
    from drifox_zero.kernel import KNOWN_COMPONENTS

    assert "engines" in KNOWN_COMPONENTS


def test_component_probes_detect_engines_dir(tmp_path):
    from plugins.extension_host.managers.plugin_manager import _detect_components

    (tmp_path / "engines").mkdir()
    (tmp_path / "engines" / "demo.py").write_text("", encoding="utf-8")
    comps = _detect_components(tmp_path)
    assert "engines" in comps
    # 仅空目录不算（与 tools/providers 探测语义一致）
    empty = tmp_path / "engines_empty"
    empty.mkdir()
    assert "engines_empty" not in comps


def test_builtin_reloaders_cover_engines():
    """内置 reloader 注册表包含 engines — 与四类运行时组件并列"""
    from plugins.extension_host.builtin_reloaders import (  # noqa: F401
        RELOADED_COMPONENTS,
    )
    from drifox_zero.kernel import ComponentReloaderRegistry

    assert "engines" in RELOADED_COMPONENTS
    reg = ComponentReloaderRegistry()
    from plugins.extension_host import builtin_reloaders

    builtin_reloaders.register_builtin_reloaders(reg)
    assert "engines" in reg.known_components()
