"""按需在消息卡测试中挂载真实统计插件。"""

from importlib import import_module

import pytest


@pytest.fixture
def runtime_footer(monkeypatch):
    from drifox_zero import sdk
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    dispose = []

    class Pool(dict):
        on_dispose = dispose.append

    def mount(action, *, slot, entry_id, **kwargs):
        assert action == "register" and slot == "footer:stat"
        reg.register_footer_stat("runtime-insights", entry_id, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sdk, "pool_for", lambda **kwargs: Pool())
        import_module("plugins.runtime-insights.ui").register_ui({"ui.slots": mount})
    yield reg
    for close in dispose:
        close()
